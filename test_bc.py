"""test_bc.py — one-off check of the Dec 8 2026 changes, run on GitHub (bc-expansion branch only).
Polls every Canadian-employer feed and Job Bank exactly as the watcher would, applies the same
filters, and prints what would reach the sheet. No pushes, nothing written to data/."""
import os
os.environ["DRY_RUN"] = "1"
from concurrent.futures import ThreadPoolExecutor
import targets as T
import watcher as W

new_names = {t["name"] for t in T.CANADA_EMPLOYERS[T.CANADA_EMPLOYERS.index(
    next(t for t in T.CANADA_EMPLOYERS if t["name"] == "Rivian and Volkswagen Group Technologies")):]}
check = [t for t in T.polled() if t["name"] in new_names or t["name"] in ("TELUS", "Hootsuite", "Tenstorrent")]


def one(t):
    try:
        jobs = T.fetch_target(t)
    except Exception as e:
        return t["name"], None, f"{e.__class__.__name__}: {str(e)[:120]}", []
    keep = [j for j in jobs if W.careers_location_ok(j["location"])
            and (not t.get("canada_only") or W.in_canada(j["location"]))]
    rel = [j for j in keep if W.is_relevant(j["role"], j["location"])]
    return t["name"], len(jobs), len(keep), rel


with ThreadPoolExecutor(8) as ex:
    res = list(ex.map(one, check))
fails = 0
for name, total, kept, rel in res:
    if total is None:
        fails += 1
        print(f"FAIL {name}: {kept}")
    else:
        print(f"ok   {name:<40} postings={total:<4} canadian={kept:<4} intern/co-op SWE-data now={len(rel)}")
        for j in rel:
            print(f"       -> {j['role']} | {j['location']} | {j['link']}")
print(f"\n{len(check)} feeds checked, {fails} failed")

import re, requests
variants = {
    "fprov=BC": "searchstring=developer&fprov=BC&sort=D",
    "locationstring=BC": "searchstring=developer&locationstring=BC&sort=D",
    "Vancouver, BC": "searchstring=developer&locationstring=Vancouver%2C+BC&sort=D",
    "Vancouver (BC)": "searchstring=developer&locationstring=Vancouver+%28BC%29&sort=D",
    "fprov=BC student": "searchstring=student&fprov=BC&sort=D",
    "fprov=BC fsrc=21": "fprov=BC&fsrc=21&sort=D",
    "fprov=BC fstd": "searchstring=developer&fprov=BC&fstd=1&sort=D",
}
for k, q in variants.items():
    try:
        r = requests.get(f"https://www.jobbank.gc.ca/jobsearch/jobsearch?{q}", headers={"User-Agent": W.UA}, timeout=30)
        locs = [" ".join(re.sub(r"<[^>]+>", " ", m).split()).replace("Location ", "")[:30] for m in re.findall(r'(?s)<li class="location">(.*?)</li>', r.text)]
        bc = sum(l.endswith("(BC)") for l in locs)
        titles = [" ".join(re.sub(r"<[^>]+>", " ", t).split())[:40] for t in re.findall(r'(?s)<span class="noctitle">(.*?)</span>', r.text)]
        print(f"Job Bank [{k}]: status={r.status_code} n={len(locs)} bc={bc} found={re.search(r'([0-9,]+) jobs? found|found ([0-9,]+)', r.text) and re.search(r'([0-9,]+) jobs? found|found ([0-9,]+)', r.text).group(0)} titles={titles[:6]} locs={locs[:6]}")
    except Exception as e:
        print(k, "ERR", e)
jb = W.from_jobbank()
rel = [j for j in jb if W.is_relevant(j["role"], j["location"])]
print(f"\nJob Bank BC: {len(jb)} postings read, {len(rel)} pass the filter")
for j in jb[:12]:
    print(f"   {j['role']} | {j['company']} | {j['location']}")
for j in rel:
    print(f"   PASS -> {j['role']} | {j['company']} | {j['location']} | {j['link']}")
