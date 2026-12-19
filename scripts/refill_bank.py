import base64, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from semdup import _embed
import numpy as np
UA = {"User-Agent": "story-sourcer-refill/1.1 (https://github.com/Brunotet/story-sourcer; automated topic bank refill)"}
API = "https://en.wikipedia.org/w/api.php"
T0 = time.time()
try:
    cands = json.loads(base64.b64decode(os.environ.get("CANDS_B64", "") or "W10=").decode())
except Exception:
    cands = []
history = [h.strip() for h in os.environ.get("HISTORY", "").split(",") if h.strip()]
try:
    SEEN = set(json.load(open("data/seen.json")))   # every title ever offered: never evaluated twice
except Exception:
    SEEN = set()
SEEN |= {h.lower() for h in history}
GENERATE = os.environ.get("GENERATE", "0" if cands else "1") == "1"   # a run that brings its own candidates (n8n) does not generate more
# bank titles that were added by mistake (wrong Wikipedia match) are removed on every run
BAD_TITLES = {"colgate university", "mountaineering", "casper (film)", "neomycin/polymyxin b/bacitracin"}
try:
    BLOCKED = {x.lower() for x in json.load(open("data/blocked.json"))}   # topics the Brain rejected: never added back
except Exception:
    BLOCKED = set()
remove = set(r.strip().lower() for r in os.environ.get("REMOVE", "").split("|") if r.strip()) | BAD_TITLES | BLOCKED
bank = [b for b in json.load(open("data/topics.json")) if b["title"].lower() not in remove]
# topics that were added without a real question (template text) go back to the pending list: the n8n step writes the question
TEMPLATE_Q = re.compile(r"^Why do people believe the common myths about ")
moved = [b for b in bank if TEMPLATE_Q.match(b.get("q", ""))]
bank = [b for b in bank if not TEMPLATE_Q.match(b.get("q", ""))]
try:
    PENDING = json.load(open("data/pending_topics.json"))
except Exception:
    PENDING = []
PENDING = [{"title": b["title"], "claim": ""} for b in moved] + PENDING
THR = float(os.environ.get("THRESHOLD", "0.62"))
MAXADD = int(os.environ.get("MAXADD", "120"))
# the bank never grows past this size (keeps the dedupe step fast and the file small); it only refills when there is room
BANKCAP = int(os.environ.get("BANKCAP", "1500"))
ROOM = BANKCAP - len(bank)
if ROOM <= 0:
    open("data/refill_report.txt", "w").write("bank has %d topics (cap %d): nothing added today" % (len(bank), BANKCAP) + chr(10))
    print("bank full, nothing to do")
    sys.exit(0)
MAXADD = min(MAXADD, ROOM)
# The gate reads the FULL article, not just the lead. Some leads are one short sentence (Pepsi: ~250 chars)
# while the history further down is rich. The real story research happens later in the Brain (web dossier).
MIN_CHARS = 1500
MAX_TEXT = 8000
MIN_MARKERS = 1
MARKERS = ["advertis", "campaign", "marketing", "marketed", "slogan", "brand", "promot", "profit", "sold", "sales", "company", "invented", "popular", "tradition", "myth", "claim", "lobby", "consumer", "customers", "founded"]
# The article itself has to talk about a myth, a misconception or a legend: that is what separates a belief people hold
# (Mozart effect, Fan death, Horned helmet) from a plain product, brand or object page (Desk, Lotion, Suit, Alarm clock).
BELIEF = re.compile(r"\b(myths?|misconceptions?|urban legends?|legends?|folklore|apocryphal|debunk\w*|falsely|erroneous\w*|mistaken\w*|popular belief|widely believed|commonly believed|commonly thought|widely held|widespread belief|common belief|commonly held|contrary to (?:popular|common|widespread)|popularly (?:believed|thought|attributed)|incorrectly|wrongly|untrue|baseless|unfounded|unsubstantiated|spurious|no evidence|hoax\w*|superstitio\w*|misattribut\w*|misunderstanding|misinterpret\w*|rumou?rs?|fabricat\w*|disproved|disproven|folk belief|old wives)\b", re.I)
MIN_BELIEF = int(os.environ.get("MIN_BELIEF", "2"))
# a wrong match (a university, a film, a village) is rejected by what the first sentence says the page IS
OFFTOPIC = re.compile(r"^[^.]{0,120}\bis (a|an|the) [^.]{0,60}\b(film|album|village|species|genus|university|college|mountain|mountains)\b", re.I)
# a topic has to be something a stranger knows: the average daily page views of its Wikipedia article over the last 30 days is the check
MINVIEWS = int(os.environ.get("MINVIEWS", "60"))   # measured: well known beliefs such as the five-second rule or the Mozart effect have 60-70 article views a day, an obscure brand or pastry has 10 or less
PERSON = re.compile(r"\(born |\([A-Z][a-z]+ \d{1,2}, \d{4}\s*[–—-]|\(\d{1,2} [A-Z][a-z]+ \d{4}\s*[–—-]")
report = []
if remove:
    report.append("removed from bank: " + ", ".join(sorted(remove)))
def get(url, tries=6):
    last = None
    for a in range(tries):
        try:
            return json.load(urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25))
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 429 or e.code >= 500:
                ra = e.headers.get("Retry-After") if e.headers else None
                try:
                    wait = float(ra) if ra else 3 * (a + 1)
                except ValueError:
                    wait = 3 * (a + 1)
                time.sleep(min(wait, 30))
                continue
            raise
        except Exception as e:
            last = e
            time.sleep(2 * (a + 1))
    raise last
_DBG = []
BELIEF_N = {}
_VM = []          # the month (YYYYMM01) for which the page view API answered; found once, then reused
def daily_views(title):
    """average daily page views of the English Wikipedia article in one recent full month (human readers only), from the official Wikimedia REST API.
    The newest months may not be loaded yet (HTTP 400): the first call walks back month by month until the API answers, later calls reuse that month."""
    import datetime
    base = "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/%s/monthly/%s/%s"
    t = urllib.parse.quote(title.replace(" ", "_"), safe="")
    if _VM:
        months = [_VM[0]]
    else:
        d = datetime.date.today().replace(day=1)
        months = []
        for k in range(1, 40):
            d = (d - datetime.timedelta(days=1)).replace(day=1)
            months.append(d.strftime("%Y%m%d"))
    err = None
    for m in months:
        try:
            md = datetime.datetime.strptime(m, "%Y%m%d").date()
            end = (md.replace(day=28) + datetime.timedelta(days=4)).replace(day=1).strftime("%Y%m%d")   # the API wants whole months: first day of the next month as the end
            r = get(base % (t, m, end), tries=3)
            if not _VM:
                _VM.append(m)
                print("  page views are read for the month starting %s" % m)
            return r["items"][0]["views"] / 30.0
        except Exception as e:
            code = getattr(e, "code", None)
            if code == 404:
                if not _VM:
                    _VM.append(m)
                return 0                     # no data for this article = (almost) nobody reads it
            err = e
            if code != 400:
                break
            if not _DBG:
                _DBG.append(1)
                try:
                    body = e.read()[:300].decode("utf-8", "replace")
                except Exception:
                    body = "?"
                print("  [diag] first 400 for %s: %s" % (base % (t, m, end), body))
    print("  page views of %s unknown: %s" % (title, str(err)[:100]))
    return None                              # unknown: do not block the topic
def wiki(title):
    q = urllib.parse.urlencode({"action": "query", "prop": "extracts|pageprops", "ppprop": "disambiguation", "explaintext": "1", "redirects": "1", "format": "json", "titles": title})
    d = get(API + "?" + q)
    pages = (d.get("query") or {}).get("pages") or {}
    pg = next(iter(pages.values()), None)
    if not pg or "missing" in pg:
        return None
    if "disambiguation" in (pg.get("pageprops") or {}):
        return None
    ex = (pg.get("extract") or "").strip()
    if len(ex) < MIN_CHARS:
        return None
    BELIEF_N[pg.get("title", title)] = len(BELIEF.findall(ex))      # counted over the WHOLE article: the myth section is often far down a long page
    return pg.get("title", title), ex[:MAX_TEXT]
def words(s):
    return set(re.findall(r"[a-z0-9]+", s.lower()))
def close(title, cand):
    # same name, or the same name plus a bracket qualifier such as Colgate (toothpaste); otherwise strict word overlap
    if re.fullmatch(re.escape(title.lower()) + r"( \(.*\))?", cand.lower()):
        return True
    a, b = words(title), words(cand)
    return bool(a and b) and len(a & b) / len(a | b) >= 0.67
def resolve(title):
    errs = []
    try:
        w = wiki(title)
        if w:
            return w, None
    except Exception as e:
        errs.append(str(e)[:60])
    time.sleep(0.5)
    try:
        data = get("https://en.wikipedia.org/w/rest.php/v1/search/title?q=" + urllib.parse.quote(title) + "&limit=5")
        for p in data.get("pages", []):
            cand = p.get("title", "")
            if cand and close(title, cand):
                time.sleep(0.5)
                try:
                    w = wiki(cand)
                except Exception as e:
                    errs.append(str(e)[:60])
                    continue
                if w:
                    return w, None
    except Exception as e:
        errs.append(str(e)[:60])
    return None, ("; ".join(errs) if errs else None)
existing = set(b["title"].lower() for b in bank)
checked = []
seen = set()
# Candidates written by the n8n LLM step come first. When GENERATE is on, real Wikipedia misconception entries are added:
# their titles are real article links, so they resolve; the question text is written afterwards, only for the ones that pass.
generated = []
if GENERATE:
    try:
        from wiki_candidates import generate
        generated = generate(existing | remove, SEEN, want=1600, log=report.append)
    except Exception as e:
        report.append("WIKI-GEN-ERR " + str(e)[:100])
for g in generated:
    cands.append({"title": g["title"], "q": "", "claim": g["claim"], "gen": True})
LIMIT_SEC = int(os.environ.get("LIMIT_SEC", "2400"))     # stop looking after 40 minutes
WANT_CHECKED = max(MAXADD * 3, int(os.environ.get("WANT_CHECKED", "450")))   # Wikipedia-sourced survivors: they feed the pending list, which n8n turns into ~50 bank topics a day
for c in cands:
    t = str(c.get("title", "")).strip()
    q = str(c.get("q", "")).strip()
    gen = bool(c.get("gen"))
    if not t or (not gen and (not q or len(q) > 140)):
        continue
    if gen and (len(checked) >= WANT_CHECKED or time.time() - T0 > LIMIT_SEC):
        break
    if t.lower() in existing or t.lower() in seen:
        report.append("SKIP-DUP-TITLE " + t)
        continue
    seen.add(t.lower())
    SEEN.add(t.lower())
    time.sleep(1.0)
    w, err = resolve(t)
    if not w:
        report.append(("ERR-WIKI %s (%s)" % (t, err)) if err else ("NO-WIKI " + t))
        continue
    canon, ex = w
    SEEN.add(canon.lower())
    if canon.lower() in existing or canon.lower() in remove:
        report.append("SKIP-DUP-CANON " + canon)
        continue
    if OFFTOPIC.search(ex[:300]):
        report.append("NO-TOPIC %s (page is not a brand, product or belief)" % canon)
        continue
    if PERSON.search(ex[:160]):
        report.append("NO-TOPIC %s (a person)" % canon)
        continue
    time.sleep(0.3)
    views = daily_views(canon)
    print("  page views of %s: %s a day" % (canon, "unknown" if views is None else int(views)))
    if views is not None and views < MINVIEWS:
        report.append("NO-FAME %s (%d page views a day)" % (canon, views))
        continue
    nb = BELIEF_N.get(canon, len(BELIEF.findall(ex)))
    if nb < MIN_BELIEF:
        report.append("NO-BELIEF %s (the article mentions a myth or misconception %d times)" % (canon, nb))
        continue
    low = ex.lower()
    hits = [m for m in MARKERS if m in low]
    if len(hits) < MIN_MARKERS:
        report.append("NO-STORY %s (%d markers)" % (canon, len(hits)))
        continue
    checked.append({"title": canon, "q": q, "claim": c.get("claim", ""), "ex": ex[:300]})
    seen.add(canon.lower())

# n8n candidates (they come with a question written by the model) are added to the bank; Wikipedia-sourced ones have no question yet:
# they wait in data/pending_topics.json, where the n8n step judges them (everyday belief or not) and writes the question
for c in checked:
    c["text"] = c["title"] + ". " + (c["q"] or c.get("claim", "")[:200]) + " " + c.get("ex", "")
base_texts = [b["title"] + ". " + b["q"] for b in bank] + history
accepted, fresh_pending = [], []
if checked:
    vc = _embed([c["text"] for c in checked])
    vb = _embed(base_texts) if base_texts else None
    kept = []
    for i, c in enumerate(checked):
        sb = float((vb @ vc[i]).max()) if vb is not None else 0.0
        sk = float((np.array(kept) @ vc[i]).max()) if kept else 0.0
        sc = max(sb, sk)
        if sc >= THR:
            report.append("DROP %.3f %s (%s)" % (sc, c["title"], "history/bank" if sb >= sk else "new candidate"))
            continue
        if c["q"]:
            if len(accepted) >= MAXADD:
                continue
            accepted.append({"q": c["q"], "title": c["title"]})
            report.append("KEEP %.3f %s" % (sc, c["title"]))
        else:
            fresh_pending.append({"title": c["title"], "claim": c.get("claim", "")[:300], "about": c.get("ex", "")[:160]})
            report.append("PENDING %.3f %s" % (sc, c["title"]))
        kept.append(vc[i])
# pending list: new Wikipedia candidates first, minus everything that is in the bank now; capped so the file stays small
taken = {b["title"].lower() for b in bank + accepted}
PENDING = [x for x in fresh_pending + PENDING if x["title"].lower() not in taken]
seen_p, uniq = set(), []
for x in PENDING:
    if x["title"].lower() not in seen_p:
        seen_p.add(x["title"].lower())
        uniq.append(x)
PENDING = uniq[:600]
json.dump(PENDING, open("data/pending_topics.json", "w"), indent=0, ensure_ascii=False)
bank2 = bank + accepted
json.dump(bank2, open("data/topics.json", "w"), indent=2, ensure_ascii=False)
# seen.json only holds titles (a few KB per thousand); it is what stops a topic from being offered, dropped and offered again forever
SEEN |= {b["title"].lower() for b in bank2}
json.dump(sorted(SEEN)[-20000:], open("data/seen.json", "w"), indent=0, ensure_ascii=False)
open("data/refill_report.txt", "w").write(chr(10).join(report) + chr(10) + "candidates %d, resolved with a real story %d, added %d, waiting for a question %d, bank size %d" % (len(cands), len(checked), len(accepted), len(PENDING), len(bank2)) + chr(10))
print(chr(10).join(report))
