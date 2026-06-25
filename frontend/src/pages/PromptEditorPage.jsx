// src/pages/PromptEditorPage.jsx
// LLM Prompt editor — the core page of the admin panel.
// Split view: SectionEditor (left, structured prompt editing) + ChatPreview (right, live test).
// Both panels can go fullscreen independently. Changes are saved to the selected
// RAG profile on the backend via api.savePrompt().
import { useState, useEffect } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { Btn, Toggle, Toast } from "../components/primitives.jsx";
import SectionEditor, { parseSections, sectionsToText } from "../components/SectionEditor.jsx";
import ChatPreview from "../components/ChatPreview.jsx";
import { api } from "../lib/api.js";

// View modes for the split
// "split": 50/50, "editor": editor only (chat hidden), "chat": chat only (editor hidden)
const VIEW_MODES = ["split", "editor", "chat"];

export default function PromptEditorPage() {
  const t = useTheme();
  const [tab, setTab] = useState("system");
  const [sys, setSys] = useState([]);
  const [aug, setAug] = useState([]);
  const [grt, setGrt] = useState([]);
  const [raw, setRaw] = useState(false);
  const [rawTxt, setRawTxt] = useState("");
  const [dirty, setDirty] = useState(false);
  const [toast, setToast] = useState(null);
  const [view, setView] = useState("split");
  const [profiles, setProfiles] = useState([]);
  const [profileId, setProfileId] = useState("default");
  const [loadingProfile, setLoadingProfile] = useState(true);
  const [saving, setSaving] = useState(false);

  // Load profiles list + active profile on mount
  useEffect(() => {
    (async () => {
      try {
        const list = await api.listProfiles();
        setProfiles(list.profiles || []);
        // Default to whichever profile is actually ACTIVE right now — the same
        // resolver real chat traffic uses (festival > subscription > base) —
        // so the editor always opens on what's actually live, never a guess.
        let toLoad = null;
        try {
          const active = await api.activeProfile();
          if (active?.id) toLoad = list.profiles?.find(p => p.id === active.id);
        } catch { /* nothing active resolved — fall through to defaults below */ }
        toLoad = toLoad || list.profiles?.find(p => p.id === "default") || list.profiles?.[0];
        if (toLoad) {
          setProfileId(toLoad.id);
          loadProfileIntoEditor(toLoad);
        }
      } catch (err) {
        setToast({ message: `Failed to load profiles: ${err.message}`, type: "error" });
      } finally {
        setLoadingProfile(false);
      }
    })();
  }, []);

  function loadProfileIntoEditor(prof) {
    setSys(parseSections(prof.system_prompt || ""));
    setAug(parseSections(prof.augmented_query_template || ""));
    setGrt(parseSections(prof.greeting_template || ""));
    setDirty(false);
    setRaw(false);
  }

  async function switchProfile(id) {
    if (dirty && !window.confirm("You have unsaved changes. Switch profiles and lose them?")) return;
    setProfileId(id);
    setLoadingProfile(true);
    try {
      const prof = await api.getProfile(id);
      loadProfileIntoEditor(prof);
    } catch (err) {
      setToast({ message: err.message, type: "error" });
    } finally {
      setLoadingProfile(false);
    }
  }

  const cur = tab === "system" ? sys : tab === "augmented" ? aug : grt;
  const set = tab === "system" ? setSys : tab === "augmented" ? setAug : setGrt;

  useEffect(() => { if (raw) setRawTxt(sectionsToText(cur)); }, [raw, tab]);  // eslint-disable-line

  const tabs = [
    { id: "system",    label: "System",    sub: "Core personality" },
    { id: "augmented", label: "Query",     sub: "RAG wrapper" },
    { id: "greeting",  label: "Greet",     sub: "Hello flow" },
  ];

  const activeProfile = profiles.find(p => p.id === profileId);

  async function handleSave() {
    if (!activeProfile) return;
    setSaving(true);
    try {
      const payload = {
        name: activeProfile.name,
        type: activeProfile.type,
        users: activeProfile.users,
        description: activeProfile.description,
        active: activeProfile.active,
        system_prompt: sectionsToText(sys),
        augmented_query_template: sectionsToText(aug),
        greeting_template: sectionsToText(grt),
      };
      await api.upsertProfile(profileId, payload);
      setDirty(false);
      setToast({ message: `Saved "${activeProfile.name}" — live on next user query`, type: "success" });
      // Refresh list to get latest updated_at
      const list = await api.listProfiles();
      setProfiles(list.profiles || []);
    } catch (err) {
      setToast({ message: err.message, type: "error" });
    } finally {
      setSaving(false);
    }
  }

  function handleReset() {
    if (!activeProfile) return;
    loadProfileIntoEditor(activeProfile);
    setToast({ message: "Reset to last saved version", type: "info" });
  }

  const showEditor = view !== "chat";
  const showPreview = view !== "editor";

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", overflow: "hidden" }}>
      {toast && <Toast {...toast} onClose={() => setToast(null)}/>}

      {/* Header */}
      <div style={{ padding: "12px 20px", borderBottom: `1px solid ${t.border}`, display: "flex", alignItems: "center", justifyContent: "space-between", background: t.bgAlt, flexShrink: 0 }}>
        <div>
          <h2 style={{ fontSize: "1.05rem", fontWeight: 700, color: t.text, margin: 0, fontFamily: "'Instrument Serif',Georgia,serif" }}>LLM Prompt Editor</h2>
          <p style={{ fontSize: "0.66rem", color: t.textMuted, margin: "2px 0 0" }}>
            Edit → Save to Firestore → RAG reads live on next query
            {activeProfile?.active && <span style={{ color: t.success, marginLeft: 8 }}>● Active</span>}
          </p>
        </div>
        <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
          {/* Profile selector */}
          <div style={{ display: "flex", alignItems: "center", gap: 5, padding: "5px 10px", background: t.surface2, borderRadius: 7, border: `1px solid ${t.border}` }}>
            <I.Layers style={{ color: t.textMuted }} size={12}/>
            <select value={profileId} onChange={e => switchProfile(e.target.value)} style={{ background: "transparent", border: "none", color: t.textSoft, fontSize: "0.72rem", outline: "none", fontFamily: "inherit", maxWidth: 180 }}>
              {profiles.map(p => (
                <option key={p.id} value={p.id}>
                  {p.name}{p.active ? " ● active" : ""}
                </option>
              ))}
            </select>
          </div>

          {/* View mode buttons */}
          <div style={{ display: "flex", gap: 2, background: t.surface2, borderRadius: 7, padding: 2, border: `1px solid ${t.border}` }}>
            <Btn variant="ghost" active={view === "editor"} onClick={() => setView("editor")} title="Editor only">
              <I.Prompt size={13}/>
            </Btn>
            <Btn variant="ghost" active={view === "split"} onClick={() => setView("split")} title="Split view">
              <I.Split size={13}/>
            </Btn>
            <Btn variant="ghost" active={view === "chat"} onClick={() => setView("chat")} title="Preview only">
              <I.Eye size={13}/>
            </Btn>
          </div>

          <Btn onClick={handleReset} disabled={!dirty} title="Reset to last saved">
            <I.Reset size={14}/>
          </Btn>
          <Btn variant="primary" disabled={!dirty || saving} onClick={handleSave}>
            <I.Save size={14}/> {saving ? "Saving..." : "Save"}
          </Btn>
        </div>
      </div>

      {/* Tabs (hidden in chat-only view) */}
      {showEditor && (
        <div style={{ display: "flex", padding: "0 20px", borderBottom: `1px solid ${t.border}`, background: t.bgAlt, flexShrink: 0, alignItems: "flex-end" }}>
          {tabs.map(tb => (
            <button key={tb.id} onClick={() => { setTab(tb.id); setRaw(false); }} style={{
              padding: "8px 14px 7px", border: "none",
              borderBottom: tab === tb.id ? `2px solid ${t.accent}` : "2px solid transparent",
              background: "transparent",
              color: tab === tb.id ? t.accent : t.textMuted,
              fontSize: "0.76rem",
              fontWeight: tab === tb.id ? 600 : 400,
              cursor: "pointer", fontFamily: "inherit",
            }}>
              <div>{tb.label}</div>
              <div style={{ fontSize: "0.56rem", color: t.textFaint, marginTop: 1 }}>{tb.sub}</div>
            </button>
          ))}
          <div style={{ flex: 1 }}/>
          <div style={{ display: "flex", alignItems: "center", gap: 6, paddingBottom: 8 }}>
            <span style={{ fontSize: "0.68rem", color: t.textMuted, fontFamily: "'DM Mono',monospace" }}>raw</span>
            <Toggle on={raw} onChange={v => { if (v) setRawTxt(sectionsToText(cur)); setRaw(v); }}/>
          </div>
        </div>
      )}

      {/* Body: split view */}
      <div style={{ flex: 1, display: "flex", overflow: "hidden" }}>
        {showEditor && (
          <div style={{
            flex: 1, overflowY: "auto", padding: 18,
            borderRight: showPreview ? `1px solid ${t.border}` : "none",
          }}>
            {loadingProfile ? (
              <div style={{ color: t.textMuted, fontSize: "0.85rem" }}>Loading profile…</div>
            ) : raw ? (
              <div style={{ display: "flex", flexDirection: "column", gap: 10, height: "100%" }}>
                <textarea value={rawTxt} onChange={e => { setRawTxt(e.target.value); setDirty(true); }} style={{
                  flex: 1, background: t.surface, border: `1px solid ${t.border}`,
                  borderRadius: 9, padding: 14, color: t.textSoft,
                  fontSize: "0.78rem", fontFamily: "'DM Mono',monospace",
                  lineHeight: 1.7, resize: "none", outline: "none", minHeight: 300,
                }}/>
                <Btn variant="primary" onClick={() => { set(parseSections(rawTxt)); setRaw(false); }} style={{ alignSelf: "flex-start" }}>
                  Apply & Switch to Sections
                </Btn>
              </div>
            ) : (
              <SectionEditor
                sections={cur}
                onChange={s => { set(s); setDirty(true); }}
                label={tabs.find(x => x.id === tab)?.label}
              />
            )}
          </div>
        )}
        {showPreview && (
          <div style={{
            width: view === "chat" ? "100%" : 400,
            minWidth: view === "chat" ? "100%" : 340,
            flexShrink: 0, padding: 8,
          }}>
            <ChatPreview
              sysTxt={sectionsToText(sys)}
              augTxt={sectionsToText(aug)}
              grtTxt={sectionsToText(grt)}
              profileName={activeProfile?.name}
            />
          </div>
        )}
      </div>
    </div>
  );
}
