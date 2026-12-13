import { useCallback, useEffect, useRef, useState } from "react";
import { buildApiUrl } from "../../config";
import { authFetch } from "../../utils/api";
import { formatDateTime } from "../../utils/format";
import { notify } from "../../utils/notify";
import QuotaTable from "./QuotaTable";

// Survey dashboards (2026-12-13): completes by quota. New responses arrive from Zoho
// Survey's webhook; past responses and the full data come from an uploaded export.
// Backend: routers/survey_dashboards.py.

const BASE = "/api/survey-dashboards";
const REFRESH_MS = 60 * 1000;
const COLUMN_LABELS = { city: "City", age: "Age", gender: "Gender", status: "Response status", response_id: "Response ID", occupation: "Occupation", frequency: "Booking frequency" };
const EXTRA_FIELDS = ["occupation", "frequency"]; // only on dashboards whose planned quotas use them
const WEBHOOK_ROWS = [
  ["responseId", "Response ID"], ["city", "QS1 (city)"], ["age", "QS3 (age)"], ["gender", "QS5 (gender)"], ["status", "Response Status"],
];
const NEW = {
  name: "", ageBands: "18-24, 25-34, 35-44, 45+", completed: "Complete", countNoStatus: false,
  columns: { city: "QS1.", age: "QS3.", gender: "QS5.", status: "Response Status", response_id: "Response ID" },
};
const fmt = (n) => n.toLocaleString("en-IN");
const copy = (text, label) => navigator.clipboard.writeText(text).then(
  () => notify(`${label} copied`, "success"), () => notify("Could not copy", "error"));

// A Torpedo update restarts the server for a few seconds; nginx answers 502-504 meanwhile.
const RESTARTING = [502, 503, 504];
const RETRIES = 10;
const RETRY_MS = 3000;

async function request(path, options = {}) {
  let res = await authFetch(buildApiUrl(BASE + path), options);
  const isRead = (options.method || "GET") === "GET";
  for (let i = 0; isRead && RESTARTING.includes(res.status) && i < RETRIES; i += 1) {
    await new Promise((done) => setTimeout(done, RETRY_MS));
    res = await authFetch(buildApiUrl(BASE + path), options);
  }
  if (RESTARTING.includes(res.status)) throw new Error("Torpedo is not responding right now. Please try again in a minute.");
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const message = body.error || body.detail; // main.py's error handler sends {error}
    throw new Error(typeof message === "string" ? message : `Request failed (${res.status})`);
  }
  return res;
}
const json = async (path, method = "GET", body) =>
  (await request(path, {
    method,
    ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
  })).json();

function SettingsForm({ dashboard, busy, onSave, onCancel, onDelete }) {
  const [form, setForm] = useState(dashboard || NEW);
  const set = (patch) => setForm((f) => ({ ...f, ...patch }));
  const submit = (e) => {
    e.preventDefault();
    const { name, ageBands, completed, countNoStatus, columns } = form;
    onSave({ name, ageBands, completed, countNoStatus, columns });
  };
  return (
    <div className="sdb-card">
      <h2>{dashboard ? "Settings" : "New dashboard"}</h2>
      <form className="sdb-form" onSubmit={submit}>
        <label>
          Name
          <input value={form.name} required maxLength={120} onChange={(e) => set({ name: e.target.value })} />
          <small>The client sees this name too.</small>
        </label>
        <label>
          Age groups
          <input value={form.ageBands} required onChange={(e) => set({ ageBands: e.target.value })} />
        </label>
        <label>
          A survey is completed when its status starts with
          <input value={form.completed} required onChange={(e) => set({ completed: e.target.value })} />
        </label>
        <label className="sdb-check">
          <input type="checkbox" checked={form.countNoStatus} onChange={(e) => set({ countNoStatus: e.target.checked })} />
          Count responses that have no status as completed
        </label>
        <details>
          <summary>Columns in the uploaded file</summary>
          {Object.entries(COLUMN_LABELS).filter(([key]) => key in form.columns).map(([key, label]) => (
            <label key={key}>
              {label} column starts with
              <input value={form.columns[key]} required
                onChange={(e) => set({ columns: { ...form.columns, [key]: e.target.value } })} />
            </label>
          ))}
        </details>
        <div className="sdb-actions">
          <button className="sdb-btn sdb-btn-main" disabled={busy}>Save</button>
          <button type="button" className="sdb-btn" onClick={onCancel}>Cancel</button>
          {dashboard && <button type="button" className="sdb-btn sdb-btn-danger" disabled={busy} onClick={onDelete}>Delete dashboard</button>}
        </div>
      </form>
    </div>
  );
}

function WebhookPanel({ dashboard, webhookKey, busy, onNewKey, onHide }) {
  const url = window.location.origin + dashboard.webhookPath;
  const rows = [...WEBHOOK_ROWS, ...EXTRA_FIELDS.filter((k) => dashboard.columns[k])
    .map((k) => [k, `${dashboard.columns[k].replace(/\.$/, "")} (${COLUMN_LABELS[k].toLowerCase()})`])];
  return (
    <div className="sdb-card">
      <h2>Zoho webhook</h2>
      <p className="sdb-muted">In Zoho Survey, open Hub → Triggers → Webhook and enter these details.</p>
      <dl className="sdb-copy">
        <dt>POST URL</dt>
        <dd>{url} <button className="sdb-link" onClick={() => copy(url, "POST URL")}>Copy</button></dd>
        <dt>Request Body</dt>
        <dd>JSON, with these rows:
          <table className="sdb-map">
            <thead><tr><th scope="col">Name</th><th scope="col">Value to choose</th></tr></thead>
            <tbody>{rows.map(([name, value]) => <tr key={name}><td>{name}</td><td>{value}</td></tr>)}</tbody>
          </table>
        </dd>
        <dt>Header name</dt>
        <dd>X-Survey-Key <button className="sdb-link" onClick={() => copy("X-Survey-Key", "Header name")}>Copy</button></dd>
        <dt>Header value</dt>
        <dd>{webhookKey
          ? <>{webhookKey} <button className="sdb-link" onClick={() => copy(webhookKey, "Key")}>Copy</button></>
          : dashboard.hasWebhookKey ? "Hidden. Replace the key if you no longer have it." : "Create a key first."}</dd>
      </dl>
      {webhookKey && <p className="sdb-muted">Copy the key now. It is not shown again.</p>}
      <div className="sdb-actions" style={{ marginTop: 16 }}>
        <button className={`sdb-btn ${dashboard.hasWebhookKey ? "" : "sdb-btn-main"}`} disabled={busy} onClick={onNewKey}>
          {dashboard.hasWebhookKey ? "Replace key" : "Create key"}
        </button>
        <button className="sdb-btn" onClick={onHide}>Hide</button>
      </div>
    </div>
  );
}

function ClientPanel({ dashboard, access, busy, onOpen, onClose, onHide }) {
  const url = (path) => window.location.origin + path;
  return (
    <div className="sdb-card">
      <h2>Client page</h2>
      <p className="sdb-muted">The client sees the quota table only. They cannot see or download responses.</p>
      {access ? (
        <>
          <dl className="sdb-copy">
            <dt>Link</dt><dd>{url(access.clientPath)}</dd>
            <dt>Passcode</dt><dd>{access.passcode}</dd>
          </dl>
          <p className="sdb-muted">Copy the passcode now. It is not shown again.</p>
        </>
      ) : dashboard.clientPath ? (
        <dl className="sdb-copy"><dt>Link</dt><dd>{url(dashboard.clientPath)}</dd></dl>
      ) : null}
      <div className="sdb-actions" style={{ marginTop: 16 }}>
        {access && (
          <button className="sdb-btn sdb-btn-main"
            onClick={() => copy(`${url(access.clientPath)}\nPasscode: ${access.passcode}`, "Link and passcode")}>
            Copy link and passcode
          </button>
        )}
        <button className="sdb-btn" disabled={busy} onClick={onOpen}>
          {dashboard.clientPath ? "Replace link and passcode" : "Create link and passcode"}
        </button>
        {dashboard.clientPath && <button className="sdb-btn sdb-btn-danger" disabled={busy} onClick={onClose}>Close client page</button>}
        <button className="sdb-btn" onClick={onHide}>Hide</button>
      </div>
    </div>
  );
}

export default function SurveyDashboardsPage() {
  const [list, setList] = useState(null);
  const [selected, setSelected] = useState(null);
  const [data, setData] = useState(null);
  const [panel, setPanel] = useState(null); // "new" | "settings" | "webhook" | "client"
  const [shown, setShown] = useState({}); // secrets shown once: {key} or {access}
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const fileInput = useRef(null);
  const current = list?.find((d) => d.id === selected);

  const loadList = useCallback(async () => {
    const body = await json("");
    setList(body.dashboards);
    setSelected((id) => (body.dashboards.some((d) => d.id === id) ? id : body.dashboards[0]?.id || null));
    setError("");
  }, []);

  useEffect(() => {
    const load = () => loadList().catch((e) => setError(e.message));
    load();
    const timer = setInterval(() => { if (!document.hidden) load(); }, REFRESH_MS);
    return () => clearInterval(timer);
  }, [loadList]);

  // `list` is a dependency so that every reload of the list also reloads the counts.
  useEffect(() => {
    if (!selected) { setData(null); return undefined; }
    let active = true;
    json(`/${selected}/summary`).then((d) => active && setData(d), (e) => active && setError(e.message));
    return () => { active = false; };
  }, [selected, list]);

  const run = async (label, task) => {
    setBusy(label);
    try {
      await task();
    } catch (e) {
      notify(e.message, "error");
    }
    await loadList().catch((e) => setError(e.message));
    setBusy("");
  };

  const openPanel = (name) => { setPanel(name); setShown({}); };
  const choose = (id) => { setSelected(id); setData(null); openPanel(null); };

  const save = (body) => run("Saving…", async () => {
    const isNew = panel === "new";
    const saved = await json(isNew ? "" : `/${selected}`, isNew ? "POST" : "PUT", body);
    setSelected(saved.id);
    openPanel(isNew ? "webhook" : null);
  });

  const upload = (file) => run("Uploading…", async () => {
    const body = new FormData();
    body.append("file", file);
    const r = await (await request(`/${selected}/upload`, { method: "POST", body })).json();
    notify(`${fmt(r.responses)} responses loaded.` + (r.liveNotInFile
      ? ` ${fmt(r.liveNotInFile)} received from Zoho are not in this file and are still counted.` : ""), "success");
  });

  const download = (completed) => run("Preparing download…", async () => {
    const res = await request(`/${selected}/download?completed=${completed}`);
    const a = document.createElement("a");
    a.href = URL.createObjectURL(await res.blob());
    a.download = `${current.name} - ${completed ? "completed" : "all data"}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 60000);
  });

  const remove = () => {
    if (!window.confirm(`Delete "${current.name}" and its responses from Torpedo? Zoho Survey is not touched.`)) return;
    run("Deleting…", async () => { await json(`/${selected}`, "DELETE"); choose(null); });
  };

  const newKey = () => {
    if (current.hasWebhookKey && !window.confirm("Zoho will be refused until you enter the new key there. Continue?")) return;
    run("Creating key…", async () => setShown({ key: (await json(`/${selected}/webhook-key`, "POST")).key }));
  };
  const openClient = () => {
    if (current.clientPath && !window.confirm("The current link and passcode will stop working. Continue?")) return;
    run("Creating link…", async () => setShown({ access: await json(`/${selected}/client-access`, "POST") }));
  };
  const closeClient = () => {
    if (!window.confirm("The client will no longer be able to open the page. Continue?")) return;
    run("Closing…", async () => { await json(`/${selected}/client-access`, "DELETE"); setShown({}); });
  };

  const unmatched = Object.entries(data?.unmatched || {}).map(([s, n]) => `${s} (${fmt(n)})`).join("; ");
  const notCounted = Object.entries(data?.notCounted || {}).map(([s, n]) => `${s} ${fmt(n)}`).join(", ");

  return (
    <div className="sdb-page">
      <div className="sdb-card sdb-head">
        <h1>Survey dashboards</h1>
        <div className="sdb-actions">
          {list?.length > 1 && (
            <select aria-label="Dashboard" value={selected || ""} onChange={(e) => choose(e.target.value)}>
              {list.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
            </select>
          )}
          <button className="sdb-btn" onClick={() => openPanel("new")}>New dashboard</button>
        </div>
      </div>

      {error && <p className="sdb-error" role="alert">{error}</p>}
      {!list && !error && <p className="sdb-muted" role="status">Loading…</p>}
      {list && !list.length && panel !== "new" && <p className="sdb-muted">No dashboards yet. Create one for your Zoho survey.</p>}

      {(panel === "new" || (panel === "settings" && current)) && (
        <SettingsForm key={panel === "new" ? "new" : selected} dashboard={panel === "new" ? null : current}
          busy={!!busy} onSave={save} onCancel={() => openPanel(null)} onDelete={remove} />
      )}
      {panel === "webhook" && current && (
        <WebhookPanel dashboard={current} webhookKey={shown.key} busy={!!busy} onNewKey={newKey} onHide={() => openPanel(null)} />
      )}
      {panel === "client" && current && (
        <ClientPanel dashboard={current} access={shown.access} busy={!!busy} onOpen={openClient} onClose={closeClient}
          onHide={() => openPanel(null)} />
      )}

      {current && (
        <div className="sdb-card">
          <div className="sdb-head">
            <div>
              <h2>{current.name}</h2>
              <p className="sdb-muted" role="status">
                {busy || (data ? `${fmt(data.total.total)} completed of ${fmt(data.responses)} responses.` : "Loading…")}
              </p>
              <p className="sdb-muted">
                Last response from Zoho: {formatDateTime(current.lastLiveAt, "none yet")}. Last file: {formatDateTime(current.lastFileAt, "none yet")}.
              </p>
            </div>
            <div className="sdb-actions">
              <button className="sdb-btn" onClick={() => openPanel("webhook")}>Zoho webhook</button>
              <button className="sdb-btn" disabled={!!busy} onClick={() => fileInput.current.click()}>Upload file</button>
              <input ref={fileInput} type="file" accept=".csv,.xlsx" hidden
                onChange={(e) => { const [f] = e.target.files; e.target.value = ""; if (f) upload(f); }} />
              <button className="sdb-btn" onClick={() => openPanel("client")}>Client page</button>
              <button className="sdb-btn" onClick={() => openPanel("settings")}>Settings</button>
              <button className="sdb-btn" disabled={!!busy || !data?.responses} onClick={() => download(true)}>Download completed only</button>
              <button className="sdb-btn sdb-btn-main" disabled={!!busy || !data?.responses} onClick={() => download(false)}>Download all data</button>
            </div>
          </div>
          {data && <QuotaTable data={data} />}
          {unmatched && <p className="sdb-muted">Answers that fit no planned quota, shown as Other / blank: {unmatched}.</p>}
          {notCounted && <p className="sdb-muted">Not counted as completed: {notCounted}.</p>}
          {data?.liveOnly > 0 && (
            <p className="sdb-muted">
              {fmt(data.liveOnly)} {data.liveOnly === 1 ? "response has" : "responses have"} only the quota answers from Zoho.
              Upload a new export to include all {data.liveOnly === 1 ? "its" : "their"} answers in the download.
            </p>
          )}
          {current.lastLiveError && <p className="sdb-error" role="alert">The last message from Zoho was refused: {current.lastLiveError}</p>}
          {current.liveMissing.length > 0 && (
            <p className="sdb-error" role="alert">Zoho is not sending: {current.liveMissing.join(", ")}. Add {current.liveMissing.length === 1 ? "it" : "them"} to the webhook's Request Body.</p>
          )}
        </div>
      )}
    </div>
  );
}
