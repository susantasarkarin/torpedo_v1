/** The CV in its stored format: jobs, education, projects and the rest. Format: backend/hr/cv.py */
import { months, ym } from "./hrApi"

const Section = ({ title, show, children }) => (show ? <section className="hr-card"><h2>{title}</h2>{children}</section> : null)
const Lines = ({ items }) => (items?.length ? <ul className="hr-bullets">{items.map((x, i) => <li key={i}>{x}</li>)}</ul> : null)
const Tags = ({ items }) => <div className="hr-tags">{items.map(s => <span key={s} className="cx-tag">{s}</span>)}</div>
const join = (...x) => x.filter(Boolean).join(", ")
const GROUPS = [["research", "Research"], ["tools", "Tools"], ["programming", "Programming"], ["business", "Business"], ["soft", "Soft skills"]]

export default function CvSections({ p }) {
  const groups = GROUPS.filter(([k]) => p.skill_groups?.[k]?.length)
  return <>
    <Section title="Work history" show={p.work?.length}>
      <p className="hr-soft">{join(p.average_stay_months && `${months(p.average_stay_months)} in each job on average`, p.internship_months && `${months(p.internship_months)} of internships`)}</p>
      {p.work?.map((w, i) => (
        <article key={i} className="hr-entry">
          <div className="hr-entry-head"><strong>{w.title || "Title not stated"}</strong><span>{join(ym(w.start) || "?")} to {w.current ? "present" : ym(w.end) || "?"}{w.months ? ` (${months(w.months)})` : ""}</span></div>
          <p>{join(w.company, w.city)}{w.type !== "full-time" && <> <span className="cx-tag">{w.type}</span></>}</p>
          <Lines items={[...(w.achievements || []), ...(w.duties || [])]} />
          {w.tools?.length > 0 && <Tags items={w.tools} />}
        </article>
      ))}
      {p.gaps?.map(g => <p key={g.from} className="hr-note" style={{ margin: "12px 0 0" }}>No job listed from {ym(g.from)} to {ym(g.to)} ({months(g.months)}).</p>)}
    </Section>
    <Section title="Education" show={p.education?.length}>
      {p.education?.map((e, i) => (
        <article key={i} className="hr-entry">
          <div className="hr-entry-head"><strong>{join(e.degree || e.level, e.subject)}</strong><span>{[ym(e.start), ym(e.end)].filter(Boolean).join(" to ")}</span></div>
          <p>{e.institution}</p>
          {e.marks && <p className="hr-soft">{e.marks}{e.marks_percent && !e.marks.includes("%") ? ` (about ${e.marks_percent}%)` : ""}</p>}
        </article>
      ))}
    </Section>
    <Section title="Skills" show={p.skills?.length}>
      {groups.length ? <dl className="hr-facts">{groups.map(([k, l]) => [<dt key={k}>{l}</dt>, <dd key={`${k}v`}><Tags items={p.skill_groups[k]} /></dd>])}</dl> : <Tags items={p.skills || []} />}
    </Section>
    <Section title="Projects" show={p.projects?.length}>
      {p.projects?.map((x, i) => (
        <article key={i} className="hr-entry">
          <div className="hr-entry-head"><strong>{x.link ? <a className="hr-link" href={x.link} target="_blank" rel="noopener noreferrer">{x.name}</a> : x.name}</strong><span>{ym(x.date)}</span></div>
          <p>{x.about}</p>{x.tools?.length > 0 && <Tags items={x.tools} />}
        </article>
      ))}
    </Section>
    <Section title="Certifications" show={p.certifications?.length}><Lines items={p.certifications?.map(x => join(x.name, x.issuer, ym(x.date)))} /></Section>
    <Section title="Awards, publications and leadership" show={p.awards?.length || p.publications?.length || p.leadership?.length}>
      <Lines items={[...(p.awards || []), ...(p.publications || []), ...(p.leadership || [])]} />
    </Section>
  </>
}
