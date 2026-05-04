// src/components/ChatPreview.jsx
// Live chat preview panel on the right side of PromptEditorPage.
// Shows how the current system prompt + augmentation text will feel to a user.
// Currently simulates responses locally — TODO: wire up to a RAG WebSocket endpoint
// so admins can test real retrieval alongside prompt edits.
import { useState, useEffect, useRef } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";

export default function ChatPreview({ sysTxt, augTxt, grtTxt, profileName }) {
  const t = useTheme();
  const [msgs, setMsgs] = useState([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [lang, setLang] = useState("en");
  const ref = useRef(null);

  useEffect(() => { ref.current?.scrollIntoView({ behavior: "smooth" }); }, [msgs]);

  function send() {
    const q = input.trim();
    if (!q || loading) return;
    setInput("");
    setMsgs(p => [...p, { role: "user", text: q }]);
    setLoading(true);
    const isG = /^(hi|hello|namaste|hey|namaskar|हरे\s*कृष्ण|नमस्ते)\s*[!.?]?$/i.test(q);
    setTimeout(() => {
      setMsgs(p => [...p, {
        role: "ai",
        text: isG
          ? "Namaste! I am here with you. What is on your mind today?"
          : `[Preview of "${profileName || "active"}" profile]\nTemplate used: ${isG ? "greeting" : "augmented"} | Language: ${lang}\n\nSystem starts with: "${(sysTxt || "").substring(0, 60)}..."\n\nTo see real Gemini output, send a real query via the mobile app while this profile is active.`,
        preview: true,
      }]);
      setLoading(false);
    }, 700);
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", background: t.bg, borderRadius: 9, border: `1px solid ${t.border}`, overflow: "hidden" }}>
      <div style={{ padding: "7px 12px", borderBottom: `1px solid ${t.border}`, display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
          <I.Eye style={{ color: t.accent2 }} size={14}/>
          <span style={{ fontSize: "0.72rem", fontWeight: 600, color: t.accent2 }}>Preview</span>
          {profileName && <span style={{ fontSize: "0.64rem", color: t.textFaint, marginLeft: 4 }}>— {profileName}</span>}
        </div>
        <select value={lang} onChange={e => setLang(e.target.value)} style={{ background: t.surface2, border: `1px solid ${t.border}`, borderRadius: 5, color: t.textSoft, padding: "2px 6px", fontSize: "0.68rem", outline: "none", fontFamily: "inherit" }}>
          {["en", "hi", "sa", "te", "ta", "bn", "mr"].map(l => <option key={l} value={l}>{l}</option>)}
        </select>
      </div>
      <div style={{ flex: 1, overflowY: "auto", padding: 12, display: "flex", flexDirection: "column", gap: 8 }}>
        {msgs.length === 0 && (
          <div style={{ flex: 1, display: "flex", alignItems: "center", justifyContent: "center", flexDirection: "column", gap: 4, color: t.textFaint }}>
            <I.Shield style={{ color: t.textFaint }} size={24}/>
            <span style={{ fontSize: "0.72rem" }}>Test prompts here</span>
            <span style={{ fontSize: "0.62rem", color: t.textFaint, textAlign: "center", maxWidth: 240, marginTop: 4 }}>
              Local preview — not a live Gemini call. Use your mobile app for real responses with the active profile.
            </span>
          </div>
        )}
        {msgs.map((m, i) => (
          <div key={i} style={{ alignSelf: m.role === "user" ? "flex-end" : "flex-start", maxWidth: "85%" }}>
            <div style={{ padding: "8px 12px", borderRadius: 9, fontSize: "0.8rem", lineHeight: 1.55, whiteSpace: "pre-wrap", background: m.role === "user" ? t.userBubble : t.aiBubble, color: t.text, border: m.role === "ai" ? `1px solid ${t.border}` : "none" }}>
              {m.text}
            </div>
            {m.preview && <div style={{ fontSize: "0.55rem", color: t.textFaint, marginTop: 2, paddingLeft: 3 }}>simulated</div>}
          </div>
        ))}
        {loading && (
          <div style={{ alignSelf: "flex-start", padding: "8px 12px", background: t.aiBubble, borderRadius: 9, border: `1px solid ${t.border}`, display: "flex", gap: 4 }}>
            {[0, 1, 2].map(i => <div key={i} style={{ width: 5, height: 5, borderRadius: "50%", background: t.accent2, animation: `pulse 1.2s infinite ${i * 0.2}s` }}/>)}
          </div>
        )}
        <div ref={ref}/>
      </div>
      <div style={{ padding: "7px 10px", borderTop: `1px solid ${t.border}`, display: "flex", gap: 6 }}>
        <input value={input} onChange={e => setInput(e.target.value)} onKeyDown={e => e.key === "Enter" && send()} placeholder="Test query..." style={{ flex: 1, background: t.surface2, border: `1px solid ${t.border}`, borderRadius: 6, padding: "7px 10px", color: t.text, fontSize: "0.8rem", outline: "none", fontFamily: "inherit" }}/>
        <button onClick={send} disabled={loading} style={{ width: 32, height: 32, borderRadius: 6, background: t.accent2, border: "none", color: "#fff", cursor: loading ? "not-allowed" : "pointer", display: "flex", alignItems: "center", justifyContent: "center", opacity: loading ? 0.4 : 1, flexShrink: 0 }}>
          <I.Send/>
        </button>
      </div>
    </div>
  );
}