import preact from "@preact/preset-vite"
import { defineConfig } from "vitest/config"
import { serviceWorker } from "./scripts/swPlugin.ts"

export default defineConfig({
  plugins: [preact(), serviceWorker()],
  build: {
    // Keeps the polyfill out of index.html: the CSP forbids inline scripts.
    modulePreload: { polyfill: false },
    // One CSS file, no inline styles.
    cssCodeSplit: false,
    assetsInlineLimit: 0,
  },
  server: {
    proxy: { "/v1": { target: "http://127.0.0.1:8080", ws: true } },
  },
  test: {
    environment: "happy-dom",
    setupFiles: ["fake-indexeddb/auto"],
  },
})
