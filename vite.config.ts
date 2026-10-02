import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import { fileURLToPath, URL } from "node:url";

// https://vite.dev/config/
export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  server: {
    // The desktop shell (python -m kiassist_utils.main --dev) loads this
    // exact URL, so fail loudly instead of silently moving to another port.
    port: 1420,
    strictPort: true,
  },
  worker: {
    format: 'es',
  },
});
