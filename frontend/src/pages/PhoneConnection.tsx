import { useMemo, useState } from "react";
import QRCode from "qrcode";
import { Smartphone } from "lucide-react";

function Code({ address }: { address: string }) {
  // The QR carries only the connection address. Never include a sign-in URL or session.
  const matrix = useMemo(
    () =>
      QRCode.create("localune:1:" + address, { errorCorrectionLevel: "M" })
        .modules,
    [address],
  );
  const side = matrix.size + 8;
  const path = Array.from(matrix.data, (bit, i) =>
    bit
      ? `M${(i % matrix.size) + 4} ${Math.floor(i / matrix.size) + 4}h1v1h-1z`
      : "",
  ).join("");
  return (
    <svg
      viewBox={`0 0 ${side} ${side}`}
      width={208}
      height={208}
      style={{ maxWidth: "100%", height: "auto" }}
      shapeRendering="crispEdges"
      role="img"
      aria-label="Localune Android connection QR"
    >
      <rect width={side} height={side} fill="white" />
      <path d={path} fill="black" />
    </svg>
  );
}

export default function PhoneConnection({
  addresses,
}: {
  addresses: string[];
}) {
  const [choice, setChoice] = useState("");
  const current = addresses.includes(choice) ? choice : addresses[0];
  return (
    <div className="panel mb-4" style={{ padding: 18 }}>
      <h3 className="flex items-center gap-2">
        <Smartphone size={18} /> Connect Android
      </h3>
      {current ? (
        <>
          <p className="muted mt-2">
            In the Localune app, tap Scan QR code. Check the address and sign in
            on your phone. The code only contains the station address.
          </p>
          {addresses.length > 1 && (
            <label className="block my-3">
              Station address
              <select
                className="w-full"
                value={current}
                onChange={(event) => setChoice(event.target.value)}
              >
                {addresses.map((url) => (
                  <option key={url} value={url}>
                    {url}
                  </option>
                ))}
              </select>
            </label>
          )}
          <div className="flex flex-wrap items-center gap-4 mt-4">
            <Code address={current} />
            <div style={{ flex: "1 1 190px", minWidth: 0 }}>
              <strong>
                {current.startsWith("http://")
                  ? "Trusted network only"
                  : current.includes(".ts.net")
                    ? "Private HTTPS via Tailscale"
                    : "Private HTTPS"}
              </strong>
              <p className="break-all my-2">{current}</p>
              <p className="muted">
                {current.startsWith("http://")
                  ? "HTTP is unencrypted. Use only a trusted home network or choose Tailscale for encryption."
                  : current.includes(".ts.net")
                    ? "Connect the phone to the same tailnet before scanning."
                    : "Your phone must trust this address’s HTTPS certificate."}
              </p>
            </div>
          </div>
        </>
      ) : (
        <p className="muted mt-2">
          Set up Tailscale below or configure a private LAN address on this
          computer to show its QR code. Localhost is only reachable on this
          computer.
        </p>
      )}
    </div>
  );
}
