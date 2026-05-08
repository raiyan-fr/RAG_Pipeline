import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Vite config for the RAG admin panel.
//
// Build output path:
//   Default: ./dist — run `npm run build`, then copy dist/* into rag-engine/static/
//   OR set OUT_DIR env to write directly into rag-engine/static:
//     OUT_DIR=../rag-engine/static npm run build
//
// Dev mode (`npm run dev`):
//   Vite serves on http://localhost:5173
//   All /admin/api/* calls are proxied to http://localhost:8080 (your local FastAPI)
//   Change the proxy target below if your local backend runs elsewhere.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: process.env.OUT_DIR || "dist",
    emptyOutDir: true,
    // Produce a single file structure that can be dropped into static/
    rollupOptions: {
      output: {
        entryFileNames: "assets/[name].js",
        chunkFileNames: "assets/[name].js",
        assetFileNames: "assets/[name].[ext]",
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      "/admin/api": {
        target: "http://localhost:8090",
        changeOrigin: true,
      },
    },
  },
  // When served from rag-engine/static/ by FastAPI, root is /static/
  // During dev, root is /
  base: process.env.STATIC_BASE || "/",
});
