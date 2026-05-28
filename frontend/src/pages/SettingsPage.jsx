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

  async function loadAll() {
    try {
      const s = await api.getSettings();
      setRetention(s.archive_retention_days || 90);
    } catch {}
    try { const r = await api.rcRead(); setRc(r); } catch {}
    try { const a = await api.listArchives(); setArchives(a.archives || []); } catch {}
    try { const k = await api.listKeys(); setKeys(k.keys || []); } catch {}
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
