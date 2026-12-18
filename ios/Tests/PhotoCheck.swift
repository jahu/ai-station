import CoreImage
import Foundation

@main
struct PhotoCheck {
    static func main() throws {
        // Use the same versioned payload as the desktop pairing panel.
        let payload = "localune:1:https://pc.example.ts.net"
        let filter = CIFilter(name: "CIQRCodeGenerator")!
        filter.setValue(Data(payload.utf8), forKey: "inputMessage")
        let code = filter.outputImage!
        let white = CIImage(color: CIColor(red: 1, green: 1, blue: 1))
        let image = code.composited(over: white).cropped(to: code.extent.insetBy(dx: -6, dy: -6))
            .transformed(by: CGAffineTransform(scaleX: 12, y: 12))
        let file = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".png")
        defer { try? FileManager.default.removeItem(at: file) }
        let context = CIContext(options: [.useSoftwareRenderer: true])
        try context.writePNGRepresentation(of: image, to: file, format: .RGBA8,
                                           colorSpace: CGColorSpaceCreateDeviceRGB())
        let value = QRPhoto.decode(file)
        precondition(value == payload)
        precondition(Station(value!, qr: true)?.id == "https://pc.example.ts.net")
        try Data("invalid".utf8).write(to: file)
        precondition(QRPhoto.decode(file) == nil)
        print("PASS local QR image detection and invalid input")
    }
}
