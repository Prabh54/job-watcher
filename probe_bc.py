"""
probe_bc.py — one-off checks for the Dec 8 2026 BC expansion. Run by .github/workflows/probe-bc.yml
on the probe-bc branch only; writes probe_bc_result.json, which the workflow pushes to the
probe-bc-result branch. Sends no pushes and never touches data/ or main.

  1. For every name in bc_candidates.txt, find which public job board it uses (Greenhouse, Lever,
     Ashby, BambooHR, Workable, Recruitee, Breezy, SmartRecruiters) and whether it lists any
     Canadian / BC postings.
  2. LinkedIn: which geoId the guest search resolves "British Columbia" to.
  3. Job Bank: what its BC search pages return from GitHub's servers.
"""

import json
import re
from concurrent.futures import ThreadPoolExecutor

import requests

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/126 Safari/537.36")
S = requests.Session()
S.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
CA = re.compile(r"\b(canada|british columbia|\bbc\b|vancouver|burnaby|richmond|surrey|victoria|kelowna|"
                r"toronto|ontario|montr[eé]al|quebec|calgary|alberta|ottawa|waterloo|edmonton|remote.{0,20}canada|"
                r"north vancouver|coquitlam|new westminster|squamish|nanaimo)\b", re.I)
BC = re.compile(r"\b(british columbia|\bbc\b|vancouver|burnaby|richmond, ?bc|surrey|victoria, ?bc|kelowna|"
                r"north vancouver|coquitlam|new westminster|squamish|nanaimo)\b", re.I)


def get(url, **kw):
    kw.setdefault("timeout", 15)
    return S.get(url, **kw)


def p_greenhouse(s):
    r = get(f"https://boards-api.greenhouse.io/v1/boards/{s}/jobs")
    if r.status_code != 200:
        return None
    jobs = [(j.get("title", ""), (j.get("location") or {}).get("name", "")) for j in r.json().get("jobs", [])]
    name = ""
    m = get(f"https://boards-api.greenhouse.io/v1/boards/{s}")
    if m.status_code == 200:
        name = m.json().get("name", "")
    return name, jobs


def p_lever(s):
    r = get(f"https://api.lever.co/v0/postings/{s}?mode=json")
    if r.status_code != 200 or not isinstance(r.json(), list):
        return None
    out = []
    for j in r.json():
        cat = j.get("categories") or {}
        out.append((j.get("text", ""), "; ".join(cat.get("allLocations") or [cat.get("location", "")])))
    return "", out


def p_ashby(s):
    r = get(f"https://api.ashbyhq.com/posting-api/job-board/{s}")
    if r.status_code != 200:
        return None
    d = r.json()
    if "jobs" not in d:
        return None
    out = []
    for j in d["jobs"]:
        locs = [j.get("location", "")] + [x.get("location", "") for x in j.get("secondaryLocations") or []]
        out.append((j.get("title", ""), "; ".join(x for x in locs if x)))
    return "", out


def p_bamboohr(s):
    r = get(f"https://{s}.bamboohr.com/careers/list", headers={"Accept": "application/json"}, allow_redirects=False)
    if r.status_code != 200:
        return None
    try:
        d = r.json()
    except ValueError:
        return None
    out = []
    for j in d.get("result", []):
        loc = j.get("location") or {}
        out.append((j.get("jobOpeningName", ""), ", ".join(x for x in (loc.get("city"), loc.get("state")) if x)))
    return "", out


def p_workable(s):
    r = get(f"https://apply.workable.com/api/v1/widget/accounts/{s}")
    if r.status_code != 200:
        return None
    d = r.json()
    out = [(j.get("title", ""), ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x))
           for j in d.get("jobs", [])]
    return d.get("name", ""), out


def p_recruitee(s):
    r = get(f"https://{s}.recruitee.com/api/offers/", allow_redirects=False)
    if r.status_code != 200:
        return None
    try:
        d = r.json()
    except ValueError:
        return None
    return "", [(o.get("title", ""), o.get("location", "")) for o in d.get("offers", [])]


def p_breezy(s):
    r = get(f"https://{s}.breezy.hr/json", allow_redirects=False)
    if r.status_code != 200:
        return None
    try:
        d = r.json()
    except ValueError:
        return None
    if not isinstance(d, list):
        return None
    return "", [(j.get("name", ""), (j.get("location") or {}).get("name", "")) for j in d]


def p_smartrecruiters(s):
    r = get(f"https://api.smartrecruiters.com/v1/companies/{s}/postings?limit=100")
    if r.status_code != 200:
        return None
    d = r.json()
    if not d.get("totalFound"):
        return None          # unknown companies also answer 200 with nothing in them
    out = [(j.get("name", ""), ", ".join(x for x in ((j.get("location") or {}).get("city"),
                                                     (j.get("location") or {}).get("region"),
                                                     (j.get("location") or {}).get("country")) if x))
           for j in d.get("content", [])]
    return "", out


PROBES = [("greenhouse", p_greenhouse), ("lever", p_lever), ("ashby", p_ashby), ("bamboohr", p_bamboohr),
          ("workable", p_workable), ("recruitee", p_recruitee), ("breezy", p_breezy),
          ("smartrecruiters", p_smartrecruiters)]


def slugs_for(name, explicit):
    base = re.sub(r"[^a-z0-9]", "", name.lower())
    hyph = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    out = list(explicit) + [base, hyph]
    seen, res = set(), []
    for s in out:
        if s and s not in seen:
            seen.add(s)
            res.append(s)
    return res


def probe_company(item):
    name, explicit = item
    found = []
    for s in slugs_for(name, explicit):
        for kind, fn in PROBES:
            try:
                got = fn(s)
            except Exception:
                continue
            if got is None:
                continue
            board_name, jobs = got
            found.append({"ats": kind, "slug": s, "board_name": board_name, "total": len(jobs),
                          "canada": sum(1 for _, l in jobs if CA.search(l or "")),
                          "bc": sum(1 for _, l in jobs if BC.search(l or "")),
                          "sample": [f"{t} | {l}" for t, l in jobs if CA.search(l or "")][:5]
                          or [f"{t} | {l}" for t, l in jobs][:3]})
    return {"name": name, "found": found}


def linkedin_geo():
    out = {}
    for label, geo in (("102044150", "102044150"), ("103366113", "103366113"), ("no geoId", "")):
        url = ("https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=co-op"
               "&location=British%20Columbia%2C%20Canada" + (f"&geoId={geo}" if geo else "") + "&start=0")
        try:
            r = get(url)
            locs = re.findall(r'job-search-card__location">\s*([^<]+?)\s*<', r.text)
            out[label] = {"status": r.status_code, "n": len(locs), "locations": locs[:15]}
        except Exception as e:
            out[label] = {"error": str(e)[:200]}
    return out


def jobbank():
    urls = {
        "software BC": "https://www.jobbank.gc.ca/jobsearch/jobsearch?searchstring=software&locationstring=British+Columbia&sort=D",
        "co-op BC": "https://www.jobbank.gc.ca/jobsearch/jobsearch?searchstring=co-op&locationstring=British+Columbia&sort=D",
        "developer student BC": "https://www.jobbank.gc.ca/jobsearch/jobsearch?searchstring=developer+student&locationstring=British+Columbia&sort=D",
        "rss software BC": "https://www.jobbank.gc.ca/jobsearch/feed/jobSearchRSSfeed?searchstring=software&locationstring=British+Columbia&sort=D",
        "youth": "https://www.jobbank.gc.ca/youth",
    }
    out = {}
    for k, u in urls.items():
        try:
            r = get(u, timeout=25)
            articles = re.findall(r'<article[^>]*id="article-(\d+)"', r.text)
            out[k] = {"status": r.status_code, "final_url": r.url, "len": len(r.text), "articles": len(articles),
                      "head": r.text[:200], "sample": r.text[r.text.find("<article"):r.text.find("<article") + 3000]
                      if "<article" in r.text else r.text[:3000]}
        except Exception as e:
            out[k] = {"error": str(e)[:200]}
    return out


def apify_bc():
    """Tiny paid check (~20 results): which LinkedIn location string/geoId really returns BC jobs."""
    import os, time
    tok = os.environ.get("APIFY_TOKEN", "")
    if not tok:
        return {"error": "no APIFY_TOKEN"}
    urls = [
        "https://www.linkedin.com/jobs/search/?keywords=co-op&location=British%20Columbia%2C%20Canada&geoId=102044150&f_TPR=r604800&sortBy=DD",
        "https://www.linkedin.com/jobs/search/?keywords=co-op&location=British%20Columbia%2C%20Canada&f_TPR=r604800&sortBy=DD",
    ]
    out = {}
    api = "https://api.apify.com/v2"
    auth = {"Authorization": f"Bearer {tok}"}
    for u in urls:
        r = requests.post(f"{api}/acts/curious_coder~linkedin-jobs-scraper/runs", headers=auth,
                          json={"urls": [u], "scrapeCompany": False, "limitPerSource": 10},
                          params={"maxItems": 10}, timeout=60)
        if r.status_code >= 400:
            out[u] = {"error": r.text[:300]}
            continue
        run = r.json()["data"]
        for _ in range(60):
            st = requests.get(f"{api}/actor-runs/{run['id']}", headers=auth, timeout=30).json()["data"]["status"]
            if st in ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"):
                break
            time.sleep(5)
        items = requests.get(f"{api}/datasets/{run['defaultDatasetId']}/items", headers=auth,
                             params={"clean": "true"}, timeout=60).json()
        out[u] = {"status": st, "n": len(items),
                  "rows": [f"{it.get('title')} | {it.get('companyName')} | {it.get('location')}" for it in items]}
    return out


def main():
    items = []
    for line in open("bc_candidates.txt", encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, sl = line.partition("|")
        items.append((name.strip(), [x.strip() for x in sl.split(",") if x.strip()]))
    with ThreadPoolExecutor(max_workers=16) as ex:
        companies = list(ex.map(probe_company, items))
    result = {"companies": companies, "apify_bc": apify_bc()}
    with open("probe_bc_result.json", "w") as f:
        json.dump(result, f, indent=1)
    hits = [c for c in companies if c["found"]]
    print(f"{len(hits)}/{len(companies)} companies have a public board")
    for c in hits:
        for f in c["found"]:
            print(f"{c['name']:<32} {f['ats']:<15} {f['slug']:<24} total={f['total']:<4} ca={f['canada']:<3} bc={f['bc']}")
    print(json.dumps(result["apify_bc"], indent=1)[:3000])


if __name__ == "__main__":
    main()
