import { useCallback, useEffect, useMemo, useState } from "react";
import { buildApiUrl } from "../../config";
import { authFetch } from "../../utils/api";
import { confirmAction, notify } from "../../utils/notify";
import "./PublishersPage.css";

// River sampling (2026-12-05): publishers send open traffic to the router link,
// Torpedo profiles and routes it, and a publisher is paid per complete the
// client accepts once the project is reconciled. Backend: routers/river.py.

const CURRENCIES = ["USD", "INR", "GBP", "EUR", "AUD", "CAD", "SGD", "AED"];
const STATUS_LABEL = { held: "Pending", approved: "Approved", rejected: "Rejected", paid: "Paid" };

const money = (cents, cur = "USD") => {
  try {
    return new Intl.NumberFormat(undefined, { style: "currency", currency: cur }).format((cents || 0) / 100);
  } catch {
    return `${((cents || 0) / 100).toFixed(2)} ${cur}`;
  }
};
const pct = (v) => (v == null ? "—" : `${(v * 100).toFixed(1)}%`);
const toMajor = (cents) => ((cents || 0) / 100).toFixed(2);
const toCents = (major) => Math.round(parseFloat(major || "0") * 100);

async function api(path, options = {}) {
  const res = await authFetch(buildApiUrl(path), {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || `Request failed (${res.status})`);
  return body;
}

function copy(text, what) {
  navigator.clipboard?.writeText(text).then(
    () => notify(`${what} copied`, "success"),
    () => notify(`Could not copy the ${what.toLowerCase()}`, "error"),
  );
}

function SettingsModal({ publisher, onClose, onSaved }) {
  const s = publisher.settings || {};
  const [form, setForm] = useState({
    currency: s.currency || "USD",
    defaultPayout: toMajor(s.defaultPayoutCents),
    countryRates: (s.countryRates || []).map((r) => ({ country: r.country, payout: toMajor(r.payoutCents) })),
    postbackUrl: s.postbackUrl || "",
    postbackEnabled: !!s.postbackEnabled,
    postbackEvents: s.postbackEvents || ["approved"],
    panelOffer: s.panelOffer !== false,
    panelSlug: s.panelSlug || "",
  });
  const [saving, setSaving] = useState(false);
  const set = (patch) => setForm((f) => ({ ...f, ...patch }));
  const setRate = (i, patch) =>
    set({ countryRates: form.countryRates.map((r, j) => (j === i ? { ...r, ...patch } : r)) });

  const save = async () => {
    setSaving(true);
    try {
      const saved = await api(`/api/river/publishers/${encodeURIComponent(publisher.vid)}`, {
        method: "PUT",
        body: JSON.stringify({
          currency: form.currency,
          defaultPayoutCents: toCents(form.defaultPayout),
          countryRates: form.countryRates
            .filter((r) => r.country.trim())
            .map((r) => ({ country: r.country.trim().toUpperCase(), payoutCents: toCents(r.payout) })),
          postbackUrl: form.postbackUrl.trim(),
          postbackEnabled: form.postbackEnabled,
          postbackEvents: form.postbackEvents,
          panelOffer: form.panelOffer,
          panelSlug: form.panelSlug.trim(),
        }),
      });
      notify("Publisher saved", "success");
      onSaved(saved);
    } catch (e) {
      notify(e.message, "error");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="pub-modal-backdrop" onClick={onClose}>
      <div className="pub-modal" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Publisher settings">
        <h2>{publisher.vendorName}</h2>
        <p className="pub-muted">Paid per complete the client accepts, after the project is reconciled.</p>

        <div className="pub-grid2">
          <label>
            Currency
            <select value={form.currency} onChange={(e) => set({ currency: e.target.value })}>
              {CURRENCIES.map((c) => <option key={c}>{c}</option>)}
            </select>
          </label>
          <label>
            Payout per complete (any country)
            <input type="number" min="0" step="0.01" value={form.defaultPayout}
                   onChange={(e) => set({ defaultPayout: e.target.value })} />
          </label>
        </div>

        <h3>Country rates</h3>
        {form.countryRates.map((r, i) => (
          <div className="pub-rate-row" key={i}>
            <input placeholder="US" maxLength={2} value={r.country}
                   onChange={(e) => setRate(i, { country: e.target.value.toUpperCase() })} />
            <input type="number" min="0" step="0.01" value={r.payout}
                   onChange={(e) => setRate(i, { payout: e.target.value })} />
            <button type="button" className="pub-link-btn"
                    onClick={() => set({ countryRates: form.countryRates.filter((_, j) => j !== i) })}>Remove</button>
          </div>
        ))}
        <button type="button" className="pub-link-btn"
                onClick={() => set({ countryRates: [...form.countryRates, { country: "", payout: form.defaultPayout }] })}>
          + Add country
        </button>

        <h3>Postback</h3>
        <label>
          URL (tokens: {"{CLICK_ID} {EVENT} {PAYOUT} {CURRENCY} {TXN_ID}"})
          <input placeholder="https://publisher.example/pb?click={CLICK_ID}&event={EVENT}&amount={PAYOUT}"
                 value={form.postbackUrl} onChange={(e) => set({ postbackUrl: e.target.value })} />
        </label>
        <label className="pub-check">
          <input type="checkbox" checked={form.postbackEnabled}
                 onChange={(e) => set({ postbackEnabled: e.target.checked })} />
          Send postbacks
        </label>
        <div className="pub-events">
          {[["complete", "At complete"], ["approved", "When approved (reconciled)"], ["rejected", "When rejected"]].map(([ev, label]) => (
            <label className="pub-check" key={ev}>
              <input type="checkbox" checked={form.postbackEvents.includes(ev)}
                     onChange={(e) => set({ postbackEvents: e.target.checked
                       ? [...form.postbackEvents, ev] : form.postbackEvents.filter((x) => x !== ev) })} />
              {label}
            </label>
          ))}
          <p className="pub-muted">CPA networks bill on every postback. Keep "When approved" only unless the
            network reads {"{EVENT}"}; otherwise it bills completes the client later rejects.</p>
        </div>

        <h3>Visitors no survey fits</h3>
        <label className="pub-check">
          <input type="checkbox" checked={form.panelOffer} onChange={(e) => set({ panelOffer: e.target.checked })} />
          Offer Panel membership instead of the terminate URL
        </label>
        <label>
          Panel supplier slug (from the Panel's Suppliers page)
          <input placeholder="dailyquiz" value={form.panelSlug} onChange={(e) => set({ panelSlug: e.target.value })} />
        </label>

        <div className="pub-modal-actions">
          <button type="button" className="pub-btn-ghost" onClick={onClose}>Cancel</button>
          <button type="button" className="pub-btn" disabled={saving} onClick={save}>
            {saving ? "Saving…" : "Save"}
          </button>
        </div>
      </div>
    </div>
  );
}

function PayoutsTab({ publishers }) {
  const [rows, setRows] = useState([]);
  const [vid, setVid] = useState("");
  const [status, setStatus] = useState("");
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const q = new URLSearchParams();
      if (vid) q.set("vid", vid);
      if (status) q.set("status", status);
      const data = await api(`/api/river/payouts?${q.toString()}`);
      setRows(data.payouts || []);
    } catch (e) {
      notify(e.message, "error");
    } finally {
      setLoading(false);
    }
  }, [vid, status]);

  useEffect(() => { load(); }, [load]);

  return (
    <div className="pub-card">
      <div className="pub-toolbar">
        <select value={vid} onChange={(e) => setVid(e.target.value)}>
          <option value="">All publishers</option>
          {publishers.map((p) => <option key={p.vid} value={p.vid}>{p.vendorName}</option>)}
        </select>
        <select value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">All statuses</option>
          {Object.entries(STATUS_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </div>
      {loading ? <p className="pub-muted">Loading…</p> : rows.length === 0 ? (
        <p className="pub-muted">No completes yet.</p>
      ) : (
        <table className="pub-table">
          <thead>
            <tr><th>Completed</th><th>Publisher</th><th>Survey</th><th>Country</th>
              <th className="n">Payout</th><th>Status</th><th>Postback</th></tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const last = (r.postbacks || []).slice(-1)[0];
              return (
                <tr key={r._id}>
                  <td>{r.completedAt ? new Date(r.completedAt).toLocaleString() : "—"}</td>
                  <td>{r.publisher}</td>
                  <td>{r.surveyNo}{r.routingAttempt > 1 ? ` (try ${r.routingAttempt})` : ""}</td>
                  <td>{r.country}</td>
                  <td className="n">{money(r.payoutCents, r.currency)}</td>
                  <td><span className={`pub-pill pub-${r.status}`}>{STATUS_LABEL[r.status] || r.status}</span></td>
                  <td>{last ? `${last.event}: ${last.status}` : "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}

export default function PublishersPage() {
  const [tab, setTab] = useState("publishers");
  const [publishers, setPublishers] = useState([]);
  const [vendors, setVendors] = useState([]);
  const [loading, setLoading] = useState(false);
  const [editing, setEditing] = useState(null);
  const [adding, setAdding] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [pubs, all] = await Promise.all([
        api("/api/river/publishers"),
        api("/vendors/").catch(() => []),
      ]);
      setPublishers(pubs.publishers || []);
      setVendors(Array.isArray(all) ? all : all.vendors || []);
    } catch (e) {
      notify(e.message, "error");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const candidates = useMemo(() => {
    const pubVids = new Set(publishers.map((p) => String(p.vid)));
    return vendors
      .filter((v) => v.vid && !pubVids.has(String(v.vid)))
      .sort((a, b) => String(a.vendorName || "").localeCompare(String(b.vendorName || "")));
  }, [vendors, publishers]);

  const togglePause = async (p) => {
    const pausing = !p.settings.paused;
    if (pausing && !(await confirmAction(`Pause ${p.vendorName}? Its visitors will be turned away.`))) return;
    try {
      await api(`/api/river/publishers/${encodeURIComponent(p.vid)}/pause`, {
        method: "POST", body: JSON.stringify({ paused: pausing }),
      });
      load();
    } catch (e) { notify(e.message, "error"); }
  };

  const markPaid = async (p) => {
    const payable = p.stats?.payableCents || 0;
    if (!payable) return notify("Nothing approved to pay yet", "info");
    const reference = window.prompt(`Payment reference for ${money(payable, p.settings.currency)} to ${p.vendorName}`);
    if (!reference) return;
    try {
      const out = await api("/api/river/payouts/mark-paid", {
        method: "POST", body: JSON.stringify({ vid: p.vid, reference }),
      });
      notify(`${out.markedPaid} completes marked paid`, "success");
      load();
    } catch (e) { notify(e.message, "error"); }
  };

  const reconcile = async () => {
    try {
      const out = await api("/api/river/reconcile", { method: "POST" });
      notify(`Approved ${out.approved}, rejected ${out.rejected}, still pending ${out.stillHeld}` +
        (out.paused?.length ? ` · paused: ${out.paused.join(", ")}` : ""), "success");
      load();
    } catch (e) { notify(e.message, "error"); }
  };

  const startAdding = () => {
    const v = vendors.find((x) => String(x.vid) === adding);
    if (v) setEditing({ vid: String(v.vid), vendorName: v.vendorName, settings: {} });
  };

  return (
    <div className="pub-page">
      <div className="pub-header">
        <div>
          <h1>Publishers</h1>
          <p className="pub-muted">River sampling: open traffic, profiled and routed by Torpedo, paid per accepted complete.</p>
        </div>
        <div className="pub-header-actions">
          <button type="button" className="pub-btn-ghost" onClick={reconcile}>Reconcile now</button>
          <button type="button" className="pub-btn-ghost" onClick={load} disabled={loading}>Refresh</button>
        </div>
      </div>

      <div className="pub-tabs" role="tablist">
        <button role="tab" aria-selected={tab === "publishers"} className={tab === "publishers" ? "on" : ""}
                onClick={() => setTab("publishers")}>Publishers</button>
        <button role="tab" aria-selected={tab === "payouts"} className={tab === "payouts" ? "on" : ""}
                onClick={() => setTab("payouts")}>Payouts</button>
      </div>

      {tab === "payouts" ? <PayoutsTab publishers={publishers} /> : (
        <>
          <div className="pub-card pub-toolbar">
            <select value={adding} onChange={(e) => setAdding(e.target.value)} aria-label="Vendor to make a publisher">
              <option value="">Make an existing vendor a publisher…</option>
              {candidates.map((v) => <option key={v.vid} value={String(v.vid)}>{v.vendorName} ({v.vid})</option>)}
            </select>
            <button type="button" className="pub-btn" disabled={!adding} onClick={startAdding}>Set up</button>
          </div>

          <div className="pub-card">
            {loading && publishers.length === 0 ? <p className="pub-muted">Loading…</p> : publishers.length === 0 ? (
              <p className="pub-muted">No publishers yet. Create the vendor on the Vendors page, then set it up here.</p>
            ) : (
              <table className="pub-table">
                <thead>
                  <tr><th>Publisher</th><th className="n">Visits (30d)</th><th className="n">Completes</th>
                    <th className="n">Visit → complete</th><th className="n">Pending</th><th className="n">Payable</th>
                    <th className="n">Client rejects</th><th>Links</th><th /></tr>
                </thead>
                <tbody>
                  {publishers.map((p) => {
                    const s = p.stats || {};
                    const cur = p.settings.currency;
                    return (
                      <tr key={p.vid}>
                        <td>
                          <b>{p.vendorName}</b> <span className="pub-muted">#{p.vid}</span>
                          {p.settings.paused && <div className="pub-paused" title={p.settings.pausedReason}>Paused · {p.settings.pausedReason}</div>}
                        </td>
                        <td className="n">{s.visits ?? "—"}</td>
                        <td className="n">{s.completes ?? "—"}</td>
                        <td className="n">{pct(s.conversionRate)}</td>
                        <td className="n">{money(s.pendingCents, cur)}</td>
                        <td className="n">{money(s.payableCents, cur)}</td>
                        <td className="n">{pct(s.rejectRate)}</td>
                        <td>
                          <button type="button" className="pub-link-btn" onClick={() => copy(p.entryLink, "Entry link")}>Entry link</button>
                          {" · "}
                          <button type="button" className="pub-link-btn" onClick={() => copy(p.dashboardLink, "Report link")}>Report link</button>
                        </td>
                        <td className="pub-actions">
                          <button type="button" className="pub-link-btn" onClick={() => setEditing(p)}>Edit</button>
                          <button type="button" className="pub-link-btn" onClick={() => markPaid(p)}>Mark paid</button>
                          <button type="button" className="pub-link-btn" onClick={() => togglePause(p)}>
                            {p.settings.paused ? "Resume" : "Pause"}
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>
          <p className="pub-muted pub-foot">
            Give the publisher its entry link with <code>CLICK_ID</code> replaced by its click-id macro. Completes stay
            pending until the project is closed, then become payable unless the client rejected them. A publisher whose
            client reject rate goes over the limit is paused automatically.
          </p>
        </>
      )}

      {editing && (
        <SettingsModal publisher={editing} onClose={() => setEditing(null)}
                       onSaved={() => { setEditing(null); setAdding(""); load(); }} />
      )}
    </div>
  );
}
