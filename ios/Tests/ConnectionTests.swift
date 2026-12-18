import Network
import XCTest

#if targetEnvironment(simulator)
/// Disposable LAN fixture on the simulator host. Never serve files, credentials
/// or any real API. Only clients on the exact same IP may reach the fixture.
private final class Fixture {
    let queue = DispatchQueue(label: "Localune.ConnectionTests")
    let listener: NWListener
    let address: IPv4Address

    init() throws {
        var list: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&list) == 0, let first = list else { throw URLError(.notConnectedToInternet) }
        defer { freeifaddrs(first) }
        var host: IPv4Address?
        for node in sequence(first: first, next: { $0.pointee.ifa_next }) {
            guard let socket = node.pointee.ifa_addr, socket.pointee.sa_family == AF_INET else { continue }
            let bytes = socket.withMemoryRebound(to: sockaddr_in.self, capacity: 1) {
                withUnsafeBytes(of: $0.pointee.sin_addr) { Data($0) }
            }
            if bytes[0] == 10 || (bytes[0] == 172 && (16...31).contains(bytes[1])) ||
                (bytes[0] == 192 && bytes[1] == 168) {
                host = IPv4Address(bytes)
                break
            }
        }
        address = try XCTUnwrap(host, "A private IPv4 interface is required")
        let settings = NWParameters.tcp
        settings.requiredLocalEndpoint = .hostPort(host: .ipv4(address), port: .any)
        listener = try NWListener(using: settings)
        listener.newConnectionHandler = { [weak self] connection in
            guard let self, case .hostPort(.ipv4(let remote), _) = connection.endpoint,
                  remote.rawValue == self.address.rawValue else { connection.cancel(); return }
            connection.start(queue: self.queue)
            self.read(connection, Data())
        }
    }

    private func read(_ connection: NWConnection, _ input: Data) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 8192) { [weak self] bytes, _, end, error in
            guard let self, let bytes, error == nil, input.count + bytes.count <= 8192 else {
                connection.cancel()
                return
            }
            let data = input + bytes
            let request = String(decoding: data, as: UTF8.self)
            guard request.contains("\r\n\r\n") else {
                if end { connection.cancel() } else { self.read(connection, data) }
                return
            }
            let body: String
            var type = "text/html"
            if request.hasPrefix("GET /api/health ") {
                type = "application/json"
                body = #"{"status":"ok","version":"fixture"}"#
            } else if request.hasPrefix("GET / ") {
                body = """
                <meta name="viewport" content="width=device-width">
                <button onclick="localStorage.setItem('test','yes'); location.reload()">Start test</button>
                <a href="https://example.invalid/">Outside station</a>
                <script>document.write(localStorage.test === 'yes' ? 'Saved session' : 'New session')</script>
                """
            } else { connection.cancel(); return }
            let response = "HTTP/1.1 200 OK\r\nContent-Type: \(type)\r\nCache-Control: no-store\r\n" +
                "Content-Length: \(body.utf8.count)\r\nConnection: close\r\n\r\n" + body
            connection.send(content: Data(response.utf8), completion: .contentProcessed { _ in connection.cancel() })
        }
    }
}

final class ConnectionTests: XCTestCase {
    @MainActor
    func testConnectReconnectAndForget() throws {
        continueAfterFailure = false
        let fixture = try Fixture()
        let ready = expectation(description: "Fixture is listening")
        fixture.listener.stateUpdateHandler = { if case .ready = $0 { ready.fulfill() } }
        fixture.listener.start(queue: fixture.queue)
        defer { fixture.listener.cancel() }
        wait(for: [ready], timeout: 10)
        let port = try XCTUnwrap(fixture.listener.port)
        let origin = "http://\(fixture.address):\(port)"
        let app = XCUIApplication()
        app.launchArguments = ["-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launch()
        func tap(_ element: XCUIElement) {
            XCTAssertTrue(element.waitForExistence(timeout: 12))
            element.tap()
        }
        func enterAddress() {
            let input = app.textFields.firstMatch
            tap(input)
            input.typeText(origin)
            tap(app.buttons["Use address"])
            tap(app.alerts.buttons["Connect"])
        }
        func expectSession(_ text: String) {
            XCTAssertTrue(app.webViews.staticTexts[text].waitForExistence(timeout: 20))
        }
        enterAddress()
        expectSession("New session")
        tap(app.webViews.buttons["Start test"])
        expectSession("Saved session")
        tap(app.webViews.links["Outside station"])
        tap(app.alerts.buttons["OK"])
        app.terminate()
        app.launch()
        tap(app.buttons["Reconnect"])
        tap(app.alerts.buttons["Connect"])
        expectSession("Saved session")
        tap(app.buttons[origin])
        tap(app.buttons["Forget computer"])
        tap(app.alerts.buttons["Forget"])
        enterAddress()
        expectSession("New session")
    }
}
#endif
