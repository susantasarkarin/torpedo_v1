import fs from "node:fs";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const raw = JSON.parse(fs.readFileSync("../backend/data/india_cities.json", "utf8"));
const cityList = {
  version: raw.version, other: raw.other, states: raw.states, stateAliases: raw.stateAliases, tiers: raw.tiers,
  cities: raw.cities.map((c) => ({ name: c.name, label: c.label || c.name, tier: c.tier, states: c.states, aliases: c.aliases || [] })),
};
const api = vi.hoisted(() => ({ landing: null, stored: null, preview: null }));
const json = (d) => Promise.resolve({ ok: true, status: 200, headers: new Headers({ "content-type": "application/json" }), json: () => Promise.resolve(d) });
vi.mock("../../../utils/api", () => ({
  authFetch: (url, opts) => {
    if (url.includes("india-cities")) return json(cityList);
    if (url.includes("question-library")) return json({ questions: [], bank: [], routingEnabled: true });
    if (url.includes("panel-questions")) {
      const q = (id, text) => ({ id, section: "About you", type: "single", countries: { IN: { text, options: [{ code: 1, label: "Yes" }, { code: 2, label: "No" }] } } });
      return json({ available: true, questions: [q("CORE_03", "Panel gender"), q("CORE_11", "Marital status"), q("CORE_20", "Household items")] });
    }
    if (url.includes("question-preview")) { api.preview = JSON.parse(opts.body); return json({ own: ["dob", "city", "p_city"], ask: ["dob", "city"], questions: [{ id: "p_city", text: "x" }, { id: "q_1", text: "Do you drive?" }] }); }
    return json({});
  },
  publicFetch: (url, opts) => {
    if (url.includes("/api/routing/landing")) return json(api.landing);
    if (url.includes("/api/store")) { api.stored = JSON.parse(opts.body); return json({ allocation_success: false }); }
    return json({});
  },
}));

import QualificationEditor from "../QualificationEditor";
import { cleanQualification } from "../../../utils/entryQuestions";
import TrafficFlowParser from "../../user/TrafficFlowParser";

let form;
function Editor({ qualification }) {
  const [data, setData] = useState({ countryCode: "IN", qualification });
  form = data;
  return <QualificationEditor formData={data} setFormData={setData} />;
}

beforeEach(() => {
  api.stored = null;
  window.scrollTo = () => {};
  vi.stubGlobal("fetch", () => json({ ip: "1.2.3.4", country: "IN", city: "", region: "" }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("Qualifications page", () => {
  it("picks cities from the respondents' list, with no NCCS and no second gender question", async () => {
    render(<Editor qualification={{ enabled: true, cities: "Bangalore, Atlantis" }} />);
    const cities = await screen.findByRole("group", { name: "Cities" });
    const delhi = cityList.cities.find((c) => c.name === "Delhi NCR");
    fireEvent.click(within(cities).getByLabelText(delhi.label));
    expect(form.qualification.cities).toBe("Bengaluru, Atlantis, Delhi NCR");
    expect(within(cities).getByText(/nobody can match: Atlantis/)).toBeTruthy();
    fireEvent.click(within(cities).getByRole("button", { name: "Remove Atlantis" }));
    fireEvent.click(within(cities).getAllByRole("button", { name: "Select all" })[0]);
    const metros = cityList.cities.filter((c) => c.tier === cityList.tiers[0].id);
    expect(form.qualification.cities.split(", ").sort()).toEqual(metros.map((c) => c.name).sort());
    expect(screen.queryByText(/NCCS/)).toBeNull();
    await screen.findByRole("option", { name: "Marital status" });
    expect(screen.queryByRole("option", { name: "Panel gender" })).toBeNull();
    expect(screen.queryByRole("option", { name: "Household items" })).toBeNull();
  });

  it("previews the questions, in order", async () => {
    render(<Editor qualification={{ enabled: true, cities: "Pune" }} />);
    await waitFor(() => expect(screen.getByText("Do you drive?")).toBeTruthy(), { timeout: 3000 });
    const items = [...document.querySelectorAll(".qe-preview li")].map((li) => li.firstChild.textContent);
    expect(items).toEqual(["Are you currently living in India?", "Ready to start the survey?", "What is your date of birth?",
      "Which city do you live in?", "Do you drive?", "Security check (a simple question to stop bots)"]);
    const notes = [...document.querySelectorAll(".qe-preview li small")].map((s) => s.textContent.trim());
    expect(notes.slice(3)).toEqual(["set on this project", "set on another live project", "always asked"]);
  });

  it("cleans older projects", () => {
    expect(cleanQualification({ nccs: ["A1"], genders: [], panelQuestions: [{ id: "CORE_03", qualifying: ["1"] }, { id: "CORE_11", qualifying: ["2"] }] }))
      .toEqual({ genders: ["m"], panelQuestions: [{ id: "CORE_11", qualifying: ["2"] }] });
  });
});

describe("Entry page", () => {
  // Answers every page and returns the titles shown.
  async function walk(ask, extra = {}) {
    window.history.pushState({}, "", "/takesurvey?api=false&vid=1&cc=IN&pid=9&rid=r1");
    api.landing = { country: "IN", ask, questions: [], indiaCities: cityList, pii: { required: false }, ...extra };
    render(<TrafficFlowParser />);
    const seen = [];
    for (let i = 0; i < 12; i += 1) {
      const heads = await screen.findAllByRole("heading", { level: 2 });
      const title = heads[0].textContent;
      if (seen.includes(title)) break;
      seen.push(title);
      if (/living in/.test(title)) fireEvent.click(screen.getByLabelText(/^Yes/));
      else if (/collect some data/.test(title)) fireEvent.click(screen.getByLabelText(/^Agree/));
      else if (/date of birth/.test(title)) fireEvent.change(screen.getByRole("textbox", { name: title }), { target: { value: "01011990" } });
      else if (/^Which state/.test(title)) fireEvent.change(screen.getByLabelText(title), { target: { value: "Goa" } });
      else if (/^Which city/.test(title)) fireEvent.click(screen.getByLabelText(/^Other/));
      else if (/postal/.test(title)) fireEvent.change(screen.getByLabelText(title), { target: { value: "400001" } });
      else if (/gender/.test(title)) fireEvent.click(screen.getByLabelText("Male"));
      if (/^Which city/.test(title) && screen.queryByLabelText("Which state do you live in?")) {
        fireEvent.change(screen.getByLabelText("Which state do you live in?"), { target: { value: "Goa" } });
      }
      fireEvent.submit(document.querySelector("form"));
      if (api.stored) break;
      await new Promise((r) => { setTimeout(r, 20); });
    }
    await waitFor(() => expect(api.stored).toBeTruthy());
    return seen.slice(2);
  }

  it("asks only date of birth when nothing is set", async () => {
    expect(await walk(["dob"])).toEqual(["What is your date of birth?"]);
    expect(api.stored.qualification).toEqual({});
  });
  it("asks city without state", async () => {
    expect(await walk(["dob", "city"])).toEqual(["What is your date of birth?", "Which city do you live in?"]);
    expect(api.stored.qualification).toEqual({ p_city: cityList.other.value });
  });
  it("asks state on its own from the list", async () => {
    expect(await walk(["dob", "state"])).toEqual(["What is your date of birth?", "Which state do you live in?"]);
    expect(api.stored.qualification).toEqual({ p_state: "Goa" });
  });
  it("asks everything when the config has no list", async () => {
    expect(await walk(undefined)).toEqual(["What is your date of birth?", "Which city do you live in?", "What is your postal code?", "What is your gender?"]);
    expect(api.stored.qualification).toEqual({ p_city: cityList.other.value, p_state: "Goa", p_zip: "400001" });
    expect(api.stored.gender).toBe("m");
  });
});
