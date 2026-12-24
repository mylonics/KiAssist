import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import vue from "@vitejs/plugin-vue";
import { fileURLToPath, URL } from "node:url";

const path = (name: string) => fileURLToPath(new URL(name, import.meta.url));

// KiAssist's local server (python-lib/kiassist_utils/server.py).
const backend = `127.0.0.1:${process.env.KIASSIST_PORT || 42001}`;

// https://vite.dev/config/
export default defineConfig({
  // The app's window is written in Vue; the dock and the review in React.
  plugins: [vue(), react({ include: /\/src\/dock\/.*\.tsx?$/ })],
  resolve: {
    alias: {
      "@": path("./src"),
    },
  },
  build: {
    rollupOptions: { input: [path("./index.html"), path("./dock.html")] },
  },
  server: {
    // The desktop shell (python -m kiassist_utils.main --dev) loads this
    // exact URL, so fail loudly instead of silently moving to another port.
    port: 1420,
    strictPort: true,
    proxy: {
      "/api": { target: `http://${backend}`, changeOrigin: true },
      "/events": { target: `ws://${backend}`, changeOrigin: true, ws: true },
    },
  },
  worker: {
    format: 'es',
  },
});
