"""Push the refill commit. The Brain's topic picker removes a topic from data/topics.json at any time, so a plain rebase can conflict:
in that case the refill's additions are re-applied on top of the newest main instead of being lost."""
import json, subprocess as sp, time

FILES = ["data/refill_report.txt", "data/seen.json", "data/pending_topics.json"]

def run(*a, check=True):
    return sp.run(a, check=check, capture_output=True, text=True)

for attempt in range(8):
    r = run("git", "pull", "--rebase", "-q", check=False)
    if r.returncode != 0:
        run("git", "rebase", "--abort", check=False)
        mine = json.loads(run("git", "show", "HEAD:data/topics.json").stdout)
        before = json.loads(run("git", "show", "HEAD~1:data/topics.json").stdout)
        had = {b["title"].lower() for b in before}
        added = [b for b in mine if b["title"].lower() not in had]
        keep = {f: run("git", "show", "HEAD:" + f).stdout for f in FILES}
        run("git", "fetch", "-q", "origin", "main")
        run("git", "reset", "-q", "--hard", "origin/main")
        cur = json.load(open("data/topics.json"))
        have = {b["title"].lower() for b in cur}
        cur += [b for b in added if b["title"].lower() not in have]
        json.dump(cur, open("data/topics.json", "w"), indent=2, ensure_ascii=False)
        for f, txt in keep.items():
            open(f, "w").write(txt)
        run("git", "add", "data/topics.json", *FILES)
        run("git", "commit", "-q", "-m", "Refill topic bank (re-applied after a concurrent topic pick)", check=False)
        print("re-applied %d topics on top of the newest main" % len(added))
    if run("git", "push", check=False).returncode == 0:
        print("pushed")
        break
    time.sleep(5 + attempt * 3)
else:
    raise SystemExit("push failed")
