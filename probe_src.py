"""One-off (Dec 9 2026): find working job feeds for companies csjobs.ca showed but the watcher
doesn't poll. Runs only on the probe-src branch; writes probe_src_result.json."""
import json, re, traceback
import requests
import targets

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
FEEDS = {
    "Wind River": [["jobvite", "windriver"]],
    "Citco": [["greenhouse", "citco"], ["lever", "citco"], ["smartrecruiters", "Citco"], ["workable", "citco"], ["ashby", "citco"]],
    "Oncoustics": [["bamboohr", "oncoustics"], ["workable", "oncoustics"], ["greenhouse", "oncoustics"], ["lever", "oncoustics"],
                   ["breezy", "oncoustics"], ["recruitee", "oncoustics"], ["ashby", "oncoustics"]],
    "Peripheral": [["ashby", "peripheral"], ["ashby", "peripheral-labs"], ["ashby", "peripherallabs"], ["lever", "peripheral"],
                   ["lever", "peripherallabs"], ["greenhouse", "peripherallabs"], ["greenhouse", "peripheral"], ["workable", "peripheral-labs"]],
    "Eclipse Automation": [["workable", "eclipse-automation"], ["smartrecruiters", "EclipseAutomation"], ["bamboohr", "eclipseautomation"],
                           ["greenhouse", "eclipseautomation"], ["lever", "eclipseautomation"], ["recruitee", "eclipseautomation"]],
    "Hammond Power Solutions": [["smartrecruiters", "HammondPowerSolutions"], ["bamboohr", "hammondpowersolutions"],
                                ["workable", "hammond-power-solutions"], ["greenhouse", "hammondpowersolutions"]],
    "BlackBerry": [["greenhouse", "blackberry"], ["lever", "blackberry"], ["smartrecruiters", "BlackBerry"]],
    "TechInsights": [["bamboohr", "techinsights"], ["greenhouse", "techinsights"], ["lever", "techinsights"]],
}
PAGES = {
    "Citco": ["https://www.citco.com/careers", "https://www.citco.com/careers/search-jobs"],
    "Oncoustics": ["https://www.oncoustics.com/careers"],
    "Peripheral": ["https://careers.inovia.vc/companies/peripheral-labs", "https://jobs.khoslaventures.com/companies/peripheral-labs#content",
                   "https://www.peripheral.so", "https://peripheral.so/careers", "https://www.peripherallabs.com/careers"],
    "Eclipse Automation": ["https://www.eclipseautomation.com/careers", "https://eclipseautomation.com/careers/"],
    "Hammond Power Solutions": ["https://americas.hammondpowersolutions.com/careers", "https://americas.hammondpowersolutions.com/careers/current-opportunities"],
    "BlackBerry": ["https://www.blackberry.com/us/en/company/careers", "https://www.blackberry.com/en/careers"],
    "TechInsights": ["https://techinsights.applytojob.com/apply"],
}
ATS = re.compile(r"https?://[a-z0-9.-]*(myworkdayjobs|greenhouse|lever\.co|ashbyhq|workable|bamboohr|smartrecruiters|jobvite|icims|"
                 r"applytojob|recruitee|breezy|dayforcehcm|ultipro|ukg|successfactors|taleo|oraclecloud|dover|rippling|paylocity|"
                 r"adp|avature|phenom|eightfold|jazzhr|teamtailor|pinpoint|personio|careers-page|getro|comeet)[a-z0-9./?=_&%-]*", re.I)
out = {"feeds": {}, "pages": {}}
for co, feeds in FEEDS.items():
    for f in feeds:
        key = f"{co} :: {f}"
        try:
            jobs = targets.read_feed(f)
            out["feeds"][key] = {"n": len(jobs), "sample": [(j["role"], j.get("location"), j["link"]) for j in jobs[:12]]}
        except Exception as e:
            out["feeds"][key] = {"error": f"{type(e).__name__}: {str(e)[:150]}"}
for co, urls in PAGES.items():
    for u in urls:
        try:
            r = requests.get(u, headers=UA, timeout=25)
            hosts = sorted(set(m.group(0)[:160] for m in ATS.finditer(r.text)))[:40]
            titles = []
            if "applytojob" in u:
                titles = re.findall(r'(?is)<a[^>]+href="(https://[^"]+/apply/[A-Za-z0-9]+/[^"]+)"[^>]*>(.*?)</a>', r.text)[:40]
                titles = [(re.sub(r"<[^>]+>", "", t).strip(), l) for l, t in titles]
            out["pages"][u] = {"status": r.status_code, "final": r.url, "len": len(r.text), "ats": hosts, "titles": titles,
                               "snippet": re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text))[:400] if not hosts else ""}
        except Exception as e:
            out["pages"][u] = {"error": f"{type(e).__name__}: {str(e)[:150]}"}
json.dump(out, open("probe_src_result.json", "w"), indent=1)
print(json.dumps({k: (v.get("n"), v.get("error")) for k, v in out["feeds"].items()}, indent=1))
