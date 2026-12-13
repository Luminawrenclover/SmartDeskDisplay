import AppKit
import ApplicationServices
import AVFoundation
import CoreGraphics
import CoreImage
import CoreMedia
import CoreMediaIO
import Foundation
import ImageIO
import Vision
import ScreenCaptureKit

// Read a video frame instead of invoking the system screenshot action. In
// iPhone Mirroring that action can be forwarded to the phone's foreground app.
@available(macOS 12.3, *)
final class WindowFrameReader: NSObject, SCStreamOutput {
    let ready = DispatchSemaphore(value: 0)
    private let lock = NSLock()
    private(set) var image: CGImage?

    func waitForFrame() -> DispatchTimeoutResult {
        ready.wait(timeout: .now() + 4)
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer buffer: CMSampleBuffer,
                of type: SCStreamOutputType) {
        guard type == .screen, buffer.isValid,
              let attachments = CMSampleBufferGetSampleAttachmentsArray(buffer, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]],
              let status = attachments.first?[.status] as? Int,
              status == SCFrameStatus.complete.rawValue,
              let pixels = CMSampleBufferGetImageBuffer(buffer) else { return }
        lock.lock()
        defer { lock.unlock() }
        guard image == nil else { return }
        let frame = CIImage(cvPixelBuffer: pixels)
        image = CIContext().createCGImage(frame, from: frame.extent)
        if image != nil { ready.signal() }
    }
}

@available(macOS 14.2, *)
func grabWindowFrame(windowID: CGWindowID, outputPath: String) -> Never {
    // Initialize the CLI process's WindowServer connection on the main thread.
    _ = NSApplication.shared
    Task.detached {
        do {
            let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
            guard let window = content.windows.first(where: { $0.windowID == windowID }) else {
                throw NSError(domain: "WindowCapture", code: 1, userInfo: [NSLocalizedDescriptionKey: "window no longer available"])
            }
            let filter = SCContentFilter(desktopIndependentWindow: window)
            let config = SCStreamConfiguration()
            config.width = max(1, Int(window.frame.width * CGFloat(filter.pointPixelScale)))
            config.height = max(1, Int(window.frame.height * CGFloat(filter.pointPixelScale)))
            config.showsCursor = false
            config.ignoreShadowsSingleWindow = true
            config.queueDepth = 2
            config.pixelFormat = kCVPixelFormatType_32BGRA
            let reader = WindowFrameReader()
            let stream = SCStream(filter: filter, configuration: config, delegate: nil)
            try stream.addStreamOutput(reader, type: .screen, sampleHandlerQueue: DispatchQueue(label: "smartdesk.window.frame"))
            try await stream.startCapture()
            let result = reader.waitForFrame()
            try await stream.stopCapture()
            guard result == .success, let image = reader.image,
                  let dest = CGImageDestinationCreateWithURL(URL(fileURLWithPath: outputPath) as CFURL, "public.png" as CFString, 1, nil) else {
                throw NSError(domain: "WindowCapture", code: 2, userInfo: [NSLocalizedDescriptionKey: "no complete window frame received"])
            }
            CGImageDestinationAddImage(dest, image, nil)
            guard CGImageDestinationFinalize(dest) else {
                throw NSError(domain: "WindowCapture", code: 3, userInfo: [NSLocalizedDescriptionKey: "cannot write window frame"])
            }
            emit(["status": "ok", "path": outputPath, "width": image.width, "height": image.height])
            exit(0)
        } catch {
            emit(["status": "error", "message": "window frame capture failed: \(error.localizedDescription)"])
            exit(25)
        }
    }
    dispatchMain()
}

struct TextItem: Codable {
    let text: String
    let confidence: Float
    let x: Double
    let y: Double
    let width: Double
    let height: Double
}

func emit(_ object: Any) {
    guard JSONSerialization.isValidJSONObject(object),
          let data = try? JSONSerialization.data(withJSONObject: object, options: []),
          let output = String(data: data, encoding: .utf8) else {
        fputs("{\"status\":\"error\",\"message\":\"json encoding failed\"}\n", stderr)
        exit(2)
    }
    print(output)
}

func findWindows(_ fragment: String) {
    let options: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
    let raw = CGWindowListCopyWindowInfo(options, kCGNullWindowID) as? [[String: Any]] ?? []
    var windows: [[String: Any]] = []
    for window in raw {
        let owner = window[kCGWindowOwnerName as String] as? String ?? ""
        let title = window[kCGWindowName as String] as? String ?? ""
        guard owner.localizedCaseInsensitiveContains(fragment) ||
              title.localizedCaseInsensitiveContains(fragment) else { continue }
        windows.append([
            "id": window[kCGWindowNumber as String] ?? 0,
            "owner": owner,
            "title": title,
            "bounds": window[kCGWindowBounds as String] ?? [:]
        ])
    }
    emit(["status": "ok", "windows": windows])
}

func findIPhoneWindowBounds() -> CGRect? {
    let options: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
    let raw = CGWindowListCopyWindowInfo(options, kCGNullWindowID) as? [[String: Any]] ?? []
    var bestMatch: CGRect? = nil
    var bestHeight: Double = 0
    for window in raw {
        let owner = window[kCGWindowOwnerName as String] as? String ?? ""
        guard owner.localizedCaseInsensitiveContains("iPhone Mirroring") ||
              owner.localizedCaseInsensitiveContains("iPhone镜像") else { continue }
        if let bounds = window[kCGWindowBounds as String] as? [String: Any],
           let x = bounds["X"] as? Double,
           let y = bounds["Y"] as? Double,
           let w = bounds["Width"] as? Double,
           let h = bounds["Height"] as? Double,
           h > 200,
           h > bestHeight {
            bestHeight = h
            bestMatch = CGRect(x: x, y: y, width: w, height: h)
        }
    }
    return bestMatch
}

func runAppleScript(_ script: String) -> String? {
    guard let appleScript = NSAppleScript(source: script) else {
        return "failed to compile AppleScript"
    }
    var error: NSDictionary?
    appleScript.executeAndReturnError(&error)
    if let err = error {
        return (err[NSAppleScript.errorMessage] as? String) ?? err.description
    }
    return nil
}

func activateIPhoneWindow() -> String? {
    return runAppleScript("tell application \"iPhone Mirroring\" to activate")
}

func screenPointFromNorm(bounds: CGRect, normX: Double, normY: Double) -> CGPoint {
    let clampedX = min(1.0, max(0.0, normX))
    let clampedY = min(1.0, max(0.0, normY))
    // In macOS Sequoia, the iPhone Mirroring window bounds correspond directly to the phone screen
    let sx = bounds.origin.x + clampedX * bounds.size.width
    let sy = bounds.origin.y + clampedY * bounds.size.height
    return CGPoint(x: sx, y: sy)
}

func clickWindow(normX: Double, normY: Double, clicks: Int = 1) {
    guard let bounds = findIPhoneWindowBounds() else {
        emit(["status": "error", "message": "cannot find iPhone Mirroring window"])
        exit(10)
    }
    if let err = activateIPhoneWindow() {
        emit(["status": "error", "message": "activate failed: \(err)"])
        exit(10)
    }
    usleep(45000)
    let pt = screenPointFromNorm(bounds: bounds, normX: normX, normY: normY)
    let src = CGEventSource(stateID: .hidSystemState)
    let move = CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: .left)
    move?.post(tap: .cghidEventTap)
    usleep(20000)

    let clickCount = max(1, min(2, clicks))
    for i in 1...clickCount {
        let down = CGEvent(mouseEventSource: src, mouseType: .leftMouseDown, mouseCursorPosition: pt, mouseButton: .left)
        let up = CGEvent(mouseEventSource: src, mouseType: .leftMouseUp, mouseCursorPosition: pt, mouseButton: .left)
        down?.setIntegerValueField(.mouseEventClickState, value: Int64(i))
        up?.setIntegerValueField(.mouseEventClickState, value: Int64(i))
        down?.post(tap: .cghidEventTap)
        usleep(45000)
        up?.post(tap: .cghidEventTap)
        usleep(35000)
    }

    emit([
        "status": "ok",
        "action": clickCount > 1 ? "double_click" : "click",
        "norm_x": normX,
        "norm_y": normY,
        "screen_x": pt.x,
        "screen_y": pt.y
    ])
}

func dragWindow(x1: Double, y1: Double, x2: Double, y2: Double, durationMs: Int = 320) {
    guard let bounds = findIPhoneWindowBounds() else {
        emit(["status": "error", "message": "cannot find iPhone Mirroring window"])
        exit(11)
    }
    if let err = activateIPhoneWindow() {
        emit(["status": "error", "message": "activate failed: \(err)"])
        exit(11)
    }
    usleep(35000)
    let pt1 = screenPointFromNorm(bounds: bounds, normX: x1, normY: y1)
    let pt2 = screenPointFromNorm(bounds: bounds, normX: x2, normY: y2)
    let src = CGEventSource(stateID: .hidSystemState)
    
    let move = CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: pt1, mouseButton: .left)
    let down = CGEvent(mouseEventSource: src, mouseType: .leftMouseDown, mouseCursorPosition: pt1, mouseButton: .left)
    move?.post(tap: .cghidEventTap)
    usleep(20000)
    down?.post(tap: .cghidEventTap)
    usleep(30000)
    
    let steps = max(12, durationMs / 18)
    let delay = UInt32(max(5000, (durationMs * 1000) / steps))
    for i in 1...steps {
        let t = Double(i) / Double(steps)
        let cx = pt1.x + (pt2.x - pt1.x) * t
        let cy = pt1.y + (pt2.y - pt1.y) * t
        let drag = CGEvent(mouseEventSource: src, mouseType: .leftMouseDragged, mouseCursorPosition: CGPoint(x: cx, y: cy), mouseButton: .left)
        drag?.post(tap: .cghidEventTap)
        usleep(delay)
    }
    
    let up = CGEvent(mouseEventSource: src, mouseType: .leftMouseUp, mouseCursorPosition: pt2, mouseButton: .left)
    up?.post(tap: .cghidEventTap)
    usleep(25000)
    
    emit([
        "status": "ok",
        "action": "drag",
        "x1": x1,
        "y1": y1,
        "x2": x2,
        "y2": y2
    ])
}

func typeWindow(text: String, replaceExisting: Bool = false) {
    if let err = activateIPhoneWindow() {
        emit(["status": "error", "message": "activate failed: \(err)"])
        exit(13)
    }
    usleep(60000)
    let pasteboard = NSPasteboard.general
    // Preserve images, rich text and all other clipboard types as well as plain text.
    let previousItems: [NSPasteboardItem] = (pasteboard.pasteboardItems ?? []).map { source in
        let copy = NSPasteboardItem()
        for type in source.types {
            if let data = source.data(forType: type) {
                copy.setData(data, forType: type)
            }
        }
        return copy
    }
    pasteboard.clearContents()
    pasteboard.setString(text, forType: .string)
    let injectedChangeCount = pasteboard.changeCount
    // 等待 macOS 与 iPhone Mirroring 完成剪贴板同步，避免粘贴出旧内容或空白
    usleep(90000)

    let pasteBlock: String
    if replaceExisting {
        pasteBlock = """
        tell application "System Events"
            keystroke "a" using command down
            delay 0.06
            key code 51
            delay 0.08
            keystroke "v" using command down
        end tell
        """
    } else {
        pasteBlock = """
        tell application "System Events"
            keystroke "v" using command down
        end tell
        """
    }

    let script = "tell application \"iPhone Mirroring\" to activate\ndelay 0.06\n\(pasteBlock)"
    let scriptErr = runAppleScript(script)
    // 给 iPhone 侧充足时间消费粘贴事件后再恢复系统剪贴板
    usleep(450000)
    // Do not overwrite a new copy made by the user while the paste was in flight.
    if pasteboard.changeCount == injectedChangeCount {
        pasteboard.clearContents()
        if !previousItems.isEmpty {
            pasteboard.writeObjects(previousItems)
        }
    }
    if let err = scriptErr {
        emit(["status": "error", "message": "type failed: \(err)"])
        exit(13)
    }

    emit([
        "status": "ok",
        "action": replaceExisting ? "replace_type" : "type",
        "text": text
    ])
}

func keyWindow(name: String) {
    if let err = activateIPhoneWindow() {
        emit(["status": "error", "message": "activate failed: \(err)"])
        exit(12)
    }
    usleep(40000)
    let lower = name.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
    let command: String
    switch lower {
    case "return", "enter":
        command = "key code 36"
    case "space":
        command = "key code 49"
    case "backspace", "delete":
        command = "key code 51"
    case "escape", "esc", "back":
        command = "key code 53"
    case "tab":
        command = "key code 48"
    case "up":
        command = "key code 126"
    case "down":
        command = "key code 125"
    case "left":
        command = "key code 123"
    case "right":
        command = "key code 124"
    case "select_all", "cmd+a":
        command = "keystroke \"a\" using command down"
    case "copy", "cmd+c":
        command = "keystroke \"c\" using command down"
    case "paste", "cmd+v":
        command = "keystroke \"v\" using command down"
    case "home", "cmd+h":
        command = "keystroke \"1\" using command down"
    case "app_switcher", "multitask":
        command = "keystroke \"2\" using command down"
    case "spotlight", "cmd+space":
        command = "keystroke \"3\" using command down"
    default:
        emit(["status": "error", "message": "unsupported key: \(name)"])
        exit(12)
    }
    let script = "tell application \"iPhone Mirroring\" to activate\ndelay 0.05\ntell application \"System Events\" to \(command)"
    if let err = runAppleScript(script) {
        emit(["status": "error", "message": "key failed: \(err)"])
        exit(12)
    }
    emit(["status": "ok", "action": "key", "name": lower])
}

func recognizeText(path: String) {
    let url = URL(fileURLWithPath: path)
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
        emit(["status": "error", "message": "cannot read image"])
        exit(3)
    }

    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = true
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    request.minimumTextHeight = 0.008

    do {
        let handler = VNImageRequestHandler(cgImage: image, options: [:])
        try handler.perform([request])
    } catch {
        emit(["status": "error", "message": "vision OCR failed: \(error.localizedDescription)"])
        exit(4)
    }

    let pixelWidth = Double(image.width)
    let pixelHeight = Double(image.height)
    var items: [[String: Any]] = []
    for observation in request.results ?? [] {
        guard let candidate = observation.topCandidates(1).first else { continue }
        let box = observation.boundingBox
        let x = box.minX * pixelWidth
        let y = (1.0 - box.maxY) * pixelHeight
        items.append([
            "text": candidate.string,
            "confidence": candidate.confidence,
            "x": x,
            "y": y,
            "width": box.width * pixelWidth,
            "height": box.height * pixelHeight
        ])
    }
    items.sort { lhs, rhs in
        let ly = lhs["y"] as? Double ?? 0
        let ry = rhs["y"] as? Double ?? 0
        let lb = Int((ly / 6.0).rounded())
        let rb = Int((ry / 6.0).rounded())
        if lb != rb { return lb < rb }
        let lx = lhs["x"] as? Double ?? 0
        let rx = rhs["x"] as? Double ?? 0
        if lx != rx { return lx < rx }
        return ly < ry
    }
    emit([
        "status": "ok",
        "image_width": pixelWidth,
        "image_height": pixelHeight,
        "items": items
    ])
}

func listAllWindows() {
    let options: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
    let raw = CGWindowListCopyWindowInfo(options, kCGNullWindowID) as? [[String: Any]] ?? []
    var windows: [[String: Any]] = []
    for window in raw {
        let owner = window[kCGWindowOwnerName as String] as? String ?? ""
        let title = window[kCGWindowName as String] as? String ?? ""
        let bounds = window[kCGWindowBounds as String] as? [String: Any] ?? [:]
        let h = bounds["Height"] as? Double ?? 0
        if h < 180 { continue }
        windows.append([
            "id": window[kCGWindowNumber as String] ?? 0,
            "owner": owner,
            "title": title,
            "bounds": bounds,
        ])
    }
    emit(["status": "ok", "windows": windows])
}

func enableCoreMediaIOiOSScreenCapture() {
    var prop = CMIOObjectPropertyAddress(
        mSelector: CMIOObjectPropertySelector(kCMIOHardwarePropertyAllowScreenCaptureDevices),
        mScope: CMIOObjectPropertyScope(kCMIOObjectPropertyScopeGlobal),
        mElement: CMIOObjectPropertyElement(kCMIOObjectPropertyElementMain)
    )
    var allow: UInt32 = 1
    CMIOObjectSetPropertyData(
        CMIOObjectID(kCMIOObjectSystemObject),
        &prop,
        0,
        nil,
        UInt32(MemoryLayout<UInt32>.size),
        &allow
    )
}

func findUSBiOSScreenDevices() -> [AVCaptureDevice] {
    enableCoreMediaIOiOSScreenCapture()
    let muxed = AVCaptureDevice.DiscoverySession(
        deviceTypes: [.external],
        mediaType: .muxed,
        position: .unspecified
    ).devices
    let filteredMuxed = muxed.filter { dev in
        let n = dev.localizedName
        return !n.contains("相机") && !n.localizedCaseInsensitiveContains("Camera")
    }
    if !filteredMuxed.isEmpty {
        return filteredMuxed
    }
    let video = AVCaptureDevice.DiscoverySession(
        deviceTypes: [.external],
        mediaType: .video,
        position: .unspecified
    ).devices
    return video.filter { dev in
        let n = dev.localizedName
        let isIOS = n.localizedCaseInsensitiveContains("iPhone") || n.localizedCaseInsensitiveContains("iPad")
        let isContinuityCam = n.contains("的相机") || n.localizedCaseInsensitiveContains("Desk View")
        return isIOS && !isContinuityCam
    }
}

func listUSBDevices() {
    let devices = findUSBiOSScreenDevices().map { dev in
        [
            "id": dev.uniqueID,
            "name": dev.localizedName,
            "model": dev.modelID,
        ]
    }
    emit(["status": "ok", "devices": devices])
}

final class FrameGrabberDelegate: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate, @unchecked Sendable {
    let semaphore = DispatchSemaphore(value: 0)
    let lock = NSLock()
    var saved = false
    var width = 0
    var height = 0
    var errorMsg: String?
    let outputPath: String
    private let ciContext = CIContext()

    init(outputPath: String) {
        self.outputPath = outputPath
    }

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        lock.lock()
        let alreadySaved = saved
        lock.unlock()
        if alreadySaved { return }

        guard let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        let ciImage = CIImage(cvPixelBuffer: pixelBuffer)
        let extent = ciImage.extent
        guard let cgImage = ciContext.createCGImage(ciImage, from: extent) else {
            lock.lock()
            if !saved {
                errorMsg = "failed to create CGImage from USB frame"
                saved = true
                semaphore.signal()
            }
            lock.unlock()
            return
        }

        let url = URL(fileURLWithPath: outputPath) as CFURL
        guard let dest = CGImageDestinationCreateWithURL(url, "public.png" as CFString, 1, nil) else {
            lock.lock()
            if !saved {
                errorMsg = "failed to create PNG destination"
                saved = true
                semaphore.signal()
            }
            lock.unlock()
            return
        }
        CGImageDestinationAddImage(dest, cgImage, nil)
        let ok = CGImageDestinationFinalize(dest)

        lock.lock()
        if !saved {
            if ok {
                width = cgImage.width
                height = cgImage.height
            } else {
                errorMsg = "failed to write PNG"
            }
            saved = true
            semaphore.signal()
        }
        lock.unlock()
    }
}

func grabUSBFrame(outputPath: String) {
    let devices = findUSBiOSScreenDevices()
    guard let device = devices.first else {
        emit(["status": "error", "message": "未检测到通过 USB 数据线连接的 iPhone 屏幕流（请确认用数据线连 Mac 并在手机点「信任此电脑」）"])
        exit(20)
    }

    let session = AVCaptureSession()
    do {
        let input = try AVCaptureDeviceInput(device: device)
        if session.canAddInput(input) {
            session.addInput(input)
        } else {
            emit(["status": "error", "message": "cannot add USB iPhone capture input"])
            exit(21)
        }
    } catch {
        emit(["status": "error", "message": "USB capture input error: \(error.localizedDescription)"])
        exit(21)
    }

    let output = AVCaptureVideoDataOutput()
    output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: Int(kCVPixelFormatType_32BGRA)]
    output.alwaysDiscardsLateVideoFrames = true

    let delegate = FrameGrabberDelegate(outputPath: outputPath)
    let queue = DispatchQueue(label: "smartdesk.usb.grab")
    output.setSampleBufferDelegate(delegate, queue: queue)
    guard session.canAddOutput(output) else {
        emit(["status": "error", "message": "cannot add video data output"])
        exit(22)
    }
    session.addOutput(output)
    session.startRunning()
    let waitResult = delegate.semaphore.wait(timeout: .now() + 4.5)
    session.stopRunning()

    if waitResult == .timedOut {
        emit(["status": "error", "message": "USB iPhone 屏幕帧抓取超时（请确认手机已解锁并保持屏幕点亮）"])
        exit(23)
    }
    if let err = delegate.errorMsg {
        emit(["status": "error", "message": err])
        exit(24)
    }
    emit([
        "status": "ok",
        "device": device.localizedName,
        "path": outputPath,
        "width": delegate.width,
        "height": delegate.height,
    ])
}

let args = CommandLine.arguments
if args.count >= 4 && args[1] == "--window-frame", let windowID = UInt32(args[2]) {
    if #available(macOS 14.2, *) {
        grabWindowFrame(windowID: windowID, outputPath: args[3])
    } else {
        emit(["status": "error", "message": "window frame capture requires macOS 14.2 or later"])
        exit(25)
    }
} else if args.count >= 3 && args[1] == "--windows" {
    findWindows(args[2])
} else if args.count >= 2 && args[1] == "--all-windows" {
    listAllWindows()
} else if args.count >= 2 && args[1] == "--usb-devices" {
    listUSBDevices()
} else if args.count >= 3 && args[1] == "--usb-grab" {
    grabUSBFrame(outputPath: args[2])
} else if args.count >= 3 && args[1] == "--ocr" {
    recognizeText(path: args[2])
} else if args.count >= 4 && args[1] == "--click" {
    let nx = Double(args[2]) ?? 0.5
    let ny = Double(args[3]) ?? 0.5
    clickWindow(normX: nx, normY: ny, clicks: 1)
} else if args.count >= 4 && args[1] == "--double-click" {
    let nx = Double(args[2]) ?? 0.5
    let ny = Double(args[3]) ?? 0.5
    clickWindow(normX: nx, normY: ny, clicks: 2)
} else if args.count >= 6 && args[1] == "--drag" {
    let x1 = Double(args[2]) ?? 0.5
    let y1 = Double(args[3]) ?? 0.5
    let x2 = Double(args[4]) ?? 0.5
    let y2 = Double(args[5]) ?? 0.5
    let dur = args.count >= 7 ? (Int(args[6]) ?? 320) : 320
    dragWindow(x1: x1, y1: y1, x2: x2, y2: y2, durationMs: dur)
} else if args.count >= 3 && args[1] == "--type" {
    typeWindow(text: args[2], replaceExisting: false)
} else if args.count >= 3 && args[1] == "--replace-type" {
    typeWindow(text: args[2], replaceExisting: true)
} else if args.count >= 3 && args[1] == "--key" {
    keyWindow(name: args[2])
} else {
    fputs("usage: iphone_vision [--windows <name> | --all-windows | --usb-devices | --usb-grab <path> | --ocr <path> | --click <x> <y> | --double-click <x> <y> | --drag <x1> <y1> <x2> <y2> [dur] | --type <text> | --replace-type <text> | --key <name>]\n", stderr)
    exit(1)
}
