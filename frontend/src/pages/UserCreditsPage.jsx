// src/pages/UserCreditsPage.jsx
// Hand-give free chat credits to one user, or switch unlimited chat on/off for
// a test/staff account. rag-engine proxies to the MAIN server (it owns
// users/{uid}); the admin secret stays server-side. Super-admin only.
import { useState } from "react";
import { useTheme } from "../lib/theme.js";
import { Btn, Toast } from "../components/primitives.jsx";
import { api } from "../lib/api.js";

export default function UserCreditsPage() {
  const t = useTheme();
  const [user, setUser] = useState("");
  const [messages, setMessages] = useState(10);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState(null);

  async function run(fn, ok) {
    setBusy(true);
    try { setToast({ message: ok(await fn()), type: "success" }); }
    catch (err) { setToast({ message: err.message, type: "error" }); }
    finally { setBusy(false); }
  }

  const who = user.trim();
  const inp = {
    padding: "8px 12px", background: t.bg, border: `1px solid ${t.border}`,
    borderRadius: 7, color: t.text, fontSize: "0.82rem", outline: "none",
    fontFamily: "inherit", boxSizing: "border-box",
  };
  const label = {
    fontSize: "0.68rem", color: t.textMuted, textTransform: "uppercase",
    letterSpacing: "0.08em", fontWeight: 600, marginBottom: 6,
  };

  return (
    <div style={{ height: "100%", overflowY: "auto" }}>
      {toast && <Toast {...toast} onClose={() => setToast(null)} />}
      <div style={{ padding: "12px 20px", borderBottom: `1px solid ${t.border}`, background: t.bgAlt }}>
        <h2 style={{ fontSize: "1.05rem", fontWeight: 700, color: t.text, margin: 0, fontFamily: "'Instrument Serif',Georgia,serif" }}>
          User Credits
        </h2>
        <p style={{ fontSize: "0.66rem", color: t.textMuted, margin: "2px 0 0" }}>
          Give free chat credits to one user, or make a test account unlimited
        </p>
      </div>

      <div style={{ padding: 20, display: "flex", flexDirection: "column", gap: 18, maxWidth: 460 }}>
        <div>
          <div style={label}>User — uid or phone number</div>
          <input value={user} onChange={e => setUser(e.target.value)} placeholder="9898989898 or Firebase uid" style={{ ...inp, width: "100%" }} />
        </div>

        <div>
          <div style={label}>Free chat credits</div>
          <div style={{ display: "flex", gap: 10 }}>
            <input type="number" min={1} max={1000} value={messages} onChange={e => setMessages(Number(e.target.value))} style={{ ...inp, width: 110 }} />
            <Btn variant="primary" disabled={!who || busy || !(messages >= 1 && messages <= 1000)}
              onClick={() => run(() => api.grantUserCredits(who, messages),
                r => `Gave ${r.granted} credits — balance now ${r.messages_remaining} (uid ${r.uid})`)}>
              Give credits
            </Btn>
          </div>
        </div>

        <div>
          <div style={label}>Unlimited chat (test / staff accounts)</div>
          <div style={{ display: "flex", gap: 10 }}>
            <Btn variant="primary" disabled={!who || busy}
              onClick={() => run(() => api.setUserUnlimited(who, true), r => `Unlimited ON for uid ${r.uid}`)}>
              Turn on
            </Btn>
            <Btn disabled={!who || busy}
              onClick={() => run(() => api.setUserUnlimited(who, false), r => `Unlimited OFF for uid ${r.uid}${r.unlimited ? " (still unlimited via a paid plan)" : ""}`)}>
              Turn off
            </Btn>
          </div>
        </div>
      </div>
    </div>
  );
}
