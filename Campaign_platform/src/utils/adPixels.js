// Ad-platform pixel loaders.
//  - Landing page (/takesurvey) for an ad click: base pixel + PageView (GET /api/adpixel/landing)
//  - Thank-you page (/adpixel): + SurveyComplete, only when GET /api/adpixel says so
// The backend decides; these only load what it returns.
// Adding a platform = enable it in backend/services/ad_tracking.py + add a loader here.

function initMetaPixel(pixelId) {
  if (!/^\d{5,20}$/.test(String(pixelId))) return false;

  /* Meta Pixel base code */
  !function(f,b,e,v,n,t,s)
  {if(f.fbq)return;n=f.fbq=function(){n.callMethod?
  n.callMethod.apply(n,arguments):n.queue.push(arguments)};
  if(!f._fbq)f._fbq=n;n.push=n;n.loaded=!0;n.version='2.0';
  n.queue=[];t=b.createElement(e);t.async=!0;
  t.src=v;s=b.getElementsByTagName(e)[0];
  s.parentNode.insertBefore(t,s)}(window, document,'script',
  'https://connect.facebook.net/en_US/fbevents.js');

  // Values go in as function arguments, never into script text, so no injection.
  window.fbq("init", String(pixelId));
  window.fbq("track", "PageView");
  return true;
}

function initQuoraPixel(pixelId) {
  if (!/^[A-Fa-f0-9]{32}$/.test(String(pixelId))) return false;

  /* Quora Pixel base code */
  !function(q,e,v,n,t,s){if(q.qp) return; n=q.qp=function(){n.qp?n.qp.apply(n,arguments):n.queue.push(arguments);};
  n.queue=[];t=document.createElement(e);t.async=!0;t.src=v;
  s=document.getElementsByTagName(e)[0]; s.parentNode.insertBefore(t,s);}(window, 'script', 'https://a.quora.com/qevents.js');

  window.qp("init", String(pixelId));
  window.qp("track", "ViewContent");
  return true;
}

function initRedditPixel(pixelId) {
  if (!/^[a-z][0-9]_[a-z0-9]{6,30}$/.test(String(pixelId))) return false;

  /* Reddit Pixel base code */
  !function(w,d){if(!w.rdt){var p=w.rdt=function(){p.sendEvent?p.sendEvent.apply(p,arguments):p.callQueue.push(arguments)};
  p.callQueue=[];var t=d.createElement("script");t.src="https://www.redditstatic.com/ads/pixel.js";t.async=!0;
  var s=d.getElementsByTagName("script")[0];s.parentNode.insertBefore(t,s)}}(window,document);

  window.rdt("init", String(pixelId));
  window.rdt("track", "PageVisit");
  return true;
}

// OpenAI Measurement Pixel (ChatGPT ads), from developers.openai.com/ads/measurement-pixel.
// Loaded on the landing page it captures the `oppref` click id into a first-party cookie.
function initOpenAIPixel(pixelId) {
  if (!/^[A-Za-z0-9_-]{4,64}$/.test(String(pixelId))) return false;

  /* OpenAI Measurement Pixel base code */
  (function (w, d, s, u) {
    if (w.oaiq) return;
    var q = function () { q.q.push(arguments); };
    q.q = [];
    w.oaiq = q;
    var js = d.createElement(s);
    js.async = true;
    js.src = u;
    var f = d.getElementsByTagName(s)[0];
    f.parentNode.insertBefore(js, f);
  })(window, document, "script", "https://bzrcdn.openai.com/sdk/oaiq.min.js");

  window.oaiq("init", { pixelId: String(pixelId) });
  return true;
}

const PIXEL_LOADERS = {
  meta: {
    landing: ({ pixel_id }) => initMetaPixel(pixel_id),
    complete: ({ pixel_id, survey_id, event_id }) => {
      if (!initMetaPixel(pixel_id)) return;
      window.fbq("trackCustom", "SurveyComplete", { survey_id: String(survey_id) }, { eventID: String(event_id) });
    },
  },
  quora: {
    landing: ({ pixel_id }) => initQuoraPixel(pixel_id),
    // Quora has no custom events; a survey complete is reported as CompleteRegistration
    // (the event chosen in Quora Ads Manager).
    complete: ({ pixel_id }) => {
      if (!initQuoraPixel(pixel_id)) return;
      window.qp("track", "CompleteRegistration");
    },
  },
  reddit: {
    landing: ({ pixel_id }) => initRedditPixel(pixel_id),
    // A survey complete is a Reddit custom event, so it never mixes with the Panel's SignUp / Lead.
    complete: ({ pixel_id, survey_id, event_id }) => {
      if (!initRedditPixel(pixel_id)) return;
      window.rdt("track", "Custom", { customEventName: "SurveyComplete", conversionId: String(event_id), itemCount: 1,
        products: [{ id: String(survey_id), name: "Survey", category: "Survey" }] });
    },
  },
  openai: {
    landing: ({ pixel_id }) => {
      if (!initOpenAIPixel(pixel_id)) return;
      window.oaiq("measure", "page_viewed", { type: "contents" });
    },
    // A survey complete is a custom event (no standard OpenAI event describes it);
    // event_id matches the future server-side event so the two count once.
    complete: ({ pixel_id, event_id }) => {
      if (!initOpenAIPixel(pixel_id)) return;
      window.oaiq("measure", "custom", { type: "custom" },
        { custom_event_name: "survey_completed", event_id: String(event_id) });
    },
  },
  // google_ads: { landing: ..., complete: ... },
  // tiktok: { landing: ..., complete: ... },
};

// Thank-you page: SurveyComplete (backend already checked + stamped the fire).
export function firePixel(pixel) {
  const loader = pixel && PIXEL_LOADERS[pixel.platform];
  if (loader) loader.complete(pixel);
}

// Landing page: PageView for ad clicks only.
export function fireLandingPixel(pixel) {
  const loader = pixel && PIXEL_LOADERS[pixel.platform];
  if (loader) loader.landing(pixel);
}
