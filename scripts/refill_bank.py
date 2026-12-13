import base64, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from semdup import _embed
import numpy as np
UA = {"User-Agent": "story-sourcer-refill/1.1 (https://github.com/Brunotet/story-sourcer; automated topic bank refill)"}
API = "https://en.wikipedia.org/w/api.php"
cands = json.loads(base64.b64decode(os.environ["CANDS_B64"]).decode())
history = [h.strip() for h in os.environ.get("HISTORY", "").split(",") if h.strip()]
# bank titles that were added by mistake (wrong Wikipedia match) are removed on every run
BAD_TITLES = {"colgate university", "mountaineering", "casper (film)", "neomycin/polymyxin b/bacitracin"}
try:
    BLOCKED = {x.lower() for x in json.load(open("data/blocked.json"))}   # topics the Brain rejected: never added back
except Exception:
    BLOCKED = set()
remove = set(r.strip().lower() for r in os.environ.get("REMOVE", "").split("|") if r.strip()) | BAD_TITLES | BLOCKED
bank = [b for b in json.load(open("data/topics.json")) if b["title"].lower() not in remove]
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
MIN_MARKERS = 3
MARKERS = ["advertis", "campaign", "marketing", "marketed", "slogan", "brand", "promot", "profit", "sold", "sales", "company", "invented", "popular", "tradition", "myth", "claim", "lobby", "consumer", "customers", "founded"]
# a wrong match (a university, a film, a village) is rejected by what the first sentence says the page IS
OFFTOPIC = re.compile(r"^[^.]{0,120}\bis (a|an|the) [^.]{0,60}\b(film|album|village|species|genus|university|college|mountain|mountains)\b", re.I)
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
for c in cands:
    t = str(c.get("title", "")).strip()
    q = str(c.get("q", "")).strip()
    if not t or not q or len(q) > 140:
        continue
    if t.lower() in existing or t.lower() in seen:
        report.append("SKIP-DUP-TITLE " + t)
        continue
    seen.add(t.lower())
    time.sleep(1.0)
    w, err = resolve(t)
    if not w:
        report.append(("ERR-WIKI %s (%s)" % (t, err)) if err else ("NO-WIKI " + t))
        continue
    canon, ex = w
    if canon.lower() in existing or canon.lower() in remove:
        report.append("SKIP-DUP-CANON " + canon)
        continue
    if OFFTOPIC.search(ex[:300]):
        report.append("NO-TOPIC %s (page is not a brand, product or belief)" % canon)
        continue
    low = ex.lower()
    hits = [m for m in MARKERS if m in low]
    if len(hits) < MIN_MARKERS:
        report.append("NO-STORY %s (%d markers)" % (canon, len(hits)))
        continue
    checked.append({"title": canon, "q": q, "text": canon + ". " + q + " " + ex[:300]})
base_texts = [b["title"] + ". " + b["q"] for b in bank] + history
accepted = []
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
        accepted.append({"q": c["q"], "title": c["title"]})
        kept.append(vc[i])
        report.append("KEEP %.3f %s" % (sc, c["title"]))
        if len(accepted) >= MAXADD:
            break
bank2 = bank + accepted
json.dump(bank2, open("data/topics.json", "w"), indent=2, ensure_ascii=False)
open("data/refill_report.txt", "w").write(chr(10).join(report) + chr(10) + "candidates %d, resolved with a real story %d, added %d, bank size %d" % (len(cands), len(checked), len(accepted), len(bank2)) + chr(10))
print(chr(10).join(report))
