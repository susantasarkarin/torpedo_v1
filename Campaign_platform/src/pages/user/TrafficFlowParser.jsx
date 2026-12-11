import { useState, useEffect, useRef, useCallback } from "react";
import { buildApiUrl } from "../../config"
import { publicFetch } from "../../utils/api"
import { fireLandingPixel } from "../../utils/adPixels";
import "./TrafficFlowParser.css";

// The landing page asks one question per page (owner, 2026-12-06):
//   1 living in <country>?  (No = terminate)    5 living in <city>?   (No = pick / type it)
//   2 data consent          (No = terminate)    6 postal code
//   3 date of birth         (under 18 = terminate) 7 email (Paid Ads traffic only)
//   4 living in <state>?    (No = pick / type it)  8 gender
// then any screening questions the surveys need, the Paid Ads details page and
// the security check. Panel members skip 1-8 (their panel profile has them).
const PRESCREEN_STEPS = ["country", "consent", "dob", "state", "city", "postal", "email", "gender"];
// Asked by steps 4-6 instead of as separate screening questions.
const PLACE_QUESTION_IDS = new Set(["p_state", "p_city", "p_zip"]);
// Screening questions (NCCS, children, employment...) come from the server only when a
// live project the visitor could enter screens on them (owner, 2026-12-06).
const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]{2,}$/;

// Landing questions come from the server (routers/traffic.py routing_landing_config):
//   select (default) one answer; text (pattern) e.g. PIN code; multi: list of values,
//   ["none"] for "None of these"; children: list of ages, [] for no children.
function isAnswered(q, value) {
  if (q.type === "multi") return Array.isArray(value) && value.length > 0;
  if (q.type === "children") return Array.isArray(value) && value.every((a) => a !== "");
  if (q.type === "text") {
    const v = String(value || "").trim();
    return Boolean(v) && (!q.pattern || new RegExp(q.pattern).test(v));
  }
  return Boolean(value);
}

function countryName(code) {
  const cc = code === "UK" ? "GB" : code;
  try {
    return new Intl.DisplayNames(["en"], { type: "region" }).of(cc) || code;
  } catch {
    return code;
  }
}

// "12081990" -> "12/08/1990" while typing; a slash only once the next digit comes,
// so backspace works normally.
function formatDob(raw) {
  const d = String(raw || "").replace(/\D/g, "").slice(0, 8);
  return [d.slice(0, 2), d.slice(2, 4), d.slice(4, 8)].filter(Boolean).join("/");
}

// { day, month, year, age } or null when not a real date.
function parseDob(text) {
  const m = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(text || "");
  if (!m) return null;
  const day = Number(m[1]);
  const month = Number(m[2]);
  const year = Number(m[3]);
  const born = new Date(year, month - 1, day);
  if (born.getFullYear() !== year || born.getMonth() !== month - 1 || born.getDate() !== day) return null;
  const today = new Date();
  if (year < 1900 || born > today) return null;
  const age = today.getFullYear() - year - ((today.getMonth() + 1 < month || (today.getMonth() + 1 === month && today.getDate() < day)) ? 1 : 0);
  return { day, month, year, age };
}

function OptionCards({ name, options, value, onChange }) {
  return (
    <div className="sq-options" role="radiogroup">
      {options.map((o) => (
        <label key={o.value} className={`sq-option${value === o.value ? " selected" : ""}`}>
          <input type="radio" name={name} value={o.value} checked={value === o.value} onChange={() => onChange(o.value)} />
          <span>{o.label}</span>
        </label>
      ))}
    </div>
  );
}

function QuestionField({ q, value, onChange }) {
  const id = `q-${q.id}`;
  const title = <h2 className="sq-title"><label htmlFor={id}>{q.text}</label></h2>;
  if (q.type === "text") {
    return (
      <>
        {title}
        {q.placeholder && <p className="sq-sub">{q.placeholder}</p>}
        <input id={id} type="text" className="sq-input" autoFocus inputMode={/\[0-9\]/.test(q.pattern || "") ? "numeric" : "text"}
          value={value || ""} onChange={(e) => onChange(e.target.value)} />
      </>
    );
  }
  if (q.type === "multi") {
    const chosen = Array.isArray(value) ? value : [];
    const none = chosen.includes("none");
    const toggle = (v) => onChange(chosen.includes(v) ? chosen.filter((x) => x !== v) : [...chosen.filter((x) => x !== "none"), v]);
    return (
      <>
        <h2 className="sq-title">{q.text}</h2>
        <p className="sq-sub">Select all that apply</p>
        <div className="sq-options">
          {q.options.map((o) => (
            <label key={o.value} className={`sq-option${chosen.includes(o.value) ? " selected" : ""}`}>
              <input type="checkbox" checked={chosen.includes(o.value)} onChange={() => toggle(o.value)} />
              <span>{o.label}</span>
            </label>
          ))}
          {q.noneLabel && (
            <label className={`sq-option${none ? " selected" : ""}`}>
              <input type="checkbox" checked={none} onChange={() => onChange(none ? [] : ["none"])} />
              <span>{q.noneLabel}</span>
            </label>
          )}
        </div>
      </>
    );
  }
  if (q.type === "children") {
    const ages = Array.isArray(value) ? value : null;
    const setCount = (n) => onChange(n === "" ? undefined : Array.from({ length: Number(n) }, (_, i) => (ages && ages[i] !== undefined ? ages[i] : "")));
    return (
      <>
        {title}
        <select id={id} className="sq-input" value={ages ? String(ages.length) : ""} onChange={(e) => setCount(e.target.value)}>
          <option value="">Select…</option>
          {Array.from({ length: (q.max || 6) + 1 }, (_, n) => (
            <option key={n} value={n}>{n === 0 ? "None" : n}</option>
          ))}
        </select>
        {(ages || []).map((age, i) => (
          <div key={i} style={{ marginTop: "12px" }}>
            <label htmlFor={`${id}-${i}`} className="sq-sub" style={{ display: "block", marginBottom: "6px" }}>{q.ageText || "Age of child"} {i + 1}</label>
            <select id={`${id}-${i}`} className="sq-input" value={age}
              onChange={(e) => onChange(ages.map((a, j) => (j === i ? e.target.value : a)))}>
              <option value="">Select…</option>
              {Array.from({ length: 18 }, (_, a) => (
                <option key={a} value={a}>{a === 0 ? "Under 1 year" : `${a} year${a === 1 ? "" : "s"}`}</option>
              ))}
            </select>
          </div>
        ))}
      </>
    );
  }
  // select: answer cards when the list is short, a dropdown when it is long
  if (q.options.length <= 8) {
    return (
      <>
        <h2 className="sq-title">{q.text}</h2>
        <p className="sq-sub">Select only one</p>
        <OptionCards name={id} options={q.options} value={value || ""} onChange={onChange} />
      </>
    );
  }
  return (
    <>
      {title}
      <select id={id} className="sq-input" value={value || ""} onChange={(e) => onChange(e.target.value)}>
        <option value="">Select…</option>
        {q.options.map((o) => (
          <option key={o.value} value={o.value}>{o.label}</option>
        ))}
      </select>
    </>
  );
}

// India city list (server: backend/data/india_cities.json): every spelling -> list entry.
const placeKey = (s) => {
  const v = String(s || "").toLowerCase().replace(/[^a-z]/g, "");
  return v.replace(/(city|district|urban)$/, "") || v;
};
function findIndiaCity(list, name) {
  const k = placeKey(name);
  if (!k || !list) return null;
  return list.cities.find((c) => [c.name, ...(c.aliases || [])].some((a) => placeKey(a) === k)) || null;
}

// India: pick the city from the list (metro / tier 1 / tier 2), or "Other" + state + town.
// The IP's city is only pre-selected when it is on the list; the respondent confirms.
function IndiaCityStep({ list, detected, value, onChange }) {
  const [search, setSearch] = useState("");
  useEffect(() => {
    if (!value.city && detected) onChange({ ...value, city: detected.name });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const q = placeKey(search);
  const match = (c) => !q || [c.label, c.name, ...(c.aliases || [])].some((a) => placeKey(a).includes(q));
  const pick = (city) => onChange({ city, state: "", town: "" });
  const isOther = value.city === list.other.value;
  return (
    <>
      <h2 className="sq-title">Which city do you live in?</h2>
      <p className="sq-sub">Suburbs count as their city, e.g. Noida and Gurugram are Delhi NCR.</p>
      <input type="search" className="sq-input" placeholder="Search your city" value={search}
        aria-label="Search your city" onChange={(e) => setSearch(e.target.value)} />
      <div className="sq-citylist" role="radiogroup" aria-label="City">
        {list.tiers.map((t) => {
          const cities = list.cities.filter((c) => c.tier === t.id && match(c));
          if (!cities.length) return null;
          return (
            <div key={t.id}>
              <p className="sq-group">{t.label}</p>
              {cities.map((c) => (
                <label key={c.name} className={`sq-option sq-option-sm${value.city === c.name ? " selected" : ""}`}>
                  <input type="radio" name="india-city" checked={value.city === c.name} onChange={() => pick(c.name)} />
                  <span>{c.label}</span>
                </label>
              ))}
            </div>
          );
        })}
        <label className={`sq-option sq-option-sm${isOther ? " selected" : ""}`} style={{ marginTop: "10px" }}>
          <input type="radio" name="india-city" checked={isOther} onChange={() => pick(list.other.value)} />
          <span>{list.other.label}</span>
        </label>
      </div>
      {isOther && (
        <div style={{ marginTop: "18px" }}>
          <p className="sq-label"><label htmlFor="other-state">Which state do you live in?</label></p>
          <select id="other-state" className="sq-input" value={value.state} onChange={(e) => onChange({ ...value, state: e.target.value })}>
            <option value="">Select…</option>
            {list.states.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
          <p className="sq-label" style={{ marginTop: "14px" }}><label htmlFor="other-town">Name of your town or village (optional)</label></p>
          <input id="other-town" type="text" className="sq-input" maxLength={80} value={value.town}
            onChange={(e) => onChange({ ...value, town: e.target.value })} />
        </div>
      )}
    </>
  );
}

// Step 4 / 5: "Are you currently living in <place from IP>?"; on No (or when the
// IP gave no place) the respondent picks it from the surveys' list or types it.
function PlaceStep({ kind, detected, serverQ, answer, onChange }) {
  const word = kind === "state" ? "state" : "city";
  const askConfirm = Boolean(detected);
  const showPick = !askConfirm || answer.confirm === "no";
  return (
    <>
      {askConfirm && (
        <>
          <h2 className="sq-title">Are you currently living in {detected}?</h2>
          <p className="sq-sub">Select only one</p>
          <OptionCards
            name={`confirm-${kind}`}
            options={[{ value: "yes", label: `Yes, I live in ${detected}.` }, { value: "no", label: `No (let me enter my ${word})` }]}
            value={answer.confirm}
            onChange={(v) => onChange({ ...answer, confirm: v })}
          />
        </>
      )}
      {showPick && (
        <div style={{ marginTop: askConfirm ? "20px" : 0 }}>
          {askConfirm
            ? <p className="sq-label"><label htmlFor={`pick-${kind}`}>Which {word} do you live in?</label></p>
            : <h2 className="sq-title"><label htmlFor={`pick-${kind}`}>Which {word} do you live in?</label></h2>}
          {serverQ?.options?.length ? (
            <select id={`pick-${kind}`} className="sq-input" value={answer.value} onChange={(e) => onChange({ ...answer, value: e.target.value })}>
              <option value="">Select…</option>
              {serverQ.options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
          ) : (
            <input id={`pick-${kind}`} type="text" className="sq-input" maxLength={80} placeholder={`Your ${word}`}
              value={answer.value} onChange={(e) => onChange({ ...answer, value: e.target.value })} />
          )}
        </div>
      )}
    </>
  );
}

// Generate a unique transaction ID (UUID v4)
function generateTransId() {
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, function(c) {
    const r = Math.random() * 16 | 0;
    const v = c === 'x' ? r : (r & 0x3 | 0x8);
    return v.toString(16);
  });
}

// Fetch client IP - MUST use external IPv4 service for CPX compatibility
// CPX validates IP: API call IP must match survey click IP
// CloudFlare headers often return IPv6, but CPX sees IPv4 when user clicks
// So we MUST use an external IPv4 service to get the correct IP
async function fetchClientIP() {
  // Try IPv4 services FIRST (required for CPX)
  const ipv4Result = await fetchClientIPv4();
  if (ipv4Result.ip) {
    return ipv4Result;
  }
  
  // Fallback to server-side headers (may return IPv6 - not ideal for CPX)
  try {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 5000);
    
    const response = await publicFetch('/api/prefetch-ip', {
      signal: controller.signal,
      mode: "cors",
    });
    clearTimeout(timeoutId);
    
    if (response.ok) {
      const data = await response.json();
      if (data.ip) {
        console.log(`⚠️ Using server IP (may be IPv6): ${data.ip} (source: ${data.source})`);
        return { ip: data.ip, source: data.source, userAgent: data.userAgent };
      }
    }
  } catch (err) {
    console.warn(`⚠️ Server-side IP prefetch failed:`, err.message);
  }
  
  return { ip: null, source: null };
}

// Fetch IPv4 specifically - CRITICAL for CPX
// These services return IPv4 which matches what CPX sees when user clicks survey
// Also extracts country code from ipinfo.io for validation against URL country
// OPTIMIZED: All services race in parallel - fastest response wins
async function fetchClientIPv4() {
  const ipServices = [
    { 
      url: "https://ipinfo.io/json", 
      parser: (data) => ({ ip: data.ip, country: data.country, city: data.city, region: data.region, postal: data.postal }),
      hasCountry: true
    },
    { 
      url: "https://api.ipify.org?format=json", 
      parser: (data) => ({ ip: data.ip, country: null }), // ipify doesn't return country
      hasCountry: false
    },
  ];

  // Fire ALL services in parallel - use the first successful response
  const racePromises = ipServices.map(async (service) => {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 3000); // 3s timeout
    try {
      const response = await fetch(service.url, {
        signal: controller.signal,
        mode: "cors",
      });
      clearTimeout(timeoutId);

      if (!response.ok) throw new Error(`HTTP ${response.status}`);

      const contentType = response.headers.get("content-type") || "";
      let result;
      if (contentType.includes("application/json")) {
        const data = await response.json();
        result = service.parser(data);
      } else {
        const text = await response.text();
        result = service.parser(text);
      }
      if (result.ip && result.ip.match(/^[\d.:a-fA-F]+$/)) {
        console.log(`✅ Fetched client IP: ${result.ip} from ${service.url}`);
        if (result.country) {
          console.log(`🌍 IP country detected: ${result.country}`);
        }
        return { ip: result.ip, source: service.url, ipCountry: result.country, ipCity: result.city || null, ipRegion: result.region || null, ipPostal: result.postal || null };
      }
      throw new Error('Invalid IP result');
    } catch (err) {
      clearTimeout(timeoutId);
      console.warn(`⚠️ IP fetch failed from ${service.url}:`, err.message);
      throw err; // Re-throw so Promise.any skips this one
    }
  });

  try {
    return await Promise.any(racePromises);
  } catch {
    console.error("❌ Could not fetch client IP from any service");
    return { ip: null, source: null, ipCountry: null };
  }
}

// Generate device fingerprint for fraud detection
async function generateDeviceFingerprint() {
  const components = {
    userAgent: navigator.userAgent || "",
    language: navigator.language || "",
    platform: navigator.platform || "",
    timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone || "",
    screen: `${window.screen?.width || 0}x${window.screen?.height || 0}x${window.screen?.colorDepth || 0}`,
    hardwareConcurrency: navigator.hardwareConcurrency || 0,
    deviceMemory: navigator.deviceMemory || 0,
    maxTouchPoints: navigator.maxTouchPoints || 0,
  };

  const raw = JSON.stringify(components);

  const fallbackHash = () => {
    let hash = 5381;
    for (let i = 0; i < raw.length; i += 1) {
      hash = ((hash << 5) + hash) + raw.charCodeAt(i);
      hash &= 0xffffffff;
    }
    return `fp_${(hash >>> 0).toString(16)}`;
  };

  if (window.crypto?.subtle && window.TextEncoder) {
    const data = new TextEncoder().encode(raw);
    const digest = await window.crypto.subtle.digest("SHA-256", data);
    const hashArray = Array.from(new Uint8Array(digest));
    const hashHex = hashArray.map((b) => b.toString(16).padStart(2, "0")).join("");
    return { hash: `fp_${hashHex}`, components };
  }

  return { hash: fallbackHash(), components };
}

const UNSUBSTITUTED_CC_TOKENS = new Set([
  "{CC}",
  "[CC]",
  "[%CC%]",
  "%CC%",
  "[CC%]",
  "{COUNTRY}",
  "[COUNTRY]",
]);

function normalizeCountryCode(value) {
  const normalized = String(value || "").trim().toUpperCase();
  if (!normalized || UNSUBSTITUTED_CC_TOKENS.has(normalized)) {
    return "";
  }
  if (normalized === "GB") {
    return "UK";
  }
  return normalized;
}

function readCookie(name) {
  const match = document.cookie.split("; ").find((c) => c.startsWith(`${name}=`));
  return match ? decodeURIComponent(match.slice(name.length + 1)) : null;
}

// SFW quality: our own long-lived visitor id (cookie, mirrored in localStorage so
// clearing one keeps the other). Recognises re-entries; never leaves our domain.
const SFW_VISITOR_KEY = "sfw_vid";
function getSfwVisitorId() {
  let id = readCookie(SFW_VISITOR_KEY);
  try { id = id || localStorage.getItem(SFW_VISITOR_KEY); } catch { /* storage blocked */ }
  if (!id || !/^[A-Za-z0-9-]{8,64}$/.test(id)) id = generateTransId();
  document.cookie = `${SFW_VISITOR_KEY}=${id}; Max-Age=34560000; Path=/; SameSite=Lax; Secure`;
  try { localStorage.setItem(SFW_VISITOR_KEY, id); } catch { /* storage blocked */ }
  return id;
}

// Can this browser keep state? Android in-app browsers (WebView) have site
// storage off unless the app turns it on, and client surveys rely on it.
// Research Desk's in-app traffic dropped out twice as often as its normal
// mobile browser traffic (35% vs 17%, first entries, 2026-10-18); Cint's
// in-app traffic did not. Recorded to confirm the cause.
function storageWorks(store) {
  try {
    const k = "__sfw_probe";
    store.setItem(k, "1");
    const ok = store.getItem(k) === "1";
    store.removeItem(k);
    return ok;
  } catch {
    return false;
  }
}

function cookiesWork() {
  try {
    document.cookie = "__sfw_probe=1; Max-Age=60; Path=/; SameSite=Lax; Secure";
    const ok = document.cookie.indexOf("__sfw_probe=1") !== -1;
    document.cookie = "__sfw_probe=; Max-Age=0; Path=/";
    return ok;
  } catch {
    return false;
  }
}

function getBotSignals() {
  return {
    webdriver: Boolean(navigator.webdriver),
    headlessUA: /HeadlessChrome/i.test(navigator.userAgent || ""),
    languages: (navigator.languages || []).length,
    webview: /; wv\)/.test(navigator.userAgent || ""),
    // false when the browser's own storage is off (index.html then supplies an in-memory stand-in)
    localStorage: !(window.__sfwStorageShim || []).includes("localStorage") && Boolean(window.localStorage) && storageWorks(window.localStorage),
    sessionStorage: !(window.__sfwStorageShim || []).includes("sessionStorage") && Boolean(window.sessionStorage) && storageWorks(window.sessionStorage),
    cookies: cookiesWork(),
  };
}

// "Open in Chrome" split test for vendor-app in-app browsers (2026-10-18):
// Research Desk's in-app traffic dropped out of client surveys twice as often
// as its normal mobile browser traffic. Steps are logged so the two halves of
// the test can be compared on completes per landing.
function sendInAppEvent(event, arm, params) {
  try {
    publicFetch("/api/routing/inapp-event", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      keepalive: true,
      body: JSON.stringify({ event, arm, vid: params.vid || "", rid: params.rid || "", pid: params.pid || "" }),
    }).catch(() => {});
  } catch { /* logging must never block the visitor */ }
}

function chromeIntentUrl() {
  const { host, pathname, search } = window.location;
  const query = `${search}${search ? "&" : "?"}from_inapp=1`;
  const fallback = encodeURIComponent(`https://${host}${pathname}${query}`);
  return `intent://${host}${pathname}${query}#Intent;scheme=https;package=com.android.chrome;S.browser_fallback_url=${fallback};end`;
}

function extractEmailFromParams(params = {}) {
  const candidateKeys = [
    "email",
    "email_id",
    "emailid",
    "user_email",
    "mail",
    "mail_id",
    "mailid",
  ];

  for (const key of candidateKeys) {
    const value = String(params?.[key] || "").trim();
    if (value) {
      return value;
    }
  }

  return "";
}

export default function TrafficFlowParser() {
  const [urlParams, setUrlParams] = useState({});
  const [fullUrl, setFullUrl] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [profileError, setProfileError] = useState("");
  // Pre-screen answers (one question per page)
  const [countryAns, setCountryAns] = useState("");
  const [consentAns, setConsentAns] = useState("");
  const [dob, setDob] = useState("");
  const [stateAns, setStateAns] = useState({ confirm: "", value: "" });
  const [cityAns, setCityAns] = useState({ confirm: "", value: "" });
  // India: city from the list (or Other), the state when the city doesn't settle it, town for Other
  const [inCity, setInCity] = useState({ city: "", state: "", town: "" });
  const [postal, setPostal] = useState("");
  const [email, setEmail] = useState("");
  const [gender, setGender] = useState("");
  // Where the visitor's IP is (ipinfo.io, fetched on load): country / state / city
  const [geo, setGeo] = useState(null);
  const [geoDone, setGeoDone] = useState(false);
  // Which page is showing (a step key, see `steps`); ended = pre-screen terminate
  const [stepKey, setStepKey] = useState(null);
  const [ended, setEnded] = useState(false);
  // Bot check: question issued by the server; trap is a hidden field only bots fill.
  const [botAnswer, setBotAnswer] = useState("");
  const [botTrap, setBotTrap] = useState("");
  const [securityTerm, setSecurityTerm] = useState(false);
  // Survey routing: questions to ask (per project / country) and, for Paid Ads only, PII + panel consent
  const [landing, setLanding] = useState(null);
  // In-app browser offer: "offer" visitors choose Chrome or here; "control" see the normal page.
  const [inAppChoice, setInAppChoice] = useState(null);
  const inAppLoggedRef = useRef(false);
  const [answers, setAnswers] = useState({});
  const [pii, setPii] = useState({ firstName: "", lastName: "", phone: "", verifyConsent: false, panelConsent: false });
  // NOTE: retryCount removed - CPX forbids retries (each API call binds identity)
  const currentTransIdRef = useRef(null);
  // Ad clicks can't carry a per-person rid in the ad URL: minted once per visit,
  // so a pre-screen terminate and the survey entry share it.
  const adRidRef = useRef(null);
  const adClickRef = useRef(false); // /api/adpixel/landing: an ad visit, so no supplier rid is expected

  // Pre-fetched IP data (captured on page load for zero-delay allocation)
  const prefetchedIpRef = useRef(null);

  // ============================================
  // DEBUG DIAGNOSTICS - IP and Fingerprint tracking
  // ============================================
  const [diagnosticData, setDiagnosticData] = useState(null);
  const showDebug = new URLSearchParams(window.location.search).get('debug') === 'true';

  // ============================================
  // TASK 8: Frontend Click Safety - Debounce Protection
  // ============================================
  // Prevents double-click/rapid-click from triggering multiple API calls
  // CPX binds identity on each API call - multiple calls = multiple identities = rejection
  const isClickProcessingRef = useRef(false);
  const lastClickTimeRef = useRef(0);
  const CLICK_DEBOUNCE_MS = 2000; // 2 second debounce window

  useEffect(() => {
    const currentUrl = window.location.href;
    setFullUrl(currentUrl);

    const params = new URLSearchParams(window.location.search);
    const parsedParams = {};
    for (let [key, value] of params.entries()) parsedParams[key] = value;
    setUrlParams(parsedParams);

    publicFetch(`/api/routing/landing${window.location.search}`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((cfg) => {
        if (!cfg) { setLanding({}); return; }
        setLanding(cfg);
        if (cfg.inAppArm && !inAppLoggedRef.current) {
          inAppLoggedRef.current = true;
          sendInAppEvent("landing", cfg.inAppArm, parsedParams);
        }
      })
      .catch(() => setLanding({})); // no config: the pre-screen questions only

    // Ad pixels (page visit): the backend decides which -- the visit's own ad platform,
    // plus every platform for other takesurvey traffic (owner, 2026-11-30; switchable
    // on the server). Loaded before /api/store so Meta's _fbp cookie is set in time.
    publicFetch(`/api/adpixel/landing${window.location.search}`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        adClickRef.current = Boolean(data?.adClick);
        (data?.pixels || (data?.pixel ? [data.pixel] : [])).forEach((p) => fireLandingPixel(p));
      })
      .catch(() => {}); // never block the survey on a tracking failure

    // ZERO-DELAY OPTIMIZATION: Prefetch IP + fingerprint IN PARALLEL on page load
    // This eliminates the 3-9 second delay when user clicks PROCEED
    const prefetchAll = async () => {
      try {
        console.log('🚀 Prefetching IP + fingerprint in parallel...');
        const [ipData, fingerprint] = await Promise.all([
          fetchClientIP(),
          generateDeviceFingerprint(),
        ]);
        if (ipData.ip) {
          prefetchedIpRef.current = ipData;
          setGeo({ country: ipData.ipCountry || "", region: ipData.ipRegion || "", city: ipData.ipCity || "" });
          console.log(`✅ IP prefetched and cached: ${ipData.ip} (source: ${ipData.source})`);

          setDiagnosticData({
            ip: ipData.ip,
            ipSource: ipData.source,
            fingerprint: fingerprint.hash,
            fingerprintComponents: fingerprint.components,
            timestamp: new Date().toISOString(),
            userAgent: navigator.userAgent,
            countryCode: parsedParams.cc || 'not_provided'
          });
        }
      } catch (err) {
        console.warn('⚠️ Prefetch on load failed:', err.message);
      } finally {
        setGeoDone(true);
      }
    };
    prefetchAll();
  }, []);

  // Country shown in question 1: Cloudflare's IP country (server), else ipinfo, else the link's cc.
  const countryCode = normalizeCountryCode(landing?.country || geo?.country || urlParams.cc);
  const knownProfile = Boolean(landing?.knownProfile);
  const serverQuestions = (landing?.questions || [])
    .filter((q) => knownProfile || !PLACE_QUESTION_IDS.has(q.id));
  const serverPlaceQ = (id) => (landing?.questions || []).find((q) => q.id === id);

  // India (list from the server): city first, then the state only when the city
  // doesn't settle it (Delhi NCR and Chandigarh span states; Other asks it on the city page).
  const indiaList = !knownProfile && countryCode === "IN" ? landing?.indiaCities : null;
  const inEntry = indiaList ? indiaList.cities.find((c) => c.name === inCity.city) : null;
  const inNeedsState = Boolean(inEntry && inEntry.states.length > 1);
  const prescreen = indiaList
    ? PRESCREEN_STEPS.flatMap((s) => (s === "state" ? [] : s === "city" ? ["city", ...(inNeedsState ? ["in_state"] : [])] : [s]))
    : PRESCREEN_STEPS;

  const steps = [
    // Email is personal data: asked of ad-network (Paid Ads) traffic only (owner, 2026-12-06).
    ...(knownProfile ? [] : prescreen.filter((s) => (s !== "country" || countryCode) && (s !== "email" || landing?.pii?.required))),
    ...serverQuestions.map((q) => `q:${q.id}`),
    ...(landing?.pii?.required ? ["details"] : []),
    ...(landing?.botCheck ? ["security"] : []),
  ];
  const ready = landing !== null && (knownProfile || Boolean(countryCode) || geoDone);
  const current = steps.includes(stepKey) ? stepKey : steps[0];
  const stepIndex = steps.indexOf(current);
  const isLast = stepIndex === steps.length - 1;

  const stateValue = indiaList
    ? (inEntry && inEntry.states.length === 1 ? inEntry.states[0] : inCity.state)
    : (stateAns.confirm === "yes" && geo?.region ? geo.region : stateAns.value.trim());
  const cityValue = indiaList ? inCity.city : (cityAns.confirm === "yes" && geo?.city ? geo.city : cityAns.value.trim());
  const townValue = indiaList && inCity.city === indiaList.other.value ? inCity.town.trim() : "";
  const postalOk = countryCode === "IN" ? /^[1-9][0-9]{5}$/.test(postal.trim()) : /^[A-Za-z0-9 -]{3,10}$/.test(postal.trim());

  const respondentId = () => {
    if (urlParams.rid) return urlParams.rid;
    // The server knows every registered ad source; the built-in click ids cover a failed lookup.
    const isAdClick = adClickRef.current
      || ["utm_source", "fbclid", "gclid", "ttclid", "qclid", "rdt_cid", "oppref"].some((key) => urlParams[key]);
    if (!isAdClick) return "";
    adRidRef.current = adRidRef.current || `ad-${generateTransId()}`;
    return adRidRef.current;
  };

  // India: a 10-digit mobile number gets +91 (also accepts it typed with 0 / 91 / +91).
  const fullPhone = () => {
    if (countryCode !== "IN") return pii.phone.trim();
    const digits = pii.phone.replace(/\D/g, "").replace(/^(91|0)(?=[6-9][0-9]{9}$)/, "");
    return `+91${digits}`;
  };

  // Pre-screen terminate (not in the country, no consent, under 18): recorded by
  // the server, then on to the vendor's terminate redirect.
  const endPrescreen = async (reason) => {
    setEnded(true);
    try {
      const response = await publicFetch(`/api/store`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url: fullUrl,
          params: { ...urlParams, cc: countryCode, rid: respondentId() },
          prescreenTerm: reason,
          sfwVisitorId: getSfwVisitorId(),
          userAgent: navigator.userAgent,
        }),
      });
      const result = response.ok ? await response.json() : null;
      if (result?.redirect_url) setTimeout(() => { window.location.href = result.redirect_url; }, 1500);
    } catch (err) {
      console.warn("Pre-screen terminate could not be recorded:", err.message);
    }
  };

  const handleStore = useCallback(async () => {
    // ============================================
    // TASK 8: Frontend Click Safety - Debounce Check
    // ============================================
    // Block rapid clicks to prevent multiple API calls (CPX binds identity per call)
    const now = Date.now();
    const timeSinceLastClick = now - lastClickTimeRef.current;

    if (isClickProcessingRef.current) {
      console.log('🚫 Click blocked: Another request is already processing');
      return;
    }

    if (timeSinceLastClick < CLICK_DEBOUNCE_MS) {
      console.log(`🚫 Click blocked: Debounce active (${timeSinceLastClick}ms since last click, need ${CLICK_DEBOUNCE_MS}ms)`);
      return;
    }

    // Mark as processing and record click time
    isClickProcessingRef.current = true;
    lastClickTimeRef.current = now;

    // Check for required traffic parameters
    const vid = urlParams.vid;
    const ccFromUrl = normalizeCountryCode(urlParams.cc);
    const rid = respondentId();

    if (!vid || !rid) {
      isClickProcessingRef.current = false;  // Reset on validation failure
      alert("Missing required parameters: vid (vendor ID), rid (respondent ID)\nExample: ?vid=[%VID%]&cc=[%CC%]&panel=[%PANEL%]&rid=[%RID%]");
      return;
    }
    // Every page was checked as it was answered.
    setProfileError("");

    setLoading(true);
    setError(null);

    try {
      // ============================================
      // FRESH IP + FINGERPRINT IN PARALLEL (CRITICAL FIX)
      // ============================================
      // Mobile carriers (Jio, Airtel) rotate IPs frequently (30-60 seconds)
      // Prefetched IP from page load may be stale by the time user clicks
      // CPX validates: API call IP MUST match survey click IP
      // Solution: Fetch FRESH IP + fingerprint simultaneously
      console.log("🔄 Fetching FRESH IP + fingerprint in parallel...");
      const [ipResult_raw, fingerprint] = await Promise.all([
        fetchClientIP(),
        generateDeviceFingerprint(),
      ]);

      let ipResult = ipResult_raw;

      // If fresh fetch failed, use prefetched as emergency fallback
      if (!ipResult || !ipResult.ip) {
        console.log("⚠️ Fresh IP fetch failed, using prefetched IP as fallback...");
        ipResult = prefetchedIpRef.current;
        if (!ipResult || !ipResult.ip) {
          throw new Error("Failed to obtain client IP address. Please check your internet connection.");
        }
      } else if (prefetchedIpRef.current?.ip && prefetchedIpRef.current.ip !== ipResult.ip) {
        console.warn(`⚠️ IP ROTATION DETECTED: Prefetch=${prefetchedIpRef.current.ip}, Fresh=${ipResult.ip}`);
      }

      // Links without cc (ad clicks): the IP lookup that answers first (ipify) has no
      // country, so fall back to the country already known (Cloudflare, via the landing config).
      const effectiveCountryCode = normalizeCountryCode(
        ccFromUrl || ipResult?.ipCountry || prefetchedIpRef.current?.ipCountry || countryCode
      );
      if (!effectiveCountryCode) {
        isClickProcessingRef.current = false;
        setLoading(false);
        setError("Unable to determine country code. Please reload and try again.");
        return;
      }

      // Generate unique transaction ID for this survey attempt
      const transId = generateTransId();
      currentTransIdRef.current = transId;

      // Add timeout controller for better error handling
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(new DOMException("Request timed out after 60 seconds", "AbortError")), 60000); // 60 second timeout

      // Pre-screen answers (not asked of panel members: their profile has them)
      const born = knownProfile ? null : parseDob(dob);
      const placeAnswers = knownProfile ? {} : {
        ...(stateValue ? { p_state: stateValue } : {}),
        ...(cityValue ? { p_city: cityValue } : {}),
        ...(postal.trim() ? { p_zip: postal.trim() } : {}),
        ...(townValue ? { p_town: townValue } : {}),
      };
      const enteredEmail = landing?.pii?.required ? email.trim() : "";

      const response = await publicFetch(`/api/store`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        mode: "cors",
        signal: controller.signal,
        body: JSON.stringify({
          url: fullUrl,
          params: {
            ...urlParams,
            cc: effectiveCountryCode,
            rid,
          },
          // Meta Pixel cookies (if the pixel has set them on our domain)
          fbp: readCookie("_fbp"),
          fbc: readCookie("_fbc"),
          // Survey routing: qualification answers (+ state / city / postal code); PII only for Paid Ads traffic
          qualification: { ...answers, ...placeAnswers },
          ...(landing?.pii?.required ? { pii: { ...pii, email: enteredEmail, phone: fullPhone() } } : {}),
          // SFW quality score inputs
          sfwVisitorId: getSfwVisitorId(),
          botSignals: getBotSignals(),
          // PII from ad-network traffic only: no email for anyone else, not even from the link
          ...(landing?.pii?.required ? { email: enteredEmail || extractEmailFromParams(urlParams) } : {}),
          userAgent: navigator.userAgent,
          // IP data from server-side prefetch (fast) or fallback
          clientIp: ipResult.ip || null,
          ipSource: ipResult.source || "none",
          ipCountry: ipResult.ipCountry || null, // IP-detected country for validation
          ipCity:    ipResult.ipCity    || null, // IP-detected city
          ipRegion:  ipResult.ipRegion  || null, // IP-detected state/province
          ipPostal:  ipResult.ipPostal  || null, // IP-detected postal code
          deviceFingerprint: fingerprint?.hash || "",
          fingerprintComponents: fingerprint?.components || {},
          fingerprintSource: "client",
          trans_id: transId,
          // CPX User Profiling Parameters (CRITICAL for demographic survey matching);
          // panel members' come from their profile on the server.
          ...(born ? {
            birthday_day: born.day,
            birthday_month: born.month,
            birthday_year: born.year,
            gender: gender,
            zip_code: postal.trim(),
          } : {}),
          botCheck: { token: landing?.botCheck?.token || "", answer: botAnswer, trap: botTrap },
          inAppArm: landing?.inAppArm || undefined,
        }),
      });

      clearTimeout(timeoutId);

      if (response.ok) {
        const result = await response.json();
        if (result.security_retry && result.botCheck) {
          // A stale question or a first wrong answer: the server sends a new
          // question instead of ending the visit (a second wrong answer ends it).
          setLanding((prev) => ({ ...(prev || {}), botCheck: result.botCheck }));
          setBotAnswer("");
          setStepKey("security");
          setProfileError(result.retry_reason === "wrong_answer"
            ? "That answer wasn't right. Please answer this question to continue."
            : "Please answer this question to continue.");
          setLoading(false);
          isClickProcessingRef.current = false;
          return;
        }
        if (result.security_term) {
          // Security check failed: terminated (status "Security Term").
          setSecurityTerm(true);
          setLoading(false);
          if (result.redirect_url) setTimeout(() => { window.location.href = result.redirect_url; }, 1500);
          return;
        }
        const objectId = result.id;
        let entryLink = result.entry_link;
        const allocationSuccess = result.allocation_success;
        const allocationError = result.allocation_error;

        // Push survey allocation event to dataLayer for analytics
        try {
          if (window.dataLayer) {
            window.dataLayer.push({
              event: 'survey_allocated',
              country: effectiveCountryCode,
              vendor: urlParams.vid
            });
          }
        } catch {
          // non-blocking
        }

        // Check if survey was allocated successfully
        if (allocationSuccess && entryLink) {
          // CRITICAL: Do NOT modify the CPX href. Use server-side HTTP redirect.
          window.location.href = buildApiUrl(`/cpx/redirect?id=${objectId}`);
        } else {
          // NO SURVEYS AVAILABLE — redirect to vendor terminate URL
          const terminateUrl = result.redirect_url;
          if (terminateUrl) {
            window.location.href = terminateUrl;
            return;
          }

          let errorMsg;
          if (allocationError && allocationError.includes("only available for participants")) {
            errorMsg = allocationError;
          } else if (allocationError) {
            errorMsg = `No surveys available for your profile: ${allocationError}`;
          } else {
            errorMsg = "No surveys are currently available for your profile. This is normal - please check back later.";
          }
          setError(errorMsg);
          setLoading(false);
          isClickProcessingRef.current = false;  // TASK 8: Reset click guard on no surveys
        }
      } else {
        const errorData = await response.json().catch(() => ({ detail: "Unknown error" }));
        throw new Error(errorData.detail || "Failed to store data");
      }
    } catch (err) {
      console.error("Store error:", err);

      // Provide user-friendly error messages
      let errorMessage = err.message;
      if (err.name === "AbortError") {
        errorMessage = "The request took too long. Please try again in a moment.";
      } else if (err.message === "Failed to fetch") {
        errorMessage = "Network error. Please disable any VPN or ad-blockers and try again, or check your internet connection.";
      }

      setError(errorMessage);
      setLoading(false);
      isClickProcessingRef.current = false;  // TASK 8: Reset click guard on error
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [urlParams, fullUrl, landing, answers, pii, botAnswer, botTrap, dob, gender, email, postal, stateValue, cityValue, townValue, knownProfile, countryCode]);

  // A panel member back from our own projects (after=projects) goes straight on to
  // CPX / Cint: nothing to ask them, so don't make them press Proceed again.
  const autoContinuedRef = useRef(false);
  useEffect(() => {
    if (autoContinuedRef.current || !landing || !urlParams || urlParams.after !== "projects") return;
    if (!landing.knownProfile || (landing.questions || []).length || landing.pii?.required) return;
    autoContinuedRef.current = true;
    handleStore();
  }, [landing, urlParams, handleStore]);

  // Is the current page answered? Returns an error message, or "" when it is.
  const pageProblem = () => {
    switch (current) {
      case "country": return countryAns ? "" : "Please select an answer";
      case "consent": return consentAns ? "" : "Please select an answer";
      case "dob": return parseDob(dob) ? "" : "Please enter your date of birth as DD/MM/YYYY";
      case "state": return stateValue ? "" : (geo?.region && !stateAns.confirm ? "Please select an answer" : "Please enter your state");
      case "city":
        if (indiaList) {
          if (!inCity.city) return "Please select your city";
          return inCity.city === indiaList.other.value && !inCity.state ? "Please select your state" : "";
        }
        return cityValue ? "" : (geo?.city && !cityAns.confirm ? "Please select an answer" : "Please enter your city");
      case "in_state": return inCity.state ? "" : "Please select your state";
      case "postal": return postalOk ? "" : (countryCode === "IN" ? "Please enter your 6-digit postal code" : "Please enter a valid postal code");
      case "email": return EMAIL_RE.test(email.trim()) ? "" : "Please enter a valid email address";
      case "gender": return gender ? "" : "Please select your gender";
      case "details":
        if (!pii.firstName.trim() || !pii.lastName.trim()) return "Please enter your first and last name";
        if (countryCode === "IN" ? !/^[6-9][0-9]{9}$/.test(pii.phone.replace(/\D/g, "").replace(/^(91|0)(?=[6-9][0-9]{9}$)/, ""))
          : !/^\+?[0-9 ()-]{7,20}$/.test(pii.phone.trim())) return "Please enter a valid mobile number";
        if (!pii.verifyConsent) return "Please agree to the use of your details for verification to continue";
        return "";
      case "security": return botAnswer ? "" : "Please answer the question";
      default: {
        const q = serverQuestions.find((x) => `q:${x.id}` === current);
        if (!q || isAnswered(q, answers[q.id])) return "";
        return q.type === "text" && answers[q.id] ? `Please check: ${q.text}` : "Please answer the question";
      }
    }
  };

  const handleSubmit = (e) => {
    e?.preventDefault();
    if (loading || ended || securityTerm) return;
    const problem = pageProblem();
    if (problem) { setProfileError(problem); return; }
    setProfileError("");
    if (current === "country" && countryAns === "no") return endPrescreen("country");
    if (current === "consent" && consentAns === "no") return endPrescreen("consent");
    if (current === "dob" && parseDob(dob).age < 18) return endPrescreen("underage");
    if (isLast || !current) { handleStore(); return; }
    setStepKey(steps[stepIndex + 1]);
    window.scrollTo(0, 0);
  };

  const goBack = () => {
    if (stepIndex > 0 && !loading) {
      setProfileError("");
      setStepKey(steps[stepIndex - 1]);
    }
  };

  const clearError = () => { if (profileError) setProfileError(""); };

  const renderStep = () => {
    switch (current) {
      case "country":
        return (
          <>
            <h2 className="sq-title">Are you currently living in {countryName(countryCode)}?</h2>
            <p className="sq-sub">Select only one</p>
            <OptionCards name="country" value={countryAns} onChange={(v) => { setCountryAns(v); clearError(); }}
              options={[{ value: "yes", label: `Yes, I am from ${countryName(countryCode)}.` }, { value: "no", label: "No, I live in another country" }]} />
          </>
        );
      case "consent":
        return (
          <>
            <h2 className="sq-title">We collect some data to make your survey experience better. Your information is always anonymous.</h2>
            <h3 className="sq-title sq-title-2">Ready to start the survey?</h3>
            <OptionCards name="consent" value={consentAns} onChange={(v) => { setConsentAns(v); clearError(); }}
              options={[{ value: "yes", label: "Agree and let's start the survey!" }, { value: "no", label: "No, thanks" }]} />
          </>
        );
      case "dob":
        return (
          <>
            <h2 className="sq-title"><label htmlFor="dob">What is your date of birth?</label></h2>
            <p className="sq-sub">DD/MM/YYYY, e.g. 25/08/1990</p>
            <input id="dob" className="sq-input" type="text" inputMode="numeric" autoComplete="bday" autoFocus
              placeholder="DD/MM/YYYY" maxLength={10} value={dob}
              onChange={(e) => { setDob(formatDob(e.target.value)); clearError(); }} />
          </>
        );
      case "state":
        return <PlaceStep kind="state" detected={geo?.region} serverQ={serverPlaceQ("p_state")} answer={stateAns}
          onChange={(a) => { setStateAns(a); clearError(); }} />;
      case "city":
        if (indiaList) {
          return <IndiaCityStep list={indiaList} detected={findIndiaCity(indiaList, geo?.city)} value={inCity}
            onChange={(v) => { setInCity(v); clearError(); }} />;
        }
        return <PlaceStep kind="city" detected={geo?.city} serverQ={serverPlaceQ("p_city")} answer={cityAns}
          onChange={(a) => { setCityAns(a); clearError(); }} />;
      case "in_state":
        return (
          <>
            <h2 className="sq-title">Which state do you live in?</h2>
            <p className="sq-sub">{inEntry?.label}</p>
            <OptionCards name="in-state" value={inCity.state} onChange={(v) => { setInCity((c) => ({ ...c, state: v })); clearError(); }}
              options={(inEntry?.states || []).map((st) => ({ value: st, label: st }))} />
          </>
        );
      case "postal":
        return (
          <>
            <h2 className="sq-title"><label htmlFor="postal">What is your postal code?</label></h2>
            <p className="sq-sub">{countryCode === "IN" ? "Example: 123456" : "Example: SW1A 1AA"}</p>
            <input id="postal" className="sq-input" type="text" autoComplete="postal-code" autoFocus maxLength={10}
              inputMode={countryCode === "IN" ? "numeric" : "text"} value={postal}
              onChange={(e) => { setPostal(e.target.value); clearError(); }} />
          </>
        );
      case "email":
        return (
          <>
            <h2 className="sq-title"><label htmlFor="email">What is your email address?</label></h2>
            <p className="sq-sub">name@mail.com</p>
            <input id="email" className="sq-input" type="email" autoComplete="email" autoFocus value={email}
              onChange={(e) => { setEmail(e.target.value); clearError(); }} />
          </>
        );
      case "gender":
        return (
          <>
            <h2 className="sq-title">What is your gender?</h2>
            <p className="sq-sub">Select only one</p>
            <OptionCards name="gender" value={gender} onChange={(v) => { setGender(v); clearError(); }}
              options={[{ value: "m", label: "Male" }, { value: "f", label: "Female" }]} />
          </>
        );
      case "details":
        return (
          <>
            <h2 className="sq-title">Almost done!</h2>
            <p className="sq-sub">Just a few details so we can verify your responses.</p>
            <div className="sq-fields">
              {[
                { key: "firstName", label: "First name", type: "text", auto: "given-name", placeholder: "e.g. Priya" },
                { key: "lastName", label: "Last name", type: "text", auto: "family-name", placeholder: "e.g. Sharma" },
              ].map((f) => (
                <div key={f.key} className="sq-field">
                  <label htmlFor={`pii-${f.key}`}>{f.label}</label>
                  <input id={`pii-${f.key}`} type={f.type} autoComplete={f.auto} placeholder={f.placeholder}
                    className="sq-input" value={pii[f.key]}
                    onChange={(e) => { setPii((prev) => ({ ...prev, [f.key]: e.target.value })); clearError(); }} />
                </div>
              ))}
              <div className="sq-field sq-field-wide">
                <label htmlFor="pii-phone">Mobile number</label>
                <div className={countryCode === "IN" ? "sq-phone" : undefined}>
                  {countryCode === "IN" && <span className="sq-phone-cc" aria-hidden="true">+91</span>}
                  <input id="pii-phone" type="tel" autoComplete="tel-national" inputMode="tel"
                    placeholder={countryCode === "IN" ? "98765 43210" : "Phone number"} maxLength={20}
                    className="sq-input" value={pii.phone}
                    onChange={(e) => { setPii((prev) => ({ ...prev, phone: e.target.value })); clearError(); }} />
                </div>
              </div>
            </div>
            <div className="sq-consents">
              {[
                { key: "verifyConsent", text: landing.pii.verifyText, tag: "Required" },
                { key: "panelConsent", text: landing.pii.panelText.replace(/^Optional:\s*/i, ""), tag: "Optional" },
              ].map((c) => (
                <label key={c.key} className={`sq-consent${pii[c.key] ? " selected" : ""}`}>
                  <input type="checkbox" checked={pii[c.key]}
                    onChange={(e) => { setPii((prev) => ({ ...prev, [c.key]: e.target.checked })); clearError(); }} />
                  <span>
                    <span className={`sq-tag${c.tag === "Required" ? " sq-tag-req" : ""}`}>{c.tag}</span>
                    {c.text}
                  </span>
                </label>
              ))}
            </div>
            <p className="sq-privacy"><span aria-hidden="true">🔒</span> Your details are kept private and secure.</p>
          </>
        );
      case "security":
        return (
          <>
            <p className="sq-badge"><span aria-hidden="true">🛡️</span> Security check</p>
            <h2 className="sq-title">{landing.botCheck.text}</h2>
            <p className="sq-sub">
              {landing.botCheck.attempt > 0 ? "Please answer carefully. Another wrong answer ends this survey." : "Please answer carefully."}
            </p>
            <OptionCards name="botcheck" value={botAnswer} onChange={(v) => { setBotAnswer(v); clearError(); }}
              options={landing.botCheck.options.map((o) => ({ value: o, label: o }))} />
          </>
        );
      default: {
        const q = serverQuestions.find((x) => `q:${x.id}` === current);
        if (!q) return null;
        return (
          <QuestionField q={q} value={answers[q.id]}
            onChange={(value) => { setAnswers((prev) => ({ ...prev, [q.id]: value })); clearError(); }} />
        );
      }
    }
  };

  return (
    <div className="survey-container">
      <div className="survey-card">
        <img src="/SF.png" alt="SurveyFieldwork Logo" className="survey-logo" />

        {landing?.inAppArm === "offer" && !inAppChoice && (
          <div style={{ margin: "16px 0", padding: "16px", borderRadius: "12px", background: "#eff6ff", border: "2px solid #3b82f6", textAlign: "left" }}>
            <p style={{ margin: "0 0 10px", fontWeight: 700, color: "#1e3a8a", fontSize: "15px" }}>
              This survey works best in your phone's browser.
            </p>
            <button
              type="button"
              onClick={() => { sendInAppEvent("open_clicked", "offer", urlParams); setTimeout(() => { window.location.href = chromeIntentUrl(); }, 150); }}
              style={{ width: "100%", padding: "12px", border: "none", borderRadius: "8px", background: "#2563eb", color: "#fff", fontSize: "16px", fontWeight: 700, cursor: "pointer" }}
            >
              Open in Chrome
            </button>
            <button
              type="button"
              onClick={() => { sendInAppEvent("continued", "offer", urlParams); setInAppChoice("here"); }}
              style={{ width: "100%", marginTop: "8px", padding: "10px", border: "none", background: "transparent", color: "#1e40af", fontSize: "14px", textDecoration: "underline", cursor: "pointer" }}
            >
              Continue here
            </button>
          </div>
        )}

        {/* Hidden trap field: people never see it; bots that fill every input are stopped. */}
        <div aria-hidden="true" style={{ position: "absolute", left: "-10000px", top: "auto", width: "1px", height: "1px", overflow: "hidden" }}>
          <label>Leave this field empty<input type="text" name="website" tabIndex={-1} autoComplete="off" value={botTrap} onChange={(e) => setBotTrap(e.target.value)} /></label>
        </div>

        {ended ? (
          <div className="sq-step" role="status">
            <h2 className="sq-title">Thank you for your time</h2>
            <p className="sq-sub">Unfortunately you don't qualify for this survey. You will be redirected shortly.</p>
          </div>
        ) : securityTerm ? (
          <div role="alert" style={{ margin: "20px 0", padding: "16px", borderRadius: "10px", background: "#fef2f2", border: "2px solid #dc2626", color: "#991b1b", textAlign: "left" }}>
            <strong>Security check failed.</strong> We couldn't verify this response, so this survey has ended. You will be redirected shortly.
          </div>
        ) : !ready ? (
          <div className="survey-spinner" aria-label="Loading" />
        ) : (
          <form className="sq-step" onSubmit={handleSubmit} noValidate>
            {steps.length > 1 && (
              <div className="sq-progress" aria-hidden="true">
                <div style={{ width: `${Math.round(((stepIndex + 1) / steps.length) * 100)}%` }} />
              </div>
            )}

            {current ? renderStep() : (
              <>
                <h2 className="sq-title">Thank you for agreeing to participate in our survey</h2>
                <p className="sq-sub">Your responses will be kept confidential and used in aggregate only.</p>
              </>
            )}

            {profileError && <p className="sq-error" role="alert">{profileError}</p>}

            {error && (
              <div className="sq-error" role="alert">
                <strong>Error:</strong> {error}
                <br />
                <button type="button" className="sq-back" onClick={handleStore}>Try again</button>
              </div>
            )}

            <button type="submit" className="survey-button sq-submit" disabled={loading}>
              {loading ? "Processing..." : current ? "Submit" : "Proceed"}
            </button>
            {stepIndex > 0 && !loading && (
              <button type="button" className="sq-back" onClick={goBack}>← Back</button>
            )}
          </form>
        )}

        {/* DEBUG DIAGNOSTIC PANEL - Only shows when ?debug=true in URL */}
        {showDebug && diagnosticData && (
          <div style={{
            marginTop: "30px",
            padding: "15px",
            backgroundColor: "#f5f5f5",
            border: "1px solid #ddd",
            borderRadius: "8px",
            fontSize: "12px",
            fontFamily: "monospace",
            textAlign: "left",
            wordBreak: "break-all"
          }}>
            <h4 style={{ margin: "0 0 10px 0", color: "#666" }}>🔧 CPX Diagnostic Info</h4>
            <div><strong>IP Address:</strong> {diagnosticData.ip}</div>
            <div><strong>IP Source:</strong> {diagnosticData.ipSource}</div>
            <div><strong>Country Code:</strong> {diagnosticData.countryCode}</div>
            <div><strong>Device Fingerprint:</strong> {diagnosticData.fingerprint}</div>
            <div><strong>Detected place:</strong> {geo ? `${geo.city || "?"}, ${geo.region || "?"}, ${geo.country || "?"}` : "—"}</div>
            <div><strong>Timestamp:</strong> {diagnosticData.timestamp}</div>
          </div>
        )}
      </div>
    </div>
  );
}
