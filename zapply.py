"""
zapply.py — turn a Zapply redirect link into the real job posting link.

Zapply's /l/d/... links stopped redirecting for scripts in Oct 2026: every one bounces to the
generic zapply.jobs/jobs/ page, so the watcher could never fetch the posting or its JD (97 rows
in job_queue.xlsx sat at "Needs JD"). The slug itself names the original posting, though:

  ashby-{org}-{uuid}          → jobs.ashbyhq.com/{org}/{uuid}
  lever-{org}-{uuid}          → jobs.lever.co/{org}/{uuid}
  greenhouse-{org}-{id}       → job-boards.greenhouse.io/{org}/jobs/{id}
  sr-{company}-{id}           → jobs.smartrecruiters.com/{company}/{id}
  microsoft-{id}              → jobs.careers.microsoft.com/global/en/job/{id}
  bytedance-{id}              → jobs.bytedance.com/en/position/{id}/detail
  phenom-cisco-{id}           → jobs.cisco.com/jobs/ProjectDetail/{id}
  workday-{tenant}-{site}-{req} → found WITHOUT asking Workday when possible (Dec 4 2026):
                                  1. another repo lists the same req with its direct link
                                     (speedyapply / Simplify carry most of them), or
                                  2. the tenant's wdN host is known (learned for free from every
                                     Workday link in the other repos, or cached), and one search
                                     call on that host finds the req.
                                  The old version guessed the host by trying up to 44 hosts in a
                                  row, with no pause. While Workday was refusing GitHub (HTTP 429,
                                  from ~Nov 15) every guess failed and the tenant was cached as
                                  "none" for good: 65 of 127 employers (CIBC, NVIDIA, Intel, GM,
                                  Cisco, Motorola ...) could never resolve again. Guessing is gone,
                                  "none" is ignored, and a 429 never poisons the cache.

Anything else (oracle-*, qualcomm-*) is returned unchanged.
"""

import re

try:                      # requests is optional so the Mac backfill (stdlib only) can import this
    import requests
    HTTPError = requests.HTTPError
except ImportError:       # pragma: no cover
    requests = None

    class HTTPError(Exception):
        """Raised by a caller's post() for a 4xx/5xx answer (the Mac backfill's stand-in)."""

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/126 Safari/537.36")
HTTP = None
if requests is not None:
    HTTP = requests.Session()
    HTTP.headers.update({"User-Agent": UA})
TIMEOUT = 15
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# Req IDs use uppercase prefixes (JR-, R_, REQ-, DT-) and site slugs are lowercase, so the prefix
# is uppercase-only: otherwise "...-search-2621721" would read "arch-2621721" as the req.
WD_REQ = r"((?:[A-Z]{1,4}[-_])?[A-Z]{0,4}\d+(?:-\d+)*)$"


def slug_of(url):
    m = re.search(r"zapply\.jobs/l/d/([^/?#]+)", url or "")
    return m.group(1) if m else ""


def parse_workday_slug(slug):
    """workday-{tenant}-{site}-{req} -> (tenant, site_slug, req) or None."""
    m = re.match(r"workday-([a-z0-9]+)-(.+)$", slug or "", re.I)
    if not m:
        return None
    tenant, rest = m.group(1).lower(), m.group(2)
    r = re.search(WD_REQ, rest)
    if not r or r.start() == 0:
        return None
    return tenant, rest[:r.start()].rstrip("-"), r.group(1)


def req_norm(req):
    return re.sub(r"[-_]", "", req or "").lower()


def workday_index(links):
    """From direct Workday links (any source), learn tenant -> host and (tenant, req) -> link.

    Workday links end in _{REQ} ("..._R7963", "..._JR2030178", "..._J-00359214"), so the req in a
    Zapply slug can be matched to another repo's link for the same posting with no network call.
    """
    hosts, reqs = {}, {}
    for link in links:
        m = re.match(r"https?://(([a-z0-9-]+)\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?[^/]+/job/.*_([A-Za-z0-9_-]+)$",
                     link or "")
        if not m:
            continue
        host, tenant, tail = m.group(1), m.group(2).lower(), m.group(3)
        hosts.setdefault(tenant, host)
        # the req is the tail after the title's last underscore, sometimes with a -1 / -2 suffix
        reqs.setdefault((tenant, req_norm(tail)), link)
        reqs.setdefault((tenant, req_norm(re.sub(r"-\d$", "", tail))), link)
        m2 = re.search(r"_([A-Za-z]{1,4}_[A-Za-z0-9-]+)$", link)     # "..._R_12345": req has its own _
        if m2:
            reqs.setdefault((tenant, req_norm(m2.group(1))), link)
    return {"hosts": hosts, "reqs": reqs}


def _workday(slug, cache, index=None, post=None):
    parsed = parse_workday_slug(slug)
    if not parsed:
        return ""
    tenant, site_slug, req = parsed
    want = req_norm(req)
    index = index or {"hosts": {}, "reqs": {}}
    hit = index["reqs"].get((tenant, want))
    if hit:
        return hit                                   # same posting, direct link from another repo
    host = index["hosts"].get(tenant) or cache.get(tenant)
    old = cache.get(f"{tenant}/{site_slug}")         # cache entries from the old version
    if not host and old and old != "none":
        host = old
    if not host or post is None:
        return ""                                    # unknown host: no guessing (see docstring)
    cache[tenant] = host
    for site in dict.fromkeys([site_slug.replace("-", "_"), site_slug]):
        try:
            resp = post(f"https://{host}/wday/cxs/{tenant}/{site}/jobs",
                        {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": req})
        except HTTPError:
            continue                                 # wrong site spelling; try the other one
        for p in resp.json().get("jobPostings", []):
            blob = (p.get("externalPath", "") + " " + " ".join(p.get("bulletFields") or [])).lower()
            if want in re.sub(r"[-_]", "", blob):
                return f"https://{host}/{site}{p['externalPath']}"
        return ""                                    # right site, req not listed (closed)
    return ""


def direct_link(url, cache=None, index=None, post=None):
    """Real posting link for a Zapply link, or the original URL when it can't be worked out.
    `cache` is a dict the caller keeps between runs (Workday tenant → host), `index` comes from
    workday_index() over this run's other links, and `post(url, body)` is the caller's
    rate-limited Workday POST (targets._workday_post); it may raise targets.WorkdayBlocked."""
    cache = {} if cache is None else cache
    slug = slug_of(url)
    if not slug:
        return url
    m = re.match(rf"ashby-(.+)-({UUID})$", slug)
    if m:
        return f"https://jobs.ashbyhq.com/{m.group(1)}/{m.group(2)}"
    m = re.match(rf"lever-(.+)-({UUID})$", slug)
    if m:
        return f"https://jobs.lever.co/{m.group(1)}/{m.group(2)}"
    m = re.match(r"greenhouse-([\w.-]+?)-(\d{6,})$", slug)
    if m:
        return f"https://job-boards.greenhouse.io/{m.group(1)}/jobs/{m.group(2)}"
    m = re.match(r"sr-([\w.-]+?)-(\d{6,})$", slug)
    if m:
        return f"https://jobs.smartrecruiters.com/{m.group(1)}/{m.group(2)}"
    m = re.match(r"microsoft-(\d+)$", slug)
    if m:
        return f"https://jobs.careers.microsoft.com/global/en/job/{m.group(1)}"
    m = re.match(r"bytedance-(\d+)$", slug)
    if m:
        return f"https://jobs.bytedance.com/en/position/{m.group(1)}/detail"
    m = re.match(r"phenom-cisco-(\d+)$", slug)
    if m:
        return f"https://jobs.cisco.com/jobs/ProjectDetail/{m.group(1)}"
    if slug.startswith("workday-"):
        return _workday(slug, cache, index, post) or url
    return url
