// src/pages/FeedbackPage.jsx
// User-feedback triage page for the dev team.
// Lists feedback submissions newest-first, supports filtering by phone or
// triage status, and lets devs toggle two flags per item:
//   • noted  — "we've seen and triaged this"
//   • fixed  — "this is resolved"
// Toggles are independent so an item can be "noted but not yet fixed".
// Data source: rag-engine /admin/api/feedback (see app/routers/feedback.py).
import { useEffect, useState, useCallback } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { Btn, Badge, Toast, Toggle } from "../components/primitives.jsx";
import { api } from "../lib/api.js";

// The in-app pop-up's rating (rag #191).
const RATINGS = { 1: "Bad", 2: "Okay", 3: "Good", 4: "Love it" };

const STATUS_TABS = [
  { id: "all",   label: "All"    },
  { id: "new",   label: "New"    },
  { id: "noted", label: "Noted"  },
  { id: "fixed", label: "Fixed"  },
];

// Render a server ISO timestamp as a compact "May 26, 14:32" string. Falls
// back to the raw value if parsing fails so we don't hide data on a bad row.
function fmtTime(iso) {
  if (!iso) return "";
  try {
    const d = new Date(iso);
    return d.toLocaleString(undefined, {
      month: "short", day: "numeric",
      hour: "2-digit", minute: "2-digit", hour12: false,
    });
  } catch { return String(iso); }
}

export default function FeedbackPage() {
  const t = useTheme();
  const [items, setItems]       = useState([]);
  const [loading, setLoading]   = useState(true);
  const [toast, setToast]       = useState(null);

  // Filter state — phone search is mutually exclusive with the status tab
  // (the server enforces this; we keep the UI honest).
  const [phoneQuery, setPhoneQuery] = useState("");
  const [phone,      setPhone]      = useState("");      // applied filter
  const [status,     setStatus]     = useState("all");

  // Pagination cursor — null/empty means we're at the end.
  const [cursor, setCursor]   = useState(null);
  const [hasMore, setHasMore] = useState(false);

  const load = useCallback(async (opts = {}) => {
    setLoading(true);
    try {
      const r = await api.listFeedback({
        phone:  opts.phone  ?? phone,
        status: opts.status ?? status,
        cursor: opts.cursor || "",
        limit:  50,
      });
      if (opts.cursor) {
        setItems(prev => [...prev, ...(r.items || [])]);
      } else {
        setItems(r.items || []);
      }
      setCursor(r.next_cursor || null);
      setHasMore(Boolean(r.next_cursor));
    } catch (err) {
      setToast({ message: err.message || "Failed to load feedback", type: "error" });
    } finally {
      setLoading(false);
    }
  }, [phone, status]);

  // Initial load + reload whenever filters change.
  useEffect(() => { load({ cursor: "" }); /* eslint-disable-line react-hooks/exhaustive-deps */ }, [phone, status]);

  const applyPhone = () => {
    const next = phoneQuery.trim();
    setPhone(next);
    if (next) setStatus("all"); // server enforces exclusivity
  };

  const clearPhone = () => {
    setPhoneQuery("");
    setPhone("");
  };

  // Optimistic toggle — flip locally for instant feedback, roll back on failure.
  const toggleFlag = async (id, field, nextValue) => {
    setItems(prev => prev.map(it => it.id === id ? { ...it, [field]: nextValue } : it));
    try {
      await api.patchFeedback(id, { [field]: nextValue });
    } catch (err) {
      // Roll back
      setItems(prev => prev.map(it => it.id === id ? { ...it, [field]: !nextValue } : it));
      setToast({ message: `Couldn't update: ${err.message}`, type: "error" });
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", overflow: "hidden" }}>
      {toast && <Toast {...toast} onClose={() => setToast(null)}/>}

      {/* ── Header ─────────────────────────────────────────────────────────── */}
      <div style={{ padding: "12px 20px", borderBottom: `1px solid ${t.border}`, background: t.bgAlt, flexShrink: 0 }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 10 }}>
          <div>
            <h2 style={{ fontSize: "1.05rem", fontWeight: 700, color: t.text, margin: 0, fontFamily: "'Instrument Serif',Georgia,serif" }}>
              User Feedback
            </h2>
            <p style={{ fontSize: "0.66rem", color: t.textMuted, margin: "2px 0 0" }}>
              Submissions from the mobile app — toggle <em>noted</em> when triaged, <em>fixed</em> when resolved.
            </p>
          </div>
          <Btn variant="default" onClick={() => load({ cursor: "" })} title="Reload">
            <I.Reset size={13}/> Refresh
          </Btn>
        </div>

        {/* Filter row */}
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
          {/* Status tabs — only meaningful when no phone filter is active */}
          <div style={{ display: "flex", gap: 4 }}>
            {STATUS_TABS.map(tab => (
              <Btn
                key={tab.id}
                variant="ghost"
                size="xs"
                active={!phone && status === tab.id}
                disabled={Boolean(phone)}
                onClick={() => setStatus(tab.id)}
              >
                {tab.label}
              </Btn>
            ))}
          </div>

          <div style={{ flex: 1 }} />

          {/* Phone search — exact match, server-side */}
          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <input
              value={phoneQuery}
              onChange={(e) => setPhoneQuery(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") applyPhone(); }}
              placeholder="Search by phone (+9198…)"
              style={{
                background: t.surface, border: `1px solid ${t.border}`, borderRadius: 7,
                padding: "6px 10px", color: t.text, fontSize: "0.78rem", fontFamily: "inherit",
                width: 220, outline: "none",
              }}
            />
            <Btn variant="primary" size="xs" onClick={applyPhone}>Search</Btn>
            {phone && <Btn variant="default" size="xs" onClick={clearPhone}>Clear</Btn>}
          </div>
        </div>
      </div>

      {/* ── List ───────────────────────────────────────────────────────────── */}
      <div style={{ flex: 1, overflowY: "auto", padding: 20 }}>
        {loading && items.length === 0 ? (
          <div style={{ color: t.textMuted, fontSize: "0.85rem" }}>Loading…</div>
        ) : items.length === 0 ? (
          <div style={{ color: t.textMuted, fontSize: "0.85rem", padding: "40px 0", textAlign: "center" }}>
            No feedback {phone ? `from ${phone}` : status !== "all" ? `with status "${status}"` : "yet"}.
          </div>
        ) : (
          <div style={{ background: t.surface, border: `1px solid ${t.border}`, borderRadius: 12, overflow: "hidden" }}>
            {/* Column headers */}
            <div style={{
              display: "grid",
              gridTemplateColumns: "120px 150px minmax(0, 1fr) 110px 90px 90px",
              padding: "10px 16px", borderBottom: `1px solid ${t.border}`,
              fontSize: "0.66rem", color: t.textMuted, textTransform: "uppercase",
              letterSpacing: "0.06em", fontWeight: 600, gap: 12,
            }}>
              <span>When</span>
              <span>Phone / User</span>
              <span>Feedback</span>
              <span>Screen · Ver</span>
              <span style={{ textAlign: "center" }}>Noted</span>
              <span style={{ textAlign: "center" }}>Fixed</span>
            </div>

            {items.map(it => (
              <div key={it.id} style={{
                display: "grid",
                gridTemplateColumns: "120px 150px minmax(0, 1fr) 110px 90px 90px",
                padding: "12px 16px", borderBottom: `1px solid ${t.border}`,
                alignItems: "flex-start", fontSize: "0.82rem", gap: 12,
              }}>
                {/* When */}
                <span style={{ color: t.textMuted, fontSize: "0.72rem", fontFamily: "'DM Mono',monospace", lineHeight: 1.5 }}>
                  {fmtTime(it.created_at)}
                </span>

                {/* Phone / User — phone is the searchable handle, uid for fallback */}
                <div style={{ display: "flex", flexDirection: "column", gap: 2, minWidth: 0 }}>
                  <span style={{ color: t.text, fontWeight: 500, fontFamily: "'DM Mono',monospace", fontSize: "0.76rem", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {it.phone || <span style={{ color: t.textFaint }}>—</span>}
                  </span>
                  <span style={{ color: t.textFaint, fontSize: "0.62rem", fontFamily: "'DM Mono',monospace", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {it.uid || ""}
                  </span>
                </div>

                {/* Message body — full-width, wraps naturally; pop-up answers under it */}
                <div style={{ color: t.textSoft, lineHeight: 1.5, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
                  {it.message}
                  {(it.rating || it.recommend) && (
                    <div style={{ color: t.text, fontWeight: 600, fontSize: "0.76rem" }}>
                      {[it.rating && RATINGS[it.rating], it.recommend && `Recommend: ${it.recommend}`,
                        it.day && `day ${it.day}`].filter(Boolean).join(" · ")}
                    </div>
                  )}
                  {[["Liked", it.liked], ["Didn't like", it.disliked], ["Add", it.to_add]]
                    .filter(([, v]) => v)
                    .map(([k, v]) => <div key={k}><span style={{ color: t.textMuted }}>{k}: </span>{v}</div>)}
                </div>

                {/* Screen · App version · Platform */}
                <div style={{ display: "flex", flexDirection: "column", gap: 2, fontSize: "0.7rem" }}>
                  <span style={{ color: t.textSoft, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {it.screen || <span style={{ color: t.textFaint }}>—</span>}
                  </span>
                  <span style={{ color: t.textFaint }}>
                    {(it.app_version || "?")}{it.platform ? ` · ${it.platform}` : ""}
                  </span>
                </div>

                {/* Two independent toggles */}
                <div style={{ display: "flex", justifyContent: "center", paddingTop: 2 }}>
                  <Toggle on={Boolean(it.noted)} onChange={(v) => toggleFlag(it.id, "noted", v)} />
                </div>
                <div style={{ display: "flex", justifyContent: "center", paddingTop: 2 }}>
                  <Toggle on={Boolean(it.fixed)} onChange={(v) => toggleFlag(it.id, "fixed", v)} />
                </div>
              </div>
            ))}
          </div>
        )}

        {/* Cursor pagination — page size is 50, so this only appears on large lists */}
        {hasMore && !loading && (
          <div style={{ display: "flex", justifyContent: "center", marginTop: 16 }}>
            <Btn variant="default" onClick={() => load({ cursor })}>Load more</Btn>
          </div>
        )}

        {/* Quick summary chip — useful when triaging a busy day */}
        {!loading && items.length > 0 && (
          <div style={{ marginTop: 16, display: "flex", gap: 8, justifyContent: "flex-end" }}>
            <Badge color="muted">{items.length} shown</Badge>
            {(() => {
              const nNoted = items.filter(i => i.noted && !i.fixed).length;
              const nFixed = items.filter(i => i.fixed).length;
              const nNew   = items.filter(i => !i.noted && !i.fixed).length;
              return (
                <>
                  {nNew   > 0 && <Badge color="warning">{nNew} new</Badge>}
                  {nNoted > 0 && <Badge color="accent2">{nNoted} noted</Badge>}
                  {nFixed > 0 && <Badge color="success">{nFixed} fixed</Badge>}
                </>
              );
            })()}
          </div>
        )}
      </div>
    </div>
  );
}
