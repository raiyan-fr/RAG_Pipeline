// src/main.jsx
// Entry point for the RAG Admin Panel frontend. Mounts <App> in StrictMode.
// This is a standalone React (JSX, no TypeScript) app separate from the Ionic
// mobile app — served by the RAG Engine's FastAPI static handler at /admin.

import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App.jsx";

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);