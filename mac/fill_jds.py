#!/usr/bin/env python3
"""
fill_jds.py — settles every "Needs JD" row in job_queue.xlsx during the sync, so the sheet is
ready to work from the moment sync.py finishes. Runs at the end of every sync.py run, or by hand:
python3 fill_jds.py

Lives next to sync.py with jd_fetch.py and zapply.py (copies of the files in the job-watcher repo).
Standard library only, like sync.py.

Every "Needs JD" row ends the sync as one of:
  New             description found and filled in (Fit / Fit_Why scored if ANTHROPIC_API_KEY is
                  in .env). A US role scoring LOW_FIT_US or under is "Low fit" instead, and a US
                  role whose description rules out sponsorship is "No sponsorship".
  moved to the    the employer's own system says the posting is gone. The row is moved to the
  "Closed" tab    "Closed" tab (nothing deleted; the rest of the sheet keeps its order).
  Check by hand   couldn't read it automatically. Error_Detail says why. Open the link: if the job
                  is real, paste the description into Job_Description and set Status to "Pending";
                  if it's gone, set Status to "Closed" and the next sync moves it.
Rows marked "Check by hand" only because Workday was refusing requests are tried again next sync.
A zapply.jobs link is replaced with the employer's own link when it can be worked out.

Dec 4 2026, second version: the first one did 30 rows per run with 12-hour retries, which left
rows at "Needs JD" when Prabhraj opened the sheet right after a sync. Now everything is settled in
the same run: non-Workday sites 8 at a time, Workday one at a time (it refuses fast callers, even
from home).

Never touches the sheet while Excel has it open or apply_batch.py is running. Writes to a temp file
and swaps it in. The first run saved a copy to backup/job_queue_before_jd_backfill.xlsx.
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

WORKERS = 8               # non-Workday lookups in parallel
TIME_BUDGET_SEC = 1500    # only the very first big run gets near this; rows left over stay "Needs JD"
JINA_PER_RUN = 60         # Jina Reader's free tier allows 20 a minute; calls are spaced 3.5s apart
WORKDAY_GAP_SEC = 4.0     # Workday refused 1.5s spacing from home on Dec 4 2026
WORKDAY_RETRY_WAIT = 45   # after a 429, wait this long and try once more before giving up for the run
WORKDAY_BUSY = "Workday busy"   # Error_Detail prefix for rows to retry next sync
WORKDAY_MAX_RETRIES = 0          # Dec 4 2026: one try per row, no retries (Prabhraj applies to fresh rows)
WORKDAY_RETRIES_PER_SYNC = 30    # ...and at most 30 of them per sync (newest first), so syncs stay quick
CLOSED_SHEET = "Closed"
DUP_SHEET = "Duplicates"
RECENT_DAYS = 3            # only rows found in the last 3 days are looked up or checked for duplicates;
                           # older rows are never touched (Dec 4 2026: he applies to the last 1-2 days)
DUP_CLEANUP = False
DUP_STATUSES = {"New", "Needs JD", "Check by hand", "Low fit", "No sponsorship"}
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
    if _wd["stopped"] or _wd["posts"] >= 80:
        raise _WorkdayStop()
    wait = _wd["last"] + WORKDAY_GAP_SEC - time.time()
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
    """One Workday call at a time, WORKDAY_GAP_SEC apart. On a 429: wait, retry once, then stop
    Workday for the rest of this run (those rows become "Check by hand: Workday busy")."""
    for attempt in range(2):
        if _wd["stopped"]:
            return None
        wait = _wd["last"] + WORKDAY_GAP_SEC - time.time()
        if wait > 0:
            time.sleep(wait)
        r = J.http_get(api, accept_json=True)
        _wd["last"] = time.time()
        if r.status != 429:
            return r
        if attempt == 0:
            time.sleep(WORKDAY_RETRY_WAIT)
    _wd["stopped"] = True
    return None


# ----------------------------------------------------------------------------- main

def _lookup(row):
    """Runs in a worker thread: (row dict) -> (row dict, real_link, text, state)."""
    link, company = row["link"], row["company"]
    real = link
    if "zapply.jobs/" in link:
        try:
            with _zap_lock:     # the Workday search inside is one-at-a-time anyway
                real = zapply.direct_link(link, row["wd_hosts"], row["wd_index"], post=_workday_post)
        except Exception:
            real = link
    if "zapply.jobs/" in real:
        return row, real, "", "zapply"
    text, st = J.fetch_jd(real, company, workday_get=_workday_get)
    return row, real, text, st


import threading  # noqa: E402
_zap_lock = threading.Lock()


_TERM_WORDS = re.compile(
    r"\b(summer|fall|winter|spring|autumn|20\d\d|january|february|march|april|may|june|july|august|"
    r"september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|"
    r"\d+|months?|mos?|term|co-?op|intern(ship)?|student|hybrid|remote|onsite)\b")


def dup_key(company, role, location):
    """Same as sync.py's dup_key: same company start + core title + city = same posting."""
    comp = re.sub(r"[^a-z0-9]", "", str(company or "").lower())[:5]
    t = re.sub(r"[\(\[].*?[\)\]]", " ", str(role or "").lower())
    t = _TERM_WORDS.sub(" ", t)
    t = re.sub(r"[^a-z]", "", t)
    city = re.sub(r"[^a-z]", "", str(location or "").lower().split(",")[0].split(";")[0])
    return (comp, t, city)


def _is_workday(link):
    return "myworkdayjobs.com" in link or "zapply.jobs/l/d/workday" in link


def backfill(log=print, excel_is_open=lambda: False, batch_is_running=lambda: False,
             needs_cover_letter=lambda jd: "No", notify=lambda msg: None):
    if not QUEUE_PATH.exists() or excel_is_open() or batch_is_running():
        return 0
    try:
        state = json.loads(STATE_PATH.read_text())
    except Exception:
        state = {}
    wd_hosts = state.setdefault("wd_hosts", {})
    state.pop("tries", None)          # first version's retry bookkeeping; not used any more

    from openpyxl import load_workbook
    wb = load_workbook(QUEUE_PATH)
    ws = wb.worksheets[0]
    header = [c.value for c in ws[1]]
    while header and header[-1] is None:
        header.pop()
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

    last = 1
    for r in range(ws.max_row, 1, -1):
        if any(ws.cell(row=r, column=c).value not in (None, "") for c in col.values()):
            last = r
            break

    wd_retry = state.setdefault("wd_retry", {})
    retry_rows = []
    links, todo, to_close, to_dup, keys = [], [], [], [], set()
    recent = (datetime.now() - timedelta(days=RECENT_DAYS)).strftime("%Y-%m-%d")
    relabel = []
    for r in range(2, last + 1):
        link = str(cell(r, "Application_Link") or "").strip()
        status = str(cell(r, "Status") or "").strip()
        if link:
            links.append(link)
        k = dup_key(cell(r, "Company_Name"), cell(r, "Role_Title"), cell(r, "Location"))
        # Duplicates: sync.py now refuses them before they're added, so only the one-time Dec 4
        # cleanup ever used this. Off, so rows already in the sheet are never moved.
        if (DUP_CLEANUP and k[1] and k in keys and status in DUP_STATUSES
                and str(cell(r, "Found_At") or "") >= recent):
            to_dup.append(r)             # the same posting is already higher up in the sheet
            continue
        keys.add(k)
        if status == "Closed":
            to_close.append(r)            # marked by hand (or by the first version): move it
        elif link and status == "Needs JD" and str(cell(r, "Found_At") or "") >= recent:
            todo.append(r)
        elif status == "Check by hand" and str(cell(r, "Error_Detail") or "").startswith(WORKDAY_BUSY) \
                and not WORKDAY_MAX_RETRIES:
            relabel.append(r)            # from the version that retried; retries are off now
        elif (link and status == "Check by hand" and str(cell(r, "Error_Detail") or "").startswith(WORKDAY_BUSY)
              and wd_retry.get(link, 0) < WORKDAY_MAX_RETRIES):
            retry_rows.append(r)
    retry_rows.sort(key=lambda r: str(cell(r, "Found_At") or ""), reverse=True)
    for r in retry_rows[:WORKDAY_RETRIES_PER_SYNC]:
        link = str(cell(r, "Application_Link")).strip()
        wd_retry[link] = wd_retry.get(link, 0) + 1
        todo.append(r)

    for r in relabel:
        put(r, "Error_Detail", "Workday wouldn't give the description to a script; open the link")
    if not todo and not to_close and not to_dup and not relabel:
        return 0
    if not BACKUP_PATH.exists():
        BACKUP_PATH.parent.mkdir(exist_ok=True)
        shutil.copy2(QUEUE_PATH, BACKUP_PATH)

    stamp = datetime.now().strftime("%Y-%m-%d")
    filled = closed = low = nosp = relinked = by_hand = 0
    if todo:
        log(f"JD backfill: looking up {len(todo)} row(s) without a description…")
        wd_index = zapply.workday_index([l for l in links if "myworkdayjobs.com" in l])
        key, profile = _env_key(), (PROFILE_PATH.read_text().strip() if PROFILE_PATH.exists() else "")
        J.jina_budget(JINA_PER_RUN)
        jobs = [{"r": r, "link": str(cell(r, "Application_Link")).strip(),
                 "company": str(cell(r, "Company_Name") or ""), "role": str(cell(r, "Role_Title") or ""),
                 "location": str(cell(r, "Location") or ""), "is_us": str(cell(r, "Country") or "") != "Canada",
                 "wd_hosts": wd_hosts, "wd_index": wd_index} for r in todo]
        # Canadian first, then newest, so a cut-short first run spends its time where it matters.
        jobs.sort(key=lambda j: str(cell(j["r"], "Found_At") or ""), reverse=True)   # newest first
        jobs.sort(key=lambda j: j["is_us"])                                          # then Canada first (stable)
        start = time.time()
        results = []
        from concurrent.futures import ThreadPoolExecutor
        workday = [j for j in jobs if _is_workday(j["link"])]
        other = [j for j in jobs if not _is_workday(j["link"])]
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            futs = [pool.submit(_lookup, j) for j in other]
            # Workday rides in its own single thread, alongside the pool
            wd_thread_results = []

            def run_workday():
                for j in workday:
                    if time.time() - start > TIME_BUDGET_SEC:
                        break
                    wd_thread_results.append(_lookup(j))
            t = threading.Thread(target=run_workday)
            t.start()
            for f in futs:
                try:
                    results.append(f.result(timeout=max(1, TIME_BUDGET_SEC - (time.time() - start))))
                except Exception:
                    pass
            t.join(timeout=max(1, TIME_BUDGET_SEC + 60 - (time.time() - start)))
            results += list(wd_thread_results)

        # fit scores, 8 at a time
        oks = [res for res in results if res[3] == "ok" and len(res[2]) >= JD_MIN_CHARS]
        fits = {}
        if key and profile and oks:
            with ThreadPoolExecutor(max_workers=WORKERS) as pool:
                for res, fit in zip(oks, pool.map(lambda res: score_fit(key, profile, res[0]["company"], res[0]["role"],
                                                                         res[0]["location"], res[2][:EXCEL_CELL_LIMIT]), oks)):
                    fits[res[0]["r"]] = fit

        for row, real, text, st in results:
            r = row["r"]
            if real != row["link"] and real not in links:
                put(r, "Application_Link", real)
                links.append(real)
                relinked += 1
            wd_retry.pop(row["link"], None) if st in ("ok", "closed") else None
            if st == "ok" and len(text) >= JD_MIN_CHARS:
                jd = text[:EXCEL_CELL_LIMIT]
                put(r, "Job_Description", jd)
                put(r, "Cover_Letter", needs_cover_letter(jd))
                put(r, "Error_Detail", "")
                status = "New"
                fit, why = fits.get(r, (None, ""))
                if fit is not None:
                    put(r, "Fit", fit)
                    put(r, "Fit_Why", why)
                if row["is_us"] and VISA_BLOCK.search(jd):
                    status, nosp = "No sponsorship", nosp + 1
                    put(r, "Visa", "no sponsorship (JD) ❌")
                elif row["is_us"] and fit is not None and fit <= LOW_FIT_US:
                    status, low = "Low fit", low + 1
                put(r, "Status", status)
                filled += 1
            elif st == "closed":
                put(r, "Status", "Closed")
                put(r, "Error_Detail", f"Posting closed (checked {stamp})")
                to_close.append(r)
                closed += 1
            else:
                why = {"zapply": "Zapply link couldn't be traced to the employer's page",
                       }.get(st, "")
                if not why:
                    if _is_workday(real) and _wd["stopped"]:
                        if wd_retry.get(row["link"], 0) >= WORKDAY_MAX_RETRIES or not WORKDAY_MAX_RETRIES:
                            why = "Workday wouldn't give the description to a script; open the link"
                        else:
                            why = f"{WORKDAY_BUSY} (refusing automatic requests); retried next sync"
                    elif "linkedin.com" in real:
                        why = "LinkedIn page; descriptions aren't read from LinkedIn"
                    else:
                        why = "Site didn't give a description to a script"
                put(r, "Status", "Check by hand")
                put(r, "Error_Detail", f"{why} ({stamp})")
                by_hand += 1
        left = len(todo) - len(results)
        if left:
            log(f"JD backfill: ran out of time; {left} row(s) stay at Needs JD for the next sync")

    moved = len(set(to_close))
    if to_close or to_dup:
        _move_rows(wb, ws, header, {CLOSED_SHEET: sorted(set(to_close)), DUP_SHEET: sorted(set(to_dup))})

    fd, tmp = tempfile.mkstemp(suffix=".xlsx", dir=str(BASE_DIR))
    os.close(fd)
    try:
        wb.save(tmp)
        if excel_is_open() or batch_is_running():
            os.remove(tmp)
            log("JD backfill: sheet got opened mid-run, nothing written; will redo next sync")
            return 0
        os.replace(tmp, QUEUE_PATH)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    STATE_PATH.write_text(json.dumps(state))
    msg = (f"JD backfill: {filled} filled, {moved} closed moved to the {CLOSED_SHEET} tab, {by_hand} to check by hand"
           + (f", {len(to_dup)} duplicate(s) moved to the {DUP_SHEET} tab" if to_dup else "")
           + (f", {low} US low fit" if low else "") + (f", {nosp} US no sponsorship" if nosp else "")
           + (f", {relinked} Zapply link(s) fixed" if relinked else "")
           + (", Workday refused some" if _wd["stopped"] else ""))
    log(msg)
    if filled or moved or by_hand or to_dup:
        notify(msg)
    return filled


def _move_rows(wb, ws, header, by_sheet):
    """Copy rows to their tab ("Closed" / "Duplicates", created with the same header at the end of
    the workbook, so the main sheet stays first), then remove them from the main sheet bottom-up so
    the remaining rows keep their order and formatting. Nothing is deleted outright."""
    for name, rows in by_sheet.items():
        if not rows:
            continue
        if name in wb.sheetnames:
            cs = wb[name]
        else:
            cs = wb.create_sheet(name)
            for i, h in enumerate(header, 1):
                cs.cell(row=1, column=i, value=h)
        ccol = {c.value: i + 1 for i, c in enumerate(cs[1]) if c.value}
        for h in header:
            if h and h not in ccol:
                ccol[h] = len(ccol) + 1
                cs.cell(row=1, column=ccol[h], value=h)
        nxt = cs.max_row + 1
        for r in rows:
            for i, h in enumerate(header, 1):
                if h:
                    cs.cell(row=nxt, column=ccol[h], value=ws.cell(row=r, column=i).value)
            nxt += 1
    rows = sorted({r for rs in by_sheet.values() for r in rs})
    blocks, start, prev = [], None, None
    for r in rows:
        if start is None:
            start = prev = r
        elif r == prev + 1:
            prev = r
        else:
            blocks.append((start, prev))
            start = prev = r
    if start is not None:
        blocks.append((start, prev))
    for a, b in reversed(blocks):
        ws.delete_rows(a, b - a + 1)


if __name__ == "__main__":
    try:
        import sync as S
        backfill(S.log, S.excel_is_open, S.batch_is_running, S.needs_cover_letter, S.notify)
    except ImportError:
        backfill()
