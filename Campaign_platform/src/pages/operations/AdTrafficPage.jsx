import { useCallback, useEffect, useState } from "react";
import { buildApiUrl } from "../../config";
import { authFetch } from "../../utils/api";
import { notify } from "../../utils/notify";
import AdSpendReport from "./AdSpendReport";
import "./AdTrafficPage.css";

// Ad Traffic module (2026-12-05): one vendor for every ad source (Meta, Quora,
// Reddit, ChatGPT...). Each source is recognised by its utm_source / click id,
// fires its own pixel, and gets an entry link to paste into the ad.
// Backend: routers/ad_traffic.py, services/ad_sources.py.

async function api(path, options = {}) {
  const res = await authFetch(buildApiUrl(path), {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || `Request failed (${res.status})`);
  return body;
}

function copy(text) {
  navigator.clipboard?.writeText(text).then(
    () => notify("Entry link copied", "success"),
    () => notify("Could not copy the link", "error"),
  );
}

const ENABLED_OPTIONS = [
  ["", "Default (server setting)"],
  ["true", "On"],
  ["false", "Off"],
];

function SourceModal({ source, pixelTypes, isNew, onClose, onSaved }) {
  const [form, setForm] = useState({
    key: source.key || "",
    name: source.name || "",
    enabled: source.enabled === null || source.enabled === undefined ? "" : String(source.enabled),
    pixelType: source.pixelType || "none",
    pixelId: source.pixelId || "",
    clickIdParams: (source.clickIdParams || []).join(", "),
    utmAliases: (source.utmAliases || []).join(", "),
    linkParams: source.linkParams || "",
    notes: source.notes || "",
  });
  const [saving, setSaving] = useState(false);
  const set = (patch) => setForm((f) => ({ ...f, ...patch }));

  const save = async () => {
    setSaving(true);
    try {
      const body = {
        name: form.name.trim(),
        pixelType: form.pixelType,
        pixelId: form.pixelId.trim(),
        clickIdParams: form.clickIdParams,
        utmAliases: form.utmAliases,
        linkParams: form.linkParams.trim(),
        notes: form.notes,
      };
      if (form.enabled !== "") body.enabled = form.enabled === "true";
      if (isNew) {
        await api("/api/ad-traffic/sources", { method: "POST", body: JSON.stringify({ ...body, key: form.key.trim().toLowerCase() }) });
      } else {
        await api(`/api/ad-traffic/sources/${encodeURIComponent(source.key)}`, { method: "PUT", body: JSON.stringify(body) });
      }
      notify("Source saved", "success");
      onSaved();
    } catch (e) {
      notify(e.message, "error");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="adt-backdrop" onClick={onClose}>
      <div className="adt-modal" role="dialog" aria-label="Ad source" onClick={(e) => e.stopPropagation()}>
        <h2>{isNew ? "Add an ad source" : source.name}</h2>
        {isNew && (
          <label>
            Key (used as utm_source, lower-case)
            <input value={form.key} placeholder="taboola" onChange={(e) => set({ key: e.target.value })} />
          </label>
        )}
        <label>
          Name
          <input value={form.name} onChange={(e) => set({ name: e.target.value })} />
        </label>
        <div className="adt-grid2">
          <label>
            Pixel
            <select value={form.enabled} onChange={(e) => set({ enabled: e.target.value })}>
              {ENABLED_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
          </label>
          <label>
            Pixel type
            <select value={form.pixelType} onChange={(e) => set({ pixelType: e.target.value })}>
              {pixelTypes.map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
          </label>
        </div>
        <label>
          Pixel ID (empty = the server setting{source.effectivePixelId ? `, now ${source.effectivePixelId}` : ""})
          <input value={form.pixelId} onChange={(e) => set({ pixelId: e.target.value })} />
        </label>
        <label>
          Click-id parameters the platform adds (comma-separated)
          <input value={form.clickIdParams} placeholder="fbclid" onChange={(e) => set({ clickIdParams: e.target.value })} />
        </label>
        <label>
          utm_source names that mean this source (comma-separated)
          <input value={form.utmAliases} placeholder="facebook, fb" onChange={(e) => set({ utmAliases: e.target.value })} />
        </label>
        <label>
          Extra entry-link parameters (the platform's campaign / ad macros)
          <textarea rows={3} value={form.linkParams} placeholder="utm_campaign={{campaign.id}}&utm_content={{ad.id}}"
                    onChange={(e) => set({ linkParams: e.target.value })} />
        </label>
        <label>
          Notes
          <input value={form.notes} onChange={(e) => set({ notes: e.target.value })} />
        </label>
        <div className="adt-actions">
          <button type="button" className="adt-btn-ghost" onClick={onClose}>Cancel</button>
          <button type="button" className="adt-btn" disabled={saving} onClick={save}>{saving ? "Saving…" : "Save"}</button>
        </div>
      </div>
    </div>
  );
}

export default function AdTrafficPage() {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [editing, setEditing] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setData(await api("/api/ad-traffic"));
    } catch (e) {
      notify(e.message, "error");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const createVendor = async () => {
    try {
      const out = await api("/api/ad-traffic/vendor", { method: "POST" });
      notify(out.created ? `Ad Traffic vendor created (#${out.vid})` : `Ad Traffic vendor is #${out.vid}`, "success");
      load();
    } catch (e) { notify(e.message, "error"); }
  };

  const vendor = data?.vendor;
  const sources = data?.sources || [];
  const gate = data?.fraudGate;

  return (
    <div className="adt-page">
      <div className="adt-header">
        <div>
          <h1>Ad Traffic</h1>
          <p className="adt-muted">One vendor for every ad source. Visitors are profiled and routed to the best-matching survey; a complete fires the source's conversion.</p>
        </div>
        <button type="button" className="adt-btn-ghost" onClick={load} disabled={loading}>Refresh</button>
      </div>

      <div className="adt-card adt-vendor">
        {vendor ? (
          <p>Vendor <b>{vendor.vendorName}</b> <span className="adt-muted">#{vendor.vid} · {vendor.status}</span> — every ad source enters under this vendor.</p>
        ) : (
          <>
            <p>The Ad Traffic vendor has not been created yet. Entry links appear once it exists.</p>
            <button type="button" className="adt-btn" onClick={createVendor}>Create Ad Traffic vendor</button>
          </>
        )}
      </div>

      {gate && (
        <div className="adt-card">
          <h2 className="adt-h2">Profile and fraud gate</h2>
          <p className="adt-small">Every ad visitor gives date of birth and gender; country, state and city come from their IP.</p>
          <p className="adt-small">Surveys are picked by chance of completing (up to 3 tries). If none fits, or all screen them out, the visitor is offered SurveyFieldwork Panel signup, credited to their ad source (utm_source). Fraud-gate blocks are not offered signup.</p>
          {gate.scoring ? (
            <p className="adt-small">Turned away on: {gate.flags.map((f) => <span key={f} className="adt-pill adt-off adt-flag">{f.replace(/_/g, " ")}</span>)}</p>
          ) : <p className="adt-warn">Quality scoring is off (SFW_SCORE_ENABLED), so the gate does not run.</p>}
          {!gate.ipIntel && (
            <p className="adt-warn">No IP-intelligence key (IPQS_API_KEY): VPN, proxy and data-centre checks are skipped. The time-zone check still catches many VPNs.</p>
          )}
        </div>
      )}

      <div className="adt-card">
        <div className="adt-toolbar">
          <h2>Sources</h2>
          <button type="button" className="adt-btn" onClick={() => setEditing({ isNew: true, source: { pixelType: "none" } })}>Add source</button>
        </div>
        {loading && !data ? <p className="adt-muted">Loading…</p> : (
          <table className="adt-table">
            <thead>
              <tr><th>Source</th><th>Recognised by</th><th>Pixel</th><th>Entry link</th><th /></tr>
            </thead>
            <tbody>
              {sources.map((s) => (
                <tr key={s.key}>
                  <td><b>{s.name}</b><div className="adt-muted">{s.key}{s.custom ? " · added" : ""}</div></td>
                  <td className="adt-small">
                    utm_source: {[s.key, ...s.utmAliases.filter((a) => a !== s.key)].join(", ")}
                    {s.clickIdParams.length > 0 && <div>click id: {s.clickIdParams.join(", ")}</div>}
                  </td>
                  <td className="adt-small">
                    {s.pixelActive
                      ? <span className="adt-pill adt-on">{s.pixelType} · {s.effectivePixelId}</span>
                      : <span className="adt-pill adt-off">{s.pixelType === "none" ? "no browser pixel" : "off / no id"}</span>}
                    {s.pixelActive && !s.hasBrowserLoader && <div className="adt-warn">no browser loader for {s.pixelType}</div>}
                    {s.pixelFrom && <div className="adt-muted">id from {s.pixelFrom}</div>}
                  </td>
                  <td className="adt-small adt-link">
                    {s.entryLink ? (
                      <>
                        <code title={s.entryLink}>{s.entryLink}</code>
                        <button type="button" className="adt-link-btn" onClick={() => copy(s.entryLink)}>Copy</button>
                      </>
                    ) : <span className="adt-muted">create the vendor first</span>}
                  </td>
                  <td><button type="button" className="adt-link-btn" onClick={() => setEditing({ isNew: false, source: s })}>Edit</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <p className="adt-muted adt-foot">
          Paste the entry link as the ad's destination URL. The platform adds its own click id (fbclid, qclid, rdt_cid…);
          the extra parameters carry campaign and ad ids so results can be broken down by campaign.
        </p>
      </div>

      {data && <AdSpendReport sources={sources} />}

      {editing && (
        <SourceModal source={editing.source} isNew={editing.isNew} pixelTypes={data?.pixelTypes || ["none"]}
                     onClose={() => setEditing(null)} onSaved={() => { setEditing(null); load(); }} />
      )}
    </div>
  );
}
