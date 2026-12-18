import Foundation

/// A QR carries a bare origin only. It never authenticates the person scanning it.
struct Station: Equatable, Identifiable {
    let origin: URL
    var id: String { origin.absoluteString }
    var encrypted: Bool { origin.scheme == "https" }

    init?(_ input: String, qr: Bool = false) {
        let prefix = "localune:1:"
        guard input.utf8.count <= 300, !qr || input.hasPrefix(prefix) else { return nil }
        var value = qr ? String(input.dropFirst(prefix.count)) : input.trimmingCharacters(in: .whitespacesAndNewlines)
        if value.hasSuffix("/") { value.removeLast() }
        guard value.utf8.allSatisfy({ $0 >= 33 && $0 <= 126 }),
              let parts = URLComponents(string: value),
              let scheme = parts.scheme, ["http", "https"].contains(scheme),
              let host = parts.host, host.count <= 253,
              parts.port.map({ (1...65535).contains($0) }) ?? true else { return nil }
        let base = scheme + "://" + host
        guard value == base + (parts.port.map { ":\($0)" } ?? "") else { return nil }
        let labels = host.components(separatedBy: ".")
        if scheme == "https" && host.hasSuffix(".ts.net") {
            guard labels.count >= 4, labels.allSatisfy({ label in
                (1...63).contains(label.count) && !label.hasPrefix("-") && !label.hasSuffix("-") &&
                label.utf8.allSatisfy { (97...122).contains($0) || (48...57).contains($0) || $0 == 45 }
            }) else { return nil }
        } else {
            guard labels.count == 4, labels.allSatisfy({ s in UInt8(s).map { String($0) == s } ?? false }),
                  let a = Int(labels[0]), let b = Int(labels[1]),
                  a == 10 || (a == 172 && (16...31).contains(b)) || (a == 192 && b == 168) ||
                  (a == 100 && (64...127).contains(b)) else { return nil }
        }
        let standard = scheme == "https" ? 443 : 80
        guard let address = URL(string: parts.port == standard ? base : value) else { return nil }
        origin = address
    }

    func accepts(_ url: URL) -> Bool {
        guard url.user == nil, url.password == nil, url.scheme == origin.scheme,
              url.host == origin.host else { return false }
        let standard = encrypted ? 443 : 80
        return (url.port ?? standard) == (origin.port ?? standard)
    }
}
