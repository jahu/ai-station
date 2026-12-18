import UniformTypeIdentifiers
import PhotosUI
import SwiftUI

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
                let value = url.flatMap(QRPhoto.decode)
                DispatchQueue.main.async { self.finish(value ?? "") }
            }
        }
    }
}
