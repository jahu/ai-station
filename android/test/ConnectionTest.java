package dev.localune.companion;

import com.google.zxing.BarcodeFormat;
import com.google.zxing.PlanarYUVLuminanceSource;
import com.google.zxing.common.BitMatrix;
import com.google.zxing.qrcode.QRCodeWriter;

public class ConnectionTest {
  public static void main(String[] args) throws Exception {
    for (String value :
        new String[] {
          "http://10.1.2.3:8765",
          "https://box.home.ts.net",
          "https://192.168.3.8:443",
          "http://172.31.0.5",
          "http://100.64.0.1:8080"
        }) {
      String qr = StationAddress.PREFIX + value;
      BitMatrix bits = new QRCodeWriter().encode(qr, BarcodeFormat.QR_CODE, 400, 400);
      byte[] pixels = new byte[400 * 400];
      for (int i = 0; i < pixels.length; i++)
        pixels[i] = (byte) (bits.get(i % 400, i / 400) ? 0 : 255);
      String decoded =
          ScanCode.decode(new PlanarYUVLuminanceSource(pixels, 400, 400, 0, 0, 400, 400, false));
      assert qr.equals(decoded);
      StationAddress s = StationAddress.parse(decoded, true);
      assert s != null && s.origin.equals(StationAddress.parse(value, false).origin);
      assert s.accepts(s.origin + "/#/chat/123");
      assert s.trustedCapture(s.origin + "/#/chat", s.origin + "/") == s.encrypted;
      assert s.trustedCapture(s.origin, s.origin) == s.encrypted;
      assert !s.trustedCapture(s.origin, s.origin + ".other/");
      assert !s.trustedCapture(s.origin + "@other/", s.origin);
      assert !s.trustedCapture(s.origin, s.origin + "/path");
      assert !s.trustedCapture(null, s.origin);
      assert !s.accepts(s.origin + ".example.org/") && !s.accepts(s.origin + "@example.org");
      assert StationAddress.parse(value, true) == null;
    }
    for (String bad :
        new String[] {
          "http://127.0.0.1:8765",
          "http://localhost",
          "http://169.254.169.254",
          "https://example.com",
          "http://a.b.ts.net",
          "https://test.ts.net",
          "https://a.b.ts.net.evil.org",
          "http://192.168.1.2:65536",
          "http://10.0.0.1:0",
          "http://010.1.2.3",
          "http://100.128.1.2",
          "https://a.b.ts.net@10.1.1.1",
          "https://a.b.ts.net#secret",
          "https://a.b.ts.net?key=1",
          "file:///etc/passwd",
          "javascript:alert(1)",
          "http://192.168.1.1/api/auth",
          "http://172.32.0.1",
          "http://10.0.0.256",
          "https://a.b.ts.net\\@example.com",
          "http://10.0.1.1\n"
        }) {
      assert StationAddress.parse(StationAddress.PREFIX + bad, true) == null : bad;
    }
    System.out.println("Private address, navigation and offline QR tests passed");
  }
}
