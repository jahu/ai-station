package dev.localune.companion;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.pm.PackageManager;
import android.webkit.PermissionRequest;
import android.webkit.WebChromeClient;
import android.webkit.WebView;
import android.widget.Toast;
import java.util.ArrayList;
import java.util.Arrays;

/** Origin consent is separate from Android permissions, including the QR scanner grant. */
final class MediaAccess extends WebChromeClient {
  private final Activity activity;
  private WebView view;
  private StationAddress station;
  private PermissionRequest pending;
  private String[] resources, permissions;
  private AlertDialog dialog;
  private int nextCode = 20, requestCode = -1;

  MediaAccess(Activity activity) {
    this.activity = activity;
  }

  void attach(WebView web, StationAddress address) {
    view = web;
    station = address;
    web.setWebChromeClient(this);
  }

  void detach() {
    cancel();
    view.setWebChromeClient(null);
    view = null;
    station = null;
  }

  void navigation(WebView current) {
    if (current == view) cancel();
  }

  private boolean matches(PermissionRequest request) {
    return view != null && !activity.isFinishing() && !activity.isDestroyed()
        && view.isShown() && station.trustedCapture(view.getUrl(), request.getOrigin().toString());
  }

  @Override
  public void onPermissionRequest(PermissionRequest request) {
    if (pending != null || !matches(request) || !view.hasWindowFocus()) {
      request.deny();
      return;
    }
    boolean audio = false, video = false;
    for (String resource : request.getResources()) {
      if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(resource)) audio = true;
      else if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(resource)) video = true;
      else {
        request.deny();
        return;
      }
    }
    if (!audio && !video) {
      request.deny();
      return;
    }
    ArrayList<String> allowed = new ArrayList<>(), needed = new ArrayList<>();
    if (audio) {
      allowed.add(PermissionRequest.RESOURCE_AUDIO_CAPTURE);
      needed.add(Manifest.permission.RECORD_AUDIO);
    }
    if (video) {
      allowed.add(PermissionRequest.RESOURCE_VIDEO_CAPTURE);
      needed.add(Manifest.permission.CAMERA);
    }
    pending = request;
    resources = allowed.toArray(new String[0]);
    permissions = needed.toArray(new String[0]);
    int label = audio && video ? R.string.both : audio ? R.string.audio : R.string.video;
    dialog = new AlertDialog.Builder(activity)
        .setMessage(activity.getString(R.string.media_prompt, station.origin, activity.getString(label)))
        .setNegativeButton(android.R.string.cancel, (d, i) -> cancel())
        .setOnCancelListener(d -> cancel())
        .setPositiveButton(R.string.allow, (d, i) -> {
          if (pending != request) return;
          if (!matches(request)) cancel();
          else if (permitted()) grant();
          else {
            requestCode = nextCode++;
            activity.requestPermissions(permissions, requestCode);
          }
        })
        .show();
  }

  private boolean permitted() {
    for (String p : permissions)
      if (activity.checkSelfPermission(p) != PackageManager.PERMISSION_GRANTED) return false;
    return true;
  }

  void result(int code, String[] names, int[] grants) {
    if (pending == null || requestCode < 0 || code != requestCode) return;
    if (Arrays.equals(permissions, names) && grants.length == permissions.length
        && Arrays.stream(grants).allMatch(g -> g == PackageManager.PERMISSION_GRANTED)
        && permitted() && matches(pending)) grant();
    else {
      cancel();
      Toast.makeText(activity, R.string.media_denied, Toast.LENGTH_LONG).show();
    }
  }

  private void grant() {
    PermissionRequest request = pending;
    String[] approved = resources;
    reset();
    request.grant(approved);
  }

  private void reset() {
    pending = null;
    requestCode = -1;
    resources = permissions = null;
    if (dialog != null) dialog.dismiss();
    dialog = null;
  }

  void cancel() {
    PermissionRequest request = pending;
    reset();
    if (request != null) request.deny();
  }

  @Override
  public void onPermissionRequestCanceled(PermissionRequest request) {
    if (request == pending) reset();
  }
}
