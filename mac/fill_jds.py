#!/usr/bin/env python3
"""
fill_jds.py — fills in "Needs JD" rows in job_queue.xlsx. Runs at the end of every sync.py run
(:10 and :40 each hour), or by hand:  python3 fill_jds.py

Lives next to sync.py with jd_fetch.py and zapply.py (copies of the files in the job-watcher repo).
Standard library only, like sync.py.

Why on the Mac (Dec 4 2026): half of the 538 "Needs JD" rows are Workday postings, and Workday
refuses GitHub's servers (HTTP 429) while answering a home connection normally. The other half were
sites the watcher had no reader for (Oracle Cloud, UKG, BambooHR, ADP, Dover, company sites with
?gh_jid=), which jd_fetch.py now reads, with Jina Reader as the last resort.

Each run, up to MAX_ROWS rows (Canadian first, then newest):
  description found → Job_Description filled, Cover_Letter set, Fit / Fit_Why scored (if
                      ANTHROPIC_API_KEY is in .env), Status "New". A US role scoring
                      LOW_FIT_US or under gets Status "Low fit" instead, and a US role whose
                      description rules out sponsorship gets "No sponsorship". Rows are never
                      deleted or moved.
  posting gone      → Status "Closed", Error_Detail says when it was checked.
  nothing yet       → left at "Needs JD"; tried again after RETRY_HOURS, at most MAX_TRIES times.
  zapply.jobs link  → replaced with the employer's own link when it can be worked out.

Never touches the sheet while Excel has it open or apply_batch.py is running. Writes to a temp file
and swaps it in, so a crash can't leave a half-written sheet. The first run saves a copy of the
sheet to backup/job_queue_before_jd_backfill.xlsx.
"""

import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
import jd_fetch as J      # noqa: E402
import zapply             # noqa: E402

QUEUE_PATH = BASE_DIR / "job_queue.xlsx"
STATE_PATH = BASE_DIR / ".jd_backfill.json"
BACKUP_PATH = BASE_DIR / "backup" / "job_queue_before_jd_backfill.xlsx"
PROFILE_PATH = BASE_DIR / "fit_profile.txt"
ENV_PATH = BASE_DIR / ".env"

MAX_ROWS = 30             # rows looked up per run
TIME_BUDGET_SEC = 300     # stop starting new lookups after this
MAX_TRIES = 3             # "nothing yet" this many times → left alone for good
RETRY_HOURS = 12
JINA_PER_RUN = 15         # Jina Reader's free tier allows 20 a minute; calls are spaced 3.5s
LOW_FIT_US = 6            # Dec 4 2026: keep US roles at fit 7+
JD_MIN_CHARS = 200
EXCEL_CELL_LIMIT = 32000

FIT_MODEL = "claude-haiku-5-5"
FIT_MIN_JD_CHARS = 400
FIT_MAX_JD_CHARS = 9000

# Copied from watcher.py so the scores here match the cloud's.
FIT_SYSTEM = 'You rate how well ONE job posting fits ONE candidate. You are screening a high\nvolume of internship postings so the candidate can spend his limited time on the best ones.\n\nReply with EXACTLY one line, nothing else:\nSCORE|REASON\n\nSCORE is an integer 1-10. REASON is at most 10 words, naming the single most decisive factor\nabout the WORK itself (the stack, the specialty, the level).\nStart the line with the digits. Never write anything before the number.\n\nIGNORE ENTIRELY, as if it were not in the posting: work authorization, visa sponsorship, the\nright to work, citizenship, security clearance, relocation, city, country, whether it is\nremote, hybrid or onsite, AND the start term, season or year (Winter/Summer/Fall, 2026, 2027,\n"Jan start", and so on). A separate filter handles authorization, and the candidate reads the\nterm off the job title himself and decides on it. These must never change the score and must\nnever appear in REASON. Judge only how well his skills, stack and level match the actual work.\nIf the only problem with a posting is one of the ignored items, it scores high.\n\nCalibrate strictly. Most postings are average; do not cluster everything at 7-8.\n 9-10  Core software/full-stack intern or co-op. His main stack. Nothing disqualifying.\n 7-8   Clearly suitable. Good overlap, small gaps he could cover.\n 5-6   Plausible but partial: adjacent domain, or a stack he only touches lightly.\n 3-4   Weak: different specialty, or asks for skills/experience he does not have.\n 1-2   Wrong: senior-level, requires a degree he lacks, or unrelated field.\n\nHard caps (these override everything above): if the posting REQUIRES current Master\'s or PhD\nenrollment or a graduate degree, score at most 3. If it requires French (or another language\nbesides English) fluency, score at most 3. If it requires years of professional experience\nbeyond an internship, score at most 3. "Preferred" or "nice to have" is not a requirement.\n\nLow-code/no-code roles (Power Platform, Copilot Studio, RPA) and generic IT or "technical"\ninternships with little real coding: 4-5 at most, whatever company or AI label they carry.\n\nFrontend, backend and full-stack web roles are ALL his core work: never mark a role down for\nleaning frontend or leaning backend.\nJudge the work, not the company\'s industry. A web, backend, data or AI role at an IoT, energy,\nfinance, insurance or healthcare company scores on its stack and tasks. Mark down for domain only\nwhen the work itself needs specialist knowledge (robotics, VLSI/EDA, embedded, physics modelling).\n\nMark down hard for: years of experience beyond a student, graduate degree required, a specialty\nhe has no exposure to (embedded, firmware, hardware, game engines, security research, mobile\nnative). Mark up for: web/full-stack, backend/API and database work, his named languages and\nframeworks, AI/LLM application engineering (RAG, agents, LLM evaluation), data/ML with Python,\nand co-op or internship framing.'
VISA_BLOCK = re.compile("|".join(f"(?:{p})" for p in ['u\\.?\\s?s\\.? citizen(ship)?\\s+(is\\s+|are\\s+)?(required|only|mandatory)', '(must|required to|need to|needs to) be (a |an )?(u\\.?\\s?s\\.?|united states) citizen', '(require[sd]?|requiring) (u\\.?\\s?s\\.?|united states) citizenship', 'citizenship (is |are )?(required|mandatory)', '(must|required to) be (a |an )?u\\.?\\s?s\\.? person', '\\bitar\\b', '(security|secret|top secret|government|dod|ts/sci|public trust) clearance', '(obtain|maintain|hold|possess|eligible (for|to obtain)) (an? |the )?(active |current )?(\\w+ ){0,2}clearance', '\\bts/sci\\b', "(will not|won't|cannot|can't|can not|unable to|not able to|do not|does not|don't|doesn't|are not able to|is not able to) (offer |provide |support )?(visa |immigration |employment )?sponsor", '(not|no longer) (be )?(eligible|available) for (visa |immigration )?sponsorship', '\\bno (visa |immigration )?sponsorship', 'sponsorship (is |will )?not (be )?(available|offered|provided|possible)', 'without (the )?(need for |requiring )?(current or future |future |current )?(visa |employer |immigration |company )?sponsorship', 'authorized to work in the (u\\.?\\s?s\\.?|united states) (on a permanent basis|without)', '(cpt|opt|f-?1|h-?1b|j-?1)[^.]{0,40}(not|ineligible|cannot|unable)']), re.I)


def _env_key():
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if key or not ENV_PATH.exists():
        return key
    for line in ENV_PATH.read_text().splitlines():
        m = re.match(r"\s*(?:export\s+)?ANTHROPIC_API_KEY\s*=\s*['\"]?([^'\"\s]+)", line)
        if m:
            return m.group(1)
    return ""


def clip_words(text, limit=105):
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return (cut or text[:limit]) + "…"


def parse_fit(text):
    text = (text or "").strip()
    if not text:
        return None, ""
    m = re.search(r"\b(\d{1,2})\s*\|\s*(.+)", text)
    if m:
        return max(1, min(10, int(m.group(1)))), clip_words(re.sub(r"\s+", " ", m.group(2)))
    m = re.search(r"\b(?:10|[1-9])\b", text)
    if m:
        rest = text[m.end():].lstrip(" :|-–—.")
        return int(m.group(0)), clip_words(re.sub(r"\s+", " ", rest))
    return None, ""


def score_fit(key, profile, company, role, location, jd):
    """(score, reason) from the same Haiku prompt the cloud watcher uses, or (None, '')."""
    if not (key and profile) or len(jd) < FIT_MIN_JD_CHARS:
        return None, ""
    body = {"model": FIT_MODEL, "max_tokens": 64, "thinking": {"type": "disabled"}, "system": FIT_SYSTEM,
            "messages": [{"role": "user", "content":
                          f"CANDIDATE:\n{profile}\n\nJOB: {role} at {company} ({location})\n\n"
                          f"DESCRIPTION:\n{jd[:FIT_MAX_JD_CHARS]}"}]}
    for attempt in range(2):
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(),
                                     headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                                              "content-type": "application/json"})
        try:
            try:
                r = urllib.request.urlopen(req, timeout=45)
            except urllib.error.URLError as e:
                if "CERTIFICATE_VERIFY_FAILED" not in str(e):
                    raise
                r = urllib.request.urlopen(req, timeout=45, context=J._ssl_ctx())
            with r:
                d = json.loads(r.read())
            return parse_fit("".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text"))
        except urllib.error.HTTPError as e:
            if e.code == 400 and attempt == 0:     # older API: no explicit "disabled" thinking
                body.pop("thinking", None)
                body["max_tokens"] = 600
                continue
            return None, ""
        except Exception:
            return None, ""
    return None, ""


# ----------------------------------------------------------------------------- Workday (home IP)

class _WorkdayStop(Exception):
    pass


_wd = {"stopped": False, "last": 0.0, "posts": 0}


def _workday_post(api, body):
    """Workday search POST for zapply.direct_link(). One every 1.5s; a 429 stops Workday for the run."""
    if _wd["stopped"] or _wd["posts"] >= 40:
        raise _WorkdayStop()
    wait = _wd["last"] + 1.5 - time.time()
    if wait > 0:
        time.sleep(wait)
    _wd["posts"] += 1
    req = urllib.request.Request(api, data=json.dumps(body).encode(), method="POST",
                                 headers={"User-Agent": J.UA, "Accept": "application/json",
                                          "Content-Type": "application/json"})
    try:
        try:
            r = urllib.request.urlopen(req, timeout=20)
        except urllib.error.URLError as e:
            if isinstance(e, urllib.error.HTTPError) or "CERTIFICATE_VERIFY_FAILED" not in str(e):
                raise
            r = urllib.request.urlopen(req, timeout=20, context=J._ssl_ctx())
        with r:
            return J.Resp(r.status, r.read().decode("utf-8", "replace"), api)
    except urllib.error.HTTPError as e:
        if e.code == 429:
            _wd["stopped"] = True
            raise _WorkdayStop()
        raise zapply.HTTPError(str(e.code))
    finally:
        _wd["last"] = time.time()


def _workday_get(api):
    if _wd["stopped"]:
        return None
    wait = _wd["last"] + 1.5 - time.time()
    if wait > 0:
        time.sleep(wait)
    r = J.http_get(api, accept_json=True)
    _wd["last"] = time.time()
    if r.status == 429:
        _wd["stopped"] = True
        return None
    return r


# ----------------------------------------------------------------------------- main

def backfill(log=print, excel_is_open=lambda: False, batch_is_running=lambda: False,
             needs_cover_letter=lambda jd: "No", notify=lambda msg: None):
    if not QUEUE_PATH.exists() or excel_is_open() or batch_is_running():
        return 0
    try:
        state = json.loads(STATE_PATH.read_text())
    except Exception:
        state = {}
    tries = state.setdefault("tries", {})
    wd_hosts = state.setdefault("wd_hosts", {})

    from openpyxl import load_workbook
    wb = load_workbook(QUEUE_PATH)
    ws = wb.worksheets[0]
    header = [c.value for c in ws[1]]
    col = {h: i + 1 for i, h in enumerate(header) if h}
    for needed in ("Application_Link", "Job_Description", "Status"):
        if needed not in col:
            log(f"JD backfill: no '{needed}' column, skipped")
            return 0

    def cell(r, name):
        return ws.cell(row=r, column=col[name]).value if name in col else None

    def put(r, name, value):
        if name in col:
            ws.cell(row=r, column=col[name], value=value)

    now = datetime.now()
    retry_before = (now - timedelta(hours=RETRY_HOURS)).isoformat(timespec="minutes")
    rows, links = [], []
    for r in range(2, ws.max_row + 1):
        link = str(cell(r, "Application_Link") or "").strip()
        if link:
            links.append(link)
        if str(cell(r, "Status") or "").strip() != "Needs JD" or not link:
            continue
        t = tries.get(link)
        if t and (t[0] >= MAX_TRIES or t[1] > retry_before):
            continue
        rows.append(r)
    if not rows:
        return 0
    # Canadian first; within each group newest first
    ca = [r for r in rows if str(cell(r, "Country") or "") == "Canada"]
    us = [r for r in rows if r not in ca]
    newest = lambda rs: sorted(rs, key=lambda r: str(cell(r, "Found_At") or ""), reverse=True)
    rows = (newest(ca) + newest(us))[:MAX_ROWS]

    if not BACKUP_PATH.exists():
        BACKUP_PATH.parent.mkdir(exist_ok=True)
        shutil.copy2(QUEUE_PATH, BACKUP_PATH)
        log(f"JD backfill: saved a copy of the sheet to {BACKUP_PATH.name} before the first change")

    wd_index = zapply.workday_index([l for l in links if "myworkdayjobs.com" in l])
    key, profile = _env_key(), (PROFILE_PATH.read_text().strip() if PROFILE_PATH.exists() else "")
    J.jina_budget(JINA_PER_RUN)
    start = time.time()
    filled = closed = low = nosp = relinked = tried = 0
    for r in rows:
        if time.time() - start > TIME_BUDGET_SEC:
            break
        tried += 1
        link = str(cell(r, "Application_Link")).strip()
        company = str(cell(r, "Company_Name") or "")
        role = str(cell(r, "Role_Title") or "")
        location = str(cell(r, "Location") or "")
        is_us = str(cell(r, "Country") or "") != "Canada"
        real = link
        if "zapply.jobs/" in link:
            try:
                real = zapply.direct_link(link, wd_hosts, wd_index, post=_workday_post)
            except Exception:
                real = link
            if real != link and real not in links:
                put(r, "Application_Link", real)
                links.append(real)
                relinked += 1
        text, st = J.fetch_jd(real, company, workday_get=_workday_get)
        stamp = now.strftime("%Y-%m-%d")
        if st == "ok" and len(text) >= JD_MIN_CHARS:
            jd = text[:EXCEL_CELL_LIMIT]
            put(r, "Job_Description", jd)
            put(r, "Cover_Letter", needs_cover_letter(jd))
            put(r, "Error_Detail", "")
            status = "New"
            fit, why = score_fit(key, profile, company, role, location, jd)
            if fit is not None:
                put(r, "Fit", fit)
                put(r, "Fit_Why", why)
            if is_us and VISA_BLOCK.search(jd):
                status, nosp = "No sponsorship", nosp + 1
                put(r, "Visa", "no sponsorship (JD) ❌")
            elif is_us and fit is not None and fit <= LOW_FIT_US:
                status, low = "Low fit", low + 1
            put(r, "Status", status)
            filled += 1
            tries.pop(link, None)
        elif st == "closed":
            put(r, "Status", "Closed")
            put(r, "Error_Detail", f"Posting closed (checked {stamp})")
            closed += 1
            tries.pop(link, None)
        else:
            n = (tries.get(link) or [0, ""])[0] + 1
            tries[link] = [n, now.isoformat(timespec="minutes")]
            if n >= MAX_TRIES:
                put(r, "Error_Detail", f"JD not found after {n} tries ({stamp}); paste it in by hand")

    changed = filled or closed or relinked or any(
        str(cell(r, "Error_Detail") or "").startswith("JD not found") for r in rows)
    if changed:
        fd, tmp = tempfile.mkstemp(suffix=".xlsx", dir=str(BASE_DIR))
        os.close(fd)
        try:
            wb.save(tmp)
            if excel_is_open() or batch_is_running():
                os.remove(tmp)
                log("JD backfill: sheet got opened mid-run, nothing written; will retry next run")
                return 0
            os.replace(tmp, QUEUE_PATH)
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
    STATE_PATH.write_text(json.dumps(state))
    left = sum(1 for rr in range(2, ws.max_row + 1) if str(cell(rr, "Status") or "") == "Needs JD")
    msg = (f"JD backfill: {filled} filled, {closed} closed, {tried - filled - closed} not found yet"
           + (f", {low} US low fit" if low else "") + (f", {nosp} US no sponsorship" if nosp else "")
           + (f", {relinked} Zapply link(s) fixed" if relinked else "")
           + (", Workday paused (429)" if _wd["stopped"] else "") + f" · {left} still need a JD")
    log(msg)
    if filled or closed:
        notify(msg)
    return filled


if __name__ == "__main__":
    try:
        import sync as S
        backfill(S.log, S.excel_is_open, S.batch_is_running, S.needs_cover_letter, S.notify)
    except ImportError:
        backfill()
