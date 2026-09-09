// src/pages/NotificationsPage.jsx
// Push Notification Broadcasts — compose and send a custom FCM push to ALL app
// users, with ready-made templates for the common cases (deity launch, puja
// listing, festival, feature announcement, re-engagement, maintenance).
//
// The send goes rag-engine → /admin/api/notifications/broadcast → MAIN server
// /api/notifications/broadcast-custom (the server owns the device-token
// registry; the admin secret stays server-side). Every send is journaled to
// Firestore `broadcast_log` and shown in the History card. Super-admin only.
import { useState, useEffect } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { Btn, Badge, Toast } from "../components/primitives.jsx";
import { api } from "../lib/api.js";

// Character guidance: Android tray truncates titles ~65 chars, bodies ~180.
const TITLE_MAX = 65;
const BODY_MAX = 180;

// Common in-app destinations. Route must start with /app/ (enforced server-side).
const ROUTES = [
  { value: "/app/home",     label: "Home tab" },
  { value: "/app/chat",     label: "Chat tab" },
  { value: "/app/puja",     label: "Puja tab (shop)" },
  { value: "/app/progress", label: "Progress tab (festivals/streak)" },
  { value: "/app/profile",  label: "Profile tab" },
  { value: "custom",        label: "Custom route…" },
];

// Broadcast cases — click to prefill the composer. ⟨angle⟩ parts are meant to
// be replaced by the admin before sending.
const TEMPLATES = [
  {
    id: "deity-launch", emoji: "🕉️", name: "New Deity Launch",
    desc: "A new deity goes live — opens a chat; pick the deity below",
    title: "Maa Kali has arrived 🌺",
    body: "A fierce and loving new presence awaits you on HareHare. Begin your first conversation with Maa Kali today.",
    route: "/app/chat", chatMode: "new",
  },
  {
    id: "new-puja", emoji: "🛕", name: "New Puja Listing",
    desc: "Announce a puja — deep-links into that ritual (type + slug from the catalogue URL)",
    title: "New Puja Available",
    body: "⟨Puja name⟩ is now open for booking. Limited slots — reserve yours today.",
    route: "custom", customRoute: "/app/puja?type=personal&slug=⟨slug⟩",
  },
  {
    id: "festival-greeting", emoji: "🪔", name: "Festival Greeting (day-of)",
    desc: "Morning-of blessing on the festival day",
    title: "Happy ⟨Festival⟩! 🪔",
    body: "May this ⟨Festival⟩ bring peace and prosperity to your home. Begin the day with a blessing from your deity.",
    route: "/app/chat", chatMode: "new",
  },
  {
    id: "festival-reminder", emoji: "⏰", name: "Festival Reminder (day before)",
    desc: "Nudge a day ahead — pairs well with a puja listing",
    title: "⟨Festival⟩ is tomorrow",
    body: "Prepare for ⟨Festival⟩ — book a puja or seek your deity's guidance today.",
    route: "/app/puja",
  },
  {
    id: "new-feature", emoji: "✨", name: "Feature Announcement",
    desc: "A new app capability shipped",
    title: "Something new in HareHare",
    body: "⟨One line on what the feature does for the user⟩ — update to the latest version and try it.",
    route: "/app/home",
  },
  {
    id: "re-engagement", emoji: "🧘", name: "Re-engagement",
    desc: "Win-back for quiet users (manual, until scheduled sends exist)",
    title: "⟨Deity⟩ remembers you",
    body: "It has been a while since your last darshan. Your daily free messages are waiting.",
    route: "/app/chat", chatMode: "new",
  },
  {
    id: "coins-offer", emoji: "🪙", name: "Devot Coins Offer",
    desc: "Promo / bonus coins announcement",
    title: "A special blessing: bonus Devot Coins",
    body: "⟨Offer copy — what they get and until when⟩. Open the app to claim.",
    route: "/app/profile",
  },
  {
    id: "maintenance", emoji: "🛠️", name: "Maintenance Notice",
    desc: "Planned downtime heads-up",
    title: "Scheduled maintenance tonight",
    body: "HareHare will be briefly unavailable ⟨time range⟩. Your chats and bookings are safe.",
    route: "/app/home",
  },
];

export default function NotificationsPage() {
  const t = useTheme();
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [routeSel, setRouteSel] = useState("/app/home");
  const [customRoute, setCustomRoute] = useState("");
  // When the deep link opens Chat: "last" = last chat (legacy), "new" = fresh
  // chat where the user picks the deity, or a deity key = fresh chat with that
  // deity. Solves re-engagement pushes dumping the user into a random old chat.
  // Default is "last" — the Chat tab is primarily for continuing the ongoing
  // conversation, which lives with the last deity. Admin can override to a new
  // chat or a specific deity. (Re-engagement / festival-greeting templates
  // override to "new" so those pushes never reopen a random old session.)
  const [chatMode, setChatMode] = useState("last");
  const [deities, setDeities] = useState([]); // [{ key, label, emoji }]
  const [testUid, setTestUid] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [sending, setSending] = useState(false);
  const [toast, setToast] = useState(null);
  const [history, setHistory] = useState([]);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [activeTemplate, setActiveTemplate] = useState(null);

  const isChatRoute = routeSel === "/app/chat";
  let route = routeSel === "custom" ? customRoute.trim() : routeSel;
  if (isChatRoute) {
    if (chatMode === "new") route = "/app/chat?new=1";
    else if (chatMode !== "last") route = `/app/chat?god=${chatMode}`;
  }
  const hasPlaceholders = /⟨[^⟩]*⟩/.test(title + body + route);
  const valid = title.trim() && body.trim() && route.startsWith("/app/") && !hasPlaceholders;

  useEffect(() => { refreshHistory(); }, []);

  // Load the deity roster for the "open chat with deity" picker.
  useEffect(() => {
    api.listVoiceProfiles()
      .then(r => {
        const profiles = r?.profiles ?? r ?? {};
        setDeities(
          Object.entries(profiles).map(([key, v]) => ({
            key, label: v?.label || key, emoji: v?.emoji || "",
          })),
        );
      })
      .catch(() => { /* dropdown just shows New/Last if this fails */ });
  }, []);

  function refreshHistory() {
    setHistoryLoading(true);
    api.listBroadcasts()
      .then(r => setHistory(r.broadcasts || []))
      .catch(err => setToast({ message: `History unavailable: ${err.message}`, type: "error" }))
      .finally(() => setHistoryLoading(false));
  }

  function applyTemplate(tpl) {
    setActiveTemplate(tpl.id);
    setTitle(tpl.title);
    setBody(tpl.body);
    if (tpl.route === "custom") { setRouteSel("custom"); setCustomRoute(tpl.customRoute || ""); }
    else { setRouteSel(tpl.route); setCustomRoute(""); }
    // Chat templates default to a fresh chat (never dump the user into a random
    // old session); non-chat templates reset to the legacy last-chat value.
    setChatMode(tpl.chatMode || "last");
    setConfirming(false);
  }

  async function send() {
    setSending(true);
    try {
      const res = await api.sendBroadcast(title.trim(), body.trim(), route, testUid.trim());
      setToast({
        message: res.test
          ? `TEST send delivered to ${res.sent} device${res.sent === 1 ? "" : "s"} of that uid`
          : `Broadcast sent to ${res.sent} device${res.sent === 1 ? "" : "s"}`,
        type: "success",
      });
      setConfirming(false);
      if (!res.test) { setTitle(""); setBody(""); setRouteSel("/app/home"); setCustomRoute(""); setActiveTemplate(null); }
      refreshHistory();
    } catch (err) {
      setToast({ message: err.message, type: "error" });
    } finally {
      setSending(false);
    }
  }

  const inp = {
    padding: "8px 12px", background: t.bg, border: `1px solid ${t.border}`,
    borderRadius: 7, color: t.text, fontSize: "0.82rem", outline: "none",
    fontFamily: "inherit", width: "100%", boxSizing: "border-box",
  };
  const label = {
    fontSize: "0.68rem", color: t.textMuted, textTransform: "uppercase",
    letterSpacing: "0.08em", fontWeight: 600, marginBottom: 6, display: "flex",
    alignItems: "center", justifyContent: "space-between",
  };
  const cardHead = {
    padding: "10px 16px", borderBottom: `1px solid ${t.border}`, background: t.bgAlt,
    fontSize: "0.7rem", color: t.textMuted, textTransform: "uppercase",
    letterSpacing: "0.08em", fontWeight: 600,
  };
  const card = { background: t.surface, border: `1px solid ${t.border}`, borderRadius: 10, overflow: "hidden" };
  const counter = (len, max) => (
    <span style={{ fontSize: "0.64rem", fontWeight: 500, color: len > max ? t.error : t.textFaint, textTransform: "none", letterSpacing: 0 }}>
      {len}/{max}
    </span>
  );

  return (
    // Single-scroller layout: this OUTER div is the only thing that scrolls
    // (height:100% of the flex:1 <main>, overflowY:auto). No nested flex:1
    // scroll child — that pattern kept clipping the send button when flex
    // height didn't propagate. Content below flows at its natural height and
    // the container scrolls it; the header is sticky so it stays pinned.
    <div style={{ height: "100%", overflowY: "auto" }}>
      {toast && <Toast {...toast} onClose={() => setToast(null)} />}

      {/* Header — sticky so it stays visible while the body scrolls */}
      <div style={{ position: "sticky", top: 0, zIndex: 5, padding: "12px 20px", borderBottom: `1px solid ${t.border}`, background: t.bgAlt, display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <div>
          <h2 style={{ fontSize: "1.05rem", fontWeight: 700, color: t.text, margin: 0, fontFamily: "'Instrument Serif',Georgia,serif" }}>
            Notification Broadcasts
          </h2>
          <p style={{ fontSize: "0.66rem", color: t.textMuted, margin: "2px 0 0" }}>
            Sends a push notification to EVERY registered device — there is no audience targeting yet
          </p>
        </div>
        <Badge color="warning">all users</Badge>
      </div>

      {/* Body — natural height, flows below the sticky header */}
      <div style={{ padding: 20, display: "flex", flexDirection: "column", gap: 16 }}>

        {/* Templates */}
        <div style={card}>
          <div style={cardHead}>Templates — click to prefill</div>
          <div style={{ padding: 14, display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(240px, 1fr))", gap: 10 }}>
            {TEMPLATES.map(tpl => (
              <button key={tpl.id} onClick={() => applyTemplate(tpl)} style={{
                textAlign: "left", cursor: "pointer", fontFamily: "inherit",
                background: activeTemplate === tpl.id ? t.accentMuted : t.surface2,
                border: `1px solid ${activeTemplate === tpl.id ? "rgba(212,168,67,0.3)" : t.border}`,
                borderRadius: 8, padding: "10px 12px", transition: "all 0.12s",
              }}>
                <div style={{ fontSize: "0.8rem", fontWeight: 600, color: activeTemplate === tpl.id ? t.accent : t.text, marginBottom: 3 }}>
                  {tpl.emoji} {tpl.name}
                </div>
                <div style={{ fontSize: "0.68rem", color: t.textMuted, lineHeight: 1.4 }}>{tpl.desc}</div>
              </button>
            ))}
          </div>
        </div>

        {/* Composer */}
        <div style={card}>
          <div style={cardHead}>Compose</div>
          <div style={{ padding: 16, display: "flex", flexDirection: "column", gap: 14 }}>
            <div>
              <div style={label}>Title {counter(title.length, TITLE_MAX)}</div>
              <input value={title} onChange={e => setTitle(e.target.value)} placeholder="Notification title…" style={inp} />
            </div>
            <div>
              <div style={label}>Body {counter(body.length, BODY_MAX)}</div>
              <textarea value={body} onChange={e => setBody(e.target.value)} rows={3}
                placeholder="Notification body…" style={{ ...inp, resize: "vertical", lineHeight: 1.5 }} />
            </div>
            <div style={{ display: "flex", gap: 10, alignItems: "flex-end", flexWrap: "wrap" }}>
              <div style={{ minWidth: 240 }}>
                <div style={label}>Opens (deep link)</div>
                <select value={routeSel} onChange={e => setRouteSel(e.target.value)} style={{ ...inp, width: "auto", minWidth: 240 }}>
                  {ROUTES.map(r => <option key={r.value} value={r.value}>{r.label}</option>)}
                </select>
              </div>
              {routeSel === "custom" && (
                <div style={{ flex: 1, minWidth: 220 }}>
                  <div style={label}>Custom route (must start with /app/)</div>
                  <input value={customRoute} onChange={e => setCustomRoute(e.target.value)}
                    placeholder="/app/puja?type=personal&slug=khatu-shyam-puja" style={inp} />
                </div>
              )}
              {isChatRoute && (
                <div style={{ minWidth: 240 }}>
                  <div style={label}>Chat opens</div>
                  <select value={chatMode} onChange={e => setChatMode(e.target.value)} style={{ ...inp, width: "auto", minWidth: 240 }}>
                    <option value="new">New chat — user picks the deity</option>
                    <option value="last">User's last chat (whichever deity)</option>
                    {deities.map(d => (
                      <option key={d.key} value={d.key}>Chat with {d.emoji} {d.label}</option>
                    ))}
                  </select>
                </div>
              )}
            </div>

            {hasPlaceholders && (
              <div style={{ fontSize: "0.72rem", color: t.warning }}>
                Replace the ⟨placeholder⟩ parts before sending.
              </div>
            )}

            <div>
              <div style={label}>Test send — deliver ONLY to this uid (leave empty for real broadcast)</div>
              <input value={testUid} onChange={e => setTestUid(e.target.value)}
                placeholder="Firebase uid of your test account — always test first!"
                style={{ ...inp, maxWidth: 420, borderColor: testUid.trim() ? "rgba(61,189,111,0.4)" : undefined }} />
            </div>

            {/* Tray preview */}
            {(title || body) && (
              <div>
                <div style={label}>Preview</div>
                <div style={{ background: t.bg, border: `1px solid ${t.border}`, borderRadius: 10, padding: "10px 14px", maxWidth: 420 }}>
                  <div style={{ fontSize: "0.62rem", color: t.textFaint, marginBottom: 4 }}>HareHare · now</div>
                  <div style={{ fontSize: "0.8rem", fontWeight: 600, color: t.text }}>{title || "Title"}</div>
                  <div style={{ fontSize: "0.74rem", color: t.textMuted, lineHeight: 1.4 }}>{body || "Body"}</div>
                </div>
              </div>
            )}

            {!confirming ? (
              <div>
                <Btn variant="primary" disabled={!valid} onClick={() => setConfirming(true)}>
                  <I.Send size={13}/> Review &amp; send
                </Btn>
              </div>
            ) : (
              <div style={{
                background: testUid.trim() ? "rgba(61,189,111,0.07)" : "rgba(232,169,76,0.07)",
                border: `1px solid ${testUid.trim() ? "rgba(61,189,111,0.25)" : "rgba(232,169,76,0.25)"}`,
                borderRadius: 10, padding: "12px 16px", display: "flex", alignItems: "center",
                justifyContent: "space-between", gap: 12, flexWrap: "wrap",
              }}>
                <div style={{ fontSize: "0.76rem", color: t.text, lineHeight: 1.5 }}>
                  {testUid.trim() ? (
                    <>TEST MODE — goes only to <code style={{ color: t.success }}>{testUid.trim()}</code>'s devices.<br/></>
                  ) : (
                    <>This goes to <b>every user with notifications enabled</b>, immediately.<br/></>
                  )}
                  <span style={{ color: t.textMuted }}>Tap opens <code style={{ color: t.accent }}>{route}</code>. There is no undo.</span>
                </div>
                <div style={{ display: "flex", gap: 8 }}>
                  <Btn onClick={() => setConfirming(false)} disabled={sending}>Cancel</Btn>
                  <Btn variant={testUid.trim() ? "primary" : "danger"} onClick={send} disabled={sending}>
                    {sending ? "Sending…" : testUid.trim() ? "Send test" : "Yes, send to all users"}
                  </Btn>
                </div>
              </div>
            )}
          </div>
        </div>

        {/* History */}
        <div style={card}>
          <div style={{ ...cardHead, display: "flex", alignItems: "center", justifyContent: "space-between" }}>
            <span>History</span>
            <Btn size="xs" onClick={refreshHistory}><I.Reset size={12}/> Refresh</Btn>
          </div>
          <div style={{ overflowX: "auto" }}>
            {historyLoading ? (
              <div style={{ padding: 16, fontSize: "0.78rem", color: t.textMuted }}>Loading…</div>
            ) : history.length === 0 ? (
              <div style={{ padding: 16, fontSize: "0.78rem", color: t.textMuted }}>No broadcasts sent yet.</div>
            ) : (
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.76rem" }}>
                <thead>
                  <tr style={{ color: t.textFaint, textAlign: "left" }}>
                    {["When", "Title", "Opens", "Sent", "By"].map(h => (
                      <th key={h} style={{ padding: "8px 16px", fontWeight: 600, borderBottom: `1px solid ${t.border}`, whiteSpace: "nowrap" }}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {history.map(b => (
                    <tr key={b.id} style={{ color: t.textSoft }}>
                      <td style={{ padding: "8px 16px", borderBottom: `1px solid ${t.border}`, whiteSpace: "nowrap", color: t.textMuted }}>
                        {(b.sent_at || "").replace("T", " ").slice(0, 16)}
                      </td>
                      <td style={{ padding: "8px 16px", borderBottom: `1px solid ${t.border}` }} title={b.body}>
                        {b.title} {b.test_uid ? <Badge color="muted">test</Badge> : null}
                      </td>
                      <td style={{ padding: "8px 16px", borderBottom: `1px solid ${t.border}`, fontFamily: "'DM Mono',monospace", fontSize: "0.7rem", color: t.textMuted }}>{b.route}</td>
                      <td style={{ padding: "8px 16px", borderBottom: `1px solid ${t.border}` }}><Badge color="success">{b.sent}</Badge></td>
                      <td style={{ padding: "8px 16px", borderBottom: `1px solid ${t.border}`, color: t.textMuted }}>{b.sent_by}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
