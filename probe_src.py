"""One-off (Dec 9 2026), round 2: test new readers for JazzHR (TechInsights), Oracle HCM (Citco),
UKG UltiPro (Hammond), and look at why Jobvite returns 0 for Wind River and what Dayforce (Eclipse)
serves. Runs only on the probe-src branch; writes probe_src_result.json."""
import json, re, traceback
import requests
import targets
from targets import _get, _text, HTTP, TIMEOUT
from urllib.parse import quote, urljoin
import html

def f_jazzhr(sub):
    page = _get(f"https://{sub}.applytojob.com/apply").text
    out, seen = [], set()
    for li in re.split(r"(?i)<li[^>]*class=\"[^\"]*list-group-item", page)[1:]:
        a = re.search(r'(?is)<a[^>]+href="(https://[^"]+/apply/[A-Za-z0-9]+/[^"]+)"[^>]*>(.*?)</a>', li)
        if not a or a.group(1) in seen:
            continue
        seen.add(a.group(1))
        loc = re.search(r'(?is)fa-map-marker[^>]*>\s*</i>(.*?)</li>', li) or re.search(r'(?is)map-marker.*?</i>\s*([^<]+)', li)
        out.append(dict(role=_text(a.group(2)), location=_text(loc.group(1)) if loc else "", link=a.group(1), jd=""))
    return out, page

def f_oracle(host, site):
    out = []
    for term in targets.SEARCH_TERMS:
        url = (f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
               f"&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={site},"
               f"keyword=%22{quote(term)}%22,limit=200,sortBy=POSTING_DATES_DESC")
        d = _get(url).json()
        for it in d.get("items", []):
            for r in it.get("requisitionList", []):
                out.append(dict(role=r.get("Title", ""), location=r.get("PrimaryLocation", ""),
                                link=f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{r.get('Id')}", jd=""))
    return out

def f_ultipro(base):
    url = base.rstrip("/") + "/JobBoardView/LoadSearchResults"
    body = {"opportunitySearch": {"Top": 200, "Skip": 0, "QueryString": "", "OrderBy": [{"Value": "postedDateDesc",
            "PropertyName": "PostedDate", "Ascending": False}], "Filters": [{"t": "TermsSearchFilterDto", "fieldName": 4, "extra": None, "values": []},
            {"t": "TermsSearchFilterDto", "fieldName": 5, "extra": None, "values": []},
            {"t": "TermsSearchFilterDto", "fieldName": 6, "extra": None, "values": []}]}, "matchCriteria": {"PreferredJobs": [], "Educations": [],
            "LicenseAndCertifications": [], "Skills": [], "hasNoLicenses": False, "SkippedSkills": []}}
    r = HTTP.post(url, json=body, timeout=TIMEOUT, headers={"Content-Type": "application/json; charset=utf-8"})
    r.raise_for_status()
    d = r.json()
    out = []
    for o in d.get("opportunities", []):
        locs = o.get("Locations") or []
        place = ""
        if locs:
            a = (locs[0].get("Address") or {})
            place = ", ".join(x for x in (a.get("City"), (a.get("State") or {}).get("Code")) if x)
        out.append(dict(role=o.get("Title", ""), location=place, link=base.rstrip("/") + f"/OpportunityDetail?opportunityId={o.get('Id')}", jd=""))
    return out, d.get("totalCount")

out = {}
def run(name, fn):
    try:
        res = fn()
        out[name] = res
    except Exception as e:
        out[name] = {"error": f"{type(e).__name__}: {str(e)[:300]}", "tb": traceback.format_exc()[-600:]}

def jazz():
    jobs, page = f_jazzhr("techinsights")
    i = page.find("Software Development Co-op")
    return {"n": len(jobs), "sample": jobs[:40], "html_around": page[max(0, i-1500):i+800]}
run("jazzhr techinsights", jazz)
run("oracle citco", lambda: (lambda j: {"n": len(j), "sample": j[:40]})(f_oracle("fa-euxc-saasfaprod1.fa.ocs.oraclecloud.com", "CX_1")))
run("ultipro hammond", lambda: (lambda r: {"n": len(r[0]), "total": r[1], "sample": r[0][:40]})(
    f_ultipro("https://recruiting.ultipro.ca/HAM5000HAMM/JobBoard/d886e470-2a21-498f-9532-54d7b09cb302")))
def jobvite():
    res = {}
    for u in ["https://jobs.jobvite.com/windriver/search?q=intern", "https://jobs.jobvite.com/windriver/jobs", "https://jobs.jobvite.com/windriver"]:
        r = HTTP.get(u, timeout=TIMEOUT)
        t = r.text
        i = t.find("Intern")
        res[u] = {"status": r.status_code, "final": r.url, "len": len(t), "around": t[max(0, i-1200):i+600],
                  "job_links": sorted(set(re.findall(r'href="([^"]*/job/[^"]+)"', t)))[:30]}
    return res
run("jobvite windriver", jobvite)
def dayforce():
    res = {}
    for u in ["https://jobs.dayforcehcm.com/en-CA/eclipse/CANDIDATEPORTAL", "https://jobs.dayforcehcm.com/en-CA/eclipse/CANDIDATEPORTAL/jobs"]:
        r = HTTP.get(u, timeout=TIMEOUT)
        t = r.text
        res[u] = {"status": r.status_code, "len": len(t), "api_hints": sorted(set(re.findall(r'["\'](/api/[^"\']{3,120})["\']', t)))[:30],
                  "titles": re.findall(r'"jobTitle"\s*:\s*"([^"]+)"', t)[:40], "head": t[:1500]}
    return res
run("dayforce eclipse", dayforce)
def oncoustics():
    r = HTTP.get("https://www.oncoustics.com/careers/1", timeout=TIMEOUT)
    return {"posts": sorted(set(re.findall(r'href="(/careers-post/[^"]+)"', r.text)))}
run("oncoustics site", oncoustics)
json.dump(out, open("probe_src_result.json", "w"), indent=1, default=str)
print("done")
