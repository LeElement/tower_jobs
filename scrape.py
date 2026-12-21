#!/usr/bin/env python3
# Daily job scrape for the tower_jobs page. Runs in GitHub Actions; stdlib only.
# Reads boards.json, keeps fresh US postings that could fit profile.md,
# scores each new one once (GitHub Models if available, keywords if not),
# and writes data/jobs.json for index.html. Descriptions are never stored.
import hashlib, json, os, re, sys, time
from datetime import datetime, timedelta, timezone
from urllib import request, error
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data", "jobs.json")
FRESH_DAYS = 14          # a posting older than this is not collected
KEEP_DAYS = 21           # rows leave the file after this
UA = {"User-Agent": "tower-jobs/1.0 (personal job search page)", "Accept": "application/json"}
WD_DELAY = 1.2           # seconds between Workday requests, to stay polite
MAX_AI_CALLS = 60        # free tier is about 150 requests a day; leave room
AI_BATCH = 6             # postings per AI request
AI_MODEL = os.environ.get("AI_MODEL", "openai/gpt-4.1-mini")
NOW = datetime.now(timezone.utc)


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# One GET or POST that returns JSON, with one polite retry on 429.
def fetch_json(url, body=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    hdr = dict(UA, **({"Content-Type": "application/json"} if data else {}))
    for attempt in range(2):
        try:
            req = request.Request(url, data=data, headers=hdr)
            with request.urlopen(req, timeout=timeout) as f:
                return json.loads(f.read().decode("utf-8", "replace"))
        except error.HTTPError as e:
            if e.code == 429 and attempt == 0:
                time.sleep(15)
                continue
            raise


# HTML to plain text, entities flattened.
def plain(s):
    s = re.sub(r"<[^>]+>", " ", str(s or ""))
    for a, b in (("&amp;", "&"), ("&nbsp;", " "), ("&lt;", "<"), ("&gt;", ">"), ("&#39;", "'"), ("&quot;", '"')):
        s = s.replace(a, b)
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
    r"chief|fellow|supervisor|architect)\b|\b(II|III|IV|2|3|4)\s*$|\b(II|III|IV)\b", re.I)
TITLE_OFF = re.compile(
    r"\bsales\b|account (executive|manager)|marketing|finance|accountant|account(ing)?\b|"
    r"\bnurse\b|\brn\b|\blpn\b|physician|pharmacist|\bmd\b|software|developer|\bit\b|"
    r"cyber|security officer|legal|counsel|attorney|paralegal|recruit|human resources|\bhr\b|"
    r"payroll|driver|warehouse associate|customer service|call center|medical science liaison|"
    r"field service|data engineer|machine learning|devops|cloud", re.I)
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


def keep_title(title):
    t = str(title or "")
    if TITLE_OFF.search(t):
        return False
    if TITLE_SENIOR.search(t) and not TITLE_INTERN.search(t):
        return False
    return bool(TITLE_FIT.search(t))


# ── sources ─────────────────────────────────────────────────────────────────
WD_QUERIES = (("engineer", 2), ("intern", 2), ("associate", 2), ("process", 1), ("manufacturing", 1),
              ("scientist", 1), ("graduate", 1), ("quality", 1), ("co-op", 1), ("validation", 1))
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
        d = fetch_json(row["detail"])
        info = d.get("jobPostingInfo") or {}
        return plain(info.get("jobDescription")), str(info.get("timeType") or "")
    except Exception as e:
        log("  detail failed", row["url"][:80], e)
        return "", ""


# ── scoring ─────────────────────────────────────────────────────────────────
FIT_WORDS = {
    r"process engineer|process development|bioprocess|biomanufactur|upstream|downstream": 18,
    r"manufacturing engineer|manufacturing science|ms&t|msat|technical operations|tech ops": 16,
    r"chemical engineer|biochemical|bioengineer|biomedical engineer": 14,
    r"validation|qualification|c&q|commissioning": 10,
    r"cell culture|purification|fermentation|bioreactor|chromatography|aseptic|fill.?finish": 10,
    r"development program|rotational|new grad|recent grad|university grad|college grad|entry.level|early career": 12,
    r"aspen|superpro|matlab|mass balance|material balance|energy balance|scada|kinetics|reactor": 6,
    r"\bgmp\b|cgmp|\bfda\b|batch record|deviation|capa": 4,
}
PENALTY = {
    r"ph\.?d\.? (required|in)|doctorate required|requires? a ph\.?d": 35,
    r"master'?s (degree )?required|m\.s\. required": 20,
    r"licens(e|ure) required|\bpharmd\b|registered nurse": 40,
}


def min_years(text):
    yrs = [int(m.group(1)) for m in re.finditer(r"(\d{1,2})\s*\+?\s*(?:-|to)?\s*\d{0,2}\s*\+?\s*years?", text or "", re.I)
           if int(m.group(1)) < 20]
    return min(yrs) if yrs else None


def keyword_score(row, text):
    blob = (row["title"] + " " + text).lower()
    s = 30
    for pat, pts in FIT_WORDS.items():
        if re.search(pat, blob, re.I):
            s += pts
    for pat, pts in PENALTY.items():
        if re.search(pat, blob, re.I):
            s -= pts
    y = min_years(text)
    if y is not None and y >= 3:
        s -= 30
    elif y == 2:
        s -= 10
    if TITLE_INTERN.search(row["title"]):
        s += 5
    return max(0, min(100, s))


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
    cutoff = iso_day(NOW - timedelta(days=FRESH_DAYS))
    today = iso_day(NOW)

    raw, sources = [], []
    plan = ([("workday", b[0], lambda b=b: fetch_workday(*b)) for b in boards.get("workday", [])] +
            [("greenhouse", b[0], lambda b=b: fetch_greenhouse(*b)) for b in boards.get("greenhouse", [])] +
            [("ashby", b[0], lambda b=b: fetch_ashby(*b)) for b in boards.get("ashby", [])])
    for kind, company, fn in plan:
        try:
            rows = fn()
            raw += rows
            sources.append({"company": company, "ok": True, "seen": len(rows)})
            log("ok  %-28s %d" % (company, len(rows)))
        except Exception as e:
            sources.append({"company": company, "ok": False, "error": str(e)[:80]})
            log("ERR %-28s %s" % (company, e))

    # Keep fresh, US, plausible titles; carry over earlier scores.
    found = {}
    for r in raw:
        if not r.get("url") or not keep_title(r["title"]) or not is_us(r["location"], r.get("us")):
            continue
        r["id"] = job_id(r["url"])
        p = prev.get(r["id"], {})
        r["firstSeen"] = p.get("firstSeen") or today
        posted = r.get("posted") or p.get("posted") or ""
        if (posted or r["firstSeen"]) < cutoff:
            continue
        r["posted"] = posted
        found[r["id"]] = r
    log("candidates:", len(found))

    # Score what has no score yet.
    todo = [r for r in found.values() if "score" not in prev.get(r["id"], {})]
    for r in todo:
        if "detail" in r and "text" not in r:
            time.sleep(WD_DELAY)
            r["text"], r["timeType"] = workday_text(r)
        r["_text"] = r.get("text", "")
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("MODELS_TOKEN")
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
        if "score" in p and not (p.get("by") == "keywords" and r["id"] in scored):
            row.update({k: p[k] for k in ("score", "why", "kind", "by", "years") if k in p})
        elif r["id"] in scored:
            row.update(scored[r["id"]], by="ai")
        else:
            row.update(score=keyword_score(r, r.get("_text", "")), why="", by="keywords",
                       kind="internship" if TITLE_INTERN.search(r["title"]) or "intern" in str(r.get("timeType")).lower() else "full-time")
        if r.get("_text"):
            row["years"] = min_years(r["_text"])
        jobs.append(row)

    # Rows that vanished from this run but are still recent stay (a board can fail for a day).
    keep_from = iso_day(NOW - timedelta(days=KEEP_DAYS))
    failed = {s["company"] for s in sources if not s["ok"]}
    for j in prev.values():
        if j["id"] not in found and j["company"] in failed and (j.get("posted") or j["firstSeen"]) >= keep_from:
            jobs.append(j)

    jobs.sort(key=lambda j: (-(j.get("score") or 0), j.get("posted") or j["firstSeen"]))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"updated": NOW.isoformat(timespec="seconds"), "freshDays": FRESH_DAYS,
                   "scoring": "ai" if calls else "keywords", "sources": sources, "jobs": jobs},
                  f, indent=1, ensure_ascii=False)
    log("wrote", len(jobs), "jobs")


if __name__ == "__main__":
    main()
