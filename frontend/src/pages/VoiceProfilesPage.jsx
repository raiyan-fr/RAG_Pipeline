// src/pages/VoiceProfilesPage.jsx
// Per-deity TTS voice profile editor.
// Lets admins configure the Gemini TTS voice name, playback tempo, and
// style/personality prompt for each deity. Custom deities can be added or
// removed from the UI; built-in deities can only be reset to their defaults.
import { useState, useEffect, useCallback, useRef } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { Btn, Toast } from "../components/primitives.jsx";
import { api } from "../lib/api.js";

// ── static display metadata for built-in deities ────────────────────────────
const BUILTIN_META = {
  krishna:          { label: "Krishna",              emoji: "🪈" },
  khatoo_shyam:     { label: "Khatoo Shyam",         emoji: "🌹" },
  shiva:            { label: "Shivji",               emoji: "🌙" },
  kali:            { label: "Kali",                emoji: "⚡" },
  lakshmi:          { label: "Lakshmi",              emoji: "🌺" },
  maata_rani:       { label: "Maata Rani / Ambe Maa",emoji: "🎯" },
  ganesh:           { label: "Ganesh",               emoji: "🐘" },
  bangla_muki_baba: { label: "Bangla Muki Baba",     emoji: "🙏" },
  _default:         { label: "Default (fallback)",   emoji: "✨" },
};
const BUILTIN_ORDER = ["krishna", "khatoo_shyam", "shiva", "kali", "lakshmi", "maata_rani", "ganesh", "bangla_muki_baba", "_default"];

const QUICK_STYLES = [
  { label: "Divine & Calm",      text: "Speak with divine warmth and calm authority — clear, natural, intimate, and serene. The voice should feel peaceful and spiritually comforting." },
  { label: "Energetic",          text: "Speak with vibrant energy, enthusiasm, and devotional warmth. Keep the pace brisk but clear and emotionally engaging." },
  { label: "Deep & Meditative",  text: "Speak with deep meditative stillness, grounded compassion, and timeless spiritual presence. Slow, deliberate, with meaningful pauses." },
  { label: "Gentle & Nurturing", text: "Speak with gentle nurturing warmth, like a loving parent comforting a child. Soft, kind, emotionally present, and reassuring." },
];

// ── Toggle Switch ────────────────────────────────────────────────────────────
function ToggleSwitch({ on, loading, onClick }) {
  return (
    <button
      onClick={onClick}
      disabled={loading}
      title={on ? "Enabled — click to disable" : "Disabled — click to enable"}
      style={{
        flexShrink: 0,
        width: 30, height: 17,
        borderRadius: 9,
        border: "none",
        background: loading ? "rgba(128,128,128,0.3)" : on ? "#22c55e" : "rgba(128,128,128,0.25)",
        position: "relative",
        cursor: loading ? "not-allowed" : "pointer",
        transition: "background 0.2s",
        padding: 0,
      }}
    >
      <span style={{
        position: "absolute",
        top: 2, left: on ? 15 : 2,
        width: 13, height: 13,
        borderRadius: "50%",
        background: "#fff",
        transition: "left 0.15s",
        boxShadow: "0 1px 3px rgba(0,0,0,0.3)",
      }}/>
    </button>
  );
}

// ── Deity Media Card ──────────────────────────────────────────────────────────
function DeityMediaCard({ deity, media, t, onMediaChange, onToast }) {
  const [uploading, setUploading] = useState(null); // 'image' | 'music' | null
  const [deleting,  setDeleting]  = useState(null);
  const imgInputRef   = useRef(null);
  const musicInputRef = useRef(null);

  const imgUrl   = media.image_url   || null;
  const musicUrl = media.music_url   || null;

  async function handleImgUpload(e) {
    const file = e.target.files?.[0]; if (!file) return;
    e.target.value = "";
    setUploading("image");
    try {
      const res = await api.uploadDeityImage(deity, file);
      onMediaChange({ image_url: res.image_url + "?t=" + Date.now() });
      onToast({ message: `Image uploaded (${res.size_kb} KB, WebP) ✓`, type: "success" });
    } catch (err) { onToast({ message: err.message, type: "error" }); }
    finally { setUploading(null); }
  }

  async function handleMusicUpload(e) {
    const file = e.target.files?.[0]; if (!file) return;
    e.target.value = "";
    setUploading("music");
    try {
      const res = await api.uploadDeityMusic(deity, file);
      onMediaChange({ music_url: res.music_url + "?t=" + Date.now() });
      onToast({ message: `Music uploaded (${res.size_kb} KB) ✓`, type: "success" });
    } catch (err) { onToast({ message: err.message, type: "error" }); }
    finally { setUploading(null); }
  }

  async function handleDelete(type) {
    if (!confirm(`Remove ${type} for this deity?`)) return;
    setDeleting(type);
    try {
      await api.deleteDeityMedia(deity, type);
      onMediaChange(type === "image" ? { image_url: null } : { music_url: null });
      onToast({ message: `${type} removed`, type: "success" });
    } catch (err) { onToast({ message: err.message, type: "error" }); }
    finally { setDeleting(null); }
  }

  const rowStyle  = { display: "flex", gap: 14, alignItems: "flex-start", flexWrap: "wrap" };
  const slotStyle = { flex: "1 1 200px", minWidth: 160 };
  const inp       = { display: "none" };
  const uploadBtn = (label, loading) => ({
    fontSize: "0.75rem", padding: "6px 14px", borderRadius: 6,
    border: `1px solid ${t.border}`, background: "transparent",
    color: t.textMuted, cursor: loading ? "not-allowed" : "pointer",
    fontFamily: "inherit", opacity: loading ? 0.5 : 1,
  });
  const delBtn = {
    fontSize: "0.7rem", padding: "4px 10px", borderRadius: 5,
    border: "1px solid rgba(239,68,68,0.3)", background: "transparent",
    color: "#f87171", cursor: "pointer", fontFamily: "inherit", marginLeft: 6,
  };

  return (
    <div style={{ background: t.bgAlt, border: `1px solid ${t.border}`, borderRadius: 10, padding: "18px 20px" }}>
      <div style={{ fontSize: "0.72rem", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.07em", color: t.textFaint, marginBottom: 14 }}>
        Background Media
      </div>
      <div style={rowStyle}>
        {/* ── Image ── */}
        <div style={slotStyle}>
          <div style={{ fontSize: "0.75rem", color: t.textMuted, marginBottom: 8, fontWeight: 500 }}>Chat Background Image</div>
          {imgUrl ? (
            <div style={{ position: "relative", marginBottom: 10 }}>
              <img src={imgUrl} alt="" style={{ width: "100%", height: 110, objectFit: "cover", borderRadius: 7, border: `1px solid ${t.border}` }}/>
              <div style={{ fontSize: "0.65rem", color: t.textFaint, marginTop: 4 }}>WebP · served at <code style={{ fontSize: "0.65rem" }}>{media.image_url?.split("?")[0]}</code></div>
            </div>
          ) : (
            <div style={{ width: "100%", height: 80, borderRadius: 7, border: `2px dashed ${t.border}`, display: "flex", alignItems: "center", justifyContent: "center", color: t.textFaint, fontSize: "0.72rem", marginBottom: 10 }}>
              No image
            </div>
          )}
          <div style={{ display: "flex", alignItems: "center", gap: 0 }}>
            <input ref={imgInputRef} type="file" accept="image/*" style={inp} onChange={handleImgUpload} />
            <button style={uploadBtn(imgUrl ? "Replace" : "Upload", uploading === "image")} disabled={uploading === "image"} onClick={() => imgInputRef.current?.click()}>
              {uploading === "image" ? "Uploading…" : imgUrl ? "Replace" : "Upload Image"}
            </button>
            {imgUrl && <button style={delBtn} disabled={deleting === "image"} onClick={() => handleDelete("image")}>{deleting === "image" ? "…" : "Remove"}</button>}
          </div>
          <div style={{ fontSize: "0.65rem", color: t.textFaint, marginTop: 6 }}>JPG/PNG/WebP → auto-converted to WebP · max 1920px</div>
        </div>

        {/* ── Music ── */}
        <div style={slotStyle}>
          <div style={{ fontSize: "0.75rem", color: t.textMuted, marginBottom: 8, fontWeight: 500 }}>Background Music</div>
          {musicUrl ? (
            <div style={{ marginBottom: 10 }}>
              <audio controls src={musicUrl} style={{ width: "100%", height: 36 }}/>
              <div style={{ fontSize: "0.65rem", color: t.textFaint, marginTop: 4 }}>Plays softly during voice chat</div>
            </div>
          ) : (
            <div style={{ width: "100%", height: 52, borderRadius: 7, border: `2px dashed ${t.border}`, display: "flex", alignItems: "center", justifyContent: "center", color: t.textFaint, fontSize: "0.72rem", marginBottom: 10 }}>
              No music
            </div>
          )}
          <div style={{ display: "flex", alignItems: "center", gap: 0 }}>
            <input ref={musicInputRef} type="file" accept="audio/*" style={inp} onChange={handleMusicUpload} />
            <button style={uploadBtn(musicUrl ? "Replace" : "Upload", uploading === "music")} disabled={uploading === "music"} onClick={() => musicInputRef.current?.click()}>
              {uploading === "music" ? "Uploading…" : musicUrl ? "Replace" : "Upload Music"}
            </button>
            {musicUrl && <button style={delBtn} disabled={deleting === "music"} onClick={() => handleDelete("music")}>{deleting === "music" ? "…" : "Remove"}</button>}
          </div>
          <div style={{ fontSize: "0.65rem", color: t.textFaint, marginTop: 6 }}>MP3/OGG/WAV · max 20 MB</div>
        </div>
      </div>
    </div>
  );
}

// ── Add Deity Modal ──────────────────────────────────────────────────────────
function AddDeityModal({ validVoices, onAdd, onClose, t }) {
  const [key,    setKey]    = useState("");
  const [label,  setLabel]  = useState("");
  const [emoji,  setEmoji]  = useState("✨");
  const [voice,  setVoice]  = useState("Puck");
  const [tempo,  setTempo]  = useState(1.25);
  const [style,  setStyle]  = useState("");
  const [saving, setSaving] = useState(false);
  const [err,    setErr]    = useState("");

  // Auto-generate key from label
  function handleLabelChange(v) {
    setLabel(v);
    setKey(v.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, ""));
  }

  async function submit(e) {
    e.preventDefault();
    const cleanKey = key.replace(/[^a-z0-9_]/g, "");
    if (!cleanKey)     { setErr("Key must be lowercase letters / numbers / underscores"); return; }
    if (!label.trim()) { setErr("Display name is required"); return; }
    setSaving(true); setErr("");
    try {
      const result = await api.createVoiceProfile({ key: cleanKey, label: label.trim(), emoji, voice, tempo, style });
      onAdd(result);
    } catch (ex) { setErr(ex.message); }
    finally { setSaving(false); }
  }

  // Close on backdrop click
  function onBackdrop(e) { if (e.target === e.currentTarget) onClose(); }

  const inp  = { width: "100%", background: t.bg, border: `1px solid ${t.border}`, borderRadius: 7, color: t.text, fontSize: "0.85rem", padding: "8px 11px", fontFamily: "inherit", boxSizing: "border-box" };
  const lbl  = { fontSize: "0.75rem", color: t.textMuted, marginBottom: 5, display: "block", fontWeight: 500 };
  const field = { marginBottom: 16 };

  return (
    <div onClick={onBackdrop} style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.55)", zIndex: 1000, display: "flex", alignItems: "center", justifyContent: "center", padding: 20 }}>
      <div style={{ background: t.bgAlt, border: `1px solid ${t.border}`, borderRadius: 14, width: "100%", maxWidth: 540, maxHeight: "90vh", display: "flex", flexDirection: "column", boxShadow: "0 24px 60px rgba(0,0,0,0.5)" }}>

        {/* Header */}
        <div style={{ padding: "18px 22px 14px", borderBottom: `1px solid ${t.border}`, display: "flex", alignItems: "center", justifyContent: "space-between" }}>
          <div>
            <div style={{ fontSize: "1rem", fontWeight: 700, color: t.text }}>Add Custom Deity</div>
            <div style={{ fontSize: "0.72rem", color: t.textMuted, marginTop: 2 }}>Configure voice, tempo, and personality for a new deity</div>
          </div>
          <button onClick={onClose} style={{ background: "transparent", border: "none", color: t.textFaint, cursor: "pointer", fontSize: "1.2rem", lineHeight: 1, padding: 4, borderRadius: 5 }}>✕</button>
        </div>

        {/* Body */}
        <form onSubmit={submit} style={{ flex: 1, overflowY: "auto", padding: "20px 22px" }}>

          {/* Emoji + Name side by side */}
          <div style={{ display: "flex", gap: 10, marginBottom: 16 }}>
            <div style={{ flexShrink: 0 }}>
              <label style={lbl}>Emoji</label>
              <input style={{ ...inp, width: 58, textAlign: "center", fontSize: "1.3rem", padding: "6px 8px" }}
                value={emoji} onChange={e => setEmoji(e.target.value)} maxLength={2} />
            </div>
            <div style={{ flex: 1 }}>
              <label style={lbl}>Display Name</label>
              <input style={inp} value={label} onChange={e => handleLabelChange(e.target.value)} placeholder="e.g. Saraswati" required />
            </div>
          </div>

          {/* Key */}
          <div style={field}>
            <label style={lbl}>Deity Key <span style={{ color: t.textFaint, fontWeight: 400 }}>(auto-generated, editable)</span></label>
            <input style={{ ...inp, fontFamily: "monospace", fontSize: "0.8rem", color: t.textMuted }}
              value={key} onChange={e => setKey(e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, ""))} placeholder="saraswati" required />
          </div>

          {/* Voice + Tempo */}
          <div style={{ display: "flex", gap: 12, marginBottom: 16 }}>
            <div style={{ flex: 2 }}>
              <label style={lbl}>Gemini Voice</label>
              <select style={{ ...inp, cursor: "pointer" }} value={voice} onChange={e => setVoice(e.target.value)}>
                {validVoices.map(v => <option key={v} value={v}>{v}</option>)}
              </select>
            </div>
            <div style={{ flex: 1 }}>
              <label style={lbl}>Tempo</label>
              <input type="number" min={0.25} max={3.0} step={0.05} style={{ ...inp, textAlign: "center" }}
                value={tempo} onChange={e => { const v = parseFloat(e.target.value); if (!isNaN(v)) setTempo(Math.round(v * 100) / 100); }} />
              <div style={{ fontSize: "0.67rem", color: t.textFaint, marginTop: 3 }}>1.0 = normal</div>
            </div>
          </div>

          {/* Style prompt */}
          <div style={field}>
            <label style={lbl}>Voice Personality &amp; Style</label>
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 8 }}>
              {QUICK_STYLES.map(qs => (
                <button key={qs.label} type="button"
                  style={{ fontSize: "0.7rem", padding: "3px 9px", borderRadius: 5, border: `1px solid ${t.border}`, background: style === qs.text ? t.accentMuted : "transparent", color: style === qs.text ? t.accent : t.textMuted, cursor: "pointer", fontFamily: "inherit", transition: "all 0.1s" }}
                  onClick={() => setStyle(qs.text)}>{qs.label}</button>
              ))}
            </div>
            <textarea style={{ ...inp, minHeight: 110, resize: "vertical", lineHeight: 1.6 }}
              value={style} onChange={e => setStyle(e.target.value)}
              placeholder="Describe how this deity should sound — tone, emotion, pace, accent, spiritual character…"
              spellCheck={false} />
            <div style={{ fontSize: "0.67rem", color: t.textFaint, marginTop: 3 }}>{style.length} characters</div>
          </div>

          {err && <div style={{ fontSize: "0.78rem", color: "#ef4444", marginBottom: 14, padding: "8px 12px", background: "rgba(239,68,68,0.08)", borderRadius: 6, border: "1px solid rgba(239,68,68,0.2)" }}>{err}</div>}

          {/* Footer buttons */}
          <div style={{ display: "flex", gap: 10, justifyContent: "flex-end", paddingTop: 4 }}>
            <button type="button" onClick={onClose}
              style={{ background: "transparent", border: `1px solid ${t.border}`, borderRadius: 7, padding: "8px 18px", color: t.textMuted, cursor: "pointer", fontSize: "0.85rem", fontFamily: "inherit" }}>
              Cancel
            </button>
            <button type="submit" disabled={saving}
              style={{ background: saving ? "rgba(212,168,67,0.5)" : t.accent, color: "#1a1207", border: "none", borderRadius: 7, padding: "8px 22px", fontSize: "0.85rem", fontWeight: 700, cursor: saving ? "not-allowed" : "pointer", fontFamily: "inherit", minWidth: 110 }}>
              {saving ? "Adding…" : "Add Deity"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

// ── main page ────────────────────────────────────────────────────────────────
export default function VoiceProfilesPage() {
  const t = useTheme();
  const [loading,     setLoading]     = useState(true);
  const [profiles,    setProfiles]    = useState({});
  const [validVoices, setValidVoices] = useState([]);
  const [selected,    setSelected]    = useState("krishna");
  const [draft,       setDraft]       = useState(null);
  const [dirty,       setDirty]       = useState(false);
  const [saving,      setSaving]      = useState(false);
  const [deleting,    setDeleting]    = useState(false);
  const [showAdd,     setShowAdd]     = useState(false);
  const [toast,       setToast]       = useState(null);
  const [media,       setMedia]       = useState({});   // { deity: { image_url, music_url } }
  const [toggling,    setToggling]    = useState(null); // deity key currently being toggled
  const [publishing,  setPublishing]  = useState(false); // publish-onboarding upload in flight
  const [testing,     setTesting]     = useState(false); // Test (preview) audio fetch in flight
  const testAudioRef = useRef(null);                     // currently playing preview audio

  const loadProfiles = useCallback(async () => {
    setLoading(true);
    try {
      const [voiceRes, mediaRes] = await Promise.all([
        api.listVoiceProfiles(),
        api.listDeityMedia().catch(() => ({ media: {} })),
      ]);
      setProfiles(voiceRes.deities || {});
      setValidVoices(voiceRes.valid_voices || []);
      setMedia(mediaRes.media || {});
    } catch (err) {
      setToast({ message: `Failed to load: ${err.message}`, type: "error" });
    } finally { setLoading(false); }
  }, []);

  useEffect(() => { loadProfiles(); }, [loadProfiles]);

  useEffect(() => {
    if (profiles[selected]) { setDraft({ ...profiles[selected] }); setDirty(false); }
  }, [selected, profiles]);

  function setDraftField(k, v) { setDraft(d => ({ ...d, [k]: v })); setDirty(true); }

  const customDeities = Object.keys(profiles).filter(k => !BUILTIN_META[k]);

  function getMeta(key) {
    if (BUILTIN_META[key]) return BUILTIN_META[key];
    const p = profiles[key];
    return { label: p?.label || key, emoji: p?.emoji || "✨" };
  }

  async function handleSave() {
    setSaving(true);
    try {
      const saved = await api.saveVoiceProfile(selected, {
        voice: draft.voice,
        tempo: draft.tempo,
        style: draft.style,
        onboarding_script: draft.onboarding_script ?? "",
      });
      setProfiles(p => ({
        ...p,
        [selected]: {
          ...p[selected],
          voice: saved.voice,
          tempo: saved.tempo,
          style: saved.style,
          onboarding_script: saved.onboarding_script,
        },
      }));
      setDirty(false);
      setToast({ message: `${getMeta(selected).label} saved ✓`, type: "success" });
    } catch (err) { setToast({ message: err.message, type: "error" }); }
    finally { setSaving(false); }
  }

  async function handleToggle(key, e) {
    e.stopPropagation();
    if (toggling) return;
    const current = profiles[key]?.enabled !== false; // default true
    setToggling(key);
    try {
      await api.saveVoiceProfile(key, { enabled: !current });
      setProfiles(p => ({ ...p, [key]: { ...p[key], enabled: !current } }));
    } catch (err) { setToast({ message: err.message, type: "error" }); }
    finally { setToggling(null); }
  }

  // Test = preview audio of the CURRENT textarea contents using the deity's
  // voice profile. No upload, no Firestore writes — safe to iterate without
  // overwriting whatever is live in production. Routes through the existing
  // /tts endpoint with language=hi-en so Gemini treats it as Hinglish.
  async function handleTestOnboarding() {
    const text = (draft?.onboarding_script ?? "").trim();
    if (!text) {
      setToast({ message: "Type a script first, then click Test.", type: "error" });
      return;
    }
    setTesting(true);
    try {
      const url = await api.tts(text, "hi-en", selected);
      // Stop whatever was playing from a previous Test press.
      if (testAudioRef.current) {
        testAudioRef.current.pause();
        URL.revokeObjectURL(testAudioRef.current.src);
      }
      const audio = new Audio(url);
      testAudioRef.current = audio;
      audio.onended = () => { URL.revokeObjectURL(url); testAudioRef.current = null; };
      await audio.play();
    } catch (err) {
      setToast({ message: `Test failed: ${err.message}`, type: "error" });
    } finally {
      setTesting(false);
    }
  }

  // Publish = render the SAVED script + upload to the deity-media bucket +
  // write URL + version to Firestore. Production users see the new clip on
  // their next /api/gods/onboarding-clips fetch. Requires the script to be
  // saved first so what gets published matches what the admin sees.
  async function handlePublishOnboarding() {
    if (dirty) {
      setToast({ message: "Save changes first, then publish.", type: "error" });
      return;
    }
    if (!confirm(`Publish onboarding voice clip for "${getMeta(selected).label}" to production?\n\nThis overwrites the existing clip in the deity-media bucket — every user app picks it up on next launch.`)) {
      return;
    }
    setPublishing(true);
    try {
      const res = await api.publishOnboardingClip(selected);
      setProfiles(p => ({
        ...p,
        [selected]: {
          ...p[selected],
          onboarding_voice_url: res.onboarding_voice_url,
          onboarding_version: res.onboarding_version,
        },
      }));
      setToast({
        message: `Published to production (${res.size_kb} KB)`,
        type: "success",
      });
    } catch (err) {
      setToast({ message: `Publish failed: ${err.message}`, type: "error" });
    } finally {
      setPublishing(false);
    }
  }

  async function handleDelete() {
    const meta = getMeta(selected);
    const isBuiltin = !!BUILTIN_META[selected];
    const msg = isBuiltin
      ? `Reset "${meta.label}" to hardcoded defaults?`
      : `Delete "${meta.label}" permanently? This cannot be undone.`;
    if (!confirm(msg)) return;
    setDeleting(true);
    try {
      const res = await api.deleteVoiceProfile(selected);
      if (res.deleted) {
        const next = [...BUILTIN_ORDER.filter(k => profiles[k]), ...customDeities.sort()].find(k => k !== selected);
        setProfiles(p => { const np = { ...p }; delete np[selected]; return np; });
        setSelected(next || "krishna");
        setToast({ message: `${meta.label} deleted`, type: "success" });
      } else {
        setProfiles(p => ({ ...p, [selected]: { ...p[selected], voice: res.voice, tempo: res.tempo, style: res.style } }));
        setDirty(false);
        setToast({ message: `${meta.label} reset to defaults`, type: "success" });
      }
    } catch (err) { setToast({ message: err.message, type: "error" }); }
    finally { setDeleting(false); }
  }

  function handleDeityAdded(result) {
    setProfiles(p => ({ ...p, [result.deity]: { voice: result.voice, tempo: result.tempo, style: result.style, label: result.label, emoji: result.emoji, builtin: false } }));
    setSelected(result.deity);
    setShowAdd(false);
    setToast({ message: `${result.label} added ✓`, type: "success" });
  }

  // styles
  const S = {
    root:     { display: "flex", height: "100%", overflow: "hidden", fontFamily: "inherit" },
    sidebar:  { width: 210, minWidth: 210, background: t.bgAlt, borderRight: `1px solid ${t.border}`, display: "flex", flexDirection: "column", overflow: "hidden" },
    sideTop:  { padding: "12px 16px 8px", borderBottom: `1px solid ${t.border}`, display: "flex", alignItems: "center", justifyContent: "space-between" },
    sideLabel:{ fontSize: "0.72rem", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.08em", color: t.textFaint },
    addBtn:   { display: "flex", alignItems: "center", gap: 3, fontSize: "0.72rem", color: t.accent, background: "transparent", border: "none", cursor: "pointer", fontFamily: "inherit", padding: "2px 4px", borderRadius: 4 },
    sideList: { flex: 1, overflowY: "auto", padding: "6px 6px" },
    secLabel: { fontSize: "0.62rem", textTransform: "uppercase", letterSpacing: "0.1em", color: t.textFaint, padding: "6px 8px 3px", marginTop: 4 },
    sideItem: (active) => ({ display: "flex", alignItems: "center", gap: 8, padding: "8px 10px", borderRadius: 7, cursor: "pointer", background: active ? t.accentMuted : "transparent", border: `1px solid ${active ? "rgba(212,168,67,0.15)" : "transparent"}`, color: active ? t.accent : t.text, fontSize: "0.82rem", fontWeight: active ? 600 : 400, transition: "all 0.1s", marginBottom: 2 }),
    customTag:{ fontSize: "0.6rem", background: "rgba(139,92,246,0.2)", color: "#a78bfa", borderRadius: 3, padding: "1px 5px", marginLeft: "auto", flexShrink: 0 },
    main:     { flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" },
    hdr:      { borderBottom: `1px solid ${t.border}`, padding: "14px 24px", display: "flex", alignItems: "center", justifyContent: "space-between" },
    hdrTitle: { fontSize: "1rem", fontWeight: 600, color: t.text },
    hdrSub:   { fontSize: "0.75rem", color: t.textMuted, marginTop: 2 },
    body:     { flex: 1, overflowY: "auto", padding: "24px 28px", display: "flex", flexDirection: "column", gap: 24 },
    card:     { background: t.bgAlt, border: `1px solid ${t.border}`, borderRadius: 10, padding: "18px 20px" },
    cardTtl:  { fontSize: "0.72rem", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.07em", color: t.textFaint, marginBottom: 12 },
    row:      { display: "flex", gap: 16, alignItems: "flex-start", flexWrap: "wrap" },
    lbl:      { fontSize: "0.78rem", color: t.textMuted, marginBottom: 5, display: "block" },
    sel:      { background: t.bg, border: `1px solid ${t.border}`, borderRadius: 6, color: t.text, fontSize: "0.85rem", padding: "7px 10px", fontFamily: "inherit", cursor: "pointer", minWidth: 150 },
    numInp:   { background: t.bg, border: `1px solid ${t.border}`, borderRadius: 6, color: t.text, fontSize: "0.85rem", padding: "7px 10px", fontFamily: "inherit", width: 90, textAlign: "center" },
    textarea: { background: t.bg, border: `1px solid ${t.border}`, borderRadius: 6, color: t.text, fontSize: "0.82rem", padding: "10px 12px", lineHeight: 1.6, fontFamily: "inherit", resize: "vertical", width: "100%", minHeight: 180, boxSizing: "border-box" },
    qRow:     { display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 8 },
    qBtn:     { fontSize: "0.72rem", padding: "4px 10px", borderRadius: 5, border: `1px solid ${t.border}`, background: "transparent", color: t.textMuted, cursor: "pointer", fontFamily: "inherit" },
    footer:   { borderTop: `1px solid ${t.border}`, padding: "12px 28px", display: "flex", gap: 10, alignItems: "center" },
    dirtyChip:{ display: "flex", alignItems: "center", gap: 5, fontSize: "0.75rem", color: "#f59e0b" },
    dirtyDot: { width: 7, height: 7, borderRadius: "50%", background: "#f59e0b", flexShrink: 0 },
  };

  const meta      = getMeta(selected);
  const isBuiltin = !!BUILTIN_META[selected];

  if (loading) {
    return <div style={{ ...S.root, alignItems: "center", justifyContent: "center", color: t.textMuted, fontSize: 14 }}>Loading voice profiles…</div>;
  }

  return (
    <div style={S.root}>
      {/* ── sidebar ── */}
      <aside style={S.sidebar}>
        <div style={S.sideTop}>
          <span style={S.sideLabel}>Deities</span>
          <button style={S.addBtn} onClick={() => setShowAdd(v => !v)} title="Add custom deity">
            <I.Plus size={12}/> Add
          </button>
        </div>

        <div style={S.sideList}>
          <div style={S.secLabel}>Built-in</div>
          {BUILTIN_ORDER.filter(k => profiles[k]).map(k => {
            const m = BUILTIN_META[k]; const active = k === selected;
            const enabled = profiles[k]?.enabled !== false;
            return (
              <div key={k} style={S.sideItem(active)} onClick={() => { if (dirty && !confirm("Discard unsaved changes?")) return; setSelected(k); }}>
                <span style={{ fontSize: "1rem", opacity: enabled ? 1 : 0.4 }}>{m.emoji}</span>
                <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", opacity: enabled ? 1 : 0.45 }}>{m.label}</span>
                {k !== "_default" && <ToggleSwitch on={enabled} loading={toggling === k} onClick={e => handleToggle(k, e)} />}
              </div>
            );
          })}

          {customDeities.length > 0 && (
            <>
              <div style={S.secLabel}>Custom</div>
              {customDeities.sort().map(k => {
                const m = getMeta(k); const active = k === selected;
                return (
                  <div key={k} style={S.sideItem(active)} onClick={() => { if (dirty && !confirm("Discard unsaved changes?")) return; setSelected(k); }}>
                    <span style={{ fontSize: "1rem", opacity: profiles[k]?.enabled !== false ? 1 : 0.4 }}>{m.emoji}</span>
                    <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", opacity: profiles[k]?.enabled !== false ? 1 : 0.45 }}>{m.label}</span>
                    <span style={S.customTag}>custom</span>
                    <ToggleSwitch on={profiles[k]?.enabled !== false} loading={toggling === k} onClick={e => handleToggle(k, e)} />
                  </div>
                );
              })}
            </>
          )}
        </div>

      </aside>

      {/* ── editor ── */}
      <div style={S.main}>
        <div style={S.hdr}>
          <div>
            <div style={S.hdrTitle}>{meta.emoji} {meta.label} — Voice Profile</div>
            <div style={S.hdrSub}>
              Configure TTS voice, speaking tempo, and personality style.
              {!isBuiltin && <span style={{ marginLeft: 8, color: "#a78bfa", fontSize: "0.72rem", background: "rgba(139,92,246,0.15)", padding: "1px 6px", borderRadius: 3 }}>Custom deity</span>}
            </div>
            <div style={{ ...S.hdrSub, color: t.accent, marginTop: 3 }}>
              This only changes how the voice <strong>sounds</strong> (TTS) — not what the deity says in chat. For chat identity + scripture, use the <strong>Deity Personas</strong> tab.
            </div>
          </div>
          {dirty && <div style={S.dirtyChip}><div style={S.dirtyDot}/> Unsaved changes</div>}
        </div>

        <div style={S.body}>
          {draft && (
            <>
              <div style={S.card}>
                <div style={S.cardTtl}>Voice &amp; Tempo</div>
                <div style={S.row}>
                  <div>
                    <label style={S.lbl}>Gemini Voice</label>
                    <select style={S.sel} value={draft.voice || ""} onChange={e => setDraftField("voice", e.target.value)}>
                      {validVoices.map(v => <option key={v} value={v}>{v}</option>)}
                    </select>
                  </div>
                  <div>
                    <label style={S.lbl}>Tempo (0.25 – 3.0)</label>
                    <input type="number" min={0.25} max={3.0} step={0.05} style={S.numInp}
                      value={draft.tempo ?? 1.0}
                      onChange={e => { const v = parseFloat(e.target.value); if (!isNaN(v)) setDraftField("tempo", Math.round(v * 100) / 100); }}
                    />
                    <div style={{ fontSize: "0.68rem", color: t.textFaint, marginTop: 4 }}>1.0 = normal · 1.5 = 50% faster</div>
                  </div>
                </div>
              </div>

              <div style={S.card}>
                <div style={S.cardTtl}>Personality &amp; Style Prompt</div>
                <div style={{ fontSize: "0.75rem", color: t.textMuted, marginBottom: 10, lineHeight: 1.5 }}>
                  Sent to Gemini TTS as a voice-acting instruction before every response.
                  Describe tone, emotion, pace, accent, and spiritual character.
                </div>
                <div style={S.qRow}>
                  {QUICK_STYLES.map(qs => (
                    <button key={qs.label} style={S.qBtn} onClick={() => setDraftField("style", qs.text)}>{qs.label}</button>
                  ))}
                </div>
                <textarea style={S.textarea} value={draft.style || ""} onChange={e => setDraftField("style", e.target.value)} placeholder="Describe how this deity should sound…" spellCheck={false} />
                <div style={{ fontSize: "0.7rem", color: t.textFaint, marginTop: 6 }}>{(draft.style || "").length} characters</div>
              </div>

              {/* ── Media card ── */}
              {selected !== "_default" && (
                <DeityMediaCard
                  deity={selected}
                  media={media[selected] || {}}
                  t={t}
                  onMediaChange={updated => setMedia(m => ({ ...m, [selected]: { ...(m[selected] || {}), ...updated } }))}
                  onToast={setToast}
                />
              )}

              {/* ── Onboarding voice clip ── */}
              {selected !== "_default" && (
                <div style={{
                  background: t.cardBg, border: `1px solid ${t.border}`,
                  borderRadius: 10, padding: 16, marginTop: 12,
                }}>
                  <div style={{ marginBottom: 10 }}>
                    <div style={{ fontSize: "0.85rem", fontWeight: 600, color: t.text }}>
                      Onboarding voice clip
                    </div>
                    <div style={{ fontSize: "0.72rem", color: t.textMuted, marginTop: 2 }}>
                      5–8s tutorial-tour clip. Edit script → Test (preview, no upload) → Save → Publish (production).
                    </div>
                  </div>

                  {/* Editable script */}
                  <label style={{ fontSize: "0.7rem", color: t.textMuted, display: "block", marginBottom: 4 }}>
                    Script (Hinglish)
                  </label>
                  <textarea
                    value={draft?.onboarding_script ?? ""}
                    onChange={e => setDraftField("onboarding_script", e.target.value)}
                    placeholder="e.g. Mere priya, mujhse boli mein baat karni ho toh yeh button daba dena…"
                    rows={3}
                    style={{
                      width: "100%", boxSizing: "border-box",
                      background: t.inputBg || t.cardBg,
                      color: t.text,
                      border: `1px solid ${t.border}`,
                      borderRadius: 6, padding: 8,
                      fontSize: "0.8rem", lineHeight: 1.45,
                      resize: "vertical",
                      fontFamily: "inherit",
                    }}
                  />
                  <div style={{ fontSize: "0.65rem", color: t.textFaint, marginTop: 4 }}>
                    Empty → resets to the gendered default for this deity.
                  </div>

                  {/* Action row: Test (no upload) + Publish (production) */}
                  <div style={{ display: "flex", gap: 8, marginTop: 10, alignItems: "center" }}>
                    <Btn
                      onClick={handleTestOnboarding}
                      disabled={testing || publishing}
                      title="Render current textarea text and play it back. No upload, no Firestore write."
                    >
                      {testing ? "Generating…" : "▶ Test"}
                    </Btn>
                    <Btn
                      onClick={handlePublishOnboarding}
                      disabled={publishing || testing || saving}
                      title="Render the SAVED script and upload to production. Save changes first."
                      style={{ background: "rgba(239,68,68,0.12)", borderColor: "rgba(239,68,68,0.4)", color: "#f87171" }}
                    >
                      {publishing ? "Publishing…" : "⬆ Publish to production"}
                    </Btn>
                  </div>

                  {/* Currently-published clip preview */}
                  {profiles[selected]?.onboarding_voice_url && (
                    <div style={{ marginTop: 12, paddingTop: 12, borderTop: `1px solid ${t.border}` }}>
                      <div style={{ fontSize: "0.7rem", color: t.textMuted, marginBottom: 6 }}>
                        Currently published in production:
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                        <audio
                          controls
                          src={profiles[selected].onboarding_voice_url}
                          style={{ flex: 1, height: 32 }}
                        />
                        {profiles[selected].onboarding_version && (
                          <span style={{ fontSize: "0.7rem", color: t.textFaint }}>
                            v{new Date(profiles[selected].onboarding_version).toISOString().slice(0, 16).replace("T", " ")}
                          </span>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              )}
            </>
          )}
        </div>

        <div style={S.footer}>
          <Btn onClick={handleSave} disabled={saving || !dirty} style={{ opacity: dirty ? 1 : 0.4 }}>
            <I.Save size={14} style={{ marginRight: 6 }}/>{saving ? "Saving…" : "Save Changes"}
          </Btn>
          <Btn onClick={handleDelete} disabled={deleting || saving}
            style={{ background: "transparent", border: `1px solid rgba(239,68,68,0.3)`, color: isBuiltin ? t.textMuted : "#f87171", marginLeft: "auto" }}
            title={isBuiltin ? "Reset to hardcoded defaults" : "Permanently delete this deity"}
          >
            {isBuiltin
              ? <><I.Reset size={14} style={{ marginRight: 6 }}/>{deleting ? "Resetting…" : "Reset to Defaults"}</>
              : <><I.Trash size={14} style={{ marginRight: 6 }}/>{deleting ? "Deleting…" : "Delete Deity"}</>}
          </Btn>
        </div>
      </div>

      {showAdd && <AddDeityModal validVoices={validVoices} onAdd={handleDeityAdded} onClose={() => setShowAdd(false)} t={t} />}
      {toast && <Toast message={toast.message} type={toast.type} onDone={() => setToast(null)} />}
    </div>
  );
}
