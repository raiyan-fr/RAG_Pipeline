// src/lib/api.js
// Central fetch wrapper for the RAG Admin Panel. Supports two auth modes:
//   X-API-Key       — shared team key (stored in localStorage as rag_admin_api_key)
//   X-Admin-Session — per-user token from email+password login (rag_admin_session_token)
// auth object: localStorage helpers for credentials, base URL, and current user.
// api object: typed wrappers for every admin endpoint — prompts, scriptures,
//   analytics, configs, clients, and settings.

const KEY_API     = "rag_admin_api_key";
const KEY_SESSION = "rag_admin_session_token";
const KEY_BASE    = "rag_admin_api_base";
const KEY_USER    = "rag_admin_user";

export const auth = {
  base:        () => localStorage.getItem(KEY_BASE) || "",
  apiKey:      () => localStorage.getItem(KEY_API),
  session:     () => localStorage.getItem(KEY_SESSION),
  user:        () => { try { return JSON.parse(localStorage.getItem(KEY_USER) || "null"); } catch { return null; } },
  loggedIn:    () => Boolean(localStorage.getItem(KEY_BASE) && (localStorage.getItem(KEY_API) || localStorage.getItem(KEY_SESSION))),
  setBase:     (b) => localStorage.setItem(KEY_BASE, b.replace(/\/+$/, "")),
  setApiKey:   (k) => { localStorage.setItem(KEY_API, k); localStorage.removeItem(KEY_SESSION); },
  setSession:  (tok, user) => {
    localStorage.setItem(KEY_SESSION, tok);
    if (user) localStorage.setItem(KEY_USER, JSON.stringify(user));
    localStorage.removeItem(KEY_API);
  },
  clear: () => {
    localStorage.removeItem(KEY_API);
    localStorage.removeItem(KEY_SESSION);
    localStorage.removeItem(KEY_USER);
  },
};

export class AuthError extends Error {
  constructor(msg) { super(msg); this.name = "AuthError"; }
}

async function request(path, opts = {}) {
  const base = auth.base();
  if (!base) throw new Error("API base URL not configured");

  const headers = new Headers(opts.headers || {});
  const apiKey = auth.apiKey();
  const session = auth.session();
  if (session) headers.set("X-Admin-Session", session);
  else if (apiKey) headers.set("X-API-Key", apiKey);
  else throw new AuthError("Not logged in");

  if (!(opts.body instanceof FormData) && !headers.has("Content-Type") && opts.body) {
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(base + path, { ...opts, headers });
  if (res.status === 401 || res.status === 403) {
    throw new AuthError(await readError(res) || "Unauthorized");
  }
  if (!res.ok) {
    throw new Error(`HTTP ${res.status}: ${await readError(res) || res.statusText}`);
  }
  const ct = res.headers.get("content-type") || "";
  return ct.includes("application/json") ? res.json() : res.text();
}

async function readError(res) {
  try {
    const d = await res.json();
    return d.detail || d.message || JSON.stringify(d);
  } catch { return ""; }
}

// Unauthenticated request — used by /auth/login before we have a session
async function publicRequest(path, body) {
  const base = auth.base();
  const res = await fetch(base + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await readError(res) || `HTTP ${res.status}`);
  return res.json();
}

// ───────────────────────── API surface ─────────────────────────
export const api = {
  // Auth
  whoami: () => request("/admin/api/whoami"),
  getHindiRomanWords: () => request("/admin/api/hindi-roman-words").then(r => r.words),
  updateHindiRomanWords: (words) => request("/admin/api/hindi-roman-words", {
    method: "PUT", body: JSON.stringify({ words }),
  }),
  login:  (email, password) => publicRequest("/admin/api/auth/login", { email, password }),
  logout: () => request("/admin/api/auth/logout", { method: "POST" }),
  listUsers: () => request("/admin/api/auth/users"),
  inviteDev: (email, name, clientId) => request("/admin/api/auth/invite-developer", {
    method: "POST", body: JSON.stringify({ email, name, client_id: clientId || null }),
  }),
  updateUser: (id, patch) => request(`/admin/api/auth/users/${id}`, {
    method: "PATCH", body: JSON.stringify(patch),
  }),
  deleteUser: (id) => request(`/admin/api/auth/users/${id}`, { method: "DELETE" }),
  setPassword: (id, newPassword) => request(`/admin/api/auth/users/${id}/password`, {
    method: "POST", body: JSON.stringify({ new_password: newPassword }),
  }),

  // Profiles
  listProfiles: () => request("/admin/api/profiles"),
  getProfile:   (id) => request(`/admin/api/profiles/${id}`),
  activeProfile: () => request("/admin/api/profiles/active"),
  // Production pointers — what every user request actually gets. Two deliberate
  // Settings controls, BOTH independent of the editor's per-profile active toggle:
  //   1. base prompt   2. optional festival overlay layered on top of the base.
  productionProfile: () => request("/admin/api/profiles/production"),
  setProductionProfile: (id) => request("/admin/api/profiles/production", {
    method: "POST", body: JSON.stringify({ profile_id: id }),
  }),
  festivalProfile: () => request("/admin/api/profiles/festival"),
  // Pass null/"" to clear the overlay (no festival live).
  setFestivalProfile: (id) => request("/admin/api/profiles/festival", {
    method: "POST", body: JSON.stringify({ profile_id: id || null }),
  }),
  upsertProfile: (id, data) => request(`/admin/api/profiles/${id}`, {
    method: "POST", body: JSON.stringify(data),
  }),
  toggleProfile: (id, active) => request(`/admin/api/profiles/${id}/toggle`, {
    method: "POST", body: JSON.stringify({ active }),
  }),
  deleteProfile: (id) => request(`/admin/api/profiles/${id}`, { method: "DELETE" }),

  // Analytics
  analytics: () => request("/admin/api/analytics/overview"),
  scripturesSummary: () => request("/admin/api/analytics/scriptures-summary"),
  queriesPerDay: (days=7) => request(`/admin/api/analytics/queries-per-day?days=${days}`),
  trending: (limit=10, days=30) => request(`/admin/api/analytics/trending?limit=${limit}&days=${days}`),

  // Scriptures
  preflight: (filenames) => request("/admin/api/scriptures/preflight", {
    method: "POST", body: JSON.stringify({ filenames }),
  }),
  uploadBulk: (files, createBackup, syncRC) => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f, f.name));
    fd.append("create_backup", String(createBackup));
    fd.append("sync_remote_config", String(syncRC));
    return request("/admin/api/scriptures/upload-bulk", { method: "POST", body: fd });
  },
  job: (id) => request(`/admin/api/jobs/${id}`),
  listScriptures: () => request("/admin/api/scriptures"),
  deleteScripture: (god, book, language) => request(
    `/admin/api/scriptures/${god}/${book}${language ? `?language=${language}` : ""}`,
    { method: "DELETE" },
  ),

  // Archives
  listArchives: () => request("/admin/api/archives"),
  rollback: (id) => request(`/admin/api/archives/${id}/rollback`, { method: "POST" }),
  purgeArchives: (days) => request(`/admin/api/archives/purge${days != null ? `?days=${days}` : ""}`, { method: "POST" }),

  // API keys
  listKeys:   () => request("/admin/api/api-keys"),
  createKey:  (name, expires) => request("/admin/api/api-keys", {
    method: "POST", body: JSON.stringify({ name, expires_at: expires || null }),
  }),
  revokeKey: (preview) => request("/admin/api/api-keys/revoke", {
    method: "POST", body: JSON.stringify({ key_hash_preview: preview }),
  }),
  reactivateKey: (preview) => request("/admin/api/api-keys/reactivate", {
    method: "POST", body: JSON.stringify({ key_hash_preview: preview }),
  }),

  // Remote Config
  rcRead: () => request("/admin/api/remote-config"),
  rcForceSync: () => request("/admin/api/remote-config/sync", { method: "POST" }),

  // Settings
  getSettings: () => request("/admin/api/settings"),
  updateSettings: (p) => request("/admin/api/settings", {
    method: "POST", body: JSON.stringify(p),
  }),

  // Deity-Scripture Mappings
  listDeityMappings: () => request("/admin/api/deity-mappings"),
  upsertDeityMapping: (deity, data) => request(`/admin/api/deity-mappings/${deity}`, {
    method: "PUT", body: JSON.stringify(data),
  }),
  deleteDeityMapping: (deity) => request(`/admin/api/deity-mappings/${deity}`, { method: "DELETE" }),

  // Deity Personas (chat identity layer — code defaults + per-field Firestore overrides)
  listDeityPersonas: () => request("/admin/api/deity-personas"),
  getDeityPersona: (god) => request(`/admin/api/deity-personas/${god}`),
  upsertDeityPersona: (god, data) => request(`/admin/api/deity-personas/${god}`, {
    method: "PUT", body: JSON.stringify(data),
  }),
  revertDeityPersona: (god) => request(`/admin/api/deity-personas/${god}`, { method: "DELETE" }),

  // Chat model — OpenRouter model registry + the live switch used to A/B test
  // which LLM generates replies. Selection "auto" restores per-language routing.
  listChatModels: () => request("/admin/api/chat-models"),
  upsertChatModel: (id, data) => request(`/admin/api/chat-models/${id}`, {
    method: "POST", body: JSON.stringify(data),
  }),
  deleteChatModel: (id) => request(`/admin/api/chat-models/${id}`, { method: "DELETE" }),
  // slot: "chat" | "suggestions" (follow-up chips) | "memory" (devotee-memory summariser)
  getChatModel: (slot = "chat") => request(`/admin/api/chat-model?slot=${slot}`),
  setChatModel: (modelId, slot = "chat") => request(`/admin/api/chat-model?slot=${slot}`, {
    method: "PUT", body: JSON.stringify({ model_id: modelId }),
  }),

  // Chat settings — RAG on/off + verse-number on/off, per scope ("test" panel, "live" app)
  getChatSettings: () => request("/admin/api/chat-settings"),
  setChatSettings: (scope, patch) => request("/admin/api/chat-settings", {
    method: "PUT", body: JSON.stringify({ scope, ...patch }),
  }),

  // Clients (skeleton / mock)
  listClients: () => request("/admin/api/clients"),

  // Notification broadcasts — proxied to the MAIN server, which owns the FCM
  // device-token registry. Super-admin only. Route must start with /app/.
  // test_uid non-empty = deliver only to that uid's devices (safe test mode).
  sendBroadcast: (title, body, route, testUid = "", audience = []) => request("/admin/api/notifications/broadcast", {
    method: "POST", body: JSON.stringify({ title, body, route, test_uid: testUid, audience }),
  }),
  // Scheduled sends: queue lives on the MAIN server, drained every 30 min.
  // send_at/ends_at are ISO with offset (+05:30). repeat = none | daily | weekly.
  scheduleNotification: (payload) => request("/admin/api/notifications/scheduled", {
    method: "POST", body: JSON.stringify(payload),
  }),
  listScheduled: (status = "pending") => request(`/admin/api/notifications/scheduled?status=${encodeURIComponent(status)}`),
  cancelScheduled: (id) => request(`/admin/api/notifications/scheduled/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
  previewAudience: (audience) => request("/admin/api/notifications/audience/preview", {
    method: "POST", body: JSON.stringify({ audience }),
  }),
  listBroadcasts: (limit = 20) => request(`/admin/api/notifications/broadcasts?limit=${limit}`),

  // User credits — proxied to the MAIN server. `user` = uid or phone number.
  grantUserCredits: (user, messages) => request("/admin/api/users/grant-credits", {
    method: "POST", body: JSON.stringify({ user, messages }),
  }),
  setUserUnlimited: (user, enabled) => request("/admin/api/users/unlimited", {
    method: "POST", body: JSON.stringify({ user, enabled }),
  }),

  // Voice profiles — per-deity TTS voice / tempo / style overrides
  listVoiceProfiles: () => request("/admin/api/voice-profiles"),
  createVoiceProfile: (data) => request("/admin/api/voice-profiles", {
    method: "POST", body: JSON.stringify(data),
  }),
  saveVoiceProfile: (deity, data) => request(`/admin/api/voice-profiles/${deity}`, {
    method: "POST", body: JSON.stringify(data),
  }),
  deleteVoiceProfile: (deity) => request(`/admin/api/voice-profiles/${deity}`, { method: "DELETE" }),

  // Publish the onboarding voice clip for a deity to production.
  // Reads the SAVED onboarding_script (or gendered default) from Firestore,
  // TTS-renders with the deity's voice profile, uploads WAV to the
  // deity-media GCS bucket, writes URL + version to Firestore.
  // For trial-and-error before publish, use api.tts(text, 'hi-en', deity) —
  // that returns audio without touching GCS or production state.
  // Returns { deity, onboarding_voice_url, onboarding_version, size_kb }.
  publishOnboardingClip: (deity) => request(
    `/admin/api/voice-profiles/${deity}/publish-onboarding`,
    { method: "POST" },
  ),

  // Text-to-speech — calls Google Cloud TTS via the backend proxy (keeps API
  // key server-side). Returns a blob URL (audio/mpeg) ready for `new Audio(url)`.
  // Caller is responsible for revoking the URL after playback.
  tts: async (text, language = "en", god = null) => {
    const base = auth.base();
    if (!base) throw new Error("API base URL not configured");
    const headers = new Headers({ "Content-Type": "application/json" });
    const apiKey = auth.apiKey();
    const session = auth.session();
    if (session) headers.set("X-Admin-Session", session);
    else if (apiKey) headers.set("X-API-Key", apiKey);
    else throw new AuthError("Not logged in");
    const res = await fetch(base + "/admin/api/tts", {
      method: "POST",
      headers,
      body: JSON.stringify({ text, language, god: god || null }),
    });
    if (res.status === 401 || res.status === 403) throw new AuthError("Unauthorized");
    if (!res.ok) throw new Error(`TTS HTTP ${res.status}`);
    const blob = await res.blob();
    return URL.createObjectURL(blob);
  },

  // Like tts() but returns the raw fetch Response immediately (headers received,
  // body not yet buffered). Used by VoiceChat to start streaming PCM as it arrives.
  // Retries once after 350ms on a 503 (Gemini TTS overload) to avoid the abrupt
  // mid-speech fallback to browser SpeechSynthesis.
  ttsFetch: async (text, language = "en", god = null, tempo = 1.0) => {
    const base = auth.base();
    if (!base) throw new Error("API base URL not configured");
    const buildHeaders = () => {
      const headers = new Headers({ "Content-Type": "application/json" });
      const apiKey = auth.apiKey();
      const session = auth.session();
      if (session) headers.set("X-Admin-Session", session);
      else if (apiKey) headers.set("X-API-Key", apiKey);
      else throw new AuthError("Not logged in");
      return headers;
    };
    const body = JSON.stringify({ text, language, god: god || null, tempo });
    let res = await fetch(base + "/admin/api/tts", { method: "POST", headers: buildHeaders(), body });
    if (res.status === 503) {
      // Single retry after brief delay — Gemini TTS occasionally hits transient overload
      await new Promise(r => setTimeout(r, 350));
      res = await fetch(base + "/admin/api/tts", { method: "POST", headers: buildHeaders(), body });
    }
    if (res.status === 401 || res.status === 403) throw new AuthError("Unauthorized");
    if (!res.ok) throw new Error(`TTS HTTP ${res.status}`);
    return res;  // caller streams res.body
  },

  // Deity media — images (converted to WebP server-side) and background music.
  // Files are served from /deity_media/{deity}.webp and /deity_media/{deity}_music.*
  listDeityMedia: () => request("/admin/api/deity-media"),
  uploadDeityImage: (deity, file) => {
    const base = auth.base();
    if (!base) throw new Error("API base URL not configured");
    const headers = new Headers();
    const session = auth.session(); const apiKey = auth.apiKey();
    if (session) headers.set("X-Admin-Session", session);
    else if (apiKey) headers.set("X-API-Key", apiKey);
    else throw new AuthError("Not logged in");
    const fd = new FormData(); fd.append("file", file);
    return fetch(base + `/admin/api/deity-media/${deity}/image`, { method: "POST", headers, body: fd })
      .then(r => { if (!r.ok) return r.json().then(e => { throw new Error(e.detail || r.status); }); return r.json(); });
  },
  uploadDeityMusic: (deity, file) => {
    const base = auth.base();
    if (!base) throw new Error("API base URL not configured");
    const headers = new Headers();
    const session = auth.session(); const apiKey = auth.apiKey();
    if (session) headers.set("X-Admin-Session", session);
    else if (apiKey) headers.set("X-API-Key", apiKey);
    else throw new AuthError("Not logged in");
    const fd = new FormData(); fd.append("file", file);
    return fetch(base + `/admin/api/deity-media/${deity}/music`, { method: "POST", headers, body: fd })
      .then(r => { if (!r.ok) return r.json().then(e => { throw new Error(e.detail || r.status); }); return r.json(); });
  },
  deleteDeityMedia: (deity, type) => request(`/admin/api/deity-media/${deity}/${type}`, { method: "DELETE" }),

  // Feedback — user-submitted feedback from the mobile app, written by the
  // server's /feedback proxy. The admin panel reads + triages it.
  //   listFeedback({ phone, status, limit, cursor })
  //     status: "all" | "new" | "noted" | "fixed"
  //   patchFeedback(id, { noted?, fixed? })
  listFeedback: ({ phone = "", status = "all", limit = 50, cursor = "" } = {}) => {
    const params = new URLSearchParams();
    if (phone)  params.set("phone",  phone);
    if (status) params.set("status", status);
    if (limit)  params.set("limit",  String(limit));
    if (cursor) params.set("cursor", cursor);
    const qs = params.toString();
    return request(`/admin/api/feedback${qs ? `?${qs}` : ""}`);
  },
  patchFeedback: (id, patch) => request(`/admin/api/feedback/${id}`, {
    method: "PATCH", body: JSON.stringify(patch),
  }),

  // Prompt test — async generator that yields SSE events from real Gemini
  // Usage: for await (const evt of api.testPrompt(query, lang, overrides)) { ... }
  // overrides: { system_prompt_override, augmented_query_template_override, greeting_template_override }
  testPrompt: async function* (query, language = "en", overrides = {}) {
    const base = auth.base();
    if (!base) throw new Error("API base URL not configured");

    // `model` is the panel-only TEST model — it forces a specific LLM for this
    // preview call ONLY and never affects production. It is NOT a prompt override.
    const { god, session_id, voice_mode, model, ...promptOverrides } = overrides;

    const headers = new Headers({ "Content-Type": "application/json" });
    const apiKey = auth.apiKey();
    const session = auth.session();
    if (session) headers.set("X-Admin-Session", session);
    else if (apiKey) headers.set("X-API-Key", apiKey);
    else throw new AuthError("Not logged in");

    const res = await fetch(base + "/admin/api/profiles/test", {
      method: "POST",
      headers,
      body: JSON.stringify({
        query,
        language,
        ...(session_id  ? { session_id }          : {}),
        ...(god         ? { god }                  : {}),
        ...(voice_mode  ? { voice_mode: true }     : {}),
        ...(model && model !== "auto" ? { model }  : {}),
        ...promptOverrides,
      }),
    });

    if (res.status === 401 || res.status === 403) throw new AuthError("Unauthorized");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const lines = buf.split("\n");
      buf = lines.pop(); // keep incomplete line in buffer
      for (const line of lines) {
        if (line.startsWith("data: ")) {
          try { yield JSON.parse(line.slice(6)); } catch { /* skip malformed */ }
        }
      }
    }
  },
};