// src/pages/DeityPersonasPage.jsx
//
// Deity Persona editor — the CHAT identity layer (Phase B of the per-deity
// prompt layer). Lets admins override any persona field per deity: identity,
// personality/voice, scripture canon (allowed + forbidden), per-scripture
// speaker/listener + "spoke vs about-me" mode, format example, and a behaviour
// override.
//
// [R-H47] Firestore (deity_mappings) holds each god's whole persona; code keeps only
// a copy of it. Only fields the admin actually changes are written. Clearing a text field reverts it to the code default; "Revert all"
// drops every override.
//
// Data:
//   GET    /admin/api/deity-personas          → { personas: { god: {effective, overrides, builtin} } }
//   PUT    /admin/api/deity-personas/{god}    (only changed fields)
//   DELETE /admin/api/deity-personas/{god}    (revert all to code defaults)

import { useState, useEffect, useRef, useLayoutEffect } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { Toast } from "../components/primitives.jsx";
import { api } from "../lib/api.js";

function capitalize(s) {
  if (!s) return "";
  return s.charAt(0).toUpperCase() + s.slice(1).replace(/_/g, " ");
}

// Textarea that grows to fit its content — no inner scrollbar, so long fields
// (worked examples, personality) are fully visible while editing. Page-level
// scroll handles overflow; collapsing unused sections keeps the page short.
function AutoTextarea({ value, onChange, minRows = 3, style }) {
  const ref = useRef(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.max(el.scrollHeight, minRows * 22)}px`;
  }, [value, minRows]);
  return (
    <textarea
      ref={ref}
      value={value}
      onChange={onChange}
      style={{ ...style, overflow: "hidden", resize: "none" }}
    />
  );
}

// Collapsible section wrapper — module-level so its children (inputs/textareas)
// keep focus across the parent's per-keystroke re-renders.
function Section({ t, id, title, badge, desc, preview, open, onToggle, children }) {
  return (
    <div style={{ border: `1px solid ${t.border}`, borderRadius: 9, marginBottom: 8, background: open ? t.surface : t.bgAlt, overflow: "hidden" }}>
      <div
        onClick={() => onToggle(id)}
        style={{ display: "flex", alignItems: "center", gap: 8, padding: "10px 12px", cursor: "pointer" }}
      >
        <I.ChevDown size={14} style={{ color: t.textFaint, transform: open ? "rotate(180deg)" : "none", transition: "transform 0.2s", flexShrink: 0 }} />
        <span style={{ fontSize: "0.82rem", fontWeight: 600, color: open ? t.accent : t.text, whiteSpace: "nowrap" }}>{title}</span>
        {badge}
        {!open && preview ? (
          <span style={{ marginLeft: "auto", fontSize: "0.7rem", color: t.textFaint, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: 300, fontFamily: "ui-monospace, Menlo, monospace" }}>
            {preview}
          </span>
        ) : null}
      </div>
      {open && (
        <div style={{ padding: "0 14px 14px" }}>
          {desc && <div style={{ fontSize: "0.7rem", color: t.textFaint, marginBottom: 8, lineHeight: 1.5 }}>{desc}</div>}
          {children}
        </div>
      )}
    </div>
  );
}

const STR_FIELDS = ["display_name", "identity", "personality", "format_example", "behavior_overrides", "examples", "practice_source",
  "practice_source_hi", "practice_source_hinglish"];

// Order of the collapsible sections (display_name stays pinned outside).
const SECTION_IDS = ["identity", "personality", "allowed", "forbidden", "practice_source", "practice_source_hi", "practice_source_hinglish", "format_example", "behavior_overrides", "examples"];

function previewText(s, n = 64) {
  const clean = (s || "").replace(/\s+/g, " ").trim();
  return clean.length > n ? `${clean.slice(0, n)}…` : clean;
}

function emptyPersona() {
  return {
    display_name: "", identity: "", personality: "",
    allowed_scriptures: [], forbidden_scriptures: [],
    format_example: "", behavior_overrides: "", examples: "", practice_source: "",
    practice_source_hi: "", practice_source_hinglish: "",
  };
}

// Deep-ish clone of the editable persona shape.
function clonePersona(p) {
  return {
    display_name: p.display_name || "",
    identity: p.identity || "",
    personality: p.personality || "",
    allowed_scriptures: (p.allowed_scriptures || []).map(s => ({
      name: s.name || "", addressed_to: s.addressed_to || "", about_deity: !!s.about_deity,
      spoken_in_book: !!s.spoken_in_book,   // no checkbox; kept so a save never drops it [R-H47]
    })),
    forbidden_scriptures: [...(p.forbidden_scriptures || [])],
    format_example: p.format_example || "",
    behavior_overrides: p.behavior_overrides || "",
    examples: p.examples || "",
    practice_source: p.practice_source || "",
    practice_source_hi: p.practice_source_hi || "",
    practice_source_hinglish: p.practice_source_hinglish || "",
  };
}

export default function DeityPersonasPage() {
  const t = useTheme();

  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [toast, setToast] = useState(null);

  const [personas, setPersonas] = useState({});   // { god: {effective, overrides, builtin} }
  const [selected, setSelected] = useState(null);
  const [draft, setDraft] = useState(null);        // editable copy of effective
  const [baseline, setBaseline] = useState(null);  // effective at load (for diff)
  const [isDirty, setIsDirty] = useState(false);
  const [expanded, setExpanded] = useState(new Set());  // which sections are open

  function toggleSection(id) {
    setExpanded(prev => {
      const n = new Set(prev);
      n.has(id) ? n.delete(id) : n.add(id);
      return n;
    });
  }

  async function load() {
    setLoading(true);
    try {
      const resp = await api.listDeityPersonas();
      setPersonas(resp.personas || {});
    } catch (err) {
      setToast({ message: `Load failed: ${err.message}`, type: "error" });
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => { load(); }, []);

  function selectDeity(key) {
    if (isDirty && !confirm("You have unsaved changes. Discard?")) return;
    setSelected(key);
    const eff = personas[key]?.effective || emptyPersona();
    setDraft(clonePersona(eff));
    setBaseline(clonePersona(eff));
    setIsDirty(false);
    setExpanded(new Set());  // start collapsed — open sections as needed
  }

  function patchDraft(patch) {
    setDraft(d => ({ ...d, ...patch }));
    setIsDirty(true);
  }

  const overrides = (selected && personas[selected]?.overrides) || {};
  const isOverridden = (f) => Object.prototype.hasOwnProperty.call(overrides, f);

  // ── scripture list editing ────────────────────────────────────────────────
  function updateScripture(i, patch) {
    const next = draft.allowed_scriptures.map((s, idx) => idx === i ? { ...s, ...patch } : s);
    patchDraft({ allowed_scriptures: next });
  }
  function addScripture() {
    patchDraft({ allowed_scriptures: [...draft.allowed_scriptures, { name: "", addressed_to: "", about_deity: false }] });
  }
  function removeScripture(i) {
    patchDraft({ allowed_scriptures: draft.allowed_scriptures.filter((_, idx) => idx !== i) });
  }
  function updateForbidden(i, val) {
    patchDraft({ forbidden_scriptures: draft.forbidden_scriptures.map((x, idx) => idx === i ? val : x) });
  }
  function addForbidden() { patchDraft({ forbidden_scriptures: [...draft.forbidden_scriptures, ""] }); }
  function removeForbidden(i) { patchDraft({ forbidden_scriptures: draft.forbidden_scriptures.filter((_, idx) => idx !== i) }); }

  // ── save (only changed fields) ────────────────────────────────────────────
  async function save() {
    if (!selected || !draft) return;
    const patch = {};
    for (const f of STR_FIELDS) {
      if ((draft[f] || "") !== (baseline[f] || "")) patch[f] = draft[f] || "";
    }
    if (JSON.stringify(draft.allowed_scriptures) !== JSON.stringify(baseline.allowed_scriptures)) {
      patch.allowed_scriptures = draft.allowed_scriptures
        .filter(s => s.name.trim())
        .map(s => ({ name: s.name.trim(), addressed_to: s.about_deity ? "" : s.addressed_to.trim(), about_deity: !!s.about_deity,
                     spoken_in_book: !!s.spoken_in_book }));
    }
    if (JSON.stringify(draft.forbidden_scriptures) !== JSON.stringify(baseline.forbidden_scriptures)) {
      patch.forbidden_scriptures = draft.forbidden_scriptures.filter(x => x.trim());
    }
    if (Object.keys(patch).length === 0) {
      setToast({ message: "No changes to save.", type: "info" });
      setIsDirty(false);
      return;
    }
    setSaving(true);
    try {
      const resp = await api.upsertDeityPersona(selected, patch);
      setPersonas(p => ({ ...p, [selected]: { effective: resp.effective, overrides: resp.overrides, builtin: resp.builtin } }));
      setDraft(clonePersona(resp.effective));
      setBaseline(clonePersona(resp.effective));
      setIsDirty(false);
      setToast({ message: `Persona saved for ${capitalize(selected)}`, type: "success" });
    } catch (err) {
      setToast({ message: `Save failed: ${err.message}`, type: "error" });
    } finally {
      setSaving(false);
    }
  }

  async function revertAll() {
    if (!selected) return;
    if (!confirm(`Revert ${capitalize(selected)} to code defaults? All admin overrides for this deity will be cleared.`)) return;
    setSaving(true);
    try {
      const resp = await api.revertDeityPersona(selected);
      setPersonas(p => ({ ...p, [selected]: { effective: resp.effective, overrides: resp.overrides, builtin: resp.builtin } }));
      setDraft(clonePersona(resp.effective));
      setBaseline(clonePersona(resp.effective));
      setIsDirty(false);
      setToast({ message: `Reverted ${capitalize(selected)} to code defaults`, type: "info" });
    } catch (err) {
      setToast({ message: `Revert failed: ${err.message}`, type: "error" });
    } finally {
      setSaving(false);
    }
  }

  // ── styles ────────────────────────────────────────────────────────────────
  const labelStyle = { display: "flex", alignItems: "center", gap: 8, fontSize: "0.78rem", color: t.textMuted, marginBottom: 5, fontWeight: 600 };
  const inputStyle = {
    width: "100%", boxSizing: "border-box", background: t.surface2,
    border: `1px solid ${t.border}`, borderRadius: 7, padding: "8px 12px",
    color: t.text, fontSize: "0.83rem", fontFamily: "inherit", outline: "none",
  };
  const areaStyle = { ...inputStyle, lineHeight: 1.55, fontFamily: "ui-monospace, Menlo, monospace", fontSize: "0.78rem" };

  const overBadge = (f) => isOverridden(f) ? (
    <span style={{ background: t.accentMuted, color: t.accent, borderRadius: 4, padding: "1px 6px", fontSize: "0.6rem", fontWeight: 600 }}>
      overridden
    </span>
  ) : null;

  const deityKeys = Object.keys(personas).sort((a, b) =>
    (personas[b].builtin - personas[a].builtin) || a.localeCompare(b));
  const hasOverrides = selected && Object.keys(overrides).length > 0;

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", overflow: "hidden" }}>
      <div style={{
        padding: "16px 24px", borderBottom: `1px solid ${t.border}`,
        display: "flex", alignItems: "center", justifyContent: "space-between",
        background: t.bgAlt, flexShrink: 0,
      }}>
        <div>
          <h2 style={{ margin: 0, fontSize: "1.05rem", fontWeight: 700, color: t.text }}>Deity Personas</h2>
          <p style={{ margin: "4px 0 0", fontSize: "0.75rem", color: t.textMuted }}>
            Each deity's chat identity + scripture canon. Code defaults are inherited; only fields you edit are overridden.
          </p>
          <p style={{ margin: "5px 0 0", fontSize: "0.72rem", color: t.accent }}>
            This controls what the deity <strong>says</strong> in chat — not how its voice sounds. For voice/tempo/TTS, use the <strong>Voice Profiles</strong> tab.
          </p>
        </div>
        <button onClick={load} style={{
          background: "transparent", border: `1px solid ${t.border}`, borderRadius: 6,
          padding: "5px 10px", cursor: "pointer", color: t.textMuted, fontSize: "0.74rem",
          fontFamily: "inherit", display: "flex", alignItems: "center", gap: 5,
        }}>
          <I.Reset size={13} /> Refresh
        </button>
      </div>

      {loading ? (
        <div style={{ flex: 1, display: "flex", alignItems: "center", justifyContent: "center", color: t.textFaint }}>Loading…</div>
      ) : (
        <div style={{ flex: 1, display: "flex", overflow: "hidden" }}>
          {/* Left: deity list */}
          <div style={{ width: 210, minWidth: 210, borderRight: `1px solid ${t.border}`, overflowY: "auto", padding: "8px 6px", background: t.bgAlt }}>
            <div style={{ fontSize: "0.65rem", color: t.textFaint, textTransform: "uppercase", letterSpacing: "0.08em", padding: "4px 8px 8px" }}>Deities</div>
            {deityKeys.map(key => {
              const active = selected === key;
              const edited = Object.keys(personas[key]?.overrides || {}).length > 0;
              return (
                <button key={key} onClick={() => selectDeity(key)} style={{
                  display: "flex", alignItems: "center", justifyContent: "space-between", width: "100%",
                  padding: "8px 10px", background: active ? t.accentMuted : "transparent",
                  border: `1px solid ${active ? "rgba(212,168,67,0.15)" : "transparent"}`, borderRadius: 6,
                  cursor: "pointer", color: active ? t.accent : t.text, fontSize: "0.82rem",
                  fontWeight: active ? 600 : 400, fontFamily: "inherit", textAlign: "left", gap: 6,
                }}>
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {personas[key]?.effective?.display_name || capitalize(key)}
                  </span>
                  {edited && <span style={{ background: t.accentMuted, color: t.accent, borderRadius: 4, padding: "1px 5px", fontSize: "0.6rem", flexShrink: 0 }}>edited</span>}
                  {personas[key] && !personas[key].builtin && <span style={{ color: t.textFaint, fontSize: "0.6rem", flexShrink: 0 }}>FS</span>}
                </button>
              );
            })}
          </div>

          {/* Right: editor */}
          <div style={{ flex: 1, overflowY: "auto", padding: "20px 28px" }}>
            {!selected ? (
              <div style={{ display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", height: "100%", color: t.textFaint, gap: 8 }}>
                <I.Prompt size={36} style={{ opacity: 0.3 }} />
                <div style={{ fontSize: "0.85rem" }}>Select a deity to edit its chat persona.</div>
              </div>
            ) : (
              <div style={{ maxWidth: 680 }}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 20 }}>
                  <h3 style={{ margin: 0, fontSize: "1rem", color: t.text, fontWeight: 700 }}>
                    {draft?.display_name || capitalize(selected)}
                  </h3>
                  <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                    <button onClick={() => setExpanded(expanded.size >= SECTION_IDS.length ? new Set() : new Set(SECTION_IDS))} style={{
                      background: "transparent", border: `1px solid ${t.border}`, borderRadius: 6,
                      padding: "5px 10px", cursor: "pointer", color: t.textMuted, fontSize: "0.72rem", fontFamily: "inherit",
                    }}>
                      {expanded.size >= SECTION_IDS.length ? "Collapse all" : "Expand all"}
                    </button>
                    {hasOverrides && (
                      <button onClick={revertAll} disabled={saving} style={{
                        background: "transparent", border: `1px solid ${t.border}`, borderRadius: 6,
                        padding: "5px 10px", cursor: "pointer", color: "#e57373", fontSize: "0.74rem",
                        fontFamily: "inherit", display: "flex", alignItems: "center", gap: 4,
                      }}>
                        <I.Reset size={12} /> Revert all
                      </button>
                    )}
                    <button onClick={save} disabled={saving || !isDirty} style={{
                      background: isDirty ? t.accent : t.surface2,
                      border: `1px solid ${isDirty ? t.accent : t.border}`, borderRadius: 6,
                      padding: "5px 14px", cursor: isDirty ? "pointer" : "default",
                      color: isDirty ? "#000" : t.textFaint, fontSize: "0.74rem", fontFamily: "inherit",
                      fontWeight: 600, display: "flex", alignItems: "center", gap: 4,
                    }}>
                      <I.Save size={13} /> {saving ? "Saving…" : "Save"}
                    </button>
                  </div>
                </div>

                {/* Display name — pinned (short, always visible) */}
                <div style={{ marginBottom: 14 }}>
                  <label style={labelStyle}>Display name {overBadge("display_name")}</label>
                  <input value={draft?.display_name || ""} onChange={e => patchDraft({ display_name: e.target.value })} placeholder={capitalize(selected)} style={inputStyle} />
                </div>

                {/* Identity */}
                <Section t={t} id="identity" title={'Identity — "You are X…"'} badge={overBadge("identity")}
                  open={expanded.has("identity")} onToggle={toggleSection} preview={previewText(draft?.identity)}>
                  <AutoTextarea value={draft?.identity || ""} onChange={e => patchDraft({ identity: e.target.value })} minRows={3} style={areaStyle} />
                </Section>

                {/* Personality */}
                <Section t={t} id="personality" title="Personality & tone" badge={overBadge("personality")}
                  open={expanded.has("personality")} onToggle={toggleSection} preview={previewText(draft?.personality)}
                  desc="How the deity writes and speaks in chat — personality, speech style, what it never does. This is the chat text tone, not the TTS audio voice (that lives in Voice Profiles).">
                  <AutoTextarea value={draft?.personality || ""} onChange={e => patchDraft({ personality: e.target.value })} minRows={6} style={areaStyle} />
                </Section>

                {/* Allowed scriptures */}
                <Section t={t} id="allowed" title="Scripture canon (allowed)" badge={overBadge("allowed_scriptures")}
                  open={expanded.has("allowed")} onToggle={toggleSection}
                  preview={`${(draft?.allowed_scriptures || []).length} scripture(s)`}
                  desc={<>Set a listener for texts the deity <em>spoke</em> ("I said to Arjun"); tick "about me" for hymns/epics <em>about</em> the deity ("mere baare mein"). Listener and "about me" are mutually exclusive.</>}>
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    {(draft?.allowed_scriptures || []).map((s, i) => (
                      <div key={i} style={{ display: "flex", gap: 6, alignItems: "center", background: t.surface2, border: `1px solid ${t.border}`, borderRadius: 8, padding: "6px 8px" }}>
                        <input value={s.name} onChange={e => updateScripture(i, { name: e.target.value })} placeholder="Scripture name" style={{ ...inputStyle, flex: 2, padding: "5px 8px" }} />
                        <input value={s.addressed_to} disabled={s.about_deity} onChange={e => updateScripture(i, { addressed_to: e.target.value })} placeholder="spoke to…" style={{ ...inputStyle, flex: 1, padding: "5px 8px", opacity: s.about_deity ? 0.4 : 1 }} />
                        <label style={{ display: "flex", alignItems: "center", gap: 4, fontSize: "0.7rem", color: t.textMuted, whiteSpace: "nowrap", cursor: "pointer" }}>
                          <input type="checkbox" checked={s.about_deity} onChange={e => updateScripture(i, { about_deity: e.target.checked, addressed_to: e.target.checked ? "" : s.addressed_to })} style={{ accentColor: t.accent }} />
                          about me
                        </label>
                        <button onClick={() => removeScripture(i)} style={{ background: "transparent", border: "none", color: "#e57373", cursor: "pointer", padding: 2 }}><I.Trash size={13} /></button>
                      </div>
                    ))}
                  </div>
                  <button onClick={addScripture} style={{ marginTop: 6, background: "transparent", border: `1px dashed ${t.border}`, borderRadius: 6, padding: "5px 10px", cursor: "pointer", color: t.textMuted, fontSize: "0.72rem", fontFamily: "inherit" }}>+ Add scripture</button>
                </Section>

                {/* Forbidden scriptures */}
                <Section t={t} id="forbidden" title="Forbidden scriptures" badge={overBadge("forbidden_scriptures")}
                  open={expanded.has("forbidden")} onToggle={toggleSection}
                  preview={`${(draft?.forbidden_scriptures || []).length} scripture(s)`}
                  desc="Texts this deity must NEVER cite (other deities' scriptures). With retrieval off, this is the main guard against cross-deity leakage.">
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    {(draft?.forbidden_scriptures || []).map((x, i) => (
                      <div key={i} style={{ display: "flex", gap: 6, alignItems: "center" }}>
                        <input value={x} onChange={e => updateForbidden(i, e.target.value)} placeholder="Scripture name" style={{ ...inputStyle, padding: "5px 8px" }} />
                        <button onClick={() => removeForbidden(i)} style={{ background: "transparent", border: "none", color: "#e57373", cursor: "pointer", padding: 2 }}><I.Trash size={13} /></button>
                      </div>
                    ))}
                  </div>
                  <button onClick={addForbidden} style={{ marginTop: 6, background: "transparent", border: `1px dashed ${t.border}`, borderRadius: 6, padding: "5px 10px", cursor: "pointer", color: t.textMuted, fontSize: "0.72rem", fontFamily: "inherit" }}>+ Add forbidden scripture</button>
                </Section>

                {/* Puja & practice */}
                <Section t={t} id="practice_source" title="Puja & practice (optional)" badge={overBadge("practice_source")}
                  open={expanded.has("practice_source")} onToggle={toggleSection} preview={previewText(draft?.practice_source)}
                  desc="This deity's practice/puja source for the PRACTICE stage — which chant or puja to give, and whether to lead with a chant or a puja (e.g. Shiva: lead with jalabhishek). Rendered inside the deity identity block. Leave empty for the engine's generic practice guidance.">
                  <AutoTextarea value={draft?.practice_source || ""} onChange={e => patchDraft({ practice_source: e.target.value })} minRows={4} style={areaStyle} />
                </Section>

                {/* The same map in Hindi and Hinglish: with the practice_lang switch on, the practice step gets the one in the chat's language */}
                {[["practice_source_hi", "Puja & practice: Hindi (optional)", "Devanagari"],
                  ["practice_source_hinglish", "Puja & practice: Hinglish (optional)", "Roman Hindi"]].map(([f, title, script]) => (
                  <Section key={f} t={t} id={f} title={title} badge={overBadge(f)}
                    open={expanded.has(f)} onToggle={toggleSection} preview={previewText(draft?.[f])}
                    desc={`The practice map above, written in ${script}. When the "practice in the chat's language" switch is on, a chat in this language gets this map instead of the English one. Empty = the English map. Keep every mantra, count and day exactly as above.`}>
                    <AutoTextarea value={draft?.[f] || ""} onChange={e => patchDraft({ [f]: e.target.value })} minRows={4} style={areaStyle} />
                  </Section>
                ))}

                {/* Format example */}
                <Section t={t} id="format_example" title="Format example (optional)" badge={overBadge("format_example")}
                  open={expanded.has("format_example")} onToggle={toggleSection} preview={previewText(draft?.format_example)}
                  desc="An authentic blockquote example in this deity's canon. Leave empty to use the base's schematic form — never invent a verse.">
                  <AutoTextarea value={draft?.format_example || ""} onChange={e => patchDraft({ format_example: e.target.value })} minRows={4} style={areaStyle} />
                </Section>

                {/* Behaviour override */}
                <Section t={t} id="behavior_overrides" title="Behaviour override (optional)" badge={overBadge("behavior_overrides")}
                  open={expanded.has("behavior_overrides")} onToggle={toggleSection} preview={previewText(draft?.behavior_overrides)}
                  desc={'Appended late (highest priority) to override a base-engine rule for this deity only (e.g. Shiva "lead with a puja").'}>
                  <AutoTextarea value={draft?.behavior_overrides || ""} onChange={e => patchDraft({ behavior_overrides: e.target.value })} minRows={3} style={areaStyle} />
                </Section>

                {/* Worked examples */}
                <Section t={t} id="examples" title="Worked examples (optional)" badge={overBadge("examples")}
                  open={expanded.has("examples")} onToggle={toggleSection} preview={previewText(draft?.examples)}
                  desc="Few-shot dialogues in this deity's voice, appended after the base engine (where the V11 prompt puts its EXAMPLES). Shapes the flow strongly — keep them faithful to the deity's canon.">
                  <AutoTextarea value={draft?.examples || ""} onChange={e => patchDraft({ examples: e.target.value })} minRows={8} style={areaStyle} />
                </Section>

                <div style={{ height: 12 }} />

                <div style={{ padding: "12px 16px", background: "rgba(100,130,200,0.07)", border: "1px solid rgba(100,130,200,0.15)", borderRadius: 8, fontSize: "0.73rem", color: t.textMuted, lineHeight: 1.6 }}>
                  <strong style={{ color: t.text }}>Per-field inheritance</strong><br />
                  Untouched fields keep inheriting the code default (so code improvements still reach production). Clearing a text field reverts just that field; <em>Revert all</em> drops every override for this deity.
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {toast && <Toast message={toast.message} type={toast.type} onClose={() => setToast(null)} />}
    </div>
  );
}
