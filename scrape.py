#!/usr/bin/env python3
# Daily job scrape for the tower_jobs page. Runs in GitHub Actions; stdlib only.
# Reads boards.json, keeps fresh US postings that could fit profile.md,
# scores each new one once (GitHub Models if available, keywords if not),
# and writes data/jobs.json for index.html. Descriptions are never stored.
import hashlib, html, json, os, re, sys, time
from datetime import datetime, timedelta, timezone
from urllib import request, error
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data", "jobs.json")
SEEN = os.path.join(HERE, "data", "seen.json")   # id -> first day seen, for boards with no posting date
FRESH_DAYS = 14          # a posting older than this is not collected
KEEP_DAYS = 21           # rows leave the file after this
UA = {"User-Agent": "tower-jobs/1.0 (personal job search page)", "Accept": "application/json"}
START = time.time()
RETRY_BY = 100 * 60       # no second round for failed boards after 100 min
DETAILS_BY = 140 * 60     # stop reading postings after 140 min; the rest wait a day
WD_DELAY = 2.5           # seconds between Workday requests, to stay polite
MAX_AI_CALLS = 60        # free tier is about 150 requests a day; leave room
AI_BATCH = 6             # postings per AI request
AI_MODEL = os.environ.get("AI_MODEL", "openai/gpt-4.1-mini")
NOW = datetime.now(timezone.utc)
RULES = 4                # grading rules version; rows graded under another are graded again


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# One GET or POST that returns JSON, with one polite retry on 429.
def fetch_json(url, body=None, timeout=30, patient=True):
    data = json.dumps(body).encode() if body is not None else None
    hdr = dict(UA, **({"Content-Type": "application/json"} if data else {}))
    for wait in ((20, 60, None) if patient else (None,)):
        try:
            req = request.Request(url, data=data, headers=hdr)
            with request.urlopen(req, timeout=timeout) as f:
                return json.loads(f.read().decode("utf-8", "replace"))
        except error.HTTPError as e:
            if e.code == 429 and wait:
                time.sleep(wait)
                continue
            raise


# HTML to plain text, entities flattened.
def plain(s):
    s = html.unescape(str(s or ""))          # Greenhouse sends its HTML escaped
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    return re.sub(r"\s+", " ", s).strip()


def iso_day(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d")


# ISO timestamp from a board -> YYYY-MM-DD, or "".
def day_of(s):
    try:
        return iso_day(datetime.fromisoformat(str(s).replace("Z", "+00:00")))
    except Exception:
        return ""


# Workday says "Posted 3 Days Ago"; turn it into a date.
def wd_posted(prose):
    m = re.search(r"posted\s+(today|yesterday|(\d+)\+?\s*days?\s+ago)", str(prose or ""), re.I)
    if not m:
        return ""
    s = m.group(1).lower()
    days = 0 if "today" in s else 1 if "yesterday" in s else int(m.group(2) or 0)
    if "+" in str(prose):
        days = max(days, 31)
    return iso_day(NOW - timedelta(days=days))


# ── which postings are worth keeping ─────────────────────────────────────────
TITLE_FIT = re.compile(
    r"engineer|engineering|process|manufactur|production|bioprocess|upstream|downstream|"
    r"purification|cell culture|fermentation|validation|qualification|c&q|quality|\bqa\b|\bqc\b|"
    r"technician|associate|scientist|chemist|laborator|\blab\b|intern|co-?op|graduate|"
    r"rotational|development program|leadership program|operations|technical|ms&t|msat|"
    r"biolog|biotech|pharma|clinical|regulatory|research", re.I)
TITLE_SENIOR = re.compile(
    r"\b(senior|sr\.?|principal|staff|lead|manager|mgr|director|head|vp|vice president|president|"
    r"chief|fellow|supervisor|architect|leader|sme|subject matter expert|expert)\b|\b(II|III|IV|2|3|4)\s*$|\b(II|III|IV)\b", re.I)
TITLE_OFF = re.compile(
    r"\bsales\b|account (executive|manager)|marketing|finance|accountant|account(ing)?\b|"
    r"\bnurse\b|\brn\b|\blpn\b|physician|pharmacist|\bmd\b|software|developer|\bit\b|"
    r"cyber|security officer|legal|counsel|attorney|paralegal|recruit|human resources|\bhr\b|"
    r"payroll|driver|warehouse associate|customer service|call center|medical science liaison|"
    r"field service|data engineer|machine learning|devops|cloud|community affairs|public affairs|"
    r"government affairs|communications|advocacy|global security|enterprise resilience|"
    r"change management|comparative medicine|\btrainer\b|learning (and |& )?development", re.I)
TITLE_INTERN = re.compile(r"\bintern(ship)?\b|\bco-?op\b|summer 20\d\d", re.I)

US_STATES = ("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM "
             "NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC PR").split()
US_NAMES = ["alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware",
            "florida", "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky",
            "louisiana", "maine", "maryland", "massachusetts", "michigan", "minnesota", "mississippi",
            "missouri", "montana", "nebraska", "nevada", "new hampshire", "new jersey", "new mexico",
            "new york", "north carolina", "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania",
            "rhode island", "south carolina", "south dakota", "tennessee", "texas", "utah", "vermont",
            "virginia", "washington", "west virginia", "wisconsin", "wyoming", "puerto rico"]
US_NAME_RE = re.compile(r"\b(" + "|".join(US_NAMES) + r")\b", re.I)
US_ABBR_RE = re.compile(r"(?:,|-|\bUS[-, ]+)\s*(" + "|".join(US_STATES) + r")\b")
US_WORD_RE = re.compile(r"united states|\bU\.?S\.?A?\b|\bUSA\b", re.I)
FOREIGN_RE = re.compile(
    r"canada|mexico|brazil|argentina|colombia|chile|peru|united kingdom|\buk\b|england|ireland|scotland|"
    r"france|germany|switzerland|belgium|netherlands|denmark|sweden|norway|finland|spain|portugal|italy|"
    r"austria|poland|czech|hungary|romania|greece|turkey|israel|india|china|japan|korea|singapore|"
    r"taiwan|malaysia|philippines|thailand|vietnam|indonesia|australia|new zealand|south africa|egypt|"
    r"saudi|emirates|dubai|toronto|montreal|vancouver|london|dublin|paris|munich|basel|zurich|"
    r"shanghai|beijing|tokyo|bangalore|bengaluru|hyderabad|mumbai|pune|cork|sydney|melbourne", re.I)


# "Somewhere in the US" as far as the location text can tell.
def is_us(loc, board_said_us=False):
    loc = str(loc or "")
    us = bool(US_WORD_RE.search(loc) or US_ABBR_RE.search(loc) or US_NAME_RE.search(loc))
    if FOREIGN_RE.search(loc) and not us:
        return False
    if us or board_said_us:
        return True
    return bool(re.search(r"remote|\d+\s+locations?", loc, re.I))


NOT_A_JOB = re.compile(r"talent community|submit your resume|interested in|general application|future opportunit|"
                       r"expression of interest|join our talent", re.I)


def keep_title(title):
    t = str(title or "")
    if NOT_A_JOB.search(t):
        return False
    if TITLE_OFF.search(t):
        return False
    if TITLE_SENIOR.search(t) and not TITLE_INTERN.search(t):
        return False
    return bool(TITLE_FIT.search(t))


# ── sources ─────────────────────────────────────────────────────────────────
WD_QUERIES = (("intern", 2), ("engineer", 2), ("associate", 1), ("process", 1), ("manufacturing", 1),
              ("graduate", 1), ("co-op", 1))
WD_PART = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def wd_base(tenant, wd, site):
    if not (WD_PART.match(tenant) and re.match(r"^wd\d{1,3}$", wd) and WD_PART.match(site)):
        raise ValueError("bad workday board")
    return "https://%s.%s.myworkdayjobs.com" % (tenant, wd)


# The board's own "United States" facet, so only US postings come back.
def wd_us_facet(facets):
    stack = [f for f in (facets or []) if isinstance(f, dict)]
    while stack:
        f = stack.pop(0)
        vals = [v for v in (f.get("values") or []) if isinstance(v, dict)]
        stack += [v for v in vals if v.get("facetParameter")]
        param = str(f.get("facetParameter") or "")
        if "country" in param.lower() or param.lower().startswith("locationhierarchy"):
            for v in vals:
                if str(v.get("descriptor") or "").strip().lower() in ("united states", "united states of america", "usa", "us"):
                    return {param: [str(v.get("id"))]}
    return {}


def fetch_workday(company, tenant, wd, site):
    base = wd_base(tenant, wd, site)
    api = "%s/wday/cxs/%s/%s/jobs" % (base, tenant, site)
    first = fetch_json(api, {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""})
    facets = wd_us_facet(first.get("facets"))
    out, seen = [], set()
    for q, pages in WD_QUERIES:
        for i in range(pages):
            time.sleep(WD_DELAY)
            try:
                d = fetch_json(api, {"appliedFacets": facets, "limit": 20, "offset": i * 20, "searchText": q})
            except Exception as e:
                log("  workday", tenant, q, e)
                break
            posts = d.get("jobPostings") or []
            for p in posts:
                path = str(p.get("externalPath") or "")
                if not path or path in seen:
                    continue
                seen.add(path)
                out.append({"company": company, "title": plain(p.get("title")),
                            "location": plain(p.get("locationsText")),
                            "url": "%s/en-US/%s%s" % (base, site, path),
                            "posted": wd_posted(p.get("postedOn")), "us": bool(facets),
                            "detail": "%s/wday/cxs/%s/%s%s" % (base, tenant, site, path)})
            if len(posts) < 20:
                break
    return out


def fetch_greenhouse(company, token):
    d = fetch_json("https://boards-api.greenhouse.io/v1/boards/%s/jobs?content=true" % quote(token), timeout=60)
    return [{"company": company, "title": plain(j.get("title")),
             "location": plain((j.get("location") or {}).get("name")),
             "url": j.get("absolute_url") or "",
             "posted": day_of(j.get("first_published") or j.get("updated_at")),
             "text": plain(j.get("content"))} for j in d.get("jobs", [])]


def fetch_ashby(company, token):
    d = fetch_json("https://api.ashbyhq.com/posting-api/job-board/%s" % quote(token))
    return [{"company": company, "title": plain(j.get("title")), "location": plain(j.get("location")),
             "url": j.get("jobUrl") or "", "posted": day_of(j.get("publishedAt")),
             "text": plain(j.get("descriptionPlain"))}
            for j in d.get("jobs", []) if j.get("isListed") is not False]


# Workday lists carry no description; read it for the rows worth scoring.
def workday_text(row):
    try:
        d = fetch_json(row["detail"], patient=False)    # one try: a throttled board waits for tomorrow
        info = d.get("jobPostingInfo") or {}
        return plain(info.get("jobDescription")), str(info.get("timeType") or "")
    except Exception as e:
        log("  detail failed", row["url"][:80], e)
        return "", ""


# ── scoring ─────────────────────────────────────────────────────────────────
# Keyword scoring, built from his résumé. Each rule: (pattern, points, reason shown on the page).
TITLE_RULES = [
    (r"process (engineer|development|scientist|associate|technician)|bioprocess|ms&t|msat|"
     r"manufacturing (science|engineer)|technical operations|tech ops|scale.?up|"
     r"(up|down)stream.{0,40}(process|manufactur|development|purification|cell culture)|"
     r"(process|manufactur|development).{0,40}(up|down)stream|"
     r"drug (substance|product).{0,40}(process|manufactur|development)|(process|manufactur|development).{0,40}drug (substance|product)|"
     r"cell culture|purification|fermentation|biochemical|chemical engineer", 32, "process / bioprocess work, your main field"),
    (r"validation|qualification|c&q|\bcqv\b|commissioning", 26, "validation work, common first job for ChemE grads"),
    (r"rotational|leadership (development )?program|(engineering|technical|manufacturing|operations|graduate|early career) "
     r"(development )?program|new grad|university grad|college grad|early career|entry.?level", 28, "made for new graduates"),
    (r"undergrad", 8, "open to undergraduates"),
    (r"manufacturing (associate|technician|specialist)|production (associate|technician)|bioprocess associate", 16, "hands-on manufacturing role"),
    (r"quality engineer|\bqc engineer|quality assurance associate|\bqa (associate|specialist)", 14, "quality role in a plant"),
    (r"\bengineer\b", 10, ""),
    (r"associate scientist|research associate|scientist i\b", 10, "entry-level lab role"),
    (r"antibod|conjugate|\badc\b|cell therap|car.?t\b|biologic", 8, "matches your ADC / cell-therapy coursework"),
    (r"water|wastewater|utilit|\bwfi\b|scada|automation", 8, "matches your water-plant internship"),
]
TITLE_PENALTIES = [
    (r"ph\.?d|post.?doc|doctoral|\bm\.?s\.? (student|intern)|master'?s", 45, "for PhD or master's students"),
    (r"supply chain|master data|data management|procurement|logistics|planner|buyer", 30, "supply-chain role, not engineering"),
    (r"pharmacolog|pharmacometric|pharmacokinetic|dmpk|biostatist|statistic|epidemiolog|medical affairs|"
     r"medical writ|regulatory writ|pharmacovigilance|drug safety", 30, "outside your field"),
    (r"commercial|marketing|finance|business analyst|strategy|sales", 35, "business role"),
    (r"software|electrical|mechanical engineer|firmware|\bit\b|cyber|data scien|machine learning", 20, "different engineering field"),
    (r"part.?time|weekend|night shift|2nd shift|3rd shift", 8, "part-time or shift work"),
    (r"returnship", 30, "returnship, for people coming back after a career break"),
    (r"field specialist|application specialist|oncology specialist|science liaison|reimbursement|clinical data|"
     r"service engineer|solutions engineer|field application", 30, "sales or clinical-support role"),
    (r"clinical lab|medical lab|histotech|histology|phlebotom|cytotech", 30, "clinical-lab role that needs a lab license"),
    (r"mechatronic|robotic|\bai\b|helpdesk|help desk|support technician|computational|bioinformatic", 25, "different field"),
    (r"lab (assistant|assitant|operator)|lab associate|material control|cleaning|sterilization", 10, "entry lab or plant support, not engineering"),
]
TEXT_RULES = [
    (r"chemical engineering|biochemical engineering|bioengineering|biological engineering", 10, "asks for a ChemE / bioengineering degree"),
    (r"bachelor'?s|b\.s\.|\bbs\b in|undergraduate", 5, ""),
    (r"aspen|superpro|mass balance|material balance|energy balance|reactor|kinetics|scada|matlab", 6, "names software or skills on your résumé"),
    (r"\bgmp\b|cgmp|batch record|deviation|\bcapa\b", 3, ""),
]
TEXT_PENALTIES = [
    (r"ph\.?d\.? (is )?required|requires? a ph\.?d|doctorate (is )?required", 35, "needs a PhD"),
    (r"master'?s (degree )?(is )?required|requires? a master", 20, "needs a master's"),
    (r"licens(e|ure) (is )?required|registered nurse|pharmd", 40, "needs a license"),
]
TEXT_RULES = [(re.compile(p, re.I), n, w) for p, n, w in TEXT_RULES]
TEXT_PENALTIES = [(re.compile(p, re.I), n, w) for p, n, w in TEXT_PENALTIES]
TITLE_RULES = [(re.compile(p, re.I), n, w) for p, n, w in TITLE_RULES]
TITLE_PENALTIES = [(re.compile(p, re.I), n, w) for p, n, w in TITLE_PENALTIES]


PAY_RANGE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d{2,3}(?:\.\d{2})?)\s*(k)?\s*(?:-|–|—|to)\s*\$?\s?(\d{1,3}(?:,\d{3})+|\d{2,3}(?:\.\d{2})?)\s*(k)?(\s*(?:/|per)\s*(?:hour|hr))?", re.I)


# "$75k–$95k" or "$25–$30/hr" from the posting text, plus the top of the range per year.
def pay_of(text):
    for m in PAY_RANGE.finditer(text or ""):
        lo, hi = (float(x.replace(",", "")) for x in (m.group(1), m.group(3)))
        if m.group(2) or m.group(4):
            lo, hi = lo * 1000, hi * 1000
        hourly = bool(m.group(5)) or hi < 200
        if hourly and 10 <= lo <= hi < 200:
            txt = "$%d/hr" % round(lo) if round(lo) == round(hi) else "$%d–%d/hr" % (round(lo), round(hi))
            return txt, int(hi * 2080)
        if 20000 <= lo <= hi < 500000:
            a, b = round(lo / 1000), round(hi / 1000)
            return ("$%dk" % a if a == b else "$%dk–%dk" % (a, b)), int(hi)
    return "", 0


# What on his résumé fits this job, said to him. Every line here is true of his résumé.
FIT_TITLE = [
    (r"process (engineer|development|scientist|associate|technician)|bioprocess|ms&t|msat|scale.?up|"
     r"manufacturing (science|engineer)|technical operations|(up|down)stream|cell culture|purification|fermentation|"
     r"drug (substance|product)|biochemical|chemical engineer", "Your process design projects (cotton-stalk biorefinery, biochar capstone) in Aspen Plus"),
    (r"validation|qualification|c&q|\bcqv\b|commissioning", "Your process design work and state-compliance sampling at the water plant"),
    (r"antibod|conjugate|\badc\b|cell therap|car.?t\b|biologic|immuno", "Your antibody-drug conjugate design and CAR-T coursework in Munich"),
    (r"water|wastewater|utilit|\bwfi\b|scada|automation|plant operations", "Your SCADA and pump-control work at Georgetown Water"),
    (r"manufactur|production|operations|technician|operator", "Your hands-on plant operations internship at Georgetown Water"),
    (r"quality|\bqa\b|\bqc\b|regulatory|compliance|analytical", "Your DO and pH sampling for state regulatory compliance"),
    (r"rotational|development program|new grad|university grad|college grad|early career|entry.?level|undergrad",
     "Made for students graduating in 2027, like you"),
    (r"scientist|research|laborator|\blab\b|r&d", "Your bioengineering coursework: antibody engineering, bioprocess control"),
]
FIT_TITLE = [(re.compile(p, re.I), line) for p, line in FIT_TITLE]
FIT_SKILLS = [("Aspen Plus", r"\baspen\b"), ("SuperPro", r"superpro"), ("MATLAB", r"matlab"), ("SCADA", r"scada"),
              ("mass and energy balances", r"(mass|material|energy) balance"), ("reactor design", r"reactor"),
              ("kinetics", r"kinetic"), ("technoeconomic analysis", r"techno.?economic|cost.?benefit")]
FIT_SKILLS = [(name, re.compile(p, re.I)) for name, p in FIT_SKILLS]


def fit_of(title, text):
    lines = [line for rx, line in FIT_TITLE if rx.search(title)][:1]
    skills = [name for name, rx in FIT_SKILLS if rx.search(text or "")]
    if skills:
        lines.append("Asks for " + " and ".join(skills[:2]) + (", both on your résumé" if len(skills) > 1 else ", which is on your résumé"))
    elif re.search(r"chemical engineering|biochemical engineering|bioengineering|biological engineering", text or "", re.I):
        lines.append("Asks for the engineering degree you're finishing")
    if not lines:
        lines = ["Your biochemical engineering degree (May 2027)"]
    return ". ".join(lines[:2])


def min_years(text):
    yrs = [int(m.group(1)) for m in re.finditer(r"(\d{1,2})\s*\+?\s*(?:-|to)?\s*\d{0,2}\s*\+?\s*years?", text or "", re.I)
           if int(m.group(1)) < 20]
    return min(yrs) if yrs else None


# (score 0-100, one plain sentence why). Title counts most; the posting text adjusts it.
def keyword_score(row, text):
    title, text = row["title"], text or ""
    s, good, bad = 30, [], []
    best = 0
    for rx, pts, why in TITLE_RULES:
        if rx.search(title):
            best = max(best, pts)          # strongest title match counts in full,
            s += pts if pts == best else pts // 3   # the rest a little
            if why and len(good) < 2:
                good.append(why)
    for rx, pts, why in TITLE_PENALTIES:
        if rx.search(title):
            s -= pts
            if why:
                bad.append(why)
    for rx, pts, why in TEXT_RULES:
        if rx.search(text):
            s += pts
            if why and len(good) < 3:
                good.append(why)
    for rx, pts, why in TEXT_PENALTIES:
        if rx.search(text):
            s -= pts
            bad.append(why)
    y = min_years(text)
    if y is not None and y >= 3:
        s -= 30
        bad.append("asks for %d+ years" % y)
    elif y == 2:
        s -= 10
        bad.append("asks for 2 years")
    if not best and not text:
        s -= 10                            # nothing to go on
    s = max(0, min(100, s))
    why = "; ".join((bad[:2] if s < 45 else []) + good[:2] + (bad[:1] if s >= 45 else []))
    return s, (why[:1].upper() + why[1:] + ".") if why else ""


AI_PROMPT = """You rate job postings for one candidate. Candidate profile:
{profile}
For each posting return a score 0-100 for how good a fit it is AND how realistic it is for this candidate
(100 = made for a 2027 biochemical engineering graduate or intern; under 30 = needs much more experience or a different degree).
Also give "why": one short plain sentence a friend would say (no hype), and "kind": "internship" or "full-time".
Answer with JSON only: {{"results":[{{"id":"...","score":0,"why":"...","kind":"..."}}]}}"""


# Score a batch with GitHub Models. Returns {id: {...}} or None if the service refuses.
def ai_batch(rows, profile, token):
    items = [{"id": r["id"], "company": r["company"], "title": r["title"], "location": r["location"],
              "text": r.get("_text", "")[:1400]} for r in rows]
    body = {"model": AI_MODEL, "temperature": 0.2, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": AI_PROMPT.format(profile=profile)},
                         {"role": "user", "content": json.dumps(items)}]}
    req = request.Request("https://models.github.ai/inference/chat/completions",
                          data=json.dumps(body).encode(),
                          headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                                   "Accept": "application/json"})
    with request.urlopen(req, timeout=90) as f:
        d = json.loads(f.read().decode())
    raw = d["choices"][0]["message"]["content"]
    res = json.loads(raw[raw.find("{"): raw.rfind("}") + 1]).get("results", [])
    out = {}
    for x in res:
        try:
            out[str(x["id"])] = {"score": max(0, min(100, int(x["score"]))),
                                 "why": str(x.get("why") or "")[:200],
                                 "kind": "internship" if "intern" in str(x.get("kind")).lower() else "full-time"}
        except Exception:
            pass
    return out


# ── categories (from his three résumé versions and what he asked for) ────────
CATS = {
    "process": r"process (engineer|development|scientist)|manufactur|production|bioprocess|upstream|downstream|"
               r"scale.?up|ms&t|msat|technical operations|tech ops|validation|qualification|c&q|commissioning|"
               r"chemical engineer|biochemical|fermentation|purification|cell culture|bioreactor|fill.?finish",
    "rnd": r"antibod|conjugate|\badc\b|cell therap|car.?t\b|gene therap|biologic|protein|assay|"
           r"research|r&d|scientist|discovery|formulation|analytical|laborator|\blab\b|immuno|oncology",
    "water": r"water|wastewater|utilit|environmental|\behs\b|plant operations|facilit|scada|"
             r"\bwfi\b|clean steam|hvac|automation",
    "health": r"medical device|med.?tech|hospital|clinical|health|diagnostic|patient|surgical|"
              r"implant|imaging|ultrasound|dialysis|nerve",
    "quality": r"quality|\bqa\b|\bqc\b|regulatory|compliance|\bcapa\b|deviation|\bgmp\b|audit",
}
CATS = {k: re.compile(v, re.I) for k, v in CATS.items()}
HEALTH_COS = {"Medtronic", "Stryker", "BD", "Baxter", "Abbott", "Butterfly Network", "Outset Medical",
              "Axogen", "Natera", "Freenome", "IQVIA", "Illumina", "Johnson & Johnson",
              "Dexcom", "Insulet", "Smith+Nephew", "GE HealthCare", "Cardinal Health", "McKesson"}


# Categories come from the title. Only a title that names no area borrows the posting's
# strongest one or two areas, and only when the text keeps coming back to them.
def cats_of(title, text, company):
    out = [k for k, rx in CATS.items() if rx.search(title)]
    if not out and text:
        hits = sorted(((len(rx.findall(text)), k) for k, rx in CATS.items()), reverse=True)
        out = [k for n, k in hits[:2] if n >= 4]
    if company in HEALTH_COS and "health" not in out:
        out.append("health")
    return out


# ── main ────────────────────────────────────────────────────────────────────
def job_id(url):
    return hashlib.sha1(url.encode()).hexdigest()[:12]


def main():
    boards = json.load(open(os.path.join(HERE, "boards.json")))
    profile = open(os.path.join(HERE, "profile.md")).read()
    try:
        old = json.load(open(OUT))
    except Exception:
        old = {"jobs": []}
    prev = {j["id"]: j for j in old.get("jobs", [])}
    try:
        seen = json.load(open(SEEN))
    except Exception:
        seen = None              # first run: everything undated counts as old
    cutoff = iso_day(NOW - timedelta(days=FRESH_DAYS))
    today = iso_day(NOW)

    raw, sources = [], []
    plan = ([("workday", b[0], lambda b=b: fetch_workday(*b)) for b in boards.get("workday", [])] +
            [("greenhouse", b[0], lambda b=b: fetch_greenhouse(*b)) for b in boards.get("greenhouse", [])] +
            [("ashby", b[0], lambda b=b: fetch_ashby(*b)) for b in boards.get("ashby", [])])
    retry = []
    for rnd in (1, 2):
        if rnd == 2 and time.time() > START + RETRY_BY:
            for kind, company, fn in retry:
                sources.append({"company": company, "ok": False, "error": "no time to retry"})
            break
        for kind, company, fn in (plan if rnd == 1 else retry):
            try:
                rows = fn()
                raw += rows
                sources.append({"company": company, "ok": True, "seen": len(rows)})
                log("ok  %-28s %d" % (company, len(rows)))
            except Exception as e:
                if rnd == 1:
                    retry.append((kind, company, fn))
                    log("... %-28s retry later (%s)" % (company, e))
                    continue
                sources.append({"company": company, "ok": False, "error": str(e)[:80]})
                log("ERR %-28s %s" % (company, e))
        if rnd == 1 and retry:
            time.sleep(90)

    # Keep fresh, US, plausible titles; carry over earlier scores.
    found, new_seen = {}, {}
    for r in raw:
        if not r.get("url") or not keep_title(r["title"]) or not is_us(r["location"], r.get("us")):
            continue
        r["id"] = job_id(r["url"])
        p = prev.get(r["id"], {})
        if seen is None:
            seen_day = "2000-01-01"
        else:
            seen_day = seen.get(r["id"]) or today
        r["firstSeen"] = p.get("firstSeen") or seen_day
        new_seen[r["id"]] = r["firstSeen"] if seen is None or r["id"] in seen or p else today
        posted = r.get("posted") or p.get("posted") or ""
        if (posted or r["firstSeen"]) < cutoff:
            continue
        r["posted"] = posted
        found[r["id"]] = r
    log("candidates:", len(found))

    # Score what has no score yet.
    # Grade what is new, or was graded under older rules (bump RULES when the rules change).
    todo = [r for r in found.values() if prev.get(r["id"], {}).get("v") != RULES]
    todo.sort(key=lambda r: -keyword_score(r, "")[0])     # best titles get read first
    strikes, read, skipped = {}, 0, 0
    for r in todo:
        if "detail" in r and "text" not in r:
            host = r["detail"].split("/")[2]
            if strikes.get(host, 0) >= 2 or time.time() > START + DETAILS_BY:
                skipped += 1          # graded from the title today, read on a later run
            else:
                time.sleep(WD_DELAY)
                r["text"], r["timeType"] = workday_text(r)
                if r["text"]:
                    read += 1
                else:
                    strikes[host] = strikes.get(host, 0) + 1
        r["_text"] = r.get("text", "")
    log("details read:", read, "left for later:", skipped, "throttled:", sorted(h for h, n in strikes.items() if n >= 2))
    token = os.environ.get("MODELS_TOKEN")      # GitHub Models answers only "OK" since its shutdown; off unless set
    scored, calls, ai_ok = {}, 0, bool(token)
    for i in range(0, len(todo), AI_BATCH):
        if not ai_ok or calls >= MAX_AI_CALLS:
            break
        try:
            scored.update(ai_batch(todo[i:i + AI_BATCH], profile, token))
            calls += 1
        except Exception as e:
            log("AI scoring stopped:", e)
            ai_ok = False
        time.sleep(4.5)            # 15 requests a minute at most
    log("AI calls:", calls, "scored:", len(scored))

    jobs = []
    for r in found.values():
        p = prev.get(r["id"], {})
        row = {k: r.get(k, "") for k in ("id", "company", "title", "location", "url", "posted", "firstSeen")}
        if p.get("v") == RULES:          # graded already, with the posting text: keep it
            row.update({k: p[k] for k in ("score", "why", "fit", "kind", "by", "years", "pay", "payHigh", "cats", "v") if k in p})
            jobs.append(row)
            continue
        if r["id"] in scored:
            row.update(scored[r["id"]], by="ai")
        else:
            sc, why = keyword_score(r, r.get("_text", ""))
            row.update(score=sc, why=why, fit=fit_of(r["title"], r.get("_text", "")), by="keywords",
                       kind="internship" if TITLE_INTERN.search(r["title"]) or "intern" in str(r.get("timeType")).lower() else "full-time")
        if r.get("_text"):
            row["years"] = min_years(r["_text"])
            row["pay"], row["payHigh"] = pay_of(r["_text"])
            row["v"] = RULES             # only a grade that read the posting is final
        row["cats"] = cats_of(r["title"], r.get("_text", ""), r["company"])
        jobs.append(row)

    # Rows that vanished from this run but are still recent stay (a board can fail for a day).
    keep_from = iso_day(NOW - timedelta(days=KEEP_DAYS))
    failed = {s["company"] for s in sources if not s["ok"]}
    for j in prev.values():
        if j["id"] not in found and j["company"] in failed and (j.get("posted") or j["firstSeen"]) >= keep_from:
            jobs.append(j)

    jobs.sort(key=lambda j: (-(j.get("score") or 0), j.get("posted") or j["firstSeen"]))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    # remember every id seen in the last 120 days, so undated postings are only "new" once
    old_seen = seen or {}
    for k, v in old_seen.items():
        if k not in new_seen and v >= iso_day(NOW - timedelta(days=120)):
            new_seen[k] = v
    with open(SEEN, "w") as f:
        json.dump(new_seen, f)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"updated": NOW.isoformat(timespec="seconds"), "freshDays": FRESH_DAYS,
                   "scoring": "ai" if calls else "keywords", "sources": sources, "jobs": jobs},
                  f, indent=1, ensure_ascii=False)
    log("wrote", len(jobs), "jobs")


if __name__ == "__main__":
    main()
