// src/components/primitives.jsx
// Shared UI primitives for the RAG Admin Panel — no external component library.
// Exports: Btn (button with variant/size/active states), Toggle (on/off switch),
// Badge (status chip), Toast (auto-dismiss notification overlay).
import { useEffect } from "react";
import { useTheme } from "../lib/theme.js";

export function Btn({ children, variant = "default", size = "sm", active, disabled, onClick, style: sx, title }) {
  const t = useTheme();
  const base = {
    display: "inline-flex", alignItems: "center", gap: 6,
    fontFamily: "inherit", borderRadius: 7,
    cursor: disabled ? "not-allowed" : "pointer",
    fontSize: size === "xs" ? "0.72rem" : "0.8rem",
    fontWeight: 500,
    padding: size === "xs" ? "5px 10px" : "7px 14px",
    transition: "all 0.15s ease", border: "none",
    opacity: disabled ? 0.4 : 1, whiteSpace: "nowrap",
  };
  const v = {
    default: { background: t.surface2, color: t.textSoft, border: `1px solid ${t.border}` },
    primary: { background: t.accent, color: "#0c0b12", fontWeight: 600 },
    ghost:   { background: active ? t.accentMuted : "transparent", color: active ? t.accent : t.textMuted, border: `1px solid ${active ? t.borderLight : "transparent"}` },
    danger:  { background: "rgba(232,92,106,0.1)", color: t.error, border: "1px solid rgba(232,92,106,0.2)" },
  };
  return <button onClick={onClick} disabled={disabled} title={title} style={{ ...base, ...v[variant], ...sx }}>{children}</button>;
}

export function Toggle({ on, onChange, size = "sm" }) {
  const t = useTheme();
  const w = size === "sm" ? 34 : 42;
  const h = size === "sm" ? 19 : 24;
  const d = size === "sm" ? 15 : 20;
  return (
    <button onClick={() => onChange(!on)} style={{
      width: w, height: h, borderRadius: h, position: "relative",
      cursor: "pointer", background: on ? t.success : t.surface2,
      border: `1px solid ${on ? "rgba(61,189,111,0.3)" : t.border}`,
      transition: "all 0.2s ease", flexShrink: 0, padding: 0,
    }}>
      <div style={{
        width: d, height: d, borderRadius: "50%",
        position: "absolute", top: (h - d) / 2 - 1,
        left: on ? w - d - 3 : 2,
        background: on ? "#fff" : t.textMuted,
        transition: "all 0.2s ease",
      }}/>
    </button>
  );
}

export function Badge({ children, color }) {
  const t = useTheme();
  const c = {
    accent:  { bg: t.accentMuted,  fg: t.accent,  b: "rgba(212,168,67,0.2)" },
    accent2: { bg: t.accent2Muted, fg: t.accent2, b: "rgba(139,124,247,0.2)" },
    success: { bg: "rgba(61,189,111,0.1)", fg: t.success, b: "rgba(61,189,111,0.2)" },
    muted:   { bg: t.surface2, fg: t.textMuted, b: t.border },
    error:   { bg: "rgba(232,92,106,0.1)", fg: t.error, b: "rgba(232,92,106,0.2)" },
    warning: { bg: "rgba(232,169,76,0.1)", fg: t.warning, b: "rgba(232,169,76,0.2)" },
  }[color] || { bg: t.surface2, fg: t.textMuted, b: t.border };
  return <span style={{
    fontSize: "0.65rem", padding: "2px 8px", borderRadius: 20,
    background: c.bg, color: c.fg, border: `1px solid ${c.b}`,
    fontWeight: 500, letterSpacing: "0.02em",
  }}>{children}</span>;
}

export function Toast({ message, type, onClose }) {
  const t = useTheme();
  useEffect(() => { const x = setTimeout(onClose, 3500); return () => clearTimeout(x); }, [onClose]);
  return (
    <div style={{
      position: "fixed", top: 16, right: 16, zIndex: 9999,
      padding: "11px 18px", borderRadius: 10,
      background: t.surface, border: `1px solid ${t.border}`,
      color: t.text, fontSize: "0.82rem",
      display: "flex", alignItems: "center", gap: 8,
      animation: "toastIn 0.3s ease",
      boxShadow: "0 8px 30px rgba(0,0,0,0.3)",
      maxWidth: 420,
    }}>
      <div style={{
        width: 6, height: 6, borderRadius: "50%",
        background: { success: t.success, error: t.error, info: t.accent2 }[type] || t.accent,
      }}/>
      <span style={{ whiteSpace: "pre-wrap" }}>{message}</span>
    </div>
  );
}