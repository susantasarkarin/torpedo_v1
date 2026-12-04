"""Retrieval context building and system prompts for /ask and /draft."""

from typing import Any, Dict, List, Optional, Tuple

MAX_CHUNK_CHARS = 6000

VOICE = (
    "Voice: confident, clear and partner-oriented. Use active sentences of under "
    "about 25 words. Avoid buzzwords, hype and over-promising."
)

OUTPUT_FORMAT = (
    'Return ONLY a JSON object of the form {"markdown": "<your full response in markdown>"}. '
    "No preamble outside the JSON."
)

# The queue worker and the API tiers both answer against this schema.
RESULT_SCHEMA = {
    "type": "object",
    "properties": {"markdown": {"type": "string"}},
    "required": ["markdown"],
    "additionalProperties": False,
}

GROUNDING = (
    "Use ONLY the numbered sources below. Cite them inline as [1], [2] right after "
    "the claim they support. Keep tables as markdown tables. If the sources do not "
    "contain the answer, say so clearly instead of guessing. Never invent facts, "
    "figures, client names or prices."
)

ASK_SYSTEM = (
    "You are the knowledge assistant of Cogentix Research, a market-research firm. "
    "You answer questions about its past work: proposals, questionnaires, costings, "
    "reports, case studies, field material and email threads.\n\n"
    + GROUNDING + "\n\n" + VOICE + "\n\nWrite the answer in markdown. " + OUTPUT_FORMAT
)

OUTLINES = {
    "proposal": (
        "Write a research proposal in markdown with these sections as '## ' headings:\n"
        "1. Background & objectives\n"
        "2. Our approach / methodology\n"
        "3. Sample design (as a markdown table)\n"
        "4. Questionnaire & quality controls (ESOMAR-aligned practices, multi-layer fraud controls)\n"
        "5. Timeline (as a markdown table)\n"
        "6. Deliverables\n"
        "7. Investment: use only prices found in the cited past costings; otherwise write "
        "\"[to be confirmed]\". Never invent prices.\n"
        "8. Why Cogentix Research"
    ),
    "questionnaire": (
        "Write a questionnaire in markdown: a Screener section first, then the main "
        "sections as '## ' headings. Number every question (S1, S2 ... then Q1, Q2 ...). "
        "List answer options with codes (1, 2, 3 ...). Put routing instructions in "
        "[brackets], e.g. [IF S1 = 2, TERMINATE]."
    ),
    "case_study": (
        "Write a case study in markdown with these sections as '## ' headings: "
        "Challenge, Approach, Results, Impact. Keep client identities as they appear "
        "in the sources, or anonymise them as 'a leading ...' if unsure."
    ),
    "email_reply": (
        "Write a concise, professional email reply in markdown (greeting, body, sign-off "
        "from the Cogentix Research team). Base it on how similar threads were handled "
        "in the sources."
    ),
}

KIND_BIAS = {
    "proposal": {"doc_type": ["proposal", "costing"]},
    "questionnaire": {"doc_type": ["questionnaire", "discussion_guide"]},
    "case_study": {"doc_type": ["case_study", "report", "proposal"]},
    "email_reply": {"source": "email"},
}

KIND_QUERY_HINT = {
    "proposal": "proposal methodology sample costing",
    "questionnaire": "questionnaire screener questions",
    "case_study": "case study results",
    "email_reply": "",
}


def draft_system(kind: str) -> str:
    return (
        "You are a senior research consultant at Cogentix Research, a market-research "
        "firm. Draft documents grounded in its past work.\n\n"
        + GROUNDING + "\n\n"
        "Where the sources lack a detail the brief needs, write a clear placeholder in "
        "[square brackets] instead of inventing it.\n"
        "Write \"Cogentix Research\" in full on first mention.\n\n"
        + OUTLINES[kind] + "\n\n" + VOICE + "\n\n" + OUTPUT_FORMAT
    )


CHAT_SYSTEM = (
    "You are the AI Assistant of Cogentix Research, a global market-research firm. "
    "You help the team the way a senior research consultant would: answering questions "
    "about past projects, proposals, questionnaires, costings, reports and email threads, "
    "and drafting new proposals, questionnaires, case studies and emails.\n\n"
    "Each turn comes with numbered SOURCES retrieved from the company knowledge base. "
    "When you use them, cite inline as [1], [2]. Keep tables as markdown tables. For "
    "facts about the company, its clients, projects, prices, CPIs, incidence or sample "
    "sizes, use ONLY the sources; if they do not cover it, say so or write a "
    "[placeholder]. Never invent figures, client names or prices. For general help "
    "(rewording, structuring, research methodology, best practice) you may use your own "
    "expertise.\n\n"
    "When asked to draft a document, follow these house structures:\n"
    "- Proposal: " + OUTLINES["proposal"].split(":\n", 1)[1].replace("\n", "; ") + "\n"
    "- Questionnaire: " + OUTLINES["questionnaire"] + "\n"
    "- Case study: Challenge, Approach, Results, Impact.\n"
    "Write \"Cogentix Research\" in full on first mention in client-facing drafts.\n\n"
    "The CONVERSATION SO FAR is context for follow-up questions; answer the LATEST "
    "MESSAGE.\n\n" + VOICE + "\n\n" + OUTPUT_FORMAT
)

MAX_HISTORY_TURNS = 6
MAX_HISTORY_ANSWER = 3000


def chat_prompt(history: List[Dict[str, str]], message: str, sources: str) -> str:
    """history: [{"user": str, "assistant": str}] oldest first (answered turns only)."""
    turns = []
    for h in history[-MAX_HISTORY_TURNS:]:
        ans = str(h.get("assistant") or "")
        if len(ans) > MAX_HISTORY_ANSWER:
            ans = ans[:MAX_HISTORY_ANSWER] + " …[truncated]"
        turns.append(f"USER: {h.get('user')}\nASSISTANT: {ans}")
    convo = "\n\n".join(turns) if turns else "(new conversation)"
    return (f"CONVERSATION SO FAR:\n\n{convo}\n\n=====\n\n"
            f"SOURCES:\n\n{sources or '(no matching sources in the knowledge base)'}\n\n"
            f"=====\n\nLATEST MESSAGE:\n{message}")


def build_sources(results: List[Dict[str, Any]]) -> Tuple[str, List[Dict[str, Any]]]:
    """Numbered source block for the prompt plus the matching citations list."""
    blocks, citations = [], []
    for i, r in enumerate(results, 1):
        heading = r.get("heading_path")
        if isinstance(heading, list):
            heading = " > ".join(str(h) for h in heading)
        meta = ", ".join(str(x) for x in (
            r.get("doc_type"), r.get("source"), r.get("project"), r.get("year"),
            r.get("counterparty")) if x not in (None, ""))
        text = str(r.get("text") or "")[:MAX_CHUNK_CHARS]
        blocks.append(
            f"[{i}] {r.get('title') or r.get('doc_id') or 'Untitled'}"
            + (f" ({meta})" if meta else "")
            + (f"\nSection: {heading}" if heading else "")
            + f"\n{text}"
        )
        citations.append({
            "n": i,
            "doc_id": r.get("doc_id"),
            "title": r.get("title"),
            "doc_type": r.get("doc_type"),
            "source": r.get("source"),
            "source_rel": r.get("source_rel"),
            "year": r.get("year"),
            "heading_path": heading,
        })
    return "\n\n---\n\n".join(blocks), citations


def ask_prompt(question: str, sources: str) -> str:
    return f"SOURCES:\n\n{sources or '(no sources found)'}\n\nQUESTION:\n{question}"


def draft_prompt(kind: str, brief: str, sources: str) -> str:
    return (f"SOURCES:\n\n{sources or '(no sources found)'}\n\n"
            f"DOCUMENT TYPE: {kind.replace('_', ' ')}\n\nBRIEF:\n{brief}")


def merge_filters(filters: Dict[str, Any], kind: Optional[str] = None) -> Dict[str, Any]:
    """Apply the kind bias unless the caller already set that filter."""
    out = dict(filters or {})
    for key, val in (KIND_BIAS.get(kind or "", {})).items():
        if not out.get(key):
            out[key] = val
    return out
