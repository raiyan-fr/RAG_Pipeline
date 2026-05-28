// src/pages/HindiRomanWordsPage.jsx
// Manage the list of Romanized Hindi words used for language detection in TTS.
// Persists to Firestore via PUT /admin/api/hindi-roman-words; changes take effect
// immediately without a backend restart.
import { useState, useEffect } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { Btn, Toast } from "../components/primitives.jsx";
import { api } from "../lib/api.js";

export default function HindiRomanWordsPage() {
  const t = useTheme();
  const [words, setWords] = useState([]);
  const [filter, setFilter] = useState("");
  const [newWord, setNewWord] = useState("");
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [loading, setLoading] = useState(true);
  const [toast, setToast] = useState(null);

  useEffect(() => {
    api.getHindiRomanWords()
      .then(w => setWords(w || []))
      .catch(err => setToast({ message: err.message, type: "error" }))
      .finally(() => setLoading(false));
  }, []);

  function addWord() {
    const w = newWord.trim().toLowerCase();
    if (!w) return;
    if (words.includes(w)) {
      setToast({ message: `"${w}" is already in the list`, type: "error" });
      return;
    }
    setWords(prev => [...prev, w].sort());
    setNewWord("");
    setDirty(true);
  }

  function removeWord(word) {
    setWords(prev => prev.filter(w => w !== word));
    setDirty(true);
  }

  async function save() {
    setSaving(true);
    try {
      await api.updateHindiRomanWords(words);
      setDirty(false);
      setToast({ message: "Word list saved successfully", type: "success" });
    } catch (err) {
      setToast({ message: err.message, type: "error" });
    } finally {
      setSaving(false);
    }
  }

  const visible = words.filter(w => !filter || w.includes(filter.toLowerCase().trim()));

  const inp = {
    padding: "8px 12px", background: t.bg, border: `1px solid ${t.border}`,
    borderRadius: 7, color: t.text, fontSize: "0.82rem", outline: "none",
    fontFamily: "inherit",
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", overflow: "hidden" }}>
      {toast && <Toast {...toast} onClose={() => setToast(null)} />}

      {/* Header */}
      <div style={{ padding: "12px 20px", borderBottom: `1px solid ${t.border}`, background: t.bgAlt, flexShrink: 0, display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <div>
          <h2 style={{ fontSize: "1.05rem", fontWeight: 700, color: t.text, margin: 0, fontFamily: "'Instrument Serif',Georgia,serif" }}>
            Hindi-Roman Detection Words
          </h2>
          <p style={{ fontSize: "0.66rem", color: t.textMuted, margin: "2px 0 0" }}>
            Words used to detect Romanized Hindi in user queries — changes take effect immediately
          </p>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <span style={{ fontSize: "0.72rem", color: t.textFaint }}>{words.length} words</span>
          {dirty && (
            <Btn variant="primary" onClick={save} disabled={saving}>
              <I.Save size={13}/> {saving ? "Saving…" : "Save changes"}
            </Btn>
          )}
        </div>
      </div>

      <div style={{ flex: 1, overflowY: "auto", padding: 20, display: "flex", flexDirection: "column", gap: 16 }}>

        {/* Add word */}
        <div style={{ background: t.surface, border: `1px solid ${t.border}`, borderRadius: 10, overflow: "hidden" }}>
          <div style={{ padding: "10px 16px", borderBottom: `1px solid ${t.border}`, background: t.bgAlt }}>
            <span style={{ fontSize: "0.7rem", color: t.textMuted, textTransform: "uppercase", letterSpacing: "0.08em", fontWeight: 600 }}>
              Add Word
            </span>
          </div>
          <div style={{ padding: "12px 16px", display: "flex", gap: 8 }}>
            <input
              placeholder="Type a word and press Enter or click Add…"
              value={newWord}
              onChange={e => setNewWord(e.target.value)}
              onKeyDown={e => e.key === "Enter" && addWord()}
              style={{ ...inp, flex: 1 }}
              autoFocus
            />
            <Btn variant="primary" onClick={addWord}><I.Plus size={13}/> Add</Btn>
          </div>
        </div>

        {/* Word list */}
        <div style={{ background: t.surface, border: `1px solid ${t.border}`, borderRadius: 10, overflow: "hidden", flex: 1, display: "flex", flexDirection: "column" }}>
          <div style={{ padding: "10px 16px", borderBottom: `1px solid ${t.border}`, background: t.bgAlt, display: "flex", alignItems: "center", justifyContent: "space-between" }}>
            <span style={{ fontSize: "0.7rem", color: t.textMuted, textTransform: "uppercase", letterSpacing: "0.08em", fontWeight: 600 }}>
              Word List
            </span>
            <input
              placeholder="Filter…"
              value={filter}
              onChange={e => setFilter(e.target.value)}
              style={{ ...inp, padding: "5px 10px", fontSize: "0.74rem", width: 180 }}
            />
          </div>

          <div style={{ padding: "14px 16px", display: "flex", flexWrap: "wrap", gap: 7, overflowY: "auto" }}>
            {loading && (
              <span style={{ fontSize: "0.78rem", color: t.textMuted }}>Loading…</span>
            )}
            {!loading && visible.length === 0 && (
              <span style={{ fontSize: "0.78rem", color: t.textMuted }}>
                {filter ? `No words match "${filter}".` : "No words yet — add one above."}
              </span>
            )}
            {visible.map(w => (
              <span key={w} style={{
                display: "inline-flex", alignItems: "center", gap: 5,
                padding: "4px 10px 4px 12px", borderRadius: 20,
                background: t.surface2, border: `1px solid ${t.border}`,
                fontSize: "0.78rem", color: t.text, fontFamily: "'DM Mono',monospace",
              }}>
                {w}
                <button
                  onClick={() => removeWord(w)}
                  title="Remove"
                  style={{
                    background: "none", border: "none", cursor: "pointer",
                    color: t.textFaint, padding: "0 2px", lineHeight: 1,
                    fontSize: "1rem", display: "flex", alignItems: "center",
                    borderRadius: 4,
                  }}
                >×</button>
              </span>
            ))}
          </div>
        </div>

        {/* Sticky save bar when dirty */}
        {dirty && (
          <div style={{
            background: t.bgAlt, border: `1px solid ${t.border}`, borderRadius: 10,
            padding: "10px 16px", display: "flex", alignItems: "center", justifyContent: "space-between",
          }}>
            <span style={{ fontSize: "0.76rem", color: t.textMuted }}>You have unsaved changes.</span>
            <Btn variant="primary" onClick={save} disabled={saving}>
              <I.Save size={13}/> {saving ? "Saving…" : "Save changes"}
            </Btn>
          </div>
        )}
      </div>
    </div>
  );
}
