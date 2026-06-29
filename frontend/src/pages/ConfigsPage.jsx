// src/pages/ConfigsPage.jsx
// RAG profile (config) manager. Lists all saved prompt profiles and lets admins
// create new ones, select them for testing, or delete. The `active` toggle here is
// the EDITOR'S TEST SELECTION only (per-type single-select: one base + one festival
// can be on together, so the LLM Prompts editor can preview the combined base+festival
// output). It does NOT affect real users; the live base + festival overlay are set
// deliberately in Settings → Production Prompt.
import { useState, useEffect } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { Btn, Badge, Toggle, Toast } from "../components/primitives.jsx";
import { api } from "../lib/api.js";

export default function ConfigsPage() {
  const t = useTheme();
  const [profiles, setProfiles] = useState([]);
  const [loading, setLoading] = useState(true);
  const [toast, setToast] = useState(null);
  const [showNew, setShowNew] = useState(false);
  const [newProfile, setNewProfile] = useState({
    id: "", name: "", type: "festival", users: "all", description: "",
  });

  async function refresh() {
    setLoading(true);
    try {
      const r = await api.listProfiles();
      setProfiles(r.profiles || []);
    } catch (err) {
      setToast({ message: err.message, type: "error" });
    } finally { setLoading(false); }
  }

  useEffect(() => { refresh(); }, []);

  async function toggleActive(p, active) {
    try {
      await api.toggleProfile(p.id, active);
      setToast({ message: `${p.name}: ${active ? "on for testing — preview base+festival in the LLM Prompts editor" : "deselected"} (does not affect live users)`, type: "success" });
      refresh();
    } catch (err) {
      setToast({ message: err.message, type: "error" });
    }
  }

  async function deleteProfile(p) {
    if (p.id === "default") { setToast({ message: "Cannot delete the Default profile", type: "error" }); return; }
    if (!window.confirm(`Delete profile "${p.name}"? This is permanent.`)) return;
    try {
      await api.deleteProfile(p.id);
      setToast({ message: "Deleted", type: "success" });
      refresh();
    } catch (err) {
      setToast({ message: err.message, type: "error" });
    }
  }

  async function createProfile() {
    if (!newProfile.id.trim() || !newProfile.name.trim()) {
      setToast({ message: "ID and name required", type: "error" }); return;
    }
    // Seed content by type. A FESTIVAL is layered ON TOP of the live base, so it
    // must contain ONLY the festival-specific additions — copying the full base
    // here would duplicate the entire base prompt once it's appended. Base/
    // subscription profiles stand alone, so seed them from the default.
    try {
      const isFestival = newProfile.type === "festival";
      const def = isFestival ? null : await api.getProfile("default").catch(() => null);
      const payload = {
        name: newProfile.name.trim(),
        type: newProfile.type,
        users: newProfile.users,
        description: newProfile.description.trim(),
        active: false,
        system_prompt: isFestival
          ? `# ${newProfile.name.trim() || "Festival"} overlay\n# Festival-only additions appended on top of the live base prompt.\n# Write only what changes for this festival (tone, greetings, themes) — do NOT repeat the base.\n`
          : (def?.system_prompt || ""),
        augmented_query_template: isFestival ? "" : (def?.augmented_query_template || ""),
        greeting_template: isFestival ? "" : (def?.greeting_template || ""),
      };
      await api.upsertProfile(newProfile.id.trim().toLowerCase(), payload);
      setToast({ message: `Created "${newProfile.name}". Edit it in the LLM Prompts page.`, type: "success" });
      setShowNew(false);
      setNewProfile({ id: "", name: "", type: "festival", users: "all", description: "" });
      refresh();
    } catch (err) {
      setToast({ message: err.message, type: "error" });
    }
  }

  const inp = { width: "100%", padding: "9px 12px", background: t.bg, border: `1px solid ${t.border}`, borderRadius: 7, color: t.text, fontSize: "0.82rem", outline: "none", fontFamily: "inherit" };

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", overflow: "hidden" }}>
      {toast && <Toast {...toast} onClose={() => setToast(null)}/>}

      <div style={{ padding: "12px 20px", borderBottom: `1px solid ${t.border}`, background: t.bgAlt, flexShrink: 0, display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <div>
          <h2 style={{ fontSize: "1.05rem", fontWeight: 700, color: t.text, margin: 0, fontFamily: "'Instrument Serif',Georgia,serif" }}>Config Profiles</h2>
          <p style={{ fontSize: "0.66rem", color: t.textMuted, margin: "2px 0 0" }}>Named prompt bundles — festivals, subscription tiers, A/B tests</p>
        </div>
        <Btn variant="primary" onClick={() => setShowNew(!showNew)}><I.Plus size={14}/> New Profile</Btn>
      </div>

      <div style={{ flex: 1, overflowY: "auto", padding: 20 }}>
        {showNew && (
          <div style={{ background: t.surface, border: `1px solid ${t.border}`, borderRadius: 12, padding: 20, marginBottom: 16 }}>
            <h3 style={{ fontSize: "0.86rem", fontWeight: 600, color: t.text, margin: "0 0 12px" }}>New Config Profile</h3>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12, marginBottom: 12 }}>
              <div>
                <label style={{ fontSize: "0.68rem", color: t.textMuted, fontWeight: 600, display: "block", marginBottom: 5, textTransform: "uppercase", letterSpacing: "0.06em" }}>ID (no spaces)</label>
                <input value={newProfile.id} onChange={e => setNewProfile({ ...newProfile, id: e.target.value })} placeholder="holi" style={inp}/>
              </div>
              <div>
                <label style={{ fontSize: "0.68rem", color: t.textMuted, fontWeight: 600, display: "block", marginBottom: 5, textTransform: "uppercase", letterSpacing: "0.06em" }}>Display Name</label>
                <input value={newProfile.name} onChange={e => setNewProfile({ ...newProfile, name: e.target.value })} placeholder="Holi Festival" style={inp}/>
              </div>
              <div>
                <label style={{ fontSize: "0.68rem", color: t.textMuted, fontWeight: 600, display: "block", marginBottom: 5, textTransform: "uppercase", letterSpacing: "0.06em" }}>Type</label>
                <select value={newProfile.type} onChange={e => setNewProfile({ ...newProfile, type: e.target.value })} style={inp}>
                  <option value="festival">Festival</option>
                  <option value="subscription">Subscription</option>
                  <option value="base">Base</option>
                </select>
              </div>
              <div>
                <label style={{ fontSize: "0.68rem", color: t.textMuted, fontWeight: 600, display: "block", marginBottom: 5, textTransform: "uppercase", letterSpacing: "0.06em" }}>Users</label>
                <select value={newProfile.users} onChange={e => setNewProfile({ ...newProfile, users: e.target.value })} style={inp}>
                  <option value="all">All</option>
                  <option value="premium">Premium only</option>
                  <option value="free">Free only</option>
                </select>
              </div>
            </div>
            <div style={{ marginBottom: 12 }}>
              <label style={{ fontSize: "0.68rem", color: t.textMuted, fontWeight: 600, display: "block", marginBottom: 5, textTransform: "uppercase", letterSpacing: "0.06em" }}>Description</label>
              <input value={newProfile.description} onChange={e => setNewProfile({ ...newProfile, description: e.target.value })} placeholder="Holi-themed prompts emphasizing colors and Radha-Krishna love" style={inp}/>
            </div>
            <div style={{ display: "flex", gap: 8 }}>
              <Btn variant="primary" onClick={createProfile}>Create</Btn>
              <Btn onClick={() => setShowNew(false)}>Cancel</Btn>
            </div>
            <p style={{ fontSize: "0.68rem", color: t.textFaint, marginTop: 10 }}>
              New profiles are inactive by default. Toggling is for <strong>testing</strong> only and is per-type single-select: one <strong>base</strong> + one <strong>festival</strong> can be on together, and the LLM Prompts editor previews them <strong>combined</strong> (two bases / two festivals can't). Nothing here reaches real users — to go live, set the base and (optionally) the festival overlay in Settings → Production Prompt.
            </p>
          </div>
        )}

        {loading ? (
          <div style={{ color: t.textMuted, fontSize: "0.85rem" }}>Loading…</div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(320px, 1fr))", gap: 12 }}>
            {profiles.map(p => (
              <div key={p.id} style={{
                background: t.surface,
                border: `1px solid ${p.active ? "rgba(212,168,67,0.35)" : t.border}`,
                borderRadius: 12, padding: 16, cursor: "pointer",
                boxShadow: p.active ? "0 0 0 1px rgba(212,168,67,0.12)" : "none",
              }}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 8 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 7, flexWrap: "wrap" }}>
                    <span style={{ fontSize: "0.88rem", fontWeight: 600, color: t.text }}>{p.name}</span>
                    <Badge color={p.type === "festival" ? "accent" : p.type === "subscription" ? "accent2" : "muted"}>{p.type}</Badge>
                    {p.active && <Badge color="accent2">editing</Badge>}
                  </div>
                  <Toggle on={p.active} onChange={(v) => toggleActive(p, v)}/>
                </div>
                <p style={{ fontSize: "0.74rem", color: t.textSoft, lineHeight: 1.5, margin: 0, minHeight: 32 }}>
                  {p.description || <em style={{ color: t.textFaint }}>No description</em>}
                </p>
                <div style={{ display: "flex", gap: 6, marginTop: 10, alignItems: "center", justifyContent: "space-between" }}>
                  <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                    <I.Users style={{ color: t.textFaint }} size={12}/>
                    <span style={{ fontSize: "0.68rem", color: t.textMuted }}>{p.users} users</span>
                  </div>
                  <div style={{ display: "flex", gap: 4 }}>
                    {p.id !== "default" && (
                      <Btn size="xs" variant="danger" onClick={() => deleteProfile(p)}><I.Trash size={11}/></Btn>
                    )}
                  </div>
                </div>
                <div style={{ fontSize: "0.62rem", color: t.textFaint, marginTop: 8, fontFamily: "'DM Mono',monospace" }}>
                  id: {p.id}
                </div>
              </div>
            ))}
          </div>
        )}

        <div style={{ marginTop: 16, padding: 12, background: t.surface2, border: `1px dashed ${t.border}`, borderRadius: 10, fontSize: "0.72rem", color: t.textMuted, lineHeight: 1.6 }}>
          <strong style={{ color: t.textSoft }}>This page is for testing, not going live.</strong> Toggles pick what the LLM Prompts editor previews. Real users are unaffected.
          <ol style={{ margin: "6px 0 0 20px", padding: 0 }}>
            <li><strong>Test combined</strong> — toggle one base + one festival on (per-type single-select). The LLM Prompts editor previews them <strong>combined</strong>, exactly as production composes base + festival, so you can finalize the pairing.</li>
            <li><strong>Go live in Settings</strong> — when happy, set the live <strong>base</strong> and (optionally) the live <strong>festival overlay</strong> in Settings → Production Prompt. The overlay's system prompt is appended on top of the base — write only the festival-specific additions.</li>
          </ol>
          This split exists so a base+festival combo can be fully tested before it ever reaches users.
        </div>
      </div>
    </div>
  );
}
