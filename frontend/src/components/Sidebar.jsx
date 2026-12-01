// src/components/Sidebar.jsx
// Collapsible left navigation for the RAG Admin Panel.
// Nav items are role-filtered: SUPER_ADMIN sees all pages; CLIENT_ADMIN sees
// only Scriptures and Configs; DEVELOPER (outside partner, R-C83) sees only
// LLM Prompts, Config Profiles (new drafts) + Deity Personas (read). Shows the logged-in user chip and logout button.
// Theme toggle (dark/light) lives here so it's always accessible.
import { useState } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { useAuth, ROLES } from "../App.jsx";

export default function Sidebar({ page, setPage, collapsed, setCollapsed, user, onLogout }) {
  const t = useTheme();
  const { themeMode, setThemeMode } = useAuth();
  // Folded menu opens over the page while hovered, without moving the page.
  const [peek, setPeek] = useState(false);
  const narrow = collapsed && !peek;
  const nav = [
    { id: "prompts",   label: "LLM Prompts",    icon: I.Prompt, roles: [ROLES.SUPER_ADMIN, ROLES.CLIENT_ADMIN, ROLES.DEVELOPER] },
    { id: "books",     label: "Scriptures",     icon: I.Book,   roles: [ROLES.SUPER_ADMIN, ROLES.CLIENT_ADMIN] },
    { id: "analytics", label: "Analytics",      icon: I.Chart,  roles: [ROLES.SUPER_ADMIN, ROLES.CLIENT_ADMIN] },
    { id: "configs",   label: "Config Profiles", icon: I.Layers, roles: [ROLES.SUPER_ADMIN, ROLES.CLIENT_ADMIN, ROLES.DEVELOPER] },
    { id: "voice",     label: "Voice Profiles",  icon: I.Voice,  roles: [ROLES.SUPER_ADMIN, ROLES.CLIENT_ADMIN] },
    { id: "deity-map", label: "Deity Mappings",  icon: I.Link,   roles: [ROLES.SUPER_ADMIN, ROLES.CLIENT_ADMIN] },
    { id: "deity-persona", label: "Deity Personas", icon: I.Prompt, roles: [ROLES.SUPER_ADMIN, ROLES.CLIENT_ADMIN, ROLES.DEVELOPER] },
    { id: "notifications", label: "Notifications", icon: I.Send, roles: [ROLES.SUPER_ADMIN] },
    { id: "user-credits", label: "User Credits",  icon: I.Users, roles: [ROLES.SUPER_ADMIN] },
    { id: "clients",   label: "API Clients",    icon: I.Key,    roles: [ROLES.SUPER_ADMIN] },
    { id: "feedback",    label: "Feedback",        icon: I.Prompt, roles: [ROLES.SUPER_ADMIN] },
    { id: "hindi-words", label: "Language Words", icon: I.Tag,    roles: [ROLES.SUPER_ADMIN, ROLES.CLIENT_ADMIN] },
    { id: "settings",    label: "Settings",        icon: I.Gear,   roles: [ROLES.SUPER_ADMIN, ROLES.CLIENT_ADMIN] },
  ].filter(n => n.roles.includes(user.role));

  return (
    <div style={{ position: "relative", width: collapsed ? 56 : 224, flexShrink: 0, transition: "width 0.2s ease" }}>
    <aside onMouseEnter={() => collapsed && setPeek(true)} onMouseLeave={() => setPeek(false)} style={{
      position: "absolute", top: 0, bottom: 0, left: 0, zIndex: 50,
      width: narrow ? 56 : 224,
      background: t.bgAlt, borderRight: `1px solid ${t.border}`,
      boxShadow: collapsed && peek ? "6px 0 18px rgba(0,0,0,0.35)" : "none",
      display: "flex", flexDirection: "column",
      transition: "width 0.2s ease",
      overflow: "hidden",
    }}>
      <div onClick={() => { setCollapsed(!collapsed); setPeek(false); }} title={collapsed ? "Keep the menu open" : "Fold the menu"} style={{
        padding: narrow ? "16px 0" : "16px 16px",
        borderBottom: `1px solid ${t.border}`,
        display: "flex", alignItems: "center", gap: 10,
        cursor: "pointer", justifyContent: narrow ? "center" : "flex-start",
      }}>
        <I.Shield style={{ color: t.accent, flexShrink: 0 }} size={24}/>
        {!narrow && (
          <div>
            <div style={{ color: t.accent, fontWeight: 700, fontSize: "0.92rem", fontFamily: "'Instrument Serif',Georgia,serif" }}>HareHareAI</div>
            <div style={{ fontSize: "0.58rem", color: t.textFaint, textTransform: "uppercase", letterSpacing: "0.1em" }}>Admin Console</div>
          </div>
        )}
        {!narrow && <span style={{ marginLeft: "auto", color: t.textFaint, fontSize: "0.8rem" }}>{collapsed ? "»" : "«"}</span>}
      </div>

      <nav style={{ flex: 1, padding: "10px 6px", display: "flex", flexDirection: "column", gap: 1 }}>
        {nav.map(item => {
          const active = page === item.id;
          return (
            <button key={item.id} onClick={() => { setPage(item.id); setPeek(false); }} title={narrow ? item.label : undefined} style={{
              display: "flex", alignItems: "center", gap: 9,
              padding: narrow ? "10px 0" : "9px 12px",
              justifyContent: narrow ? "center" : "flex-start",
              background: active ? t.accentMuted : "transparent",
              border: `1px solid ${active ? "rgba(212,168,67,0.15)" : "transparent"}`,
              borderRadius: 7, cursor: "pointer", fontFamily: "inherit",
              color: active ? t.accent : t.textMuted,
              fontSize: "0.8rem", fontWeight: active ? 600 : 400,
              transition: "all 0.12s",
            }}>
              <item.icon style={{ flexShrink: 0 }}/>
              {!narrow && <span>{item.label}</span>}
            </button>
          );
        })}
      </nav>

      {!narrow && (
        <div style={{ padding: "10px 10px", borderTop: `1px solid ${t.border}`, display: "flex", flexDirection: "column", gap: 6 }}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "0 4px" }}>
            <button onClick={() => setThemeMode(themeMode === "dark" ? "light" : "dark")} style={{
              background: t.surface2, border: `1px solid ${t.border}`,
              borderRadius: 6, padding: "5px 8px", cursor: "pointer",
              display: "flex", alignItems: "center", gap: 5,
              color: t.textMuted, fontSize: "0.7rem", fontFamily: "inherit",
            }}>
              {themeMode === "dark" ? <I.Sun size={13}/> : <I.Moon size={13}/>}
              {themeMode === "dark" ? "Light" : "Dark"}
            </button>
            <button onClick={onLogout} style={{
              background: "transparent", border: `1px solid ${t.border}`,
              borderRadius: 6, padding: "5px 8px", cursor: "pointer",
              display: "flex", alignItems: "center", gap: 5,
              color: t.textMuted, fontSize: "0.7rem", fontFamily: "inherit",
            }}>
              <I.LogOut size={13}/>Sign out
            </button>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "6px 6px" }}>
            <div style={{
              width: 26, height: 26, borderRadius: "50%",
              background: t.accentMuted, display: "flex",
              alignItems: "center", justifyContent: "center",
              fontSize: "0.65rem", color: t.accent, fontWeight: 700,
            }}>{(user.name || "?").charAt(0).toUpperCase()}</div>
            <div style={{ overflow: "hidden" }}>
              <div style={{ fontSize: "0.74rem", color: t.text, fontWeight: 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {user.name || "Admin"}
              </div>
              <div style={{ fontSize: "0.58rem", color: t.textFaint }}>{(user.role || "").replace("_", " ")}</div>
            </div>
          </div>
        </div>
      )}
    </aside>
    </div>
  );
}
