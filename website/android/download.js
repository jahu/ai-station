const form = document.querySelector("form");
const field = document.getElementById("code");
const statusLine = document.getElementById("status");

// Keep the code in the browser. The form has no named fields and CSP blocks submission.
form.addEventListener("submit", async event => {
  event.preventDefault();
  const code = field.value.replace(/[\s-]/g, "").toLowerCase();
  if (!/^[a-z]{16}$/.test(code)) {
    statusLine.textContent = "Wpisz wszystkie 16 liter kodu.";
    return;
  }
  form.querySelector("button").disabled = true;
  statusLine.textContent = "Sprawdzam pakiet…";
  try {
    const response = await fetch("./preview.bin", { credentials: "omit", redirect: "error" });
    if (!response.ok) throw new Error();
    const data = new Uint8Array(await response.arrayBuffer());
    const material = await crypto.subtle.importKey(
      "raw", new TextEncoder().encode(code), "PBKDF2", false, ["deriveKey"]
    );
    const key = await crypto.subtle.deriveKey(
      { name: "PBKDF2", hash: "SHA-256", salt: data.slice(0, 16), iterations: 600000 },
      material, { name: "AES-GCM", length: 256 }, false, ["decrypt"]
    );
    const apk = await crypto.subtle.decrypt(
      { name: "AES-GCM", iv: data.slice(16, 28) }, key, data.subarray(28)
    );
    const link = document.querySelector("a");
    link.href = URL.createObjectURL(new Blob([apk], {
      type: "application/vnd.android.package-archive"
    }));
    statusLine.textContent = "Pakiet zweryfikowany · " + Math.round(apk.byteLength / 1024) + " KiB";
    field.value = "";
    form.hidden = true;
    link.hidden = false;
  } catch {
    statusLine.textContent = "Nie udało się otworzyć pakietu. Sprawdź kod i połączenie.";
  } finally {
    form.querySelector("button").disabled = false;
  }
});
