// src/App.jsx
// Root component for the RAG Admin Panel. Provides ThemeContext and AuthContext,
// then renders either LoginScreen (unauthenticated) or the main shell (Sidebar + page).
// Page routing is a simple state machine (activePage string) — no URL router.
// Auth supports two modes: X-API-Key (shared team key) or X-Admin-Session (email+password).
// ROLES: SUPER_ADMIN sees all pages; CLIENT_ADMIN sees only Scriptures + Configs.
import { useState, useEffect, createContext, useContext } from "react";
import { auth, api, AuthError } from "./lib/api.js";
import { themes, ThemeContext, useTheme } from "./lib/theme.js";
import { I } from "./lib/icons.jsx";
import { gCSS } from "./lib/styles.js";
import LoginScreen from "./pages/LoginScreen.jsx";
import PromptEditorPage from "./pages/PromptEditorPage.jsx";
import ScripturePage from "./pages/ScripturePage.jsx";
import AnalyticsPage from "./pages/AnalyticsPage.jsx";
import ConfigsPage from "./pages/ConfigsPage.jsx";
import SettingsPage from "./pages/SettingsPage.jsx";
import ClientsPage from "./pages/ClientsPage.jsx";
import VoiceProfilesPage from "./pages/VoiceProfilesPage.jsx";
import DeityMappingsPage from "./pages/DeityMappingsPage.jsx";
import DeityPersonasPage from "./pages/DeityPersonasPage.jsx";
import FeedbackPage from "./pages/FeedbackPage.jsx";
import HindiRomanWordsPage from "./pages/HindiRomanWordsPage.jsx";
import NotificationsPage from "./pages/NotificationsPage.jsx";
import UserCreditsPage from "./pages/UserCreditsPage.jsx";
import Sidebar from "./components/Sidebar.jsx";

export const AuthContext = createContext();
export const useAuth = () => useContext(AuthContext);
export const ROLES = { SUPER_ADMIN: "super_admin", CLIENT_ADMIN: "client_admin", DEVELOPER: "developer" };

export default function App() {
  const [themeMode, setThemeMode] = useState(() => localStorage.getItem("rag_theme") || "dark");
  const [user, setUser] = useState(null);
  const [booting, setBooting] = useState(true);
  const [page, setPage] = useState("prompts");
  const [collapsed, setCollapsed] = useState(false);
  const t = themes[themeMode];

  // Persist theme choice
  useEffect(() => { localStorage.setItem("rag_theme", themeMode); }, [themeMode]);

  // The prompt page needs the width for editor + preview side by side: fold the
  // menu there (hovering it opens it over the page). Other pages open it again.
  useEffect(() => { setCollapsed(page === "prompts"); }, [page]);

  // Auto-login on refresh if we have creds
  useEffect(() => {
    (async () => {
      if (!auth.loggedIn()) { setBooting(false); return; }
      try {
        const who = await api.whoami();
        // Build a display user from whoami response
        setUser({
          role: who.role || ROLES.CLIENT_ADMIN,
          email: who.email || null,
          name: who.name || (who.kind === "api_key" ? `Key: ${who.name}` : "Admin"),
          userId: who.user_id || null,
          apiKey: auth.apiKey() ? `${auth.apiKey().slice(0, 12)}...` : null,
          clientId: who.client_id || null,
        });
      } catch (err) {
        // Creds invalid — clear and show login
        auth.clear();
      } finally { setBooting(false); }
    })();
  }, []);

  function handleLogin(userInfo) { setUser(userInfo); setPage("prompts"); }

  async function handleLogout() {
    try { await api.logout(); } catch {}
    auth.clear(); setUser(null);
  }

  if (booting) {
    return (
      <div style={{ height: "100vh", display: "flex", alignItems: "center", justifyContent: "center", background: t.bg, color: t.textMuted, fontSize: 14 }}>
        <style>{gCSS(t)}</style>
        Loading...
      </div>
    );
  }

  if (!user) {
    return (
      <ThemeContext.Provider value={t}>
        <AuthContext.Provider value={{ user: null, themeMode, setThemeMode }}>
          <style>{gCSS(t)}</style>
          <LoginScreen onLogin={handleLogin} />
        </AuthContext.Provider>
      </ThemeContext.Provider>
    );
  }

  return (
    <ThemeContext.Provider value={t}>
      <AuthContext.Provider value={{ user, themeMode, setThemeMode }}>
        <div style={{ height: "100vh", width: "100vw", display: "flex", background: t.bg, color: t.text, fontFamily: "'Libre Franklin','Noto Sans Devanagari',-apple-system,sans-serif", overflow: "hidden" }}>
          <style>{gCSS(t)}</style>
          <Sidebar page={page} setPage={setPage} collapsed={collapsed} setCollapsed={setCollapsed} user={user} onLogout={handleLogout} />
          <main style={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
            {page === "prompts"   && <PromptEditorPage />}
            {page === "books"     && <ScripturePage />}
            {page === "analytics" && <AnalyticsPage />}
            {page === "configs"   && <ConfigsPage />}
            {page === "voice"    && <VoiceProfilesPage />}
            {page === "deity-map" && <DeityMappingsPage />}
            {page === "deity-persona" && <DeityPersonasPage />}
            {page === "feedback"     && <FeedbackPage />}
            {page === "hindi-words"  && <HindiRomanWordsPage />}
            {page === "notifications" && <NotificationsPage />}
            {page === "user-credits" && <UserCreditsPage />}
            {page === "settings"     && <SettingsPage />}
            {page === "clients"      && <ClientsPage />}
          </main>
        </div>
      </AuthContext.Provider>
    </ThemeContext.Provider>
  );
}
