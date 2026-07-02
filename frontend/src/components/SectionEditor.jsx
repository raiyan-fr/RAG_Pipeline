// src/components/SectionEditor.jsx
// Structured prompt editor used inside PromptEditorPage.
//
// THREE-LEVEL hierarchy (mirrors how the V11 stage-machine prompt is authored):
//   L1  SECTION   — a top-level ALL-CAPS heading: "WHO YOU ARE", "RULE 6 — …",
//                   "CONVERSATION FLOW …", "STAGE: WISDOM", "SPECIAL CASE …".
//   L2  SUB-SECTION — a heading that belongs to a stage: "GOAL: …", "LENGTH: …".
//                   It nests UNDER the preceding L1 (so a STAGE owns its GOAL and
//                   its LENGTH, and a stage's word-cap is never mistaken for a
//                   sibling of the next stage). Add labels to SUBSECTION_LABELS to
//                   nest more.
//   L3  LINE      — an instruction line (bullet or prose) under a section or a
//                   sub-section.
//
// parseSections()/sectionsToText() round-trip LOSSLESSLY: every line remembers
// whether a blank line followed it in the source (`blankAfter`), so serialising
// back reproduces the exact paragraph spacing that is sent to the LLM. This is
// what keeps the default prompt, the Firestore-saved prompt, and the text the
// model actually receives byte-consistent. All three are exported for reuse.
import { useState } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { Toggle, Badge } from "./primitives.jsx";

const uuid = () => (crypto?.randomUUID?.() ?? Math.random().toString(36).slice(2));

// First words (of a heading's ALL-CAPS label) that START a top-level L1 section.
// This is the ONLY per-prompt knob: any heading whose first word is one of these
// opens a new L1; ANY OTHER heading nests as an L2 sub-section under the current
// parent — GOAL / LENGTH under a STAGE, but equally any sub-heading under a RULE
// or any other parent. So the three-layer parent → sub-section → line structure
// applies UNIVERSALLY, not just to stages, and is adopted by default for every
// prompt loaded into the editor. When a new prompt version introduces a new
// top-level heading keyword, add its first word here so it stays a parent.
const L1_LABELS = new Set(["STAGE", "RULE", "WHO", "CONVERSATION", "SPECIAL", "THE", "CHECK"]);

// A line is a SECTION HEADER only when its label (the text before the first ':'
// or dash) is written in ALL CAPS — e.g. "RULE 6 — HOW TO WRITE A VERSE",
// "WHO YOU ARE", "STAGE: UNDERSTAND". A sentence-case line that merely contains a
// ':' or '—' ("When you quote … write it like this:", "Your DEITY IDENTITY block
// … — follow that exact shape") is PROSE belonging under its heading, not a new
// section. The old heuristic (any capitalised line with ':'/'—') promoted those
// sub-lines to siblings, flattening the hierarchy and breaking parent toggles.
export function isHeadingLine(line) {
  const t = (line || "").trim();
  if (!t || /^[-{>]/.test(t)) return false;
  const title = t.split(/[:—–-]/)[0].trim();   // label before the first ':' or dash
  const letters = title.replace(/[^A-Za-z]/g, "");
  if (letters.length < 2) return false;
  const allCaps = letters === letters.toUpperCase();
  const words = title.split(/\s+/).filter(Boolean).length;
  return allCaps && words <= 10;               // short, ALL-CAPS label = a heading
}

// The label of a heading line = the text before the first ':'/dash, upper-cased.
function headingLabel(line) {
  return (line || "").split(/[:—–-]/)[0].trim().toUpperCase();
}
// The first word of that label — "STAGE" from "STAGE: WISDOM", "SPECIAL" from
// "SPECIAL CASE — …", "RULE" from "RULE 9 — …". Used for L1-vs-L2 nesting.
function headingFirstWord(line) {
  return headingLabel(line).split(/\s+/)[0];
}

export function parseSections(text) {
  const rawLines = (text || "").split("\n");
  const sections = [];
  let curL1 = null;   // current top-level section
  let curL2 = null;   // current sub-section under curL1 (null = attach lines to curL1)
  let last = null;    // last node emitted (header or line) — receives `blankAfter`

  const startL1 = (header) => {
    curL1 = { id: uuid(), header, lines: [], children: [], enabled: true, blankAfter: false };
    sections.push(curL1);
    curL2 = null;
    last = curL1;
  };

  for (const raw of rawLines) {
    const line = raw.trim();
    if (!line) {                       // blank line → remember the gap on the last node
      if (last) last.blankAfter = true;
      continue;
    }
    const isBullet = line.startsWith("- ");
    if (!isBullet && isHeadingLine(line)) {
      // A heading nests as an L2 sub-section of the current parent unless its
      // first word marks it a new top-level section (see L1_LABELS). Works under
      // ANY parent — stages, rules, or future headings — not just STAGE.
      if (curL1 && !L1_LABELS.has(headingFirstWord(line))) {
        curL2 = { id: uuid(), header: line, lines: [], enabled: true, blankAfter: false };
        curL1.children.push(curL2);
        last = curL2;
      } else {
        startL1(line);
      }
    } else {
      // Preserve the source indentation (e.g. the "   3a." / "  (a)" sub-items and
      // wrapped continuation lines) so the round-trip stays byte-exact.
      const indent = raw.match(/^[ \t]*/)[0];
      const node = { id: uuid(), text: isBullet ? line.slice(2) : line, indent, enabled: true, bullet: isBullet, blankAfter: false };
      const target = curL2 || curL1;
      if (!target) { startL1(line); }  // content before any heading → preamble header
      else { target.lines.push(node); last = node; }
    }
  }
  return sections;
}

function lineToText(l) {
  // Templated tokens and question/user markers stay verbatim; everything else
  // added in-editor (bullet undefined) defaults to a "- " bullet, matching the
  // original "Add instruction" behaviour. Source indentation is re-applied so the
  // serialised text matches what was parsed.
  const special = l.text.startsWith("{") || l.text.startsWith("QUESTION") || l.text.startsWith("USER");
  const asBullet = l.bullet !== false;
  return (l.indent || "") + ((special || !asBullet) ? l.text : `- ${l.text}`);
}

export function sectionsToText(sections) {
  // Flatten enabled nodes in document order, each carrying its `blankAfter` gap,
  // then join with a single "\n" (or "\n\n" where a blank line followed). This
  // reproduces the source spacing exactly — no drift on save.
  const nodes = [];
  for (const sec of sections) {
    if (!sec.enabled) continue;
    if (sec.header) nodes.push({ text: sec.header, blankAfter: !!sec.blankAfter });
    for (const l of sec.lines) if (l.enabled) nodes.push({ text: lineToText(l), blankAfter: !!l.blankAfter });
    for (const ch of sec.children || []) {
      if (!ch.enabled) continue;
      nodes.push({ text: ch.header, blankAfter: !!ch.blankAfter });
      for (const l of ch.lines) if (l.enabled) nodes.push({ text: lineToText(l), blankAfter: !!l.blankAfter });
    }
  }
  let out = "";
  nodes.forEach((n, i) => {
    out += n.text;
    if (i < nodes.length - 1) out += n.blankAfter ? "\n\n" : "\n";
  });
  return out;
}

// ── immutable update helpers ──────────────────────────────────────────────────
const mapSec = (sections, secId, fn) => sections.map(s => (s.id === secId ? fn(s) : s));
const mapLine = (arr, lineId, fn) => arr.map(l => (l.id === lineId ? fn(l) : l));

// Aggregate enabled/total instruction lines for a section (its own direct lines
// plus every line inside its sub-sections) — so "STAGE: WISDOM" reflects the 13
// lines held by its GOAL rather than showing 0/0.
function sectionCount(sec) {
  let on = sec.lines.filter(l => l.enabled).length;
  let total = sec.lines.length;
  for (const ch of sec.children || []) {
    on += ch.lines.filter(l => l.enabled).length;
    total += ch.lines.length;
  }
  return { on, total };
}

export default function SectionEditor({ sections, onChange, label }) {
  const t = useTheme();
  // One expansion set for all node ids (L1 + L2). Default: L1 sections open,
  // L2 sub-sections collapsed — so the stage → goal/length structure is visible
  // at a glance without a wall of lines.
  const [exp, setExp] = useState(new Set(sections.map(s => s.id)));
  const toggleExp = (id) => setExp(p => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n; });

  // ── line row (shared by section-direct lines and sub-section lines) ──────────
  // updateLines(fn) receives the current line array and returns the new one.
  function LineRow({ line, updateLines }) {
    return (
      <div style={{
        display: "flex", alignItems: "flex-start", gap: 7, padding: "5px 8px", borderRadius: 6,
        background: line.enabled ? t.surface2 : "transparent",
        border: `1px solid ${line.enabled ? t.border : "transparent"}`,
        opacity: line.enabled ? 1 : 0.35,
      }}>
        <Toggle on={line.enabled} onChange={() => updateLines(a => mapLine(a, line.id, l => ({ ...l, enabled: !l.enabled })))}/>
        <input value={line.text}
               onChange={e => updateLines(a => mapLine(a, line.id, l => ({ ...l, text: e.target.value })))}
               style={{ flex: 1, background: "transparent", border: "none", color: t.textSoft, fontSize: "0.77rem", fontFamily: "'DM Mono',monospace", outline: "none", padding: "2px 0", lineHeight: 1.5 }}/>
        <button onClick={() => updateLines(a => a.filter(l => l.id !== line.id))}
                style={{ background: "transparent", border: "none", color: t.textFaint, cursor: "pointer", padding: 2, opacity: 0.4, display: "flex" }}
                onMouseEnter={e => e.currentTarget.style.opacity = 1}
                onMouseLeave={e => e.currentTarget.style.opacity = 0.4}>
          <I.Trash/>
        </button>
      </div>
    );
  }

  const addBtn = (onClick, text) => (
    <button onClick={onClick}
            style={{ display: "flex", alignItems: "center", gap: 5, justifyContent: "center", padding: "5px 10px", borderRadius: 6, background: "transparent", border: `1px dashed ${t.border}`, color: t.textMuted, fontSize: "0.7rem", cursor: "pointer", fontFamily: "inherit" }}>
      <I.Plus size={12}/> {text}
    </button>
  );

  return (
    <div>
      <div style={{ fontSize: "0.68rem", textTransform: "uppercase", letterSpacing: "0.08em", color: t.textMuted, marginBottom: 10, fontWeight: 600 }}>
        {label}
      </div>
      <div style={{ display: "flex", flexDirection: "column", gap: 5 }}>
        {sections.map(sec => {
          const { on, total } = sectionCount(sec);
          const open = exp.has(sec.id);
          return (
            <div key={sec.id} style={{
              background: sec.enabled ? t.surface : t.bgAlt,
              border: `1px solid ${sec.enabled ? t.border : t.surface2}`,
              borderRadius: 9, overflow: "hidden",
              opacity: sec.enabled ? 1 : 0.4, transition: "all 0.2s",
            }}>
              {/* L1 header */}
              <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "8px 12px" }}>
                <Toggle on={sec.enabled} onChange={() => onChange(mapSec(sections, sec.id, s => ({ ...s, enabled: !s.enabled })))}/>
                <div onClick={() => toggleExp(sec.id)} style={{ flex: 1, display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                  <span style={{ fontSize: "0.78rem", color: sec.enabled ? t.accent : t.textMuted, fontWeight: 600, fontFamily: "'DM Mono',monospace" }}>
                    {sec.header || "(preamble)"}
                  </span>
                  <I.ChevDown style={{ color: t.textFaint, transform: open ? "rotate(180deg)" : "none", transition: "transform 0.2s" }}/>
                </div>
                <Badge color="muted">{on}/{total}</Badge>
                <button onClick={() => onChange(sections.filter(s => s.id !== sec.id))}
                        title="Delete section"
                        style={{ background: "transparent", border: "none", color: t.textFaint, cursor: "pointer", padding: 2, opacity: 0.4, display: "flex" }}
                        onMouseEnter={e => e.currentTarget.style.opacity = 1}
                        onMouseLeave={e => e.currentTarget.style.opacity = 0.4}>
                  <I.Trash/>
                </button>
              </div>

              {open && sec.enabled && (
                <div style={{ padding: "0 12px 10px", display: "flex", flexDirection: "column", gap: 3 }}>
                  {/* L1 direct lines */}
                  {sec.lines.map(line => (
                    <LineRow key={line.id} line={line}
                             updateLines={fn => onChange(mapSec(sections, sec.id, s => ({ ...s, lines: fn(s.lines) })))}/>
                  ))}

                  {/* L2 sub-sections */}
                  {(sec.children || []).map(ch => {
                    const cOpen = exp.has(ch.id);
                    return (
                      <div key={ch.id} style={{
                        marginLeft: 14, marginTop: 3,
                        borderLeft: `2px solid ${ch.enabled ? t.accent2 : t.surface2}`,
                        borderRadius: 6, background: ch.enabled ? t.bgAlt : "transparent",
                        opacity: ch.enabled ? 1 : 0.45,
                      }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 7, padding: "6px 10px" }}>
                          <Toggle on={ch.enabled} onChange={() => onChange(mapSec(sections, sec.id, s => ({ ...s, children: s.children.map(c => c.id === ch.id ? { ...c, enabled: !c.enabled } : c) })))}/>
                          <div onClick={() => toggleExp(ch.id)} style={{ flex: 1, display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                            <span style={{ fontSize: "0.74rem", color: ch.enabled ? t.accent2 : t.textMuted, fontWeight: 600, fontFamily: "'DM Mono',monospace" }}>
                              {ch.header}
                            </span>
                            {ch.lines.length > 0 && <I.ChevDown style={{ color: t.textFaint, transform: cOpen ? "rotate(180deg)" : "none", transition: "transform 0.2s" }}/>}
                          </div>
                          {ch.lines.length > 0 && <Badge color="muted">{ch.lines.filter(l => l.enabled).length}/{ch.lines.length}</Badge>}
                          <button onClick={() => onChange(mapSec(sections, sec.id, s => ({ ...s, children: s.children.filter(c => c.id !== ch.id) })))}
                                  title="Delete sub-section"
                                  style={{ background: "transparent", border: "none", color: t.textFaint, cursor: "pointer", padding: 2, opacity: 0.4, display: "flex" }}
                                  onMouseEnter={e => e.currentTarget.style.opacity = 1}
                                  onMouseLeave={e => e.currentTarget.style.opacity = 0.4}>
                            <I.Trash/>
                          </button>
                        </div>
                        {cOpen && ch.enabled && ch.lines.length > 0 && (
                          <div style={{ padding: "0 10px 8px 10px", display: "flex", flexDirection: "column", gap: 3 }}>
                            {ch.lines.map(line => (
                              <LineRow key={line.id} line={line}
                                       updateLines={fn => onChange(mapSec(sections, sec.id, s => ({ ...s, children: s.children.map(c => c.id === ch.id ? { ...c, lines: fn(c.lines) } : c) })))}/>
                            ))}
                            {addBtn(() => onChange(mapSec(sections, sec.id, s => ({ ...s, children: s.children.map(c => c.id === ch.id ? { ...c, lines: [...c.lines, { id: uuid(), text: "New instruction", enabled: true, bullet: true, blankAfter: false }] } : c) }))), "Add line")}
                          </div>
                        )}
                      </div>
                    );
                  })}

                  {/* section-level add controls */}
                  <div style={{ display: "flex", gap: 6, marginTop: 4 }}>
                    {addBtn(() => onChange(mapSec(sections, sec.id, s => ({ ...s, lines: [...s.lines, { id: uuid(), text: "New instruction", enabled: true, bullet: true, blankAfter: false }] }))), "Add line")}
                    {addBtn(() => onChange(mapSec(sections, sec.id, s => ({ ...s, children: [...(s.children || []), { id: uuid(), header: "GOAL:", lines: [], enabled: true, blankAfter: false }] }))), "Add sub-section")}
                  </div>
                </div>
              )}
            </div>
          );
        })}
        <button onClick={() => onChange([...sections, { id: uuid(), header: "NEW SECTION:", lines: [], children: [], enabled: true, blankAfter: false }])}
                style={{ display: "flex", alignItems: "center", gap: 5, justifyContent: "center", padding: "8px 12px", borderRadius: 7, background: "transparent", border: `1px dashed ${t.border}`, color: t.textMuted, fontSize: "0.75rem", cursor: "pointer", fontFamily: "inherit", marginTop: 4 }}>
          <I.Plus size={13}/> Add Section
        </button>
      </div>
    </div>
  );
}
