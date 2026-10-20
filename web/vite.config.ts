import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The FastAPI backend (CONTRACTS.md §8, §v6). In production FastAPI serves
// web/dist at /app on the same origin, so every fetch("/api/...") and every
// iframe src ("/workbook", "/data", "/arch") is same-origin. In dev the Vite
// server sits on another port, so those paths are proxied through to 8020.
const BACKEND = "http://127.0.0.1:8020";

// Paths the dev server hands to the backend untouched: the JSON API, the PoC
// pages embedded as tabs, their shared theme assets, and the favicon.
const PASSTHROUGH = [
  "/api",
  "/static",
  "/legacy",
  "/workbook",
  "/data",
  "/arch",
  "/scenarios",
  "/demand",
  "/concurrent",
  "/ctp",
  "/bench",
  "/network",
  "/favicon.ico",
];

export default defineConfig({
  base: "/app/",
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: false,
    proxy: Object.fromEntries(
      PASSTHROUGH.map((p) => [p, { target: BACKEND, changeOrigin: true }]),
    ),
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    sourcemap: false,
    // AG-Grid and antd are large by nature; splitting them keeps the app
    // chunk small so a UI change does not invalidate the vendor cache.
    chunkSizeWarningLimit: 1500,
    rollupOptions: {
      output: {
        manualChunks(id) {
          // React Flow + dagre (supply network) and their private deps
          if (
            id.includes("node_modules/@xyflow") || id.includes("node_modules/@dagrejs") ||
            id.includes("node_modules/zustand") || id.includes("node_modules/classcat") ||
            id.includes("node_modules/d3-zoom") || id.includes("node_modules/d3-drag") ||
            id.includes("node_modules/d3-selection")
          ) {
            return "graph";
          }
          if (id.includes("node_modules/ag-grid-")) return "ag-grid";
          if (id.includes("node_modules/antd") || id.includes("node_modules/@ant-design") ||
              id.includes("node_modules/rc-") || id.includes("node_modules/@rc-component")) {
            return "antd";
          }
          if (id.includes("node_modules/react") || id.includes("node_modules/scheduler")) {
            return "react";
          }
          return undefined;
        },
      },
    },
  },
});
