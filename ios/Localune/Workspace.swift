import SwiftUI
import WebKit

final class NoRedirect: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

extension Station {
    func ready() async throws -> Bool {
        struct Health: Decodable { let status: String; let version: String }
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForResource = 10
        config.httpShouldSetCookies = false
        let session = URLSession(configuration: config, delegate: NoRedirect(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        let (bytes, response) = try await session.bytes(from: origin.appendingPathComponent("api/health"))
        guard (response as? HTTPURLResponse)?.statusCode == 200 else { return false }
        var data = Data()
        for try await byte in bytes {
            guard data.count < 4096 else { return false }
            data.append(byte)
        }
        let health = try JSONDecoder().decode(Health.self, from: data)
        return health.status == "ok" && !health.version.isEmpty
    }
}

struct Workspace: UIViewRepresentable {
    let station: Station
    let failed: () -> Void
    let blocked: () -> Void

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        let view = WKWebView(frame: .zero, configuration: config)
        view.navigationDelegate = context.coordinator
        view.uiDelegate = context.coordinator
        view.allowsBackForwardNavigationGestures = true
        view.load(URLRequest(url: station.origin))
        return view
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {}

    static func dismantleUIView(_ view: WKWebView, coordinator: Coordinator) {
        view.navigationDelegate = nil
        view.uiDelegate = nil
        view.stopLoading()
    }

    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate {
        let parent: Workspace
        init(_ parent: Workspace) { self.parent = parent }

        func webView(_ view: WKWebView, decidePolicyFor action: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            guard let url = action.request.url, parent.station.accepts(url), action.targetFrame != nil else {
                decisionHandler(.cancel)
                if action.navigationType == .linkActivated { parent.blocked() }
                return
            }
            decisionHandler(.allow)
        }

        func webView(_ view: WKWebView, decidePolicyFor response: WKNavigationResponse,
                     decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
            guard let url = response.response.url, parent.station.accepts(url), response.canShowMIMEType,
                  (response.response as? HTTPURLResponse)?.statusCode ?? 500 < 400 else {
                decisionHandler(.cancel)
                if response.isForMainFrame { parent.failed() }
                return
            }
            decisionHandler(.allow)
        }

        func webView(_ view: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            if (error as NSError).code != NSURLErrorCancelled { parent.failed() }
        }

        func webView(_ view: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            if (error as NSError).code != NSURLErrorCancelled { parent.failed() }
        }

        func webViewWebContentProcessDidTerminate(_ view: WKWebView) { parent.failed() }

        func webView(_ view: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                     initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                     decisionHandler: @escaping (WKPermissionDecision) -> Void) {
            decisionHandler(.deny)
        }
    }
}
