// The survey entry page's own questions, shared by the page respondents see
// (pages/user/TrafficFlowParser.jsx) and the preview on a project's Qualifications
// page (pages/operations/QualificationEditor.jsx), so the two always read the same.
export const PRESCREEN_STEPS = ["country", "consent", "dob", "state", "city", "postal", "email", "gender"];

export const STEP_TEXT = {
  country: (countryLabel) => `Are you currently living in ${countryLabel}?`,
  consent: () => "Ready to start the survey?",
  dob: () => "What is your date of birth?",
  state: () => "Which state do you live in?",
  city: () => "Which city do you live in?",
  postal: () => "What is your postal code?",
  email: () => "What is your email address?",
  gender: () => "What is your gender?",
};

// `ask` comes from the server (services/survey_routing.py entry_steps): the steps the
// project's qualifications need. Country and consent are always asked. Without a list
// (config not loaded) every step is asked, so no needed answer is missing.
export function entrySteps(ask) {
  return PRESCREEN_STEPS.filter((s) => s === "country" || s === "consent" || s === "email" || !ask || ask.includes(s));
}

export function countryName(code) {
  const cc = code === "UK" ? "GB" : code;
  try {
    return new Intl.DisplayNames(["en"], { type: "region" }).of(cc) || code;
  } catch {
    return code;
  }
}

// Place name -> comparison key ("Kolkata City" = "kolkata").
export const placeKey = (s) => {
  const v = String(s || "").toLowerCase().replace(/[^a-z]/g, "");
  return v.replace(/(city|district|urban)$/, "") || v;
};

// Older projects: drop NCCS, and move the panel's gender question into Gender, which
// it repeated (respondents were asked twice). The server reads them the same way.
const PANEL_GENDER = { 1: "m", 2: "f" };
export function cleanQualification(raw) {
  if (!raw || typeof raw !== "object") return raw;
  const { nccs: _nccs, ...qual } = raw;
  const panel = Array.isArray(qual.panelQuestions) ? qual.panelQuestions : [];
  const asked = panel.find((q) => q?.id === "CORE_03");
  if (!asked) return qual;
  const picked = (asked.qualifying || []).map((c) => PANEL_GENDER[c]).filter(Boolean);
  const own = qual.genders || [];
  const both = own.length ? picked.filter((g) => own.includes(g)) : picked;
  return { ...qual, genders: both.length ? both : own, panelQuestions: panel.filter((q) => q?.id !== "CORE_03") };
}
