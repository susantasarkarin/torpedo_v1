/**
 * Public client page for a survey dashboard: /quotas/:slug + passcode.
 * Shows the quota table only; the API never sends responses to it.
 */
import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import QuotaTable from "../operations/QuotaTable";
import { formatDateTime } from "../../utils/format";
import { publicFetch } from "../../utils/api";

const REFRESH_MS = 5 * 60 * 1000;

async function fetchQuotas(slug, passcode) {
  const res = await publicFetch(`/api/quota-view/${encodeURIComponent(slug)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ passcode }),
  });
  if (res.ok) return res.json();
  throw new Error(res.status === 401 ? "Wrong passcode, or this page is closed." : "The page could not be loaded. Please try again.");
}

export default function ClientQuotaPage() {
  const { slug } = useParams();
  const [passcode, setPasscode] = useState("");
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const opened = !!data;

  useEffect(() => {
    const robots = document.createElement("meta");
    robots.name = "robots";
    robots.content = "noindex, nofollow";
    document.head.appendChild(robots);
    return () => robots.remove();
  }, []);

  useEffect(() => {
    document.title = data ? data.name : "Survey quotas";
  }, [data]);

  useEffect(() => {
    if (!opened) return undefined;
    const timer = setInterval(() => {
      if (!document.hidden) fetchQuotas(slug, passcode).then((d) => { setData(d); setError(""); }, (e) => setError(e.message));
    }, REFRESH_MS);
    return () => clearInterval(timer);
  }, [opened, slug, passcode]);

  const open = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      setData(await fetchQuotas(slug, passcode));
    } catch (err) {
      setError(err.message);
    }
    setBusy(false);
  };

  if (!opened) {
    return (
      <main className="sdb-client">
        <h1>Survey quotas</h1>
        <form className="sdb-form" onSubmit={open}>
          <label>
            Passcode
            <input type="password" autoComplete="current-password" required value={passcode} onChange={(e) => setPasscode(e.target.value)} />
          </label>
          <button className="sdb-btn sdb-btn-main" disabled={busy}>{busy ? "Opening…" : "Open"}</button>
        </form>
        {error && <p className="sdb-error" role="alert">{error}</p>}
      </main>
    );
  }
  return (
    <main className="sdb-client">
      <div className="sdb-head">
        <div>
          <h1>{data.name}</h1>
          <p className="sdb-muted">{data.total.total.toLocaleString("en-IN")} completed surveys. Updated {formatDateTime(data.updatedAt, "never")}.</p>
        </div>
      </div>
      <QuotaTable data={data} />
      {error && <p className="sdb-error" role="alert">{error}</p>}
    </main>
  );
}
