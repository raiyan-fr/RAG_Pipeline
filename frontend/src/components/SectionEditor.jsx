// src/components/SectionEditor.jsx
// Structured prompt editor used inside PromptEditorPage.
// Parses a raw prompt string into named sections (## headings), lets admins
// toggle sections on/off and edit content per-section, then serializes back.
// parseSections() and sectionsToText() are exported for use by PromptEditorPage.
import { useState } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { Toggle, Badge } from "./primitives.jsx";

const uuid = () => (crypto?.randomUUID?.() ?? Math.random().toString(36).slice(2));

export function parseSections(text) {
  const lines = (text || "").split("\n");
  const sections = [];
  let cur = null;
  for (const line of lines) {
    const isHead = /^[A-Z]/.test(line.trim()) && (line.includes(":") || line.includes("—")) && !line.startsWith("-") && !line.startsWith("{");
    const isBullet = line.trim().startsWith("- ");
    if (isHead && !isBullet) {
      if (cur) sections.push(cur);
      cur = { id: uuid(), header: line.trim(), lines: [], enabled: true };
    } else if (isBullet && cur) {
      cur.lines.push({ id: uuid(), text: line.trim().slice(2), enabled: true });
    } else if (line.trim() && cur) {
      cur.lines.push({ id: uuid(), text: line.trim(), enabled: true });
    } else if (line.trim() && !cur) {
      cur = { id: uuid(), header: line.trim(), lines: [], enabled: true };
    }
  }
  if (cur) sections.push(cur);
  return sections;
}

export function sectionsToText(s) {
  return s.filter(x => x.enabled).map(x => {
    const b = x.lines.filter(l => l.enabled)
      .map(l => (l.text.startsWith("{") || l.text.startsWith("QUESTION") || l.text.startsWith("USER"))
        ? l.text
        : `- ${l.text}`).join("\n");
    return x.header ? `${x.header}\n${b}` : b;
  }).join("\n\n");
}

export default function SectionEditor({ sections, onChange, label }) {
  const t = useTheme();
  const [exp, setExp] = useState(new Set(sections.map(s => s.id)));

  return (
    <div>
      <div style={{ fontSize: "0.68rem", textTransform: "uppercase", letterSpacing: "0.08em", color: t.textMuted, marginBottom: 10, fontWeight: 600 }}>
        {label}
      </div>
      <div style={{ display: "flex", flexDirection: "column", gap: 5 }}>
        {sections.map(sec => (
          <div key={sec.id} style={{
            background: sec.enabled ? t.surface : t.bgAlt,
            border: `1px solid ${sec.enabled ? t.border : t.surface2}`,
            borderRadius: 9, overflow: "hidden",
            opacity: sec.enabled ? 1 : 0.4, transition: "all 0.2s",
          }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "8px 12px" }}>
              <Toggle on={sec.enabled} onChange={() => onChange(sections.map(s => s.id === sec.id ? { ...s, enabled: !s.enabled } : s))}/>
              <div onClick={() => setExp(p => { const n = new Set(p); n.has(sec.id) ? n.delete(sec.id) : n.add(sec.id); return n; })}
                   style={{ flex: 1, display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                <span style={{ fontSize: "0.78rem", color: sec.enabled ? t.accent : t.textMuted, fontWeight: 600, fontFamily: "'DM Mono',monospace" }}>
                  {sec.header || "(preamble)"}
                </span>
                <I.ChevDown style={{ color: t.textFaint, transform: exp.has(sec.id) ? "rotate(180deg)" : "none", transition: "transform 0.2s" }}/>
              </div>
              <Badge color="muted">{sec.lines.filter(l => l.enabled).length}/{sec.lines.length}</Badge>
            </div>
            {exp.has(sec.id) && sec.enabled && (
              <div style={{ padding: "0 12px 10px", display: "flex", flexDirection: "column", gap: 3 }}>
                {sec.lines.map(line => (
                  <div key={line.id} style={{
                    display: "flex", alignItems: "flex-start", gap: 7, padding: "5px 8px",
                    borderRadius: 6,
                    background: line.enabled ? t.surface2 : "transparent",
                    border: `1px solid ${line.enabled ? t.border : "transparent"}`,
                    opacity: line.enabled ? 1 : 0.35,
                  }}>
                    <Toggle on={line.enabled} onChange={() => onChange(sections.map(s => s.id === sec.id ? { ...s, lines: s.lines.map(l => l.id === line.id ? { ...l, enabled: !l.enabled } : l) } : s))}/>
                    <input value={line.text} onChange={e => onChange(sections.map(s => s.id === sec.id ? { ...s, lines: s.lines.map(l => l.id === line.id ? { ...l, text: e.target.value } : l) } : s))}
                           style={{ flex: 1, background: "transparent", border: "none", color: t.textSoft, fontSize: "0.77rem", fontFamily: "'DM Mono',monospace", outline: "none", padding: "2px 0", lineHeight: 1.5 }}/>
                    <button onClick={() => onChange(sections.map(s => s.id === sec.id ? { ...s, lines: s.lines.filter(l => l.id !== line.id) } : s))}
                            style={{ background: "transparent", border: "none", color: t.textFaint, cursor: "pointer", padding: 2, opacity: 0.4, display: "flex" }}
                            onMouseEnter={e => e.currentTarget.style.opacity = 1}
                            onMouseLeave={e => e.currentTarget.style.opacity = 0.4}>
                      <I.Trash/>
                    </button>
                  </div>
                ))}
                <button onClick={() => onChange(sections.map(s => s.id === sec.id ? { ...s, lines: [...s.lines, { text: "New instruction", enabled: true, id: uuid() }] } : s))}
                        style={{ display: "flex", alignItems: "center", gap: 5, justifyContent: "center", padding: "5px 10px", borderRadius: 6, background: "transparent", border: `1px dashed ${t.border}`, color: t.textMuted, fontSize: "0.7rem", cursor: "pointer", fontFamily: "inherit" }}>
                  <I.Plus size={12}/> Add
                </button>
              </div>
            )}
          </div>
        ))}
        <button onClick={() => onChange([...sections, { id: uuid(), header: "NEW SECTION:", lines: [], enabled: true }])}
                style={{ display: "flex", alignItems: "center", gap: 5, justifyContent: "center", padding: "8px 12px", borderRadius: 7, background: "transparent", border: `1px dashed ${t.border}`, color: t.textMuted, fontSize: "0.75rem", cursor: "pointer", fontFamily: "inherit", marginTop: 4 }}>
          <I.Plus size={13}/> Add Section
        </button>
      </div>
    </div>
  );
}