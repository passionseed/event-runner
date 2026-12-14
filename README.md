# Event Runner

One Mac runs the whole show: every deck in one player on the LED, a clicker that works from anywhere, and an operator panel on the laptop screen and on a phone.

No capture card, no video switcher, no second computer: one MacBook, an LED wall over HDMI, a clicker, and a phone. Built by [PassionSeed](https://www.passionseed.org) on 2026-12-14 after running the Elemental Hackathon Demo Day (12 Dec 2026) this way. There, decks lived in different apps (Chrome, Canva in Dia, Preview), the LED was a macOS Space that could be swiped away, and the clicker sent keys to whatever was focused.


![Operator panel](docs/panel.png)

| LED | Phone remote |
|---|---|
| ![LED with pitch timer](docs/led.png) | <img src="docs/phone.png" width="260" alt="Phone remote"> |

Screenshots use a demo show with made-up teams.

## Run it

1. Plug in the LED, set it to **extended** (not mirrored).
2. Open **Event Runner** (`~/Applications/Event Runner.app`, or Spotlight).
3. First launch only: allow **Accessibility** (clicker) and **Screen Recording** (laptop mirror) in System Settings → Privacy & Security, then quit and reopen. The panel's Health card shows what is missing.
4. Drop decks on the panel, or put files in `~/EventRunner/Inbox`.

Quit with ⌘Q (asks first: the LED goes dark).

## What goes on the LED

| You drop | It becomes |
|---|---|
| PDF | page images (1920 wide), instant |
| Keynote `.key` | exported to PDF through Keynote, then images |
| PowerPoint `.pptx/.ppt`, `.odp` | converted with LibreOffice, then images (check fonts) |
| PNG/JPG/HEIC | one slide |
| MP4/MOV | video item, plays with sound |
| a folder with `index.html`, or an `.html` file | web deck (our own HTML decks); Next/Back send →/← into it |
| a link (Canva, Google Slides, a demo site) | opens on the laptop and switches the LED to **Laptop screen** |

Canva: best is Share → Download → PDF. A Canva link works as a live laptop mirror.

## Phones

- **Remotes:** any number of phones. In the panel, click **Phones** and scan the QR. Same Wi-Fi uses https (the Mac signs its own certificate, so Safari warns once: Show Details, then visit this website); Tailscale works too. The list shows who is connected; **Disconnect all phones** makes a new link. Two people pressing Next at the same moment count once.
- **Cameras:** any phone can be a camera. Click **+ Phone camera**, scan, tap Start camera. The panel shows every camera live; **Full** puts it on the LED, **Corner** puts it over the slides, **Off** removes it. The phone shows a red ON LED tally when it is on air. Video goes phone to Mac over WebRTC on the local network (no cloud). Keep the camera phone plugged in with the page open; iOS stops the camera if the screen locks.

## Recording and streaming with OBS

With OBS open (websocket on, port 4455), click **Add slides and phone cameras to OBS** in the panel. It adds browser sources and scenes to the current scene collection, and running it again adds only what is missing:

| OBS scene | Shows |
|---|---|
| ER Program | exactly what is on the LED (slides, camera, messages), straight from Event Runner, no screen capture |
| ER Program + Cam 1 | the LED with Cam 1 in the corner |
| ER Cam 1, ER Cam 2, … | one phone camera full frame |

Each phone keeps its camera number (CAM 1, CAM 2) when it reconnects, so OBS sources keep pointing at the same phone. The pages are `http://127.0.0.1:8720/program` and `/obscam?slot=N` if you want to add them by hand. Sound: the program page is muted; record the room through your mic input and Mac audio as before.

## Controls

- **Clicker** (PageDown/PageUp, most remotes): next/back from any app, any screen. In Laptop screen mode the key goes to the laptop app instead (Canva, a browser), so presenters still click through their own deck.
- At a deck's last slide, Next stops (no jumping into the next team's deck). Move on with **Next item** (`]`).
- Panel keys: `→`/Space next, `←` back, `]`/`[` item, `B` black, `S` laptop screen, `T` timer.
- Running order: click to jump, drag to reorder, double-click to rename, ✕ to remove.
- Pitch timer (3/5/7/10 min), optionally in the LED corner.
- Text on LED: full screen or top banner. QR: first line the link, second line the caption.
- Music: shuffles `~/EventRunner/music` (5 CC BY Kevin MacLeod tracks copied from the Demo Day deck; credit him if streamed).
- OBS (optional): if OBS runs with websocket on 4455 (password in `~/.config/obs-demoday/ws-pass`), the panel shows recording and scenes.
- Phone: the Health card shows a QR with the Tailscale link (token inside, rotate by deleting `~/.config/event-runner/token`).

## How it works

- `app/EventRunner.swift` → `Event Runner.app` (`./build.sh`). Borderless LED window on the external display, on every Space, above other apps, ignores the mouse. Operator window on the laptop. Event tap for the clicker. ScreenCaptureKit mirror of the laptop display (minus this app's windows) for Laptop screen mode. Keeps the Mac awake. Starts `runnerd.py` and restarts it if it dies. No LED plugged in → a small LED preview window.
- `runnerd.py` (port 8720): show state, import, API, server-sent events. State is saved to `~/EventRunner/shows/<show>/show.json`, so a restart comes back on the same slide.
- `web/led.html` (the LED), `web/op.html` (laptop panel and phone). Design brief in `PRODUCT.md`. Libre Franklin is bundled under the OFL (`web/fonts/`).
- Data and decks live in `~/EventRunner/`, never in this repo (student decks).
- Logs: `~/EventRunner/app.log`, `~/EventRunner/runnerd.log`.

## Requirements

macOS 14+, Apple Silicon, Xcode command line tools (`swiftc`), Python 3, [uv](https://github.com/astral-sh/uv) for the venv (`uv venv && uv pip install obsws-python segno`), `pdftoppm` (poppler) for PDFs, LibreOffice for PowerPoint, Keynote for `.key`. Build with `./build.sh` (signs with your Apple Development identity if you have one, otherwise ad hoc).

## Not in the MVP yet

- Speaker notes / presenter view, and per-slide timing.
- Clickers that send arrow keys instead of PageDown (needs telling the clicker apart from the keyboard).
- Web decks: the panel shows "web deck", not the slide number inside it.
- Mic chain (micpass), OBS watchdog, camera: still from `demo-day-av/`.

## Tested (2026-12-14, headless)

10 PDF decks + a PPTX + the Elemental HTML deck imported in under 3 s, in drop order. Clicker dry run through all 10 decks: 0 dead clicks, the over-click at each deck end stays put. Web deck steps with →/←. LED, QR overlay, timer, laptop panel and phone layout checked in screenshots. The Swift app compiles and is signed; it has not been run with a real LED yet.

## License

MIT. See [LICENSE](LICENSE).
