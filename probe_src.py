"""Round 3 (Dec 9 2026): run the new target entries through the real targets.py + watcher filter."""
import json, sys, traceback
import targets, watcher
names = {"TechInsights", "Citco", "Hammond Power Solutions"}
out = {}
for t in targets.CANADA_EMPLOYERS:
    if t["name"] in names:
        try:
            jobs = targets.fetch_target(t)
            rel = [j for j in jobs if watcher.is_relevant(j["role"], j["location"])]
            out[t["name"]] = {"n": len(jobs), "relevant": [(j["role"], j["location"], j["link"]) for j in rel],
                              "canada_sample": [(j["role"], j["location"]) for j in jobs if watcher.in_canada(j["location"])][:25]}
        except Exception:
            out[t["name"]] = {"error": traceback.format_exc()[-800:]}
json.dump(out, open("probe_src_result.json", "w"), indent=1)
print(json.dumps({k: v.get("n") for k, v in out.items()}))
