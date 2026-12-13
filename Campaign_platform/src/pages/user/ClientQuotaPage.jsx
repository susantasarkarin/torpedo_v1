/**
 * Public client page for a survey dashboard: /quotas/:slug, opened by link without a login.
 * Shows the quota table only; the API never sends responses to it.
 */
import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import QuotaTable from "../operations/QuotaTable";
import { formatDateTime } from "../../utils/format";
import { publicFetch } from "../../utils/api";

const REFRESH_MS = 5 * 60 * 1000;
const RETRY_MS = 5000; // the server is away for a few seconds when Torpedo is updated

export default function ClientQuotaPage() {
  const { slug } = useParams();
  const [data, setData] = useState(null);
  const [error, setError] = useState("");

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
    let timer;
    let active = true;
    const load = async () => {
      let next = REFRESH_MS;
      try {
        const res = await publicFetch(`/api/quota-view/${encodeURIComponent(slug)}`);
        if (!active) return;
        if (res.status === 404) {
          setData(null);
          setError("This page is closed. Please ask for a new link.");
          return;
        }
        if (!res.ok) throw new Error();
        const body = await res.json();
        if (!active) return;
        setData(body);
        setError("");
      } catch {
        if (!active) return;
        setError("The latest numbers could not be loaded. Trying again…");
        next = RETRY_MS;
      }
      timer = setTimeout(load, next);
    };
    load();
    return () => { active = false; clearTimeout(timer); };
  }, [slug]);

  return (
    <main className="sdb-client">
      <div className="sdb-head">
        <div>
          <h1>{data ? data.name : "Survey quotas"}</h1>
          {data && <p className="sdb-muted">{data.total.total.toLocaleString("en-IN")} completed surveys. Updated {formatDateTime(data.updatedAt, "never")}.</p>}
          {!data && !error && <p className="sdb-muted" role="status">Loading…</p>}
        </div>
      </div>
      {data && <QuotaTable data={data} />}
      {error && <p className="sdb-error" role="alert">{error}</p>}
    </main>
  );
}
