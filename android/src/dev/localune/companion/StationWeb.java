package dev.localune.companion;

import android.annotation.SuppressLint;
import android.content.Context;
import android.graphics.Color;
import android.net.http.SslError;
import android.webkit.CookieManager;
import android.webkit.SslErrorHandler;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.function.Consumer;
import org.json.JSONObject;

final class StationWeb {
  // Readiness only. The desktop login, MFA, cookies and expiry stay under station control.
  static boolean ready(StationAddress station) {
    HttpURLConnection conn = null;
    try {
      conn = (HttpURLConnection) new URL(station.origin + "/api/health").openConnection();
      conn.setInstanceFollowRedirects(false);
      conn.setConnectTimeout(6000);
      conn.setReadTimeout(6000);
      conn.setUseCaches(false);
      if (conn.getResponseCode() != 200) return false;
      try (InputStream in = conn.getInputStream()) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[512];
        for (int n; (n = in.read(buf)) != -1; ) {
          if (out.size() + n > 4096) return false;
          out.write(buf, 0, n);
        }
        JSONObject json = new JSONObject(new String(out.toByteArray(), StandardCharsets.UTF_8));
        return "ok".equals(json.optString("status")) && !json.optString("version").isEmpty();
      }
    } catch (Exception e) {
      return false;
    } finally {
      if (conn != null) conn.disconnect();
    }
  }

  @SuppressLint("SetJavaScriptEnabled")
  @SuppressWarnings("deprecation")
  static WebView open(Context context, StationAddress station, MediaAccess media, Consumer<WebView> error) {
    WebView view = new WebView(context);
    view.setBackgroundColor(Color.rgb(16, 15, 29));
    WebSettings settings = view.getSettings();
    settings.setAllowFileAccess(false);
    settings.setAllowContentAccess(false);
    settings.setAllowFileAccessFromFileURLs(false);
    settings.setAllowUniversalAccessFromFileURLs(false);
    settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
    settings.setGeolocationEnabled(false);
    settings.setJavaScriptCanOpenWindowsAutomatically(false);
    settings.setDomStorageEnabled(true);
    settings.setJavaScriptEnabled(true);
    CookieManager.getInstance().setAcceptThirdPartyCookies(view, false);
    // Navigation invalidates pending grants even when the new document has the same origin.
    view.setWebViewClient(
        new WebViewClient() {
          @Override
          public void onPageStarted(WebView w, String url, android.graphics.Bitmap icon) {
            media.navigation(w);
          }

          @Override
          public boolean shouldOverrideUrlLoading(WebView w, WebResourceRequest request) {
            if (station.accepts(request.getUrl().toString())) return false;
            if (request.isForMainFrame())
              Toast.makeText(context, R.string.blocked, Toast.LENGTH_SHORT).show();
            return true;
          }

          @Override
          public WebResourceResponse shouldInterceptRequest(WebView w, WebResourceRequest request) {
            if (station.accepts(request.getUrl().toString())) return null;
            return new WebResourceResponse(
                "text/plain",
                "utf-8",
                403,
                "Outside station",
                null,
                new ByteArrayInputStream(new byte[0]));
          }

          @Override
          public void onReceivedSslError(WebView w, SslErrorHandler handler, SslError e) {
            handler.cancel();
            w.post(() -> error.accept(w));
          }

          @Override
          public void onReceivedError(WebView w, WebResourceRequest r, WebResourceError e) {
            if (r.isForMainFrame()) w.post(() -> error.accept(w));
          }

          @Override
          public void onReceivedHttpError(
              WebView w, WebResourceRequest r, WebResourceResponse res) {
            if (r.isForMainFrame()) w.post(() -> error.accept(w));
          }
        });
    return view;
  }
}
