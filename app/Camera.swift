// Native camera for the LED: Continuity Camera (iPhone), USB webcams or the built-in camera.
// Full quality straight to the LED, digital zoom and framing, Center Stage, and a small preview
// image for the operator panel and phones (the iPhone's own screen stays dark in Continuity mode).
import Cocoa
import AVFoundation
import CoreImage

final class NativeCam: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    let session = AVCaptureSession()
    let preview: AVCaptureVideoPreviewLayer
    let box = CALayer()                 // clips the zoomed picture
    var input: AVCaptureDeviceInput?
    let out = AVCaptureVideoDataOutput()
    let q = DispatchQueue(label: "native-cam")
    let ci = CIContext()
    var lastShot = Date.distantPast
    var deviceID: String?
    var layout = "off", zoom: CGFloat = 1, cx: CGFloat = 0.5, cy: CGFloat = 0.5
    var status = "off"

    override init() {
        preview = AVCaptureVideoPreviewLayer(session: session)
        super.init()
        preview.videoGravity = .resizeAspectFill
        box.masksToBounds = true; box.backgroundColor = NSColor.black.cgColor; box.isHidden = true
        box.addSublayer(preview)
        out.alwaysDiscardsLateVideoFrames = true
        out.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]
        out.setSampleBufferDelegate(self, queue: q)
        if session.canAddOutput(out) { session.addOutput(out) }
        AVCaptureDevice.centerStageControlMode = .cooperative
    }

    static func devices() -> [AVCaptureDevice] {
        AVCaptureDevice.DiscoverySession(deviceTypes: [.continuityCamera, .external, .builtInWideAngleCamera],
                                         mediaType: .video, position: .unspecified).devices
    }
    static func kind(_ d: AVCaptureDevice) -> String {
        d.deviceType == .continuityCamera || d.localizedName.contains("iPhone") ? "iphone" : d.deviceType == .external ? "usb" : "builtin"
    }

    /// Switch camera. Runs off the main thread: Continuity Camera can take a few seconds to wake.
    func use(_ id: String?) {
        guard id != deviceID else { return }
        deviceID = id; status = id == nil ? "off" : "starting"
        log("camera -> \(id ?? "off")")
        q.async {
            self.session.beginConfiguration()
            if let i = self.input { self.session.removeInput(i); self.input = nil }
            var ok = false
            if let id = id, let d = AVCaptureDevice(uniqueID: id), let i = try? AVCaptureDeviceInput(device: d), self.session.canAddInput(i) {
                self.session.addInput(i); self.input = i; ok = true
                self.session.sessionPreset = self.session.canSetSessionPreset(.hd1920x1080) ? .hd1920x1080 : .high
            }
            self.session.commitConfiguration()
            if ok && !self.session.isRunning { self.session.startRunning() }
            if !ok && self.session.isRunning { self.session.stopRunning() }
            DispatchQueue.main.async { self.status = ok ? "live" : (id == nil ? "off" : "unavailable") }
        }
    }

    func setCenterStage(_ on: Bool) {
        if AVCaptureDevice.isCenterStageEnabled != on { AVCaptureDevice.isCenterStageEnabled = on }
    }

    /// Place the picture on the LED: full screen or a corner, with digital zoom around (cx, cy).
    func layoutIn(_ b: CGRect) {
        CATransaction.begin(); CATransaction.setDisableActions(true)
        if layout == "pip" {
            let w = b.width * 0.3, h = w * 9 / 16
            box.frame = CGRect(x: b.maxX - w - b.width * 0.025, y: b.minY + b.height * 0.03, width: w, height: h); box.cornerRadius = h * 0.04
        } else { box.frame = b; box.cornerRadius = 0 }
        let z = max(1, min(4, zoom)), W = box.bounds.width * z, H = box.bounds.height * z
        var x = box.bounds.width / 2 - cx * W, y = box.bounds.height / 2 - (1 - cy) * H   // layers count y from the bottom
        x = min(0, max(box.bounds.width - W, x)); y = min(0, max(box.bounds.height - H, y))
        preview.frame = CGRect(x: x, y: y, width: W, height: H)
        box.isHidden = layout == "off" || input == nil
        CATransaction.commit()
    }

    /// Two small JPEGs a second for the panel preview.
    func captureOutput(_ o: AVCaptureOutput, didOutput sb: CMSampleBuffer, from c: AVCaptureConnection) {
        guard Date().timeIntervalSince(lastShot) > 0.5, let pb = CMSampleBufferGetImageBuffer(sb) else { return }
        lastShot = Date()
        var img = CIImage(cvPixelBuffer: pb)
        let s = 640 / img.extent.width; img = img.transformed(by: CGAffineTransform(scaleX: s, y: s))
        guard let cg = ci.createCGImage(img, from: img.extent),
              let jpg = NSBitmapImageRep(cgImage: cg).representation(using: .jpeg, properties: [.compressionFactor: 0.65]) else { return }
        var r = URLRequest(url: URL(string: BASE + "/api/campreview")!); r.httpMethod = "POST"; r.httpBody = jpg; r.timeoutInterval = 1
        URLSession.shared.dataTask(with: r).resume()
    }
}
