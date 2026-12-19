package dev.localune.companion;

import java.net.URI;
import java.util.regex.Pattern;

/** Only bare private origins, never tokens, deep links, public DNS or noncanonical IP spellings. */
final class StationAddress {
  static final String PREFIX = "localune:1:";
  private static final Pattern LABEL = Pattern.compile("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?");
  final String origin;
  final boolean encrypted;
  final boolean tailnet;

  private StationAddress(String value, boolean tls, boolean tail) {
    origin = value;
    encrypted = tls;
    tailnet = tail;
  }

  static StationAddress parse(String input, boolean qr) {
    if (input == null || input.length() > 300 || (qr && !input.startsWith(PREFIX))) return null;
    String value = qr ? input.substring(PREFIX.length()) : input.trim();
    if (value.endsWith("/")) value = value.substring(0, value.length() - 1);
    try {
      URI uri = URI.create(value);
      String host = uri.getHost();
      boolean tls = "https".equals(uri.getScheme());
      int port = uri.getPort();
      if ((!tls && !"http".equals(uri.getScheme()))
          || host == null
          || host.length() > 253
          || port == 0
          || port > 65535) return null;
      String bare = uri.getScheme() + "://" + host + (port == -1 ? "" : ":" + port);
      if (!bare.equals(value)) return null;
      boolean tail = tls && host.endsWith(".ts.net");
      String[] labels = host.split("\\.", -1);
      if (tail) {
        if (labels.length < 4) return null;
        for (String part : labels) if (!LABEL.matcher(part).matches()) return null;
      } else {
        if (labels.length != 4) return null;
        for (String part : labels) {
          if (!part.matches("0|[1-9][0-9]{0,2}") || Integer.parseInt(part) > 255) return null;
        }
        int a = Integer.parseInt(labels[0]), b = Integer.parseInt(labels[1]);
        if (!(a == 10
            || (a == 172 && b >= 16 && b <= 31)
            || (a == 192 && b == 168)
            || (a == 100 && b >= 64 && b <= 127))) return null;
      }
      if ((tls && port == 443) || (!tls && port == 80)) bare = uri.getScheme() + "://" + host;
      return new StationAddress(bare, tls, tail);
    } catch (IllegalArgumentException ex) {
      return null;
    }
  }

  boolean trustedCapture(String page, String requester) {
    return encrypted && accepts(page) && (origin.equals(requester) || (origin + "/").equals(requester));
  }

  boolean accepts(String url) {
    // Require an authority boundary. Hostname prefixes and user info never match.
    return url != null && (url.equals(origin) || url.startsWith(origin + "/"));
  }
}
