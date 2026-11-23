// src/pages/NotificationsPage.jsx
// Push Notification Broadcasts — compose a custom FCM push, send it now or
// schedule it (one-off / daily / weekly, IST), to everyone, one test uid, or an
// audience picked by rules on user fields. Ready-made templates for the common
// cases (deity launch, puja listing, festival, feature, re-engagement, maintenance).
//
// Scheduled sends: rag-engine → /admin/api/notifications/scheduled → MAIN
// server queue `scheduled_notifications`, drained every 30 min by Cloud
// Scheduler. See docs/features/18-scheduled-notifications.md.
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
    desc: "Win-back for quiet users — pair with a last_active rule and a daily schedule",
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

// Audience rule fields. Free text is allowed too (any user-doc field; dotted
// paths reach nested maps) — this list is just the ones we know exist.
const FIELDS = [
  ["preferred_language", "App language (en, hi…)"],
  ["premium_status", "Premium (true/false)"],
  ["subscription_status", "Subscription status"],
  ["age_group", "Age group (18-24…)"],
  ["created_at", "Signed up at"],
  ["last_active", "Last active at"],
  ["last_chat_at", "Last chat at"],
  ["engagement.current_streak", "Current streak"],
  ["engagement.total_app_opens", "Total app opens"],
  ["spiritual.total_chants", "Total chants"],
  ["referrer", "Was referred by"],
];
const OPS = [
  ["eq", "is"], ["ne", "is not"], ["lt", "<"], ["gt", ">"], ["lte", "≤"], ["gte", "≥"],
  ["in", "is one of (a, b, c)"], ["exists", "is set"], ["missing", "is not set"],
  ["within_days", "within the last N days"], ["older_than_days", "more than N days ago"],
];
const NO_VALUE = new Set(["exists", "missing"]);
const opLabel = (op) => (OPS.find(o => o[0] === op) || [op, op])[1];
const ruleText = (r) => {
  if (r.op === "within_days") return `${r.field} within the last ${r.value} days`;
  if (r.op === "older_than_days") return `${r.field} more than ${r.value} days ago`;
  return `${r.field} ${opLabel(r.op)}${NO_VALUE.has(r.op) ? "" : ` ${Array.isArray(r.value) ? r.value.join(", ") : r.value}`}`;
};
const audienceText = (row) => row.test_uid ? `test: ${row.test_uid}` : (row.audience?.length ? row.audience.map(ruleText).join(" AND ") : "everyone");
// "2026-12-01T10:00" from <input type=datetime-local> is IST wall time.
const istIso = (local) => `${local}:00+05:30`;
const fmtIst = (iso) => iso ? new Date(iso).toLocaleString("en-IN", {
  timeZone: "Asia/Kolkata", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit",
}) : "—";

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
  const [when, setWhen] = useState("now");          // now | later
  const [sendAtLocal, setSendAtLocal] = useState(""); // IST, datetime-local value
  const [repeat, setRepeat] = useState("none");      // none | daily | weekly
  const [endsOn, setEndsOn] = useState("");          // IST date, optional
  const [rules, setRules] = useState([]);            // [{field, op, value}]
  const [preview, setPreview] = useState(null);      // {matched, with_devices} | "loading"
  const [schedStatus, setSchedStatus] = useState("pending");
  const [scheduled, setScheduled] = useState([]);
  const [schedLoading, setSchedLoading] = useState(true);

  const isChatRoute = routeSel === "/app/chat";
  let route = routeSel === "custom" ? customRoute.trim() : routeSel;
  if (isChatRoute) {
    if (chatMode === "new") route = "/app/chat?new=1";
    else if (chatMode !== "last") route = `/app/chat?god=${chatMode}`;
  }
  const hasPlaceholders = /⟨[^⟩]*⟩/.test(title + body + route);
  const rulesOk = rules.every(r => r.field.trim() && (NO_VALUE.has(r.op) || String(r.value).trim()));
  const valid = title.trim() && body.trim() && route.startsWith("/app/") && !hasPlaceholders
    && rulesOk && (when === "now" || sendAtLocal);
  const isTest = !!testUid.trim();
  const audience = isTest ? [] : rules.map(r => ({ ...r, field: r.field.trim() }));

  useEffect(() => { refreshHistory(); }, []);
  useEffect(() => { refreshScheduled(); }, [schedStatus]);

  function refreshScheduled() {
    setSchedLoading(true);
    api.listScheduled(schedStatus)
      .then(r => setScheduled(r.items || []))
      .catch(err => setToast({ message: `Scheduled list unavailable: ${err.message}`, type: "error" }))
      .finally(() => setSchedLoading(false));
  }

  async function cancelOne(row) {
    if (!window.confirm(`Stop "${row.title}"? It will not send again.`)) return;
    try {
      await api.cancelScheduled(row.id);
      setToast({ message: "Schedule cancelled", type: "success" });
      refreshScheduled();
    } catch (err) {
      setToast({ message: err.message, type: "error" });
    }
  }

  async function runPreview() {
    setPreview("loading");
    try {
      setPreview(await api.previewAudience(audience));
    } catch (err) {
      setPreview(null);
      setToast({ message: err.message, type: "error" });
    }
  }

  const setRule = (i, patch) => { setRules(rs => rs.map((r, j) => j === i ? { ...r, ...patch } : r)); setPreview(null); };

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
      if (when === "later") {
        await api.scheduleNotification({
          title: title.trim(), body: body.trim(), route,
          send_at: istIso(sendAtLocal), repeat,
          ends_at: repeat !== "none" && endsOn ? `${endsOn}T23:59:59+05:30` : "",
          audience, test_uid: testUid.trim(),
        });
        setToast({ message: `Scheduled for ${fmtIst(istIso(sendAtLocal))} IST${repeat !== "none" ? `, ${repeat}` : ""}`, type: "success" });
        setConfirming(false);
        setSchedStatus("pending");
        refreshScheduled();
        return;
      }
      const res = await api.sendBroadcast(title.trim(), body.trim(), route, testUid.trim(), audience);
      setToast({
        message: res.test
          ? `TEST send delivered to ${res.sent} device${res.sent === 1 ? "" : "s"} of that account`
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
            In-app push (free) — send now or schedule; everyone, a test uid, or an audience by rules
          </p>
        </div>
        <Badge color="warning">{isTest ? "test uid" : rules.length ? "audience" : "all users"}</Badge>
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

            {/* When */}
            <div style={{ display: "flex", gap: 10, alignItems: "flex-end", flexWrap: "wrap" }}>
              <div>
                <div style={label}>When</div>
                <select value={when} onChange={e => { setWhen(e.target.value); setConfirming(false); }} style={{ ...inp, width: "auto", minWidth: 160 }}>
                  <option value="now">Send now</option>
                  <option value="later">Schedule (IST)</option>
                </select>
              </div>
              {when === "later" && (<>
                <div>
                  <div style={label}>Date &amp; time (IST)</div>
                  <input type="datetime-local" value={sendAtLocal} onChange={e => setSendAtLocal(e.target.value)} style={{ ...inp, width: "auto" }} />
                </div>
                <div>
                  <div style={label}>Repeat</div>
                  <select value={repeat} onChange={e => setRepeat(e.target.value)} style={{ ...inp, width: "auto", minWidth: 140 }}>
                    <option value="none">Once</option>
                    <option value="daily">Every day</option>
                    <option value="weekly">Every week</option>
                  </select>
                </div>
                {repeat !== "none" && (
                  <div>
                    <div style={label}>Ends on (optional)</div>
                    <input type="date" value={endsOn} onChange={e => setEndsOn(e.target.value)} style={{ ...inp, width: "auto" }} />
                  </div>
                )}
              </>)}
            </div>

            {/* Audience */}
            <div style={{ opacity: isTest ? 0.5 : 1 }}>
              <div style={label}>
                <span>Audience — {isTest ? "ignored while a test uid is set" : rules.length ? "users matching ALL rules" : "everyone"}</span>
              </div>
              <datalist id="notif-fields">
                {FIELDS.map(([f, l]) => <option key={f} value={f}>{l}</option>)}
              </datalist>
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {rules.map((r, i) => (
                  <div key={i} style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                    <input list="notif-fields" value={r.field} onChange={e => setRule(i, { field: e.target.value })}
                      placeholder="field (pick or type any)" aria-label="Field" style={{ ...inp, width: 220 }} disabled={isTest} />
                    <select value={r.op} onChange={e => setRule(i, { op: e.target.value })} aria-label="Condition"
                      style={{ ...inp, width: "auto", minWidth: 180 }} disabled={isTest}>
                      {OPS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                    </select>
                    {!NO_VALUE.has(r.op) && (
                      <input value={r.value} onChange={e => setRule(i, { value: e.target.value })} aria-label="Value"
                        placeholder={r.op.endsWith("_days") ? "days" : "value"} style={{ ...inp, width: 180 }} disabled={isTest} />
                    )}
                    <Btn size="xs" onClick={() => { setRules(rs => rs.filter((_, j) => j !== i)); setPreview(null); }} disabled={isTest} title="Remove rule">
                      <I.Trash size={12}/>
                    </Btn>
                  </div>
                ))}
                <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                  <Btn size="xs" disabled={isTest} onClick={() => { setRules(rs => [...rs, { field: "", op: "eq", value: "" }]); setPreview(null); }}>
                    <I.Plus size={12}/> Add rule
                  </Btn>
                  <Btn size="xs" disabled={isTest || !rulesOk || preview === "loading"} onClick={runPreview}>
                    {preview === "loading" ? "Counting…" : "Preview count"}
                  </Btn>
                  {preview && preview !== "loading" && (
                    <span style={{ fontSize: "0.74rem", color: t.text }}>
                      <b>{preview.matched}</b> users match · <b>{preview.with_devices}</b> can get a push
                    </span>
                  )}
                </div>
              </div>
            </div>

            <div>
              <div style={label}>Test send — deliver ONLY to this account: Firebase uid or phone number (leave empty for real broadcast)</div>
              <input value={testUid} onChange={e => setTestUid(e.target.value)}
                placeholder="uid or phone (9876543210) of your test account — always test first!"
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
                  <I.Send size={13}/> {when === "later" ? "Review & schedule" : "Review & send"}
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
                  ) : rules.length ? (
                    <>This goes to users where <b>{audience.map(ruleText).join(" AND ")}</b>.<br/></>
                  ) : (
                    <>This goes to <b>every user with notifications enabled</b>.<br/></>
                  )}
                  {when === "later"
                    ? <><b>{fmtIst(istIso(sendAtLocal))} IST</b>{repeat !== "none" ? `, then ${repeat === "daily" ? "every day" : "every week"}${endsOn ? ` until ${endsOn}` : ""}` : ""} (sent within 30 min of that time).<br/></>
                    : <>It goes out <b>now</b>.<br/></>}
                  <span style={{ color: t.textMuted }}>Tap opens <code style={{ color: t.accent }}>{route}</code>. There is no undo.</span>
                </div>
                <div style={{ display: "flex", gap: 8 }}>
                  <Btn onClick={() => setConfirming(false)} disabled={sending}>Cancel</Btn>
                  <Btn variant={testUid.trim() ? "primary" : "danger"} onClick={send} disabled={sending}>
                    {sending ? "Saving…" : when === "later" ? "Yes, schedule it" : testUid.trim() ? "Send test" : rules.length ? "Yes, send to this audience" : "Yes, send to all users"}
                  </Btn>
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Scheduled */}
        <div style={card}>
          <div style={{ ...cardHead, display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
            <span>Scheduled</span>
            <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <select value={schedStatus} onChange={e => setSchedStatus(e.target.value)} aria-label="Show"
                style={{ ...inp, width: "auto", padding: "4px 8px", fontSize: "0.72rem" }}>
                <option value="pending">Upcoming</option>
                <option value="sent">Finished</option>
                <option value="cancelled">Cancelled</option>
                <option value="expired">Missed</option>
              </select>
              <Btn size="xs" onClick={refreshScheduled}><I.Reset size={12}/> Refresh</Btn>
            </div>
          </div>
          <div style={{ overflowX: "auto" }}>
            {schedLoading ? (
              <div style={{ padding: 16, fontSize: "0.78rem", color: t.textMuted }}>Loading…</div>
            ) : scheduled.length === 0 ? (
              <div style={{ padding: 16, fontSize: "0.78rem", color: t.textMuted }}>Nothing here.</div>
            ) : (
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.76rem" }}>
                <thead>
                  <tr style={{ color: t.textFaint, textAlign: "left" }}>
                    {[schedStatus === "pending" ? "Next send (IST)" : "Was due (IST)", "Repeat", "Title", "Audience", "Last sent", ""].map(h => (
                      <th key={h} style={{ padding: "8px 16px", fontWeight: 600, borderBottom: `1px solid ${t.border}`, whiteSpace: "nowrap" }}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {scheduled.map(row => {
                    const last = (row.runs || [])[row.runs?.length - 1];
                    const td = { padding: "8px 16px", borderBottom: `1px solid ${t.border}` };
                    return (
                      <tr key={row.id} style={{ color: t.textSoft }}>
                        <td style={{ ...td, whiteSpace: "nowrap", color: t.textMuted }}>{fmtIst(row.send_at)}</td>
                        <td style={td}>{row.repeat && row.repeat !== "none" ? <Badge color="muted">{row.repeat}</Badge> : "once"}</td>
                        <td style={td} title={row.body}>{row.title}</td>
                        <td style={{ ...td, color: t.textMuted, fontSize: "0.7rem" }}>{audienceText(row)}</td>
                        <td style={{ ...td, whiteSpace: "nowrap", color: t.textMuted }}>
                          {last ? <>{fmtIst(last.sent_at)} · <Badge color="success">{last.sent_count}</Badge></> : row.sent_count != null ? <Badge color="success">{row.sent_count}</Badge> : "—"}
                        </td>
                        <td style={td}>
                          {row.status === "pending" && <Btn size="xs" variant="danger" onClick={() => cancelOne(row)}>Cancel</Btn>}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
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
                    {["When (IST)", "Title", "Opens", "Sent", "By"].map(h => (
                      <th key={h} style={{ padding: "8px 16px", fontWeight: 600, borderBottom: `1px solid ${t.border}`, whiteSpace: "nowrap" }}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {history.map(b => (
                    <tr key={b.id} style={{ color: t.textSoft }}>
                      <td style={{ padding: "8px 16px", borderBottom: `1px solid ${t.border}`, whiteSpace: "nowrap", color: t.textMuted }}>
                        {fmtIst(b.sent_at)}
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
