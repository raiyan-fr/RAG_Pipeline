// src/pages/LoginScreen.jsx
// Login screen for the RAG Admin Panel. Supports two auth flows:
//   API Key mode    — paste a shared X-API-Key (stored in localStorage)
//   Email+Password  — creates an X-Admin-Session token via POST /admin/auth/login
// Base URL is also entered here and persisted to localStorage.
import { useState } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { auth, api } from "../lib/api.js";

export default function LoginScreen({ onLogin }) {
  const t = useTheme();
  const [base, setBase] = useState(auth.base() || "");
  const [apiKey, setApiKey] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [mode, setMode] = useState("key");
  const [loading, setLoading] = useState(false);

  const inp = {
    width: "100%", padding: "11px 14px", background: t.bg,
    border: `1px solid ${t.border}`, borderRadius: 8,
    color: t.text, fontSize: "0.88rem", outline: "none",
    fontFamily: "inherit", transition: "border-color 0.15s",
  };

  async function handleLogin() {
    setError("");
    if (!base.trim()) { setError("API base URL required"); return; }
    auth.setBase(base.trim());
    setLoading(true);
    try {
      if (mode === "key") {
        if (!apiKey.trim()) throw new Error("API key required");
        auth.setApiKey(apiKey.trim());
        const who = await api.whoami();
        if (!who.ok) throw new Error("Key validated but server returned not-ok");
        onLogin({
          role: who.role || "super_admin",
          apiKey: apiKey.trim(),
          email: who.email || null,
          name: who.name || `Key: ${who.name || "team"}`,
          userId: who.user_id || null,
          clientId: who.client_id || null,
        });
      } else {
        if (!email.trim() || !password.trim()) throw new Error("Email and password required");
        const session = await api.login(email.trim(), password);
        auth.setSession(session.session_token, session.user);
        const who = await api.whoami();
        onLogin({
          role: who.role || "developer",
          apiKey: null,
          email: who.email,
          name: who.name || who.email,
          userId: who.user_id,
          clientId: who.client_id,
        });
      }
    } catch (ex) {
      auth.clear();
      setError(ex.message || "Login failed");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div style={{ height: "100vh", width: "100vw", display: "flex", alignItems: "center", justifyContent: "center", background: t.bg, position: "relative", overflow: "hidden" }}>
      <div style={{ position: "absolute", inset: 0, opacity: 0.025, backgroundImage: `radial-gradient(${t.accent} 1px, transparent 1px)`, backgroundSize: "40px 40px" }}/>
      <div style={{ background: t.surface, border: `1px solid ${t.border}`, borderRadius: 16, padding: "40px 34px", width: "min(440px, 92vw)", position: "relative", zIndex: 1, boxShadow: "0 24px 80px rgba(0,0,0,0.25)" }}>
        <div style={{ textAlign: "center", marginBottom: 28 }}>
          <I.Shield style={{ color: t.accent, margin: "0 auto 14px", display: "block" }} size={36}/>
          <h1 style={{ fontSize: "1.4rem", fontWeight: 700, color: t.text, margin: 0, fontFamily: "'Instrument Serif',Georgia,serif" }}>HareHareAI</h1>
          <p style={{ fontSize: "0.78rem", color: t.textMuted, marginTop: 6, letterSpacing: "0.04em" }}>RAG Engine Administration</p>
        </div>

        <label style={{ fontSize: "0.7rem", color: t.textMuted, fontWeight: 600, display: "block", marginBottom: 6, textTransform: "uppercase", letterSpacing: "0.08em" }}>RAG API Base URL</label>
        <input value={base} onChange={e => setBase(e.target.value)} placeholder="https://rag-engine-xxxx.run.app" style={{ ...inp, marginBottom: 18 }}/>

        <div style={{ display: "flex", gap: 2, marginBottom: 18, background: t.surface2, borderRadius: 8, padding: 3 }}>
          {[["key", "API Key"], ["email", "Email + Password"]].map(([id, label]) => (
            <button key={id} onClick={() => { setMode(id); setError(""); }} style={{
              flex: 1, padding: "9px 0", borderRadius: 6, border: "none",
              fontSize: "0.78rem", fontWeight: 500, cursor: "pointer",
              fontFamily: "inherit",
              background: mode === id ? t.surface : "transparent",
              color: mode === id ? t.text : t.textMuted,
              transition: "all 0.15s",
            }}>{label}</button>
          ))}
        </div>

        {mode === "key" ? (
          <div>
            <label style={{ fontSize: "0.7rem", color: t.textMuted, fontWeight: 600, display: "block", marginBottom: 6, textTransform: "uppercase", letterSpacing: "0.08em" }}>API Key</label>
            <input type="password" value={apiKey} onChange={e => setApiKey(e.target.value)} onKeyDown={e => e.key === "Enter" && handleLogin()} placeholder="hhai_..." style={inp}/>
            <p style={{ fontSize: "0.66rem", color: t.textFaint, marginTop: 8 }}>Shared team key created via <code style={{ color: t.textMuted }}>scripts/create_api_key.py</code></p>
          </div>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            <div>
              <label style={{ fontSize: "0.7rem", color: t.textMuted, fontWeight: 600, display: "block", marginBottom: 6, textTransform: "uppercase", letterSpacing: "0.08em" }}>Email</label>
              <input type="email" value={email} onChange={e => setEmail(e.target.value)} placeholder="dev@company.com" style={inp}/>
            </div>
            <div>
              <label style={{ fontSize: "0.7rem", color: t.textMuted, fontWeight: 600, display: "block", marginBottom: 6, textTransform: "uppercase", letterSpacing: "0.08em" }}>Password</label>
              <input type="password" value={password} onChange={e => setPassword(e.target.value)} onKeyDown={e => e.key === "Enter" && handleLogin()} placeholder="••••••••" style={inp}/>
            </div>
            <p style={{ fontSize: "0.66rem", color: t.textFaint }}>Developer/client login. Password reset flow coming in Tier 2.</p>
          </div>
        )}

        {error && <p style={{ color: t.error, fontSize: "0.78rem", marginTop: 12 }}>{error}</p>}

        <button onClick={handleLogin} disabled={loading} style={{
          width: "100%", padding: "12px", marginTop: 22, borderRadius: 10,
          background: t.accent, color: "#0c0b12", border: "none",
          fontWeight: 700, fontSize: "0.9rem",
          cursor: loading ? "not-allowed" : "pointer",
          fontFamily: "inherit", letterSpacing: "0.02em",
          opacity: loading ? 0.6 : 1,
        }}>{loading ? "Authenticating..." : "Authenticate"}</button>
      </div>
    </div>
  );
}
