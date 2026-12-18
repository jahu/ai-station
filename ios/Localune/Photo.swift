import UniformTypeIdentifiers
import ImageIO
import PhotosUI
import SwiftUI
import Vision

/// Ask the system picker for only the selected image. Never read the photo library.
struct PhotoCodePicker: UIViewControllerRepresentable {
    let finish: (String?) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(finish) }
    func makeUIViewController(context: Context) -> PHPickerViewController {
        var config = PHPickerConfiguration()
        config.filter = .images
        config.selectionLimit = 1
        let picker = PHPickerViewController(configuration: config)
        picker.delegate = context.coordinator
        return picker
    }
    func updateUIViewController(_ picker: PHPickerViewController, context: Context) {}

    final class Coordinator: NSObject, PHPickerViewControllerDelegate {
        let finish: (String?) -> Void
        init(_ finish: @escaping (String?) -> Void) { self.finish = finish }

        func picker(_ picker: PHPickerViewController, didFinishPicking results: [PHPickerResult]) {
            guard let item = results.first?.itemProvider else { finish(nil); return }
            item.loadFileRepresentation(forTypeIdentifier: UTType.image.identifier) { url, _ in
                let value = url.flatMap(Self.decode)
                DispatchQueue.main.async { self.finish(value ?? "") }
            }
        }

        static func decode(_ url: URL) -> String? {
            guard let size = try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize,
                  size > 0, size <= 32 * 1024 * 1024,
                  let source = CGImageSourceCreateWithURL(url as CFURL, nil) else { return nil }
            let options: [CFString: Any] = [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: 1800
            ]
            guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { return nil }
            let request = VNDetectBarcodesRequest()
            request.symbologies = [.qr]
            do { try VNImageRequestHandler(cgImage: image, options: [:]).perform([request]) }
            catch { return nil }
            guard let results = request.results, results.count == 1 else { return nil }
            return results[0].payloadStringValue
        }
    }
}
