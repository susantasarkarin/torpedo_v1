import { useState, useEffect, useRef, useCallback } from "react";
import { buildApiUrl } from "../../config"
import { publicFetch } from "../../utils/api"
import { fireLandingPixel } from "../../utils/adPixels";
import "./TrafficFlowParser.css";

// Date of birth and gender are not asked on this page for anyone (only the
// security check). Panel members' come from their panel profile on the server.
const ASK_DOB_GENDER = false;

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

const fieldLabel = { display: "block", marginBottom: "8px", fontWeight: "500", color: "#333" };
const fieldInput = { width: "100%", boxSizing: "border-box", padding: "12px 16px", fontSize: "16px", border: "1px solid #ccc", borderRadius: "8px", outline: "none" };
const fieldChip = { display: "flex", alignItems: "center", gap: "8px", padding: "8px 0", fontSize: "15px", color: "#333" };

function QuestionField({ q, value, onChange }) {
  const id = `q-${q.id}`;
  const required = <span style={{ color: "#c00" }}>*</span>;
  if (q.type === "text") {
    return (
      <div style={{ margin: "20px 0", textAlign: "left" }}>
        <label htmlFor={id} style={fieldLabel}>{q.text} {required}</label>
        <input id={id} type="text" inputMode={/\[0-9\]/.test(q.pattern || "") ? "numeric" : "text"}
          placeholder={q.placeholder || ""} value={value || ""} onChange={(e) => onChange(e.target.value)} style={fieldInput} />
      </div>
    );
  }
  if (q.type === "multi") {
    const chosen = Array.isArray(value) ? value : [];
    const none = chosen.includes("none");
    const toggle = (v) => onChange(chosen.includes(v) ? chosen.filter((x) => x !== v) : [...chosen.filter((x) => x !== "none"), v]);
    return (
      <div style={{ margin: "20px 0", textAlign: "left" }}>
        <span style={fieldLabel}>{q.text} {required}</span>
        {q.options.map((o) => (
          <label key={o.value} style={fieldChip}>
            <input type="checkbox" checked={chosen.includes(o.value)} onChange={() => toggle(o.value)} />
            {o.label}
          </label>
        ))}
        {q.noneLabel && (
          <label style={fieldChip}>
            <input type="checkbox" checked={none} onChange={() => onChange(none ? [] : ["none"])} />
            {q.noneLabel}
          </label>
        )}
      </div>
    );
  }
  if (q.type === "children") {
    const ages = Array.isArray(value) ? value : null;
    const setCount = (n) => onChange(n === "" ? undefined : Array.from({ length: Number(n) }, (_, i) => (ages && ages[i] !== undefined ? ages[i] : "")));
    return (
      <div style={{ margin: "20px 0", textAlign: "left" }}>
        <label htmlFor={id} style={fieldLabel}>{q.text} {required}</label>
        <select id={id} value={ages ? String(ages.length) : ""} onChange={(e) => setCount(e.target.value)} style={fieldInput}>
          <option value="">Select…</option>
          {Array.from({ length: (q.max || 6) + 1 }, (_, n) => (
            <option key={n} value={n}>{n === 0 ? "None" : n}</option>
          ))}
        </select>
        {(ages || []).map((age, i) => (
          <div key={i} style={{ marginTop: "10px" }}>
            <label htmlFor={`${id}-${i}`} style={{ ...fieldLabel, fontWeight: "400" }}>{q.ageText || "Age of child"} {i + 1}</label>
            <select id={`${id}-${i}`} value={age} style={fieldInput}
              onChange={(e) => onChange(ages.map((a, j) => (j === i ? e.target.value : a)))}>
              <option value="">Select…</option>
              {Array.from({ length: 18 }, (_, a) => (
                <option key={a} value={a}>{a === 0 ? "Under 1 year" : `${a} year${a === 1 ? "" : "s"}`}</option>
              ))}
            </select>
          </div>
        ))}
      </div>
    );
  }
  return (
    <div style={{ margin: "20px 0", textAlign: "left" }}>
      <label htmlFor={id} style={fieldLabel}>{q.text} {required}</label>
      <select id={id} value={value || ""} onChange={(e) => onChange(e.target.value)} style={fieldInput}>
        <option value="">Select…</option>
        {q.options.map((o) => (
          <option key={o.value} value={o.value}>{o.label}</option>
        ))}
      </select>
    </div>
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
  const [birthdayDay, setBirthdayDay] = useState("");
  const [birthdayMonth, setBirthdayMonth] = useState("");
  const [birthdayYear, setBirthdayYear] = useState("");
  const [gender, setGender] = useState("");
  const [profileError, setProfileError] = useState("");
  // Bot check: question issued by the server; trap is a hidden field only bots fill.
  const [botAnswer, setBotAnswer] = useState("");
  const [botTrap, setBotTrap] = useState("");
  const [securityTerm, setSecurityTerm] = useState(false);
  // Survey routing: questions to ask (per project / country) and, for Paid Ads only, PII + panel consent
  const [landing, setLanding] = useState(null);
  // DOB + gender only where the project screens on age/gender (server decides; never panel members).
  const askDobGender = ASK_DOB_GENDER || Boolean(landing?.askProfile);
  // In-app browser offer: "offer" visitors choose Chrome or here; "control" see the normal page.
  const [inAppChoice, setInAppChoice] = useState(null);
  const inAppLoggedRef = useRef(false);
  const [answers, setAnswers] = useState({});
  const [pii, setPii] = useState({ firstName: "", lastName: "", email: "", phone: "", verifyConsent: false, panelConsent: false });
  // NOTE: retryCount removed - CPX forbids retries (each API call binds identity)
  const currentTransIdRef = useRef(null);
  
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
        if (!cfg) return;
        setLanding(cfg);
        if (cfg.inAppArm && !inAppLoggedRef.current) {
          inAppLoggedRef.current = true;
          sendInAppEvent("landing", cfg.inAppArm, parsedParams);
        }
      })
      .catch(() => {}); // no config = today's form (DOB + gender only)

    // Ad pixels (page visit): the backend decides which -- the visit's own ad platform,
    // plus every platform for other takesurvey traffic (owner, 2026-11-30; switchable
    // on the server). Loaded before /api/store so Meta's _fbp cookie is set in time.
    publicFetch(`/api/adpixel/landing${window.location.search}`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => (data?.pixels || (data?.pixel ? [data.pixel] : [])).forEach((p) => fireLandingPixel(p)))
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
          
          console.log('📊 CPX DIAGNOSTIC DATA:', {
            ip: ipData.ip,
            ipSource: ipData.source,
            fingerprint: fingerprint.hash,
            countryCode: parsedParams.cc,
            components: fingerprint.components
          });
        }
      } catch (err) {
        console.warn('⚠️ Prefetch on load failed:', err.message);
      }
    };
    prefetchAll();
  }, []);

  // NOTE: triggerSurveySync removed - CPX forbids sync/retry flows
  // Each CPX API call binds identity. Retry = new identity = violation.

  // NOTE: Polling removed - user is redirected to survey page entirely
  // Survey completion is tracked via CPX callbacks to our backend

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
    // Ad clicks (Meta/Google/TikTok) can't carry a per-person rid in the ad URL — mint one here.
    const isAdClick = Boolean(urlParams.fbclid || urlParams.gclid || urlParams.ttclid || urlParams.utm_source);
    const rid = urlParams.rid || (isAdClick ? `ad-${generateTransId()}` : "");

    if (!vid || !rid) {
      isClickProcessingRef.current = false;  // Reset on validation failure
      alert("Missing required parameters: vid (vendor ID), rid (respondent ID)\nExample: ?vid=[%VID%]&cc=[%CC%]&panel=[%PANEL%]&rid=[%RID%]");
      return;
    }

    // Validate profiling data (only when the project screens on age/gender).
    if (askDobGender && (!birthdayDay || !birthdayMonth || !birthdayYear)) {
      isClickProcessingRef.current = false;
      setProfileError("Please enter your complete date of birth");
      return;
    }
    if (askDobGender && !gender) {
      isClickProcessingRef.current = false;
      setProfileError("Please select your gender");
      return;
    }
    if (landing?.botCheck && !botAnswer) {
      isClickProcessingRef.current = false;
      setProfileError("Please answer the quick question");
      return;
    }
    const unanswered = (landing?.questions || []).find((q) => !isAnswered(q, answers[q.id]));
    if (unanswered) {
      isClickProcessingRef.current = false;
      setProfileError(unanswered.type === "text" && answers[unanswered.id]
        ? `Please check: ${unanswered.text}`
        : `Please answer: ${unanswered.text}`);
      return;
    }
    if (landing?.pii?.required) {
      if (!pii.firstName.trim() || !pii.lastName.trim()) {
        isClickProcessingRef.current = false;
        setProfileError("Please enter your first and last name");
        return;
      }
      if (!/^[^@\s]+@[^@\s]+\.[^@\s]{2,}$/.test(pii.email.trim())) {
        isClickProcessingRef.current = false;
        setProfileError("Please enter a valid email address");
        return;
      }
      if (!/^\+?[0-9 ()-]{7,20}$/.test(pii.phone.trim())) {
        isClickProcessingRef.current = false;
        setProfileError("Please enter a valid phone number");
        return;
      }
      if (!pii.verifyConsent) {
        isClickProcessingRef.current = false;
        setProfileError("Please agree to the use of your details for verification to continue");
        return;
      }
    }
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
      } else {
        console.log(`✅ Using FRESH IP: ${ipResult.ip} (source: ${ipResult.source})`);

        // Compare with prefetched IP to detect rotation
        if (prefetchedIpRef.current && prefetchedIpRef.current.ip) {
          const prefetchedIp = prefetchedIpRef.current.ip;
          if (prefetchedIp !== ipResult.ip) {
            console.warn(`⚠️ IP ROTATION DETECTED: Prefetch=${prefetchedIp}, Fresh=${ipResult.ip}`);
            console.warn(`   This is common on mobile networks and would cause CPX screenout if we used prefetch!`);
          } else {
            console.log(`✅ IP consistent: ${ipResult.ip} (no rotation since page load)`);
          }
        }
      }

      const effectiveCountryCode = normalizeCountryCode(
        ccFromUrl || ipResult?.ipCountry || prefetchedIpRef.current?.ipCountry
      );
      if (!effectiveCountryCode) {
        isClickProcessingRef.current = false;
        setLoading(false);
        setError("Unable to determine country code. Please reload and try again.");
        return;
      }

      console.log(`🔐 Device fingerprint: ${fingerprint?.hash?.substring(0, 20)}...`);

      // Generate unique transaction ID for this survey attempt
      const transId = generateTransId();
      currentTransIdRef.current = transId;
      console.log(`🆔 Generated trans_id: ${transId}`);

      // NOTE: Removed preRegisterTransaction call to reduce latency
      // Transaction tracking is now handled by the backend

      // Add timeout controller for better error handling
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(new DOMException("Request timed out after 60 seconds", "AbortError")), 60000); // 60 second timeout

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
          // Survey routing: qualification answers; PII only for Paid Ads traffic
          qualification: answers,
          ...(landing?.pii?.required ? { pii: { ...pii, email: pii.email.trim(), phone: pii.phone.trim() } } : {}),
          // SFW quality score inputs
          sfwVisitorId: getSfwVisitorId(),
          botSignals: getBotSignals(),
          email: extractEmailFromParams(urlParams),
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
          // asked only when the project screens on age/gender; panel members' come from their profile.
          ...(!askDobGender ? {} : {
            birthday_day: parseInt(birthdayDay, 10),
            birthday_month: parseInt(birthdayMonth, 10),
            birthday_year: parseInt(birthdayYear, 10),
            gender: gender,
          }),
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
        const recordType = result.type || "unknown";
        let entryLink = result.entry_link;
        const allocationSuccess = result.allocation_success;
        const allocationError = result.allocation_error;
        const debugInfo = result.debug_info;

        console.log(`✅ Traffic record created: ${objectId} (type: ${recordType})`);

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
          console.log(`✅ Survey allocated successfully, redirecting via HTTP: ${entryLink}`);

          // Pure HTTP redirect handled by backend (no JS redirect to CPX)
          window.location.href = buildApiUrl(`/cpx/redirect?id=${objectId}`);
        } else {
          // ===============================================================
          // NO SURVEYS AVAILABLE — redirect to vendor terminate URL
          // ===============================================================
          const terminateUrl = result.redirect_url;
          if (terminateUrl) {
            console.log(`🔀 No surveys available, redirecting to vendor terminate: ${terminateUrl}`);
            window.location.href = terminateUrl;
            return;
          }
          
          // Fallback: show error if no redirect URL provided
          if (allocationError) {
            console.log(`ℹ️ No surveys available: ${allocationError}`);
          }
          if (debugInfo) {
            console.log(`🔍 Debug info:`, debugInfo);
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
  }, [urlParams, fullUrl, birthdayDay, birthdayMonth, birthdayYear, gender, landing, answers, pii, botAnswer, botTrap]);

  // A panel member back from our own projects (after=projects) goes straight on to
  // CPX / Cint: nothing to ask them, so don't make them press Proceed again.
  const autoContinuedRef = useRef(false);
  useEffect(() => {
    if (autoContinuedRef.current || !landing || !urlParams || urlParams.after !== "projects") return;
    if (!landing.knownProfile || (landing.questions || []).length || landing.pii?.required) return;
    autoContinuedRef.current = true;
    handleStore();
  }, [landing, urlParams, handleStore]);

  // Auto-trigger removed - user must click the "Next" button manually
  // This was causing the system to automatically click the button
  // useEffect(() => {
  //   if (hasAutoTriggered.current) return;
  //   if (urlParams.vid && urlParams.cc && urlParams.rid && fullUrl) {
  //     hasAutoTriggered.current = true;
  //     handleStore();
  //   }
  // }, [urlParams, fullUrl, handleStore]);

  return (
    <div className="survey-container">
      <div className="survey-card">
        <img src="/SF.png" alt="SurveyFieldwork Logo" className="survey-logo" />
        <h1 className="survey-title">
          Thank You for Agreeing To Participate In Our Survey
        </h1>
        <p className="survey-text">
          Your opinions are important to us. Kindly provide honest and thoughtful responses for each question in order to make your participation count.
        </p>
        <p className="survey-text highlight">
          Your responses will be kept confidential and will be used in aggregate only.
        </p>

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

        {askDobGender && (
        <>
        {/* Date of Birth - mandatory for CPX demographic targeting */}
        <div style={{ margin: "20px 0", textAlign: "left" }}>
          <label style={{ display: "block", marginBottom: "8px", fontWeight: "500", color: "#333" }}>
            Date of Birth <span style={{ color: "#c00" }}>*</span>
          </label>
          <div style={{ display: "flex", gap: "10px" }}>
            <select
              value={birthdayDay}
              onChange={(e) => {
                setBirthdayDay(e.target.value);
                if (profileError) setProfileError("");
              }}
              style={{
                flex: "1",
                padding: "12px 16px",
                fontSize: "16px",
                border: profileError && !birthdayDay ? "2px solid #c00" : "1px solid #ccc",
                borderRadius: "8px",
                outline: "none",
              }}
            >
              <option value="">Day</option>
              {Array.from({ length: 31 }, (_, i) => i + 1).map(day => (
                <option key={day} value={day}>{day}</option>
              ))}
            </select>
            <select
              value={birthdayMonth}
              onChange={(e) => {
                setBirthdayMonth(e.target.value);
                if (profileError) setProfileError("");
              }}
              style={{
                flex: "1",
                padding: "12px 16px",
                fontSize: "16px",
                border: profileError && !birthdayMonth ? "2px solid #c00" : "1px solid #ccc",
                borderRadius: "8px",
                outline: "none",
              }}
            >
              <option value="">Month</option>
              <option value="1">January</option>
              <option value="2">February</option>
              <option value="3">March</option>
              <option value="4">April</option>
              <option value="5">May</option>
              <option value="6">June</option>
              <option value="7">July</option>
              <option value="8">August</option>
              <option value="9">September</option>
              <option value="10">October</option>
              <option value="11">November</option>
              <option value="12">December</option>
            </select>
            <select
              value={birthdayYear}
              onChange={(e) => {
                setBirthdayYear(e.target.value);
                if (profileError) setProfileError("");
              }}
              style={{
                flex: "1",
                padding: "12px 16px",
                fontSize: "16px",
                border: profileError && !birthdayYear ? "2px solid #c00" : "1px solid #ccc",
                borderRadius: "8px",
                outline: "none",
              }}
            >
              <option value="">Year</option>
              {Array.from({ length: 81 }, (_, i) => new Date().getFullYear() - 18 - i).map(year => (
                <option key={year} value={year}>{year}</option>
              ))}
            </select>
          </div>
        </div>

        {/* Gender - mandatory for CPX demographic targeting */}
        <div style={{ margin: "20px 0", textAlign: "left" }}>
          <label style={{ display: "block", marginBottom: "8px", fontWeight: "500", color: "#333" }}>
            Gender <span style={{ color: "#c00" }}>*</span>
          </label>
          <div style={{ display: "flex", gap: "20px", marginTop: "10px" }}>
            <label style={{ display: "flex", alignItems: "center", cursor: "pointer" }}>
              <input
                type="radio"
                name="gender"
                value="m"
                checked={gender === "m"}
                onChange={(e) => {
                  setGender(e.target.value);
                  if (profileError) setProfileError("");
                }}
                style={{ marginRight: "8px", width: "18px", height: "18px", cursor: "pointer" }}
              />
              <span style={{ fontSize: "16px" }}>Male</span>
            </label>
            <label style={{ display: "flex", alignItems: "center", cursor: "pointer" }}>
              <input
                type="radio"
                name="gender"
                value="f"
                checked={gender === "f"}
                onChange={(e) => {
                  setGender(e.target.value);
                  if (profileError) setProfileError("");
                }}
                style={{ marginRight: "8px", width: "18px", height: "18px", cursor: "pointer" }}
              />
              <span style={{ fontSize: "16px" }}>Female</span>
            </label>
          </div>
        </div>
        </>
        )}

        {/* Security check: a question any person answers instantly (verified on the server).
            A first wrong answer gets one more question; a second ends the visit (Security Term). */}
        {securityTerm && (
          <div role="alert" style={{ margin: "20px 0", padding: "16px", borderRadius: "10px", background: "#fef2f2", border: "2px solid #dc2626", color: "#991b1b", textAlign: "left" }}>
            <strong>Security check failed.</strong> We couldn't verify this response, so this survey has ended. You will be redirected shortly.
          </div>
        )}
        {landing?.botCheck && !securityTerm && (
          <div style={{ margin: "20px 0", padding: "16px 18px", textAlign: "left", background: "#fffbeb", border: "2px solid #f59e0b", borderRadius: "12px", boxShadow: "0 4px 14px rgba(245, 158, 11, 0.18)" }}>
            <div style={{ display: "flex", alignItems: "center", gap: "8px", marginBottom: "6px" }}>
              <span aria-hidden="true" style={{ fontSize: "18px" }}>🛡️</span>
              <span style={{ fontSize: "12px", fontWeight: 800, letterSpacing: "0.12em", textTransform: "uppercase", color: "#b45309" }}>Security check</span>
            </div>
            <p style={{ margin: "0 0 4px", fontSize: "12px", color: "#92400e" }}>
              {landing.botCheck.attempt > 0
                ? "Please answer carefully. Another wrong answer ends this survey."
                : "Please answer carefully."}
            </p>
            <label style={{ display: "block", marginBottom: "8px", fontWeight: "700", color: "#1f2937", fontSize: "16px" }}>
              {landing.botCheck.text} <span style={{ color: "#c00" }}>*</span>
            </label>
            <div style={{ display: "flex", flexWrap: "wrap", gap: "16px", marginTop: "10px" }}>
              {landing.botCheck.options.map((opt) => (
                <label key={opt} style={{ display: "flex", alignItems: "center", cursor: "pointer" }}>
                  <input
                    type="radio"
                    name="botcheck"
                    value={opt}
                    checked={botAnswer === opt}
                    onChange={(e) => { setBotAnswer(e.target.value); if (profileError) setProfileError(""); }}
                    style={{ marginRight: "8px", width: "18px", height: "18px", cursor: "pointer" }}
                  />
                  <span style={{ fontSize: "16px" }}>{opt}</span>
                </label>
              ))}
            </div>
          </div>
        )}
        {/* Hidden trap field: people never see it; bots that fill every input are stopped. */}
        <div aria-hidden="true" style={{ position: "absolute", left: "-10000px", top: "auto", width: "1px", height: "1px", overflow: "hidden" }}>
          <label>Leave this field empty<input type="text" name="website" tabIndex={-1} autoComplete="off" value={botTrap} onChange={(e) => setBotTrap(e.target.value)} /></label>
        </div>

        {/* Qualification questions (survey routing) */}
        {(landing?.questions || []).map((q) => (
          <QuestionField
            key={q.id}
            q={q}
            value={answers[q.id]}
            onChange={(value) => {
              setAnswers((prev) => ({ ...prev, [q.id]: value }));
              if (profileError) setProfileError("");
            }}
          />
        ))}

        {/* Paid Ads only: contact details + panel consent */}
        {landing?.pii?.required && (
          <div style={{ margin: "20px 0", textAlign: "left" }}>
            <label style={{ display: "block", marginBottom: "8px", fontWeight: "500", color: "#333" }}>
              Your details <span style={{ color: "#c00" }}>*</span>
            </label>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))", gap: "10px" }}>
              {[
                { key: "firstName", label: "First name", type: "text", auto: "given-name" },
                { key: "lastName", label: "Last name", type: "text", auto: "family-name" },
                { key: "email", label: "Email", type: "email", auto: "email" },
                { key: "phone", label: "Phone", type: "tel", auto: "tel" },
              ].map((f) => (
                <input
                  key={f.key}
                  type={f.type}
                  autoComplete={f.auto}
                  aria-label={f.label}
                  placeholder={f.label}
                  value={pii[f.key]}
                  onChange={(e) => {
                    setPii((prev) => ({ ...prev, [f.key]: e.target.value }));
                    if (profileError) setProfileError("");
                  }}
                  style={{ width: "100%", boxSizing: "border-box", padding: "12px 16px", fontSize: "16px", border: "1px solid #ccc", borderRadius: "8px", outline: "none" }}
                />
              ))}
            </div>
            {[
              { key: "verifyConsent", text: landing.pii.verifyText, required: true },
              { key: "panelConsent", text: landing.pii.panelText, required: false },
            ].map((c) => (
              <label key={c.key} style={{ display: "flex", gap: "10px", alignItems: "flex-start", marginTop: "12px", fontSize: "14px", color: "#444", cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={pii[c.key]}
                  onChange={(e) => {
                    setPii((prev) => ({ ...prev, [c.key]: e.target.checked }));
                    if (profileError) setProfileError("");
                  }}
                  style={{ marginTop: "3px", width: "18px", height: "18px", flexShrink: 0 }}
                />
                <span>
                  {c.text}{c.required && <span style={{ color: "#c00" }}> *</span>}
                </span>
              </label>
            ))}
            <p style={{ fontSize: "13px", color: "#666", margin: "8px 0 0" }}>
              <a href={landing.pii.policyUrl} target="_blank" rel="noopener noreferrer">Privacy policy</a>
            </p>
          </div>
        )}

        {/* Show profile validation error */}
        {profileError && (
          <div style={{ margin: "10px 0", padding: "15px", backgroundColor: "#fee", color: "#c00", borderRadius: "4px" }}>
            <strong>Error:</strong> {profileError}
          </div>
        )}

        {/* Show error message with retry button */}
        {error && (
          <div style={{ margin: "10px 0", padding: "15px", backgroundColor: "#fee", color: "#c00", borderRadius: "4px" }}>
            <strong>Error:</strong> {error}
            <br />
            <button
              onClick={handleStore}
              style={{
                marginTop: "10px",
                padding: "8px 20px",
                cursor: "pointer",
                backgroundColor: "#fff",
                border: "1px solid #c00",
                borderRadius: "4px",
                color: "#c00"
              }}
            >
              Try Again
            </button>
          </div>
        )}

        <hr className="survey-divider" />
        <p className="survey-highlight">Please click below to continue!</p>
        <button
          onClick={handleStore}
          className="survey-button"
          disabled={loading || securityTerm}
        >
          {loading ? "Processing..." : "Proceed"}
        </button>
        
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
            <div><strong>Timestamp:</strong> {diagnosticData.timestamp}</div>
            <details style={{ marginTop: "10px" }}>
              <summary style={{ cursor: "pointer", color: "#1976d2" }}>Fingerprint Components</summary>
              <pre style={{ fontSize: "11px", margin: "5px 0", whiteSpace: "pre-wrap" }}>
                {JSON.stringify(diagnosticData.fingerprintComponents, null, 2)}
              </pre>
            </details>
            <details style={{ marginTop: "5px" }}>
              <summary style={{ cursor: "pointer", color: "#1976d2" }}>User Agent</summary>
              <pre style={{ fontSize: "11px", margin: "5px 0", whiteSpace: "pre-wrap" }}>
                {diagnosticData.userAgent}
              </pre>
            </details>
          </div>
        )}
      </div>
    </div>
  );
}
