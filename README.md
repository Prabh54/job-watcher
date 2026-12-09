# job-watcher

Hourly cloud check for new SWE / data **intern and co-op** postings in Canada and the US. Each new posting is pushed to my phone and synced into `job_queue.xlsx` on my Mac, where it feeds my resume-tailoring script.

## Sources
- **LinkedIn**: Apify `curious_coder/linkedin-jobs-scraper`, with JobSpy as a backup. Searches "software intern", "software co-op", "developer intern", "developer co-op", "backend intern", "full stack intern" and "data intern" in Canada, plus broad "co-op", "intern", "student" and "junior developer" searches in British Columbia (geoId 102044150). The California and Texas searches were dropped on Dec 8 2026 and their budget moved to BC; US roles still come from the repos and careers pages. (37% of the Canadian roles the repos find have no "software" in the title — "Developer Intern, Front-End Platform", "Application Developer Co-op" — so the two original keywords were missing them.) `LINKEDIN_MAX_ITEMS_PER_RUN` caps billed Apify results per run at 450 however long the keyword list gets.
- **Repos**: speedyapply USA internships, Zapply Internships-2027, Simplify off-season, Zapply Canada-Internships-2027, negarprh Canadian-Tech-Internships-2027, and (from Oct 28 2026) Simplify's main Summer 2027 list. A repo added later gets a first-load sweep: its Canadian roles go to the sheet with one summary push, its US roles to `data/repo_backlog.csv`. `ORIGINAL_REPOS` in `watcher.py` lists the five that predate this.
  - **Canadian lists (Dec 4 2026):** whoshiringtech Canada-Tech-Internships-2027, Bobwillrule Canadian-Internship-List, frogg-canadian-internships and michelleokolie canada-tech-internships-summer-2027. City-only locations from these get ", Canada" added. Rows whoshiringtech marks 🚧 Closed or 📦 Archived are skipped. Bobwillrule's `go.vansh.nyc` short links are followed to the employer's link before the duplicate check (cached in `seen.json` → `vansh`). mazentalsam/Canada-CS-Internships-New-Grad was left out: it stopped updating on Nov 7 2026 and every link goes through csjobs.ca, some behind its paid tier.
- **Zapply links**: Zapply's redirect links stopped working for scripts (Oct 2026). `zapply.py` rebuilds the real posting link from the slug (Ashby, Lever, Greenhouse, SmartRecruiters, Microsoft, ByteDance, Cisco). Workday slugs are matched to the same req in another repo's direct link (no Workday call), or looked up with one search on the employer's known Workday host; hosts are learned for free from every Workday link in the repos. No host guessing (that poisoned the cache for 65 employers while Workday was returning 429s).
  - When Zapply and another list carry the same role, the other list's working link wins.
  - A job that reached the sheet with a dead Zapply link waits in `seen.json` → `zapply_pending` for up to 21 days. When a working link for it turns up, the watcher writes an upgrade record (`"replaces"`) and `sync.py` rewrites that row's link and JD in place: no new row, no push.
- **Career pages** (`targets.py`): my 45 core target companies (`core_companies.csv`, Oct 2026). 38 are polled every daytime run straight from their own careers feeds (Greenhouse, Lever, Ashby, Workday, SuccessFactors, iCIMS, Jobvite, Rippling, Amazon, Microsoft, Google, Atlassian, EA, Intuit). Free public endpoints, no Apify. Careers sites list the whole world, so these rows must name Canada or the US (or be a vague "3 Locations" / "Remote"). SAP, Demonware/Activision, Fortinet, Clio, Shopify, BCI and Presto Phoenix have no usable public feed: they are still ⭐-tagged when LinkedIn or a repo finds them.
  - **Canadian employers** (`CANADA_EMPLOYERS`, no ⭐, Canadian postings only): Tenstorrent, EQ Bank, Magnet Forensics, Kepler, and (Dec 4 2026, for BC) Later, ProCogia, D2L, Moment Energy, Roblox, AbCellera, Unbounce, Workstream, Tailscale, Fours, OpusClip, Jane App, Klue, Procurify, Thinkific, Trulioo, Kabam, Xradar, SSI and Critical Environment Technologies. Each board was checked by hand to exist and list Canadian postings. Xradar, SSI and CETCI are on BambooHR (`f_bamboohr`).
  - **Dec 8 2026 BC expansion:** 54 more employers, mostly small and mid-size BC companies whose boards were found by probing ~450 BC company names on GitHub's runners (Rivian/VW, Wayve, Brex, Skybox Labs, Arc'teryx, Sony Imageworks, Image Engine, FISPAN, PayByPhone, Tantalus, Svante, Apera AI, Relic, Blackbird and more; see `targets.py`). Boards with nothing open yet are kept when the board is clearly the company's own, so a co-op posted there later is caught. New readers for Workable, Recruitee, Breezy and SmartRecruiters (Hootsuite's Vancouver developer roles are on SmartRecruiters; TELUS Digital's on Ashby).
- **Job Bank** (Dec 8 2026): the 25 newest BC postings (`fprov=BC`) for each of `JOBBANK_TERMS`, free. Postings Job Bank flags as student jobs, and Canada Summer Jobs postings (`/jobpostingcsj/`), get "(student job)" in the title so the intern filter sees them; everything else is judged by the normal title filter.

## Target companies (⭐)
- A job at any company in `targets.py`, from **any** source, gets ⭐ in its push title after the 🇨🇦 (e.g. `🇨🇦 ⭐ Amazon`) and is always pushed, even a US role under 7/10.
- Matching is by company name, with exact-only aliases for ambiguous names so Sentry Insurance, Cohere Health, RBC Bearings, TD SYNNEX and Motorola Mobility are not tagged.
- The same role from a repo and a careers page is one job, even when the company is written differently ("TD" vs "TD Bank").
- A company's **first** careers-page sweep doesn't push each open role: its Canadian roles go to the sheet with one summary push, and its US roles are saved to `data/target_backlog.csv`.
- To add a company: add a `dict(...)` to `TARGETS` in `targets.py`, then run Actions → probe-targets to find which feed works (results land on the `probe` branch).

## Filters
- **Roles (SWE first):** intern or co-op titles in software, full-stack, backend, frontend, mobile, cloud/devops, ML/AI engineering, data engineering or data science. Senior, PhD/master's, QA/test, IT support, PM, hardware/embedded, research-only and French-required titles are dropped outright (`EXCLUDE_WORDS`).
  - Analyst, business intelligence, verification, architect, consultant and solutions-engineer titles, plus team/domain words (manufacturing, marketing, sales, recruiting, HR, accounting, legal, clinical, supplier), are *soft* drops (`SOFT_EXCLUDE_WORDS`): they only disqualify a title with no real engineering anchor in it. "Technical Analyst Intern" still goes; "Software Development Intern - Identity Verification" and "Software Engineering Intern - AI, Automation and Business Intelligence" are kept.
- **US fit cutoff (Dec 4 2026):** a US role that scores 6/10 or lower is not sent to the sheet; it goes to `data/us_low_fit.csv` instead (`US_FIT_CUTOFF`). Canadian roles, target-company (⭐) roles and roles with no description to score are never cut.
- **Locations:** all of Canada and all of the US from the repos. LinkedIn searches Canada and BC. "Vancouver, WA" counts as US (it used to be read as Canada).
- **Workday:** Workday refuses automated requests from GitHub (and, as of Dec 8 2026, from the Mac too), so Workday-only employers (RBC, TD, BMO, Manulife, Autodesk, BCI, Corpay, ...) reach the sheet only through LinkedIn, Indeed and the repos. A Mac-side Workday reader was tried and switched off on Dec 8: it was refused on its first request, and working around Workday's refusal isn't something this tool does. Use those companies' own job-alert emails instead.
- **US eligibility** (I need sponsorship for the US; Canadian roles are never filtered on this). A US role is dropped if:
  - Simplify marks it 🛂 or 🇺🇸, or
  - its job description asks for US citizenship, a security clearance or ITAR "U.S. person" status, or says it won't sponsor.
- **Visa labels on kept US roles** (shown in the push and the Excel Visa column):
  - `sponsors ✅`: Zapply says it sponsors.
  - `no restriction found`: the JD was checked and nothing blocking turned up.
  - `check sponsorship`: there was no JD to check.

## Job descriptions
- `jd_fetch.py` reads the description from the posting's own system: Greenhouse (including company sites with `?gh_jid=`, board name guessed from the domain, and CareerPuck), Lever, Ashby, Workday, SmartRecruiters, Workable, Oracle Cloud HCM, BambooHR, UKG/UltiPro, ADP Workforce Now, Dover, then schema.org JobPosting data, then the page text, then Jina Reader (`r.jina.ai`, free, capped at `JINA_PER_RUN` = 15 calls a run, 3.5s apart).
- It also tells a closed posting from a temporary failure (Greenhouse/Lever/BambooHR 404, not on the Ashby board, Oracle returns no requisition, Workday 404 or 403 `S22`, Dover inactive).
- **Mac backfill:** Workday refuses GitHub's servers, so `sync.py` runs `fill_jds.py` right after adding new rows (copies of `jd_fetch.py`, `zapply.py` and `mac/fill_jds.py` sit next to it). It settles every "Needs JD" row in that same run: description found → "New" with Fit scored ("Low fit" for a US role at 6 or under, "No sponsorship" if the description rules it out); posting gone → moved to the "Closed" tab; otherwise "Check by hand" with the reason in Error_Detail. Rows added from Dec 4 2026 that duplicate a row higher up move to a "Duplicates" tab. Rebuild `mac/fill_jds.py` with `python3 mac/build.py` after changing the fit prompt or the visa patterns.

## How it runs
- `.github/workflows/watch.yml` runs `watcher.py` every hour.
- Nothing runs from 11pm to 6:59am Vancouver time (no LinkedIn calls, no pushes). The 7am run looks back over the whole night, so nothing is missed.
- Each LinkedIn check looks back over the time since the last successful check plus a 30-minute buffer (minimum 90 minutes). A delayed or skipped run never leaves a gap.
- New jobs are written to `data/new/<timestamp>.json` and kept for 21 days. `sync.py` on the Mac pulls them into Excel.
- `data/seen.json` holds the duplicate memory: links for 180 days, plus company + role + **location bucket** for 30 days. Canada is bucketed by province and the whole US is one bucket, so a Toronto posting and a Vancouver posting of the same role are both kept, while the same US req listed in four cities stays one entry. (Before this, Stripe Toronto lost to Stripe SF and Microsoft Vancouver lost to Redmond.)
- `data/health.json` tracks alerts and daily counters.
- `data/backlog.csv` lists everything that was already open on the first run.
- `data/target_backlog.csv` lists US roles found on a target company's first careers-page sweep.
- `data/repo_backlog.csv` lists US roles found on a newly added repo's first load.

## Phone alerts (ntfy)
- One push per **Canadian** job (priority 5, flagged 🇨🇦), per **target-company** job (⭐), and per US job scoring at least `PUSH_FIT_FLOOR_US` (7/10). Tap it to open the posting.
- Everything else — US roles under 7/10 or with no score — arrives as one quiet digest push per run. Those jobs are still written to `data/new` and still reach `job_queue.xlsx`; they just don't each ring the phone.
- 🚨 when LinkedIn fails on both Apify and JobSpy, or the run crashes.
- ⚠️ when Apify fails but JobSpy covered it, LinkedIn returns 0 for 3 daytime runs, a repo fails 3 runs in a row, a target company's careers feed fails 6 runs in a row (once a day at most), LinkedIn hits the per-run cap, or GitHub skips runs.
- 🏔️ instead of 🇨🇦 for jobs in BC (Dec 8 2026), in single pushes and in summary lists. The daily summary counts BC jobs separately.
- **Push rules (Dec 8 2026):** an immediate push only for 🏔️ BC, 🇨🇦 the rest of Canada and ⭐ target companies. Other US roles go to the sheet without a push.
- ☀️ **8am short list:** one push with the 10 best roles found in the last 48 hours (BC, then Canada at fit 6+ or unscored, then target companies at fit 7+, then US fit 8+). 🆕 = found in the last 24 hours.
- 🔎 **Weekly check (Sunday 9am):** every open Canadian intern/co-op role the sources list is checked against `data/sent.json` (everything ever sent to the sheet). Anything seen but never sent is sent now with one push; the 9pm summary reports the result.
- **US filter (Dec 8 2026):** a US role reaches the sheet only if the company is a ⭐ target, the visa column says it sponsors ✅, it's on `BIG_US_EMPLOYERS` (large US firms that hire Canadian interns routinely), or it has posted a Canadian role in the last ~4 months. Everything else goes to `data/us_no_canada.csv` (never deleted). Reason: Canadian students usually need a J-1 sponsor for a US internship, which small US-only companies rarely arrange. Simulated on the last 3 weeks: 757 US rows → 322 kept, 435 moved to the CSV.
- 📋 a daily summary at 9pm. **If it doesn't arrive, something is broken: check the Actions tab and LinkedIn manually.**

## Secrets
`APIFY_TOKEN` and `NTFY_TOPIC`, under Settings → Secrets and variables → Actions.

## Run it by hand
Go to Actions → job-watcher → Run workflow.

## Tuning
Edit the CONFIG block at the top of `watcher.py`:
- `LINKEDIN_KEYWORDS` and `LINKEDIN_LOCATIONS`: what LinkedIn searches
- `LINKEDIN_LIMIT_PER_SEARCH`: Apify cost guard (scales up for the 7am catch-up)
- `ROLE_WORDS`, `EXCLUDE_WORDS` and `SOFT_EXCLUDE_WORDS` / `SWE_ANCHOR`: which titles count
- `PUSH_FIT_FLOOR_US`: the fit score a US role needs to earn its own push
- `VISA_BLOCK_PATTERNS`: which phrases in a description rule out a US role
- `QUIET_HOURS`: the night pause
