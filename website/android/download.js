// The key is supplied out of band in the URL fragment. Never send it to the server.
async function prepareDownload() {
  const status = document.getElementById("status");
  const fragment = location.hash.slice(1);
  if (!/^[\w-]{43}$/.test(fragment)) {
    status.textContent = "Otwórz pełny prywatny link lub zeskanuj kod QR pobierania.";
    return;
  }
  status.textContent = "Sprawdzam pakiet…";
  try {
    const raw = atob(fragment.replaceAll("-", "+").replaceAll("_", "/") + "=");
    const bytes = Uint8Array.from(raw, c => c.charCodeAt(0));
    const key = await crypto.subtle.importKey("raw", bytes, "AES-GCM", false, ["decrypt"]);
    const response = await fetch("./preview.bin", { credentials: "omit", redirect: "error" });
    if (!response.ok) throw new Error();
    const data = new Uint8Array(await response.arrayBuffer());
    const apk = await crypto.subtle.decrypt(
      { name: "AES-GCM", iv: data.slice(0, 12) }, key, data.subarray(12)
    );
    const link = document.querySelector("a");
    link.href = URL.createObjectURL(new Blob([apk], {
      type: "application/vnd.android.package-archive"
    }));
    status.textContent = "Pakiet zweryfikowany · " + Math.round(apk.byteLength / 1024) + " KiB";
    link.hidden = false;
  } catch {
    status.textContent = "Nie udało się otworzyć pakietu. Sprawdź połączenie i otwórz pełny link w Chrome.";
  }
}
prepareDownload();
