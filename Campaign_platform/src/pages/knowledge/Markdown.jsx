import ReactMarkdown from "react-markdown"
import remarkGfm from "remark-gfm"
import rehypeRaw from "rehype-raw"
import rehypeSanitize, { defaultSchema } from "rehype-sanitize"

// Raw HTML is allowed (documents carry <table>s) but sanitised; table
// attributes such as colspan/rowspan are kept.
const schema = {
  ...defaultSchema,
  attributes: {
    ...defaultSchema.attributes,
    td: [...(defaultSchema.attributes?.td || []), "colSpan", "rowSpan", "colspan", "rowspan"],
    th: [...(defaultSchema.attributes?.th || []), "colSpan", "rowSpan", "colspan", "rowspan", "scope"],
  },
}

// react-markdown passes the hast `node`; keep it off the DOM element.
const domProps = (props) => {
  const out = { ...props }
  delete out.node
  return out
}

const wrapTable = (props) => (
  <div className="kb-table-wrap"><table {...domProps(props)} /></div>
)

// onCite(n) makes [n] markers clickable (used by the Ask answer).
export default function Markdown({ children, onCite, className = "" }) {
  let text = children || ""
  if (onCite) text = text.replace(/\[(\d{1,3})\](?!\()/g, "[[$1]](#kb-cite-$1)")
  const components = {
    table: wrapTable,
    a: (allProps) => {
      const { href = "", children: c, ...props } = domProps(allProps)
      const m = href.match(/^#kb-cite-(\d+)$/)
      if (m && onCite) {
        return (
          <button type="button" className="kb-cite" onClick={() => onCite(Number(m[1]))}>
            {c}
          </button>
        )
      }
      return <a href={href} target="_blank" rel="noopener noreferrer" {...props}>{c}</a>
    },
  }
  return (
    <div className={`kb-md ${className}`}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[rehypeRaw, [rehypeSanitize, schema]]}
        components={components}
      >
        {text}
      </ReactMarkdown>
    </div>
  )
}
