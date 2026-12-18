package dev.localune.companion;

import com.google.zxing.BinaryBitmap;
import com.google.zxing.LuminanceSource;
import com.google.zxing.ReaderException;
import com.google.zxing.common.HybridBinarizer;
import com.google.zxing.qrcode.QRCodeReader;

final class ScanCode {
  static String decode(LuminanceSource image) {
    try {
      return new QRCodeReader().decode(new BinaryBitmap(new HybridBinarizer(image))).getText();
    } catch (ReaderException | IllegalArgumentException ignored) {
      return null;
    }
  }
}
