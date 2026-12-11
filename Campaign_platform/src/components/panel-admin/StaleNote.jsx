import { colors } from "./tokens"

const when = (iso) => {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? "earlier" : d.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" })
}

/** Shown when the Panel did not answer and the server sent its last good numbers. */
export default function StaleNote({ data }) {
  if (!data?.stale) return null
  return (
    <p role="status" style={{ margin: "0 0 0.75rem", fontSize: "0.8rem", color: colors.warn }}>
      {`The Panel is slow to answer right now. These numbers are from ${when(data.asOf)}.`}
    </p>
  )
}
