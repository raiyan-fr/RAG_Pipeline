// src/pages/ClientsPage.jsx
// Client management page — lists tenants/clients using the RAG system.
// Currently skeleton: data comes from the backend but actions (add/remove client)
// are not fully wired. Visible only to SUPER_ADMIN.
import { useState, useEffect } from "react";
import { useTheme } from "../lib/theme.js";
import { I } from "../lib/icons.jsx";
import { Btn, Badge, Toast } from "../components/primitives.jsx";
import { api } from "../lib/api.js";

export default function ClientsPage() {
  const t = useTheme();
  const [clients, setClients] = useState([]);
  const [loading, setLoading] = useState(true);
  const [toast, setToast] = useState(null);
  const [note, setNote] = useState("");

  useEffect(() => {
    (async () => {
      try {
        const r = await api.listClients();
        setClients(r.clients || []);
        setNote(r.note || "");
      } catch (err) {
        setToast({ message: err.message, type: "error" });
      } finally { setLoading(false); }
    })();
  }, []);

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", overflow: "hidden" }}>
      {toast && <Toast {...toast} onClose={() => setToast(null)}/>}
      <div style={{ padding: "12px 20px", borderBottom: `1px solid ${t.border}`, background: t.bgAlt, flexShrink: 0, display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <div>
          <h2 style={{ fontSize: "1.05rem", fontWeight: 700, color: t.text, margin: 0, fontFamily: "'Instrument Serif',Georgia,serif" }}>API Clients</h2>
          <p style={{ fontSize: "0.66rem", color: t.textMuted, margin: "2px 0 0" }}>Manage buyers, subscriptions, usage</p>
        </div>
        <Btn variant="primary" onClick={() => setToast({ message: "Client creation ships with Tier 2/3 — requires clients Firestore collection", type: "info" })}>
          <I.Plus size={14}/> Add Client
        </Btn>
      </div>

      <div style={{ flex: 1, overflowY: "auto", padding: 20 }}>
        {note && (
          <div style={{ marginBottom: 16, padding: 10, background: t.surface2, border: `1px dashed ${t.warning}`, borderRadius: 8, fontSize: "0.72rem", color: t.textMuted }}>
            <strong style={{ color: t.warning }}>⚠ Skeleton:</strong> {note}
          </div>
        )}

        {loading ? (
          <div style={{ color: t.textMuted, fontSize: "0.85rem" }}>Loading…</div>
        ) : (
          <div style={{ background: t.surface, border: `1px solid ${t.border}`, borderRadius: 12, overflow: "hidden" }}>
            <div style={{ display: "grid", gridTemplateColumns: "2fr 2fr 1fr 1fr 80px 90px", padding: "10px 16px", borderBottom: `1px solid ${t.border}`, fontSize: "0.66rem", color: t.textMuted, textTransform: "uppercase", letterSpacing: "0.06em", fontWeight: 600 }}>
              <span>Client</span><span>Email</span><span>Plan</span><span>Queries</span><span>Status</span><span>Since</span>
            </div>
            {clients.map(c => (
              <div key={c.id} style={{ display: "grid", gridTemplateColumns: "2fr 2fr 1fr 1fr 80px 90px", padding: "11px 16px", borderBottom: `1px solid ${t.border}`, alignItems: "center", fontSize: "0.82rem", cursor: "pointer" }}>
                <span style={{ color: t.text, fontWeight: 500 }}>{c.name} {c.is_mock && <Badge color="warning">mock</Badge>}</span>
                <span style={{ color: t.textSoft }}>{c.email}</span>
                <Badge color={c.plan === "Enterprise" ? "accent" : c.plan === "Pro" ? "accent2" : "muted"}>{c.plan}</Badge>
                <span style={{ color: t.textSoft, fontFamily: "'DM Mono',monospace" }}>{c.queries}</span>
                <Badge color="success">{c.status}</Badge>
                <span style={{ color: t.textMuted, fontSize: "0.72rem" }}>{c.since}</span>
              </div>
            ))}
          </div>
        )}

        <div style={{ marginTop: 20, padding: 16, background: t.surface2, border: `1px solid ${t.border}`, borderRadius: 10, fontSize: "0.75rem", color: t.textSoft, lineHeight: 1.6 }}>
          <strong style={{ color: t.textSoft }}>Tier 2/3 roadmap for this page:</strong>
          <ul style={{ margin: "6px 0 0 18px", color: t.textMuted }}>
            <li>Real <code>clients</code> Firestore collection with org name, plan, rate limits</li>
            <li>Client-scoped data isolation (client A can't see client B's scriptures)</li>
            <li>Usage metering per client (queries/day, chunks stored, retention)</li>
            <li>Stripe integration for subscription billing</li>
            <li>Per-client API keys linked to a <code>client_id</code></li>
          </ul>
        </div>
      </div>
    </div>
  );
}