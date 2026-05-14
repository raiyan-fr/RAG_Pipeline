// src/components/ChatPreview.jsx
// Live chat preview panel on the right side of PromptEditorPage.
// Sends real queries to /admin/api/profiles/test and streams Gemini tokens
// via SSE, passing the current unsaved draft prompts as overrides so admins
// test exactly what they are editing — not what is saved in Firestore.
// Supports god-scoped retrieval: selecting a deity narrows the vector search
// to only chunks tagged with that god (e.g. Krishna → Gita + Mahabharata only).
import { useState, useEffect, useRef } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { api } from "../lib/api.js";

const GODS = [
  { value: "",        label: "All Deities" },
  { value: "krishna", label: "Krishna" },
  { value: "shiva",   label: "Shiva" },
  { value: "vishnu",  label: "Vishnu" },
  { value: "rama",    label: "Rama" },
  { value: "devi",    label: "Devi" },
  { value: "hanuman", label: "Hanuman" },
  { value: "ganesh",  label: "Ganesh" },
];

export default function ChatPreview({ sysTxt, augTxt, grtTxt, profileName }) {
  const t = useTheme();
  const [msgs, setMsgs] = useState([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [lang, setLang] = useState("en");
  const [god, setGod] = useState("");
  const [sourceCount, setSourceCount] = useState(null);
  const [suggestions, setSuggestions] = useState([]);
  const ref = useRef(null);
  const abortRef = useRef(null);
  // Stable session ID — persists across messages so history is retained.
  // Reset to a fresh UUID whenever the user clears the chat.
  const sessionId = useRef(crypto.randomUUID());

  function clearChat() {
    sessionId.current = crypto.randomUUID();
    setMsgs([]);
    setSourceCount(null);
    setSuggestions([]);
  }

  useEffect(() => { ref.current?.scrollIntoView({ behavior: "smooth" }); }, [msgs]);

  // Clear chat when prompts change so stale results aren't confusing
  useEffect(() => { clearChat(); }, [sysTxt, augTxt, grtTxt]);

  async function send(overrideQuery) {
    const q = (overrideQuery || input).trim();
    if (!q || loading) return;
    setInput("");
    setSourceCount(null);
    setSuggestions([]);
    setMsgs(p => [...p, { role: "user", text: q }]);
    setLoading(true);

    // Placeholder AI message that we'll stream tokens into
    const aiIdx = msgs.length + 1;
    setMsgs(p => [...p, { role: "ai", text: "", streaming: true }]);

    try {
      const overrides = {
        system_prompt_override: sysTxt || undefined,
        augmented_query_template_override: augTxt || undefined,
        greeting_template_override: grtTxt || undefined,
        god: god || undefined,
        session_id: sessionId.current,
      };

      for await (const evt of api.testPrompt(q, lang, overrides)) {
        if (evt.type === "token") {
          setMsgs(p => p.map((m, i) =>
            i === aiIdx ? { ...m, text: m.text + evt.content } : m
          ));
        } else if (evt.type === "sources") {
          setSourceCount(evt.count);
        } else if (evt.type === "done") {
          setMsgs(p => p.map((m, i) =>
            i === aiIdx ? { ...m, streaming: false } : m
          ));
        } else if (evt.type === "suggestions") {
          setSuggestions(evt.suggestions || []);
        } else if (evt.type === "error") {
          setMsgs(p => p.map((m, i) =>
            i === aiIdx ? { ...m, text: `Error: ${evt.message}`, error: true, streaming: false } : m
          ));
        }
      }
    } catch (err) {
      setMsgs(p => p.map((m, i) =>
        i === aiIdx ? { ...m, text: `Error: ${err.message}`, error: true, streaming: false } : m
      ));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", background: t.bg, borderRadius: 9, border: `1px solid ${t.border}`, overflow: "hidden" }}>
      <div style={{ padding: "7px 12px", borderBottom: `1px solid ${t.border}`, display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
          <I.Eye style={{ color: t.accent2 }} size={14}/>
          <span style={{ fontSize: "0.72rem", fontWeight: 600, color: t.accent2 }}>Live Preview</span>
          {profileName && <span style={{ fontSize: "0.64rem", color: t.textFaint, marginLeft: 4 }}>— {profileName}</span>}
          {sourceCount !== null && (
            <span style={{ fontSize: "0.6rem", color: t.textFaint, marginLeft: 6, background: t.surface2, padding: "1px 6px", borderRadius: 4, border: `1px solid ${t.border}` }}>
              {sourceCount} chunk{sourceCount !== 1 ? "s" : ""} retrieved
            </span>
          )}
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <select value={lang} onChange={e => setLang(e.target.value)} style={{ background: t.surface2, border: `1px solid ${t.border}`, borderRadius: 5, color: t.textSoft, padding: "2px 6px", fontSize: "0.68rem", outline: "none", fontFamily: "inherit" }}>
            {["en", "hi", "sa", "te", "ta", "bn", "mr"].map(l => <option key={l} value={l}>{l}</option>)}
          </select>
          <select value={god} onChange={e => { setGod(e.target.value); clearChat(); }} style={{ background: t.surface2, border: `1px solid ${t.border}`, borderRadius: 5, color: t.textSoft, padding: "2px 6px", fontSize: "0.68rem", outline: "none", fontFamily: "inherit" }}>
            {GODS.map(g => <option key={g.value} value={g.value}>{g.label}</option>)}
          </select>
          <button onClick={clearChat} title="Clear chat" style={{ background: "none", border: "none", color: t.textFaint, cursor: "pointer", padding: "2px 4px", fontSize: "0.7rem" }}>✕</button>
        </div>
      </div>
      <div style={{ flex: 1, overflowY: "auto", padding: 12, display: "flex", flexDirection: "column", gap: 8 }}>
        {msgs.length === 0 && (
          <div style={{ flex: 1, display: "flex", alignItems: "center", justifyContent: "center", flexDirection: "column", gap: 4, color: t.textFaint }}>
            <I.Shield style={{ color: t.textFaint }} size={24}/>
            <span style={{ fontSize: "0.72rem" }}>Test your prompt</span>
            <span style={{ fontSize: "0.62rem", color: t.textFaint, textAlign: "center", maxWidth: 240, marginTop: 4 }}>
              Queries run real retrieval + Gemini using the prompt currently in the editor (even unsaved changes).
            </span>
          </div>
        )}
        {msgs.map((m, i) => (
          <div key={i} style={{ alignSelf: m.role === "user" ? "flex-end" : "flex-start", maxWidth: "85%" }}>
            <div style={{
              padding: "8px 12px", borderRadius: 9, fontSize: "0.8rem", lineHeight: 1.55,
              whiteSpace: "pre-wrap",
              background: m.role === "user" ? t.userBubble : m.error ? "#3d1515" : t.aiBubble,
              color: m.error ? "#ff8080" : t.text,
              border: m.role === "ai" ? `1px solid ${m.error ? "#7d2020" : t.border}` : "none",
            }}>
              {m.text}
              {m.streaming && <span style={{ opacity: 0.5, animation: "pulse 1s infinite" }}>▌</span>}
            </div>
          </div>
        ))}
        {loading && msgs[msgs.length - 1]?.streaming === false && (
          <div style={{ alignSelf: "flex-start", padding: "8px 12px", background: t.aiBubble, borderRadius: 9, border: `1px solid ${t.border}`, display: "flex", gap: 4 }}>
            {[0, 1, 2].map(i => <div key={i} style={{ width: 5, height: 5, borderRadius: "50%", background: t.accent2, animation: `pulse 1.2s infinite ${i * 0.2}s` }}/>)}
          </div>
        )}
        <div ref={ref}/>
      </div>
      {suggestions.length > 0 && (
        <div style={{ padding: "4px 10px 6px", display: "flex", gap: 5, flexWrap: "wrap", borderTop: `1px solid ${t.border}` }}>
          {suggestions.map((s, i) => (
            <button
              key={i}
              onClick={() => send(s)}
              style={{
                background: t.surface2,
                border: `1px solid ${t.accent2}44`,
                borderRadius: 12,
                color: t.accent2,
                fontSize: "0.68rem",
                padding: "3px 10px",
                cursor: "pointer",
                fontFamily: "inherit",
                transition: "background 0.15s",
              }}
            >
              {s}
            </button>
          ))}
        </div>
      )}
      <div style={{ padding: "7px 10px", borderTop: suggestions.length > 0 ? "none" : `1px solid ${t.border}`, display: "flex", gap: 6 }}>
        <input value={input} onChange={e => setInput(e.target.value)} onKeyDown={e => e.key === "Enter" && send()} placeholder="Test query..." style={{ flex: 1, background: t.surface2, border: `1px solid ${t.border}`, borderRadius: 6, padding: "7px 10px", color: t.text, fontSize: "0.8rem", outline: "none", fontFamily: "inherit" }}/>
        <button onClick={() => send()} disabled={loading} style={{ width: 32, height: 32, borderRadius: 6, background: t.accent2, border: "none", color: "#fff", cursor: loading ? "not-allowed" : "pointer", display: "flex", alignItems: "center", justifyContent: "center", opacity: loading ? 0.4 : 1, flexShrink: 0 }}>
          <I.Send/>
        </button>
      </div>
    </div>
  );
}