import { read, t } from "./fixtures";
export const requestInstall = () =>
  window.dispatchEvent(new Event("tour-install"));

// This entry point exists only on the public website. Requests never fall through to a network client.
window.fetch = async (input, init) => {
  const url = new URL(
    input instanceof Request ? input.url : input,
    location.href,
  );
  const method =
    init?.method ?? (input instanceof Request ? input.method : "GET");
  if (
    method !== "GET" ||
    url.origin !== location.origin ||
    !url.pathname.startsWith("/api/")
  ) {
    requestInstall();
    return Response.json(
      {
        detail: t("Available in the installed app.", "Dostępne po instalacji."),
      },
      { status: 403 },
    );
  }
  const data = read(url);
  return data === undefined
    ? Response.json({ detail: "Unknown example" }, { status: 404 })
    : Response.json(data);
};
// Do not persist chat drafts or read the visitor's preferences.
for (const key of ["localStorage", "sessionStorage"]) {
  const data = new Map<string, string>();
  Object.defineProperty(window, key, {
    value: {
      get length() {
        return data.size;
      },
      clear: () => data.clear(),
      key: (i: number) => [...data.keys()][i] ?? null,
      getItem: (k: string) => data.get(k) ?? null,
      setItem: (k: string, v: string) => data.set(k, String(v)),
      removeItem: (k: string) => data.delete(k),
    },
  });
}
