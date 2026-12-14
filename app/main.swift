// Event Runner: the one app that owns the LED.
// - LED window: borderless, on the external display, on every Space, above other apps. Nothing can swipe it away.
// - Operator window: the control panel on the laptop screen.
// - Clicker: PageDown/PageUp go to the show from anywhere (except "Laptop screen" mode, where they reach the laptop app).
// - Laptop screen mode: the LED mirrors the laptop display (ScreenCaptureKit), minus this app's own windows.
// - Starts and babysits runnerd.py; keeps the Mac awake.
import Cocoa
import WebKit
import ScreenCaptureKit
import IOKit.pwr_mgt
import ApplicationServices
import AVFoundation

let PORT = 8720
let BASE = "http://127.0.0.1:\(PORT)"
let RUNNER_DIR = (Bundle.main.object(forInfoDictionaryKey: "RunnerDir") as? String) ?? FileManager.default.currentDirectoryPath
let LOG_DIR = NSString(string: "~/EventRunner").expandingTildeInPath

func log(_ s: String) {
    let f = DateFormatter(); f.dateFormat = "HH:mm:ss"
    let line = "\(f.string(from: Date())) \(s)\n"
    if let h = FileHandle(forWritingAtPath: "\(LOG_DIR)/app.log") { h.seekToEndOfFile(); h.write(line.data(using: .utf8)!); h.closeFile() }
    else { try? line.write(toFile: "\(LOG_DIR)/app.log", atomically: true, encoding: .utf8) }
}

func post(_ path: String, _ body: [String: Any] = [:], done: (([String: Any]?) -> Void)? = nil) {
    var r = URLRequest(url: URL(string: BASE + path)!); r.httpMethod = "POST"; r.timeoutInterval = 2
    r.setValue("application/json", forHTTPHeaderField: "Content-Type")
    r.httpBody = try? JSONSerialization.data(withJSONObject: body)
    URLSession.shared.dataTask(with: r) { d, _, _ in
        let j = d.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
        DispatchQueue.main.async { done?(j) }
    }.resume()
}

// ---------- displays ----------
func displayID(_ s: NSScreen) -> CGDirectDisplayID { (s.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? CGDirectDisplayID) ?? 0 }
func ledScreen() -> NSScreen? { NSScreen.screens.first { CGDisplayIsMain(displayID($0)) == 0 } }
func mainScreen() -> NSScreen { NSScreen.screens.first { CGDisplayIsMain(displayID($0)) != 0 } ?? NSScreen.screens[0] }

// ---------- laptop mirror ----------
final class Mirror: NSObject, SCStreamOutput, SCStreamDelegate {
    let layer = CALayer()
    var stream: SCStream?
    var running = false, starting = false
    let q = DispatchQueue(label: "mirror")
    override init() { super.init(); layer.contentsGravity = .resizeAspect; layer.backgroundColor = NSColor.black.cgColor }
    func start() {
        guard !running, !starting else { return }
        starting = true
        SCShareableContent.getExcludingDesktopWindows(false, onScreenWindowsOnly: true) { content, err in
            DispatchQueue.main.async {
                defer { self.starting = false }
                guard let content = content else { log("mirror: no screen access \(err?.localizedDescription ?? "")"); return }
                let mainID = CGMainDisplayID()
                guard let disp = content.displays.first(where: { $0.displayID == mainID }) else { log("mirror: no main display"); return }
                let me = content.applications.filter { $0.processID == getpid() }
                let filter = SCContentFilter(display: disp, excludingApplications: me, exceptingWindows: [])
                let cfg = SCStreamConfiguration()
                let w = 1920, h = Int(Double(w) * Double(disp.height) / Double(disp.width))
                cfg.width = w; cfg.height = h; cfg.minimumFrameInterval = CMTime(value: 1, timescale: 30)
                cfg.showsCursor = true; cfg.queueDepth = 5; cfg.pixelFormat = kCVPixelFormatType_32BGRA
                let s = SCStream(filter: filter, configuration: cfg, delegate: self)
                do { try s.addStreamOutput(self, type: .screen, sampleHandlerQueue: self.q) } catch { log("mirror: \(error)"); return }
                s.startCapture { e in
                    DispatchQueue.main.async {
                        if let e = e { log("mirror start failed: \(e.localizedDescription)"); return }
                        self.stream = s; self.running = true; log("mirror on")
                    }
                }
            }
        }
    }
    func stop() {
        guard running, let s = stream else { return }
        running = false; stream = nil
        s.stopCapture { _ in DispatchQueue.main.async { self.layer.contents = nil; log("mirror off") } }
    }
    func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, sb.isValid,
              let att = CMSampleBufferGetSampleAttachmentsArray(sb, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]],
              let raw = att.first?[.status] as? Int, SCFrameStatus(rawValue: raw) == .complete,
              let pb = CMSampleBufferGetImageBuffer(sb), let surf = CVPixelBufferGetIOSurface(pb)?.takeUnretainedValue() else { return }
        DispatchQueue.main.async { CATransaction.begin(); CATransaction.setDisableActions(true); self.layer.contents = surf; CATransaction.commit() }
    }
    func stream(_ stream: SCStream, didStopWithError error: Error) {
        DispatchQueue.main.async { log("mirror stopped: \(error.localizedDescription)"); self.running = false; self.stream = nil }
    }
}

// ---------- clicker ----------
var showMode = "show"
let PGDN: Int64 = 121, PGUP: Int64 = 116
var tapRef: CFMachPort?
let tapCB: CGEventTapCallBack = { _, type, ev, _ in
    if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
        if let t = tapRef { CGEvent.tapEnable(tap: t, enable: true) }
        return Unmanaged.passUnretained(ev)
    }
    let code = ev.getIntegerValueField(.keyboardEventKeycode)
    guard code == PGDN || code == PGUP else { return Unmanaged.passUnretained(ev) }
    if showMode == "share" { return Unmanaged.passUnretained(ev) }     // laptop screen: the presenter's app gets the key
    if ev.getIntegerValueField(.keyboardEventAutorepeat) != 0 { return nil }
    post(code == PGDN ? "/api/next" : "/api/prev")
    return nil
}
func startTap() -> Bool {
    let trusted = AXIsProcessTrusted()
    guard let t = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: trusted ? .defaultTap : .listenOnly,
                                    eventsOfInterest: CGEventMask(1 << CGEventType.keyDown.rawValue), callback: tapCB, userInfo: nil) else {
        log("clicker: no event tap (permission)"); return false
    }
    tapRef = t
    CFRunLoopAddSource(CFRunLoopGetMain(), CFMachPortCreateRunLoopSource(kCFAllocatorDefault, t, 0), .commonModes)
    CGEvent.tapEnable(tap: t, enable: true); log("clicker ready (swallow=\(trusted))"); return true
}

// ---------- app ----------
final class LEDView: NSView {
    let web: WKWebView; let mirror: Mirror; let mirrorView = NSView(); let cam: NativeCam; let camHost = NSView()
    init(web: WKWebView, mirror: Mirror, cam: NativeCam) {
        self.web = web; self.mirror = mirror; self.cam = cam; super.init(frame: .zero)
        wantsLayer = true; layer?.backgroundColor = NSColor.black.cgColor
        web.autoresizingMask = [.width, .height]; addSubview(web)
        camHost.wantsLayer = true; camHost.autoresizingMask = [.width, .height]; camHost.layer?.addSublayer(cam.box); addSubview(camHost)
        mirrorView.wantsLayer = true; mirrorView.layer = mirror.layer; mirrorView.autoresizingMask = [.width, .height]
        mirrorView.isHidden = true; addSubview(mirrorView)
    }
    required init?(coder: NSCoder) { fatalError() }
    override func layout() { super.layout(); web.frame = bounds; mirrorView.frame = bounds; camHost.frame = bounds; cam.layoutIn(camHost.bounds) }
}

final class App: NSObject, NSApplicationDelegate, WKNavigationDelegate {
    var led: NSWindow!, op: NSWindow!
    var ledWeb: WKWebView!, opWeb: WKWebView!, ledView: LEDView!
    let mirror = Mirror()
    let cam = NativeCam()
    var daemon: Process?
    var daemonUp = false, tapOK = false
    var sleepID: IOPMAssertionID = 0

    func webView(config: WKWebViewConfiguration? = nil) -> WKWebView {
        let c = config ?? WKWebViewConfiguration()
        c.mediaTypesRequiringUserActionForPlayback = []
        let w = WKWebView(frame: .zero, configuration: c); w.navigationDelegate = self
        w.setValue(false, forKey: "drawsBackground")
        return w
    }
    func webViewWebContentProcessDidTerminate(_ w: WKWebView) { log("web content crashed, reloading"); w.reload() }
    func webView(_ w: WKWebView, didFail n: WKNavigation!, withError e: Error) { retry(w) }
    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!, withError e: Error) { retry(w) }
    func retry(_ w: WKWebView) { DispatchQueue.main.asyncAfter(deadline: .now() + 1) { w.load(URLRequest(url: URL(string: w == self.ledWeb ? "\(BASE)/led?shell=1" : "\(BASE)/op")!)) } }

    func applicationDidFinishLaunching(_ n: Notification) {
        try? FileManager.default.createDirectory(atPath: LOG_DIR, withIntermediateDirectories: true)
        log("Event Runner starting, runner dir \(RUNNER_DIR)")
        buildMenu()
        IOPMAssertionCreateWithName(kIOPMAssertionTypePreventUserIdleDisplaySleep as CFString, IOPMAssertionLevel(kIOPMAssertionLevelOn), "Event Runner show" as CFString, &sleepID)
        ensureDaemon()

        ledWeb = webView(); ledView = LEDView(web: ledWeb, mirror: mirror, cam: cam)
        led = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 960, height: 540), styleMask: [.borderless], backing: .buffered, defer: false)
        led.contentView = ledView; led.backgroundColor = .black; led.isReleasedWhenClosed = false
        placeLED()

        opWeb = webView()
        op = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1320, height: 860), styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        op.title = "Event Runner"; op.contentView = opWeb; op.isReleasedWhenClosed = false; op.setFrameAutosaveName("EventRunnerOperator")
        if op.frame.origin == .zero { op.center() }
        op.makeKeyAndOrderFront(nil)

        ledWeb.load(URLRequest(url: URL(string: "\(BASE)/led?shell=1")!))
        opWeb.load(URLRequest(url: URL(string: "\(BASE)/op")!))

        if !AXIsProcessTrusted() {
            AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary)
        }
        if !CGPreflightScreenCaptureAccess() { CGRequestScreenCaptureAccess() }
        if AVCaptureDevice.authorizationStatus(for: .video) == .notDetermined { AVCaptureDevice.requestAccess(for: .video) { _ in } }
        tapOK = startTap()

        NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { _ in
            log("displays changed"); self.placeLED()
        }
        Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { _ in self.heartbeat() }
        NSApp.activate(ignoringOtherApps: true)
    }

    func placeLED() {
        if let s = ledScreen() {
            led.styleMask = [.borderless]
            led.level = .screenSaver
            led.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle, .fullScreenAuxiliary]
            led.ignoresMouseEvents = true; led.hasShadow = false
            led.setFrame(s.frame, display: true)
            log("LED on \(s.localizedName) \(Int(s.frame.width))x\(Int(s.frame.height))")
        } else {   // no LED plugged in: small preview window on the laptop
            led.styleMask = [.titled, .resizable, .miniaturizable]
            led.title = "LED preview (no external display)"
            led.level = .normal; led.collectionBehavior = []; led.ignoresMouseEvents = false
            let m = mainScreen().visibleFrame
            led.setFrame(NSRect(x: m.maxX - 660, y: m.minY + 20, width: 640, height: 360 + 28), display: true)
            led.contentAspectRatio = NSSize(width: 16, height: 9)
            log("no LED display, preview window")
        }
        led.orderFrontRegardless()
    }

    func ensureDaemon() {
        var r = URLRequest(url: URL(string: "\(BASE)/api/ping")!); r.timeoutInterval = 1
        URLSession.shared.dataTask(with: r) { d, _, _ in
            DispatchQueue.main.async {
                let up = d != nil
                if !up && (self.daemon == nil || !(self.daemon!.isRunning)) { self.spawnDaemon() }
                if up && !self.daemonUp { log("runnerd up") }
                self.daemonUp = up
            }
        }.resume()
    }
    func spawnDaemon() {
        let p = Process()
        let venv = "\(RUNNER_DIR)/.venv/bin/python"
        p.executableURL = URL(fileURLWithPath: FileManager.default.fileExists(atPath: venv) ? venv : "/usr/bin/python3")
        p.arguments = ["-u", "\(RUNNER_DIR)/runnerd.py"]; p.currentDirectoryURL = URL(fileURLWithPath: RUNNER_DIR)
        let logPath = "\(LOG_DIR)/runnerd.log"
        if !FileManager.default.fileExists(atPath: logPath) { FileManager.default.createFile(atPath: logPath, contents: nil) }
        if let h = FileHandle(forWritingAtPath: logPath) { h.seekToEndOfFile(); p.standardOutput = h; p.standardError = h }
        do { try p.run(); daemon = p; log("started runnerd pid \(p.processIdentifier)") } catch { log("runnerd failed: \(error)") }
    }

    func heartbeat() {
        ensureDaemon()
        if !tapOK { tapOK = startTap() }
        let s = ledScreen()
        post("/api/app", ["led": s != nil, "ledName": s?.localizedName ?? "", "ax": AXIsProcessTrusted(), "listen": tapOK,
                          "screen": CGPreflightScreenCaptureAccess(), "mirroring": mirror.running,
                          "devices": NativeCam.devices().map { ["id": $0.uniqueID, "name": $0.localizedName, "kind": NativeCam.kind($0)] },
                          "camstatus": cam.status, "centerStage": AVCaptureDevice.isCenterStageEnabled,
                          "camauth": AVCaptureDevice.authorizationStatus(for: .video) == .authorized]) { j in
            if let n = j?["native"] as? [String: Any] { self.applyCamera(n) }
            guard let mode = j?["mode"] as? String else { return }
            if mode != showMode { log("mode \(mode)") }
            showMode = mode
            if mode == "share" { self.mirror.start(); self.ledView.mirrorView.isHidden = false }
            else { self.ledView.mirrorView.isHidden = true; self.mirror.stop() }
        }
        if led.isVisible == false || (s != nil && led.frame != s!.frame) { placeLED() }
    }

    func applyCamera(_ n: [String: Any]) {
        cam.use(n["id"] as? String)
        cam.layout = (n["layout"] as? String) ?? "off"
        cam.zoom = CGFloat((n["zoom"] as? Double) ?? 1); cam.cx = CGFloat((n["cx"] as? Double) ?? 0.5); cam.cy = CGFloat((n["cy"] as? Double) ?? 0.5)
        if let cs = n["centerStage"] as? Bool { cam.setCenterStage(cs) }
        cam.layoutIn(ledView.camHost.bounds)
    }

    func buildMenu() {
        let main = NSMenu(), appItem = NSMenuItem(); main.addItem(appItem)
        let m = NSMenu()
        m.addItem(withTitle: "Show Operator Panel", action: #selector(showOp), keyEquivalent: "0")
        m.addItem(withTitle: "Reload Screens", action: #selector(reloadAll), keyEquivalent: "r")
        m.addItem(.separator())
        m.addItem(withTitle: "Quit Event Runner", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = m
        let editItem = NSMenuItem(); main.addItem(editItem)   // copy/paste in the panel's text fields
        let e = NSMenu(title: "Edit")
        e.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        e.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        e.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        e.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = e
        NSApp.mainMenu = main
    }
    @objc func showOp() { op.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true) }
    @objc func reloadAll() { ledWeb.reload(); opWeb.reload() }
    func applicationShouldHandleReopen(_ s: NSApplication, hasVisibleWindows f: Bool) -> Bool { showOp(); return true }
    func applicationShouldTerminateAfterLastWindowClosed(_ s: NSApplication) -> Bool { false }
    func applicationShouldTerminate(_ s: NSApplication) -> NSApplication.TerminateReply {
        let a = NSAlert(); a.messageText = "Quit Event Runner?"; a.informativeText = "The LED goes dark and the clicker stops."
        a.addButton(withTitle: "Keep running"); a.addButton(withTitle: "Quit")
        return a.runModal() == .alertSecondButtonReturn ? .terminateNow : .terminateCancel
    }
    func applicationWillTerminate(_ n: Notification) {
        mirror.stop(); daemon?.terminate(); IOPMAssertionRelease(sleepID); log("quit")
    }
}

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
