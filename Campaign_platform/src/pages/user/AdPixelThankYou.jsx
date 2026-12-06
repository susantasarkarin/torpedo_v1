import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { publicFetch } from "../../utils/api";
import { firePixel } from "../../utils/adPixels";
import "./AdPixelThankYou.css";

// Thank-you page for respondents who came from ads (Meta now; Google/TikTok later).
// Same message for everyone; the backend decides, once per respondent, whether a pixel fires.
export default function AdPixelThankYou() {
  const [searchParams] = useSearchParams();
  const rid = searchParams.get("rid") || "";
  const requestedRef = useRef(false); // StrictMode runs effects twice in dev
  // Ad Traffic complete: Panel recruitment after the pixel has had time to send.
  const [next, setNext] = useState(null);

  useEffect(() => {
    document.title = "Thank you | Cogentix Research";
    if (!rid || requestedRef.current) return;
    requestedRef.current = true;

    publicFetch(`/api/adpixel?rid=${encodeURIComponent(rid)}`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        firePixel(data?.pixel);
        if (data?.next) {
          setNext(data.next);
          setTimeout(() => { window.location.replace(data.next); }, data.pixel ? 2500 : 800);
        }
      })
      .catch(() => {}); // the respondent never sees a pixel failure
  }, [rid]);

  return (
    <main className="adpx-page">
      <section className="adpx-card">
        <div className="adpx-brand">Cogentix Research</div>
        <div className="adpx-tick" aria-hidden="true">&#10003;</div>
        <h1 className="adpx-title">Thank you! Your response has been recorded.</h1>
        {next ? (
          <p className="adpx-text">
            Taking you to join the SurveyFieldwork panel for more paid surveys…{" "}
            <a href={next}>Continue</a>
          </p>
        ) : (
          <p className="adpx-text">You can now close this page.</p>
        )}
      </section>
    </main>
  );
}
