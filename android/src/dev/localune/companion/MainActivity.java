package dev.localune.companion;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.ImageDecoder;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.webkit.CookieManager;
import android.webkit.WebStorage;
import android.webkit.WebView;
import android.widget.Button;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;
import com.google.zxing.RGBLuminanceSource;
import java.io.IOException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

@SuppressWarnings("deprecation")
public final class MainActivity extends Activity {
  private static final int SCAN = 1, PHOTO = 2, CAMERA = 3;
  private static final int LIGHT = 0xfff7f5ff, MUTED = 0xffc7c3dd, ACCENT = 0xffc4b5ff;
  private final ExecutorService tasks = Executors.newSingleThreadExecutor();
  private WebView web;
  private final MediaAccess media = new MediaAccess(this);
  private int generation;

  @Override
  protected void onCreate(Bundle state) {
    super.onCreate(state);
    StationAddress saved =
        StationAddress.parse(getPreferences(0).getString("station", null), false);
    if (saved == null) welcome();
    else if (saved.encrypted) connect(saved);
    else retry(saved, false);
  }

  private int dp(int size) {
    return Math.round(size * getResources().getDisplayMetrics().density);
  }

  private LinearLayout column() {
    LinearLayout l = new LinearLayout(this);
    l.setOrientation(LinearLayout.VERTICAL);
    l.setGravity(Gravity.CENTER_HORIZONTAL);
    return l;
  }

  private LinearLayout screen(boolean scroll) {
    clearWeb();
    LinearLayout shell = column();
    shell.setBackground(
        new GradientDrawable(
            GradientDrawable.Orientation.TL_BR, new int[] {0xff272047, 0xff121021, 0xff100f1d}));
    if (android.os.Build.VERSION.SDK_INT >= 30) {
      getWindow().setDecorFitsSystemWindows(false);
      shell.setOnApplyWindowInsetsListener(
          (v, insets) -> {
            android.graphics.Insets pad =
                insets.getInsets(
                    WindowInsets.Type.systemBars()
                        | WindowInsets.Type.ime()
                        | WindowInsets.Type.displayCutout());
            v.setPadding(pad.left, pad.top, pad.right, pad.bottom);
            return WindowInsets.CONSUMED;
          });
    }
    setContentView(shell);
    if (!scroll) return shell;
    ScrollView viewport = new ScrollView(this);
    viewport.setFillViewport(true);
    shell.addView(viewport, new LinearLayout.LayoutParams(-1, -1));
    LinearLayout body = column();
    body.setPadding(dp(24), dp(32), dp(24), dp(24));
    body.setGravity(Gravity.CENTER);
    viewport.addView(body);
    return body;
  }

  private void label(LinearLayout parent, String text, int size, int color, int margin) {
    TextView t = new TextView(this);
    t.setText(text);
    t.setTextSize(size);
    t.setTextColor(color);
    t.setGravity(Gravity.CENTER);
    t.setLineSpacing(0, 1.12f);
    t.setMaxWidth(dp(440));
    if (size >= 22) t.setTypeface(Typeface.DEFAULT_BOLD);
    t.setPadding(0, dp(margin), 0, 0);
    parent.addView(t);
  }

  private Button action(LinearLayout parent, int caption, boolean primary, Runnable onClick) {
    Button b = new Button(this);
    b.setAllCaps(false);
    b.setText(caption);
    b.setTextColor(primary ? 0xff201735 : LIGHT);
    b.setTextSize(16);
    b.setTypeface(Typeface.DEFAULT_BOLD);
    b.setOnClickListener(v -> onClick.run());
    GradientDrawable shape = new GradientDrawable();
    shape.setColor(primary ? ACCENT : 0xff2b2843);
    shape.setCornerRadius(dp(15));
    b.setBackground(
        new android.graphics.drawable.RippleDrawable(
            android.content.res.ColorStateList.valueOf(0x33ffffff), shape, null));
    int max = Math.min(dp(420), getResources().getDisplayMetrics().widthPixels - dp(48));
    LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(max, dp(52));
    lp.topMargin = dp(primary ? 22 : 11);
    parent.addView(b, lp);
    return b;
  }

  private void brand(LinearLayout body) {
    ImageView logo = new ImageView(this);
    logo.setImageResource(R.drawable.icon);
    body.addView(logo, dp(82), dp(82));
    label(body, "Localune", 24, LIGHT, 10);
  }

  private void welcome() {
    generation++;
    LinearLayout body = screen(true);
    brand(body);
    label(body, getString(R.string.head), 31, LIGHT, 28);
    label(body, getString(R.string.intro), 16, MUTED, 12);
    label(body, getString(R.string.guide), 15, MUTED, 25);
    action(body, R.string.scan, true, this::scan);
    action(
        body,
        R.string.photo,
        false,
        () ->
            startActivityForResult(
                new Intent(Intent.ACTION_OPEN_DOCUMENT)
                    .setType("image/*")
                    .addCategory(Intent.CATEGORY_OPENABLE),
                PHOTO));
    action(body, R.string.manual, false, this::manual);
    label(body, getString(R.string.local), 13, ACCENT, 24);
    Button about = action(body, R.string.license, false, this::about);
    about.setBackgroundColor(Color.TRANSPARENT);
    about.setTextSize(13);
  }

  private void about() {
    try (java.io.InputStream stream = getAssets().open("ZXing-LICENSE.txt")) {
      java.util.Scanner file = new java.util.Scanner(stream, "UTF-8").useDelimiter("\\A");
      new AlertDialog.Builder(this)
          .setTitle("Localune · Android 0.3.0")
          .setMessage(
              getString(R.string.privacy) + "\n\n" + "ZXing Core 3.5.4 · © ZXing authors\nhttps://github.com/zxing/zxing\n\n"
                  + file.next())
          .setPositiveButton(R.string.close, null)
          .show();
    } catch (IOException ignored) {
      toast(R.string.invalid);
    }
  }

  private void toast(int id) {
    Toast.makeText(this, id, Toast.LENGTH_LONG).show();
  }

  private void manual() {
    EditText url = new EditText(this);
    url.setHint("https://pc.example.ts.net");
    url.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
    url.setSingleLine();
    url.setFilters(new android.text.InputFilter[] {new android.text.InputFilter.LengthFilter(300)});
    AlertDialog d =
        new AlertDialog.Builder(this)
            .setTitle(R.string.manual)
            .setView(url)
            .setPositiveButton(R.string.connect, null)
            .setNegativeButton(R.string.back, null)
            .show();
    d.getButton(AlertDialog.BUTTON_POSITIVE)
        .setOnClickListener(
            v -> {
              StationAddress s = StationAddress.parse(url.getText().toString(), false);
              if (s == null) url.setError(getString(R.string.invalid));
              else {
                d.dismiss();
                confirm(s);
              }
            });
  }

  private void scan() {
    if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED)
      requestPermissions(new String[] {Manifest.permission.CAMERA}, CAMERA);
    else startActivityForResult(new Intent(this, Scanner.class), SCAN);
  }

  @Override
  public void onRequestPermissionsResult(int code, String[] permissions, int[] grants) {
    super.onRequestPermissionsResult(code, permissions, grants);
    media.result(code, permissions, grants);
    if (code != CAMERA) return;
    if (grants.length > 0 && grants[0] == PackageManager.PERMISSION_GRANTED) scan();
    else toast(R.string.denied);
  }

  @Override
  protected void onActivityResult(int request, int result, Intent data) {
    super.onActivityResult(request, result, data);
    if (request == SCAN && result == Scanner.UNAVAILABLE) {
      toast(R.string.denied);
      return;
    }
    if (result != RESULT_OK || data == null) return;
    if (request == SCAN) receive(data.getStringExtra("qr"));
    if (request == PHOTO
        && data.getData() != null
        && "content".equals(data.getData().getScheme())) {
      Uri uri = data.getData();
      int id = ++generation;
      tasks.execute(
          () -> {
            String decoded = decodePhoto(uri);
            runOnUiThread(
                () -> {
                  if (id == generation) receive(decoded);
                });
          });
    }
  }

  private String decodePhoto(Uri uri) {
    try {
      ImageDecoder.Source src = ImageDecoder.createSource(getContentResolver(), uri);
      Bitmap image =
          ImageDecoder.decodeBitmap(
              src,
              (decoder, info, source) -> {
                int longest = Math.max(info.getSize().getWidth(), info.getSize().getHeight());
                decoder.setTargetSampleSize(1 + (longest - 1) / 1800);
                decoder.setAllocator(ImageDecoder.ALLOCATOR_SOFTWARE);
              });
      int w = image.getWidth(), h = image.getHeight();
      int[] rgb = new int[w * h];
      image.getPixels(rgb, 0, w, 0, 0, w, h);
      image.recycle();
      return ScanCode.decode(new RGBLuminanceSource(w, h, rgb));
    } catch (IOException | RuntimeException e) {
      return null;
    }
  }

  private void receive(String code) {
    StationAddress station = StationAddress.parse(code, true);
    if (station == null) toast(R.string.invalid);
    else confirm(station);
  }

  private void confirm(StationAddress s) {
    new AlertDialog.Builder(this)
        .setTitle(R.string.trust)
        .setMessage(s.origin + "\n\n" + getString(s.encrypted ? R.string.secure : R.string.warning))
        .setPositiveButton(R.string.connect, (d, i) -> connect(s))
        .setNegativeButton(R.string.back, null)
        .show();
  }

  private void connect(StationAddress s) {
    int id = ++generation;
    LinearLayout body = screen(true);
    brand(body);
    label(body, getString(R.string.checking), 20, LIGHT, 24);
    label(body, s.origin, 16, ACCENT, 12);
    action(body, R.string.back, false, () -> retry(s, false));
    tasks.execute(
        () -> {
          boolean ok = StationWeb.ready(s);
          runOnUiThread(
              () -> {
                if (id != generation) return;
                if (!ok) {
                  retry(s, true);
                  return;
                }
                getPreferences(0).edit().putString("station", s.origin).apply();
                workspace(s);
              });
        });
  }

  private void retry(StationAddress s, boolean error) {
    generation++;
    LinearLayout body = screen(true);
    brand(body);
    label(body, s.origin, 18, ACCENT, 26);
    if (error) label(body, getString(R.string.offline), 16, LIGHT, 15);
    if (!s.encrypted) label(body, getString(R.string.warning), 15, MUTED, 18);
    action(body, error ? R.string.retry : R.string.connect, true, () -> connect(s));
    if (s.tailnet)
      action(
          body,
          R.string.tail,
          false,
          () -> {
            Intent i = getPackageManager().getLaunchIntentForPackage("com.tailscale.ipn");
            if (i == null)
              i =
                  new Intent(
                      Intent.ACTION_VIEW, Uri.parse("https://tailscale.com/download/android"));
            try {
              startActivity(i);
            } catch (android.content.ActivityNotFoundException ex) {
              toast(R.string.offline);
            }
          });
    if (getPreferences(0).contains("station")) action(body, R.string.forget, false, this::forget);
    else action(body, R.string.back, false, this::welcome);
  }

  private void workspace(StationAddress s) {
    LinearLayout shell = screen(false);
    Button menu = new Button(this);
    menu.setAllCaps(false);
    menu.setText(getString(R.string.station) + "  ·  " + s.origin);
    menu.setTextColor(ACCENT);
    menu.setTextSize(13);
    menu.setSingleLine();
    menu.setBackgroundColor(0xff19162a);
    menu.setOnClickListener(
        v ->
            new AlertDialog.Builder(this)
                .setTitle(s.origin)
                .setItems(
                    new String[] {getString(R.string.reload), getString(R.string.license), getString(R.string.forget)},
                    (d, n) -> {
                      if (n == 0) connect(s);
                      else if (n == 1) about();
                      else forget();
                    })
                .show());
    shell.addView(menu, -1, dp(48));
    web =
        StationWeb.open(
            this,
            s,
            media,
            failed -> {
              if (web == failed) retry(s, true);
            });
    shell.addView(web, new LinearLayout.LayoutParams(-1, 0, 1));
    media.attach(web, s);
    web.loadUrl(s.origin + "/");
  }

  private void forget() {
    new AlertDialog.Builder(this)
        .setTitle(R.string.forget)
        .setMessage(R.string.confirm)
        .setNegativeButton(R.string.back, null)
        .setPositiveButton(
            R.string.forget,
            (d, i) -> {
              generation++;
              if (web != null) web.clearCache(true);
              clearWeb();
              getPreferences(0).edit().clear().apply();
              WebStorage.getInstance().deleteAllData();
              CookieManager.getInstance()
                  .removeAllCookies(
                      done -> {
                        CookieManager.getInstance().flush();
                        if (!isDestroyed()) welcome();
                      });
            })
        .show();
  }

  private void clearWeb() {
    if (web == null) return;
    media.detach();
    WebView old = web;
    web = null;
    if (old.getParent() != null) ((ViewGroup) old.getParent()).removeView(old);
    old.destroy();
  }

  @Override
  public void onBackPressed() {
    if (web != null && web.canGoBack()) web.goBack();
    else super.onBackPressed();
  }

  @Override
  protected void onPause() {
    if (web != null) {
      web.onPause();
      CookieManager.getInstance().flush();
    }
    super.onPause();
  }

  @Override
  protected void onStop() {
    media.cancel();
    super.onStop();
  }

  @Override
  protected void onResume() {
    super.onResume();
    if (web != null) web.onResume();
  }

  @Override
  protected void onDestroy() {
    generation++;
    tasks.shutdownNow();
    clearWeb();
    super.onDestroy();
  }
}
