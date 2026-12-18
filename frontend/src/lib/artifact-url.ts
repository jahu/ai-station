export function artifactUrl(id: string, variant: "file" | "thumbnail") {
  return `/api/artifacts/${id}/${variant}`;
}
