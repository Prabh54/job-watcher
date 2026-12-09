"""audit_ca.py — one-off audit (Dec 8 2026), audit-ca branch only. Collects every Canadian
intern/co-op role the free sources list right now (all repos, every careers board, Indeed, Job
Bank), applies the watcher's own filters, and records whether the watcher has it in seen.json.
Writes audit_ca.json for comparison with job_queue.xlsx. No pushes, nothing written to data/."""
import os, json
os.environ["DRY_RUN"] = "1"
import watcher as W

seen = json.load(open("data/seen.json"))
health = json.load(open("data/health.json"))
jobs, notes = [], []
for name, (kind, url) in W.REPOS.items():
    try:
        got = W.from_repo(name, kind, url); jobs += got; notes.append(f"{name}: {len(got)}")
    except Exception as e:
        notes.append(f"{name}: FAILED {e}")
try:
    tj, ok = W.from_targets(health); jobs += tj; notes.append(f"careers: {len(tj)} from {len(ok)} companies")
except Exception as e:
    notes.append(f"careers FAILED {e}")
try:
    ij = W.from_indeed(72 * 3600); jobs += ij; notes.append(f"indeed 72h: {len(ij)}")
except Exception as e:
    notes.append(f"indeed FAILED {e}")
try:
    jb = W.from_jobbank(); jobs += jb; notes.append(f"jobbank: {len(jb)}")
except Exception as e:
    notes.append(f"jobbank FAILED {e}")

vansh = seen.get("vansh", {})
out = []
for j in jobs:
    if not j.get("role") or not j.get("link") or not W.is_relevant(j["role"], j["location"]):
        continue
    if not W.in_canada(j["location"]):
        continue
    link = j["link"]
    if "go.vansh.nyc" in link and vansh.get(link):
        link = vansh[link]
    keys = W.job_keys(j["company"], j["role"], j["location"])
    out.append({"company": j["company"], "role": j["role"], "location": j["location"], "link": link,
                "source": j.get("source", ""),
                "in_seen_keys": any(k in seen["keys"] for k in keys),
                "in_seen_links": W.clean_link(link) in seen["links"]})
json.dump({"notes": notes, "jobs": out}, open("audit_ca.json", "w"), indent=1)
print("\n".join(notes))
print(len(out), "Canadian relevant rows;", sum(not (o["in_seen_keys"] or o["in_seen_links"]) for o in out), "not in seen.json")
for o in out:
    if not (o["in_seen_keys"] or o["in_seen_links"]):
        print("  NOT SEEN:", o["source"], "|", o["company"], "|", o["role"], "|", o["location"], "|", o["link"])
