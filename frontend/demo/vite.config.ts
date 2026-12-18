import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  root: "demo",
  base: "/try/",
  publicDir: "../public",
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: [
      {
        find: /^(?:\.\.\/)+lib\/artifact-url$/,
        replacement: fileURLToPath(new URL("./fixtures.ts", import.meta.url)),
      },
    ],
  },
  build: { outDir: "../dist/demo", emptyOutDir: true, modulePreload: false },
});
