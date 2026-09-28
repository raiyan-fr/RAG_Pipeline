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
  // The two LIVE Settings pointers (base + festival overlay). Editing here does
  // NOT change them — set the live prompt from Settings. Shown as badges only.
  const [prodId, setProdId] = useState(null);
  const [festId, setFestId] = useState(null);

  // Load profiles list on mount. Open on the profile TOGGLED ON in the config
  // page (the `active` flag — the editor's test selection, single-select). Fetch
  // the two production pointers so we can SHOW what users actually get.
  useEffect(() => {
    (async () => {
      try {
        const list = await api.listProfiles();
        setProfiles(list.profiles || []);
        // What's LIVE for users (Settings). Badges only; does not decide what the
        // editor opens on.
        try {
          const prod = await api.productionProfile();
          if (prod?.profile_id) setProdId(prod.profile_id);
        } catch { /* no base pointer resolved — badge just hidden */ }
        try {
          const fest = await api.festivalProfile();
          setFestId(fest?.profile_id || null);
        } catch { /* no festival overlay live */ }
        // Default-open = the toggled-on test profile (prefer the active base, the
        // foundation); fall back to any active, then v6/default/first. The preview
        // composes the active base + active festival regardless of which is open.
        const actives = (list.profiles || []).filter(p => p.active);
        const toLoad = actives.find(p => (p.type || "base") === "base")
          || actives[0]
          || list.profiles?.find(p => p.id === "v6")
          || list.profiles?.find(p => p.id === "default")
          || list.profiles?.[0];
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
  // The festival currently layered on top of the live base for users — the
  // Settings festival pointer, NOT the editor's `active` toggle. Shown so the
  // editor makes the live stack clear.
  const liveFestival = festId ? profiles.find(p => p.id === festId) : null;

  // ── Combined test preview = active BASE + active FESTIVAL (the config toggles) ─
  // Mirrors production composition (resolve_live_prompt): the festival's
  // system_prompt is appended after the base; non-empty festival query/greeting
  // templates override the base's. Whichever of the two is currently OPEN in the
  // editor contributes its live (unsaved) buffer; the other contributes its saved
  // content. This lets us test the real base+festival output before promoting it.
  const activeBase = profiles.find(p => (p.type || "base") === "base" && p.active);
  const activeFestival = profiles.find(p => p.type === "festival" && p.active);

  function partFor(prof, field) {
    if (!prof) return "";
    if (prof.id === profileId) {
      return field === "system" ? sectionsToText(sys)
        : field === "augmented" ? sectionsToText(aug) : sectionsToText(grt);
    }
    return field === "system" ? (prof.system_prompt || "")
      : field === "augmented" ? (prof.augmented_query_template || "") : (prof.greeting_template || "");
  }

  // Compose only when the open profile is part of the active base/festival test
  // pair; otherwise preview the open profile alone (e.g. editing an inactive one).
  const openInTestPair = (activeBase && profileId === activeBase.id) || (activeFestival && profileId === activeFestival.id);
  let previewSys, previewAug, previewGrt, previewName, previewProfileId;
  if (openInTestPair && (activeBase || activeFestival)) {
    const baseSys = partFor(activeBase, "system");
    const festSys = partFor(activeFestival, "system");
    previewSys = festSys.trim()
      ? (baseSys.trim() ? baseSys.replace(/\s+$/, "") + "\n\n" + festSys.trim() : festSys.trim())
      : baseSys;
    const festAug = partFor(activeFestival, "augmented");
    const festGrt = partFor(activeFestival, "greeting");
    previewAug = festAug.trim() ? festAug : partFor(activeBase, "augmented");
    previewGrt = festGrt.trim() ? festGrt : partFor(activeBase, "greeting");
    previewName = [activeBase?.name, activeFestival?.name].filter(Boolean).join(" + ");
    // The base profile decides the conversation flow (v14 = mood flow) — see llm._MOOD_FLOW_PROFILES.
    previewProfileId = activeBase?.id;
  } else {
    previewSys = sectionsToText(sys);
    previewAug = sectionsToText(aug);
    previewGrt = sectionsToText(grt);
    previewName = activeProfile?.name;
    previewProfileId = profileId;
  }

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
      const isLiveBase = profileId === prodId;
      const isLiveOverlay = profileId === festId;
      setToast({
        message: isLiveBase
          ? `Saved "${activeProfile.name}" — it's the live base, changes apply on next query`
          : isLiveOverlay
            ? `Saved "${activeProfile.name}" — it's the live festival overlay, changes apply on next query`
            : `Saved "${activeProfile.name}" (testing only — set it live in Settings → Production Prompt)`,
        type: "success",
      });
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
            Edit → Save to Firestore. For testing — saving here does NOT change the live prompt. The preview tests the active <strong>base + festival combined</strong> (toggle both in Config); promote them in Settings → Production Prompt when finalized.
            {openInTestPair && activeBase && activeFestival && (
              <span style={{ color: t.accent2, marginLeft: 8 }}>⊕ preview: {activeBase.name} + {activeFestival.name}</span>
            )}
            {profileId === prodId
              ? <span style={{ color: t.success, marginLeft: 8 }}>● LIVE base for users</span>
              : (prodId && <span style={{ color: t.textFaint, marginLeft: 8 }}>(live base: {prodId})</span>)}
            {liveFestival && <span style={{ color: t.accent, marginLeft: 8 }}>✦ + {liveFestival.name} overlay</span>}
          </p>
        </div>
        <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
          {/* Profile selector */}
          <div style={{ display: "flex", alignItems: "center", gap: 5, padding: "5px 10px", background: t.surface2, borderRadius: 7, border: `1px solid ${t.border}` }}>
            <I.Layers style={{ color: t.textMuted }} size={12}/>
            <select value={profileId} onChange={e => switchProfile(e.target.value)} style={{ background: "transparent", border: "none", color: t.textSoft, fontSize: "0.72rem", outline: "none", fontFamily: "inherit", maxWidth: 180 }}>
              {profiles.map(p => (
                <option key={p.id} value={p.id}>
                  {p.name}{p.active ? " ● editing" : ""}{p.id === prodId ? " ★ live base" : ""}{p.id === festId ? " ✦ live overlay" : ""}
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
              sysTxt={previewSys}
              augTxt={previewAug}
              grtTxt={previewGrt}
              profileName={previewName}
              profileId={previewProfileId}
            />
          </div>
        )}
      </div>
    </div>
  );
}
