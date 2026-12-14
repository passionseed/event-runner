// Virtual LED: a fake 1920x1080 external display for testing Event Runner without an LED wall,
// plus a small window that shows what is on it. Quit with ⌘Q (the display disappears).
import Cocoa
import ScreenCaptureKit

let desc = CGVirtualDisplayDescriptor()
desc.queue = DispatchQueue.main
desc.name = "Virtual LED"
desc.maxPixelsWide = 1920; desc.maxPixelsHigh = 1080
desc.sizeInMillimeters = CGSize(width: 1600, height: 900)
desc.productID = 0x1234; desc.vendorID = 0x3456; desc.serialNum = 0x0001
let display = CGVirtualDisplay(descriptor: desc)
let settings = CGVirtualDisplaySettings()
settings.hiDPI = 0
settings.modes = [CGVirtualDisplayMode(width: 1920, height: 1080, refreshRate: 60)]
guard display.apply(settings) else { print("could not create the virtual display"); exit(1) }
let vid = display.displayID
print("Virtual LED display id \(vid)")

final class Viewer: NSObject, SCStreamOutput, SCStreamDelegate {
    let layer = CALayer(); var stream: SCStream?
    let q = DispatchQueue(label: "viewer")
    func start() {
        SCShareableContent.getExcludingDesktopWindows(false, onScreenWindowsOnly: false) { c, e in
            guard let c = c, let d = c.displays.first(where: { $0.displayID == vid }) else {
                print("viewer: no access (\(e?.localizedDescription ?? "display not listed yet")), retrying")
                DispatchQueue.main.asyncAfter(deadline: .now() + 1) { self.start() }; return
            }
            let cfg = SCStreamConfiguration(); cfg.width = 1920; cfg.height = 1080
            cfg.minimumFrameInterval = CMTime(value: 1, timescale: 30); cfg.showsCursor = true; cfg.pixelFormat = kCVPixelFormatType_32BGRA
            let s = SCStream(filter: SCContentFilter(display: d, excludingWindows: []), configuration: cfg, delegate: self)
            try? s.addStreamOutput(self, type: .screen, sampleHandlerQueue: self.q)
            s.startCapture { err in if let err = err { print("viewer: \(err.localizedDescription)") } else { print("viewer on") } }
            self.stream = s
        }
    }
    func stream(_ s: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of t: SCStreamOutputType) {
        guard t == .screen, let pb = CMSampleBufferGetImageBuffer(sb), let surf = CVPixelBufferGetIOSurface(pb)?.takeUnretainedValue() else { return }
        DispatchQueue.main.async { CATransaction.begin(); CATransaction.setDisableActions(true); self.layer.contents = surf; CATransaction.commit() }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let main = NSScreen.screens.first { ($0.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? CGDirectDisplayID) == CGMainDisplayID() } ?? NSScreen.screens[0]
let vf = main.visibleFrame
let win = NSWindow(contentRect: NSRect(x: vf.minX + 20, y: vf.minY + 20, width: 768, height: 432), styleMask: [.titled, .resizable, .miniaturizable], backing: .buffered, defer: false)
win.title = "Virtual LED (what the audience would see)"
win.contentAspectRatio = NSSize(width: 16, height: 9)
let v = NSView(); v.wantsLayer = true; v.layer?.backgroundColor = NSColor.black.cgColor
let viewer = Viewer(); viewer.layer.contentsGravity = .resizeAspect; viewer.layer.frame = v.bounds
viewer.layer.autoresizingMask = [.layerWidthSizable, .layerHeightSizable]; v.layer?.addSublayer(viewer.layer)
win.contentView = v; win.makeKeyAndOrderFront(nil)
let menu = NSMenu(); let item = NSMenuItem(); menu.addItem(item)
let sub = NSMenu(); sub.addItem(withTitle: "Quit Virtual LED", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q"); item.submenu = sub
app.mainMenu = menu
DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { viewer.start() }
app.activate(ignoringOtherApps: true)
withExtendedLifetime(display) { app.run() }
