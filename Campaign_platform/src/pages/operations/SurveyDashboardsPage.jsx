import { useCallback, useEffect, useRef, useState } from "react";
import { buildApiUrl } from "../../config";
import { authFetch } from "../../utils/api";
import { notify } from "../../utils/notify";
import { formatDateTime } from "../../utils/format";
import QuotaTable from "./QuotaTable";

// Survey dashboards (2026-12-13): completes by quota, copied from a Google Sheet
// every 10 minutes or loaded from a file. Backend: routers/survey_dashboards.py.

const BASE = "/api/survey-dashboards";
const REFRESH_MS = 5 * 60 * 1000;
const COLUMN_LABELS = { city: "City", age: "Age", gender: "Gender", status: "Response status" };
const NEW = {
  name: "", sheetLink: "", tab: "", autoSync: true, ageBands: "18-24, 25-34, 35-44, 45+", completed: "Complete",
  columns: { city: "QS1.", age: "QS3.", gender: "QS5.", status: "Response Status" },
};

async function request(path, options = {}) {
  const res = await authFetch(buildApiUrl(BASE + path), options);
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

function SettingsForm({ dashboard, googleAccount, busy, onSave, onCancel, onDelete }) {
  const [form, setForm] = useState(dashboard || NEW);
  const set = (patch) => setForm((f) => ({ ...f, ...patch }));
  const submit = (e) => {
    e.preventDefault();
    const { name, sheetLink, tab, autoSync, ageBands, completed, columns } = form;
    onSave({ name, sheetLink, tab, autoSync, ageBands, completed, columns });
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
          Google Sheet link
          <input value={form.sheetLink} onChange={(e) => set({ sheetLink: e.target.value })} />
          <small>
            {googleAccount ? `In Google Sheets, share the sheet with ${googleAccount} as Viewer. ` : ""}
            Leave empty to upload a CSV or Excel file instead.
          </small>
        </label>
        <label>
          Age groups
          <input value={form.ageBands} required onChange={(e) => set({ ageBands: e.target.value })} />
        </label>
        <label className="sdb-check">
          <input type="checkbox" checked={form.autoSync} onChange={(e) => set({ autoSync: e.target.checked })} />
          Copy new responses every 10 minutes
        </label>
        <details>
          <summary>Columns</summary>
          {Object.entries(COLUMN_LABELS).map(([key, label]) => (
            <label key={key}>
              {label} column starts with
              <input value={form.columns[key]} required
                onChange={(e) => set({ columns: { ...form.columns, [key]: e.target.value } })} />
            </label>
          ))}
          <label>
            A survey is completed when its status starts with
            <input value={form.completed} required onChange={(e) => set({ completed: e.target.value })} />
          </label>
          <label>
            Tab name
            <input value={form.tab} onChange={(e) => set({ tab: e.target.value })} />
            <small>Leave empty to use the first tab.</small>
          </label>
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
          <button className="sdb-btn sdb-btn-main" onClick={() =>
            navigator.clipboard.writeText(`${url(access.clientPath)}\nPasscode: ${access.passcode}`).then(
              () => notify("Link and passcode copied", "success"), () => notify("Could not copy", "error"))}>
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
  const [googleAccount, setGoogleAccount] = useState(null);
  const [selected, setSelected] = useState(null);
  const [data, setData] = useState(null);
  const [panel, setPanel] = useState(null); // "new" | "settings" | "client"
  const [access, setAccess] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const fileInput = useRef(null);
  const current = list?.find((d) => d.id === selected);

  const loadList = useCallback(async () => {
    const body = await json("");
    setList(body.dashboards);
    setGoogleAccount(body.googleAccount);
    setSelected((id) => (body.dashboards.some((d) => d.id === id) ? id : body.dashboards[0]?.id || null));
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
    setError("");
    try {
      await task();
    } catch (e) {
      notify(e.message, "error");
    }
    await loadList().catch((e) => setError(e.message));
    setBusy("");
  };

  const choose = (id) => { setSelected(id); setData(null); setPanel(null); setAccess(null); };

  const save = (body) => run("Saving…", async () => {
    const isNew = panel === "new";
    const saved = await json(isNew ? "" : `/${selected}`, isNew ? "POST" : "PUT", body);
    setSelected(saved.id);
    setPanel(null);
    setAccess(null);
    if (saved.sheetLink) await json(`/${saved.id}/sync`, "POST");
  });

  const upload = (file) => run("Uploading…", async () => {
    const body = new FormData();
    body.append("file", file);
    const result = await (await request(`/${selected}/upload`, { method: "POST", body })).json();
    notify(`${result.responses} responses loaded`, "success");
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
    if (!window.confirm(`Delete "${current.name}" and its copied responses from Torpedo? The Google Sheet is not touched.`)) return;
    run("Deleting…", async () => { await json(`/${selected}`, "DELETE"); choose(null); });
  };

  const openClient = () => {
    if (current.clientPath && !window.confirm("The current link and passcode will stop working. Continue?")) return;
    run("Creating link…", async () => setAccess(await json(`/${selected}/client-access`, "POST")));
  };
  const closeClient = () => {
    if (!window.confirm("The client will no longer be able to open the page. Continue?")) return;
    run("Closing…", async () => { await json(`/${selected}/client-access`, "DELETE"); setAccess(null); });
  };

  const notCounted = Object.entries(data?.notCounted || {}).map(([s, n]) => `${s} ${n.toLocaleString("en-IN")}`).join(", ");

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
          <button className="sdb-btn" onClick={() => setPanel("new")}>New dashboard</button>
        </div>
      </div>

      {error && <p className="sdb-error" role="alert">{error}</p>}
      {list && !list.length && panel !== "new" && <p className="sdb-muted">No dashboards yet. Create one from a Google Sheet or an exported file.</p>}

      {(panel === "new" || (panel === "settings" && current)) && (
        <SettingsForm key={panel === "new" ? "new" : selected} dashboard={panel === "new" ? null : current} googleAccount={googleAccount}
          busy={!!busy} onSave={save} onCancel={() => setPanel(null)} onDelete={remove} />
      )}
      {panel === "client" && current && (
        <ClientPanel dashboard={current} access={access} busy={!!busy} onOpen={openClient} onClose={closeClient}
          onHide={() => { setPanel(null); setAccess(null); }} />
      )}

      {current && (
        <div className="sdb-card">
          <div className="sdb-head">
            <div>
              <h2>{current.name}</h2>
              <p className="sdb-muted" role="status">
                {busy || (data
                  ? `${data.total.total.toLocaleString("en-IN")} completed of ${data.responses.toLocaleString("en-IN")} responses. Updated ${formatDateTime(data.updatedAt, "never")}.`
                  : "Loading…")}
              </p>
            </div>
            <div className="sdb-actions">
              {current.sheetLink
                ? <button className="sdb-btn" disabled={!!busy} onClick={() => run("Copying the sheet…", () => json(`/${selected}/sync`, "POST"))}>Update now</button>
                : <button className="sdb-btn" disabled={!!busy} onClick={() => fileInput.current.click()}>Upload file</button>}
              <input ref={fileInput} type="file" accept=".csv,.xlsx" hidden
                onChange={(e) => { const [f] = e.target.files; e.target.value = ""; if (f) upload(f); }} />
              <button className="sdb-btn" onClick={() => setPanel("client")}>Client page</button>
              <button className="sdb-btn" onClick={() => setPanel("settings")}>Settings</button>
              <button className="sdb-btn" disabled={!!busy || !data?.responses} onClick={() => download(true)}>Download completed only</button>
              <button className="sdb-btn sdb-btn-main" disabled={!!busy || !data?.responses} onClick={() => download(false)}>Download all data</button>
            </div>
          </div>
          {data && <QuotaTable data={data} />}
          {notCounted && <p className="sdb-muted">Not counted as completed: {notCounted}.</p>}
          {current.lastError && <p className="sdb-error" role="alert">Last update failed: {current.lastError}</p>}
        </div>
      )}
    </div>
  );
}
