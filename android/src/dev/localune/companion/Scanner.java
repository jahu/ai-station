package dev.localune.companion;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.ImageFormat;
import android.hardware.Camera;
import android.os.Bundle;
import android.view.Gravity;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;
import com.google.zxing.PlanarYUVLuminanceSource;
import java.io.IOException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Single-shot, entirely on-device decoder. Camera frames never enter WebView. */
@SuppressWarnings("deprecation")
public final class Scanner extends Activity implements SurfaceHolder.Callback {
  static final int UNAVAILABLE = 7;
  private final ExecutorService decoder = Executors.newSingleThreadExecutor();
  private Camera camera;
  private SurfaceHolder surface;
  private boolean resumed;

  @Override
  protected void onCreate(Bundle b) {
    super.onCreate(b);
    LinearLayout root = new LinearLayout(this);
    root.setOrientation(LinearLayout.VERTICAL);
    root.setPadding(24, 100, 24, 100);
    TextView title = new TextView(this);
    title.setText(R.string.camera);
    title.setGravity(Gravity.CENTER);
    title.setTextColor(Color.WHITE);
    title.setTextSize(20);
    title.setPadding(10, 20, 10, 40);
    root.addView(title);
    SurfaceView preview = new SurfaceView(this);
    preview.getHolder().addCallback(this);
    root.addView(preview, new LinearLayout.LayoutParams(-1, 0, 1));
    Button back = new Button(this);
    back.setText(R.string.back);
    back.setOnClickListener(v -> finish());
    root.addView(back);
    setContentView(root);
  }

  private void start() {
    if (!resumed || surface == null || camera != null) return;
    try {
      Camera.CameraInfo info = new Camera.CameraInfo();
      int id = 0;
      for (int i = 0; i < Camera.getNumberOfCameras(); i++) {
        Camera.getCameraInfo(i, info);
        if (info.facing == Camera.CameraInfo.CAMERA_FACING_BACK) {
          id = i;
          break;
        }
      }
      Camera.getCameraInfo(id, info);
      camera = Camera.open(id);
      int rotation = getWindowManager().getDefaultDisplay().getRotation() * 90;
      camera.setDisplayOrientation((info.orientation - rotation + 360) % 360);
      Camera.Parameters params = camera.getParameters();
      params.setPreviewFormat(ImageFormat.NV21);
      Camera.Size choice = null;
      for (Camera.Size s : params.getSupportedPreviewSizes()) {
        if (s.width <= 1280 && (choice == null || s.width > choice.width)) choice = s;
      }
      if (choice != null) params.setPreviewSize(choice.width, choice.height);
      String focus = Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE;
      if (params.getSupportedFocusModes().contains(focus)) params.setFocusMode(focus);
      camera.setParameters(params);
      camera.setPreviewDisplay(surface);
      camera.startPreview();
      Camera.Size size = camera.getParameters().getPreviewSize();
      readNext(camera, size.width, size.height);
    } catch (IOException | RuntimeException e) {
      setResult(UNAVAILABLE);
      finish();
    }
  }

  private void readNext(Camera owner, int w, int h) {
    if (owner != camera || isFinishing()) return;
    owner.setOneShotPreviewCallback(
        (pixels, source) -> {
          if (camera != owner || pixels == null) return;
          decoder.execute(
              () -> {
                String text =
                    ScanCode.decode(new PlanarYUVLuminanceSource(pixels, w, h, 0, 0, w, h, false));
                runOnUiThread(
                    () -> {
                      if (camera != owner || isFinishing()) return;
                      if (text == null) readNext(owner, w, h);
                      else {
                        setResult(RESULT_OK, new Intent().putExtra("qr", text));
                        finish();
                      }
                    });
              });
        });
  }

  private void stop() {
    if (camera != null) {
      camera.release();
      camera = null;
    }
  }

  @Override
  public void surfaceCreated(SurfaceHolder holder) {
    surface = holder;
    start();
  }

  @Override
  public void surfaceChanged(SurfaceHolder holder, int f, int w, int h) {}

  @Override
  public void surfaceDestroyed(SurfaceHolder holder) {
    surface = null;
    stop();
  }

  @Override
  protected void onResume() {
    super.onResume();
    resumed = true;
    start();
  }

  @Override
  protected void onPause() {
    resumed = false;
    stop();
    super.onPause();
  }

  @Override
  protected void onDestroy() {
    decoder.shutdownNow();
    super.onDestroy();
  }
}
