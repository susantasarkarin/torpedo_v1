import "./SurveyDashboards.css";

const fmt = (n) => n.toLocaleString("en-IN");

/**
 * Completes by quota: Total + cities across the top; total, age, gender and the planned
 * quotas down the side. Where a quota is planned the cell reads "done / planned".
 */
export default function QuotaTable({ data }) {
  const { genders, ages, total, cities, sections = [] } = data;
  const columns = [total, ...cities];
  const line = (label, counts, className = "", plans = []) => (
    <tr key={label} className={className}>
      <th scope="row">{label}</th>
      {counts.map((n, i) => (
        <td key={i ? columns[i].label : "total"} className={`${i ? "" : "sdb-total"} ${n ? "" : "sdb-zero"}`}>
          {fmt(n)}{plans[i] ? <span className="sdb-plan"> / {fmt(plans[i])}</span> : null}
        </td>
      ))}
    </tr>
  );
  const group = (title, lines) => (
    <tbody key={title}>
      <tr className="sdb-group">
        <th scope="rowgroup">{title}</th>
        <td colSpan={columns.length} />
      </tr>
      {lines}
    </tbody>
  );
  const counted = (key, labels) => labels.map((label) => line(label, columns.map((c) => c[key][label] || 0)));
  return (
    <>
      {sections.length > 0 && <p className="sdb-muted">Where a quota is planned, cells show completed / planned.</p>}
      <div className="sdb-scroll">
        <table className="sdb-table" style={{ minWidth: 212 + columns.length * 104 }}>
          <caption>Completed surveys by quota and city</caption>
          <colgroup><col className="sdb-label" /><col span={columns.length} /></colgroup>
          <thead>
            <tr>
              <td />
              {columns.map((c, i) => <th key={i ? c.label : "total"} scope="col" className={i ? "" : "sdb-total"}>{c.label}</th>)}
            </tr>
          </thead>
          <tbody>{line("Total", columns.map((c) => c.total), "sdb-total", columns.map((c) => c.plan))}</tbody>
          {group("Age", counted("age", ages))}
          {group("Gender", counted("gender", genders))}
          {sections.map((s) => group(s.title, s.rows.map((r) => line(r.label, r.counts, r.group ? "sdb-sub" : "", r.plans))))}
        </table>
      </div>
    </>
  );
}
