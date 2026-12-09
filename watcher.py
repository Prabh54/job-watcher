"""
watcher.py — finds new SWE / data internship and co-op postings, pushes each one to your phone,
and saves them in data/new/ so sync.py on your Mac can add them to job_queue.xlsx.

Runs hourly on GitHub Actions (.github/workflows/watch.yml). Nothing here touches your laptop.

Sources
  LinkedIn  — Apify "curious_coder/linkedin-jobs-scraper" (no login, never touches your account).
              If Apify fails, JobSpy is used as a backup for that run.
              Searches: software / developer / data intern + co-op keywords in Canada, plus broad
              "co-op" / "intern" / "student" / "junior developer" searches in BC (Dec 8 2026;
              replaced the California and Texas searches).
  Repos     — speedyapply USA internships, Zapply Internships-2027, Simplify off-season,
              Zapply Canada-Internships-2027, negarprh Canadian-Tech-Internships-2027.
              Simplify Summer 2027 (Oct 28), and four Canadian lists (Dec 4 2026): whoshiringtech,
              Bobwillrule, frogg, michelleokolie.
  Indeed    — Indeed Canada via JobSpy (free). Canada only. Added Nov 18 2026.
  Job Bank  — jobbank.gc.ca, newest BC postings (free), incl. Canada Summer Jobs. Added Dec 8 2026.
  Career pages — the target companies in targets.py (core_companies.csv), polled straight from
              their own careers feeds (Greenhouse, Lever, Ashby, Workday, SuccessFactors, Amazon,
              Microsoft, Google, ...), plus CANADA_EMPLOYERS (Canadian postings only, no ⭐).
              Free public endpoints, no Apify. Workday requests go one at a time (it rate-limits).

Target companies: a job at any company in targets.py, from ANY source, gets a ⭐ in its push
title (after the 🇨🇦 for Canadian roles) and is always pushed, even a low-fit US role. A
company's first careers-page sweep sends one summary push for its open Canadian roles and saves
its US roles to data/target_backlog.csv, so adding a company never floods the phone.

Each run
  1. Pull every source.
  2. Keep intern / co-op roles in SWE, data, AI/ML located in Canada, the US or remote.
  3. Drop anything already seen (same link, or same company + role in the last 30 days).
  4. Fetch the job description where possible (jd_fetch.py: Greenhouse, Lever, Ashby, Workday,
     SmartRecruiters, Workable, Oracle Cloud, BambooHR, UKG, ADP, Dover, job-posting data, Jina
     Reader). Score fit; US roles at 6/10 or under go to data/us_low_fit.csv, not the sheet.
  5. Push each new job to your phone (ntfy) and write them to data/new/<timestamp>.json.
  6. Push an alert if a source is failing, and a daily summary at 9pm Vancouver time.

First run: everything currently open is saved to data/backlog.csv and marked as seen, so you
don't get hundreds of pushes. Only postings that appear after that are sent.

Secrets (GitHub repo → Settings → Secrets and variables → Actions):
  APIFY_TOKEN   your Apify API token
  NTFY_TOPIC    your ntfy topic name
"""

import csv
import hashlib
import html
import json
import math
import os
import re
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlparse, parse_qs, urlencode, urlunparse
from zoneinfo import ZoneInfo

import requests

import jd_fetch as JDF  # job-description readers, shared with the Mac backfill (jd_fetch.py)
import targets as T   # target-company list + careers-feed readers (targets.py)
import zapply         # rebuilds real posting links from Zapply's dead redirect links (zapply.py)

# =====================================================================================
# CONFIG
# =====================================================================================

TZ = ZoneInfo("America/Vancouver")

# --- LinkedIn ------------------------------------------------------------------------
# Title recall matters more than keyword economy here: 37% of the Canadian intern/co-op roles
# the repos surface have no "software" in the title at all ("Developer Intern, Front-End
# Platform", "Application Developer Co-op", "Data Science Co-op"). Each extra keyword is another
# search in every location, so LINKEDIN_MAX_ITEMS_PER_RUN below is the real cost guard.
LINKEDIN_KEYWORDS = [
    "software intern", "software co-op",
    "developer intern", "developer co-op",
    "backend intern", "full stack intern",
    "data intern",
]
LINKEDIN_LOCATIONS = [            # (name LinkedIn understands, LinkedIn geoId)
    ("Canada", "101174742"),
]
# Dec 8 2026: the California and Texas searches were dropped and their Apify budget moved to BC.
# US roles still arrive from the seven GitHub lists and the target companies' careers pages; BC
# is where the sheet was thinnest. BC postings often have titles the software keywords miss
# ("Co-op Student, IT Applications", "Junior Developer (Co-op)"), so the BC searches use broad
# words and the normal title filter decides what's relevant. geoId 102044150 = British Columbia
# (checked Dec 8 2026 through Apify: every result was in BC).
LINKEDIN_BC = ("British Columbia, Canada", "102044150")
LINKEDIN_BC_KEYWORDS = ["co-op", "intern", "student", "junior developer"]
# Added Nov 15 2026. Canadian postings say "co-op" far more than "intern", but only two of the
# main keywords used it. These run in Canada only, so they add 5 searches, not 15. Apify bills per
# result returned, not per search, and an hourly window is small, so the extra cost is modest.
LINKEDIN_CANADA_ONLY_KEYWORDS = [
    "data co-op", "full stack co-op", "backend co-op",
    "machine learning co-op", "machine learning intern",
]


def linkedin_searches():
    """Every (keyword, location, geoId) search, Canada first.

    The per-run billed cap (LINKEDIN_MAX_ITEMS_PER_RUN) cuts whatever comes last when a long
    window (the 7am catch-up) hits it, so Canada goes first and the US is what gets trimmed.
    """
    canada = [l for l in LINKEDIN_LOCATIONS if l[0] == "Canada"]
    others = [l for l in LINKEDIN_LOCATIONS if l[0] != "Canada"]
    out = [(kw, loc, geo) for loc, geo in canada for kw in LINKEDIN_KEYWORDS + LINKEDIN_CANADA_ONLY_KEYWORDS]
    out += [(kw, LINKEDIN_BC[0], LINKEDIN_BC[1]) for kw in LINKEDIN_BC_KEYWORDS]
    out += [(kw, loc, geo) for loc, geo in others for kw in LINKEDIN_KEYWORDS]
    return out
# Each run looks back over the time since the last successful LinkedIn check plus a 30-minute
# buffer (LinkedIn sometimes lists a job a few minutes after its "posted" time), never less than
# 90 minutes and never more than 24 hours. So a late or skipped run never leaves a gap.
LINKEDIN_MIN_LOOKBACK_MIN = 90
LINKEDIN_BUFFER_MIN = 30
# Two schedules start this script (cron-job.org at :05 and GitHub at :35 as a backup). LinkedIn
# is only queried if the last successful check was at least this long ago, so you never pay twice
# in one hour. The repos are free and get checked on every run.
LINKEDIN_MIN_INTERVAL_MIN = 45
LINKEDIN_LIMIT_PER_SEARCH = 30    # max jobs per search for a normal hourly run (~90 min window).
                                  # Longer windows (the 7am catch-up) scale this up, to at most 150.
# Hard ceiling on billed Apify results per run, across every keyword and location. With 7 keywords
# x 3 locations the uncapped 7am catch-up would ask for thousands; this keeps the worst run
# bounded no matter how the keyword list grows. Watch the "results billed" line in the 9pm summary.
LINKEDIN_MAX_ITEMS_PER_RUN = 450

# --- Indeed Canada ---------------------------------------------------------------------
# Added Nov 18 2026. Indeed is Canada's biggest job board after LinkedIn and is read through
# JobSpy's Indeed API (free, no account, no Apify cost). Canada only: the US already has far more
# volume than you can apply to. A Nov 18 probe from GitHub Actions found 12 relevant Canadian
# roles over 3 days, 4 of them on no other source (Mira AI x2, Qualcomm GPU Compiler, UNDP).
# Indeed matches the description too, so most results are noise; the normal title filter decides.
INDEED_TERMS = [
    "software co-op", "software intern", "developer co-op", "developer intern",
    "software engineering student", "data co-op", "machine learning intern",
    "full stack intern", "backend co-op",
]
# Dec 4 2026: BC-only searches with deliberately broad terms. BC postings often have titles the
# software keywords miss ("Co-op Student, IT Applications", "Junior Developer (Co-op)"); the normal
# title filter still decides what's relevant. Free (no Apify).
INDEED_BC_TERMS = ["co-op", "intern", "student developer", "junior developer co-op"]
INDEED_BC_LOCATION = "British Columbia"
INDEED_RESULTS_PER_TERM = 50      # per search per run; a normal hourly window returns far fewer
INDEED_FAIL_STREAK_ALERT = 4      # daytime runs in a row with Indeed failing before a push

# --- Job Bank (BC) ---------------------------------------------------------------------
# Added Dec 8 2026. The federal Job Bank (jobbank.gc.ca) is where small BC employers post, and
# every Canada Summer Jobs-funded job is posted there automatically (summer 2027 jobs can't start
# before Apr 19 2027, so expect most of them from spring). Free; its search pages answer GitHub's
# runners. Each search is one page of the 25 newest BC postings. Most Job Bank titles carry no
# "intern"/"co-op" word, so a posting Job Bank flags as a student job (or a Canada Summer Jobs
# one) gets "(student job)" added to its title, and the normal title filter then decides.
# Note on Canada Summer Jobs: open to ages 15-30, citizens / permanent residents / refugees only.
JOBBANK_TERMS = ["software", "developer", "programmer", "web", "data", "computer", "co-op", "student"]
JOBBANK_FAIL_STREAK_ALERT = 6

# --- Night pause ---------------------------------------------------------------------
# Nothing runs from 11pm to 6:59am Vancouver time: no LinkedIn calls (saves Apify credit) and no
# pushes. The 7am run looks back over the whole night on LinkedIn, and the repos keep everything
# they added overnight, so nothing posted at night is missed; you just hear about it at 7am.
QUIET_HOURS = {23, 0, 1, 2, 3, 4, 5, 6}

APIFY_ACTOR = "curious_coder~linkedin-jobs-scraper"
APIFY_RUN_TIMEOUT_SEC = 600

# --- Repos ---------------------------------------------------------------------------
REPOS = {
    "speedyapply USA": ("md", "https://raw.githubusercontent.com/speedyapply/2027-SWE-College-Jobs/main/README.md"),
    "Zapply 2027": ("md", "https://raw.githubusercontent.com/zapplyjobs/Internships-2027/main/README.md"),
    "Simplify off-season": ("html", "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/README-Off-Season.md"),
    "Zapply Canada": ("md", "https://raw.githubusercontent.com/zapplyjobs/Canada-Internships-2027/main/README.md"),
    "negarprh Canada": ("md", "https://raw.githubusercontent.com/negarprh/Canadian-Tech-Internships-2027/main/README.md"),
    # Added Oct 28 2026. Simplify's main list: ~470 relevant roles none of the five above carry
    # (RBC Developer Intern x9, SOTI, ...). Listed after the others so a role they share keeps
    # its original source.
    "Simplify Summer 2027": ("html", "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/README.md"),
    # Added Dec 4 2026 for more Canadian (and BC) roles. All Canada-only lists, updated daily or
    # more often, with direct employer links (Bobwillrule's go through go.vansh.nyc redirects,
    # which resolve_link() follows). whoshiringtech keeps closed rows marked 🚧 / 📦: skipped.
    # (mazentalsam/Canada-CS-Internships-New-Grad was considered and left out: it stopped updating
    # on Nov 7 2026 and its links all go through csjobs.ca, some behind its paid tier.)
    "whoshiringtech Canada": ("md", "https://raw.githubusercontent.com/whoshiringtech/Canada-Tech-Internships-2027/main/README.md"),
    "Bobwillrule Canada": ("md", "https://raw.githubusercontent.com/Bobwillrule/Canadian-Internship-List/main/README.md"),
    "frogg Canada": ("md", "https://raw.githubusercontent.com/seun-ipaye/frogg-canadian-internships/main/README.md"),
    "michelleokolie Canada": ("md", "https://raw.githubusercontent.com/michelleokolie/canada-tech-internships-summer-2027/main/README.md"),
    # Dec 4 2026 (evening): one more live Canada-only list (updated daily, direct links). hanzili's
    # canada_sde_intern_position was checked and left out: last updated Nov 9 2026.
    "HansonChen06 Canada": ("md", "https://raw.githubusercontent.com/HansonChen06/canada-tech-internships/main/README.md"),
}
# Canada-only lists whose Location column often names just the city ("Victoria", "Halifax").
# ", Canada" is added to those so the Canada test (and the 🇨🇦 push) sees them correctly.
CANADA_ONLY_REPOS = {"whoshiringtech Canada", "Bobwillrule Canada", "frogg Canada", "michelleokolie Canada",
                     "HansonChen06 Canada"}
VANSH_RESOLVE_PER_RUN = 250       # go.vansh.nyc short links resolved per run (cached in seen.json)
# Repos that were live before first-sweep protection existed. Any repo not in this set gets a
# first sweep the first time it loads (see run()), so adding a list never floods the phone.
ORIGINAL_REPOS = {"speedyapply USA", "Zapply 2027", "Simplify off-season", "Zapply Canada", "negarprh Canada"}

# --- Filters -------------------------------------------------------------------------
# stagiaire / stage: Quebec and Ottawa employers often title an English posting in French first
# ("Stagiaire - Développeur Full Stack-EN" at CAE, "Intern, Software Developer, Stagiaire en
# Développement Logiciel" at Autodesk Montreal). Added Nov 18 2026; the fit score still caps roles
# whose JD needs French.
# A bare "stage" only counts as the French word when it opens the title or a segment of it
# ("Stage hiver 2027 - ...", "... | Stage"), so "Early Stage Software Engineer" stays out.
INTERN_WORDS = (r"\b(intern|interns|internship|internships|co-?op|coop|student|placement|stagiaire)\b"
                r"|(?:^|\s[-–|/]\s*|[,(]\s*)stage\b")
# SWE first: software / full-stack / backend / frontend / mobile / cloud / devops, ML & AI
# engineering, data engineering and data science. Analyst, QA/test, IT support, research-only
# and architect/consultant titles are dropped.
ROLE_WORDS = (
    r"\b(software|developer|swe|sde|sysde|systems development engineer\w*|programmer|back[- ]?end|front[- ]?end|full[- ]?stack|web|"
    r"mobile|ios|android|cloud|devops|platform|site reliability|sre|infrastructure|"
    r"machine learning|ml|ai|artificial intelligence|computer science|"
    r"data engineer\w*|data science|data scientist|data platform|data infrastructure|"
    # Added Nov 15 2026 after tracing the Canadian repo listings: real SWE roles whose titles hit
    # none of the words above (KRAFTON UI Programming, Intel Compiler Engineer, Aptiv Linux
    # Engineer, Element Fleet Forward Deployed Engineer, NVIDIA Math Libraries, Citi ... -
    # Application Development).
    r"programming|compiler\w*|linux|forward deployed|gen ?ai|math libraries|application development|"
    # French titles (see INTERN_WORDS): développeur / développeuse / développement, logiciel(s), IA
    r"d[ée]velopp\w*|logiciels?|intelligence artificielle|apprentissage automatique|"
    # Dec 9 2026, from the Discord comparison: RBC "Data Team Co-op" (Vancouver), LodgeLink "Intern,
    # Integrations Engineer", Huawei "Co-op Researcher - LLMs Computer Vision", Qualcomm "Deep
    # Learning Research Internship" all hit no role word.
    r"data team|integrations? engineer\w*|deep learning|llms?|computer vision|nlp|embodied ai|physical ai)\b"
)
# Hard disqualifiers: these kill a title wherever they appear. Wrong level, wrong degree,
# wrong discipline, or a role I actively don't want (QA/test, IT support, PM).
EXCLUDE_WORDS = (
    # "Member of Technical Staff" is an ordinary engineer title at AI companies, not a staff level.
    r"\b(senior|sr\.?|(?<!technical )staff|principal|lead|manager|director|phd|ph\.d|doctoral|postdoc|mba|"
    r"master'?s|masters|graduate student|high school|new grad|new graduate|"
    r"hardware|firmware|embedded|asic|fpga|rtl|electrical|mechanical|civil|"
    r"chemical|nurs\w*|french|bilingual|doctorat|ma[iî]trise|"
    r"qa|quality assurance|test|tester|testing|sdet|"
    r"it support|help ?desk|technical support|desktop support|"
    r"product manag\w*|program manag\w*|project manag\w*)\b"
)
# Soft disqualifiers: these describe the WORK, so they only kill a title that has no real
# engineering anchor in it. They used to be hard, and they were throwing away genuine SWE roles
# whose team name happened to contain one, e.g.
#   Entrust "Software Development Intern - Citizen Remote Identity Verification"
#   CAE     "Software Engineering Intern - AI, Automation and Business Intelligence"
# A bare "Technical Analyst Intern" still gets dropped, because there is no anchor.
SOFT_EXCLUDE_WORDS = (
    r"\b(analyst|analyste|business intelligence|verification|information technology|"
    r"architect|consultant|consulting|solutions engineer|support engineer|"
    # Team / domain words, moved here from EXCLUDE_WORDS on Dec 4 2026. As hard drops they threw
    # away real SWE roles named after the team they sit in: "Software Engineer - Intern - Campus
    # Recruiting 2027" (Domino), "Manufacturing Software Engineer Intern" (Intuitive, Skydio),
    # "Web Marketing Intern - Front-end Developer" (TI). A plain "Marketing Intern" or
    # "Recruiting Coordinator Intern" still drops: no engineering anchor.
    r"manufacturing|supplier|sales|marketing|recruit\w*|human resources|accounting|legal|clinical)\b"
)
SWE_ANCHOR = (
    r"\b(software (engineer\w*|developer|development)|swe|sde|"
    r"full[- ]?stack (engineer\w*|developer)|back[- ]?end (engineer\w*|developer)|"
    r"front[- ]?end (engineer\w*|developer)|web developer|application developer|application development)\b"
)
# "research" drops a title unless it is clearly an engineering role ("Software Engineer Intern, Research Platform")
RESEARCH_OK = r"\b(software engineer\w*|software developer|developer|swe|sde)\b"
# Dec 9 2026: undergrad ML/AI research co-ops and internships in Canada are kept (Huawei Canada,
# Qualcomm Markham). PhD/master's titles still drop through EXCLUDE_WORDS.
ML_RESEARCH = r"\b(machine learning|ml|ai|deep learning|llms?|computer vision|nlp|embodied|physical ai|speech|reasoning|generative)\b"
# Dec 9 2026: QA / test-automation co-ops are kept in BC only (Motorola Vancouver, Stryker Burnaby,
# Delta Controls Surrey). They are real coding co-ops with less competition. Elsewhere they still drop.
BC_TEST_OK = (r"\b(test automation|automation test\w*|software test\w*|test engineer\w*|software qa|"
              r"qa (engineer|specialist|analyst|automation|developer)|software developer qa|sdet|"
              r"(software )?quality assurance)\b")
BC_TEST_HW = r"\b(hardware|firmware|electrical|mechanical|manufacturing|assembly|electronics|power systems)\b"
US_STATES = ("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV "
             "NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC").split()
CA_PROVINCES = "ON BC QC AB MB SK NS NB NL PE YT NT NU".split()
NA_CODES = r",\s*(" + "|".join(US_STATES + CA_PROVINCES) + r")\b"     # case-sensitive, after a comma
NA_WORDS = (
    r"\b(canada|united states|usa|u\.s\.?|us|"
    r"ontario|british columbia|quebec|alberta|manitoba|saskatchewan|nova scotia|"
    r"toronto|vancouver|montr[eé]al|ottawa|waterloo|kitchener|calgary|edmonton|burnaby|"
    r"mississauga|markham|halifax|winnipeg|victoria|"
    r"alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|"
    r"hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|"
    r"michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|"
    r"new mexico|new york|nyc|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|"
    r"rhode island|south carolina|south dakota|tennessee|texas|utah|vermont|virginia|washington|"
    r"west virginia|wisconsin|wyoming|seattle|san francisco|bay area|boston|chicago|austin|"
    r"atlanta|denver|redmond|santa clara|mountain view|sunnyvale|palo alto|menlo park|san jose|"
    r"los angeles|san diego|dallas|houston|bellevue|pittsburgh|philadelphia)\b"
)
NON_NA = (
    r"\b(uk|united kingdom|england|london|ireland|dublin|india|bangalore|bengaluru|hyderabad|pune|"
    r"germany|berlin|munich|france|paris|netherlands|amsterdam|spain|madrid|poland|warsaw|"
    r"singapore|japan|tokyo|china|shanghai|beijing|hong kong|taiwan|australia|sydney|melbourne,? australia|"
    r"israel|tel aviv|brazil|mexico|philippines|korea|seoul|switzerland|zurich|sweden|stockholm|"
    r"romania|portugal|lisbon|italy|milan|czech|prague|vietnam|indonesia|malaysia|uae|dubai|"
    r"egypt|nigeria|kenya|south africa|argentina|chile|colombia|costa rica|emea|apac|europe)\b"
)

# --- US work eligibility -------------------------------------------------------------
# You need sponsorship for the US, so US roles (not Canadian ones) are dropped when:
#   - the repo marks them: Simplify 🛂 (no sponsorship) / 🇺🇸 (US citizenship required), or
#   - the job description asks for US citizenship, a security clearance, ITAR "U.S. person"
#     status, or says it won't sponsor / needs work authorization without sponsorship.
# A US role with no description to check is kept and flagged "visa: check".
VISA_BLOCK_PATTERNS = [
    r"u\.?\s?s\.? citizen(ship)?\s+(is\s+|are\s+)?(required|only|mandatory)",
    r"(must|required to|need to|needs to) be (a |an )?(u\.?\s?s\.?|united states) citizen",
    r"(require[sd]?|requiring) (u\.?\s?s\.?|united states) citizenship",
    r"citizenship (is |are )?(required|mandatory)",
    r"(must|required to) be (a |an )?u\.?\s?s\.? person",
    r"\bitar\b",
    r"(security|secret|top secret|government|dod|ts/sci|public trust) clearance",
    r"(obtain|maintain|hold|possess|eligible (for|to obtain)) (an? |the )?(active |current )?(\w+ ){0,2}clearance",
    r"\bts/sci\b",
    r"(will not|won't|cannot|can't|can not|unable to|not able to|do not|does not|don't|doesn't|are not able to|is not able to) (offer |provide |support )?(visa |immigration |employment )?sponsor",
    r"(not|no longer) (be )?(eligible|available) for (visa |immigration )?sponsorship",
    r"\bno (visa |immigration )?sponsorship",
    r"sponsorship (is |will )?not (be )?(available|offered|provided|possible)",
    r"without (the )?(need for |requiring )?(current or future |future |current )?(visa |employer |immigration |company )?sponsorship",
    r"authorized to work in the (u\.?\s?s\.?|united states) (on a permanent basis|without)",
    r"(cpt|opt|f-?1|h-?1b|j-?1)[^.]{0,40}(not|ineligible|cannot|unable)",
]
# US defense / government contractors usually require US citizenship or clearance; dropped for
# US roles even when there's no description to check.
US_DEFENSE_COMPANIES = (
    r"\b(defen[cs]e|lockheed|northrop|raytheon|rtx|general dynamics|bae systems|l3harris|leidos|"
    r"saic|booz allen|mitre|anduril|huntington ingalls|textron|parsons|caci|peraton|"
    r"sierra nevada|draper|aerospace corporation|johns hopkins apl|sandia|lawrence livermore|"
    r"los alamos|oak ridge|national laborator\w*)\b"
)
VISA_BLOCK = re.compile("|".join(f"(?:{p})" for p in VISA_BLOCK_PATTERNS), re.I)
CANADA_LOC = (
    r"\b(canada|ontario|british columbia|quebec|qu[eé]bec|alberta|manitoba|saskatchewan|nova scotia|"
    r"new brunswick|newfoundland|toronto|vancouver|montr[eé]al|ottawa|waterloo|kitchener|calgary|"
    r"edmonton|burnaby|richmond hill|mississauga|markham|halifax|winnipeg|victoria, bc|saint john|"
    r"oakville|gatineau|regina|saskatoon|surrey, bc|guelph|london, on|hamilton, on|"
    r"qc)\b"     # "Qc, CA" (RTX / Pratt & Whitney Quebec rows) was being read as a US job
)
CANADA_CODES = r",\s*(ON|BC|QC|AB|MB|SK|NS|NB|NL|PE|YT|NT|NU)\b"
# Spelled-out Canadian places, mapped to a province, for the duplicate key below (many repo rows
# write "Toronto" or "Vancouver" with no province code at all).
CANADA_CITY_PROV = [
    (r"\b(british columbia|vancouver|burnaby|richmond, bc|surrey, bc|victoria, bc|kelowna|kamloops)\b", "BC"),
    (r"\b(ontario|toronto|ottawa|waterloo|kitchener|mississauga|markham|brampton|oakville|"
     r"richmond hill|guelph|hamilton, on|london, on|windsor, on|kingston, on)\b", "ON"),
    (r"\b(qu[eé]bec|montr[eé]al|gatineau|laval|sherbrooke|qc)\b", "QC"),
    (r"\b(alberta|calgary|edmonton)\b", "AB"),
    (r"\b(manitoba|winnipeg)\b", "MB"),
    (r"\b(saskatchewan|saskatoon|regina)\b", "SK"),
    (r"\b(nova scotia|halifax|dartmouth)\b", "NS"),
    (r"\b(new brunswick|fredericton|moncton|saint john)\b", "NB"),
    (r"\b(newfoundland|st\. john'?s)\b", "NL"),
]

KEY_MEMORY_DAYS = 30              # same company + role is treated as a duplicate for 30 days
# Links are remembered far longer than company+role keys, because a link is an exact match and
# re-pushing the same posting is pure noise. Without any cutoff seen.json grew forever (every run
# rewrites and commits the whole file), so links age out after 6 months. A posting still open
# after that re-notifies once, which is harmless.
LINK_MEMORY_DAYS = 180
NEW_FILE_KEEP_DAYS = 21           # data/new files older than this are deleted (sync has had them)
MAX_INDIVIDUAL_PUSHES = 25        # more new jobs than this in one run → the rest in one summary push
# Phone noise control. Every job still lands in data/new and in job_queue.xlsx; this only decides
# what is worth interrupting me for. Canadian roles always get their own push. A US role has to
# earn one with a fit score of at least this, because I need sponsorship there and a weak US
# posting is not worth a notification. Everything else goes into one digest push per run.
PUSH_FIT_FLOOR_US = 7
# US roles scoring this or lower never reach the sheet (Dec 4 2026: keep US 7+ only). They are
# saved to data/us_low_fit.csv instead, so nothing is thrown away. Canadian roles, target-company
# roles and unscored roles (no description to judge) are never cut by this.
US_FIT_CUTOFF = 6
US_LOW_FIT_FILE_NAME = "us_low_fit.csv"
# Dec 8 2026: a US internship usually needs a J-1 sponsor for a Canadian student, which large US
# companies and companies with a Canadian office arrange routinely and small US-only companies
# mostly don't. So a US role reaches the sheet only if the company is a target, the visa column
# says it sponsors, or the company has posted a Canadian role in the last ~4 months (seen.json /
# sent.json / this run's listings). The rest go to data/us_no_canada.csv, never deleted.
US_NO_CANADA_FILE_NAME = "us_no_canada.csv"
# Large US employers that hire Canadian interns routinely (they have J-1 / visa processes), kept
# even with no Canadian posting on file. Matched on the company's first word(s).
BIG_US_EMPLOYERS = [
    "Meta", "Google", "Alphabet", "Apple", "Amazon", "Microsoft", "Netflix", "NVIDIA", "Tesla", "SpaceX",
    "Palantir", "Airbnb", "Uber", "Lyft", "Stripe", "Databricks", "Snowflake", "Salesforce", "Oracle",
    "Adobe", "Intel", "AMD", "Qualcomm", "IBM", "Cisco", "Dell", "HP", "Hewlett Packard", "Intuit", "PayPal",
    "Visa", "Mastercard", "Capital One", "JPMorgan", "JPMorganChase", "Goldman Sachs", "Morgan Stanley",
    "Citadel", "Jane Street", "Two Sigma", "Hudson River Trading", "Jump Trading", "DE Shaw", "D E Shaw",
    "Bloomberg", "Coinbase", "Robinhood", "Affirm", "Plaid", "Ramp", "Brex", "Figma", "Notion", "Datadog",
    "MongoDB", "Cloudflare", "Twilio", "Okta", "ServiceNow", "Workday", "Atlassian", "Pinterest", "Snap",
    "Reddit", "Roblox", "Discord", "Dropbox", "DoorDash", "Instacart", "Zillow", "Expedia", "eBay", "Yelp",
    "LinkedIn", "GitHub", "Twitch", "Electronic Arts", "Blizzard", "Activision", "Epic Games", "Riot Games",
    "ByteDance", "TikTok", "Applied Materials", "Cadence", "Synopsys", "Arm", "Micron", "Broadcom", "VMware",
    "Splunk", "Palo Alto Networks", "CrowdStrike", "Zscaler", "Anthropic", "OpenAI", "Scale AI", "Rippling",
    "Gusto", "Chime", "SoFi", "Duolingo", "Square", "Cash App", "Toast", "HubSpot", "Wayfair", "Rivian",
    "Lucid Motors", "Waymo", "Zoox", "Aurora Innovation", "Nuro", "Anduril", "Neuralink", "Skydio",
    "Smartsheet", "Strava", "CarGurus", "Oscar Health", "Match Group", "Tinder", "GoFundMe", "Teradata",
    "Samsung", "Sony", "Nintendo", "Siemens", "Bosch", "Honeywell", "General Motors", "Ford",
]
_CO_NOISE = {"inc", "llc", "ltd", "limited", "corp", "corporation", "co", "company", "technologies",
             "technology", "group", "holdings", "canada", "usa", "us", "america", "north", "the",
             "services", "solutions", "plc", "lp", "ulc", "international", "global"}
JINA_PER_RUN = 15                 # Jina Reader fallback calls per run (free tier: 20/minute)
JD_MIN_CHARS = 200

# --- Fit score (Haiku) ---------------------------------------------------------------
# Each new job with a real description is scored 1-10 against your profile, so you can sort the
# sheet and work the best ones first. Costs about $0.0002 per job (a fiftieth of a cent).
# Needs two repo secrets: ANTHROPIC_API_KEY, and CANDIDATE_PROFILE (your resume summary — it lives
# in a secret, NOT in this file, because this repo is public). Missing either one just skips scoring.
FIT_MODEL = "claude-haiku-5-5"
FIT_MIN_JD_CHARS = 400            # too short to judge → no score rather than a bad one
FIT_MAX_JD_CHARS = 9000           # trim very long JDs; the signal is near the top
FIT_MAX_TOKENS = 64               # the reply is one short line
FIT_MAX_TOKENS_WITH_THINKING = 600  # only used if the API refuses to disable thinking
FIT_WORKERS = 4                   # scored in parallel so a big run stays fast
FIT_TIMEOUT = 45
EXCEL_CELL_LIMIT = 32000

# Alerts
LINKEDIN_ZERO_STREAK_ALERT = 3    # daytime runs in a row with 0 LinkedIn results
REPO_FAIL_STREAK_ALERT = 3
TARGET_FAIL_STREAK_ALERT = 6      # one company's careers feed failing this many daytime runs in a row
TARGET_WORKERS = 8                # careers feeds polled in parallel
WORKDAY_RETRY_HOURS = 6           # after Workday refuses us (HTTP 429), leave it alone this long
WORKDAY_ALERT_EVERY_HOURS = 48    # one low-priority reminder while Workday stays blocked
TARGET_STAR = "⭐"                # shown in the push title for jobs at a target company
# Dec 8 2026: Canadian roles open since before Oct 7 that never reached the sheet (see run()).
RESCUE_1208 = [
    "campus-globalcareers-atlassian.icims.com/jobs/26275",   # Atlassian SWE Intern, Burnaby/Vancouver/Richmond
    "responsiveads-inc/j/493EAC12D6",                        # ResponsiveAds Full-Stack Intern, Vancouver
    "doordashcanada/jobs/8170944",                           # DoorDash SWE Intern, Toronto
    "zip/2bc7327b",                                          # Zip SWE Intern, Toronto
    "grassvalley.applytojob.com/apply/r0V942NWEh",           # Grass Valley Software Development Intern, Montreal
    "eightfold.ai/careers/job/446721109229",                 # Qualcomm Sensors Subsystem Intern, Markham
    "khanacademy/jobs/8250259",                              # Khan Academy SWE Intern, remote US + Canada
    "realmalliance/a8a2f78e",                                # Realm SWE Intern, remote Canada
    "Intern--AI-Machine-Learning-Developer_Req195010",       # Home Depot Canada AI/ML Developer Intern, Toronto
]
BC_MARK = "🏔️"                    # Dec 8 2026: BC jobs get a mountain instead of the 🇨🇦, so they stand out
TARGET_BACKLOG_FILE_NAME = "target_backlog.csv"   # US roles found on a company's first sweep
REPO_BACKLOG_FILE_NAME = "repo_backlog.csv"       # US roles found on a newly added repo's first load
DAYTIME_HOURS = range(7, 23)
HEARTBEAT_HOUR = 21               # daily summary at/after 9pm Vancouver
# Dec 8 2026: one morning push with the best roles of the last 48 hours, so the phone isn't the
# place to triage US roles one by one. Canada/BC first, then target companies, then US fit 8+.
SHORTLIST_HOUR = 8
SHORTLIST_SIZE = 10
SHORTLIST_WINDOW_HOURS = 48
# Dec 8 2026: weekly self-check. Every open Canadian intern/co-op role the sources list must have
# been sent to the sheet at some point (data/sent.json). One that was marked seen but never sent
# (how the Oct 7 backlog hid 9 roles for two months) is sent now, with one push.
AUDIT_WEEKDAY = 6                 # Sunday
AUDIT_HOUR = 9
SENT_LINK_DAYS = 180
SENT_KEY_DAYS = 120
GAP_ALERT_HOURS = 3               # (kept for reference; the gap check now counts missed runs)
GAP_MISSED_RUNS = 2               # alert when 2+ daytime hourly runs were skipped

# =====================================================================================

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
NEW_DIR = DATA / "new"
SEEN_FILE = DATA / "seen.json"
SENT_FILE = DATA / "sent.json"     # every job ever written to data/new (Dec 8 2026; for the weekly check)
HEALTH_FILE = DATA / "health.json"
BACKLOG_FILE = DATA / "backlog.csv"
TARGET_BACKLOG_FILE = DATA / TARGET_BACKLOG_FILE_NAME
REPO_BACKLOG_FILE = DATA / REPO_BACKLOG_FILE_NAME
US_LOW_FIT_FILE = DATA / US_LOW_FIT_FILE_NAME
US_NO_CANADA_FILE = DATA / US_NO_CANADA_FILE_NAME

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
CANDIDATE_PROFILE = os.environ.get("CANDIDATE_PROFILE", "").strip()
APIFY_TOKEN = os.environ.get("APIFY_TOKEN", "").strip()
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
DRY_RUN = os.environ.get("DRY_RUN") == "1"          # local testing: no pushes

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"
HTTP = requests.Session()
HTTP.headers.update({"User-Agent": UA})
TIMEOUT = 25

NOW = datetime.now(timezone.utc)
LOCAL = NOW.astimezone(TZ)


# ----------------------------------------------------------------------------- helpers

def log(msg):
    print(f"[{datetime.now(TZ):%H:%M:%S}] {msg}", flush=True)


def norm(text):
    text = html.unescape(str(text or "")).lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def loc_bucket(location):
    """The location half of the duplicate key.

    Canada is split by province: a Toronto posting and a Vancouver posting of the same role at
    the same company are two separate jobs and I want both. The whole US collapses into one
    bucket, because the same US req listed in four cities is noise, and US roles are the lower
    priority anyway. Province-level (not city-level) keeps the repos' many spellings of one job
    together: "Oakville, ON / Waterloo, ON" and "Toronto, ON, Canada; Oakville, ON, Canada" both
    land on ca-on instead of becoming two pushes.
    """
    loc = location or ""
    low = loc.lower()
    provs = sorted(set(re.findall(CANADA_CODES, loc)))
    if provs:
        return "ca-" + "-".join(p.lower() for p in provs)
    # "New Brunswick - NJ - US" is not Canada; an explicit US marker with no Canada marker wins
    # before the spelled-out city/province names are consulted.
    if re.search(r"\b(us|usa|u\.s\.a?\.?|united states)\b", low) and not re.search(r"\bcanada\b", low):
        return "us"
    found = sorted({code for pat, code in CANADA_CITY_PROV if re.search(pat, low)})
    if found:
        return "ca-" + "-".join(c.lower() for c in found)
    if in_canada(loc):
        return "ca"
    if re.search(NA_WORDS, low) or re.search(NA_CODES, loc):
        return "us"
    return "other"


def job_key(company, role, location=""):
    return f"{norm(company)}|{norm(role)}|{loc_bucket(location)}"


def legacy_job_key(company, role):
    """The pre-location key format, still sitting in seen.json. See the note in run()."""
    return f"{norm(company)}|{norm(role)}"


def co_tokens(company):
    """A company's name without Inc / LLC / Canada / Technologies etc. (canonical name for targets)."""
    t = T.canonical(company)
    return [w for w in norm(t["name"] if t else company).split() if w not in _CO_NOISE]


def canada_presence(keys_sets, jobs):
    """Name ids of every company with a Canadian posting: from duplicate keys (company|role|ca-..)
    and from this run's listings."""
    ids = set()

    def add(company):
        toks = co_tokens(company)
        if toks:
            ids.add(" ".join(toks[:2]))
            if len(toks) == 1:
                ids.add(toks[0])
    for keys in keys_sets:
        for k in keys:
            parts = k.split("|")
            if len(parts) == 3 and parts[2].startswith("ca"):
                add(parts[0])
    for j in jobs:
        if j.get("company") and in_canada(j.get("location", "")):
            add(j["company"])
    for name in BIG_US_EMPLOYERS:
        add(name)
    return ids


def has_canada_presence(company, ids):
    toks = co_tokens(company)
    return bool(toks) and (" ".join(toks[:2]) in ids or toks[0] in ids)


def job_keys(company, role, location=""):
    """Every duplicate key for a job. For a target company this includes the key under its
    canonical name too, so a repo's "TD" row and the TD careers page's "TD Bank" row (same role,
    same province) count as one job."""
    keys = {job_key(company, role, location)}
    t = T.canonical(company)
    if t:
        keys.add(job_key(t["name"], role, location))
    return keys


def job_id(link):
    return hashlib.sha1(link.encode()).hexdigest()[:10]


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


def strip_cell(cell):
    cell = re.sub(r"(?i)<br\s*/?>", "; ", cell)
    cell = re.sub(r"(?is)<summary>.*?</summary>", " ", cell)
    cell = re.sub(r"<[^>]+>", " ", cell)
    cell = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", cell)
    cell = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cell)
    cell = cell.replace("**", "").replace("__", "")
    cell = re.sub(r"\\([()\[\]_*|#])", r"\1", cell)     # markdown escapes: "\(Summer 2027\)"
    return " ".join(html.unescape(cell).split()).strip(" ;")


def links_in(cell):
    urls = re.findall(r'href="(https?://[^"]+)"', cell)
    urls += re.findall(r"\]\((https?://[^)\s]+)\)", cell)
    urls += re.findall(r"https?://[^\s)\"'<>\]]+", cell)
    out = []
    for u in urls:
        u = html.unescape(u)
        if re.search(r"img\.shields\.io|imgur\.com|/images?/|\.(png|svg|gif|jpe?g)(\?|$)", u, re.I):
            continue
        if u not in out:
            out.append(u)
    return out


def clean_link(url):
    """Drop tracking parameters so the same job always has the same link."""
    if not url:
        return ""
    url = url.strip()
    m = re.search(r"linkedin\.com/jobs/view/(?:[^/?]*-)?(\d{6,})", url)
    if m:
        return f"https://www.linkedin.com/jobs/view/{m.group(1)}/"
    p = urlparse(url)
    if "zapply.jobs" in p.netloc:
        # Redirect link, resolved to the real posting later. The path identifies the job; the
        # ?s= tag only says which Zapply list it came from (gh-internships-2027 vs
        # gh-canada-internships-2027), so keeping it made one job look like two.
        return urlunparse(p._replace(query="", fragment=""))
    if "go.vansh.nyc" in p.netloc:
        return url
    path = p.path
    if "ashbyhq.com" in p.netloc:
        path = re.sub(r"/application/?$", "", path)  # same posting as the bare job page
    if "myworkdayjobs.com" in p.netloc:
        path = re.sub(r"^/[a-z]{2}-[A-Z]{2}/", "/", path)  # /en-US/Site/job/... == /Site/job/...
    q = [(k, v) for k, vs in parse_qs(p.query).items() for v in vs
         if not re.match(r"(utm_|ref$|source$|src$|s$|gh_src$|lever-source|embed$)", k, re.I)]
    return urlunparse(p._replace(path=path, query=urlencode(q), fragment=""))


def is_relevant(role, location):
    r = role.lower()
    if not re.search(INTERN_WORDS, r):
        return False
    if re.search(BC_TEST_OK, r) and not re.search(BC_TEST_HW, r) and in_bc(location):
        # QA/test role in BC: judge the rest of the title with the test words taken out
        rest = re.sub(r"\b(qa|test\w*|tester|sdet|quality assurance)\b", " ", r)
        return not re.search(EXCLUDE_WORDS, rest)
    if not re.search(ROLE_WORDS, r) or re.search(EXCLUDE_WORDS, r):
        return False
    if re.search(SOFT_EXCLUDE_WORDS, r) and not re.search(SWE_ANCHOR, r):
        return False
    if re.search(r"\b(research|recherche|chercheu\w*)", r) and not re.search(RESEARCH_OK, r):
        if not (re.search(ML_RESEARCH, r) and in_canada(location)):
            return False
    # The chosen repos are US/Canada lists and LinkedIn is searched by region, so a location is
    # kept unless it clearly names somewhere outside North America with no US/Canada mention.
    # (Repo locations are often shorthand like "SF", "MN" or "AZ-TUCSON", so requiring a known
    # US/Canada word would wrongly drop real roles.)
    low = (location or "").lower().replace("_", " ")
    if re.search(NON_NA, low) and not (re.search(NA_WORDS, low) or re.search(NA_CODES, location or "")):
        return False  # "Remote in UK" drops; "London, UK; Remote in USA" keeps
    return True


BC_LOC = re.compile(
    r"\b(british columbia|vancouver|burnaby|richmond|surrey|victoria|kelowna|coquitlam|new westminster|"
    r"port moody|port coquitlam|langley|abbotsford|chilliwack|delta|squamish|whistler|nanaimo|kamloops|"
    r"prince george|north vancouver|west vancouver|maple ridge|white rock|saanich|esquimalt|courtenay|"
    r"penticton|vernon|cranbrook|nelson|campbell river|lower mainland|metro vancouver|fraser valley)\b"
    r"|,\s*bc\b|\(bc\)", re.I)


def in_bc(location):
    """Dec 8 2026. A Canadian location in British Columbia ("Richmond, VA" and "Surrey, UK" stay out
    because the location must pass in_canada() too, and "Remote, Canada" is not BC)."""
    loc = location or ""
    return in_canada(loc) and bool(BC_LOC.search(loc))


def place_mark(location):
    """🏔️ for BC, 🇨🇦 for the rest of Canada, nothing for the US."""
    return f"{BC_MARK} " if in_bc(location) else ("🇨🇦 " if in_canada(location) else "")


US_VANCOUVER = re.compile(r"\bvancouver\s*,?\s*(wa|washington)\b", re.I)
PAREN_PROV = re.compile(r"\((ON|BC|QC|AB|MB|SK|NS|NB|NL|PE|YT|NT|NU)\)")


def in_canada(location):
    # Dec 8 2026: "Vancouver, WA" is in the US (it was matching "vancouver"), and Job Bank style
    # "Kelowna (BC)" now counts like "Kelowna, BC".
    loc = US_VANCOUVER.sub(" ", location or "")
    return bool(re.search(CANADA_LOC, loc.lower()) or re.search(CANADA_CODES, loc) or PAREN_PROV.search(loc))


def careers_location_ok(location):
    """Stricter location check for jobs read straight off a company's careers site.

    Repo and LinkedIn rows are already US/Canada lists, so is_relevant() keeps any location it
    can't place. A careers site lists the whole world (Gurugram, Krakow, Penang), so here the
    location must name Canada or the US, or be too vague to judge ("3 Locations", "Remote").
    """
    loc = location or ""
    low = loc.lower()
    if in_canada(loc) or re.search(NA_WORDS, low) or re.search(NA_CODES, loc) or re.search(r"\bCAN\b|\bUSA?\b", loc):
        return True
    if re.search(NON_NA, low):
        return False
    vague = re.sub(r"\b(\d+|multiple|several|various|locations?|remote|hybrid|anywhere|flexible)\b|[^a-z]", "", low)
    return vague == ""


def visa_label(job):
    """'' for Canadian roles; for US roles a short note shown in the push and in Excel."""
    if in_canada(job["location"]):
        return ""
    if job.get("visa") == "sponsors":
        return "sponsors ✅"
    if len(job.get("jd") or "") >= JD_MIN_CHARS:
        return "no restriction found"
    return "check sponsorship"


def us_role_blocked(job):
    """True when a US role clearly isn't open to someone who needs sponsorship."""
    if in_canada(job["location"]):
        return False
    if job.get("visa") == "no":
        return True
    if re.search(US_DEFENSE_COMPANIES, (job.get("company") or "").lower()):
        return True
    return bool(VISA_BLOCK.search(job.get("jd") or ""))


def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False))


# ----------------------------------------------------------------------------- push (ntfy)

def push(title, message, click=None, priority=3, tags=None):
    if DRY_RUN or not NTFY_TOPIC:
        log(f"  [push] {title} | {message.splitlines()[0] if message else ''}")
        return
    body = {"topic": NTFY_TOPIC, "title": title[:250], "message": message[:3500], "priority": priority}
    if tags:
        body["tags"] = tags
    if click:
        body["click"] = click
        body["actions"] = [{"action": "view", "label": "Open posting", "url": click}]
    for attempt in range(3):
        try:
            r = requests.post("https://ntfy.sh/", json=body, timeout=15)
            if r.status_code == 429:
                time.sleep(6)
                continue
            r.raise_for_status()
            return
        except Exception as e:
            log(f"  push failed ({e}); retrying")
            time.sleep(3)


def alert(health, key, title, message, every_hours):
    """Push an alert, but at most once per `every_hours` for the same problem."""
    last = health.setdefault("alerts", {}).get(key)
    if last and NOW - datetime.fromisoformat(last) < timedelta(hours=every_hours):
        log(f"  (alert '{key}' suppressed, sent recently)")
        return
    push(title, message, priority=4, tags=["warning"])
    health["alerts"][key] = NOW.isoformat()
    health.setdefault("today", {}).setdefault("problems", []).append(title)


# ----------------------------------------------------------------------------- LinkedIn

def linkedin_urls(lookback_sec):
    urls = []
    for kw, loc, geo in linkedin_searches():
        urls.append(
            "https://www.linkedin.com/jobs/search/?"
            f"keywords={quote(kw)}&location={quote(loc)}&geoId={geo}"
            f"&f_TPR=r{int(lookback_sec)}&sortBy=DD"
        )
    return urls


def linkedin_limits(lookback_sec):
    """Per-search limit and per-run billed cap, scaled to the length of the look-back window."""
    per_search = min(150, max(LINKEDIN_LIMIT_PER_SEARCH,
                              math.ceil(LINKEDIN_LIMIT_PER_SEARCH * lookback_sec / 5400)))
    total = per_search * len(linkedin_searches())
    return per_search, min(LINKEDIN_MAX_ITEMS_PER_RUN, total)


def from_apify(lookback_sec):
    if not APIFY_TOKEN:
        raise RuntimeError("APIFY_TOKEN secret is not set")
    api = "https://api.apify.com/v2"
    auth = {"Authorization": f"Bearer {APIFY_TOKEN}"}
    run_input = {
        "urls": linkedin_urls(lookback_sec),
        "scrapeCompany": False,
        "limitPerSource": linkedin_limits(lookback_sec)[0],
        "autoConvertToAiSearch": True,
    }
    r = requests.post(f"{api}/acts/{APIFY_ACTOR}/runs", headers=auth, json=run_input,
                      params={"maxItems": linkedin_limits(lookback_sec)[1]}, timeout=60)
    if r.status_code >= 400:
        raise RuntimeError(f"Apify start failed: HTTP {r.status_code} {r.text[:300]}")
    run = r.json()["data"]
    run_id, dataset = run["id"], run["defaultDatasetId"]
    deadline = time.time() + APIFY_RUN_TIMEOUT_SEC
    status = run.get("status")
    while status not in ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"):
        if time.time() > deadline:
            raise RuntimeError(f"Apify run {run_id} still {status} after {APIFY_RUN_TIMEOUT_SEC}s")
        time.sleep(10)
        status = requests.get(f"{api}/actor-runs/{run_id}", headers=auth, timeout=30).json()["data"]["status"]
    if status != "SUCCEEDED":
        raise RuntimeError(f"Apify run {run_id} ended {status}")
    items = requests.get(f"{api}/datasets/{dataset}/items", headers=auth,
                         params={"clean": "true", "format": "json"}, timeout=60).json()
    jobs = []
    for it in items:
        link = it.get("link") or it.get("jobUrl") or it.get("url") or ""
        jd = it.get("descriptionText") or html_to_text(it.get("descriptionHtml") or it.get("description") or "")
        jobs.append({
            "company": it.get("companyName") or it.get("company") or "",
            "role": it.get("title") or "",
            "location": it.get("location") or "",
            "link": link,
            "source": "LinkedIn",
            "jd": jd,
            "posted": it.get("postedAt") or "",
        })
    return jobs


def from_jobspy(lookback_sec):
    from jobspy import scrape_jobs
    jobs, errors = [], 0
    hours = max(2, math.ceil(lookback_sec / 3600))
    searches = linkedin_searches()
    for kw, loc, _ in searches:
        try:
            df = scrape_jobs(site_name=["linkedin"], search_term=kw, location=loc,
                             results_wanted=LINKEDIN_LIMIT_PER_SEARCH, hours_old=hours,
                             linkedin_fetch_description=True, description_format="markdown", verbose=0)
        except Exception as e:
            errors += 1
            log(f"  JobSpy '{kw}' / {loc} failed: {e}")
            continue
        for _, row in df.iterrows():
            d = str(row.get("description") or "")
            jobs.append({
                "company": str(row.get("company") or ""),
                "role": str(row.get("title") or ""),
                "location": str(row.get("location") or loc),
                "link": str(row.get("job_url") or ""),
                "source": "LinkedIn",
                "jd": "" if d == "nan" else d,
                "posted": str(row.get("date_posted") or ""),
            })
        time.sleep(2)
    # JobSpy logs LinkedIn blocks instead of raising, so an empty result across all six searches
    # is treated as a failure rather than "no new jobs".
    if errors == len(searches) or not jobs:
        raise RuntimeError("JobSpy got nothing from LinkedIn (likely blocked)")
    return jobs


def from_indeed(lookback_sec):
    """Indeed Canada via JobSpy. Returns Canadian postings from the look-back window."""
    from jobspy import scrape_jobs
    jobs, errors, links = [], [], set()
    hours = max(2, math.ceil(lookback_sec / 3600))
    searches = [(t, "Canada") for t in INDEED_TERMS] + [(t, INDEED_BC_LOCATION) for t in INDEED_BC_TERMS]
    for term, where in searches:
        try:
            df = scrape_jobs(site_name=["indeed"], search_term=term, location=where,
                             country_indeed="Canada", results_wanted=INDEED_RESULTS_PER_TERM,
                             hours_old=hours, description_format="markdown", verbose=0)
        except Exception as e:
            errors.append(f"{term}: {e}")
            continue
        for _, row in df.iterrows():
            def val(k):
                v = row.get(k)
                return "" if v is None or str(v) == "nan" else str(v)
            loc = val("location")
            link = val("job_url_direct") or val("job_url")
            if not in_canada(loc) or link in links:
                continue      # the same posting comes back under several search terms
            links.add(link)
            # job_url_direct is the employer's own posting (Workday, Greenhouse, ...) when Indeed
            # has it; fall back to the Indeed page.
            jobs.append({"company": val("company"), "role": val("title"), "location": loc,
                         "link": link, "source": "Indeed",
                         "jd": val("description"), "posted": val("date_posted")})
        time.sleep(2)
    # JobSpy logs a block (403/429) instead of raising, so nothing at all across every search
    # counts as a failure, not as a quiet hour.
    if len(errors) == len(searches):
        raise RuntimeError(errors[0][:250])
    return jobs


def from_jobbank():
    """The newest BC postings on Job Bank for each term in JOBBANK_TERMS."""
    jobs, errors, links = [], [], set()
    for term in JOBBANK_TERMS:
        # fprov=BC is the real province filter (locationstring= barely filters; checked Dec 8 2026)
        url = f"https://www.jobbank.gc.ca/jobsearch/jobsearch?searchstring={quote(term)}&fprov=BC&sort=D"
        try:
            r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "en-CA,en;q=0.9"}, timeout=30)
            r.raise_for_status()
        except Exception as e:
            errors.append(f"{term}: {e}")
            continue
        for block in re.findall(r'(?s)<article[^>]*id="article-\d+".*?</article>', r.text):
            m = re.search(r'href="(/jobsearch/jobposting(?:csj)?/\d+)', block)
            title = re.search(r'(?s)<span class="noctitle">(.*?)</span>', block)
            if not m or not title:
                continue
            link = "https://www.jobbank.gc.ca" + m.group(1)
            if link in links:
                continue
            links.add(link)
            loc = re.search(r'(?s)<li class="location">.*?</span>\s*<span class="wb-inv">Location</span>(.*?)</li>', block)
            loc = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", loc.group(1))).split()) if loc else ""
            loc = re.sub(r"\s*\((BC|ON|AB|QC|MB|SK|NS|NB|NL|PE|YT|NT|NU)\)", r", \1", loc)   # "Burnaby (BC)" -> "Burnaby, BC"
            if not loc.endswith(", BC"):
                continue          # the location search also returns a few postings elsewhere
            biz = re.search(r'(?s)<li class="business">(.*?)</li>', block)
            role = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", title.group(1))).split())
            csj = "jobpostingcsj" in m.group(1)
            student = csj or "jobstudentflag" in block
            if student and not re.search(INTERN_WORDS, role.lower()):
                role += " (Canada Summer Jobs, student job)" if csj else " (student job)"
            jobs.append({"company": " ".join(html.unescape(re.sub(r"<[^>]+>", " ", biz.group(1))).split()) if biz else "",
                         "role": role, "location": loc, "link": link, "source": "Job Bank", "jd": "",
                         "posted": ""})
        time.sleep(1)
    if len(errors) == len(JOBBANK_TERMS):
        raise RuntimeError(errors[0][:250])
    return jobs


def linkedin_lookback(health):
    last = health.get("last_linkedin_ok")
    if not last:
        return 2 * 3600
    gap = (NOW - datetime.fromisoformat(last)).total_seconds()
    sec = max(LINKEDIN_MIN_LOOKBACK_MIN * 60, gap + LINKEDIN_BUFFER_MIN * 60)
    return min(sec, 24 * 3600)


# ----------------------------------------------------------------------------- repos

def parse_markdown_tables(text, name):
    jobs, header, last_company = [], None, ""
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            if line:
                header = None
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        lowered = [strip_cell(c).lower() for c in cells]
        if "company" in lowered:
            header = {}
            for i, h in enumerate(lowered):
                if h == "company":
                    header["company"] = i
                elif h in ("role", "position", "title", "job title"):
                    header["role"] = i
                elif h == "location":
                    header["location"] = i
                elif h in ("apply", "posting", "link", "application", "apply link"):
                    header["link"] = i
                elif h in ("visa", "sponsorship"):
                    header["visa"] = i
            continue
        if header is None or set("".join(cells)) <= set("-: "):
            continue
        if len(cells) <= max(header.values()):
            continue
        if "🔒" in line or "🚧" in line or "📦" in line:
            continue  # closed (whoshiringtech marks closed 🚧 and 90-day-old 📦 rows instead of removing them)
        company = strip_cell(cells[header.get("company", 0)])
        if company in ("", "↳"):
            company = last_company
        last_company = company
        role = strip_cell(cells[header["role"]]) if "role" in header else ""
        location = strip_cell(cells[header["location"]]) if "location" in header else ""
        links = links_in(cells[header["link"]]) if "link" in header else links_in(line)
        if not links:
            continue
        visa = ""
        if "visa" in header:
            v = strip_cell(cells[header["visa"]]).lower()
            visa = "sponsors" if "sponsor" in v and not re.search(r"\bno\b|❌", v) else ("no" if re.search(r"\bno\b|❌", v) else "")
        jobs.append({"company": company, "role": role, "location": location, "link": links[0],
                     "source": name, "jd": "", "posted": "", "visa": visa})
    return jobs


def parse_html_tables(text, name):
    jobs, last_company = [], ""
    # Columns are found by header name: the off-season list has a Terms column (Application is
    # 5th), the main Summer list doesn't (Application is 4th). A fixed index read the Age column
    # on the Summer list and found no link in any row.
    for table in re.findall(r"(?is)<table>(.*?)</table>", text):
        heads = [strip_cell(h).lower() for h in re.findall(r"(?is)<th[^>]*>(.*?)</th>", table)]
        col = {h: i for i, h in enumerate(heads)}
        c_co, c_role, c_loc = col.get("company", 0), col.get("role", 1), col.get("location", 2)
        c_app = col.get("application", col.get("apply", 4))
        for body in re.findall(r"(?is)<tbody>(.*?)</tbody>", table):
          for tr in re.findall(r"(?is)<tr>(.*?)</tr>", body):
            tds = re.findall(r"(?is)<td[^>]*>(.*?)</td>", tr)
            if len(tds) <= max(c_co, c_role, c_loc, c_app) or "🔒" in tr:
                continue
            company = strip_cell(tds[c_co]).replace("🔥", "").strip()
            if company in ("", "↳"):
                company = last_company
            last_company = company
            links = [u for u in links_in(tds[c_app]) if "simplify.jobs/p/" not in u] or links_in(tds[c_app])
            if not links:
                continue
            role_raw = strip_cell(tds[c_role])
            visa = "no" if ("🛂" in role_raw or "🇺🇸" in role_raw) else ""
            role = re.sub(r"[🎓🛂🇺🇸]", "", role_raw).strip()
            jobs.append({"company": company, "role": role, "location": strip_cell(tds[c_loc]),
                         "link": links[0], "source": name, "jd": "", "posted": "", "visa": visa})
    return jobs


def from_repo(name, kind, url):
    r = HTTP.get(url, timeout=60)
    r.raise_for_status()
    jobs = parse_html_tables(r.text, name) if kind == "html" else parse_markdown_tables(r.text, name)
    if not jobs:
        raise RuntimeError("parsed 0 listings (repo format may have changed)")
    if name in CANADA_ONLY_REPOS:
        for j in jobs:
            loc = j["location"]
            if not in_canada(loc) and not re.search(NA_CODES, loc):
                j["location"] = f"{loc}, Canada" if loc else "Canada"
    return jobs


def from_targets(health):
    """Poll every target company's own careers feed (targets.py). Free public endpoints.

    Returns (jobs, ok_names). One company failing never stops the others; a company whose feed
    fails TARGET_FAIL_STREAK_ALERT daytime runs in a row gets one alert a day (it is still tagged
    when it shows up on LinkedIn or a repo).
    """
    from concurrent.futures import ThreadPoolExecutor

    polled = T.polled()
    # Workday refused the runner recently: don't contact it again until the cool-down is over.
    wd_at = health.get("workday_blocked_at")
    if wd_at and NOW - datetime.fromisoformat(wd_at) < timedelta(hours=WORKDAY_RETRY_HOURS):
        T.workday_skip(f"Workday cool-down (refused us at {wd_at[:16]}Z)")

    def one(t):
        # One retry after a short pause. Most failures are a single bad response (Microsoft's
        # search API fails about every other run; Workday throws the odd 521), and a second try a
        # few seconds later usually works, so a blip no longer counts toward an alert.
        err = None
        for attempt in range(2):
            try:
                return t, T.fetch_target(t), None
            except T.WorkdayBlocked as e:
                return t, [], f"WorkdayBlocked: {str(e)[:200]}"   # retrying won't help this run
            except Exception as e:
                err = f"{e.__class__.__name__}: {str(e)[:200]}"
                if attempt == 0:
                    time.sleep(5)
        return t, [], err

    with ThreadPoolExecutor(max_workers=TARGET_WORKERS) as pool:
        results = list(pool.map(one, polled))

    streaks = health.setdefault("target_fail_streak", {})
    jobs, ok_names, failed, wd_skipped = [], [], [], []
    for t, got, err in results:
        if err and err.startswith("WorkdayBlocked"):
            # Not this company's fault and not a broken feed: Workday is refusing the runner.
            # No per-company streak or alert (that was 9 separate "feed failing" pushes a day);
            # one combined reminder below instead.
            wd_skipped.append(t["name"])
            continue
        if err:
            failed.append(t["name"])
            streaks[t["name"]] = streaks.get(t["name"], 0) + 1
            if streaks[t["name"]] >= TARGET_FAIL_STREAK_ALERT:
                alert(health, f"target_{t['name']}", f"⚠️ {t['name']} careers feed failing",
                      f"{streaks[t['name']]} runs in a row. Still caught via LinkedIn and the repos. "
                      f"Error: {err}", 24)
            continue
        # A feed that had been alerted on is working again: say so once, at low priority, so a
        # stale "failing" alert isn't left looking current.
        if streaks.get(t["name"], 0) >= TARGET_FAIL_STREAK_ALERT and f"target_{t['name']}" in health.get("alerts", {}):
            push(f"✅ {t['name']} careers feed working again",
                 f"Back after {streaks[t['name']]} failed runs. Nothing to do.", priority=2,
                 tags=["white_check_mark"])
        streaks[t["name"]] = 0
        ok_names.append(t["name"])
        for j in got:
            if not careers_location_ok(j.get("location", "")):
                continue
            if t.get("canada_only") and not in_canada(j.get("location", "")):
                continue
            j.update(source="Career page", posted="", visa="")
            jobs.append(j)
    log(f"Career pages: {len(ok_names)}/{len(polled)} companies OK, {len(jobs)} US/Canada postings"
        + (f" (failed: {', '.join(failed)})" if failed else ""))
    if wd_skipped:
        reason = T.workday_blocked() or ""
        log(f"  Workday not checked ({reason}): {', '.join(wd_skipped)}")
        if not reason.startswith("Workday cool-down"):
            health["workday_blocked_at"] = NOW.isoformat()
            alert(health, "workday_blocked", "ℹ️ Workday careers pages paused",
                  f"Workday is refusing GitHub's servers (HTTP 429), so these careers pages aren't "
                  f"checked directly: {', '.join(wd_skipped)}. Their postings still arrive via LinkedIn, "
                  f"Indeed and the repos. Retried every {WORKDAY_RETRY_HOURS}h; nothing to do.",
                  WORKDAY_ALERT_EVERY_HOURS)
    elif health.pop("workday_blocked_at", None):
        log("  Workday answering again")
    return jobs, ok_names


# ----------------------------------------------------------------------------- links + JDs

def resolve_link(url, wd_cache=None, wd_index=None):
    """Turn a Zapply link into the real posting link (see zapply.py).

    Zapply's /l/d/ redirects stopped working for scripts in Oct 2026 (they all land on the
    generic zapply.jobs/jobs/ page), which left every Zapply row at "Needs JD". The slug names
    the original posting, so zapply.direct_link() rebuilds it. Workday rows are matched to the
    same req in another repo's direct link first (wd_index, no network); otherwise one search
    call on the tenant's known host, through the shared Workday gate in targets.py.
    """
    if "go.vansh.nyc/" in url:
        # Short links in Bobwillrule's list (and vanshb03's). One GET, following the redirect.
        try:
            r = HTTP.get(url, timeout=TIMEOUT, allow_redirects=True, stream=True)
            final = r.url
            r.close()
            return final if final and "go.vansh.nyc" not in final else url
        except Exception:
            return url
    if "zapply.jobs/" not in url:
        return url
    try:
        return zapply.direct_link(url, wd_cache, wd_index, post=T._workday_post)
    except T.WorkdayBlocked:
        return url
    except Exception as e:
        log(f"  Zapply link not resolved ({e.__class__.__name__}): {url[:80]}")
        return url


ZAPPLY_PENDING_DAYS = 21          # how long a delivered dead Zapply link waits for a working twin


def zapply_upgrades(seen, all_jobs, new, wd_cache, wd_index):
    """Fix the links of jobs already in the sheet with a dead zapply.jobs link (Dec 4 2026).

    About 1 in 10 delivered jobs came from Zapply and its link couldn't be rebuilt, so the row
    had no JD and a link that doesn't open the posting. The same posting very often shows up
    on speedyapply or Simplify too, sometimes hours later. Each run, every pending dead link is
    matched against this run's direct-link rows (same company + role + place, or the same
    Workday req). A match becomes an "upgrade" record in data/new with "replaces": the dead
    link, and sync.py rewrites that row's link (and fills the JD) in place: no new row, no push.
    Index lookups only: no Workday calls for pending rows.
    """
    pending = seen.get("zapply_pending")
    if pending is None:      # first run with this feature: pick up the last 3 weeks' dead links
        pending = {}
        for f in sorted(NEW_DIR.glob("*.json")):
            for j in load_json(f, []):
                if "zapply.jobs" in (j.get("link") or "") and not j.get("replaces"):
                    pending[j["link"]] = {"company": j.get("company", ""), "role": j.get("role", ""),
                                          "location": j.get("location", ""), "since": f.stem[:10]}
    for j in new:
        if "zapply.jobs" in j["link"]:
            pending[j["link"]] = {"company": j["company"], "role": j["role"],
                                  "location": j["location"], "since": NOW.isoformat()[:10]}
    twins = {}
    for j in all_jobs:
        if "zapply.jobs" in j["link"] or not j["role"] or not is_relevant(j["role"], j["location"]):
            continue
        for k in job_keys(j["company"], j["role"], j["location"]):
            twins.setdefault(k, j)
    cutoff = (NOW - timedelta(days=ZAPPLY_PENDING_DAYS)).isoformat()[:10]
    ups = []
    for dead, p in list(pending.items()):
        if p["since"] < cutoff:
            del pending[dead]
            continue
        twin = next((twins[k] for k in job_keys(p["company"], p["role"], p["location"]) if k in twins), None)
        link = twin["link"] if twin else ""
        if not link:
            fixed = zapply.direct_link(dead, wd_cache, wd_index, post=None)
            link = fixed if fixed != dead else ""
        if not link:
            continue
        link = clean_link(link)
        jd = twin["jd"] if twin and len(twin.get("jd") or "") >= JD_MIN_CHARS else fetch_jd(link, p["company"])
        up = {"company": p["company"], "role": p["role"], "location": p["location"], "link": link,
              "replaces": dead, "jd": (jd or "")[:EXCEL_CELL_LIMIT], "id": job_id(link),
              "source": (twin or {}).get("source") or "Zapply (link fixed)", "posted": "",
              "found_at": LOCAL.isoformat(timespec="minutes"), "upgrade": True}
        up["visa"] = ("no sponsorship (JD) ❌" if us_role_blocked(up) else visa_label(up))
        ups.append(up)
        seen["links"][link] = NOW.isoformat()[:10]
        del pending[dead]
    seen["zapply_pending"] = pending
    if ups:
        log(f"Zapply: fixed {len(ups)} dead link(s) already in the sheet ({len(pending)} still waiting)")
    return ups


def _req_get(url, accept_json=False):
    """jd_fetch's GET, through this run's requests session. Never raises."""
    try:
        r = HTTP.get(url, timeout=TIMEOUT, headers={"Accept": "application/json"} if accept_json else None)
        return JDF.Resp(r.status_code, r.text, r.url)
    except Exception:
        return JDF.Resp(0, "", url)


def _workday_get(api):
    """Workday JD calls go through the shared gate in targets.py (one at a time, and the first
    HTTP 429 stops all Workday traffic for the run). None = not now; the Mac backfill gets it."""
    if T.workday_blocked():
        return None
    try:
        r = T._workday_get(api)
        return JDF.Resp(r.status_code, r.text, r.url)
    except T.WorkdayBlocked:
        return None
    except requests.HTTPError as e:
        return JDF.Resp(e.response.status_code, e.response.text, api)
    except Exception:
        return JDF.Resp(0, "", api)


def fetch_jd(url, company=""):
    """Best-effort JD text ('' when the site doesn't expose it). The readers live in jd_fetch.py,
    shared with the Mac backfill (fill_jds.py): Greenhouse (incl. company sites with ?gh_jid=),
    Lever, Ashby, Workday, SmartRecruiters, Workable, Oracle Cloud, BambooHR, UKG/UltiPro, ADP,
    Dover, schema.org JobPosting data, the page text, and Jina Reader as the last resort."""
    text, state = JDF.fetch_jd(url, company, get=_req_get, workday_get=_workday_get)
    if state != "ok":
        log(f"  no JD ({state}) for {url[:80]}")
    return text


# ----------------------------------------------------------------------------- fit score

FIT_SYSTEM = """You rate how well ONE job posting fits ONE candidate. You are screening a high
volume of internship postings so the candidate can spend his limited time on the best ones.

Reply with EXACTLY one line, nothing else:
SCORE|REASON

SCORE is an integer 1-10. REASON is at most 10 words, naming the single most decisive factor
about the WORK itself (the stack, the specialty, the level).
Start the line with the digits. Never write anything before the number.

IGNORE ENTIRELY, as if it were not in the posting: work authorization, visa sponsorship, the
right to work, citizenship, security clearance, relocation, city, country, whether it is
remote, hybrid or onsite, AND the start term, season or year (Winter/Summer/Fall, 2026, 2027,
"Jan start", and so on). A separate filter handles authorization, and the candidate reads the
term off the job title himself and decides on it. These must never change the score and must
never appear in REASON. Judge only how well his skills, stack and level match the actual work.
If the only problem with a posting is one of the ignored items, it scores high.

Calibrate strictly. Most postings are average; do not cluster everything at 7-8.
 9-10  Core software/full-stack intern or co-op. His main stack. Nothing disqualifying.
 7-8   Clearly suitable. Good overlap, small gaps he could cover.
 5-6   Plausible but partial: adjacent domain, or a stack he only touches lightly.
 3-4   Weak: different specialty, or asks for skills/experience he does not have.
 1-2   Wrong: senior-level, requires a degree he lacks, or unrelated field.

Hard caps (these override everything above): if the posting REQUIRES current Master's or PhD
enrollment or a graduate degree, score at most 3. If it requires French (or another language
besides English) fluency, score at most 3. If it requires years of professional experience
beyond an internship, score at most 3. "Preferred" or "nice to have" is not a requirement.

Low-code/no-code roles (Power Platform, Copilot Studio, RPA) and generic IT or "technical"
internships with little real coding: 4-5 at most, whatever company or AI label they carry.

Frontend, backend and full-stack web roles are ALL his core work: never mark a role down for
leaning frontend or leaning backend.
Judge the work, not the company's industry. A web, backend, data or AI role at an IoT, energy,
finance, insurance or healthcare company scores on its stack and tasks. Mark down for domain only
when the work itself needs specialist knowledge (robotics, VLSI/EDA, embedded, physics modelling).

Mark down hard for: years of experience beyond a student, graduate degree required, a specialty
he has no exposure to (embedded, firmware, hardware, game engines, security research, mobile
native). Mark up for: web/full-stack, backend/API and database work, his named languages and
frameworks, AI/LLM application engineering (RAG, agents, LLM evaluation), data/ML with Python,
and co-op or internship framing."""


def score_one_fit(job):
    """Ask Haiku for a 1-10 fit score. Returns (score, reason) or (None, '')."""
    jd = (job.get("jd") or "")[:FIT_MAX_JD_CHARS]
    body = {
        "model": FIT_MODEL,
        "max_tokens": FIT_MAX_TOKENS,
        # Without this the model spends the whole token budget on a thinking block and returns no
        # text at all. The rating needs no deliberation, so thinking is turned off.
        "thinking": {"type": "disabled"},
        "system": FIT_SYSTEM,
        "messages": [{"role": "user", "content":
                      f"CANDIDATE:\n{CANDIDATE_PROFILE}\n\n"
                      f"JOB: {job.get('role','')} at {job.get('company','')} "
                      f"({job.get('location','')})\n\nDESCRIPTION:\n{jd}"}],
    }
    r = requests.post("https://api.anthropic.com/v1/messages", json=body, timeout=FIT_TIMEOUT,
                      headers={"x-api-key": ANTHROPIC_API_KEY,
                               "anthropic-version": "2023-06-01",
                               "content-type": "application/json"})
    if r.status_code == 400 and "thinking" in r.text.lower():
        # Older API versions reject an explicit "disabled"; fall back to leaving room for thinking.
        body.pop("thinking", None)
        body["max_tokens"] = FIT_MAX_TOKENS_WITH_THINKING
        r = requests.post("https://api.anthropic.com/v1/messages", json=body, timeout=FIT_TIMEOUT,
                          headers={"x-api-key": ANTHROPIC_API_KEY,
                                   "anthropic-version": "2023-06-01",
                                   "content-type": "application/json"})
    r.raise_for_status()
    text = "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
    return parse_fit(text)


def clip_words(text, limit=105):
    """Trim to `limit` characters on a word boundary, so a reason never ends mid-word."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return (cut or text[:limit]) + "\u2026"


def parse_fit(text):
    """Pull a score out of the reply. Tolerant: the ideal reply is '8|reason', but a stray
    preamble, 'Score: 8', or a bare number still yields a usable score rather than a blank."""
    text = (text or "").strip()
    if not text:
        return None, ""
    m = re.search(r"\b(\d{1,2})\s*\|\s*(.+)", text)
    if m:
        return max(1, min(10, int(m.group(1)))), clip_words(re.sub(r"\s+", " ", m.group(2)))
    m = re.search(r"\b(?:10|[1-9])\b", text)
    if m:
        rest = text[m.end():].lstrip(" :|-\u2013\u2014.")
        return int(m.group(0)), clip_words(re.sub(r"\s+", " ", rest))
    return None, ""


def add_fit_scores(jobs):
    """Score every job that has a usable description. Never raises; a failure just means no score."""
    for j in jobs:
        j.setdefault("fit", "")
        j.setdefault("fit_why", "")
    if not (ANTHROPIC_API_KEY and CANDIDATE_PROFILE):
        log("Fit scoring skipped (ANTHROPIC_API_KEY or CANDIDATE_PROFILE secret not set)")
        return
    todo = [j for j in jobs if len(j.get("jd") or "") >= FIT_MIN_JD_CHARS]
    if not todo:
        return
    from concurrent.futures import ThreadPoolExecutor
    done = failed = 0

    def work(j):
        nonlocal done, failed
        try:
            score, why = score_one_fit(j)
            if score is not None:
                j["fit"], j["fit_why"] = score, why
                done += 1
        except Exception as e:
            failed += 1
            if failed == 1:
                log(f"  fit scoring error: {e.__class__.__name__}: {str(e)[:150]}")

    with ThreadPoolExecutor(max_workers=FIT_WORKERS) as pool:
        list(pool.map(work, todo))
    log(f"Fit: scored {done}/{len(todo)}" + (f", {failed} failed" if failed else "")
        + f" ({len(jobs) - len(todo)} had no usable description)")


# ----------------------------------------------------------------------------- main

def new_day(health):
    today = LOCAL.strftime("%Y-%m-%d")
    if health.get("today", {}).get("date") != today:
        if health.get("today", {}).get("date"):
            health["yesterday"] = health["today"]
        health["today"] = {"date": today, "runs": 0, "new_jobs": 0, "linkedin_results": 0,
                           "linkedin_runs": 0, "visa_dropped": 0, "problems": []}


def summary_text(t):
    problems = sorted(set(t.get("problems", [])))
    text = (f"{t.get('runs', 0)} runs · {t.get('new_jobs', 0)} new jobs ({t.get('new_canada', 0)} 🇨🇦, "
            f"{t.get('new_bc', 0)} of them {BC_MARK} BC)"
            f" ({t.get('visa_dropped', 0)} US roles skipped for citizenship/no sponsorship)\n"
            + (f"{t['us_low_fit']} US roles at fit {US_FIT_CUTOFF} or under saved to data/{US_LOW_FIT_FILE_NAME}\n"
               if t.get("us_low_fit") else "")
            + (f"{t['us_no_canada']} US roles at companies with no Canadian presence saved to data/{US_NO_CANADA_FILE_NAME}\n"
               if t.get("us_no_canada") else "")
            + f"{TARGET_STAR} Target companies: {t.get('target_new', 0)} new\n"
            f"LinkedIn: {t.get('linkedin_runs', 0)} checks, {t.get('linkedin_results', 0)} results billed\n"
            + (f"🔎 Weekly check ({t['audit']['week']}): {t['audit']['checked']} open Canadian roles, "
               + ("all reached your sheet ✓\n" if not t['audit']['missing'] else f"{t['audit']['missing']} were missing and have been added\n")
               if t.get("audit") else "")
            + ("Problems: " + "; ".join(problems) if problems else "All sources OK"))
    return text, problems


def daily_summary(health):
    """9pm summary. Runs on every trigger after 9pm, including night-pause runs, so one late run is enough."""
    t = health["today"]
    if LOCAL.hour >= HEARTBEAT_HOUR and health.get("heartbeat_sent") != t["date"]:
        text, problems = summary_text(t)
        push("📋 Job watcher daily check", text,
             tags=["white_check_mark"] if not problems else ["warning"])
        health["heartbeat_sent"] = t["date"]


def morning_shortlist(health):
    """8am push (Dec 8 2026): the best roles found in the last 48 hours, from data/new. One push a
    day, so the important ones aren't buried among single pushes. 🆕 = found in the last 24 hours."""
    today = LOCAL.strftime("%Y-%m-%d")
    if LOCAL.hour < SHORTLIST_HOUR or LOCAL.hour in QUIET_HOURS or health.get("shortlist_sent") == today:
        return
    since = NOW - timedelta(hours=SHORTLIST_WINDOW_HOURS)
    jobs, links = [], set()
    for f in sorted(NEW_DIR.glob("*.json")):
        try:
            stamp = datetime.strptime(f.stem, "%Y-%m-%dT%H-%M-%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if stamp < since:
            continue
        for j in load_json(f, []):
            if j.get("replaces") or not j.get("link") or j["link"] in links:
                continue
            links.add(j["link"])
            j["_age_h"] = (NOW - stamp).total_seconds() / 3600
            jobs.append(j)

    def tier(j):
        fit = j.get("fit") or 0
        if in_bc(j.get("location", "")) and (not fit or fit >= 6):
            return 0
        if in_canada(j.get("location", "")) and (not fit or fit >= 6):
            return 1
        if T.is_target(j.get("company", "")) and fit >= 7:
            return 2
        if not in_canada(j.get("location", "")) and fit >= 8:
            return 3
        return None
    picks = sorted((j for j in jobs if tier(j) is not None),
                   key=lambda j: (tier(j), -(j.get("fit") or 6.5), j["_age_h"]))
    health["shortlist_sent"] = today
    if not picks:
        log("Short list: nothing at fit 6+ (Canada) / 8+ (US) in the last 48h, no push")
        return
    lines = []
    for j in picks[:SHORTLIST_SIZE]:
        star = f"{TARGET_STAR} " if T.is_target(j.get("company", "")) else ""
        fit = f" · fit {j['fit']}" if j.get("fit") else ""
        fresh = " 🆕" if j["_age_h"] <= 24 else ""
        lines.append(f"• {place_mark(j.get('location', ''))}{star}{j.get('company')} — {j.get('role')}{fit}{fresh}")
    more = len(picks) - SHORTLIST_SIZE
    log(f"Short list: {len(picks)} candidate(s), top {min(len(picks), SHORTLIST_SIZE)} pushed")
    push(f"☀️ Today's top {min(len(picks), SHORTLIST_SIZE)} to apply to",
         "\n".join(lines) + (f"\n+{more} more good ones in the sheet" if more > 0 else ""),
         priority=4, tags=["sunny"])


def missed_summary_check(health):
    """First daytime run of the day: if last night's summary never went out, say so.

    heartbeat_sent is compared with >=, not ==. The `yesterday` block only rolls over after
    midnight, but heartbeat_sent jumps to today's date the moment the 9pm summary sends. With
    == the guard stopped matching for the 21:00-23:59 window right after a *successful* summary
    and reported last night as missed every single night. >= means "already summarised on or
    after that date", which is true both after the rollover and in that evening window.
    """
    y = health.get("yesterday")
    if not y or (health.get("heartbeat_sent") or "") >= y["date"] \
            or health.get("missed_summary_reported") == y["date"]:
        return
    text, _ = summary_text(y)
    push("⚠️ Last night's 9pm summary was missed",
         f"No run happened between 9pm and midnight on {y['date']}, so the summary never sent. "
         f"Check cron-job.org's history and the Actions tab.\nYesterday: {text}",
         priority=4, tags=["warning"])
    health["missed_summary_reported"] = y["date"]


def missed_active_hours(since, until):
    """Hourly slots outside the night pause between two runs that had no run."""
    a = since.astimezone(TZ).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    end = until.astimezone(TZ).replace(minute=0, second=0, microsecond=0)
    missed = []
    while a < end:
        if a.hour not in QUIET_HOURS:
            missed.append(a)
        a += timedelta(hours=1)
    return missed


def ping_deadman(ok=True):
    """Tells healthchecks.io the watcher ran. If pings stop, it alerts you even when nothing runs at all."""
    url = os.environ.get("HC_PING_URL", "").strip()
    if not url or DRY_RUN:
        return
    try:
        requests.get(url if ok else url.rstrip("/") + "/fail", timeout=10)
    except Exception as e:
        log(f"  dead-man ping failed ({e})")


def run():
    DATA.mkdir(exist_ok=True)
    NEW_DIR.mkdir(exist_ok=True)
    seen = load_json(SEEN_FILE, None)
    first_run = seen is None
    seen = seen or {"links": {}, "keys": {}}
    health = load_json(HEALTH_FILE, {})
    health_before = json.dumps(health, sort_keys=True)   # to detect no-op night-pause runs
    new_day(health)

    # gap check (cron-job.org or GitHub sometimes skip runs). Counted from the last DAYTIME run,
    # so a run during the night pause can't hide hours that were missed in the evening.
    last_active = health.get("last_active_run") or health.get("last_run")
    if LOCAL.hour not in QUIET_HOURS and last_active:
        missed = missed_active_hours(datetime.fromisoformat(last_active), NOW)
        if len(missed) >= GAP_MISSED_RUNS:
            hours = ", ".join(f"{m:%a %-I%p}" for m in missed[:8]) + (" …" if len(missed) > 8 else "")
            alert(health, "gap", f"⚠️ Job watcher missed {len(missed)} hourly runs",
                  f"No run at: {hours}. LinkedIn and the repos were caught up by this run, so no jobs "
                  f"were lost. If this repeats, check cron-job.org's history.", 1)
        missed_summary_check(health)

    if LOCAL.hour in QUIET_HOURS and not first_run:
        log("Night pause (11pm-7am): nothing checked. The 7am run catches up.")
        daily_summary(health)
        # Only write when something actually changed (the 11pm summary, or the midnight day
        # rollover). Otherwise a night-pause run rewrote health.json with nothing but a new
        # timestamp, which committed to the repo every hour all night for no reason.
        if json.dumps(health, sort_keys=True) != health_before:
            save_json(HEALTH_FILE, health)
        else:
            log("  nothing changed; health.json left alone")
        ping_deadman()
        return
    health["last_run"] = NOW.isoformat()
    health["last_active_run"] = NOW.isoformat()
    JDF.jina_budget(JINA_PER_RUN)
    health["today"]["runs"] += 1

    all_jobs = []

    # --- LinkedIn
    last_li = health.get("last_linkedin_ok")
    if last_li and NOW - datetime.fromisoformat(last_li) < timedelta(minutes=LINKEDIN_MIN_INTERVAL_MIN):
        log(f"LinkedIn: checked {(NOW - datetime.fromisoformat(last_li)).seconds // 60} min ago, skipped this run")
    else:
        lookback = linkedin_lookback(health)
        log(f"LinkedIn: looking back {lookback / 60:.0f} min")
        li_jobs, used = None, None
        try:
            li_jobs, used = from_apify(lookback), "Apify"
        except Exception as e:
            log(f"  Apify failed: {e}")
            apify_error = str(e)[:300]
            try:
                li_jobs, used = from_jobspy(lookback), "JobSpy backup"
                alert(health, "apify_failed", "⚠️ Apify failed, used JobSpy backup",
                      f"LinkedIn still checked this run via JobSpy. Apify error: {apify_error}", 6)
            except Exception as e2:
                log(f"  JobSpy backup failed: {e2}")
                alert(health, "linkedin_down", "🚨 LinkedIn check FAILED",
                      f"Both Apify and the JobSpy backup failed. Check LinkedIn manually until this clears.\n"
                      f"Apify: {apify_error}\nJobSpy: {str(e2)[:200]}", 3)
        if li_jobs is not None:
            log(f"LinkedIn ({used}): {len(li_jobs)} results")
            # Canada vs US split, so a quiet day can be told apart from a search that stopped
            # returning Canadian roles.
            li_ca = [j for j in li_jobs if in_canada(j["location"])]
            li_ca_rel = sum(is_relevant(j["role"], j["location"]) for j in li_ca)
            li_us_rel = sum(is_relevant(j["role"], j["location"]) for j in li_jobs if j not in li_ca)
            log(f"  Canada: {len(li_ca)} results ({li_ca_rel} pass the filter) · "
                f"US: {len(li_jobs) - len(li_ca)} results ({li_us_rel} pass the filter)")
            # Every Canadian title the filter rejected, so a missed role can be spotted in the
            # Actions log (Dec 4 2026: 94% of Canadian LinkedIn results were being rejected and
            # nothing recorded what they were).
            rejects = sorted({f"{j['role']} — {j['company']}" for j in li_ca
                              if not is_relevant(j["role"], j["location"])})
            if rejects:
                log("  Canadian titles rejected: " + " | ".join(r[:90] for r in rejects[:150]))
            all_jobs += li_jobs
            health["last_linkedin_ok"] = NOW.isoformat()
            health["today"]["linkedin_runs"] += 1
            health["today"]["linkedin_results"] += len(li_jobs)
            cap = linkedin_limits(lookback)[1]
            if used == "Apify" and len(li_jobs) >= cap:
                alert(health, "li_cap", "⚠️ LinkedIn hit the per-run cap",
                      f"{len(li_jobs)} results in one run (cap {cap}). Some jobs may be cut off "
                      f"and Apify cost will run high. Ask Claude to adjust the LinkedIn limits.", 12)
            if len(li_jobs) == 0 and LOCAL.hour in DAYTIME_HOURS:
                health["linkedin_zero_streak"] = health.get("linkedin_zero_streak", 0) + 1
                if health["linkedin_zero_streak"] >= LINKEDIN_ZERO_STREAK_ALERT:
                    alert(health, "li_zero", "⚠️ LinkedIn returning 0 jobs",
                          f"{health['linkedin_zero_streak']} daytime runs in a row found nothing on LinkedIn. "
                          f"The scraper may be broken. Check LinkedIn manually today.", 6)
            elif li_jobs:
                health["linkedin_zero_streak"] = 0

    # --- Indeed Canada (free). Same look-back rule as LinkedIn, from its own last success.
    try:
        last_in = health.get("last_indeed_ok")
        gap = (NOW - datetime.fromisoformat(last_in)).total_seconds() if last_in else 3600
        in_jobs = from_indeed(min(24 * 3600, max(LINKEDIN_MIN_LOOKBACK_MIN * 60, gap + LINKEDIN_BUFFER_MIN * 60)))
        in_rel = sum(is_relevant(j["role"], j["location"]) for j in in_jobs)
        log(f"Indeed Canada: {len(in_jobs)} results ({in_rel} pass the filter)")
        all_jobs += in_jobs
        health["last_indeed_ok"] = NOW.isoformat()
        if health.get("indeed_fail_streak", 0) >= INDEED_FAIL_STREAK_ALERT and "indeed" in health.get("alerts", {}):
            push("✅ Indeed Canada working again", "Back after a run of failures. Nothing to do.",
                 priority=2, tags=["white_check_mark"])
        health["indeed_fail_streak"] = 0
    except Exception as e:
        health["indeed_fail_streak"] = health.get("indeed_fail_streak", 0) + 1
        log(f"Indeed Canada: FAILED ({e.__class__.__name__}: {str(e)[:200]})")
        if health["indeed_fail_streak"] >= INDEED_FAIL_STREAK_ALERT:
            alert(health, "indeed", "⚠️ Indeed Canada failing",
                  f"{health['indeed_fail_streak']} runs in a row. LinkedIn and the repos still run. "
                  f"Error: {str(e)[:200]}", 24)

    # --- Job Bank BC (free, Dec 8 2026)
    try:
        jb_jobs = from_jobbank()
        log(f"Job Bank BC: {len(jb_jobs)} postings ({sum(is_relevant(j['role'], j['location']) for j in jb_jobs)} pass the filter)")
        all_jobs += jb_jobs
        health["jobbank_fail_streak"] = 0
    except Exception as e:
        health["jobbank_fail_streak"] = health.get("jobbank_fail_streak", 0) + 1
        log(f"Job Bank BC: FAILED ({e.__class__.__name__}: {str(e)[:200]})")
        if health["jobbank_fail_streak"] >= JOBBANK_FAIL_STREAK_ALERT:
            alert(health, "jobbank", "⚠️ Job Bank failing",
                  f"{health['jobbank_fail_streak']} runs in a row. Every other source still runs. "
                  f"Error: {str(e)[:200]}", 24)

    # --- Repos
    streaks = health.setdefault("repo_fail_streak", {})
    repos_baselined = set(health.get("repos_baselined", ORIGINAL_REPOS))
    repo_ok = []
    for name, (kind, url) in REPOS.items():
        try:
            got = from_repo(name, kind, url)
            log(f"{name}: {len(got)} listings" + ("" if name in repos_baselined else " (first load)"))
            all_jobs += got
            streaks[name] = 0
            repo_ok.append(name)
        except Exception as e:
            log(f"{name}: FAILED ({e.__class__.__name__}: {e})")
            streaks[name] = streaks.get(name, 0) + 1
            if streaks[name] >= REPO_FAIL_STREAK_ALERT:
                alert(health, f"repo_{name}", f"⚠️ {name} failing",
                      f"{streaks[name]} runs in a row. Error: {str(e)[:250]}", 12)

    # --- Target companies' own careers pages
    # A company's first successful sweep would replay every role it currently has open, so it is
    # handled separately below (Canadian roles to the sheet with one summary push, US roles to
    # data/target_backlog.csv). From the second sweep on, only genuinely new postings come through.
    baselined = set(health.get("targets_baselined", []))
    target_jobs, target_ok = from_targets(health)
    all_jobs += target_jobs

    # --- Filter + dedupe
    cutoff = (NOW - timedelta(days=KEY_MEMORY_DAYS)).isoformat()
    seen["keys"] = {k: t for k, t in seen["keys"].items() if t >= cutoff}
    link_cutoff = (NOW - timedelta(days=LINK_MEMORY_DAYS)).isoformat()[:10]
    # Re-clean stored links so ones saved under an older clean_link() still match today's form.
    seen["links"] = {clean_link(k): t for k, t in seen["links"].items() if t >= link_cutoff}
    # Zapply rows last (Dec 4 2026). When Zapply and another list carry the same role, the
    # dedupe below keeps whichever row comes first, and Zapply 2027 sits ahead of Simplify Summer
    # 2027 in REPOS, so the dead zapply.jobs link used to win over Simplify's working one.
    # sort() is stable, so every other row keeps its order.
    all_jobs.sort(key=lambda j: "zapply.jobs" in (j.get("link") or ""))
    direct_links = [clean_link(j.get("link")) for j in all_jobs if "zapply.jobs" not in (j.get("link") or "")]
    wd_index = zapply.workday_index(direct_links)
    wd_cache = seen.setdefault("wd_hosts", {})
    for k in [k for k, v in wd_cache.items() if v == "none"]:
        del wd_cache[k]       # poisoned by the old host guessing during Workday's 429s (see zapply.py)
    relevant, new, batch = 0, [], set()
    # go.vansh.nyc short links (Bobwillrule's list) are resolved to the employer's own link BEFORE
    # the duplicate check, so a posting already delivered from another list isn't sent again under
    # a different link. Each short link is resolved once and remembered in seen.json.
    vansh = seen.setdefault("vansh", {})
    vansh_left = VANSH_RESOLVE_PER_RUN
    for j in all_jobs:
        j["link"] = clean_link(j["link"])
        if not j["role"] or not j["link"] or not is_relevant(j["role"], j["location"]):
            continue
        if "go.vansh.nyc/" in j["link"]:
            short = j["link"]
            if short not in vansh:
                if vansh_left <= 0:
                    continue      # over this run's resolve budget: picked up next run
                vansh_left -= 1
                final = clean_link(resolve_link(short))
                if "go.vansh.nyc" not in final:
                    vansh[short] = final      # a failed lookup isn't remembered; retried next run
            j["link"] = vansh.get(short, short)
        if j.get("visa") == "no" and not in_canada(j["location"]):
            continue  # repo says no sponsorship / US citizens only
        relevant += 1
        ks = job_keys(j["company"], j["role"], j["location"])
        if j["link"] in seen["links"] or j["link"] in batch or any(k in seen["keys"] or k in batch for k in ks):
            continue
        # seen.json still holds keys written in the old company|role format, with no location in
        # them. Honour those for non-Canadian roles, so changing the key format doesn't replay the
        # whole US backlog in one run. Never honour them for a Canadian role: those are exactly
        # the postings the old key was swallowing (Stripe Toronto losing to Stripe SF, Microsoft
        # Vancouver losing to Redmond). The legacy keys age out on their own in 30 days.
        if not in_canada(j["location"]) and legacy_job_key(j["company"], j["role"]) in seen["keys"]:
            continue
        batch.update(ks | {j["link"]})
        new.append(j)
    if len(vansh) > 3000:
        seen["vansh"] = dict(list(vansh.items())[-3000:])
    # One-time rescue (Dec 8 2026). On the very first run (Oct 7) every posting already open went
    # to data/backlog.csv and was marked seen, Canadian ones included, so they never reached the
    # sheet. A Dec 8 audit (every Canadian intern/co-op role the sources list, checked against
    # job_queue.xlsx) found these still open and never in the sheet. Each is sent once, from
    # whichever source still lists it, with one summary push. The flag is set after the first run
    # that finds them, so they never come back.
    if not first_run and not health.get("backlog_rescue_1208"):
        rescued, taken = [], set()
        for j in all_jobs:
            link = j.get("link") or ""
            hit = next((m for m in RESCUE_1208 if m in link), None)
            if (hit and hit not in taken and j.get("role") and in_canada(j["location"])
                    and is_relevant(j["role"], j["location"])):
                taken.add(hit)
                j["first_sweep"] = "rescue"
                batch.update(job_keys(j["company"], j["role"], j["location"]) | {j["link"]})
                rescued.append(j)
        new += rescued
        log(f"Backlog rescue: {len(rescued)} of {len(RESCUE_1208)} never-sent Canadian role(s) still open → sheet")
        if rescued:
            health["backlog_rescue_1208"] = NOW.isoformat()

    # Weekly self-check (Dec 8 2026). data/sent.json is seeded from seen.json the first time: the
    # Dec 8 audit showed every open Canadian role in seen.json had reached the sheet (after the
    # Oct 7 rescue), so from then on "seen but never sent" means something went wrong.
    sent = load_json(SENT_FILE, None)
    if sent is None:
        sent = {"links": dict(seen.get("links", {})), "keys": dict(seen.get("keys", {})), "seeded": NOW.isoformat()}
    week = LOCAL.strftime("%G-W%V")
    if (not first_run and LOCAL.weekday() == AUDIT_WEEKDAY and LOCAL.hour >= AUDIT_HOUR
            and health.get("audit_week") != week):
        checked, missing, taken = 0, [], set()
        in_new = {id(j) for j in new}
        for j in all_jobs:
            if id(j) in in_new or not j.get("role") or not j.get("link") or "go.vansh.nyc/" in j["link"]:
                continue
            if not in_canada(j["location"]) or not is_relevant(j["role"], j["location"]):
                continue
            checked += 1
            link = clean_link(j["link"])
            ks = job_keys(j["company"], j["role"], j["location"])
            if (link in sent["links"] or any(k in sent["keys"] for k in ks)
                    or link in taken or any(k in taken for k in ks)):
                continue
            taken.update(ks | {link})
            j["first_sweep"] = "audit"
            missing.append(j)
        new += missing
        health["audit_week"] = week
        health["audit_result"] = {"week": week, "checked": checked, "missing": len(missing)}
        health["today"]["audit"] = health["audit_result"]
        log(f"Weekly check: {checked} open Canadian role(s) listed; {len(missing)} had never been sent → sheet")

    new_ca = sum(in_canada(j["location"]) for j in new)
    log(f"{relevant} relevant of {len(all_jobs)} total → {len(new)} new ({new_ca} Canadian)")
    health["today"]["new_canada"] = health["today"].get("new_canada", 0) + new_ca
    health["today"]["new_bc"] = health["today"].get("new_bc", 0) + sum(in_bc(j["location"]) for j in new)

    for j in new:
        seen["links"][j["link"]] = NOW.isoformat()[:10]
        for k in job_keys(j["company"], j["role"], j["location"]):
            seen["keys"][k] = NOW.isoformat()
        j["target"] = bool(T.is_target(j["company"]))

    # First sweep of a source that was just added: a target company's careers page, or a newly
    # added repo. Keep the Canadian roles (they go to the sheet with ONE summary push instead of
    # one push each) and park the US ones in a backlog CSV. Everything is already marked seen
    # above, so none of it comes back next hour.
    def write_backlog(path, jobs):
        fresh = not path.exists()
        with path.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if fresh:
                w.writerow(["Found", "Company", "Role", "Location", "Source", "Link"])
            for j in jobs:
                w.writerow([LOCAL.strftime("%Y-%m-%d"), j["company"], j["role"], j["location"],
                            j["source"], j["link"]])

    if not first_run:
        for kind, is_first, path in (
                ("target", lambda j: j["source"] == "Career page" and j["company"] not in baselined,
                 TARGET_BACKLOG_FILE),
                ("repo", lambda j: j["source"] in REPOS and j["source"] not in repos_baselined,
                 REPO_BACKLOG_FILE)):
            first_sweep = [j for j in new if is_first(j)]
            if not first_sweep:
                continue
            backlog_us = [j for j in first_sweep if not in_canada(j["location"])]
            if backlog_us:
                write_backlog(path, backlog_us)
                log(f"First sweep ({kind}): {len(backlog_us)} US role(s) saved to data/{path.name}, not pushed")
            backlog_ids = {id(j) for j in backlog_us}
            new = [j for j in new if id(j) not in backlog_ids]
            for j in first_sweep:
                j["first_sweep"] = kind
    health["targets_baselined"] = sorted(baselined | set(target_ok))
    health["repos_baselined"] = sorted(repos_baselined | set(repo_ok))

    if first_run:
        with BACKLOG_FILE.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Company", "Role", "Location", "Source", "Link"])
            for j in new:
                w.writerow([j["company"], j["role"], j["location"], j["source"], j["link"]])
        push("✅ Job watcher is live",
             f"{len(new)} currently-open roles saved to data/backlog.csv in your repo. "
             f"From now on you get a push for every new posting.", tags=["tada"])
        log("First run: baseline saved, no per-job pushes.")
    elif new:
        for j in new:
            j["link"] = clean_link(resolve_link(j["link"], wd_cache, wd_index))
            if len(j["jd"]) < JD_MIN_CHARS:
                j["jd"] = fetch_jd(j.get("jd_src") or j["link"], j.get("company", ""))
            j.pop("jd_src", None)
            j["jd"] = j["jd"][:EXCEL_CELL_LIMIT]
            j["id"] = job_id(j["link"])
            j["found_at"] = LOCAL.isoformat(timespec="minutes")
            seen["links"][j["link"]] = NOW.isoformat()[:10]
        blocked = [j for j in new if us_role_blocked(j)]
        if blocked:
            log(f"Dropped {len(blocked)} US role(s) that need citizenship / clearance / no sponsorship:")
            for j in blocked:
                log(f"   x {j['company']} — {j['role']}")
            health["today"]["visa_dropped"] = health["today"].get("visa_dropped", 0) + len(blocked)
        new = [j for j in new if not us_role_blocked(j)]
        for j in new:
            j["visa"] = visa_label(j)
        add_fit_scores(new)
        low_us = [j for j in new if not in_canada(j["location"]) and not j.get("target")
                  and isinstance(j.get("fit"), int) and j["fit"] <= US_FIT_CUTOFF]
        if low_us:
            fresh = not US_LOW_FIT_FILE.exists()
            with US_LOW_FIT_FILE.open("a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if fresh:
                    w.writerow(["Found", "Fit", "Company", "Role", "Location", "Source", "Link", "Fit_Why"])
                for j in low_us:
                    w.writerow([LOCAL.strftime("%Y-%m-%d"), j["fit"], j["company"], j["role"],
                                j["location"], j["source"], j["link"], j.get("fit_why", "")])
            log(f"US fit {US_FIT_CUTOFF} or under: {len(low_us)} role(s) saved to data/{US_LOW_FIT_FILE_NAME}, not sent to the sheet")
            health["today"]["us_low_fit"] = health["today"].get("us_low_fit", 0) + len(low_us)
            low_ids = {id(j) for j in low_us}
            new = [j for j in new if id(j) not in low_ids]
        ca_ids = canada_presence([seen["keys"], sent["keys"]], all_jobs)
        no_ca = [j for j in new if not in_canada(j["location"]) and not j.get("target")
                 and j.get("visa") != "sponsors ✅" and not has_canada_presence(j["company"], ca_ids)]
        if no_ca:
            fresh = not US_NO_CANADA_FILE.exists()
            with US_NO_CANADA_FILE.open("a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if fresh:
                    w.writerow(["Found", "Fit", "Company", "Role", "Location", "Source", "Link", "Visa"])
                for j in no_ca:
                    w.writerow([LOCAL.strftime("%Y-%m-%d"), j.get("fit", ""), j["company"], j["role"],
                                j["location"], j["source"], j["link"], j.get("visa", "")])
            log(f"US, no Canadian presence / sponsorship: {len(no_ca)} role(s) saved to data/{US_NO_CANADA_FILE_NAME}, not sent to the sheet")
            health["today"]["us_no_canada"] = health["today"].get("us_no_canada", 0) + len(no_ca)
            ids_ = {id(j) for j in no_ca}
            new = [j for j in new if id(j) not in ids_]
    upgrades = [] if first_run else zapply_upgrades(seen, all_jobs, new, wd_cache, wd_index)
    if T.workday_blocked() and not T.workday_blocked().startswith("Workday cool-down"):
        health["workday_blocked_at"] = health.get("workday_blocked_at") or NOW.isoformat()
    if upgrades and not new:
        (NEW_DIR / f"{NOW:%Y-%m-%dT%H-%M-%SZ}.json").write_text(
            json.dumps(upgrades, indent=1, ensure_ascii=False))
    if not first_run and new:
        out = NEW_DIR / f"{NOW:%Y-%m-%dT%H-%M-%SZ}.json"
        out.write_text(json.dumps(new + upgrades, indent=1, ensure_ascii=False))
        health["today"]["new_jobs"] += len(new)
        for j in new + [u for u in upgrades if u.get("link")]:
            sent["links"][clean_link(j["link"])] = NOW.isoformat()[:10]
            for k in job_keys(j.get("company", ""), j.get("role", ""), j.get("location", "")):
                sent["keys"][k] = NOW.isoformat()

        health["today"]["target_new"] = health["today"].get("target_new", 0) + sum(j["target"] for j in new)

        def star(j):
            return f"{TARGET_STAR} " if j.get("target") else ""

        # Canada first, then target companies, then LinkedIn (freshest source), then best fit.
        new.sort(key=lambda j: (not in_canada(j["location"]), not j.get("target"),
                                j["source"] != "LinkedIn", -(j.get("fit") or 0)))
        sweep = [j for j in new if j.get("first_sweep") == "target"]
        repo_sweep = [j for j in new if j.get("first_sweep") == "repo"]
        rescue = [j for j in new if j.get("first_sweep") == "rescue"]
        audit = [j for j in new if j.get("first_sweep") == "audit"]
        new_live = [j for j in new if not j.get("first_sweep")]

        def sweep_lines(jobs):
            return "\n".join(f"• {BC_MARK + ' ' if in_bc(j['location']) else ''}{star(j)}{j['company']} — {j['role']}"
                             + (f" ({j['fit']}/10)" if j.get("fit") else "") for j in jobs[:40])
        sweep_t = [j for j in sweep if j.get("target")]
        sweep_ca = [j for j in sweep if not j.get("target")]
        if sweep_t:
            push(f"🇨🇦 {TARGET_STAR} {len(sweep_t)} open Canadian role{'s' if len(sweep_t) != 1 else ''} "
                 f"at your target companies",
                 "First scan of their careers pages. All added to your sheet; from now on each new "
                 "posting gets its own push.\n" + sweep_lines(sweep_t),
                 priority=4, tags=["briefcase"])
        if sweep_ca:
            names = ", ".join(sorted({j["company"] for j in sweep_ca}))
            push(f"🇨🇦 {len(sweep_ca)} open Canadian role{'s' if len(sweep_ca) != 1 else ''} from newly watched "
                 f"careers pages",
                 f"First scan of {names}. All added to your sheet; from now on each new posting gets "
                 "its own push.\n" + sweep_lines(sweep_ca),
                 priority=4, tags=["briefcase"])
        if repo_sweep:
            names = ", ".join(sorted({j["source"] for j in repo_sweep}))
            push(f"🇨🇦 {len(repo_sweep)} open Canadian role{'s' if len(repo_sweep) != 1 else ''} from {names}",
                 "First load of a newly added list. All added to your sheet (US roles saved to "
                 f"data/{REPO_BACKLOG_FILE_NAME} instead); from now on each new posting gets its own push.\n"
                 + sweep_lines(sorted(repo_sweep, key=lambda j: -(j.get("fit") or 0))),
                 priority=4, tags=["briefcase"])

        if rescue:
            push(f"🇨🇦 {len(rescue)} open Canadian role{'s' if len(rescue) != 1 else ''} you never got",
                 "Open since before the watcher started (Oct 7), so they were parked in "
                 "data/backlog.csv instead of your sheet. Still open today. Now added to your sheet.\n"
                 + sweep_lines(sorted(rescue, key=lambda j: (not in_bc(j["location"]), -(j.get("fit") or 0)))),
                 priority=4, tags=["briefcase"])

        if audit:
            push(f"🔎 Weekly check: {len(audit)} open Canadian role{'s' if len(audit) != 1 else ''} never reached your sheet",
                 "They were marked seen but never sent (a bug somewhere). Added to your sheet now.\n"
                 + sweep_lines(sorted(audit, key=lambda j: (not in_bc(j["location"]), -(j.get("fit") or 0)))),
                 priority=4, tags=["mag"])

        # Dec 8 2026: an immediate push only for BC, the rest of Canada and target companies.
        # Other US roles still go to the sheet, and the good ones come in the 8am short list.
        def worth_a_push(j):
            return in_canada(j["location"]) or j.get("target")
        loud = [j for j in new_live if worth_a_push(j)]
        quiet = [j for j in new_live if not worth_a_push(j)]
        for j in loud[:MAX_INDIVIDUAL_PUSHES]:
            jd_note = "JD ✓" if len(j["jd"]) >= JD_MIN_CHARS else "needs JD"
            fit_note = f"fit {j['fit']}/10 · " if j.get("fit") else ""
            visa_note = f" · visa: {j['visa']}" if j["visa"] else ""
            flag = place_mark(j["location"])
            push(f"{flag}{star(j)}{j['company']}",
                 f"{j['role']}\n{fit_note}{j['location'] or '—'} · {j['source']} · {jd_note}{visa_note}",
                 click=j["link"],
                 priority=5 if in_canada(j["location"]) else (4 if j.get("target") or j["source"] == "LinkedIn" else 3),
                 tags=["briefcase"])
        if len(loud) > MAX_INDIVIDUAL_PUSHES:
            rest = loud[MAX_INDIVIDUAL_PUSHES:]
            push(f"+{len(rest)} more new jobs",
                 "\n".join(f"• {place_mark(j['location'])}{star(j)}{j['company']} — {j['role']}" for j in rest[:40]),
                 tags=["briefcase"])
        if quiet:
            log(f"{len(quiet)} US role(s) added without a push (they're in the sheet; the best come in the 8am short list)")

    # prune old new-job files
    for f in NEW_DIR.glob("*.json"):
        try:
            stamp = datetime.strptime(f.stem, "%Y-%m-%dT%H-%M-%SZ").replace(tzinfo=timezone.utc)
            if NOW - stamp > timedelta(days=NEW_FILE_KEEP_DAYS):
                f.unlink()
        except ValueError:
            pass

    morning_shortlist(health)
    daily_summary(health)
    cutoff_l = (NOW - timedelta(days=SENT_LINK_DAYS)).isoformat()[:10]
    cutoff_k = (NOW - timedelta(days=SENT_KEY_DAYS)).isoformat()
    sent["links"] = {k: v for k, v in sent["links"].items() if v >= cutoff_l}
    sent["keys"] = {k: v for k, v in sent["keys"].items() if v >= cutoff_k}
    save_json(SENT_FILE, sent)

    save_json(SEEN_FILE, seen)
    save_json(HEALTH_FILE, health)
    ping_deadman()


if __name__ == "__main__":
    try:
        run()
    except Exception:
        traceback.print_exc()
        push("🚨 Job watcher crashed", traceback.format_exc()[-1500:], priority=5, tags=["rotating_light"])
        ping_deadman(ok=False)
        sys.exit(1)
