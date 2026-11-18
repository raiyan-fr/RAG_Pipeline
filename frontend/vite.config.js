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
    // Hashed filenames — the panel is served without cache headers, so a
    // stable "assets/index.js" name let browsers keep replaying stale bundles
    // after every rebuild (new tab included). A content hash makes each build
    // a brand-new URL; index.html (revalidated on reload) points at it.
    rollupOptions: {
      output: {
        entryFileNames: "assets/[name]-[hash].js",
        chunkFileNames: "assets/[name]-[hash].js",
        assetFileNames: "assets/[name]-[hash].[ext]",
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      "/admin/api": {
        // API_TARGET=https://<rag-engine url> npm run dev → this UI on real data.
        target: process.env.API_TARGET || "http://localhost:8090",
        changeOrigin: true,
      },
    },
  },
  // When served from rag-engine/static/ by FastAPI, root is /static/
  // During dev, root is /
  base: process.env.STATIC_BASE || "/",
});
