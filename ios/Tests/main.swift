import Foundation

for raw in ["http://10.0.2.2:8765", "https://pc.home.ts.net", "https://192.168.1.1:443", "http://172.31.0.5", "http://100.64.0.1:8080"] {
    let station = Station(raw)!
    precondition(Station("localune:1:" + raw, qr: true) == station)
    precondition(Station(raw, qr: true) == nil)
    precondition(station.accepts(URL(string: raw + "/#/chat")!))
    precondition(!station.accepts(URL(string: raw + "@example.org")!))
    precondition(!station.accepts(URL(string: "https://example.org")!))
}
for bad in ["http://127.0.0.1","http://localhost","https://example.org","https://pc.ts.net","http://pc.tail.ts.net",
            "https://pc.tail.ts.net.evil.org","https://x..y.ts.net","https://-bad.y.ts.net","http://10.0.0.1:0",
            "https://x.y.ts.net@10.0.0.1","http://192.168.01.1","http://192.168.1.256","https://10.1.1.1:65536",
            "http://10.1.1.1/path","http://10.1.1.1?token=abc","http://10.0.0.1#secret","http://10.1.1.1\n",
            "http://169.254.169.254","http://100.128.1.1","file:///etc/passwd","javascript:alert(1)"] {
    precondition(Station("localune:1:" + bad, qr: true) == nil, bad)
}
print("PASS station addresses and QR boundaries")
