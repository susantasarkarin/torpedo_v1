import { BRANDS } from "./campaignApi"

/** Where a record goes: its bucket, or why it waits. */
export default function Place({ bucket, note, labels }) {
  const look = BRANDS.some(([k]) => k === bucket) ? "in" : bucket === "blocked" ? "stop" : "wait"
  return (
    <>
      <span className={`cmp-pill ${look}`}>{labels?.[bucket] || "Not sorted yet"}</span>
      {note && <div className="cmp-sub">{note}</div>}
    </>
  )
}
