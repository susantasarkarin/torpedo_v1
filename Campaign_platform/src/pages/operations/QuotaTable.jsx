import "./SurveyDashboards.css";

const fmt = (n) => n.toLocaleString("en-IN");

/** Completes by quota: Total + cities down the side; total, gender and age across the top. */
export default function QuotaTable({ data }) {
  const { genders, ages, total, cities } = data;
  const count = (n, key, start) => (
    <td key={key} className={`${start ? "sdb-start" : ""} ${n ? "" : "sdb-zero"}`}>{fmt(n)}</td>
  );
  return (
    <div className="sdb-scroll">
      <table className="sdb-table">
        <caption>Completed surveys by city, gender and age</caption>
        <thead>
          <tr>
            <td />
            <td className="sdb-start" />
            <th className="sdb-start" colSpan={genders.length} scope="colgroup">Gender</th>
            <th className="sdb-start" colSpan={ages.length} scope="colgroup">Age</th>
          </tr>
          <tr>
            <th scope="col">City</th>
            <th scope="col" className="sdb-start">Total</th>
            {genders.map((g, i) => <th key={g} scope="col" className={i ? "" : "sdb-start"}>{g}</th>)}
            {ages.map((a, i) => <th key={a} scope="col" className={i ? "" : "sdb-start"}>{a}</th>)}
          </tr>
        </thead>
        <tbody>
          {[total, ...cities].map((row, r) => (
            <tr key={r ? row.label : "total"} className={r ? "" : "sdb-total"}>
              <th scope="row">{row.label}</th>
              {count(row.total, "total", true)}
              {genders.map((g, i) => count(row.gender[g] || 0, `g-${g}`, !i))}
              {ages.map((a, i) => count(row.age[a] || 0, `a-${a}`, !i))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
