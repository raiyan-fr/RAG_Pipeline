// src/pages/SettingsPage.jsx
// Admin settings: identity display (logged-in user + auth mode), theme toggle,
// archive retention config, Firebase Remote Config sync trigger, and API key management.
// Team management section is skeleton — visible but not fully wired in current version.
import { useState, useEffect } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { Btn, Badge, Toggle, Toast } from "../components/primitives.jsx";
import { useAuth, ROLES } from "../App.jsx";
import { api, auth } from "../lib/api.js";

export default function SettingsPage() {
  const t = useTheme();
  const { user, themeMode, setThemeMode } = useAuth();
  const [toast, setToast] = useState(null);
  const [retention, setRetention] = useState(90);
  const [rc, setRc] = useState(null);
  const [archives, setArchives] = useState([]);
  const [keys, setKeys] = useState([]);
  const [teamUsers, setTeamUsers] = useState([]);
  const [newKey, setNewKey] = useState(null);
  const [newKeyName, setNewKeyName] = useState("");
  const [inviteOpen, setInviteOpen] = useState(false);
  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteName, setInviteName] = useState("");
  const [invitedTemp, setInvitedTemp] = useState(null);
  const [chatModels, setChatModels] = useState([]);
  const [chatSel, setChatSel] = useState({ selection: { model_id: "auto" }, resolved: null });
  const [auxSel, setAuxSel] = useState({ suggestions: "auto", memory: "auto" });
  const [newModel, setNewModel] = useState({ id: "", label: "", openrouter_slug: "", provider: "openrouter", supports_cache: false, reasoning: "low", enabled: true });
  const [profiles, setProfiles] = useState([]);
  const [prodProfile, setProdProfile] = useState({ profile_id: null });
  const [festProfile, setFestProfile] = useState({ profile_id: null });
  const [chatSettings, setChatSettings] = useState({
    test: { rag_enabled: true, show_verse_numbers: true, return_chat_enabled: true },
    live: { rag_enabled: true, show_verse_numbers: true, return_chat_enabled: false },
  });

  async function loadAll() {
    try {
      const s = await api.getSettings();
      setRetention(s.archive_retention_days || 90);
    } catch {}
    try { const r = await api.rcRead(); setRc(r); } catch {}
    try { const a = await api.listArchives(); setArchives(a.archives || []); } catch {}
    try { const k = await api.listKeys(); setKeys(k.keys || []); } catch {}
    try { const m = await api.listChatModels(); setChatModels(m.models || []); } catch {}
    try { const c = await api.getChatModel(); setChatSel(c); } catch {}
    for (const slot of ["suggestions", "memory"]) {
      try {
        const c = await api.getChatModel(slot);
        setAuxSel(prev => ({ ...prev, [slot]: c.selection?.model_id || "auto" }));
      } catch {}
    }
    try { const pl = await api.listProfiles(); setProfiles(pl.profiles || []); } catch {}
    try { const pp = await api.productionProfile(); setProdProfile(pp); } catch {}
    try { const fp = await api.festivalProfile(); setFestProfile(fp); } catch {}
    try { const cs = await api.getChatSettings(); setChatSettings({ test: cs.test, live: cs.live }); } catch {}
    if (user.role !== ROLES.DEVELOPER) {
      try { const u = await api.listUsers(); setTeamUsers(u.users || []); } catch {}
    }
  }
  useEffect(() => { loadAll(); }, []);  // eslint-disable-line

  async function saveRetention() {
    try {
      await api.updateSettings({ archive_retention_days: retention });
      setToast({ message: "Saved", type: "success" });
    } catch (err) { setToast({ message: err.message, type: "error" }); }
  }

  async function rcSync() {
    try {
      const r = await api.rcForceSync();
      setToast({ message: `RC sync complete: ${r.gods_changed ? "gods updated" : "no gods change"}, ${r.books_changed ? "books updated" : "no books change"}`, type: "success" });
      const fresh = await api.rcRead(); setRc(fresh);
    } catch (err) { setToast({ message: err.message, type: "error" }); }
  }

  async function createApiKey() {
    if (!newKeyName.trim()) { setToast({ message: "Name required", type: "error" }); return; }
    try {
      const r = await api.createKey(newKeyName.trim());
      setNewKey(r.raw_key);
      setNewKeyName("");
      const k = await api.listKeys(); setKeys(k.keys || []);
    } catch (err) { setToast({ message: err.message, type: "error" }); }
  }

  async function revokeApiKey(preview, name) {
    if (!window.confirm(`Revoke key "${name}"?`)) return;
    try {
      await api.revokeKey(preview);
      const k = await api.listKeys(); setKeys(k.keys || []);
      setToast({ message: "Revoked", type: "success" });
    } catch (err) { setToast({ message: err.message, type: "error" }); }
  }

  async function reactivateApiKey(preview) {
    try {
      await api.reactivateKey(preview);
      const k = await api.listKeys(); setKeys(k.keys || []);
      setToast({ message: "Reactivated", type: "success" });
    } catch (err) { setToast({ message: err.message, type: "error" }); }
  }

  async function selectChatModel(modelId) {
    try {
      await api.setChatModel(modelId);
      const c = await api.getChatModel(); setChatSel(c);
      setToast({ message: modelId === "auto" ? "Switched to Auto (per-language)" : `Active model: ${modelId}`, type: "success" });
    } catch (err) { setToast({ message: err.message, type: "error" }); }
  }

  async function selectAuxModel(slot, modelId) {
    try {
      await api.setChatModel(modelId, slot);
      setAuxSel(prev => ({ ...prev, [slot]: modelId }));
      setToast({ message: `${slot} model: ${modelId === "auto" ? "default" : modelId}`, type: "success" });
    } catch (err) { setToast({ message: err.message, type: "error" }); }
  }

  async function selectProductionProfile(profileId) {
    try {
      await api.setProductionProfile(profileId);
      const pp = await api.productionProfile(); setProdProfile(pp);
      setToast({ message: `Live base prompt for users: ${profileId}`, type: "success" });
    } catch (err) { setToast({ message: err.message, type: "error" }); }
  }

  async function selectFestivalProfile(profileId) {
    try {
      await api.setFestivalProfile(profileId);   // "" clears the overlay
      const fp = await api.festivalProfile(); setFestProfile(fp);
      setToast({
        message: profileId ? `Live festival overlay: ${profileId}` : "Festival overlay cleared — base only",
        type: "success",
      });
    } catch (err) { setToast({ message: err.message, type: "error" }); }
  }

  async function toggleChatSetting(scope, key, value) {
    const prev = chatSettings;
    // optimistic update so the switch feels instant
    setChatSettings({ ...prev, [scope]: { ...prev[scope], [key]: value } });
    try {
      const res = await api.setChatSettings(scope, { [key]: value });
      setChatSettings({ test: res.test, live: res.live });
      const where = scope === "live" ? "Live app" : "Test panel";
      const what = { rag_enabled: "RAG retrieval", show_verse_numbers: "Verse numbers", return_chat_enabled: "Return chat" }[key] || key;
      setToast({ message: `${where}: ${what} ${value ? "ON" : "OFF"}`, type: "success" });
    } catch (err) {
      setChatSettings(prev);  // revert on failure
      setToast({ message: err.message, type: "error" });
    }
  }

  async function saveChatModel() {
    const m = newModel;
    if (!m.id.trim() || !m.openrouter_slug.trim()) {
      setToast({ message: "Model id and OpenRouter slug are required", type: "error" }); return;
    }
    try {
      await api.upsertChatModel(m.id.trim(), {
        label: m.label.trim() || m.id.trim(),
        openrouter_slug: m.openrouter_slug.trim(),
        provider: m.provider,
        supports_cache: m.supports_cache,
        reasoning: m.reasoning,
        enabled: m.enabled,
      });
      setNewModel({ id: "", label: "", openrouter_slug: "", provider: "openrouter", supports_cache: false, reasoning: "low", enabled: true });
      const list = await api.listChatModels(); setChatModels(list.models || []);
      setToast({ message: "Model saved", type: "success" });
    } catch (err) { setToast({ message: err.message, type: "error" }); }
  }

  async function removeChatModel(id) {
    if (!window.confirm(`Delete model "${id}" from the registry?`)) return;
    try {
      await api.deleteChatModel(id);
      const list = await api.listChatModels(); setChatModels(list.models || []);
      const c = await api.getChatModel(); setChatSel(c);  // selection may have reset to auto
      setToast({ message: "Deleted", type: "success" });
    } catch (err) { setToast({ message: err.message, type: "error" }); }
  }

  async function toggleModelEnabled(m) {
    try {
      await api.upsertChatModel(m.id, {
        label: m.label, openrouter_slug: m.openrouter_slug,
        provider: m.provider || "openrouter",
        supports_cache: m.supports_cache, reasoning: m.reasoning, enabled: !m.enabled,
      });
      const list = await api.listChatModels(); setChatModels(list.models || []);
    } catch (err) { setToast({ message: err.message, type: "error" }); }
  }

  async function submitInvite() {
    if (!inviteEmail.trim() || !inviteName.trim()) {
      setToast({ message: "Email and name required", type: "error" }); return;
    }
    try {
      const r = await api.inviteDev(inviteEmail.trim(), inviteName.trim(), user.clientId);
      setInvitedTemp(r);
      setInviteEmail(""); setInviteName(""); setInviteOpen(false);
      const u = await api.listUsers(); setTeamUsers(u.users || []);
    } catch (err) { setToast({ message: err.message, type: "error" }); }
  }

  async function removeTeamUser(u) {
    if (!window.confirm(`Delete user ${u.email}?`)) return;
    try {
      await api.deleteUser(u.user_id);
      setToast({ message: "Deleted", type: "success" });
      const list = await api.listUsers(); setTeamUsers(list.users || []);
    } catch (err) { setToast({ message: err.message, type: "error" }); }
  }

  const inp = { padding: "8px 12px", background: t.bg, border: `1px solid ${t.border}`, borderRadius: 7, color: t.text, fontSize: "0.82rem", outline: "none", fontFamily: "inherit" };

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", overflow: "hidden" }}>
      {toast && <Toast {...toast} onClose={() => setToast(null)}/>}

      <div style={{ padding: "12px 20px", borderBottom: `1px solid ${t.border}`, background: t.bgAlt, flexShrink: 0 }}>
        <h2 style={{ fontSize: "1.05rem", fontWeight: 700, color: t.text, margin: 0, fontFamily: "'Instrument Serif',Georgia,serif" }}>Settings</h2>
        <p style={{ fontSize: "0.66rem", color: t.textMuted, margin: "2px 0 0" }}>Account, team, appearance, system</p>
      </div>

      <div style={{ flex: 1, overflowY: "auto", padding: 20 }}>

        {/* ACCOUNT — the identity now shows properly, no more "key: unknown" */}
        <Section title="Account">
          <Row label="Name" value={user.name || "—"}/>
          <Row label="Email" value={user.email || <em style={{ color: t.textFaint }}>Not set (using API key auth)</em>}/>
          <Row label="Role" value={<Badge color="accent">{(user.role || "").replace("_", " ")}</Badge>}/>
          {user.apiKey && (
            <Row label="API Key" value={
              <button onClick={() => { navigator.clipboard?.writeText(auth.apiKey()); setToast({ message: "Copied", type: "success" }); }}
                      style={{ background: t.surface2, border: `1px solid ${t.border}`, borderRadius: 6, padding: "4px 8px", cursor: "pointer", display: "flex", alignItems: "center", gap: 4, color: t.textMuted, fontSize: "0.7rem", fontFamily: "inherit" }}>
                <I.Copy/> {user.apiKey}
              </button>
            }/>
          )}
          {user.clientId && <Row label="Client ID" value={<code style={{ color: t.textSoft }}>{user.clientId}</code>}/>}
        </Section>

        {/* APPEARANCE */}
        <Section title="Appearance">
          <Row label="Theme" desc="Dark / Light mode"
               value={<div style={{ display: "flex", alignItems: "center", gap: 7 }}>
                 <I.Sun style={{ color: themeMode === "light" ? t.accent : t.textFaint }} size={14}/>
                 <Toggle on={themeMode === "dark"} onChange={() => setThemeMode(themeMode === "dark" ? "light" : "dark")}/>
                 <I.Moon style={{ color: themeMode === "dark" ? t.accent : t.textFaint }} size={14}/>
               </div>}/>
        </Section>

        {/* TEAM — visible to super_admin and client_admin */}
        {user.role !== ROLES.DEVELOPER && (
          <Section title="Team" action={<Btn size="xs" variant="primary" onClick={() => setInviteOpen(!inviteOpen)}><I.Plus size={11}/> Invite Developer</Btn>}>
            {inviteOpen && (
              <div style={{ padding: "12px 16px", background: t.bg, borderTop: `1px solid ${t.border}`, borderBottom: `1px solid ${t.border}` }}>
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                  <input placeholder="Email" value={inviteEmail} onChange={e => setInviteEmail(e.target.value)} style={{ ...inp, flex: 1, minWidth: 180 }}/>
                  <input placeholder="Name" value={inviteName} onChange={e => setInviteName(e.target.value)} style={{ ...inp, flex: 1, minWidth: 140 }}/>
                  <Btn variant="primary" onClick={submitInvite}>Send</Btn>
                </div>
                <p style={{ fontSize: "0.64rem", color: t.textFaint, marginTop: 6 }}>
                  Email delivery is skeleton-only for now. You'll get a temp password to share out-of-band.
                </p>
              </div>
            )}
            {invitedTemp && (
              <div style={{ padding: "12px 16px", background: "rgba(61,189,111,0.08)", borderBottom: `1px solid ${t.border}` }}>
                <div style={{ fontSize: "0.78rem", color: t.success, fontWeight: 600, marginBottom: 4 }}>✓ Invited {invitedTemp.email}</div>
                <div style={{ fontSize: "0.72rem", color: t.textSoft, fontFamily: "'DM Mono',monospace" }}>
                  Temp password: <code style={{ background: t.bg, padding: "2px 6px", borderRadius: 4 }}>{invitedTemp.temp_password}</code>
                </div>
                <button onClick={() => { navigator.clipboard?.writeText(invitedTemp.temp_password); setToast({ message: "Copied", type: "success" }); }}
                        style={{ marginTop: 6, background: t.surface2, border: `1px solid ${t.border}`, borderRadius: 6, padding: "4px 8px", cursor: "pointer", fontSize: "0.7rem", color: t.textMuted, fontFamily: "inherit" }}>
                  Copy password
                </button>
                <button onClick={() => setInvitedTemp(null)} style={{ marginLeft: 8, background: "transparent", border: "none", color: t.textFaint, cursor: "pointer", fontSize: "0.7rem" }}>Dismiss</button>
              </div>
            )}
            {teamUsers.length === 0 ? (
              <div style={{ padding: "12px 16px", fontSize: "0.74rem", color: t.textMuted }}>
                No team members yet. Click "Invite Developer" to add one.
              </div>
            ) : teamUsers.map(u => (
              <div key={u.user_id} style={{ display: "grid", gridTemplateColumns: "1fr 2fr 100px 60px", padding: "10px 16px", borderBottom: `1px solid ${t.border}`, alignItems: "center", fontSize: "0.78rem" }}>
                <span style={{ color: t.text }}>{u.name}</span>
                <span style={{ color: t.textSoft }}>{u.email}</span>
                <Badge color={u.role === "super_admin" ? "accent" : u.role === "client_admin" ? "accent2" : "muted"}>{u.role.replace("_", " ")}</Badge>
                <Btn size="xs" variant="danger" onClick={() => removeTeamUser(u)}><I.Trash size={10}/></Btn>
              </div>
            ))}
          </Section>
        )}

        {/* API KEYS — super_admin only */}
        {user.role === ROLES.SUPER_ADMIN && (
          <Section title="API Keys" action={
            <div style={{ display: "flex", gap: 6 }}>
              <input placeholder="Key name..." value={newKeyName} onChange={e => setNewKeyName(e.target.value)} style={{ ...inp, padding: "5px 10px", fontSize: "0.74rem" }}/>
              <Btn size="xs" variant="primary" onClick={createApiKey}><I.Plus size={11}/> Generate</Btn>
            </div>
          }>
            {newKey && (
              <div style={{ padding: "12px 16px", background: "rgba(61,189,111,0.08)", borderBottom: `1px solid ${t.border}` }}>
                <div style={{ fontSize: "0.74rem", color: t.success, fontWeight: 600, marginBottom: 4 }}>✓ Key created — copy it now, it won't be shown again</div>
                <div style={{ padding: 8, background: t.bg, border: `1px solid ${t.border}`, borderRadius: 6, fontFamily: "'DM Mono',monospace", fontSize: "0.74rem", color: t.textSoft, wordBreak: "break-all" }}>{newKey}</div>
                <div style={{ display: "flex", gap: 8, marginTop: 6 }}>
                  <Btn size="xs" onClick={() => { navigator.clipboard?.writeText(newKey); setToast({ message: "Copied", type: "success" }); }}><I.Copy size={11}/> Copy</Btn>
                  <Btn size="xs" onClick={() => setNewKey(null)}>Dismiss</Btn>
                </div>
              </div>
            )}
            {keys.length === 0 ? (
              <div style={{ padding: "12px 16px", fontSize: "0.74rem", color: t.textMuted }}>No API keys yet.</div>
            ) : keys.map(k => (
              <div key={k.key_hash_preview} style={{ display: "grid", gridTemplateColumns: "1.5fr 1fr 1fr 100px 80px", padding: "10px 16px", borderBottom: `1px solid ${t.border}`, alignItems: "center", fontSize: "0.76rem" }}>
                <span style={{ color: t.text }}>{k.name}</span>
                <span style={{ color: t.textFaint, fontFamily: "'DM Mono',monospace", fontSize: "0.7rem" }}>{k.key_hash_preview}...</span>
                <span style={{ color: t.textMuted, fontSize: "0.7rem" }}>{k.created_at ? new Date(k.created_at).toLocaleDateString() : "—"}</span>
                <Badge color={k.active ? "success" : k.revoked_at ? "error" : "muted"}>
                  {k.active ? "active" : k.revoked_at ? "revoked" : "inactive"}
                </Badge>
                {k.active ? (
                  <Btn size="xs" variant="danger" onClick={() => revokeApiKey(k.key_hash_preview, k.name)}>Revoke</Btn>
                ) : (
                  <Btn size="xs" onClick={() => reactivateApiKey(k.key_hash_preview)}>Reactivate</Btn>
                )}
              </div>
            ))}
          </Section>
        )}

        {/* PRODUCTION PROMPT — super_admin only. Affects LIVE users. This is the
            ONLY control that changes which prompt users get. Editing/toggling
            profiles in the LLM Prompts editor does NOT affect live users. */}
        {user.role === ROLES.SUPER_ADMIN && (
          <Section title="Production Prompt — affects live users" action={
            <Badge color={prodProfile.profile_id ? "error" : "muted"}>
              {prodProfile.profile_id ? `base: ${prodProfile.profile_id}` : "—"}{festProfile.profile_id ? ` + ${festProfile.profile_id}` : ""}
            </Badge>
          }>
            <div style={{ padding: "8px 16px", fontSize: "0.64rem", color: t.textFaint, borderBottom: `1px solid ${t.border}`, background: "rgba(220,80,80,0.06)" }}>
              ⚠️ Real users get the <strong>live base</strong> below, with the optional <strong>live festival</strong> layered on top of it. These two selectors are the ONLY things that change what users get — toggling/editing profiles in the <strong>LLM Prompts</strong> editor is for testing only and never reaches users. Test a festival in the panel first, then set it live here. Base defaults to <code>v4</code>; festival defaults to none.
            </div>
            <Row label="Live base prompt"
                 desc="The base config profile sent to the LLM on every user query."
                 value={
                   <select value={prodProfile.profile_id || "v4"}
                           onChange={e => selectProductionProfile(e.target.value)}
                           style={{ ...inp, padding: "6px 10px", fontSize: "0.78rem", minWidth: 240 }}>
                     {profiles.filter(p => p.type !== "festival").map(p => (
                       <option key={p.id} value={p.id}>{p.name} ({p.id})</option>
                     ))}
                   </select>
                 }/>
            <Row label="Live festival overlay"
                 desc="Optional. The chosen festival's prompt is appended on top of the base. Pick None for base-only."
                 value={
                   <select value={festProfile.profile_id || ""}
                           onChange={e => selectFestivalProfile(e.target.value)}
                           style={{ ...inp, padding: "6px 10px", fontSize: "0.78rem", minWidth: 240 }}>
                     <option value="">None (base only)</option>
                     {profiles.filter(p => p.type === "festival").map(p => (
                       <option key={p.id} value={p.id}>{p.name} ({p.id})</option>
                     ))}
                   </select>
                 }/>
            {prodProfile.updated_at && (
              <Row label="Base last changed"
                   desc="When the live base prompt was last switched"
                   value={<span style={{ color: t.textMuted, fontSize: "0.74rem" }}>
                     {new Date(prodProfile.updated_at).toLocaleString()}{prodProfile.updated_by ? ` · ${prodProfile.updated_by}` : ""}
                   </span>}/>
            )}
            {festProfile.updated_at && (
              <Row label="Festival last changed"
                   desc="When the live festival overlay was last switched"
                   value={<span style={{ color: t.textMuted, fontSize: "0.74rem" }}>
                     {new Date(festProfile.updated_at).toLocaleString()}{festProfile.updated_by ? ` · ${festProfile.updated_by}` : ""}
                   </span>}/>
            )}
          </Section>
        )}

        {/* PRODUCTION CHAT MODEL — super_admin only. Affects LIVE users. The test
            toggle for trying models lives in the prompt page preview chat. */}
        {user.role === ROLES.SUPER_ADMIN && (
          <Section title="Production Chat Model — affects live users" action={
            <Badge color={chatSel.selection?.model_id === "auto" ? "muted" : "error"}>
              {chatSel.selection?.model_id === "auto" ? "auto" : "live override"}
            </Badge>
          }>
            <div style={{ padding: "8px 16px", fontSize: "0.64rem", color: t.textFaint, borderBottom: `1px solid ${t.border}`, background: "rgba(220,80,80,0.06)" }}>
              ⚠️ This changes the model real app users get. To just try a model without affecting users, use the <strong>Test model</strong> dropdown in the prompt page preview chat.
            </div>
            <Row label="Active model"
                 desc="Forces one model for ALL live chats. 'Auto' keeps per-language routing (Gemini + GLM)."
                 value={
                   <select value={chatSel.selection?.model_id || "auto"}
                           onChange={e => selectChatModel(e.target.value)}
                           style={{ ...inp, padding: "6px 10px", fontSize: "0.78rem", minWidth: 240 }}>
                     <option value="auto">Auto (per-language)</option>
                     {chatModels.filter(m => m.enabled).map(m => (
                       <option key={m.id} value={m.id}>{m.label} — {m.openrouter_slug}</option>
                     ))}
                   </select>
                 }/>
            {chatSel.resolved && (
              <Row label="Resolving to"
                   desc="The OpenRouter slug currently serving every reply"
                   value={<div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                     <code style={{ color: t.accent, fontSize: "0.74rem" }}>{chatSel.resolved.slug}</code>
                     {chatSel.resolved.supports_cache && <Badge color="success">cache</Badge>}
                   </div>}/>
            )}

            {[
              ["suggestions", "Suggestion chips model", "The 2 follow-up chips under each reply. Pick a fast non-thinking 'lite' model. Default = config (vertex flash-lite)."],
              ["memory", "Memory summariser model", "Rewrites what each god remembers about a devotee (background). Default = the suggestions default."],
            ].map(([slot, label, desc]) => (
              <Row key={slot} label={label} desc={desc}
                   value={
                     <select value={auxSel[slot]}
                             onChange={e => selectAuxModel(slot, e.target.value)}
                             style={{ ...inp, padding: "6px 10px", fontSize: "0.78rem", minWidth: 240 }}>
                       <option value="auto">Default (from code config)</option>
                       {chatModels.filter(m => m.enabled).map(m => (
                         <option key={m.id} value={m.id}>{m.label} — {m.openrouter_slug}</option>
                       ))}
                     </select>
                   }/>
            ))}

            {/* Registry */}
            {chatModels.length === 0 ? (
              <div style={{ padding: "12px 16px", fontSize: "0.74rem", color: t.textMuted }}>
                No models in the registry yet. Add one below (e.g. <code>openai/gpt-4o</code>, <code>anthropic/claude-sonnet-4</code>).
              </div>
            ) : chatModels.map(m => (
              <div key={m.id} style={{ display: "grid", gridTemplateColumns: "1.2fr 1.6fr 74px 70px 60px 70px 40px", padding: "10px 16px", borderBottom: `1px solid ${t.border}`, alignItems: "center", fontSize: "0.76rem", gap: 6 }}>
                <span style={{ color: t.text }}>{m.label}</span>
                <span style={{ color: t.textSoft, fontFamily: "'DM Mono',monospace", fontSize: "0.7rem", wordBreak: "break-all" }}>{m.openrouter_slug}</span>
                <Badge color={(m.provider || "openrouter") === "vertex" ? "success" : "muted"}>{(m.provider || "openrouter") === "vertex" ? "vertex" : "openrouter"}</Badge>
                <Badge color="muted">{m.reasoning}</Badge>
                <Badge color={m.supports_cache ? "success" : "muted"}>{m.supports_cache ? "cache" : "—"}</Badge>
                <Toggle on={m.enabled} onChange={() => toggleModelEnabled(m)}/>
                <Btn size="xs" variant="danger" onClick={() => removeChatModel(m.id)}><I.Trash size={10}/></Btn>
              </div>
            ))}

            {/* Add model */}
            <div style={{ padding: "12px 16px", background: t.bg, borderTop: `1px solid ${t.border}` }}>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                <input placeholder="id (e.g. gpt4o)" value={newModel.id} onChange={e => setNewModel({ ...newModel, id: e.target.value })} style={{ ...inp, width: 120 }}/>
                <input placeholder="Label (e.g. GPT-4o)" value={newModel.label} onChange={e => setNewModel({ ...newModel, label: e.target.value })} style={{ ...inp, width: 140 }}/>
                <input placeholder="slug (e.g. openai/gpt-4o or google/gemini-2.5-flash)" value={newModel.openrouter_slug} onChange={e => setNewModel({ ...newModel, openrouter_slug: e.target.value })} style={{ ...inp, flex: 1, minWidth: 200 }}/>
                <select value={newModel.provider} onChange={e => setNewModel({ ...newModel, provider: e.target.value })} style={{ ...inp, padding: "8px 10px" }}>
                  <option value="openrouter">OpenRouter</option>
                  <option value="vertex">Vertex (Google)</option>
                </select>
                <select value={newModel.reasoning} onChange={e => setNewModel({ ...newModel, reasoning: e.target.value })} style={{ ...inp, padding: "8px 10px" }}>
                  <option value="low">low</option>
                  <option value="medium">medium</option>
                  <option value="high">high</option>
                </select>
                <label style={{ display: "flex", alignItems: "center", gap: 5, fontSize: "0.74rem", color: t.textMuted }}>
                  <input type="checkbox" checked={newModel.supports_cache} onChange={e => setNewModel({ ...newModel, supports_cache: e.target.checked })}/>
                  cache
                </label>
                <Btn variant="primary" onClick={saveChatModel}><I.Plus size={11}/> Add</Btn>
              </div>
              <p style={{ fontSize: "0.64rem", color: t.textFaint, marginTop: 6 }}>
                <strong>Provider:</strong> pick <strong>Vertex (Google)</strong> to run a Gemini model natively on Vertex AI for lower latency (the <code>google/</code> prefix is stripped automatically; chat uses the <strong>global</strong> Vertex endpoint, which is the only one serving Gemini 3 preview models). All other models use <strong>OpenRouter</strong>. Reasoning <strong>low</strong> is the floor for live chat (no-thinking mode was removed — it hurt reply quality); each level above adds hidden reasoning tokens the user waits for.<br/>
                Enable <strong>cache</strong> only for Anthropic / Qwen models on OpenRouter (they need an explicit breakpoint). OpenAI, Gemini, DeepSeek, Grok, Groq &amp; Moonshot cache automatically. (Vertex caches implicitly — the flag is ignored there.)
              </p>
            </div>
          </Section>
        )}

        {/* RAG & CHAT BEHAVIOUR — super_admin only. Two independent scopes:
            "test" drives this admin RAG panel preview, "live" drives the real
            app chat. Tune in test, then flip live. */}
        {user.role === ROLES.SUPER_ADMIN && (
          <Section title="RAG & Chat Behaviour" action={
            <Badge color={chatSettings.live.rag_enabled ? "success" : "muted"}>
              live RAG {chatSettings.live.rag_enabled ? "on" : "off"}
            </Badge>
          }>
            <div style={{ padding: "8px 16px", fontSize: "0.64rem", color: t.textFaint, borderBottom: `1px solid ${t.border}`, background: "rgba(220,80,80,0.06)" }}>
              ⚠️ <strong>Test panel</strong> controls the RAG preview chat here; <strong>Live app</strong> controls real users. Tune in Test, then flip Live. <strong>Retrieval OFF</strong> = pure LLM (no scripture grounding). <strong>Verse numbers OFF</strong> = quoted verses show without the chapter.verse number.
            </div>
            {["test", "live"].map(scope => (
              <div key={scope}>
                <div style={{ padding: "9px 16px 3px", fontSize: "0.62rem", textTransform: "uppercase", letterSpacing: "0.07em", fontWeight: 700, color: scope === "live" ? t.accent : t.textMuted, borderTop: scope === "live" ? `1px solid ${t.border}` : "none" }}>
                  {scope === "live" ? "Live app — affects real users" : "Test panel — this preview only"}
                </div>
                <Row label="Retrieval (RAG)"
                     desc={scope === "live"
                       ? "Ground real chat in ingested scripture. Off = pure LLM, no corpus."
                       : "Ground this panel's preview chat in ingested scripture."}
                     value={<Toggle on={!!chatSettings[scope].rag_enabled}
                                    onChange={() => toggleChatSetting(scope, "rag_enabled", !chatSettings[scope].rag_enabled)}/>}/>
                <Row label="Verse numbers"
                     desc="Show chapter.verse on quoted verses (e.g. Bhagavad Gita 2.47)."
                     value={<Toggle on={!!chatSettings[scope].show_verse_numbers}
                                    onChange={() => toggleChatSetting(scope, "show_verse_numbers", !chatSettings[scope].show_verse_numbers)}/>}/>
                <Row label="Return chat"
                     desc={scope === "live"
                       ? "Someone who comes back gets a god who remembers them, on whichever prompt is live. Off = today's chat."
                       : "Try the return chat in this panel's preview, on any prompt from V23 up."}
                     value={<Toggle on={!!chatSettings[scope].return_chat_enabled}
                                    onChange={() => toggleChatSetting(scope, "return_chat_enabled", !chatSettings[scope].return_chat_enabled)}/>}/>
              </div>
            ))}
          </Section>
        )}

        {/* SYSTEM — super_admin only */}
        {user.role === ROLES.SUPER_ADMIN && (
          <>
            <Section title="System">
              <Row label="Archive retention"
                   desc="Days to keep backed-up chunks before auto-purge"
                   value={<div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                     <input type="number" min={1} max={3650} value={retention} onChange={e => setRetention(+e.target.value)} style={{ ...inp, width: 80, padding: "5px 8px", fontSize: "0.76rem" }}/>
                     <Btn size="xs" variant="primary" onClick={saveRetention}>Save</Btn>
                   </div>}/>
              <Row label="Remote Config"
                   desc="Sync gods + books from Firestore → Firebase Remote Config"
                   value={<Btn size="xs" onClick={rcSync}>Sync Now</Btn>}/>
            </Section>

            {rc && (
              <Section title="Remote Config Snapshot">
                <div style={{ padding: "10px 16px", fontSize: "0.72rem", fontFamily: "'DM Mono',monospace", color: t.textSoft, maxHeight: 200, overflow: "auto" }}>
                  <div><strong style={{ color: t.accent }}>gods:</strong> {Array.isArray(rc.gods) ? rc.gods.map(g => typeof g === "string" ? g : g.id || g.name).join(", ") : "—"}</div>
                  <div style={{ marginTop: 8 }}><strong style={{ color: t.accent }}>god_books:</strong></div>
                  <pre style={{ background: t.bg, padding: 8, borderRadius: 6, margin: "4px 0", overflow: "auto", fontSize: "0.66rem", color: t.textMuted }}>
{JSON.stringify(rc.god_books, null, 2)}
                  </pre>
                </div>
              </Section>
            )}

            {archives.length > 0 && (
              <Section title="Recent Archives">
                {archives.slice(0, 5).map(a => (
                  <div key={a.archive_batch_id} style={{ display: "grid", gridTemplateColumns: "1.5fr 1fr 1fr 80px 80px", padding: "9px 16px", borderBottom: `1px solid ${t.border}`, alignItems: "center", fontSize: "0.74rem" }}>
                    <span style={{ color: t.text, fontFamily: "'DM Mono',monospace", fontSize: "0.7rem" }}>{a.doc_id}</span>
                    <span style={{ color: t.textSoft }}>{a.language}</span>
                    <span style={{ color: t.textMuted }}>{new Date(a.archived_at).toLocaleString()}</span>
                    <span style={{ color: t.accent, fontFamily: "'DM Mono',monospace", fontWeight: 600 }}>{a.chunk_count}</span>
                    <Btn size="xs" onClick={async () => {
                      if (!window.confirm("Restore this archive? Current chunks for this book+language will be replaced.")) return;
                      try {
                        await api.rollback(a.archive_batch_id);
                        setToast({ message: "Rolled back", type: "success" });
                        const fresh = await api.listArchives(); setArchives(fresh.archives || []);
                      } catch (err) { setToast({ message: err.message, type: "error" }); }
                    }}>Rollback</Btn>
                  </div>
                ))}
              </Section>
            )}
          </>
        )}

      </div>
    </div>
  );
}

function Section({ title, children, action }) {
  const t = useTheme();
  return (
    <div style={{ marginBottom: 22 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
        <h3 style={{ fontSize: "0.7rem", color: t.textMuted, textTransform: "uppercase", letterSpacing: "0.08em", fontWeight: 600, margin: 0 }}>{title}</h3>
        {action}
      </div>
      <div style={{ background: t.surface, border: `1px solid ${t.border}`, borderRadius: 10, overflow: "hidden" }}>
        {children}
      </div>
    </div>
  );
}

function Row({ label, desc, value }) {
  const t = useTheme();
  return (
    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "13px 16px", borderBottom: `1px solid ${t.border}` }}>
      <div>
        <div style={{ fontSize: "0.82rem", color: t.text, fontWeight: 500 }}>{label}</div>
        {desc && <div style={{ fontSize: "0.7rem", color: t.textMuted, marginTop: 2 }}>{typeof desc === "string" ? desc : desc}</div>}
      </div>
      <div>{value}</div>
    </div>
  );
}
