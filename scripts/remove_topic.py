import json, os
# Remove rejected topics from the bank and remember them forever (data/blocked.json) so refills never add them back.
rem = [r.strip() for r in os.environ.get("REMOVE", "").split("|") if r.strip()]
low = {r.lower() for r in rem}
def load(p, default):
    try:
        return json.load(open(p))
    except Exception:
        return default
bank = load("data/topics.json", [])
keep = [b for b in bank if b.get("title", "").lower() not in low]
json.dump(keep, open("data/topics.json", "w"), indent=2, ensure_ascii=False)
blocked = load("data/blocked.json", [])
have = {b.lower() for b in blocked}
blocked += [r for r in rem if r.lower() not in have]
json.dump(sorted(blocked, key=str.lower), open("data/blocked.json", "w"), indent=2, ensure_ascii=False)
print("removed %d from bank (%d -> %d); blocklist now %d" % (len(bank) - len(keep), len(bank), len(keep), len(blocked)))
