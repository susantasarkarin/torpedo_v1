import { card, colors } from "../tokens"
import { fmt } from "./report"

/** A card that answers one question. Waits for, dims with and reports the errors of its own reports. */
export function Section({ id, title, question, reports, children }) {
  const failed = reports.filter((r) => r.error)
  const ready = !failed.length && reports.every((r) => r.data)
  return (
    <section data-section={id} aria-label={title} style={{ ...card, marginBottom: 0, minWidth: 0 }}>
      <h2 style={{ margin: 0, fontSize: "1rem", color: colors.text }}>{title}</h2>
      <p style={{ margin: "0.2rem 0 1.25rem", fontSize: "0.85rem", color: colors.muted }}>{question}</p>
      {failed.length > 0 && (
        <div role="alert" style={{ fontSize: "0.875rem", color: colors.bad }}>
          {`Could not load this section (${failed[0].error}). `}
          <button type="button" onClick={() => failed.forEach((r) => r.retry())}
            style={{ padding: "0.3rem 0.7rem", borderRadius: 6, border: `1px solid ${colors.border}`, background: "#fff", color: colors.text, fontFamily: "inherit", fontWeight: 600, cursor: "pointer" }}>
            Try again
          </button>
        </div>
      )}
      {!failed.length && !ready && <p style={{ margin: 0, fontSize: "0.875rem", color: colors.muted }}>Loading…</p>}
      {ready && <div style={{ opacity: reports.some((r) => r.loading) ? 0.5 : 1, transition: "opacity 0.15s" }}>{children()}</div>}
    </section>
  )
}

export function SubHead({ children }) {
  return <h3 style={{ margin: "0 0 0.6rem", fontSize: "0.875rem", fontWeight: 600, color: colors.text }}>{children}</h3>
}

export function Note({ children }) {
  return <p style={{ margin: "0.9rem 0 0", fontSize: "0.75rem", lineHeight: 1.5, color: colors.muted }}>{children}</p>
}

export function Facts({ title, rows }) {
  return (
    <div>
      <SubHead>{title}</SubHead>
      <dl style={{ margin: 0 }}>
        {rows.map(([label, value]) => (
          <div key={label} style={{ display: "flex", justifyContent: "space-between", gap: "0.75rem", padding: "0.4rem 0", fontSize: "0.875rem" }}>
            <dt style={{ color: colors.muted }}>{label}</dt>
            <dd style={{ margin: 0, fontWeight: 600, color: colors.text, fontVariantNumeric: "tabular-nums" }}>{fmt(value)}</dd>
          </div>
        ))}
      </dl>
    </div>
  )
}
