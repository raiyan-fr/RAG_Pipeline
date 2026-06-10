// src/pages/DeityMappingsPage.jsx
//
// Deity-Scripture Mapping editor.
//
// Allows non-technical admins to control which scripture books a deity can
// access during RAG retrieval. Two features per deity:
//
//   • Corpus alias  — maps the app deity key (e.g. "khatushyam") to the
//                     `god` field stored on Firestore chunks (e.g. "khatushaam")
//   • Allowed books — toggle which books are included in retrieval;
//                     no books selected = all books allowed (no restriction)
//   • Pooja guide book — optional dedicated book for targeted puja retrieval
//
// Layout:
//   Left panel  — list of all known deities (from voice profiles + Firestore docs)
//   Right panel — mapping editor for the selected deity
//
// Data sources:
//   GET /admin/api/deity-mappings  → { mappings: {deity: {…}}, available_scriptures: [{god,book,title}] }
//   PUT /admin/api/deity-mappings/{deity}
//   DELETE /admin/api/deity-mappings/{deity}

import { useState, useEffect, useMemo } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { Btn, Badge, Toast } from "../components/primitives.jsx";
import { api } from "../lib/api.js";

// ── helpers ───────────────────────────────────────────────────────────────────

function capitalize(s) {
  if (!s) return "";
  return s.charAt(0).toUpperCase() + s.slice(1).replace(/_/g, " ");
}

// ── main component ────────────────────────────────────────────────────────────

export default function DeityMappingsPage() {
  const t = useTheme();

  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [toast, setToast] = useState(null);

  // Raw data from API
  const [mappings, setMappings] = useState({});          // { deity_key: { corpus_god, allowed_books, display_name, pooja_guide_books } }
  const [available, setAvailable] = useState([]);        // [{ god, book, title }]
  const [voiceDeities, setVoiceDeities] = useState([]);  // [{ key, label }] from voice profiles

  // UI state
  const [selected, setSelected] = useState(null);        // currently selected deity key
  const [draft, setDraft] = useState(null);              // editable copy of selected mapping
  const [isDirty, setIsDirty] = useState(false);

  // ── derived: full deity list ─────────────────────────────────────────────
  // Union of voice-profile deities + any deity that already has a mapping
  const deityList = useMemo(() => {
    const seen = new Set();
    const list = [];
    // Voice profiles first (canonical)
    for (const vd of voiceDeities) {
      if (!seen.has(vd.key)) { seen.add(vd.key); list.push({ key: vd.key, label: vd.label }); }
    }
    // Any extras from mapping keys
    for (const key of Object.keys(mappings)) {
      if (!seen.has(key)) { seen.add(key); list.push({ key, label: capitalize(key) }); }
    }
    return list;
  }, [voiceDeities, mappings]);

  // ── unique god keys available in the corpus ───────────────────────────────
  const availableGods = useMemo(() => {
    const seen = new Set();
    for (const s of available) if (s.god) seen.add(s.god);
    return [...seen].sort();
  }, [available]);

  // ── scripture options for selected deity ────────────────────────────────
  // Show all scriptures that belong to the deity's corpus_god (or deity key
  // itself), plus any that are explicitly in allowed_books.
  const scriptureOptions = useMemo(() => {
    if (!selected) return [];
    const corpusGod = (draft?.corpus_god || selected).toLowerCase();
    const allowed = new Set((draft?.allowed_books || []).map(b => b.toLowerCase()));
    // Scriptures that belong to this corpus god
    const matching = available.filter(s => s.god.toLowerCase() === corpusGod);
    // Extra books explicitly pinned but not in matching (edge case)
    const extras = available.filter(
      s => allowed.has(s.book.toLowerCase()) && s.god.toLowerCase() !== corpusGod
    );
    return [...matching, ...extras];
  }, [selected, draft, available]);

  // ── load ─────────────────────────────────────────────────────────────────
  async function load() {
    setLoading(true);
    try {
      const [mResp, vpResp] = await Promise.all([
        api.listDeityMappings(),
        api.listVoiceProfiles(),
      ]);
      setMappings(mResp.mappings || {});
      setAvailable(mResp.available_scriptures || []);
      // voice profiles give us the canonical deity list with labels
      const vp = vpResp.deities || vpResp.profiles || vpResp || {};
      const vdList = Object.entries(vp).map(([key, cfg]) => ({
        key,
        label: cfg.label || capitalize(key),
      }));
      setVoiceDeities(vdList);
    } catch (err) {
      setToast({ message: `Load failed: ${err.message}`, type: "error" });
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { load(); }, []);

  // ── select deity ─────────────────────────────────────────────────────────
  function selectDeity(key) {
    if (isDirty) {
      if (!confirm("You have unsaved changes. Discard?")) return;
    }
    setSelected(key);
    const existing = mappings[key] || {};
    // Only default corpus_god to the deity key if it actually exists in the corpus,
    // otherwise leave blank so the admin must pick the correct alias from the dropdown.
    const defaultCorpusGod = existing.corpus_god
      || (availableGods.includes(key) ? key : "");
    setDraft({
      corpus_god: defaultCorpusGod,
      allowed_books: existing.allowed_books || [],
      display_name: existing.display_name || capitalize(key),
      // support old single-string field gracefully
      pooja_guide_books: existing.pooja_guide_books || (existing.pooja_guide_book ? [existing.pooja_guide_book] : []),
    });
    setIsDirty(false);
  }

  // ── draft helpers ─────────────────────────────────────────────────────────
  function patchDraft(patch) {
    setDraft(d => ({ ...d, ...patch }));
    setIsDirty(true);
  }

  function toggleBook(bookId) {
    const current = draft.allowed_books.map(b => b.toLowerCase());
    const id = bookId.toLowerCase();
    const next = current.includes(id)
      ? current.filter(b => b !== id)
      : [...current, id];
    patchDraft({ allowed_books: next });
  }

  function togglePoojaBook(bookId) {
    const current = (draft.pooja_guide_books || []).map(b => b.toLowerCase());
    const id = bookId.toLowerCase();
    const next = current.includes(id)
      ? current.filter(b => b !== id)
      : [...current, id];
    patchDraft({ pooja_guide_books: next });
  }

  // ── save ─────────────────────────────────────────────────────────────────
  async function save() {
    if (!selected || !draft) return;
    setSaving(true);
    try {
      const resp = await api.upsertDeityMapping(selected, {
        corpus_god: draft.corpus_god.trim().toLowerCase(),
        allowed_books: draft.allowed_books,
        display_name: draft.display_name,
        pooja_guide_books: draft.pooja_guide_books || [],
      });
      setMappings(m => ({ ...m, [selected]: resp.mapping }));
      setIsDirty(false);
      setToast({ message: `Mapping saved for ${capitalize(selected)}`, type: "success" });
    } catch (err) {
      setToast({ message: `Save failed: ${err.message}`, type: "error" });
    } finally {
      setSaving(false);
    }
  }

  // ── remove mapping ────────────────────────────────────────────────────────
  async function removeMapping() {
    if (!selected) return;
    if (!confirm(`Remove mapping for ${capitalize(selected)}? This will revert to default (all books allowed).`)) return;
    setSaving(true);
    try {
      await api.deleteDeityMapping(selected);
      const next = { ...mappings };
      delete next[selected];
      setMappings(next);
      setDraft({ corpus_god: selected, allowed_books: [], display_name: capitalize(selected), pooja_guide_books: [] });
      setIsDirty(false);
      setToast({ message: `Mapping removed — defaults restored`, type: "info" });
    } catch (err) {
      setToast({ message: `Remove failed: ${err.message}`, type: "error" });
    } finally {
      setSaving(false);
    }
  }

  // ── render ────────────────────────────────────────────────────────────────
  const hasSavedMapping = selected && mappings[selected] != null;

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", overflow: "hidden" }}>
      {/* Header */}
      <div style={{
        padding: "16px 24px", borderBottom: `1px solid ${t.border}`,
        display: "flex", alignItems: "center", justifyContent: "space-between",
        background: t.bgAlt, flexShrink: 0,
      }}>
        <div>
          <h2 style={{ margin: 0, fontSize: "1.05rem", fontWeight: 700, color: t.text }}>
            Deity–Scripture Mappings
          </h2>
          <p style={{ margin: "4px 0 0", fontSize: "0.75rem", color: t.textMuted }}>
            Control which scriptures each deity searches during AI retrieval.
            Leave books unchecked to allow all books.
          </p>
        </div>
        <button
          onClick={load}
          style={{
            background: "transparent", border: `1px solid ${t.border}`,
            borderRadius: 6, padding: "5px 10px", cursor: "pointer",
            color: t.textMuted, fontSize: "0.74rem", fontFamily: "inherit",
            display: "flex", alignItems: "center", gap: 5,
          }}
        >
          <I.Reset size={13} /> Refresh
        </button>
      </div>

      {loading ? (
        <div style={{ flex: 1, display: "flex", alignItems: "center", justifyContent: "center", color: t.textFaint }}>
          Loading…
        </div>
      ) : (
        <div style={{ flex: 1, display: "flex", overflow: "hidden" }}>
          {/* ── Left: deity list ── */}
          <div style={{
            width: 220, minWidth: 220, borderRight: `1px solid ${t.border}`,
            overflowY: "auto", padding: "8px 6px",
            background: t.bgAlt,
          }}>
            <div style={{ fontSize: "0.65rem", color: t.textFaint, textTransform: "uppercase", letterSpacing: "0.08em", padding: "4px 8px 8px" }}>
              Deities
            </div>
            {deityList.length === 0 && (
              <div style={{ padding: "12px 8px", color: t.textFaint, fontSize: "0.78rem" }}>
                No deities found. Upload scriptures first.
              </div>
            )}
            {deityList.map(d => {
              const active = selected === d.key;
              const hasMappings = mappings[d.key] != null;
              return (
                <button
                  key={d.key}
                  onClick={() => selectDeity(d.key)}
                  style={{
                    display: "flex", alignItems: "center", justifyContent: "space-between",
                    width: "100%", padding: "8px 10px",
                    background: active ? t.accentMuted : "transparent",
                    border: `1px solid ${active ? "rgba(212,168,67,0.15)" : "transparent"}`,
                    borderRadius: 6, cursor: "pointer",
                    color: active ? t.accent : t.text,
                    fontSize: "0.82rem", fontWeight: active ? 600 : 400,
                    fontFamily: "inherit", textAlign: "left", gap: 6,
                    transition: "all 0.1s",
                  }}
                >
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {d.label}
                  </span>
                  {hasMappings && (
                    <span style={{
                      background: t.accentMuted, color: t.accent,
                      borderRadius: 4, padding: "1px 5px", fontSize: "0.62rem",
                      flexShrink: 0,
                    }}>
                      linked
                    </span>
                  )}
                </button>
              );
            })}
          </div>

          {/* ── Right: editor ── */}
          <div style={{ flex: 1, overflowY: "auto", padding: "20px 28px" }}>
            {!selected ? (
              <div style={{
                display: "flex", flexDirection: "column", alignItems: "center",
                justifyContent: "center", height: "100%", color: t.textFaint, gap: 8,
              }}>
                <I.Link size={36} style={{ opacity: 0.3 }} />
                <div style={{ fontSize: "0.85rem" }}>Select a deity from the left to configure its scripture access.</div>
              </div>
            ) : (
              <div style={{ maxWidth: 640 }}>
                {/* Title */}
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 20 }}>
                  <h3 style={{ margin: 0, fontSize: "1rem", color: t.text, fontWeight: 700 }}>
                    {draft?.display_name || capitalize(selected)}
                  </h3>
                  <div style={{ display: "flex", gap: 8 }}>
                    {hasSavedMapping && (
                      <button
                        onClick={removeMapping}
                        disabled={saving}
                        style={{
                          background: "transparent", border: `1px solid ${t.border}`,
                          borderRadius: 6, padding: "5px 10px", cursor: "pointer",
                          color: "#e57373", fontSize: "0.74rem", fontFamily: "inherit",
                          display: "flex", alignItems: "center", gap: 4,
                        }}
                      >
                        <I.Trash size={12} /> Remove mapping
                      </button>
                    )}
                    <button
                      onClick={save}
                      disabled={saving || !isDirty}
                      style={{
                        background: isDirty ? t.accent : t.surface2,
                        border: `1px solid ${isDirty ? t.accent : t.border}`,
                        borderRadius: 6, padding: "5px 14px", cursor: isDirty ? "pointer" : "default",
                        color: isDirty ? "#000" : t.textFaint,
                        fontSize: "0.74rem", fontFamily: "inherit", fontWeight: 600,
                        display: "flex", alignItems: "center", gap: 4,
                        transition: "all 0.15s",
                      }}
                    >
                      <I.Save size={13} /> {saving ? "Saving…" : "Save"}
                    </button>
                  </div>
                </div>

                {/* Corpus alias */}
                <div style={{ marginBottom: 20 }}>
                  <label style={{ display: "block", fontSize: "0.78rem", color: t.textMuted, marginBottom: 5, fontWeight: 600 }}>
                    Corpus alias
                    <span style={{ fontWeight: 400, marginLeft: 6, color: t.textFaint }}>
                      — the <code style={{ fontSize: "0.75em" }}>god</code> field stored on Firestore chunks
                    </span>
                  </label>
                  <select
                    value={draft?.corpus_god || ""}
                    onChange={e => patchDraft({ corpus_god: e.target.value })}
                    style={{
                      width: "100%", boxSizing: "border-box",
                      background: t.surface2, border: `1px solid ${t.border}`,
                      borderRadius: 7, padding: "8px 12px",
                      color: draft?.corpus_god ? t.text : t.textFaint,
                      fontSize: "0.83rem", fontFamily: "inherit",
                      outline: "none", cursor: "pointer",
                      appearance: "none",
                    }}
                  >
                    <option value="" disabled>— pick a corpus god —</option>
                    {availableGods.map(g => (
                      <option key={g} value={g}>{g}</option>
                    ))}
                    {/* keep any currently-saved value even if not in list */}
                    {draft?.corpus_god && !availableGods.includes(draft.corpus_god) && (
                      <option value={draft.corpus_god}>{draft.corpus_god} (custom)</option>
                    )}
                  </select>
                  {draft?.corpus_god && draft.corpus_god.toLowerCase() !== selected && (
                    <div style={{ marginTop: 5, fontSize: "0.72rem", color: "#ffa726" }}>
                      ⚡ Queries for <strong>{capitalize(selected)}</strong> will search chunks where <code>god = &quot;{draft.corpus_god}&quot;</code>
                    </div>
                  )}
                  {!draft?.corpus_god && (
                    <div style={{ marginTop: 5, fontSize: "0.72rem", color: "#e57373" }}>
                      ⚠ No corpus god selected — pick one from the dropdown above to link scriptures.
                    </div>
                  )}
                </div>

                {/* Display name */}
                <div style={{ marginBottom: 24 }}>
                  <label style={{ display: "block", fontSize: "0.78rem", color: t.textMuted, marginBottom: 5, fontWeight: 600 }}>
                    Display name
                  </label>
                  <input
                    value={draft?.display_name || ""}
                    onChange={e => patchDraft({ display_name: e.target.value })}
                    placeholder={capitalize(selected)}
                    style={{
                      width: "100%", boxSizing: "border-box",
                      background: t.surface2, border: `1px solid ${t.border}`,
                      borderRadius: 7, padding: "8px 12px",
                      color: t.text, fontSize: "0.83rem", fontFamily: "inherit",
                      outline: "none",
                    }}
                  />
                </div>

                {/* Pooja guide books */}
                <div style={{ marginBottom: 24 }}>
                  <div style={{ fontSize: "0.78rem", color: t.textMuted, fontWeight: 600, marginBottom: 4 }}>
                    Puja guide books
                    <span style={{ fontWeight: 400, marginLeft: 6, color: t.textFaint }}>— checked books are targeted first on remedy / upay queries</span>
                  </div>
                  <div style={{ fontSize: "0.72rem", color: t.textFaint, marginBottom: 10 }}>
                    {(draft?.pooja_guide_books?.length || 0) === 0
                      ? "None selected — will search across all allowed books."
                      : `${draft.pooja_guide_books.length} book(s) targeted for puja queries.`}
                  </div>
                  {scriptureOptions.length === 0 ? (
                    <div style={{ fontSize: "0.78rem", color: t.textFaint }}>No scriptures available — upload books first.</div>
                  ) : (
                    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                      {scriptureOptions.map(s => {
                        const checked = (draft?.pooja_guide_books || [])
                          .map(b => b.toLowerCase())
                          .includes(s.book.toLowerCase());
                        return (
                          <label
                            key={`pgb-${s.god}-${s.book}`}
                            style={{
                              display: "flex", alignItems: "center", gap: 12,
                              padding: "10px 14px",
                              background: checked ? "rgba(74,120,212,0.08)" : t.surface2,
                              border: `1px solid ${checked ? "rgba(74,120,212,0.35)" : t.border}`,
                              borderRadius: 8, cursor: "pointer",
                              transition: "all 0.1s",
                            }}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => togglePoojaBook(s.book)}
                              style={{ accentColor: "#4a78d4", width: 15, height: 15, flexShrink: 0 }}
                            />
                            <div style={{ flex: 1, overflow: "hidden" }}>
                              <div style={{ fontSize: "0.84rem", color: t.text, fontWeight: 500 }}>
                                {s.title || capitalize(s.book)}
                              </div>
                              <div style={{ fontSize: "0.68rem", color: t.textFaint, marginTop: 1 }}>
                                god: {s.god} · book: {s.book}
                              </div>
                            </div>
                            {checked && (
                              <span style={{ fontSize: "0.68rem", color: "#4a78d4", flexShrink: 0 }}>puja target</span>
                            )}
                          </label>
                        );
                      })}
                    </div>
                  )}
                </div>

                {/* Scripture toggles */}
                <div>
                  <div style={{ fontSize: "0.78rem", color: t.textMuted, fontWeight: 600, marginBottom: 4 }}>
                    Allowed scriptures
                  </div>
                  <div style={{ fontSize: "0.72rem", color: t.textFaint, marginBottom: 12 }}>
                    {draft?.allowed_books?.length === 0
                      ? "✅ No restriction — deity can access ALL available scriptures."
                      : `Restricted to ${draft.allowed_books.length} book(s). Deselect all to allow everything.`}
                  </div>

                  {scriptureOptions.length === 0 ? (
                    <div style={{
                      background: t.surface2, border: `1px solid ${t.border}`,
                      borderRadius: 8, padding: "16px",
                      fontSize: "0.8rem", color: t.textFaint, textAlign: "center",
                    }}>
                      No scriptures found for corpus god <strong>&ldquo;{draft?.corpus_god || selected}&rdquo;</strong>.
                      <br />Upload & ingest scripture files for this deity first.
                    </div>
                  ) : (
                    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                      {scriptureOptions.map(s => {
                        const checked = (draft?.allowed_books || [])
                          .map(b => b.toLowerCase())
                          .includes(s.book.toLowerCase());
                        return (
                          <label
                            key={`${s.god}_${s.book}`}
                            style={{
                              display: "flex", alignItems: "center", gap: 12,
                              padding: "10px 14px",
                              background: checked ? "rgba(212,168,67,0.06)" : t.surface2,
                              border: `1px solid ${checked ? "rgba(212,168,67,0.3)" : t.border}`,
                              borderRadius: 8, cursor: "pointer",
                              transition: "all 0.1s",
                            }}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleBook(s.book)}
                              style={{ accentColor: t.accent, width: 15, height: 15, flexShrink: 0 }}
                            />
                            <div style={{ flex: 1, overflow: "hidden" }}>
                              <div style={{ fontSize: "0.84rem", color: t.text, fontWeight: 500 }}>
                                {s.title || capitalize(s.book)}
                              </div>
                              <div style={{ fontSize: "0.68rem", color: t.textFaint, marginTop: 1 }}>
                                god: {s.god} · book: {s.book}
                              </div>
                            </div>
                            {checked && (
                              <span style={{ fontSize: "0.68rem", color: t.accent, flexShrink: 0 }}>
                                included
                              </span>
                            )}
                          </label>
                        );
                      })}
                    </div>
                  )}
                </div>

                {/* Info box */}
                <div style={{
                  marginTop: 24, padding: "12px 16px",
                  background: "rgba(100,130,200,0.07)", border: "1px solid rgba(100,130,200,0.15)",
                  borderRadius: 8, fontSize: "0.73rem", color: t.textMuted, lineHeight: 1.6,
                }}>
                  <strong style={{ color: t.text }}>How it works</strong><br />
                  When a user chats with <em>{capitalize(selected)}</em>, the RAG engine will:
                  <ol style={{ margin: "6px 0 0 16px", padding: 0 }}>
                    <li>Translate the deity key to corpus god <strong>&ldquo;{draft?.corpus_god || selected}&rdquo;</strong></li>
                    <li>
                      {(draft?.allowed_books?.length || 0) > 0
                        ? <>Search only <strong>{draft.allowed_books.join(", ")}</strong></>
                        : <>Search <strong>all books</strong> for that deity</>}
                    </li>
                    <li>
                      {(draft?.pooja_guide_books?.length || 0) > 0
                        ? <>For puja/remedy queries, target <strong>{draft.pooja_guide_books.join(", ")}</strong> first</>
                        : <>For puja/remedy queries, auto-search across all allowed books</>}
                    </li>
                  </ol>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {toast && (
        <Toast message={toast.message} type={toast.type} onClose={() => setToast(null)} />
      )}
    </div>
  );
}
