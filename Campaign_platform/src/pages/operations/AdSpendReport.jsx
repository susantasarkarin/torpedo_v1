import { useCallback, useEffect, useState } from "react";
import { buildApiUrl } from "../../config";
import { authFetch } from "../../utils/api";
import { notify } from "../../utils/notify";

// Ad Traffic stage 5 (2026-12-05): spend entered by hand per day / source / campaign,
// and the funnel + cost per complete it buys. Backend: routers/ad_traffic.py, services/ad_report.py.

async function api(path, options = {}) {
  const res = await authFetch(buildApiUrl(path), {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || `Request failed (${res.status})`);
  return body;
}

// India day as YYYY-MM-DD (reports are bucketed in Asia/Kolkata)
function istDay(offsetDays = 0) {
  const d = new Date(Date.now() + 5.5 * 3600 * 1000 + offsetDays * 86400 * 1000);
  return d.toISOString().slice(0, 10);
}

const SYMBOL = { INR: "₹", USD: "$", GBP: "£" };

export default function AdSpendReport({ sources }) {
  const [range, setRange] = useState({ from: istDay(-6), to: istDay(0) });
  const [group, setGroup] = useState("source");
  const [report, setReport] = useState(null);
  const [entries, setEntries] = useState([]);
  const [currency, setCurrency] = useState("INR");
  const [form, setForm] = useState({ date: istDay(0), source: "", campaign: "", amount: "" });
  const [saving, setSaving] = useState(false);

  const money = (v) => (v === null || v === undefined ? "—" : `${SYMBOL[currency] || ""}${Number(v).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`);

  const load = useCallback(async () => {
    const q = `from=${range.from}&to=${range.to}`;
    try {
      const [rep, sp] = await Promise.all([
        api(`/api/ad-traffic/report?${q}&group=${group}`),
        api(`/api/ad-traffic/spend?${q}`),
      ]);
      setReport(rep);
      setEntries(sp.entries);
      setCurrency(sp.currency);
    } catch (e) { notify(e.message, "error"); }
  }, [range, group]);

  useEffect(() => { load(); }, [load]);

  const save = async () => {
    if (!form.source || form.amount === "") { notify("Pick a source and enter an amount", "error"); return; }
    setSaving(true);
    try {
      await api("/api/ad-traffic/spend", { method: "PUT", body: JSON.stringify({ ...form, amount: Number(form.amount) }) });
      notify("Spend saved", "success");
      setForm((f) => ({ ...f, amount: "" }));
      load();
    } catch (e) { notify(e.message, "error"); } finally { setSaving(false); }
  };

  const remove = async (id) => {
    if (!window.confirm("Delete this spend entry?")) return;
    try { await api(`/api/ad-traffic/spend/${id}`, { method: "DELETE" }); load(); } catch (e) { notify(e.message, "error"); }
  };

  const changeCurrency = async (value) => {
    try { await api("/api/ad-traffic/currency", { method: "PUT", body: JSON.stringify({ currency: value }) }); setCurrency(value); }
    catch (e) { notify(e.message, "error"); }
  };

  const name = (key) => (sources.find((s) => s.key === key) || {}).name || key;
  const rows = report?.rows || [];
  const t = report?.totals;

  return (
    <div className="adt-card">
      <div className="adt-toolbar">
        <h2>Spend and results</h2>
        <div className="adt-filters">
          <input type="date" value={range.from} onChange={(e) => setRange((r) => ({ ...r, from: e.target.value }))} />
          <span className="adt-muted">to</span>
          <input type="date" value={range.to} onChange={(e) => setRange((r) => ({ ...r, to: e.target.value }))} />
          <select value={group} onChange={(e) => setGroup(e.target.value)}>
            <option value="source">By source</option>
            <option value="campaign">By campaign</option>
          </select>
        </div>
      </div>

      <table className="adt-table">
        <thead>
          <tr>
            <th>Source</th>{group === "campaign" && <th>Campaign</th>}
            <th>Visits</th><th>Blocked</th><th>Entered survey</th><th>Completes</th><th>Complete rate</th>
            <th>Panel signup offered</th><th>Spend</th><th>Cost / complete</th><th>Cost / visit</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && <tr><td colSpan={group === "campaign" ? 11 : 10} className="adt-muted">No ad traffic or spend in this range.</td></tr>}
          {rows.map((r) => (
            <tr key={`${r.source}|${r.campaign}`}>
              <td>{name(r.source)}</td>{group === "campaign" && <td className="adt-small">{r.campaign || <span className="adt-muted">(none)</span>}</td>}
              <td>{r.visits}</td><td>{r.blocked}</td><td>{r.inSurvey}</td><td><b>{r.completes}</b></td>
              <td>{r.completeRate === null ? "—" : `${r.completeRate}%`}</td><td>{r.panelSignup}</td>
              <td>{money(r.spend)}</td><td><b>{money(r.costPerComplete)}</b></td><td>{money(r.costPerVisit)}</td>
            </tr>
          ))}
          {t && rows.length > 1 && (
            <tr className="adt-total">
              <td>Total</td>{group === "campaign" && <td />}
              <td>{t.visits}</td><td>{t.blocked}</td><td>{t.inSurvey}</td><td>{t.completes}</td>
              <td>{t.completeRate === null ? "—" : `${t.completeRate}%`}</td><td>{t.panelSignup}</td>
              <td>{money(t.spend)}</td><td>{money(t.costPerComplete)}</td><td>{money(t.costPerVisit)}</td>
            </tr>
          )}
        </tbody>
      </table>
      <p className="adt-muted adt-foot">
        Days are India time. A visit is one ad click that reached the survey start; re-routes after a screen-out are not new visits.
        Campaigns come from the link's utm_campaign. Spend without a campaign counts at source level.
      </p>

      <h2 className="adt-h2 adt-spaced">Enter spend</h2>
      <div className="adt-spend-form">
        <input type="date" value={form.date} onChange={(e) => setForm({ ...form, date: e.target.value })} />
        <select value={form.source} onChange={(e) => setForm({ ...form, source: e.target.value })}>
          <option value="">Source…</option>
          {sources.map((s) => <option key={s.key} value={s.key}>{s.name}</option>)}
        </select>
        <input placeholder="Campaign (optional, as in utm_campaign)" value={form.campaign}
               onChange={(e) => setForm({ ...form, campaign: e.target.value })} />
        <input type="number" min="0" step="0.01" placeholder={`Amount (${currency})`} value={form.amount}
               onChange={(e) => setForm({ ...form, amount: e.target.value })} />
        <button type="button" className="adt-btn" disabled={saving} onClick={save}>{saving ? "Saving…" : "Save"}</button>
        <select value={currency} onChange={(e) => changeCurrency(e.target.value)} title="Reporting currency">
          {["INR", "USD", "GBP"].map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
      </div>
      <p className="adt-muted">Saving the same day, source and campaign again replaces the amount.</p>

      {entries.length > 0 && (
        <table className="adt-table adt-spaced">
          <thead><tr><th>Date</th><th>Source</th><th>Campaign</th><th>Amount</th><th /></tr></thead>
          <tbody>
            {entries.map((e) => (
              <tr key={e.id}>
                <td>{e.date}</td><td>{name(e.source)}</td><td className="adt-small">{e.campaign || <span className="adt-muted">(none)</span>}</td>
                <td>{money(e.amount)}</td>
                <td><button type="button" className="adt-link-btn" onClick={() => remove(e.id)}>Delete</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
