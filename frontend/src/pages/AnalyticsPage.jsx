// src/pages/AnalyticsPage.jsx
// Analytics dashboard — fetches real data from the RAG engine's analytics_service.
// Shows: total users, messages, scripture chunks per language, query volume over time.
// Data source: GET /admin/analytics via api.analytics().
import { useState, useEffect } from "react";
import { useTheme } from "../lib/theme.js";
import { Badge, Toast } from "../components/primitives.jsx";
import { api } from "../lib/api.js";

export default function AnalyticsPage() {
  const t = useTheme();
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [toast, setToast] = useState(null);

  useEffect(() => {
    (async () => {
      try {
        setData(await api.analytics());
      } catch (err) {
        setToast({ message: `Failed to load analytics: ${err.message}`, type: "error" });
      } finally {
        setLoading(false);
      }
    })();
  }, []);

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", overflow: "hidden" }}>
      {toast && <Toast {...toast} onClose={() => setToast(null)}/>}
      <div style={{ padding: "12px 20px", borderBottom: `1px solid ${t.border}`, background: t.bgAlt, flexShrink: 0 }}>
        <h2 style={{ fontSize: "1.05rem", fontWeight: 700, color: t.text, margin: 0, fontFamily: "'Instrument Serif',Georgia,serif" }}>Analytics</h2>
        <p style={{ fontSize: "0.66rem", color: t.textMuted, margin: "2px 0 0" }}>
          Real data from your Firestore — books, chunks, user queries
        </p>
      </div>

      <div style={{ flex: 1, overflowY: "auto", padding: 20 }}>
        {loading ? (
          <div style={{ color: t.textMuted, fontSize: "0.85rem" }}>Loading analytics…</div>
        ) : !data ? (
          <div style={{ color: t.error, fontSize: "0.85rem" }}>No data available.</div>
        ) : (
          <>
            {/* Stats */}
            <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 12, marginBottom: 20 }}>
              <StatCard label="Total books"   value={data.stats.total_books}   color={t.accent}/>
              <StatCard label="Total gods"    value={data.stats.total_gods}    color={t.accent2}/>
              <StatCard label="Total chunks"  value={data.stats.total_chunks.toLocaleString()} color={t.success}/>
              <StatCard label="Queries (7d)"  value={data.stats.total_queries_week} color={t.warning}/>
            </div>

            {/* Queries chart + Trending — side by side */}
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12, marginBottom: 20 }}>
              <div style={{ background: t.surface, border: `1px solid ${t.border}`, borderRadius: 12, padding: 16 }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
                  <h3 style={{ fontSize: "0.82rem", fontWeight: 600, color: t.text, margin: 0 }}>Queries — Last 7 Days</h3>
                  <Badge color={data.queries_per_day.source === "chat_sessions" ? "success" : "muted"}>
                    {data.queries_per_day.source === "chat_sessions" ? "live" : "no data"}
                  </Badge>
                </div>
                <QueriesChart data={data.queries_per_day}/>
              </div>

              <div style={{ background: t.surface, border: `1px solid ${t.border}`, borderRadius: 12, overflow: "hidden" }}>
                <div style={{ padding: "12px 16px", borderBottom: `1px solid ${t.border}`, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <h3 style={{ fontSize: "0.82rem", fontWeight: 600, color: t.text, margin: 0 }}>Trending Queries (30d)</h3>
                  <Badge color={data.trending.length > 0 ? "success" : "muted"}>
                    {data.trending.length > 0 ? `${data.trending.length}` : "none"}
                  </Badge>
                </div>
                {data.trending.length === 0 ? (
                  <div style={{ padding: 24, fontSize: "0.76rem", color: t.textMuted, textAlign: "center" }}>
                    No user queries logged yet. Trending queries will appear here once chat_sessions are populated.
                  </div>
                ) : data.trending.map((q, i) => (
                  <div key={i} style={{ display: "flex", alignItems: "center", gap: 10, padding: "9px 16px", borderBottom: `1px solid ${t.border}`, fontSize: "0.78rem" }}>
                    <span style={{ color: t.textFaint, fontWeight: 600, width: 22, fontSize: "0.7rem" }}>#{i + 1}</span>
                    <span style={{ flex: 1, color: t.text, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{q.text}</span>
                    <Badge color={q.language === "hi" ? "accent" : "accent2"}>{q.language}</Badge>
                    <span style={{ color: t.textMuted, fontSize: "0.74rem", fontFamily: "'DM Mono',monospace" }}>{q.count}</span>
                  </div>
                ))}
              </div>
            </div>

            {/* Scripture breakdown */}
            <div style={{ background: t.surface, border: `1px solid ${t.border}`, borderRadius: 12, overflow: "hidden" }}>
              <div style={{ padding: "12px 16px", borderBottom: `1px solid ${t.border}` }}>
                <h3 style={{ fontSize: "0.82rem", fontWeight: 600, color: t.text, margin: 0 }}>Scripture Breakdown</h3>
                <p style={{ fontSize: "0.66rem", color: t.textMuted, margin: "2px 0 0" }}>
                  Chunks counted directly from the chunks collection — per-language accurate
                </p>
              </div>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 2fr 100px", padding: "9px 16px", borderBottom: `1px solid ${t.border}`, fontSize: "0.62rem", color: t.textMuted, textTransform: "uppercase", letterSpacing: "0.06em", fontWeight: 600 }}>
                <span>God</span><span>Book</span><span>Languages (chunks)</span><span>Total</span>
              </div>
              {(data.scriptures_summary || []).map((b, i) => (
                <div key={i} style={{ display: "grid", gridTemplateColumns: "1fr 1fr 2fr 100px", padding: "10px 16px", borderBottom: `1px solid ${t.border}`, alignItems: "center", fontSize: "0.78rem" }}>
                  <span style={{ color: t.text, fontWeight: 500 }}>{b.god}</span>
                  <span style={{ color: t.textSoft }}>{b.book}</span>
                  <span style={{ color: t.textSoft, fontFamily: "'DM Mono',monospace", fontSize: "0.74rem" }}>
                    {Object.entries(b.languages).map(([lang, count]) => `${lang} (${count})`).join(", ")}
                  </span>
                  <span style={{ color: t.accent, fontFamily: "'DM Mono',monospace", fontWeight: 600 }}>{b.total_chunks}</span>
                </div>
              ))}
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function StatCard({ label, value, color }) {
  const t = useTheme();
  return (
    <div style={{ background: t.surface, border: `1px solid ${t.border}`, borderRadius: 12, padding: 16 }}>
      <div style={{ fontSize: "0.66rem", color: t.textMuted, textTransform: "uppercase", letterSpacing: "0.06em", fontWeight: 600, marginBottom: 6 }}>{label}</div>
      <div style={{ fontSize: "1.6rem", fontWeight: 700, color, fontFamily: "'DM Mono',monospace" }}>{value}</div>
    </div>
  );
}

function QueriesChart({ data }) {
  const t = useTheme();
  const counts = data.counts || [];
  const labels = data.days || [];
  const max = Math.max(1, ...counts);

  return (
    <div>
      <div style={{ display: "flex", alignItems: "flex-end", gap: 6, height: 120, padding: "0 4px" }}>
        {counts.map((c, i) => {
          const h = (c / max) * 100;
          return (
            <div key={i} style={{ flex: 1, display: "flex", flexDirection: "column", alignItems: "center", gap: 4 }}>
              <div style={{ fontSize: "0.58rem", color: t.textMuted, fontFamily: "'DM Mono',monospace", marginBottom: 2 }}>{c}</div>
              <div style={{
                width: "100%", height: `${h}%`, minHeight: c > 0 ? 2 : 0,
                background: `linear-gradient(to top, ${t.accent2}33, ${t.accent2}88)`,
                borderRadius: "3px 3px 0 0",
              }}/>
              <span style={{ fontSize: "0.58rem", color: t.textFaint }}>{labels[i] || "?"}</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}
