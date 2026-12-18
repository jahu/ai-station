import AVFoundation
import SwiftUI
import VisionKit
import WebKit

@main
struct LocaluneApp: App {
    var body: some Scene {
        WindowGroup { ConnectionView().preferredColorScheme(.dark) }
    }
}

struct ConnectionView: View {
    private enum Phase: Equatable { case start, checking, offline, connected, clearing }
    @AppStorage("station") private var saved = ""
    @State private var address = ""
    @State private var pending: Station?
    @State private var current: Station?
    @State private var phase: Phase = .start
    @State private var scan = false
    @State private var photo = false
    @State private var code: String?
    @State private var showConfirmation = false
    @State private var forget = false
    @State private var message = ""
    @State private var attempt: Task<Void, Never>?
    @State private var started = false
    private let accent = Color(red: 0.75, green: 0.7, blue: 1)

    var body: some View {
        VStack(spacing: 0) {
            if let station = current, phase == .connected {
                Menu {
                    Button("Reconnect", systemImage: "arrow.clockwise") { connect(station) }
                    Button("Forget computer", systemImage: "trash", role: .destructive) { forget = true }
                } label: {
                    Label(station.id, systemImage: station.encrypted ? "lock.fill" : "exclamationmark.triangle")
                        .font(.footnote.weight(.semibold)).lineLimit(1).padding(12)
                        .frame(maxWidth: .infinity)
                }
                Workspace(station: station, failed: { phase = .offline },
                          blocked: { message = String(localized: "External links stay outside this station.") })
            } else {
                ScrollView {
                    VStack(spacing: 20) {
                        Image(systemName: "moon.stars.fill").font(.system(size: 62)).foregroundStyle(accent)
                        Text("Localune").font(.largeTitle.bold())
                        if phase == .checking || phase == .clearing {
                            ProgressView {
                                if phase == .checking { Text("Checking your station…") }
                                else { Text("Removing local data…") }
                            }
                            if phase == .checking {
                                Button("Cancel") { attempt?.cancel(); phase = .start }
                            }
                        } else {
                            controls
                        }
                    }.frame(maxWidth: 430).padding(24).padding(.top, 44).frame(maxWidth: .infinity)
                }.scrollDismissesKeyboard(.interactively)
            }
        }
        .background(LinearGradient(colors: [Color(red: 0.15, green: 0.12, blue: 0.28),
                                           Color(red: 0.06, green: 0.05, blue: 0.11)],
                                   startPoint: .topLeading, endPoint: .bottomTrailing).ignoresSafeArea())
        .tint(accent)
        .onAppear {
            guard !started else { return }
            started = true
            if let station = Station(saved), station.encrypted { connect(station) }
        }
        .sheet(isPresented: $photo, onDismiss: receive) {
            PhotoCodePicker { result in
                code = result
                photo = false
            }
        }
        .sheet(isPresented: $scan, onDismiss: receive) {
            NavigationStack {
                Scanner { result in
                    scan = false
                    code = result ?? ""
                }.navigationTitle("Scan the Localune QR").navigationBarTitleDisplayMode(.inline)
                    .toolbar { Button("Cancel") { pending = nil; scan = false } }
            }
        }
        .alert("Check your computer", isPresented: $showConfirmation, presenting: pending) { station in
            Button("Cancel", role: .cancel) {}
            Button("Connect") { connect(station) }
        } message: { station in
            Text(station.id + "\n\n" + (station.encrypted
                ? String(localized: "Check this address against the one on your PC.")
                : String(localized: "This connection is unencrypted. People on the network could read your password and chats. Use only a trusted home network.")))
        }
        .alert("Forget computer?", isPresented: $forget) {
            Button("Cancel", role: .cancel) {}
            Button("Forget", role: .destructive) { erase() }
        } message: {
            Text("Sign out first to revoke your session. This removes website data and the saved address from your iPhone. Files on the PC stay intact.")
        }
        .alert("Localune", isPresented: Binding(get: { !message.isEmpty }, set: { if !$0 { message = "" } })) {
            Button("OK") { message = "" }
        } message: { Text(message) }
    }

    @ViewBuilder private var controls: some View {
        if phase == .offline {
            Text("Connection failed. Check your computer, local network permission, Wi-Fi or Tailscale, and the HTTPS certificate.")
        }
        if let station = Station(saved) {
            Text(station.id).textSelection(.enabled)
            Button("Reconnect") { confirm(station) }.buttonStyle(.borderedProminent)
            Button("Forget computer", role: .destructive) { forget = true }
        } else {
            Text("Your PC runs the models. Pick up a chat or open your Library on iPhone.").multilineTextAlignment(.center)
            Text("Connect to your home Wi-Fi or Tailscale. On your computer, open Settings → Private access.")
                .foregroundStyle(.secondary)
            Button { startScan() } label: {
                Label("Scan QR code", systemImage: "qrcode.viewfinder").frame(maxWidth: .infinity)
            }.buttonStyle(.borderedProminent).controlSize(.large).foregroundStyle(.black)
            Button { photo = true } label: {
                Label("Read QR from an image", systemImage: "photo").frame(maxWidth: .infinity)
            }.buttonStyle(.bordered).controlSize(.large)
            TextField("Station address", text: $address, prompt: Text(verbatim: "https://pc.example.ts.net"))
                .textInputAutocapitalization(.never).autocorrectionDisabled().keyboardType(.URL)
                .textFieldStyle(.roundedBorder).accessibilityLabel("Station address")
            Button("Use address") {
                guard let station = Station(address) else {
                    message = String(localized: "Enter a private IP address with http:// or https://, or a Tailscale HTTPS address.")
                    return
                }
                confirm(station)
            }.buttonStyle(.bordered).disabled(address.isEmpty)
            Text("Your camera or selected photo is processed on this device. Sign in directly to your PC. Localune remembers the address until you forget it.")
                .font(.footnote).foregroundStyle(.secondary)
        }
    }

    private func receive() {
        defer { code = nil }
        guard let code else { return }
        guard let station = Station(code, qr: true) else {
            message = String(localized: "Use one Localune QR code from your computer or enter the address manually.")
            return
        }
        confirm(station)
    }

    private func startScan() {
        pending = nil
        Task { @MainActor in
            guard DataScannerViewController.isSupported, await AVCaptureDevice.requestAccess(for: .video),
                  DataScannerViewController.isAvailable else {
                message = String(localized: "Scanning is unavailable. Enter the station address manually.")
                return
            }
            scan = true
        }
    }

    private func confirm(_ station: Station) {
        pending = station
        showConfirmation = true
    }

    private func connect(_ station: Station) {
        attempt?.cancel()
        phase = .checking
        attempt = Task { @MainActor in
            let ready = (try? await station.ready()) ?? false
            guard !Task.isCancelled else { return }
            guard ready else { phase = .offline; return }
            current = station
            saved = station.id
            phase = .connected
        }
    }

    private func erase() {
        phase = .clearing
        attempt?.cancel()
        current = nil
        address = ""
        pending = nil
        WKWebsiteDataStore.default().removeData(ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(), modifiedSince: .distantPast) {
            saved = ""
            phase = .start
        }
    }
}
