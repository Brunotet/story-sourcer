"""Candidate generator that needs no LLM and no n8n: it reads Wikipedia's own
"List of common misconceptions" pages and turns every linked article into a candidate topic.
Each entry keeps its claim text, so a question can be written for it later."""
import html, json, os, random, re, time, urllib.parse, urllib.request, urllib.error

UA = {"User-Agent": "story-sourcer-refill/1.2 (https://github.com/Brunotet/story-sourcer; automated topic bank refill)"}
API = "https://en.wikipedia.org/w/api.php"
ORIGIN = ["origin", "popular", "myth", "marketing", "marketed", "advertis", "invented", "coined", "campaign", "brand",
          "company", "tradition", "folklore", "legend", "originated", "century", "slogan", "propaganda", "believed",
          "belief", "commonly", "widely", "stems", "misattribut", "urban"]
SKIP_TITLE = re.compile(r"^(\d{1,4}(s)?( bc| ad)?|list of .*|wikipedia:.*|help:.*|file:.*|category:.*|portal:.*|template:.*)$", re.I)
SKIP_PAGE = re.compile(r"(references|external links|see also|notes)$", re.I)


def _get(url, tries=5):
    last = None
    for a in range(tries):
        try:
            return json.load(urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40))
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 429 or e.code >= 500:
                time.sleep(min(3 * (a + 1), 30))
                continue
            raise
        except Exception as e:
            last = e
            time.sleep(2 * (a + 1))
    raise last


def list_pages(limit=40):
    q = urllib.parse.urlencode({"action": "query", "list": "prefixsearch", "pssearch": "List of common misconceptions",
                                "pslimit": str(limit), "format": "json"})
    d = _get(API + "?" + q)
    names = [p["title"] for p in (d.get("query") or {}).get("prefixsearch", [])]
    return [n for n in names if n.lower().startswith("list of common misconceptions")]


def page_html(title):
    q = urllib.parse.urlencode({"action": "parse", "page": title, "prop": "text", "format": "json", "formatversion": "2",
                                "disablelimitreport": "1", "disableeditsection": "1"})
    d = _get(API + "?" + q)
    return ((d.get("parse") or {}).get("text")) or ""


def entries_from_html(htm):
    out = []
    for m in re.finditer(r"<li>(.*?)</li>", htm, re.S):
        raw = m.group(1)
        links = []
        for a in re.finditer(r'<a href="/wiki/([^"#?]+)"[^>]*>', raw):
            t = urllib.parse.unquote(a.group(1)).replace("_", " ").strip()
            if ":" in t or SKIP_TITLE.match(t) or t in links:
                continue
            links.append((t, a.start()))
        text = re.sub(r"<[^>]+>", "", raw)
        text = re.sub(r"\[\d+\]|\[[a-z]\]|\[citation needed\]", "", html.unescape(text))
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) < 45 or len(text) > 600 or not links:
            continue
        out.append((text, [t for t, _ in links][:4]))
    return out


def score(text):
    low = text.lower()
    return sum(1 for w in ORIGIN if w in low)


# Wikipedia categories that hold everyday beliefs, habits, products and traditions with a persuasion or profit story.
# Each run samples some of them and one level of their subcategories, so the pool is far larger than the misconception lists.
SEED_CATS = [
    "Superstitions", "Urban legends", "Folk beliefs", "Health fads", "Fad diets", "Diets", "Dietary supplements",
    "Advertising slogans", "Advertising campaigns", "Marketing techniques", "Consumer behaviour", "Planned obsolescence",
    "Wedding traditions", "Christmas traditions", "Easter traditions", "Halloween", "Valentine's Day", "Gift giving",
    "Etiquette", "Social conventions", "Cultural conventions", "Superfoods", "Breakfast cereals", "Soft drinks",
    "Energy drinks", "Sports drinks", "Fast food", "Snack foods", "Candy", "Chewing gum", "Toys", "Board games",
    "Cleaning products", "Personal hygiene products", "Cosmetics", "Hair care", "Oral hygiene", "Sleep", "Coffee",
    "Tea", "Alcoholic drinks", "Cocktails", "Fashion accessories", "Clothing", "Jewellery", "Perfumes", "Sunscreens",
    "Productivity", "Time management", "Education reform", "School traditions", "Workplace", "Money", "Credit cards",
    "Loyalty programs", "Retail", "Shopping", "Sales promotion", "Product placement", "Branding", "Consumer electronics",
    "Video game culture", "Fitness", "Exercise", "Weight loss", "Vitamins", "Sports traditions", "Birthday",
    "Greeting cards", "Holiday foods", "Kitchen utensils", "Home appliances", "Furniture", "Baby products", "Pet food",
]
BAD_CAT_TITLE = re.compile(r"^(list|lists|timeline|outline|index|glossary|comparison|history) of |\(disambiguation\)|^category:|^template:", re.I)


def members(cat, kind, limit):
    q = urllib.parse.urlencode({"action": "query", "list": "categorymembers", "cmtitle": "Category:" + cat.replace("Category:", ""),
                                "cmtype": kind, "cmlimit": str(limit), "format": "json", "cmnamespace": "0" if kind == "page" else "14"})
    d = _get(API + "?" + q)
    return [m["title"] for m in (d.get("query") or {}).get("categorymembers", [])]


def category_candidates(skip, seen, n_seeds=14, log=print):
    pool = {}
    seeds = random.sample(SEED_CATS, min(n_seeds, len(SEED_CATS)))
    used = 0
    for c in seeds:
        try:
            subs = members(c, "subcat", 60)
            time.sleep(0.5)
            cats = [c] + random.sample(subs, min(5, len(subs)))
            for cat in cats:
                for t in members(cat, "page", 200):
                    k = t.lower()
                    if BAD_CAT_TITLE.search(t) or SKIP_TITLE.match(t) or k in skip or k in seen or k in pool:
                        continue
                    pool[k] = {"title": t, "claim": "", "score": 0}
                used += 1
                time.sleep(0.4)
        except Exception as e:
            log("WIKI-CAT-ERR %s %s" % (c, str(e)[:60]))
    log("wiki categories: %d seeds, %d categories read, %d fresh candidate titles" % (len(seeds), used, len(pool)))
    items = list(pool.values())
    random.shuffle(items)
    return items


def generate(skip, seen, want=700, log=print):
    """skip/seen: sets of lowercase titles that must not come back. Returns candidates sorted by how much the entry talks about origins."""
    try:
        pages = list_pages()
    except Exception as e:
        log("WIKI-LIST-ERR " + str(e)[:80])
        return []
    random.shuffle(pages)
    pool = {}
    n_entries = 0
    for p in pages:
        try:
            htm = page_html(p)
        except Exception as e:
            log("WIKI-PAGE-ERR %s %s" % (p, str(e)[:60]))
            continue
        time.sleep(1.0)
        for text, links in entries_from_html(htm):
            n_entries += 1
            for t in links[:3]:
                k = t.lower()
                if k in skip or k in seen or k in pool:
                    continue
                pool[k] = {"title": t, "claim": text[:420], "score": score(text)}
    log("wiki lists: %d pages, %d entries, %d fresh candidate titles" % (len(pages), n_entries, len(pool)))
    items = list(pool.values())
    random.shuffle(items)
    items.sort(key=lambda c: -c["score"])
    items = items[:want]
    try:
        items += category_candidates(skip | {i["title"].lower() for i in items}, seen, log=log)[:want]
    except Exception as e:
        log("WIKI-CAT-ERR " + str(e)[:80])
    return items
