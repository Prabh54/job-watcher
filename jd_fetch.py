"""
jd_fetch.py — fetch a job description from a posting link. Shared by the cloud watcher
(watcher.py) and the Mac backfill (fill_jds.py next to sync.py). Standard library only, so it
runs on the Mac's python3 with nothing extra installed.

Added Dec 4 2026. 538 rows in job_queue.xlsx sat at "Needs JD". By link:
  Workday 269 (122 direct + 147 behind Zapply)  Workday refuses GitHub's servers (HTTP 429), but
                                                answers a home connection, so the Mac backfill
                                                fetches these.
  Oracle Cloud 77, UKG/UltiPro 20, BambooHR 14,  no reader existed for these. Each has a public
  ADP 8, Dover 6                                 JSON endpoint (checked by hand Dec 4 2026).
  company sites with ?gh_jid=                    Greenhouse behind the company's own domain; the
                                                board name is guessed from the domain.
  everything else                               Jina Reader (r.jina.ai) renders the page in a real
                                                browser and returns its text. Free without a key at
                                                20 requests a minute, so calls are capped and spaced.

fetch_jd(url) returns (text, state):
  state "ok"      text is the description
  state "closed"  the employer's own system says the posting is gone (404, removed, inactive)
  state "none"    couldn't get it (blocked, unknown site, error); try again later
"""

import html
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, quote, urlparse

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/126 Safari/537.36")
TIMEOUT = 20
MIN_CHARS = 200
JD_WORDS = re.compile(r"\b(qualifications|requirements|responsibilities|what you.ll do|about the role|"
                      r"about you|you will|who you are|skills|experience)\b", re.I)

# Jina Reader: free without an API key at 20 requests/minute per IP. Callers set the budget per
# run (jina_budget(n)); calls are spaced JINA_GAP_SEC apart so a run never trips the limit.
JINA_GAP_SEC = 3.5
_jina = {"left": 0, "last": 0.0}
_jina_lock = threading.Lock()


def jina_budget(n):
    _jina["left"] = max(0, int(n))


class Resp:
    def __init__(self, status, text="", url=""):
        self.status, self.text, self.url = status, text or "", url

    def json(self):
        return json.loads(self.text)


_ctx = None


def _ssl_ctx():
    """python.org Python on a Mac ships without root certificates; use macOS's own bundle."""
    global _ctx
    if _ctx is None:
        _ctx = ssl.create_default_context()
        for cafile in ("/etc/ssl/cert.pem",):
            if os.path.exists(cafile):
                _ctx = ssl.create_default_context(cafile=cafile)
                break
    return _ctx


def http_get(url, accept_json=False, timeout=TIMEOUT, headers=None):
    """GET that never raises for an HTTP status: returns Resp(status, text, final_url).
    Network errors return status 0."""
    h = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9",
         "Accept": "application/json" if accept_json else "text/html,application/json;q=0.9,*/*;q=0.8"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    try:
        try:
            r = urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.URLError as e:
            if "CERTIFICATE_VERIFY_FAILED" not in str(e):
                raise
            r = urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx())
        with r:
            return Resp(r.status, r.read().decode("utf-8", "replace"), r.geturl())
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", "replace")
        except Exception:
            body = ""
        return Resp(e.code, body, url)
    except Exception:
        return Resp(0, "", url)


def html_to_text(s):
    s = str(s or "")
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</h\d>|</tr>", "\n", s)
    s = re.sub(r"(?i)<li[^>]*>", "\n• ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"\n\s*\n\s*\n+", "\n\n", s)
    return s.strip()


def _ok(text):
    text = (text or "").strip()
    return (text, "ok") if len(text) >= MIN_CHARS else None


def _json(resp):
    try:
        return resp.json()
    except Exception:
        return None


# ----------------------------------------------------------------------------- ATS readers
# Each takes (url, get) and returns (text, state), or None when the link isn't theirs.

def _greenhouse_api(token, job_id, get, explicit=True):
    r = get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{job_id}", True)
    if r.status == 200:
        d = _json(r) or {}
        return _ok(html_to_text(html.unescape(d.get("content", "")))) or ("", "none")
    if r.status == 404 and explicit:
        return "", "closed"
    return None


def _board_guesses(url, company):
    """Greenhouse board names to try for a company-site link like stripe.com/jobs?gh_jid=123."""
    host = urlparse(url).netloc.lower().split(":")[0]
    parts = [p for p in host.split(".") if p not in ("www", "careers", "jobs", "apply", "boards")]
    base = parts[-2] if len(parts) >= 2 else (parts[0] if parts else "")
    out = [base, base.replace("-", "")]
    words = re.sub(r"[^a-z0-9 ]+", " ", (company or "").lower()).split()
    words = [w for w in words if w not in ("inc", "llc", "ltd", "corp", "corporation", "the", "co")]
    if words:
        out += ["".join(words), words[0]]
    return [g for g in dict.fromkeys(out) if g]


def r_greenhouse(url, get, company=""):
    m = (re.search(r"greenhouse\.io/(?:embed/job_app\?for=)?([\w-]+)/jobs/(\d+)", url)
         or re.search(r"greenhouse\.io/.*?for=([\w-]+).*?token=(\d+)", url))
    if m and m.group(1) not in ("embed", "v1"):
        return _greenhouse_api(m.group(1), m.group(2), get)
    m = re.search(r"careerpuck\.com/job-board/([\w-]+)/job/(\d+)", url)
    if m:
        return _greenhouse_api(m.group(1), m.group(2), get)
    q = parse_qs(urlparse(url).query)
    gid = (q.get("gh_jid") or q.get("token") or [""])[0]
    if gid.isdigit():
        for token in _board_guesses(url, company):
            res = _greenhouse_api(token, gid, get, explicit=False)
            if res:
                return res
        return None          # unknown board: let the page readers try
    return None


def r_lever(url, get, company=""):
    m = re.search(r"jobs\.lever\.co/([\w.-]+)/([\w-]{36})", url)
    if not m:
        return None
    r = get(f"https://api.lever.co/v0/postings/{m.group(1)}/{m.group(2)}", True)
    if r.status == 404:
        return "", "closed"
    d = _json(r) if r.status == 200 else None
    if not d:
        return "", "none"
    parts = [d.get("descriptionPlain", "")]
    for lst in d.get("lists", []):
        parts.append(lst.get("text", "") + ":\n" + html_to_text(lst.get("content", "")))
    parts.append(d.get("additionalPlain", ""))
    return _ok("\n\n".join(p for p in parts if p)) or ("", "none")


def r_ashby(url, get, company=""):
    m = re.search(r"jobs\.ashbyhq\.com/([\w.%-]+)/([\w-]{36})", url)
    if not m:
        return None
    r = get(f"https://api.ashbyhq.com/posting-api/job-board/{m.group(1)}", True)
    d = _json(r) if r.status == 200 else None
    if not d:
        return "", "none"
    for j in d.get("jobs", []):
        if j.get("id") == m.group(2):
            return _ok(j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml", ""))) or ("", "none")
    return "", "closed"          # the board answered and this job isn't on it


def r_smartrecruiters(url, get, company=""):
    m = re.search(r"jobs\.smartrecruiters\.com/([\w.-]+)/(\d+)", url)
    if not m:
        return None
    r = get(f"https://api.smartrecruiters.com/v1/companies/{m.group(1)}/postings/{m.group(2)}", True)
    if r.status == 404:
        return "", "closed"
    d = _json(r) if r.status == 200 else None
    if not d:
        return "", "none"
    sec = d.get("jobAd", {}).get("sections", {})
    return _ok("\n\n".join(html_to_text(sec[k].get("text", "")) for k in
                           ("companyDescription", "jobDescription", "qualifications", "additionalInformation")
                           if k in sec)) or ("", "none")


def r_workable(url, get, company=""):
    m = re.search(r"apply\.workable\.com/([\w-]+)/j/(\w+)", url)
    if not m:
        return None
    r = get(f"https://apply.workable.com/api/v2/accounts/{m.group(1)}/jobs/{m.group(2)}", True)
    if r.status == 404:
        return "", "closed"
    d = _json(r) if r.status == 200 else None
    if not d:
        return "", "none"
    return _ok("\n\n".join(html_to_text(d.get(k, "")) for k in ("description", "requirements", "benefits")
                           if d.get(k))) or ("", "none")


def workday_api_url(url):
    p = urlparse(url)
    if "myworkdayjobs.com" not in p.netloc:
        return ""
    parts = [x for x in p.path.split("/") if x]
    if parts and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", parts[0]):
        parts = parts[1:]
    if "job" not in parts:
        return ""
    i = parts.index("job")
    tenant = p.netloc.split(".")[0]
    return f"https://{p.netloc}/wday/cxs/{tenant}/{parts[0]}/job/{'/'.join(parts[i + 1:])}"


def r_workday(url, get, company="", workday_get=None):
    api = workday_api_url(url)
    if not api:
        return None
    r = (workday_get or (lambda u: get(u, True)))(api)
    if r is None:
        return "", "none"              # caller's gate said not now (Workday refusing us)
    if r.status == 200:
        d = _json(r) or {}
        return _ok(html_to_text(d.get("jobPostingInfo", {}).get("jobDescription", ""))) or ("", "none")
    # A removed posting answers 404, or 403 {"errorCode": "S22", "message": "permission denied"}
    # (checked Dec 4 2026 against a closed Capital One req). 429 / 5xx mean "not now".
    if r.status == 404 or (r.status == 403 and '"errorCode"' in r.text):
        return "", "closed"
    return "", "none"


def r_oracle(url, get, company=""):
    """Oracle Cloud HCM candidate sites: .../hcmUI/CandidateExperience/en/sites/CX_1013/job/227"""
    m = re.search(r"^(https?://[^/]+)/hcmUI/CandidateExperience/[\w-]+/sites/([\w-]+)/(?:requisitions/preview|job)/(\d+)", url)
    if not m:
        return None
    base, site, jid = m.group(1).replace(":443", ""), m.group(2), m.group(3)
    r = get(f"{base}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all&onlyData=true"
            f"&finder=ById;Id=%22{jid}%22,siteNumber={site}", True)
    d = _json(r) if r.status == 200 else None
    if d is None:
        return "", "none"
    items = d.get("items") or []
    if not items:
        return "", "closed"            # the site answered and the requisition isn't listed
    it = items[0]
    parts = [html_to_text(it.get(k) or "") for k in
             ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr")]
    return _ok("\n\n".join(p for p in parts if p)) or ("", "none")


def r_bamboohr(url, get, company=""):
    m = re.search(r"https?://([\w-]+)\.bamboohr\.com/(?:careers|jobs)/(?:view\.php\?id=)?(\d+)", url)
    if not m:
        return None
    r = get(f"https://{m.group(1)}.bamboohr.com/careers/{m.group(2)}/detail", True)
    if r.status == 404:
        return "", "closed"
    d = _json(r) if r.status == 200 else None
    if not d:
        return "", "none"
    jo = (d.get("result") or {}).get("jobOpening") or {}
    return _ok(html_to_text(jo.get("description", ""))) or ("", "none")


def r_ultipro(url, get, company=""):
    """UKG (UltiPro) boards embed the posting as JSON in the page: CandidateOpportunityDetail({...})."""
    if "ultipro.c" not in url or "OpportunityDetail" not in url:
        return None
    r = get(url, False)
    if r.status != 200:
        return "", "closed" if r.status == 404 else "none"
    i = r.text.find("CandidateOpportunityDetail(")
    if i < 0:
        return "", "none"
    m = re.search(r'"Description":"((?:[^"\\]|\\.)*)"', r.text[i:i + 400000])
    if not m:
        return "", "none"
    try:
        raw = json.loads('"' + m.group(1) + '"')
    except Exception:
        return "", "none"
    return _ok(html_to_text(raw)) or ("", "none")


def r_adp(url, get, company=""):
    if "workforcenow.adp.com" not in url:
        return None
    q = parse_qs(urlparse(url).query)
    cid, jid = (q.get("cid") or [""])[0], (q.get("jobId") or [""])[0]
    if not (cid and jid):
        return None
    r = get(f"https://workforcenow.adp.com/mascsr/default/careercenter/public/events/staffing/v1/"
            f"job-requisitions/{quote(jid)}?cid={quote(cid)}&lang=en_US", True)
    if r.status == 404:
        return "", "closed"
    d = _json(r) if r.status == 200 else None
    if not d:
        return "", "none"
    return _ok(html_to_text(d.get("requisitionDescription", ""))) or ("", "none")


def r_dover(url, get, company=""):
    m = re.search(r"dover\.(?:io|com)/(?:apply/(?:job/|[\w-]+/)?|job/)([0-9a-f-]{36})", url)
    if not m:
        return None
    r = get(f"https://jobs.dover.com/api/v1/inbound/application-portal-job/{m.group(1)}", True)
    if r.status == 404:
        return "", "closed"
    d = _json(r) if r.status == 200 else None
    if not d:
        return "", "none"
    if d.get("active") is False:
        return "", "closed"
    return _ok(html_to_text(d.get("user_provided_description") or "")) or ("", "none")


READERS = [r_greenhouse, r_lever, r_ashby, r_smartrecruiters, r_workable, r_oracle, r_bamboohr,
           r_ultipro, r_adp, r_dover]


# ----------------------------------------------------------------------------- page readers

def jd_jsonld(page):
    """Most career pages embed schema.org JobPosting data with the full description."""
    for block in re.findall(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page):
        try:
            data = json.loads(block.strip())
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                t = node.get("@type")
                if (t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t)) and node.get("description"):
                    return html_to_text(node["description"])
                stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
            elif isinstance(node, list):
                stack.extend(node)
    return ""


def jd_page_text(page):
    """The page's visible text, if it looks like a job posting."""
    page = re.sub(r"(?is)<(nav|header|footer)[^>]*>.*?</\1>", " ", page)
    text = html_to_text(page)
    if len(text) > 800 and JD_WORDS.search(text):
        return text[:12000]
    return ""


def jd_jina(url):
    """Jina Reader renders the page in a browser and returns its text. Budgeted and spaced."""
    with _jina_lock:
        if _jina["left"] <= 0:
            return ""
        _jina["left"] -= 1
        wait = _jina["last"] + JINA_GAP_SEC - time.time()
        if wait > 0:
            time.sleep(wait)
        _jina["last"] = time.time()
    r = http_get("https://r.jina.ai/" + url, timeout=45, headers={"Accept": "text/plain"})
    if r.status != 200:
        return ""
    text = r.text
    if re.search(r"(?im)^Warning: Target URL returned error|Access Denied|captcha|are you a robot", text[:1500]):
        return ""
    text = re.sub(r"(?s)^.*?Markdown Content:\s*", "", text, count=1)
    if len(text) > 800 and JD_WORDS.search(text):
        return text[:12000]
    return ""


def fetch_jd(url, company="", get=None, workday_get=None, use_jina=True):
    """(text, state) for one posting link. Never raises."""
    get = get or (lambda u, accept_json=False: http_get(u, accept_json))
    try:
        if not url or "linkedin.com" in url or "zapply.jobs/" in url:
            return "", "none"
        res = r_workday(url, get, company, workday_get)
        if res:
            return res
        for reader in READERS:
            res = reader(url, get, company)
            if res:
                if res[1] != "none" or not use_jina:
                    return res
                break          # an ATS link whose API gave nothing usable: try the page too
        page_url = url
        if "icims.com" in page_url:  # iCIMS shows the posting inside an iframe page
            page_url += ("&" if "?" in page_url else "?") + "in_iframe=1"
        page_url = re.sub(r"(amazon\.jobs/(?:\w+/)?jobs/\d+)/apply", r"\1", page_url)
        r = get(page_url, False)
        if r.status == 200:
            text = jd_jsonld(r.text) or jd_page_text(r.text)
            if len(text) >= MIN_CHARS:
                return text, "ok"
        if use_jina:
            text = jd_jina(url)
            if len(text) >= MIN_CHARS:
                return text, "ok"
        return "", "none"
    except Exception:
        return "", "none"
