"""Reading a resume: file -> text, is it a resume, who is it, which job. No database, no model."""
import io
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from typing import Any, Dict, List, Optional, Tuple

DOC_EXT = (".pdf", ".docx", ".doc", ".rtf", ".odt", ".txt")
IMAGE_EXT = (".jpg", ".jpeg", ".png")
TEXT_MAX = 30000
OWN_DOMAINS = {"surveyfieldwork.com", "cogentixresearch.com", "bimwavesolutions.com"}
FREE_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "yahoo.in",
             "yahoo.co.in", "ymail.com", "icloud.com", "me.com", "rediffmail.com", "proton.me", "protonmail.com",
             "zoho.com", "aol.com", "msn.com"}

_MACHINE = re.compile(r"(mailer-?daemon|postmaster|no-?reply|do-?not-?reply|notifications?|newsletters?|bounces?)", re.I)
_MACHINE_DOMAIN = re.compile(r"(mailerdaemon|salesforce\.com|axisbank|axis\.bank|\.gov\.in|^gov\.in|^google\.com|naukri\.com|"
                             r"monsterindia\.com|proteantech|ckycindia|goindigo)", re.I)
_BOUNCE = re.compile(r"^\s*(undeliverable|undelivered|delivery (status|failure)|returned mail|mail delivery|automatic reply|"
                     r"out of office)", re.I)
_RESUME_FILE = re.compile(r"(resume|résumé|(?<![a-z])c\.?v\.?(?![a-z])|curriculum|bio-?data)", re.I)
_APPLY = re.compile(r"\b(job application|application\s*[:\-–—|]|application (for|enquiry|inquiry)|general application|appl(y|ying|ied) (for|to)|"
                    r"internship|intern\b|resume|curriculum vitae|cv\b|fresher|vacancy|job (opportunit|opening|enquiry|inquiry|role)|"
                    r"career (enquiry|inquiry|opportunit)|(immediate|open) (joiner|to work)|graduate opportunit)", re.I)
_BODY_APPLY = re.compile(r"(attached|enclosed|find|sharing|share|my) (my |is my |the |here ?with )?(updated |latest )?(resume|cv\b|curriculum)|"
                         r"i am (writing to |keen to |interested in )?(apply|applying|express my interest)|"
                         r"(apply|applying|application) for (the|a|an|any)|seeking (an?|for)? ?(internship|job|opportunit|position)", re.I)
_COMPANY = re.compile(r"\b(our (company|clients|team of|services|agency|developers|candidates|students)|we (are|offer|provide|specialize|have a team)|"
                      r"staffing|hiring partner|recruitment (agency|partner|services)|placement cell|company profile|portfolio of our)\b", re.I)
_TRADE = re.compile(r"\b(rfq|rfp|quotation|quote|invoice|work order|purchase order|feasibility|bid)\b", re.I)
_SECTIONS = {
    "education": r"education(al)?( qualifications?| background| details)?|academic (background|details|qualifications?|profile)|academics",
    "experience": r"(work|professional|relevant|internship|employment)? ?(experience|history)|employment|internships?|career history",
    "skills": r"(technical|key|core|soft|professional)? ?(skills?|competenc(y|ies))( summary| set)?|skills? & .{2,30}|areas? of expertise",
    "projects": r"(academic|key|personal|research)? ?projects?( undertaken)?",
    "certifications": r"certifications?( .{2,25})?|courses?( .{2,25})?|trainings?",
    "summary": r"(professional|career|executive|profile)? ?(summary|objective|profile)|about me",
    "extras": r"languages?( known)?|hobbies|interests|declaration|personal details|achievements?|awards?( .{2,25})?|"
              r"extra.?curricular.{0,20}|positions? of responsibility|references|volunteer.{0,20}|publications?",
}
_SECTION_RE = {k: re.compile(rf"^(?:{v})$", re.I) for k, v in _SECTIONS.items()}
_EMAIL = re.compile(r"[a-z0-9][\w.+-]*@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}", re.I)
_PHONE = re.compile(r"(?<![\d.])(?:\+|\(\+?)?\d[\d\s().\-]{7,17}\d(?!\d)")
_LINK = re.compile(r"(?:https?://|www\.)[^\s<>\")\]]+|(?:linkedin\.com/in|github\.com)/[^\s<>\")\]|]+", re.I)


# ------------------------------------------------------------------ text
def _rtf(data: bytes) -> str:
    s = data.decode("latin-1")
    s = re.sub(r"\\'([0-9a-f]{2})", lambda m: bytes.fromhex(m.group(1)).decode("cp1252", "ignore"), s)
    s = re.sub(r"\{\\\*?\\?(fonttbl|colortbl|stylesheet|info|pict)[^{}]*(\{[^{}]*\}[^{}]*)*\}", "", s)
    s = re.sub(r"\\(par|line)\b ?", "\n", s)
    return re.sub(r"\\[a-z]+-?\d* ?|[{}]", "", s)


def _odt(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        xml = z.read("content.xml").decode("utf-8", "ignore")
    return re.sub(r"<[^>]+>", "", re.sub(r"</text:(p|h)>", "\n", xml))


def _doc(data: bytes) -> str:
    if data[:5] == b"{\\rtf":
        return _rtf(data)
    if data[:2] == b"PK":                      # a .docx saved with the old name
        from app.services.rfq_thread_text import file_text
        return file_text("x.docx", data)
    if not shutil.which("antiword"):
        return ""
    with tempfile.NamedTemporaryFile(suffix=".doc") as f:
        f.write(data)
        f.flush()
        return subprocess.run(["antiword", "-w", "0", f.name], capture_output=True, timeout=20).stdout.decode("utf-8", "ignore")


def _ocr(name: str, data: bytes) -> str:
    """Scanned PDF or photo, when tesseract is installed. First 3 pages."""
    if not shutil.which("tesseract"):
        return ""
    out = []
    with tempfile.TemporaryDirectory() as d:
        if name.endswith(".pdf"):
            if not shutil.which("pdftoppm"):
                return ""
            open(f"{d}/in.pdf", "wb").write(data)
            subprocess.run(["pdftoppm", "-r", "200", "-l", "3", "-gray", "-png", f"{d}/in.pdf", f"{d}/p"], capture_output=True, timeout=60)
            import glob
            pages = sorted(glob.glob(f"{d}/p*.png"))
        else:
            pages = [f"{d}/in{name[name.rfind('.'):]}"]
            open(pages[0], "wb").write(data)
        for p in pages:
            out.append(subprocess.run(["tesseract", p, "-"], capture_output=True, timeout=60, env={**os.environ, "OMP_THREAD_LIMIT": "1"}).stdout.decode("utf-8", "ignore"))
    return "\n".join(out)


def worth_ocr(from_email: str, subject: str, filename: str) -> bool:
    """Reading a scan is slow, so only for files that are probably from an applicant."""
    return not _TRADE.search(subject or "") and bool(
        _RESUME_FILE.search(filename or "") or _APPLY.search(subject or "") or domain(from_email) in FREE_MAIL)


def read_file(filename: str, data: bytes, ocr: bool = True) -> Tuple[str, bool]:
    """-> (text, scanned). Never raises: an unreadable file gives ""."""
    from app.services.rfq_thread_text import file_text
    name = (filename or "").lower().strip()
    text, scanned = "", False
    try:
        if data[:5] == b"%PDF-" or name.endswith(".pdf"):
            name = name if name.endswith(".pdf") else name + ".pdf"
            text = file_text("x.pdf", data)
        elif name.endswith((".docx", ".txt")):
            text = file_text(name, data)
        elif name.endswith(".doc"):
            text = _doc(data)
        elif name.endswith(".rtf"):
            text = _rtf(data)
        elif name.endswith(".odt"):
            text = _odt(data)
        if len(re.sub(r"\W", "", text)) < 120 and name.endswith((".pdf",) + IMAGE_EXT):
            scanned = True
            text = (_ocr(name, data) if ocr else "") or text
    except Exception:
        pass
    text = text.replace("\x00", "").replace("\u00a0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()[:TEXT_MAX], scanned


# ------------------------------------------------------------------ is it a resume
def sections(text: str) -> set:
    found = set()
    for line in text.splitlines():
        s = re.sub(r"[^\w&/ .-]", " ", line)
        s = re.sub(r"\s+", " ", s).strip(" .:-_/")
        if re.fullmatch(r"(?:\w ){3,}\w", s):           # "E D U C A T I O N"
            s = s.replace(" ", "")
        if 4 <= len(s) <= 45:
            found |= {k for k, r in _SECTION_RE.items() if r.match(s)}
    return found


def is_resume(filename: str, text: str) -> bool:
    got = sections(text)
    person = bool(_EMAIL.search(text) or phones(text))
    if _RESUME_FILE.search(filename or ""):
        return not text or bool(got) or person
    return person and len(got) >= 3 and bool(got & {"education", "experience"})


def domain(email: str) -> str:
    return (email or "").lower().rpartition("@")[2]


def machine_sender(email: str) -> bool:
    return bool(_MACHINE.search(email.partition("@")[0]) or _MACHINE_DOMAIN.search(domain(email)))


def classify(from_email: str, subject: str, body: str, docs: List[Dict[str, Any]]) -> Tuple[str, str]:
    """-> (applicant | review | no, why). docs: [{filename, text, scanned}]."""
    subject, body = subject or "", body or ""
    if _BOUNCE.search(subject):
        return "no", "bounce or auto-reply"
    if machine_sender(from_email):
        return "no", "automatic sender"
    resumes = [d for d in docs if is_resume(d["filename"], d["text"])]
    own = domain(from_email) in OWN_DOMAINS
    asks = bool(_APPLY.search(subject) or _BODY_APPLY.search(body[:2500]))
    company = bool(_COMPANY.search(body[:2500]))
    if resumes and _TRADE.search(subject):
        return "review", "a resume inside client or vendor mail"
    if resumes:
        if company and len(resumes) != 1:
            return "review", "several resumes from a company"
        return "applicant", "resume attached"
    if own:
        return "no", "our own mail"
    if docs and asks and not company:
        return ("applicant" if domain(from_email) in FREE_MAIL or _APPLY.search(subject) else "review"), "application with a file that does not read as a resume"
    if re.match(r"\s*(re|fwd?|aw)\s*:", subject, re.I):
        return ("review", "reply about a job, no resume") if asks else ("no", "not about a job")
    if asks and company:
        return "review", "job wording, but it may be a company or college"
    if _APPLY.search(subject) and _BODY_APPLY.search(body[:2500]):
        return "applicant", "application without a resume"
    if asks and _APPLY.search(subject) and domain(from_email) in FREE_MAIL:
        return "applicant", "application without a resume"
    if asks:
        return "review", "job wording, no resume"
    if docs and domain(from_email) in FREE_MAIL and not company and not _TRADE.search(subject):
        return "review", "a personal sender with a file that may be a resume"
    return "no", "not about a job"


# ------------------------------------------------------------------ who is it
def phones(text: str) -> List[str]:
    """Indian mobiles as +91XXXXXXXXXX, other numbers only when written with a +."""
    out = []
    for m in _PHONE.finditer(text or ""):
        raw = m.group(0)
        d = re.sub(r"\D", "", raw)
        plus = "+" in raw
        if len(d) == 12 and d.startswith("91") and d[2] in "6789":
            p = "+" + d
        elif len(d) == 11 and d.startswith("0") and d[1] in "6789":
            p = "+91" + d[1:]
        elif len(d) == 10 and d[0] in "6789" and not plus:
            p = "+91" + d
        elif plus and 9 <= len(d) <= 14:
            p = "+" + d
        else:
            continue
        if p not in out:
            out.append(p)
    return out


def emails(text: str) -> List[str]:
    out = []
    for m in _EMAIL.finditer(text or ""):
        e = m.group(0).lower().strip(".")
        if domain(e) not in OWN_DOMAINS and e not in out:
            out.append(e)
    return out


def links(text: str) -> List[str]:
    out = []
    for m in _LINK.finditer(text or ""):
        u = m.group(0).rstrip(".,;:|'")
        if "@" in u or any(d in u.lower() for d in OWN_DOMAINS) or "unsubscribe" in u.lower():
            continue
        u = u if u.lower().startswith("http") else "https://" + u
        if u not in out:
            out.append(u)
    return out[:10]


def words(name: str) -> set:
    return {w for w in re.findall(r"[^\W\d_]+", (name or "").lower()) if len(w) >= 3}


def clean_name(name: str) -> str:
    n = re.sub(r"<.*?>|\"|\(.*?\)", " ", name or "")
    n = re.sub(r"\S+@\S+", " ", n)
    n = re.sub(r"\s+", " ", n).strip(" ,.-'")
    return (n.title() if n.isupper() or n.islower() else n)[:80]


def identity(from_name: str, from_email: str, resume_text: str, filename: str = "") -> Dict[str, Any]:
    """Who the application is about. The sender counts only when the resume agrees (a friend,
    colleague or agency may have sent it)."""
    from_email = (from_email or "").lower()
    own = domain(from_email) in OWN_DOMAINS
    head = resume_text[:1500]
    found = emails(head) or emails(resume_text)[:1]
    name = clean_name(from_name)
    hay = (head[:600] + " " + re.sub(r"[_\-.]", " ", filename)).lower()
    squeezed = re.sub(r"[^a-z]", "", hay)
    named = any(w in squeezed for w in words(name))
    alone = not found and (not head.strip() or domain(from_email) in FREE_MAIL)      # nothing in the file says otherwise
    same = not own and (from_email in found or named or alone)
    first = next((ln.strip() for ln in head.splitlines() if 3 <= len(ln.strip()) <= 50 and not re.search(r"[\d@:]", ln)), "")
    first = "" if first.lower() in ("resume", "curriculum vitae", "cv", "biodata", "bio-data") else clean_name(first)
    if same:
        mails = [from_email] + [e for e in found if e != from_email]
        name = name or first
    else:
        mails = found[:1]
        name = first
    return {"name": name, "emails": mails[:3], "phones": (phones(head) or phones(resume_text))[:2], "sender_is_candidate": same}


# ------------------------------------------------------------------ which job
def match_job(jobs: List[Dict[str, Any]], *texts: str) -> Optional[str]:
    """The job whose keyword appears first-listed in the subject, then file name, then body."""
    for t in texts:
        s = " " + re.sub(r"[^a-z0-9]+", " ", (t or "").lower()) + " "
        best = None
        for j in jobs:
            for k in j.get("keywords") or []:
                k2 = re.sub(r"[^a-z0-9]+", " ", k.lower()).strip()
                if k2 and re.search(rf" {re.escape(k2)}" + (r"(s|ship|ships)? " if len(k2) < 9 else ""), s):   # "intern" is not "internal"
                    rank = (int(j.get("priority") or 0), len(k2))
                    if best is None or rank > best[0]:
                        best = (rank, j["_id"])
        if best:
            return best[1]
    return None
