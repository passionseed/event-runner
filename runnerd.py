#!/usr/bin/env python3
"""Event Runner daemon: one show state, one API, served to the LED page, the operator panel and the phone.

State lives in ~/EventRunner/shows/<show>/show.json, so a restart comes back on the same slide.
Imported decks become page images (PDF, Keynote, PowerPoint, images), web decks are served from their
folder, links open on the laptop and switch the LED to the laptop mirror.
"""
import json, os, queue, random, re, secrets, shutil, subprocess, threading, time, urllib.parse, uuid
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~/EventRunner")
INBOX, MUSIC = f"{HOME}/Inbox", f"{HOME}/music"
CFG = os.path.expanduser("~/.config/event-runner")
PORT = int(os.environ.get("RUNNER_PORT", "8720"))
TLS_PORT = PORT + 1
TS_PROXY_PORT = PORT + 2   # Tailscale serve (real https certificate) forwards here
TS_HTTPS_PORT = 8443
TS_NAME = [""]

def tailscale_https():
    """Serve Event Runner over Tailscale https with a real certificate, so phones on the tailnet get no warning."""
    try:
        st = json.loads(subprocess.run(["/usr/local/bin/tailscale", "status", "--json"], capture_output=True, text=True, timeout=5).stdout)
        name = st["Self"]["DNSName"].rstrip(".")
        r = subprocess.run(["/usr/local/bin/tailscale", "serve", "--bg", f"--https={TS_HTTPS_PORT}", f"http://127.0.0.1:{TS_PROXY_PORT}"],
                           capture_output=True, text=True, timeout=20)
        if r.returncode == 0: TS_NAME[0] = name
        else: print("tailscale serve:", (r.stderr or r.stdout).strip()[:200], flush=True)
    except Exception as e: print("tailscale https off:", e, flush=True)
os.makedirs(CFG, exist_ok=True); os.makedirs(f"{INBOX}/done", exist_ok=True); os.makedirs(MUSIC, exist_ok=True)
TOKEN_F = f"{CFG}/token"
if not os.path.exists(TOKEN_F): open(TOKEN_F, "w").write(secrets.token_urlsafe(9))
TOKEN = open(TOKEN_F).read().strip()
SHOW = open(f"{CFG}/show").read().strip() if os.path.exists(f"{CFG}/show") else "default"
SDIR = f"{HOME}/shows/{SHOW}"
os.makedirs(f"{SDIR}/items", exist_ok=True)
SHOW_F = f"{SDIR}/show.json"
PDFTOPPM = shutil.which("pdftoppm") or "/opt/homebrew/bin/pdftoppm"
SOFFICE = shutil.which("soffice") or "/opt/homebrew/bin/soffice"

LOCK = threading.RLock()
CLIENTS = {}          # SSE queue -> {ip, kind, since, local}
RTC = {}              # peer id -> {q, role, name, where, since, local}
PAIRS = set()         # (cam id, viewer id) that have a live connection

def rtc_to(peer, msg):
    r = RTC.get(peer)
    if r:
        try: r["q"].put_nowait(f"event: rtc\ndata: {json.dumps(msg)}\n\n".encode())
        except Exception: pass

def rtc_join(pid, role, name, where, local, q):
    """Register a camera or viewer on a stream queue (its own /rtc stream, or the page's /events stream)."""
    old = RTC.get(pid)
    if old and old["q"] is not q:
        try: old["q"].put_nowait(None)
        except Exception: pass
    RTC[pid] = {"q": q, "role": role, "name": name[:24], "where": where[:12], "since": time.time(), "local": local}
    for pr in [x for x in PAIRS if pid in x]: PAIRS.discard(pr)   # a reconnect starts fresh
    if role == "cam":
        with LOCK:   # a phone keeps its slot (Cam 1, Cam 2…) across reconnects, so OBS sources stay put
            sl = S.setdefault("camslots", [])
            if pid not in sl: sl.append(pid); del sl[:-8]; save()
    rtc_reconcile(); broadcast()

def rtc_leave(pid, q):
    if RTC.get(pid, {}).get("q") is q:
        RTC.pop(pid, None)
        for pr in [x for x in PAIRS if pid in x]:
            PAIRS.discard(pr); rtc_to(pr[0] if pr[1] == pid else pr[1], {"type": "left", "from": pid})
        broadcast()

def wants(where, cam):
    """Each phone encodes one stream per screen, so a camera only goes to screens that show it."""
    cs = S.get("camshow") or {}
    if where == "op": return True                                   # panel previews (light stream)
    if where in ("led", "prog"): return cs.get("id") == cam          # LED and OBS program: only the live camera
    if where.startswith("slot"):                                    # OBS "Phone cam N"
        sl = S.get("camslots", [])
        return cam in sl and str(sl.index(cam) + 1) == where[4:]
    return False

def rtc_reconcile():
    cams = [i for i, r in list(RTC.items()) if r["role"] == "cam"]
    views = [(i, r["where"]) for i, r in list(RTC.items()) if r["role"] == "viewer"]
    for c in cams:
        for v, w in views:
            want, have = wants(w, c), (c, v) in PAIRS
            if want and not have:
                PAIRS.add((c, v)); rtc_to(c, {"type": "viewer", "from": v, "where": w})
            elif have and not want:
                PAIRS.discard((c, v)); rtc_to(c, {"type": "left", "from": v}); rtc_to(v, {"type": "left", "from": c})
LAST_STEP = [0.0]     # two phones pressing Next together count once
APP = {"seen": 0}     # health reported by the Swift shell
CAMPREVIEW = [b"", 0.0]   # latest native camera JPEG from the Swift shell, and when
IMPORTS = []          # [{name, status, error}]

def blank_state():
    return {"show": SHOW, "items": [], "cur": {"item": -1, "page": 0}, "black": False, "mode": "show",
            "overlay": {"kind": "none", "text": "", "pos": "full"},
            "timer": {"dur": 300, "started": None, "acc": 0.0, "on_led": False},
            "camshow": {"id": None, "layout": "full"}, "camslots": [],
            "native": {"id": None, "layout": "off", "zoom": 1.0, "cx": 0.5, "cy": 0.5, "centerStage": False}, "rev": 0}
try: S = {**blank_state(), **json.load(open(SHOW_F))}
except Exception: S = blank_state()

def save():
    tmp = SHOW_F + ".tmp"; json.dump(S, open(tmp, "w"), ensure_ascii=False, indent=1); os.replace(tmp, SHOW_F)

def public():
    with LOCK:
        d = json.loads(json.dumps(S))
    d["app"] = {**APP, "alive": time.time() - APP["seen"] < 3}
    d["remotes"] = [{"kind": c["kind"], "ip": c["ip"].split(".")[-1], "since": c["since"]} for c in list(CLIENTS.values()) if not c["local"] and not c.get("cam")]
    slots = S.get("camslots", [])
    d["cams"] = sorted([{"id": i, "name": r["name"], "since": r["since"], "slot": slots.index(i) + 1 if i in slots else 0}
                        for i, r in list(RTC.items()) if r["role"] == "cam"], key=lambda c: c["slot"] or 99)
    d["live"] = live_public()
    d["imports"] = IMPORTS[-8:]; d["music"] = music_status(); d["obs"] = OBS_STATE; d["now"] = time.time()
    return d

def broadcast(event="state", data=None):
    msg = f"event: {event}\ndata: {json.dumps(data if data is not None else public(), ensure_ascii=False)}\n\n".encode()
    for q in list(CLIENTS.keys()):
        try: q.put_nowait(msg)
        except Exception: pass

def changed():
    with LOCK:
        S["rev"] += 1; save()
    broadcast()

# ---------------- show control ----------------
def item():
    i = S["cur"]["item"]
    return S["items"][i] if 0 <= i < len(S["items"]) else None

def go(i=None, page=None):
    with LOCK:
        if i is not None:
            i = max(0, min(len(S["items"]) - 1, int(i)))
            if i != S["cur"]["item"]: S["cur"] = {"item": i, "page": 0}
        it = item()
        if it and page is not None:
            S["cur"]["page"] = max(0, min(it.get("pages", 1) - 1, int(page)))
        S["black"] = False
        if it and it["type"] == "link":
            S["mode"] = "share"; subprocess.Popen(["open", it["url"]])
        elif i is not None and S["mode"] == "share": S["mode"] = "show"
    changed()

def step(d):
    """Clicker next/back. Slides move a page; web decks get the arrow key; links pass (the app forwards the key)."""
    with LOCK:
        now = time.time()
        if now - LAST_STEP[0] < 0.25: return "debounced"
        LAST_STEP[0] = now
        it = item()
        if S["black"]: S["black"] = False; changed(); return "unblack"
        if not it: return "empty"
        if it["type"] == "web":
            broadcast("key", {"key": "ArrowRight" if d > 0 else "ArrowLeft"}); return "web"
        p = S["cur"]["page"] + d
        if 0 <= p < it.get("pages", 1): S["cur"]["page"] = p; changed(); return "page"
        return "end" if d > 0 else "start"

def next_item(d):
    with LOCK:
        n = S["cur"]["item"] + d
        if not (0 <= n < len(S["items"])): return
    go(n)

# ---------------- import ----------------
def new_id(): return time.strftime("%H%M%S") + "-" + uuid.uuid4().hex[:4]
def title_of(name): return re.sub(r"[_-]+", " ", os.path.splitext(os.path.basename(name))[0]).strip()[:60] or "Untitled"

def pdf_to_pages(pdf, out):
    subprocess.run([PDFTOPPM, "-jpeg", "-jpegopt", "quality=90", "-scale-to-x", "1920", "-scale-to-y", "-1", pdf, f"{out}/p"], check=True, capture_output=True)
    subprocess.run([PDFTOPPM, "-jpeg", "-jpegopt", "quality=75", "-scale-to-x", "480", "-scale-to-y", "-1", pdf, f"{out}/t"], check=True, capture_output=True)
    for pre in ("p", "t"):
        fs = sorted([f for f in os.listdir(out) if re.fullmatch(pre + r"-\d+\.jpg", f)], key=lambda f: int(re.findall(r"\d+", f)[0]))
        for n, f in enumerate(fs, 1): os.rename(f"{out}/{f}", f"{out}/{pre}{n:03d}.jpg")
    return len([f for f in os.listdir(out) if re.fullmatch(r"p\d{3}\.jpg", f)])

CONVERT = threading.Lock()   # LibreOffice and Keynote can only convert one file at a time
def to_pdf(src, out):
  with CONVERT:
      ext = os.path.splitext(src)[1].lower()
      pdf = f"{out}/deck.pdf"
      if ext == ".key":
          script = f'''tell application "Keynote"
    set d to open POSIX file {json.dumps(src)}
    export d to POSIX file {json.dumps(pdf)} as PDF
    close d saving no
  end tell'''
          subprocess.run(["osascript", "-e", script], check=True, capture_output=True, timeout=180)
      else:
          subprocess.run([SOFFICE, "--headless", "--convert-to", "pdf", "--outdir", out, src], check=True, capture_output=True, timeout=180)
          made = [f for f in os.listdir(out) if f.endswith(".pdf")]
          if not made: raise RuntimeError("LibreOffice made no PDF")
          os.rename(f"{out}/{made[0]}", pdf)
      return pdf

def import_path(src, title=None):
    job = {"name": os.path.basename(src.rstrip("/")) or src, "status": "working", "error": ""}
    IMPORTS.append(job)
    it = {"id": new_id(), "type": "pending", "pages": 1, "title": title or title_of(src.rstrip("/")), "src": os.path.basename(src.rstrip("/"))}
    with LOCK: S["items"].append(it)   # hold the slot so the running order matches drop order
    changed()
    try:
        if re.match(r"https?://", src):
            it.update(type="link", url=src, pages=1, title=title or urllib.parse.urlparse(src).netloc)
        else:
            src = os.path.abspath(os.path.expanduser(src)); ext = os.path.splitext(src)[1].lower()
            out = f"{SDIR}/items/{it['id']}"; os.makedirs(out)
            if os.path.isdir(src) or ext in (".html", ".htm"):
                root, entry = (src, "index.html") if os.path.isdir(src) else os.path.split(src)
                if not os.path.exists(f"{root}/{entry}"): raise RuntimeError("folder has no index.html")
                it.update(type="web", root=root, entry=entry, pages=1)
                if os.path.isdir(src): it["title"] = title or title_of(src)
            elif ext == ".pdf":
                it.update(type="slides", pages=pdf_to_pages(src, out))
            elif ext in (".key", ".pptx", ".ppt", ".odp", ".docx"):
                it.update(type="slides", pages=pdf_to_pages(to_pdf(src, out), out))
            elif ext in (".png", ".jpg", ".jpeg", ".heic", ".webp", ".gif"):
                subprocess.run(["sips", "-s", "format", "jpeg", "-Z", "1920", src, "--out", f"{out}/p001.jpg"], check=True, capture_output=True)
                subprocess.run(["sips", "-Z", "480", f"{out}/p001.jpg", "--out", f"{out}/t001.jpg"], check=True, capture_output=True)
                it.update(type="slides", pages=1)
            elif ext in (".mp4", ".mov", ".m4v", ".webm"):
                shutil.copy(src, f"{out}/video{ext}"); it.update(type="video", file=f"video{ext}", pages=1)
            else: raise RuntimeError(f"can't show {ext or 'this'} files: export a PDF")
        with LOCK:
            if S["cur"]["item"] < 0: S["cur"] = {"item": 0, "page": 0}
        job["status"] = "done"; changed()
    except Exception as e:
        with LOCK:
            cur = item()
            if it in S["items"]: S["items"].remove(it)
            if cur in S["items"]: S["cur"]["item"] = S["items"].index(cur)
            elif S["cur"]["item"] >= len(S["items"]): S["cur"] = {"item": len(S["items"]) - 1, "page": 0}
        job["status"] = "failed"; job["error"] = (getattr(e, "stderr", b"") or b"").decode(errors="ignore")[-200:] or str(e); changed()

def save_upload(name, data):
    name = os.path.basename(name) or "upload"
    d = f"{HOME}/uploads"; os.makedirs(d, exist_ok=True)
    p = f"{d}/{time.strftime('%H%M%S')}-{name}"; open(p, "wb").write(data)
    threading.Thread(target=import_path, args=(p,), daemon=True).start()

def inbox_loop():
    seen = {}
    while True:
        try:
            for f in os.listdir(INBOX):
                p = f"{INBOX}/{f}"
                if f.startswith(".") or f == "done" or f.endswith((".crdownload", ".download", ".part")): continue
                sz = os.path.getsize(p) if os.path.isfile(p) else -1
                if seen.get(f) == sz:           # size stable for one tick: done copying
                    dest = f"{INBOX}/done/{f}"
                    if os.path.exists(dest): dest = f"{INBOX}/done/{time.strftime('%H%M%S')}-{f}"
                    shutil.move(p, dest); seen.pop(f, None); import_path(dest)
                else: seen[f] = sz
        except Exception: pass
        time.sleep(1.5)

# ---------------- music ----------------
M = {"proc": None, "track": "", "vol": 0.25, "on": False}
def music_status(): return {"on": M["on"], "track": M["track"] if M["on"] else "", "vol": M["vol"],
                            "count": len([f for f in os.listdir(MUSIC) if f.lower().endswith((".mp3", ".m4a", ".wav", ".aac"))])}
def music_loop():
    while True:
        if not M["on"]: time.sleep(0.3); continue
        fs = [f for f in os.listdir(MUSIC) if f.lower().endswith((".mp3", ".m4a", ".wav", ".aac"))]
        if not fs: M["on"] = False; broadcast(); continue
        random.shuffle(fs)
        for f in fs:
            if not M["on"]: break
            M["track"] = os.path.splitext(f)[0]; broadcast()
            M["proc"] = subprocess.Popen(["afplay", "-v", f"{M['vol']:.2f}", f"{MUSIC}/{f}"])
            M["proc"].wait()
def music(action, vol=None):
    if action == "play": M["on"] = True
    elif action == "stop":
        M["on"] = False
        if M["proc"] and M["proc"].poll() is None: M["proc"].terminate()
    elif action == "next" and M["proc"] and M["proc"].poll() is None: M["proc"].terminate()
    elif action == "vol" and vol is not None:
        M["vol"] = max(0.0, min(1.0, float(vol)))
        if M["on"] and M["proc"] and M["proc"].poll() is None: M["proc"].terminate()   # restart track at new volume
    broadcast()

# ---------------- OBS (optional) ----------------
OBS_STATE = {"ok": False}
def obs_client():
    import logging, socket
    logging.getLogger("obsws_python").setLevel(logging.CRITICAL)
    socket.create_connection(("127.0.0.1", 4455), timeout=0.5).close()   # cheap check before the noisy client
    import obsws_python as obs
    pw = open(os.path.expanduser("~/.config/obs-demoday/ws-pass")).read().strip()
    return obs.ReqClient(host="127.0.0.1", port=4455, password=pw, timeout=2)
def obs_loop():
    global OBS_STATE
    while True:
        try:
            c = obs_client()
            r, st = c.get_record_status(), c.get_stream_status()
            scenes = [s["sceneName"] for s in reversed(c.get_scene_list().scenes)]
            OBS_STATE = {"ok": True, "rec": r.output_active, "tc": r.output_timecode.split(".")[0], "live": st.output_active,
                         "scene": c.get_current_program_scene().scene_name, "scenes": scenes}
        except Exception: OBS_STATE = {"ok": False}
        time.sleep(2)
def obs_setup():
    """Add Event Runner sources and scenes to the current OBS scene collection. Safe to run again."""
    c = obs_client()
    have_in = {i["inputName"] for i in c.get_input_list().inputs}
    have_sc = {x["sceneName"] for x in c.get_scene_list().scenes}
    ncams = max(2, min(4, len(S.get("camslots", []))))
    def src(name, path):
        return name, path
    # scenes and sources share one namespace in OBS, so sources get their own names
    sources = [src("Event Runner program", "/program")] + [src(f"Phone cam {n}", f"/obscam?slot={n}") for n in range(1, ncams + 1)]
    scenes = [("ER Program", ["Event Runner program"]), ("ER Camera", ["Event Runner camera"]), ("ER Program + Camera", ["Event Runner program", "Event Runner camera"]),
              ("ER Program + Cam 1", ["Event Runner program", "Phone cam 1"])] + \
             [(f"ER Cam {n}", [f"Phone cam {n}"]) for n in range(1, ncams + 1)]
    made = []
    urls = dict(sources)
    for scene, items in scenes:
        if scene not in have_sc: c.create_scene(scene); have_sc.add(scene); made.append(scene)
        present = {i["sourceName"] for i in c.get_scene_item_list(scene).scene_items}
        for name in items:
            if name in present: continue
            if name not in have_in and name == "Event Runner camera":
                c.create_input(scene, name, "macos-avcapture", {"device": (S.get("native") or {}).get("id") or "", "use_preset": True,
                               "preset": "AVCaptureSessionPreset1920x1080"}, True)
                have_in.add(name)
            elif name not in have_in:
                c.create_input(scene, name, "browser_source", {"url": f"http://127.0.0.1:{PORT}{urls[name]}", "width": 1920, "height": 1080,
                               "fps": 30, "reroute_audio": False, "shutdown": False, "restart_when_active": False}, True)
                have_in.add(name)
            else: c.create_scene_item(scene, name, True)
            if (scene, name) in (("ER Program + Cam 1", "Phone cam 1"), ("ER Program + Camera", "Event Runner camera")):   # corner picture, 24 px from the edges
                iid = c.get_scene_item_id(scene, name).scene_item_id
                c.set_scene_item_transform(scene, iid, {"positionX": 1920 - 24 - 448, "positionY": 1080 - 24 - 252,
                                                        "boundsType": "OBS_BOUNDS_SCALE_INNER", "boundsWidth": 448, "boundsHeight": 252})
    return {"scenes": [x[0] for x in scenes], "new": made}

# ---------------- going live (YouTube and Facebook at once) ----------------
LIVE_F = f"{CFG}/live.json"            # stream keys, this Mac only (chmod 600), never sent to any page
RELAY_PORT = 1936
PLATFORMS = {"youtube": "rtmp://a.rtmp.youtube.com/live2", "facebook": "rtmps://live-api-s.facebook.com:443/rtmp"}
LIVE = {"on": False, "since": 0.0, "targets": [], "proc": None, "error": "", "prev_service": None}

def live_cfg():
    try: c = json.load(open(LIVE_F))
    except Exception:
        c = {}
        try:   # first run: reuse the Facebook key saved for Demo Day
            fb = json.load(open(os.path.expanduser("~/.config/obs-demoday/fb-stream.json")))
            if fb.get("key"): c["facebook"] = {"url": fb.get("server") or PLATFORMS["facebook"], "key": fb["key"]}
        except Exception: pass
    for k, u in PLATFORMS.items(): c.setdefault(k, {"url": u, "key": ""})
    return c

def live_save(c):
    tmp = LIVE_F + ".tmp"; open(tmp, "w").write(json.dumps(c)); os.chmod(tmp, 0o600); os.replace(tmp, LIVE_F)

def redact(text, c):
    for v in c.values():
        if v.get("key"): text = text.replace(v["key"], "•••")
    return text

def live_public():
    c = live_cfg()
    return {"on": LIVE["on"], "since": LIVE["since"], "targets": LIVE["targets"], "error": LIVE["error"],
            "ready": {k: bool(v.get("key")) for k, v in c.items()}}

def live_watch(proc, c):
    """Relay log: keep the last error, keys removed. A target that fails is skipped; the others keep going."""
    for line in iter(proc.stderr.readline, b""):
        t = redact(line.decode(errors="ignore").strip(), c)
        if t and any(w in t.lower() for w in ("error", "failed", "refused", "denied", "timed out")): LIVE["error"] = t[-200:]; broadcast()
    if LIVE["proc"] is proc and LIVE["on"]:
        LIVE["error"] = LIVE["error"] or "The stream relay stopped"; broadcast()

def live_start(targets):
    c = live_cfg()
    targets = [t for t in targets if t in PLATFORMS and c[t].get("key")]
    if not targets: raise RuntimeError("Add a stream key first")
    if LIVE["on"]: live_stop()
    outs = "|".join(f"[f=flv:onfail=ignore]{c[t]['url'].rstrip('/')}/{c[t]['key']}" for t in targets)
    ff = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    proc = subprocess.Popen([ff, "-hide_banner", "-loglevel", "warning", "-listen", "1", "-i", f"rtmp://127.0.0.1:{RELAY_PORT}/live/er",
                             "-c", "copy", "-map", "0", "-f", "tee", outs], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    LIVE.update(proc=proc, targets=targets, error="")
    threading.Thread(target=live_watch, args=(proc, c), daemon=True).start()
    time.sleep(0.6)
    ob = obs_client()
    try:
        prev = ob.get_stream_service_settings(); LIVE["prev_service"] = (prev.stream_service_type, prev.stream_service_settings)
    except Exception: LIVE["prev_service"] = None
    ob.set_stream_service_settings("rtmp_custom", {"server": f"rtmp://127.0.0.1:{RELAY_PORT}/live", "key": "er", "use_auth": False})
    ob.start_stream()
    LIVE.update(on=True, since=time.time()); broadcast()

def live_stop():
    LIVE["on"] = False
    try:
        ob = obs_client()
        if ob.get_stream_status().output_active: ob.stop_stream(); time.sleep(1)
        if LIVE.get("prev_service"): ob.set_stream_service_settings(*LIVE["prev_service"])   # put OBS back as it was
    except Exception as e: print("live stop:", e, flush=True)
    p = LIVE.get("proc")
    if p and p.poll() is None:
        p.terminate()
        try: p.wait(5)
        except Exception: p.kill()
    LIVE.update(proc=None, targets=[], since=0.0); broadcast()

def obs_follow_camera(dev):
    """Point OBS's "Event Runner camera" source at the camera picked in the panel."""
    try:
        c = obs_client()
        if dev and "Event Runner camera" in {i["inputName"] for i in c.get_input_list().inputs}:
            c.set_input_settings("Event Runner camera", {"device": dev}, True)
    except Exception as e: print("obs camera follow:", e, flush=True)

def obs_do(d):
    c = obs_client()
    if d.get("rec") == "start": c.start_record()
    elif d.get("rec") == "stop": c.stop_record()
    if d.get("scene"): c.set_current_program_scene(d["scene"])

# ---------------- HTTP ----------------
def host_of(v):
    v = (v or "").strip().lower()
    if v.startswith("["): return v[1:v.find("]")]
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v

def is_local(h):
    """Trusted as "this Mac" only when it really is: loopback address, a loopback Host header (stops DNS rebinding),
    not the Tailscale proxy port, and no foreign web page behind it (stops other sites posting commands)."""
    if h.client_address[0] not in ("127.0.0.1", "::1") or getattr(h.server, "remote_only", False): return False
    if host_of(h.headers.get("Host")) not in ("127.0.0.1", "localhost", "::1"): return False
    origin = h.headers.get("Origin")
    if origin is not None and origin not in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"): return False   # fail closed, "null" too
    if (h.headers.get("Sec-Fetch-Site") or "same-origin") not in ("same-origin", "none"): return False          # <img>/<form> from other sites
    return True
CT = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
      ".png": "image/png", ".svg": "image/svg+xml", ".mp3": "audio/mpeg", ".mp4": "video/mp4", ".mov": "video/quicktime",
      ".webm": "video/webm", ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf", ".json": "application/json", ".gif": "image/gif", ".webp": "image/webp"}

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def authed(self):
        if is_local(self): return True
        return secrets.compare_digest(self.token_given(), TOKEN)
    def token_given(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if q.get("k"): return q["k"][0]
        m = re.search(r"(?:^|;\s*)erk=([^;]+)", self.headers.get("Cookie") or "")
        return m.group(1) if m else ""
    def revoked(self):   # a phone stream ends as soon as the token it used is replaced
        return not is_local(self) and not secrets.compare_digest(self.token_given(), TOKEN)
    def send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, str): body = body.encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(body)
    def file(self, path):
        if not os.path.isfile(path): return self.send(404, "not found", "text/plain")
        ext = os.path.splitext(path)[1].lower(); size = os.path.getsize(path)
        rng = self.headers.get("Range")
        if rng and ext in (".mp4", ".mov", ".webm", ".mp3"):   # video seeking
            a, b = (rng.split("=")[1].split("-") + [""])[:2]; a = int(a or 0); b = int(b) if b else size - 1
            with open(path, "rb") as f: f.seek(a); data = f.read(b - a + 1)
            self.send_response(206); self.send_header("Content-Type", CT.get(ext, "application/octet-stream"))
            self.send_header("Content-Range", f"bytes {a}-{b}/{size}"); self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data); return
        self.send(200, open(path, "rb").read(), CT.get(ext, "application/octet-stream"), {"Cache-Control": "max-age=60"})

    def do_GET(self):
        u = urllib.parse.urlparse(self.path); p = u.path
        if os.environ.get("ER_DEBUG") and "OBS" in (self.headers.get("User-Agent") or ""): print("OBS GET", p, flush=True)
        if p == "/api/ping": return self.send(200, '{"ok":true}')
        if not self.authed():
            print(f"403 GET {p} from {self.client_address[0]} host={self.headers.get('Host')} origin={self.headers.get('Origin')} "
                  f"fetch-site={self.headers.get('Sec-Fetch-Site')}", flush=True)
            return self.send(403, "forbidden", "text/plain")
        ck = {} if is_local(self) else {"Set-Cookie": f"erk={TOKEN}; Path=/; Max-Age=86400; SameSite=Strict" + ("; Secure" if self.server.tls else "")}
        if p in ("/", "/op"): return self.send(200, open(f"{HERE}/web/op.html", "rb").read(), "text/html; charset=utf-8", ck)
        if p == "/cam": return self.send(200, open(f"{HERE}/web/cam.html", "rb").read(), "text/html; charset=utf-8", ck)
        if p == "/program": return self.send(200, open(f"{HERE}/web/led.html", "rb").read(), "text/html; charset=utf-8")
        if p == "/obscam": return self.send(200, open(f"{HERE}/web/obscam.html", "rb").read(), "text/html; charset=utf-8")
        if p == "/led": return self.send(200, open(f"{HERE}/web/led.html", "rb").read(), "text/html; charset=utf-8")
        if p == "/api/qr.svg":
            import segno, io
            u = urllib.parse.parse_qs(u.query).get("u", [""])[0][:400]; b = io.BytesIO()
            segno.make(u or " ", error="m").save(b, kind="svg", scale=10, border=0, dark="#000", light="#fff")
            return self.send(200, b.getvalue(), "image/svg+xml")
        if p == "/api/campreview.jpg":
            if not CAMPREVIEW[0] or time.time() - CAMPREVIEW[1] > 5: return self.send(404, "no preview", "text/plain")
            return self.send(200, CAMPREVIEW[0], "image/jpeg")
        if p == "/api/state": return self.send(200, json.dumps(public(), ensure_ascii=False))
        if p == "/api/link":   # phone link, only shown to the local operator
            if not is_local(self): return self.send(403, "local only", "text/plain")
            ts = subprocess.run(["/usr/local/bin/tailscale", "ip", "-4"], capture_output=True, text=True).stdout.strip()
            lan = lan_ip()
            tsu = f"https://{TS_NAME[0]}:{TS_HTTPS_PORT}" if TS_NAME[0] else ""
            return self.send(200, json.dumps({"tailnet": f"{tsu}/?k={TOKEN}" if tsu else (f"http://{ts}:{PORT}/?k={TOKEN}" if ts else ""),
                                              "lan": f"https://{lan}:{TLS_PORT}/?k={TOKEN}" if lan else "",
                                              "cam_lan": f"https://{lan}:{TLS_PORT}/cam?k={TOKEN}" if lan else "",
                                              "cam_tailnet": f"{tsu}/cam?k={TOKEN}" if tsu else ""}))
        if p == "/rtc":   # WebRTC signaling: one stream per phone camera or viewer
            qs = urllib.parse.parse_qs(u.query)
            pid = qs.get("id", [""])[0][:64]; role = qs.get("role", ["viewer"])[0]
            if not pid or role not in ("cam", "viewer"): return self.send(400, "bad peer", "text/plain")
            if role == "viewer" and not is_local(self): return self.send(403, "viewers run on the Mac", "text/plain")
            q = queue.Queue(maxsize=500)
            rtc_join(pid, role, qs.get("name", ["Camera"])[0], qs.get("where", [""])[0], is_local(self), q)
            self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.send_header("Cache-Control", "no-store"); self.end_headers()
            try:
                self.wfile.write(b": hi\n\n"); self.wfile.flush()
                while True:
                    try: msg = q.get(timeout=3)
                    except queue.Empty: msg = b": ping\n\n"
                    if msg is None or self.revoked(): self.close_connection = True; break
                    self.wfile.write(msg); self.wfile.flush()
            except Exception: pass
            finally: rtc_leave(pid, q)
            return
        if p == "/events":
            q = queue.Queue(maxsize=200)
            CLIENTS[q] = {"ip": self.client_address[0], "kind": device_kind(self.headers.get("User-Agent", "")),
                          "since": time.time(), "local": is_local(self),
                          "cam": urllib.parse.parse_qs(u.query).get("as", [""])[0] == "cam"}
            qs = urllib.parse.parse_qs(u.query); peer = qs.get("peer", [""])[0][:64]
            if peer and is_local(self): rtc_join(peer, "viewer", "", qs.get("where", [""])[0], True, q)
            else: peer = ""; broadcast()
            self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive"); self.end_headers()
            try:
                self.wfile.write(f"event: state\ndata: {json.dumps(public(), ensure_ascii=False)}\n\n".encode()); self.wfile.flush()
                while True:
                    try: msg = q.get(timeout=3)
                    except queue.Empty: msg = b": ping\n\n"
                    if msg is None or self.revoked(): self.close_connection = True; break   # kicked
                    self.wfile.write(msg); self.wfile.flush()
            except Exception: pass
            finally:
                CLIENTS.pop(q, None)
                if peer: rtc_leave(peer, q)
                broadcast()
            return
        m = re.fullmatch(r"/item/([\w-]+)/(.+)", p)
        if m:
            it = next((x for x in S["items"] if x["id"] == m.group(1)), None)
            if not it: return self.send(404, "no item", "text/plain")
            rel = urllib.parse.unquote(m.group(2))
            base = it["root"] if it["type"] == "web" else f"{SDIR}/items/{it['id']}"
            full = os.path.realpath(os.path.join(base, rel))
            if not full.startswith(os.path.realpath(base)): return self.send(403, "no", "text/plain")
            return self.file(full)
        if p.startswith("/static/"):
            full = os.path.realpath(f"{HERE}/web/{p[8:]}")
            if not full.startswith(f"{HERE}/web/"): return self.send(403, "no", "text/plain")
            return self.file(full)
        self.send(404, "not found", "text/plain")

    def do_POST(self):
        if not self.authed(): return self.send(403, "forbidden", "text/plain")
        p = urllib.parse.urlparse(self.path).path
        n = int(self.headers.get("Content-Length") or 0)
        if p == "/api/campreview":
            if not is_local(self): return self.send(403, "only on the Mac", "text/plain")
            CAMPREVIEW[0] = self.rfile.read(n)[:2_000_000]; CAMPREVIEW[1] = time.time(); return self.send(200, "{}")
        if p == "/api/clientlog":   # page errors (LED, OBS sources) end up in runnerd.log
            print("page error:", self.rfile.read(min(n, 2000)).decode(errors="ignore"), flush=True); return self.send(200, "{}")
        if p == "/api/upload":   # raw body, name in ?name=
            name = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("name", ["upload"])[0]
            save_upload(name, self.rfile.read(n)); return self.send(200, '{"ok":true}')
        try: d = json.loads(self.rfile.read(n) or b"{}")
        except Exception: d = {}
        r = "ok"
        try:
            if p == "/api/next": r = step(+1)
            elif p == "/api/prev": r = step(-1)
            elif p == "/api/go": go(d.get("item"), d.get("page"))
            elif p == "/api/item": next_item(int(d.get("dir", 1)))
            elif p == "/api/black":
                with LOCK: S["black"] = (not S["black"]) if d.get("on") is None else bool(d["on"])
                changed()
            elif p == "/api/mode":
                with LOCK: S["mode"] = d.get("mode") if d.get("mode") in ("show", "share") else ("share" if S["mode"] == "show" else "show")
                changed()
            elif p == "/api/overlay":
                with LOCK: S["overlay"] = {"kind": d.get("kind", "none"), "text": str(d.get("text", ""))[:500], "pos": d.get("pos", "full")}
                changed()
            elif p == "/api/timer":
                with LOCK:
                    t = S["timer"]; a = d.get("action")
                    if a == "start" and not t["started"]: t["started"] = time.time()
                    elif a == "pause" and t["started"]: t["acc"] += time.time() - t["started"]; t["started"] = None
                    elif a == "reset": t["started"] = None; t["acc"] = 0.0
                    if "dur" in d: t["dur"] = max(10, int(d["dur"]))
                    if "on_led" in d: t["on_led"] = bool(d["on_led"])
                changed()
            elif p in ("/api/import", "/api/app") and not is_local(self):
                return self.send(403, '{"error":"only on the Mac"}')
            elif p == "/api/import":
                for src in d.get("paths", []): threading.Thread(target=import_path, args=(src, d.get("title")), daemon=True).start()
            elif p == "/api/reorder":
                with LOCK:
                    ids = d["ids"]; cur = item()
                    by = {x["id"]: x for x in S["items"]}
                    S["items"] = [by[i] for i in ids if i in by] + [x for x in S["items"] if x["id"] not in ids]
                    if cur: S["cur"]["item"] = S["items"].index(cur)
                changed()
            elif p == "/api/rename":
                with LOCK:
                    for x in S["items"]:
                        if x["id"] == d["id"]: x["title"] = str(d["title"])[:60]
                changed()
            elif p == "/api/delete":
                with LOCK:
                    cur = item(); S["items"] = [x for x in S["items"] if x["id"] != d["id"]]
                    S["cur"]["item"] = S["items"].index(cur) if cur in S["items"] else min(S["cur"]["item"], len(S["items"]) - 1)
                    if cur not in S["items"]: S["cur"]["page"] = 0
                changed()
            elif p == "/api/kick":   # new phone link; every phone has to scan again
                if not is_local(self): return self.send(403, '{"error":"local only"}')
                global TOKEN
                TOKEN = secrets.token_urlsafe(9); open(TOKEN_F, "w").write(TOKEN)
                for q, c in list(CLIENTS.items()) + [(r["q"], r) for r in list(RTC.values())]:
                    if not c["local"]:
                        while True:
                            try: q.get_nowait()
                            except queue.Empty: break
                        q.put_nowait(None)
            elif p == "/api/native":   # the Mac's own camera (Continuity iPhone, USB, built-in)
                with LOCK:
                    n = S.setdefault("native", {"id": None, "layout": "off", "zoom": 1.0, "cx": 0.5, "cy": 0.5, "centerStage": False})
                    if "id" in d: n["id"] = d["id"] or None
                    if d.get("layout") in ("off", "full", "pip"): n["layout"] = d["layout"]
                    if "zoom" in d: n["zoom"] = max(1.0, min(4.0, float(d["zoom"])))
                    for k in ("cx", "cy"):
                        if k in d: n[k] = max(0.0, min(1.0, float(d[k])))
                    if "centerStage" in d: n["centerStage"] = bool(d["centerStage"])
                    if n["layout"] != "off":
                        S["black"] = False
                        S.setdefault("camshow", {})["id"] = None   # one camera on the LED at a time
                changed()
                if "id" in d: threading.Thread(target=obs_follow_camera, args=(n["id"],), daemon=True).start()
            elif p == "/api/rtc":
                r = RTC.get(str(d.get("to", "")))
                if not r or str(d.get("from", "")) not in RTC: return self.send(404, '{"error":"no such peer"}')
                msg = {**(d.get("data") or {}), "from": d["from"]}
                try: r["q"].put_nowait(json.dumps(msg))
                except Exception: pass
            elif p == "/api/cam":
                with LOCK:
                    cs = S.setdefault("camshow", {"id": None, "layout": "full"})
                    if "id" in d: cs["id"] = d["id"] or None
                    if d.get("layout") in ("full", "pip"): cs["layout"] = d["layout"]
                    if cs["id"]:
                        S["black"] = False
                        S.setdefault("native", {})["layout"] = "off"   # one camera on the LED at a time
                changed()
                rtc_reconcile()
            elif p == "/api/live":
                if d.get("action") == "start": live_start(list(d.get("targets") or []))
                elif d.get("action") == "stop": live_stop()
            elif p == "/api/live/key":   # stream keys are entered on this Mac only
                if not is_local(self): return self.send(403, '{"error":"only on the Mac"}')
                if d.get("platform") not in PLATFORMS: return self.send(400, '{"error":"unknown platform"}')
                c = live_cfg(); c[d["platform"]]["key"] = str(d.get("key", "")).strip()[:200]
                if d.get("url"): c[d["platform"]]["url"] = str(d["url"]).strip()[:300]
                live_save(c); broadcast()
            elif p == "/api/music": music(d.get("action"), d.get("vol"))
            elif p == "/api/obs":
                if d.get("setup"):
                    if not is_local(self): return self.send(403, '{"error":"only on the Mac"}')
                    return self.send(200, json.dumps({"result": obs_setup()}))
                obs_do(d)
            elif p == "/api/app":   # health ping from the Swift shell
                before = (APP.get("devices"), APP.get("camstatus"), APP.get("camauth"))
                APP.update({k: d[k] for k in ("led", "ledName", "ax", "listen", "screen", "mirroring", "devices", "camstatus", "centerStage", "camauth") if k in d})
                APP["seen"] = time.time()
                if (APP.get("devices"), APP.get("camstatus"), APP.get("camauth")) != before: broadcast()
                return self.send(200, json.dumps({"mode": S["mode"], "rev": S["rev"], "native": S.get("native")}))
            else: return self.send(404, '{"error":"no such endpoint"}')
        except Exception as e:
            return self.send(500, json.dumps({"error": str(e)}))
        self.send(200, json.dumps({"result": r}))

def tls_cert(ips):
    """Self-signed cert for this Mac's current addresses (phones accept it once). Remade when the addresses change."""
    d = f"{CFG}/tls"; os.makedirs(d, exist_ok=True)
    want = ",".join(sorted(i for i in ips if i)); crt, key = f"{d}/cert.pem", f"{d}/key.pem"
    have = open(f"{d}/ips").read() if os.path.exists(f"{d}/ips") else None
    if have != want or not os.path.exists(crt):
        host = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True).stdout.strip() or "eventrunner"
        san = ",".join([f"IP:{i}" for i in want.split(",") if i] + ["IP:127.0.0.1", f"DNS:{host}.local"])
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "825", "-subj", "/CN=Event Runner",
                        "-addext", f"subjectAltName={san}", "-keyout", key, "-out", crt], check=True, capture_output=True)
        os.chmod(key, 0o600); open(f"{d}/ips", "w").write(want)
    return crt, key

def lan_ip():
    for iface in ("en0", "en1", "en2"):
        ip = subprocess.run(["ipconfig", "getifaddr", iface], capture_output=True, text=True).stdout.strip()
        if ip: return ip
    return ""

def device_kind(ua):
    for k, name in (("iPad", "iPad"), ("iPhone", "iPhone"), ("Android", "Android"), ("Macintosh", "Mac"), ("Windows", "PC")):
        if k in ua: return name
    return "Browser"

def health_loop():   # tell panels when the shell stops reporting
    last = None
    while True:
        alive = time.time() - APP["seen"] < 3
        if alive != last: last = alive; broadcast()
        time.sleep(1)

if __name__ == "__main__":
    for f in (inbox_loop, music_loop, obs_loop, health_loop): threading.Thread(target=f, daemon=True).start()
    ts = subprocess.run(["/usr/local/bin/tailscale", "ip", "-4"], capture_output=True, text=True).stdout.strip()
    def start(addr, port, tls=False, block=False, remote_only=False):
        try:
            srv = ThreadingHTTPServer((addr, port), H); srv.daemon_threads = True; srv.tls = tls; srv.remote_only = remote_only
            if tls:
                import ssl
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain(*tls_cert([lan_ip(), ts]))
                srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
            if block: return srv.serve_forever()
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        except OSError as e: print(f"skip {addr}:{port}: {e}", flush=True)
    if ts: start(ts, PORT)                  # Tailscale is already encrypted
    start("0.0.0.0", TLS_PORT, tls=True)    # same Wi-Fi: phones and cameras over https (self-signed)
    start("127.0.0.1", TS_PROXY_PORT, remote_only=True)   # behind tailscale serve: real certificate, token required
    threading.Thread(target=tailscale_https, daemon=True).start()
    print(f"Event Runner on http://127.0.0.1:{PORT}  show={SHOW}", flush=True)
    start("127.0.0.1", PORT, block=True)
