"""
targets.py — Prabhraj's core target companies (core_companies.csv, Oct 2026).

Two jobs:
  1. is_target(company)  tags a job from ANY source (LinkedIn, repos, career pages) whose company
                         is on the list, so the phone push can show a ⭐.
  2. fetch_target(t)     polls that company's own careers feed directly (Greenhouse, Lever, Ashby,
                         Workday, SuccessFactors, Amazon, Microsoft, ...). All free public JSON or
                         HTML endpoints: no Apify, no API keys, no cost.

A company with feeds=[] is still tagged when it shows up on LinkedIn or a repo; it just isn't
polled directly (its careers site has no usable public feed).
"""

import html
import json
import re
import threading
import time
from urllib.parse import quote, urljoin

import requests

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/126 Safari/537.36")
HTTP = requests.Session()
HTTP.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
TIMEOUT = 20
SEARCH_TERMS = ["intern", "co-op"]   # for feeds that need a search instead of listing everything

# -------------------------------------------------------------------------------- company list
# aliases: normalized names that mean this company. A company name counts when, after dropping
#          suffixes like "inc" / "canada" / "corporation", it equals an alias, or (for aliases
#          in `prefix`) starts with one. Ambiguous names (Sentry, Cohere, Harvey, RBC, TD, EA,
#          BCI, Clio) are exact-only, so Sentry Insurance, Cohere Health, RBC Bearings and
#          TD SYNNEX are not tagged.
# feeds:   filled from the Oct 26 probe run (probe_targets.py). Only verified feeds are listed.

TARGETS = [
    # ---- Big tech
    dict(name="Amazon", band="Big tech", aliases=["amazon"], prefix=["amazon"], feeds=[["amazon"]]),
    dict(name="Databricks", band="Big tech", aliases=["databricks"], prefix=["databricks"], feeds=[["greenhouse", "databricks"]]),
    dict(name="Atlassian", band="Big tech", aliases=["atlassian"], prefix=["atlassian"], feeds=[["atlassian"]]),
    dict(name="Microsoft", band="Big tech", aliases=["microsoft", "the coalition"], prefix=["microsoft"], feeds=[["microsoft"]]),
    dict(name="RBC", band="Big tech", aliases=["rbc", "royal bank of canada", "rbc royal bank"],
         prefix=["royal bank of canada", "rbc capital markets", "rbc wealth management", "rbc royal bank"], feeds=[["workday", "rbc.wd3.myworkdayjobs.com", "rbc", "RBCGLOBAL1"],
                ["workday", "rbc.wd3.myworkdayjobs.com", "rbc", "ExternalPrivatePostingStudents"],
                # Added Nov 18 2026: RBC's early-talent site, where its student / co-op postings
                # actually live (found in the links of RBC rows in job_queue.xlsx).
                ["workday", "rbc.wd3.myworkdayjobs.com", "rbc", "RBCEARLYTALENT1"]]),
    dict(name="SAP", band="Big tech", aliases=["sap"], prefix=["sap"], feeds=[]),
    dict(name="TELUS", band="Big tech", aliases=["telus"], prefix=["telus"], feeds=[["rmk", "careers.telus.com"],
         # Dec 8 2026: TELUS Digital's own Ashby board (its Vancouver SWE co-ops post there)
         ["ashby", "telus-digital"]]),
    dict(name="Google", band="Big tech", aliases=["google", "alphabet"], prefix=["google"], feeds=[["google"]]),
    dict(name="Motorola Solutions", band="Big tech", aliases=["motorola solutions", "avigilon"],
         prefix=["motorola solutions", "avigilon"], feeds=[["workday", "motorolasolutions.wd5.myworkdayjobs.com", "motorolasolutions", "Careers"]]),
    dict(name="Electronic Arts", band="Big tech", aliases=["electronic arts", "ea", "ea sports"],
         prefix=["electronic arts"], feeds=[["avature", "jobs.ea.com"]]),
    dict(name="DoorDash", band="Big tech", aliases=["doordash"], prefix=["doordash"], feeds=[["greenhouse", "doordashusa"], ["greenhouse", "doordashcanada"]]),
    dict(name="Demonware (Activision)", band="Big tech", aliases=["demonware", "activision", "activision blizzard"],
         prefix=["demonware", "activision"], feeds=[]),
    dict(name="Fortinet", band="Big tech", aliases=["fortinet"], prefix=["fortinet"], feeds=[]),
    dict(name="Intuit", band="Big tech", aliases=["intuit"], prefix=["intuit"], feeds=[["radancy", "jobs.intuit.com"]]),
    dict(name="Capital One", band="Big tech", aliases=["capital one"], prefix=["capital one"], feeds=[["workday", "capitalone.wd12.myworkdayjobs.com", "capitalone", "Capital_One"]]),
    dict(name="Manulife", band="Big tech", aliases=["manulife"], prefix=["manulife"], feeds=[["workday", "manulife.wd3.myworkdayjobs.com", "manulife", "MFCJH_Jobs"]]),
    dict(name="Autodesk", band="Big tech", aliases=["autodesk"], prefix=["autodesk"], feeds=[["workday", "autodesk.wd1.myworkdayjobs.com", "autodesk", "uni"], ["workday", "autodesk.wd1.myworkdayjobs.com", "autodesk", "Ext"]]),
    dict(name="NetApp", band="Big tech", aliases=["netapp"], prefix=["netapp"], feeds=[["rmk", "jobs.netapp.com"]]),
    dict(name="TD Bank", band="Big tech", aliases=["td", "td bank", "td securities", "toronto dominion bank"],
         prefix=["td bank", "td securities", "toronto dominion"], feeds=[["workday", "td.wd3.myworkdayjobs.com", "td", "TD_Bank_Careers"]]),
    dict(name="BMO", band="Big tech", aliases=["bmo", "bank of montreal", "bmo financial group"],
         prefix=["bmo", "bank of montreal"], feeds=[["workday", "bmo.wd3.myworkdayjobs.com", "bmo", "External"]]),
    dict(name="Expedia Group", band="Big tech", aliases=["expedia", "expedia group"], prefix=["expedia"], feeds=[["workday", "expedia.wd108.myworkdayjobs.com", "expedia", "search"]]),
    dict(name="Scotiabank", band="Big tech", aliases=["scotiabank", "bank of nova scotia"],
         prefix=["scotiabank", "bank of nova scotia"], feeds=[["rmk", "jobs.scotiabank.com"]]),
    # ---- Mid-size
    dict(name="Global Relay", band="Mid-size", aliases=["global relay", "global relay communications"],
         prefix=["global relay"], feeds=[["greenhouse", "globalrelay"]]),
    dict(name="Clio", band="Mid-size", aliases=["clio", "themis solutions"], prefix=[], feeds=[]),
    dict(name="Shopify", band="Mid-size", aliases=["shopify"], prefix=["shopify"], feeds=[]),
    dict(name="Dialpad", band="Mid-size", aliases=["dialpad"], prefix=["dialpad"], feeds=[["greenhouse", "dialpad"]]),
    dict(name="Cohere", band="Mid-size", aliases=["cohere", "cohere ai"], prefix=[], feeds=[["ashby", "cohere"]]),
    dict(name="1Password", band="Mid-size", aliases=["1password", "agilebits"], prefix=["1password"], feeds=[["ashby", "1password"]]),
    dict(name="Visier", band="Mid-size", aliases=["visier"], prefix=["visier"], feeds=[["ashby", "visier"]]),
    dict(name="GeoComply", band="Mid-size", aliases=["geocomply"], prefix=["geocomply"], feeds=[["lever", "geocomply-2"]]),
    dict(name="Hootsuite", band="Mid-size", aliases=["hootsuite"], prefix=["hootsuite"], feeds=[["greenhouse", "hootsuite"],
         # Dec 8 2026: Hootsuite's Vancouver developer roles are on SmartRecruiters, not Greenhouse
         ["smartrecruiters", "hootsuite"]]),
    dict(name="Kinaxis", band="Mid-size", aliases=["kinaxis"], prefix=["kinaxis"], feeds=[["icims", "careers-kinaxis.icims.com"]]),
    dict(name="Harvey", band="Mid-size", aliases=["harvey", "harvey ai", "counsel ai"], prefix=[], feeds=[["ashby", "harvey"]]),
    dict(name="Lyft", band="Mid-size", aliases=["lyft"], prefix=["lyft"], feeds=[["greenhouse", "lyft"]]),
    dict(name="Wealthsimple", band="Mid-size", aliases=["wealthsimple"], prefix=["wealthsimple"], feeds=[["ashby", "wealthsimple"]]),
    dict(name="Snowflake", band="Mid-size", aliases=["snowflake"], prefix=["snowflake"], feeds=[["ashby", "snowflake"]]),
    dict(name="Stripe", band="Mid-size", aliases=["stripe"], prefix=["stripe"], feeds=[["greenhouse", "stripe"]]),
    dict(name="MongoDB", band="Mid-size", aliases=["mongodb"], prefix=["mongodb"], feeds=[["greenhouse", "mongodb"]]),
    dict(name="Sentry", band="Mid-size", aliases=["sentry", "sentry io", "functional software"], prefix=[], feeds=[["ashby", "sentry"]]),
    dict(name="BCI", band="Mid-size", aliases=["bci", "british columbia investment management",
                                               "bc investment management", "bci investment management"],
         prefix=["british columbia investment management"], feeds=[]),
    dict(name="Nutanix", band="Mid-size", aliases=["nutanix"], prefix=["nutanix"], feeds=[["jobvite", "nutanix"]]),
    dict(name="Waabi", band="Mid-size", aliases=["waabi", "waabi innovation"], prefix=["waabi"], feeds=[["lever", "waabi"]]),
    dict(name="Presto Phoenix", band="Mid-size", aliases=["presto phoenix", "presto automation"],
         prefix=["presto phoenix"], feeds=[]),
    dict(name="F5", band="Mid-size", aliases=["f5", "f5 networks"], prefix=["f5 networks"], feeds=[["workday", "ffive.wd5.myworkdayjobs.com", "ffive", "f5jobs"]]),
    # ---- Startup
    dict(name="FluidAI Medical", band="Startup", aliases=["fluidai", "fluidai medical", "fluid ai medical",
                                                         "fluid ai"], prefix=["fluidai"], feeds=[["rippling", "fluidai-medical-careers"]]),
]

# -------------------------------------------------------------------------------- Canadian employers
# Added Nov 18 2026 to get more Canadian roles. NOT target companies: no ⭐ on the phone, and only
# their Canadian postings are kept. These are employers that show up in the Canadian rows of
# job_queue.xlsx without being on the target list, and each feed below is the exact careers system
# their own application links in the sheet point to (so no guessed endpoints). Polled the same way
# as the targets, so a new posting lands within the hour instead of waiting for a repo.
# CIBC, Sun Life, CAE, SOTI, TMX and Ciena were left out on purpose: they're on Workday, which
# refuses GitHub's runners (see WORKDAY_* below), so their postings still come via LinkedIn,
# Indeed and the repos.
CANADA_EMPLOYERS = [
    dict(name="Tenstorrent", aliases=["tenstorrent"], prefix=["tenstorrent"],
         feeds=[["greenhouse", "tenstorrentuniversity"], ["greenhouse", "tenstorrent"]]),
    dict(name="Equitable Bank", aliases=["equitable bank", "eq bank", "eqbank"], prefix=["equitable bank"],
         feeds=[["lever", "eqbank"]]),
    dict(name="Magnet Forensics", aliases=["magnet forensics"], prefix=["magnet forensics"],
         feeds=[["lever", "magnetforensics"]]),
    dict(name="Kepler Communications", aliases=["kepler communications", "kepler"], prefix=["kepler communications"],
         feeds=[["lever", "kepler"]]),
    # ---- BC employers, added Dec 4 2026 (more Vancouver roles). Every feed below was checked by
    # hand that day: the board exists and lists Canadian postings. Small BC companies that post
    # co-ops mostly on their own boards and rarely on LinkedIn.
    dict(name="Later", aliases=["later"], prefix=[], feeds=[["greenhouse", "later"]]),
    dict(name="ProCogia", aliases=["procogia"], prefix=["procogia"], feeds=[["greenhouse", "procogia"]]),
    dict(name="D2L", aliases=["d2l", "desire2learn"], prefix=["d2l"], feeds=[["greenhouse", "d2l"]]),
    dict(name="Moment Energy", aliases=["moment energy"], prefix=["moment energy"], feeds=[["greenhouse", "momentenergy"]]),
    dict(name="Roblox", aliases=["roblox"], prefix=["roblox"], feeds=[["greenhouse", "roblox"]]),
    dict(name="AbCellera", aliases=["abcellera", "abcellera biologics"], prefix=["abcellera"], feeds=[["greenhouse", "abcellera"]]),
    dict(name="Unbounce", aliases=["unbounce"], prefix=["unbounce"], feeds=[["greenhouse", "unbounce"]]),
    dict(name="Workstream", aliases=["workstream"], prefix=[], feeds=[["greenhouse", "workstream"]]),
    dict(name="Tailscale", aliases=["tailscale"], prefix=["tailscale"], feeds=[["greenhouse", "tailscale"]]),
    dict(name="Fours", aliases=["fours"], prefix=[], feeds=[["ashby", "fours"]]),
    dict(name="OpusClip", aliases=["opusclip", "opus clip"], prefix=["opusclip"], feeds=[["ashby", "opusclip"]]),
    dict(name="Jane App", aliases=["jane app", "jane software", "jane"], prefix=["jane app"], feeds=[["ashby", "jane"]]),
    dict(name="Klue", aliases=["klue"], prefix=["klue"], feeds=[["ashby", "klue"]]),
    dict(name="Procurify", aliases=["procurify"], prefix=["procurify"], feeds=[["ashby", "procurify"]]),
    dict(name="Thinkific", aliases=["thinkific"], prefix=["thinkific"], feeds=[["ashby", "thinkific"]]),
    dict(name="Trulioo", aliases=["trulioo"], prefix=["trulioo"], feeds=[["ashby", "trulioo"]]),
    dict(name="Kabam", aliases=["kabam", "kabam games"], prefix=["kabam"], feeds=[["lever", "kabam"]]),
    dict(name="Xradar", aliases=["xradar"], prefix=["xradar"], feeds=[["bamboohr", "xradar"]]),
    dict(name="SSI", aliases=["ssi", "schneider electric ssi", "ssi corporate"], prefix=[], feeds=[["bamboohr", "ssicorporate"]]),
    dict(name="Critical Environment Technologies", aliases=["critical environment technologies", "cetci"],
         prefix=["critical environment technologies"], feeds=[["bamboohr", "cetci"]]),
    # Dec 4 2026 (evening): more Canadian employers with BC or large Canadian teams, boards checked
    # by hand that day.
    dict(name="Jobber", aliases=["jobber"], prefix=["jobber"], feeds=[["ashby", "jobber"]]),
    dict(name="Benevity", aliases=["benevity"], prefix=["benevity"], feeds=[["ashby", "benevity"]]),
    dict(name="Neo Financial", aliases=["neo financial", "neo"], prefix=["neo financial"], feeds=[["ashby", "neofinancial"]]),
    dict(name="Hopper", aliases=["hopper"], prefix=[], feeds=[["ashby", "hopper"]]),
    dict(name="Float", aliases=["float", "float financial"], prefix=["float financial"], feeds=[["ashby", "float"]]),
    dict(name="Clearco", aliases=["clearco"], prefix=["clearco"], feeds=[["ashby", "clearco"]]),
    dict(name="AlayaCare", aliases=["alayacare"], prefix=["alayacare"], feeds=[["greenhouse", "alayacare"]]),
    dict(name="Geotab", aliases=["geotab"], prefix=["geotab"], feeds=[["greenhouse", "geotab"]]),
    dict(name="League", aliases=["league", "league inc"], prefix=[], feeds=[["greenhouse", "leagueinc"]]),
    dict(name="Questrade", aliases=["questrade", "questrade financial group"], prefix=["questrade"], feeds=[["greenhouse", "questrade"]]),
    dict(name="StackAdapt", aliases=["stackadapt"], prefix=["stackadapt"], feeds=[["greenhouse", "stackadapt"]]),
    # ---- Dec 8 2026: BC expansion. Found by probe_bc.py on GitHub's runners: each board answered
    # and either lists BC/Canadian postings now, or is the company's own (name-checked) board with
    # nothing open yet. Small BC companies post co-ops on their own boards and almost nowhere else.
    # Canadian postings only, like every entry in this list.
    # BC software / startups
    dict(name="Rivian and Volkswagen Group Technologies", aliases=["rivian and volkswagen group technologies",
         "rivianvw tech", "rivian vw", "rivian and volkswagen group"], prefix=["rivian and volkswagen"],
         feeds=[["ashby", "rivianvw.tech"]]),
    dict(name="Wayve", aliases=["wayve"], prefix=["wayve"], feeds=[["ashby", "wayve"]]),
    dict(name="CorePlan", aliases=["coreplan"], prefix=["coreplan"], feeds=[["ashby", "coreplan"]]),
    dict(name="Remarcable", aliases=["remarcable"], prefix=["remarcable"], feeds=[["ashby", "remarcable-inc"]]),
    dict(name="FISPAN", aliases=["fispan"], prefix=["fispan"], feeds=[["bamboohr", "fispan"]]),
    dict(name="Eventbase", aliases=["eventbase"], prefix=["eventbase"], feeds=[["bamboohr", "eventbase"]]),
    dict(name="Pixieset", aliases=["pixieset"], prefix=["pixieset"], feeds=[["breezy", "pixieset"]]),
    dict(name="LayerZero Labs", aliases=["layerzero", "layerzero labs"], prefix=["layerzero"],
         feeds=[["greenhouse", "layerzerolabs"]]),
    dict(name="Nexthop.ai", aliases=["nexthop", "nexthop ai"], prefix=["nexthop"], feeds=[["bamboohr", "nexthopai"]]),
    dict(name="Spring Financial", aliases=["spring financial"], prefix=["spring financial"],
         feeds=[["bamboohr", "springfinancial"]]),
    dict(name="Spare Labs", aliases=["spare", "spare labs", "spare technologies"], prefix=["spare labs"],
         feeds=[["ashby", "spare"]]),
    dict(name="Mojio", aliases=["mojio"], prefix=["mojio"], feeds=[["greenhouse", "mojio"]]),
    dict(name="Alida", aliases=["alida"], prefix=["alida"], feeds=[["workable", "alida"]]),
    dict(name="ActiveState", aliases=["activestate"], prefix=["activestate"], feeds=[["workable", "activestate"]]),
    dict(name="Article", aliases=["article", "article com"], prefix=[], feeds=[["workable", "article"]]),
    dict(name="Certn", aliases=["certn"], prefix=["certn"], feeds=[["workable", "certn"]]),
    dict(name="Wishpond", aliases=["wishpond"], prefix=["wishpond"], feeds=[["lever", "wishpond"]]),
    dict(name="Sophos", aliases=["sophos"], prefix=["sophos"], feeds=[["ashby", "sophos"]]),
    dict(name="Motive", aliases=["motive", "motive technologies"], prefix=["motive technologies"],
         feeds=[["greenhouse", "gomotive"]]),
    # BC robotics, cleantech, biotech, hardware (software / data co-ops)
    dict(name="Apera AI", aliases=["apera ai", "apera"], prefix=["apera"], feeds=[["bamboohr", "aperaai"]]),
    dict(name="Novarc Technologies", aliases=["novarc", "novarc technologies"], prefix=["novarc"],
         feeds=[["bamboohr", "novarctech"]]),
    dict(name="Svante", aliases=["svante", "svante technologies"], prefix=["svante"], feeds=[["bamboohr", "svante"]]),
    dict(name="Encepta", aliases=["encepta"], prefix=["encepta"], feeds=[["bamboohr", "encepta"]]),
    dict(name="Aspect Biosystems", aliases=["aspect biosystems"], prefix=["aspect biosystems"],
         feeds=[["greenhouse", "aspectbiosystems"]]),
    dict(name="Xenon Pharmaceuticals", aliases=["xenon pharmaceuticals", "xenon"], prefix=["xenon pharmaceuticals"],
         feeds=[["ashby", "xenon"]]),
    dict(name="Carbon Engineering", aliases=["carbon engineering"], prefix=["carbon engineering"],
         feeds=[["bamboohr", "carbonengineering"]]),
    dict(name="Clarius Mobile Health", aliases=["clarius", "clarius mobile health"], prefix=["clarius"],
         feeds=[["bamboohr", "clarius"]]),
    dict(name="Saltworks Technologies", aliases=["saltworks", "saltworks technologies"], prefix=["saltworks"],
         feeds=[["bamboohr", "saltworks"]]),
    dict(name="Variational AI", aliases=["variational ai"], prefix=["variational ai"],
         feeds=[["bamboohr", "variationalai"]]),
    # BC games, animation, VFX (tools / pipeline / engine co-ops)
    dict(name="Blackbird Interactive", aliases=["blackbird interactive"], prefix=["blackbird interactive"],
         feeds=[["lever", "blackbirdinteractive"]]),
    dict(name="Relic Entertainment", aliases=["relic entertainment", "relic"], prefix=["relic entertainment"],
         feeds=[["bamboohr", "relicentertainment"]]),
    dict(name="Two Hat", aliases=["two hat", "two hat security"], prefix=["two hat"], feeds=[["bamboohr", "twohat"]]),
    dict(name="Sony Pictures Imageworks", aliases=["sony pictures imageworks", "imageworks"],
         prefix=["sony pictures imageworks"], feeds=[["greenhouse", "sonypicturesimageworks"]]),
    dict(name="Image Engine", aliases=["image engine", "image engine design"], prefix=["image engine"],
         feeds=[["bamboohr", "imageengine"]]),
    dict(name="Atomic Cartoons", aliases=["atomic cartoons"], prefix=["atomic cartoons"],
         feeds=[["greenhouse", "atomiccartoons"]]),
    dict(name="Bardel Entertainment", aliases=["bardel", "bardel entertainment"], prefix=["bardel"],
         feeds=[["workable", "bardel-entertainment"]]),
    dict(name="Thunderbird Entertainment", aliases=["thunderbird entertainment"], prefix=["thunderbird entertainment"],
         feeds=[["bamboohr", "thunderbirdentertainment"]]),
    dict(name="Framestore", aliases=["framestore"], prefix=["framestore"], feeds=[["recruitee", "framestore"]]),
    # BC retail / consumer with in-house tech teams
    dict(name="Arc'teryx", aliases=["arc teryx", "arcteryx", "arc teryx equipment"], prefix=["arc teryx"],
         feeds=[["lever", "arcteryx.com"]]),
    # Other Canadian tech with Canadian intern / co-op hiring
    dict(name="Faire", aliases=["faire", "faire wholesale"], prefix=["faire wholesale"], feeds=[["greenhouse", "faire"]]),
    dict(name="AppDirect", aliases=["appdirect"], prefix=["appdirect"], feeds=[["greenhouse", "appdirect"]]),
    dict(name="Lightspeed", aliases=["lightspeed", "lightspeed commerce", "lightspeed hq"], prefix=["lightspeed commerce"],
         feeds=[["ashby", "lightspeedhq"]]),
    dict(name="Wave", aliases=["wave", "wave financial", "wave hq"], prefix=["wave financial"],
         feeds=[["lever", "waveapps"]]),
    dict(name="Coconut Software", aliases=["coconut software"], prefix=["coconut software"],
         feeds=[["greenhouse", "coconutsoftware"]]),
    dict(name="Rewind", aliases=["rewind"], prefix=[], feeds=[["ashby", "rewind"]]),
    # Round 2 (same day)
    dict(name="Brex", aliases=["brex"], prefix=["brex"], feeds=[["greenhouse", "brex"]]),
    dict(name="Skybox Labs", aliases=["skybox labs", "skyboxlabs"], prefix=["skybox labs"],
         feeds=[["lever", "skyboxlabs"]]),
    dict(name="Tantalus Systems", aliases=["tantalus", "tantalus systems"], prefix=["tantalus systems"],
         feeds=[["bamboohr", "tantalussystems"]]),
    dict(name="PayByPhone", aliases=["paybyphone", "pay by phone"], prefix=["paybyphone"],
         feeds=[["bamboohr", "paybyphone"]]),
    dict(name="IUGO Mobile Entertainment", aliases=["iugo", "iugo mobile", "iugo mobile entertainment"],
         prefix=["iugo"], feeds=[["bamboohr", "iugo"]]),
    dict(name="FuseFX", aliases=["fusefx", "fuse fx"], prefix=["fusefx"], feeds=[["smartrecruiters", "fusefx"]]),
    dict(name="Diligent", aliases=["diligent", "diligent corporation", "galvanize"], prefix=["diligent corporation"],
         feeds=[["greenhouse", "diligentcorporation"]]),
    dict(name="Nexii", aliases=["nexii", "nexii building solutions"], prefix=["nexii"], feeds=[["bamboohr", "nexii"]]),
    dict(name="Vivid Machines", aliases=["vivid machines"], prefix=["vivid machines"],
         feeds=[["bamboohr", "vividmachines"]]),
    dict(name="Nintendo", aliases=["nintendo", "nintendo of canada", "next level games"], prefix=["nintendo"],
         feeds=[["greenhouse", "nintendo"]]),
    dict(name="Digital Extremes", aliases=["digital extremes"], prefix=["digital extremes"],
         feeds=[["greenhouse", "digitalextremes"]]),
    dict(name="WildBrain", aliases=["wildbrain"], prefix=["wildbrain"], feeds=[["smartrecruiters", "wildbrain"]]),
    dict(name="ThoughtExchange", aliases=["thoughtexchange", "thought exchange"], prefix=["thoughtexchange"],
         feeds=[["greenhouse", "thoughtexchange"]]),
    # Dec 9 2026: companies csjobs.ca posted that no watcher source covered (TechInsights Ottawa
    # software co-ops, Citco Toronto SWE intern, Hammond Power Solutions Guelph software/AI co-ops).
    dict(name="TechInsights", aliases=["techinsights", "tech insights"], prefix=["techinsights"],
         feeds=[["jazzhr", "techinsights"]]),
    dict(name="Citco", aliases=["citco", "the citco group", "citco group"], prefix=["citco"],
         feeds=[["oracle", "fa-euxc-saasfaprod1.fa.ocs.oraclecloud.com", "CX_1"]]),
    dict(name="Hammond Power Solutions", aliases=["hammond power solutions", "hammond power", "hps"],
         prefix=["hammond power"],
         feeds=[["ultipro", "https://recruiting.ultipro.ca/HAM5000HAMM/JobBoard/d886e470-2a21-498f-9532-54d7b09cb302"]]),
]
for _c in CANADA_EMPLOYERS:
    _c.update(band="Canadian employer", canada_only=True)

SUFFIXES = {"inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co", "company",
            "canada", "usa", "us", "technologies", "technology", "group", "plc", "ulc", "lp", "the"}


def _norm(text):
    text = html.unescape(str(text or "")).lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def _core(company):
    words = _norm(company).split()
    while words and words[-1] in SUFFIXES:
        words.pop()
    while words and words[0] == "the":
        words.pop(0)
    return " ".join(words)


_INDEX = []
for _t in TARGETS:
    for a in _t["aliases"]:
        _INDEX.append((_norm(a), False, _t))
    for a in _t["prefix"]:
        _INDEX.append((_norm(a), True, _t))


_CA_INDEX = []
for _t in CANADA_EMPLOYERS:
    for a in _t["aliases"]:
        _CA_INDEX.append((_norm(a), False, _t))
    for a in _t["prefix"]:
        _CA_INDEX.append((_norm(a), True, _t))


def _match(company, index):
    names = {n for n in (_norm(company), _core(company)) if n}   # "Royal Bank of Canada" needs the full form
    for alias, prefix, t in index:
        for n in names:
            if n == alias or (prefix and n.startswith(alias + " ")):
                return t
    return None


def is_target(company):
    """The target dict for this company name, or None. Target companies only (these get the ⭐)."""
    return _match(company, _INDEX)


def canonical(company):
    """The target OR Canadian-employer dict for this company name, or None. Used for duplicate
    keys, so LinkedIn's "EQ Bank" and the careers feed's "Equitable Bank" count as one job."""
    return _match(company, _INDEX) or _match(company, _CA_INDEX)


def polled():
    """Every company whose own careers feed is polled: targets first, then Canadian employers."""
    return [t for t in TARGETS + CANADA_EMPLOYERS if t["feeds"]]


# -------------------------------------------------------------------------------- feed readers
# Each returns a list of {"company", "role", "location", "link", "jd"} for EVERY posting the
# feed shows (the watcher's normal intern/SWE/location filter runs afterwards).

def _get(url, **kw):
    r = HTTP.get(url, timeout=TIMEOUT, **kw)
    r.raise_for_status()
    return r


def _text(s):
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", str(s or ""))
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h\d>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"[ \t]+", " ", s).strip()


def f_bamboohr(slug):
    """BambooHR careers pages (small BC companies: Xradar, SSI, CETCI). Added Dec 4 2026."""
    d = _get(f"https://{slug}.bamboohr.com/careers/list", headers={"Accept": "application/json"}).json()
    out = []
    for j in d.get("result", []):
        loc = j.get("location") or {}
        place = ", ".join(x for x in (loc.get("city"), loc.get("state")) if x)
        if j.get("isRemote"):
            place = (place + "; Remote").strip("; ")
        out.append(dict(role=j.get("jobOpeningName", ""), location=place,
                        link=f"https://{slug}.bamboohr.com/careers/{j.get('id')}", jd=""))
    return out


def f_greenhouse(slug):
    d = _get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs").json()
    # absolute_url is often the company's own site (databricks.com, stripe.com/jobs?gh_jid=),
    # which the JD fetcher can't read; jd_src points it at Greenhouse's own copy instead.
    return [dict(role=j.get("title", ""), location=(j.get("location") or {}).get("name", ""),
                 link=j.get("absolute_url", ""), jd="",
                 jd_src=f"https://job-boards.greenhouse.io/{slug}/jobs/{j.get('id')}") for j in d.get("jobs", [])]


def f_lever(slug):
    d = _get(f"https://api.lever.co/v0/postings/{slug}?mode=json").json()
    out = []
    for j in d:
        cat = j.get("categories") or {}
        locs = cat.get("allLocations") or [cat.get("location", "")]
        out.append(dict(role=j.get("text", ""), location="; ".join(x for x in locs if x),
                        link=j.get("hostedUrl", ""), jd=j.get("descriptionPlain", "") or ""))
    return out


def f_ashby(slug):
    d = _get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}").json()
    out = []
    for j in d.get("jobs", []):
        locs = [j.get("location", "")] + [x.get("location", "") for x in j.get("secondaryLocations") or []]
        if j.get("isRemote") and "remote" not in " ".join(locs).lower():
            locs.append("Remote")
        out.append(dict(role=j.get("title", ""), location="; ".join(x for x in locs if x),
                        link=j.get("jobUrl", ""), jd=j.get("descriptionPlain", "") or ""))
    return out


# Workday and GitHub Actions (Nov 2026): every Workday tenant (TD, BMO, Manulife, RBC, Capital
# One, Autodesk, Expedia, F5, Motorola) answers HTTP 429 to GitHub's runners, even one request at
# a time, from about Nov 15 on. That is Workday refusing this traffic, so the watcher respects it
# rather than working around it: Workday requests go one at a time, WORKDAY_GAP_SEC apart, and the
# first 429 stops ALL Workday polling for the run (WorkdayBlocked). The watcher then only tries
# Workday again every WORKDAY_RETRY_HOURS (watcher.py), and those companies' postings keep coming
# through LinkedIn, Indeed and the repos.
WORKDAY_GAP_SEC = 1.5
_WD_LOCK = threading.Lock()
_wd_state = {"last": 0.0, "blocked": None}   # blocked: reason string once Workday said no this run


class WorkdayBlocked(Exception):
    pass


def workday_skip(reason):
    """Don't contact Workday at all this run (the watcher's cool-down after a block)."""
    _wd_state["blocked"] = reason


def workday_blocked():
    return _wd_state["blocked"]


def _workday_post(api, body):
    with _WD_LOCK:
        if _wd_state["blocked"]:
            raise WorkdayBlocked(_wd_state["blocked"])
        wait = _wd_state["last"] + WORKDAY_GAP_SEC - time.time()
        if wait > 0:
            time.sleep(wait)
        try:
            r = HTTP.post(api, json=body, timeout=TIMEOUT,
                          headers={"Accept": "application/json", "Content-Type": "application/json"})
        finally:
            _wd_state["last"] = time.time()
        if r.status_code == 429:
            _wd_state["blocked"] = f"Workday answered HTTP 429 ({api.split('/wday/')[0]})"
            raise WorkdayBlocked(_wd_state["blocked"])
    r.raise_for_status()
    return r


def _workday_get(url):
    """GET through the same gate as _workday_post (one at a time, WORKDAY_GAP_SEC apart, the
    first 429 stops all Workday traffic for the run). Used for JD fetches. Added Dec 4 2026: JD
    fetches used to bypass the gate and kept hitting Workday while it was refusing us."""
    with _WD_LOCK:
        if _wd_state["blocked"]:
            raise WorkdayBlocked(_wd_state["blocked"])
        wait = _wd_state["last"] + WORKDAY_GAP_SEC - time.time()
        if wait > 0:
            time.sleep(wait)
        try:
            r = HTTP.get(url, timeout=TIMEOUT, headers={"Accept": "application/json"})
        finally:
            _wd_state["last"] = time.time()
        if r.status_code == 429:
            _wd_state["blocked"] = f"Workday answered HTTP 429 ({url.split('/wday/')[0]})"
            raise WorkdayBlocked(_wd_state["blocked"])
    r.raise_for_status()
    return r


def f_workday(host, tenant, site):
    """Workday's own JSON search API (what the careers page itself calls)."""
    out, seen = [], set()
    api = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    for term in SEARCH_TERMS:
        for offset in (0, 20, 40):
            r = _workday_post(api, {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": term})
            posts = r.json().get("jobPostings", [])
            for p in posts:
                path = p.get("externalPath", "")
                if not path or path in seen:
                    continue
                seen.add(path)
                out.append(dict(role=p.get("title", ""), location=p.get("locationsText", ""),
                                link=f"https://{host}/en-US/{site}{path}", jd=""))
            if len(posts) < 20:
                break
    return out


def f_rmk(host):
    """SAP SuccessFactors career sites (jobs.sap.com, jobs.scotiabank.com, ...) publish an RSS feed."""
    out, seen = [], set()
    for term in SEARCH_TERMS:
        xml = _get(f"https://{host}/services/rss/job/?locale=en_US&keywords={quote(term)}").text
        for item in re.findall(r"(?is)<item>(.*?)</item>", xml):
            title = _text((re.search(r"(?is)<title>(.*?)</title>", item) or [None, ""])[1]
                          .replace("<![CDATA[", "").replace("]]>", ""))
            link = _text((re.search(r"(?is)<link>(.*?)</link>", item) or [None, ""])[1])
            if not link or link in seen:
                continue
            seen.add(link)
            # titles look like "Software Developer Co-op (Vancouver, BC, CA, V6B 0A1)"
            m = re.match(r"(.*?)\s*\(([^()]*)\)\s*$", title)
            role, loc = (m.group(1), m.group(2)) if m else (title, "")
            desc = (re.search(r"(?is)<description>(.*?)</description>", item) or [None, ""])[1]
            out.append(dict(role=role, location=loc, link=link,
                            jd=_text(desc.replace("<![CDATA[", "").replace("]]>", ""))))
    return out


def f_amazon():
    out, seen = [], set()
    for country in ("CAN", "USA"):
        url = ("https://www.amazon.jobs/en/search.json?base_query=intern&result_limit=100&sort=recent"
               f"&normalized_country_code%5B%5D={country}")
        for j in _get(url, headers={"Accept": "application/json"}).json().get("jobs", []):
            path = j.get("job_path", "")
            if not path or path in seen:
                continue
            seen.add(path)
            out.append(dict(role=j.get("title", ""),
                            location=j.get("normalized_location") or j.get("location", ""),
                            link="https://www.amazon.jobs" + path,
                            jd=_text(j.get("description", "") + "\n" + j.get("basic_qualifications", ""))))
    return out


def f_microsoft():
    """Microsoft careers (Eightfold PCSX search API)."""
    out, seen = [], set()
    for term in ("intern", "internship"):
        for start in (0, 10, 20, 30):
            d = _get("https://apply.careers.microsoft.com/api/pcsx/search",
                     params={"domain": "microsoft.com", "query": term, "start": start,
                             "sort_by": "timestamp"},
                     headers={"Accept": "application/json"}).json()
            pos = (d.get("data") or {}).get("positions") or d.get("positions") or []
            for p in pos:
                pid = str(p.get("id") or p.get("displayJobId") or "")
                if not pid or pid in seen:
                    continue
                seen.add(pid)
                locs = p.get("locations") or p.get("standardizedLocations") or []
                link = p.get("positionUrl") or f"/careers/job/{pid}"
                out.append(dict(role=p.get("name", ""), location="; ".join(map(str, locs)),
                                link=urljoin("https://apply.careers.microsoft.com", link), jd=""))
            if len(pos) < 10:
                break
    return out


def f_atlassian():
    d = _get("https://www.atlassian.com/endpoint/careers/listings",
             headers={"Accept": "application/json"}).json()
    out = []
    for j in d if isinstance(d, list) else d.get("listings", []):
        locs = j.get("locations") or []
        portal = (j.get("portalJobPost") or {}).get("portalUrl") or ""
        link = portal or f"https://www.atlassian.com/company/careers/details/{j.get('id', '')}"
        out.append(dict(role=j.get("title", ""), location="; ".join(map(str, locs)), link=link,
                        jd=_text(j.get("overview", "") + "\n" + j.get("responsibilities", "")
                                 + "\n" + j.get("qualifications", ""))))
    return out


def f_jobvite(company):
    out, seen = [], set()
    for term in SEARCH_TERMS:
        page = _get(f"https://jobs.jobvite.com/{company}/search?q={quote(term)}").text
        for row in re.findall(r"(?is)<tr[^>]*>(.*?)</tr>", page):
            a = re.search(r'(?is)<a[^>]+href="([^"]*/job/[^"]+)"[^>]*>(.*?)</a>', row)
            if not a:
                continue
            link = urljoin("https://jobs.jobvite.com", html.unescape(a.group(1)))
            if link in seen:
                continue
            seen.add(link)
            loc = re.search(r'(?is)class="[^"]*jv-job-list-location[^"]*"[^>]*>(.*?)</td>', row)
            out.append(dict(role=_text(a.group(2)), location=_text(loc.group(1)) if loc else "",
                            link=link, jd=""))
    return out


def f_icims(host):
    out, seen = [], set()
    for term in SEARCH_TERMS:
        page = _get(f"https://{host}/jobs/search?ss=1&searchKeyword={quote(term)}&in_iframe=1").text
        for block in re.split(r'(?i)<div[^>]+class="[^"]*\brow\b', page):
            a = re.search(r'(?is)<a[^>]+href="(https?://[^"]+/jobs/\d+/[^"]+/job[^"]*)"[^>]*>(.*?)</a>', block)
            if not a:
                continue
            link = html.unescape(a.group(1)).split("?")[0]
            if link in seen:
                continue
            seen.add(link)
            title = re.sub(r"(?is)^.*?<h\d[^>]*>(.*?)</h\d>.*$", r"\1", a.group(2))
            loc = re.search(r'(?is)(?:Location|header left)[^<]*</[^>]+>\s*<[^>]+>\s*([^<]{3,80})<', block)
            out.append(dict(role=_text(title), location=_text(loc.group(1)) if loc else "", link=link, jd=""))
    return out


def f_rippling(slug):
    page = _get(f"https://ats.rippling.com/{slug}/jobs").text
    m = re.search(r'(?s)<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page)
    out = []
    if not m:
        return out
    stack = [json.loads(m.group(1))]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if node.get("name") and (node.get("url") or node.get("uuid")) and ("workLocation" in node
                                                                                 or "locations" in node):
                locs = node.get("locations") or [node.get("workLocation")]
                loc = "; ".join((x.get("name") if isinstance(x, dict) else str(x)) for x in locs if x)
                link = node.get("url") or f"https://ats.rippling.com/{slug}/jobs/{node['uuid']}"
                out.append(dict(role=node["name"], location=loc, link=link, jd=""))
            else:
                stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return out


def f_radancy(host):
    """Radancy (TMP) career sites, e.g. jobs.intuit.com: a JSON endpoint that returns result HTML."""
    out, seen = [], set()
    for term in SEARCH_TERMS:
        d = _get(f"https://{host}/search-jobs/results",
                 params={"ActiveFacetID": 0, "CurrentPage": 1, "RecordsPerPage": 100, "Keywords": term,
                         "SearchResultsModuleName": "Search Results", "SearchFiltersModuleName": "Search Filters",
                         "SortCriteria": 0, "SortDirection": 0, "SearchType": 5, "ResultsType": 0},
                 headers={"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}).json()
        for li in re.findall(r"(?is)<li[^>]*>(.*?)</li>", d.get("results", "")):
            a = re.search(r'(?is)<a[^>]+href="(/job/[^"]+)"', li)
            if not a or a.group(1) in seen:
                continue
            seen.add(a.group(1))
            t = re.search(r"(?is)<h2[^>]*>(.*?)</h2>", li)
            loc = re.search(r'(?is)class="[^"]*job-location[^"]*"[^>]*>(.*?)</span>', li)
            out.append(dict(role=_text(t.group(1)) if t else "", location=_text(loc.group(1)) if loc else "",
                            link=f"https://{host}{a.group(1)}", jd=""))
    return out


def f_avature(host):
    """Avature career sites (jobs.ea.com): server-rendered search results."""
    out, seen = [], set()
    for term in SEARCH_TERMS:
        page = _get(f"https://{host}/en_US/careers/SearchJobs/{quote(term)}?jobRecordsPerPage=50").text
        for m in re.finditer(r'(?is)<a[^>]+href="(https?://[^"]+/careers/JobDetail/[^"]+)"[^>]*>(.*?)</a>', page):
            link = html.unescape(m.group(1)).split("?")[0]
            title = _text(m.group(2))
            if link in seen or not title:
                continue
            seen.add(link)
            tail = page[m.end():m.end() + 1500]
            loc = re.search(r'(?is)class="[^"]*list-item-location[^"]*"[^>]*>(.*?)</', tail)
            out.append(dict(role=title, location=_text(loc.group(1)) if loc else "", link=link, jd=""))
    return out


def f_google():
    """Google careers results pages; titles come from the job-link slugs."""
    out, seen = [], set()
    for loc in ("Canada", "United States"):
        page = _get("https://www.google.com/about/careers/applications/jobs/results",
                    params={"q": "intern", "location": loc, "target_level": "INTERN_AND_APPRENTICE"}).text
        for m in re.finditer(r'href="(jobs/results/(\d+)-([a-z0-9-]+))', page):
            if m.group(2) in seen:
                continue
            seen.add(m.group(2))
            out.append(dict(role=m.group(3).replace("-", " ").title(), location=loc,
                            link="https://www.google.com/about/careers/applications/" + m.group(1), jd=""))
    return out


# Dec 8 2026: four more boards that small BC companies use. All free public JSON, no keys.
# Each posting's link is the employer's own page, which jd_fetch.py already knows how to read
# (Workable and SmartRecruiters directly, Recruitee and Breezy through their job-posting data).

def f_workable(slug):
    d = _get(f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true").json()
    out = []
    for j in d.get("jobs", []):
        place = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
        if j.get("telecommuting"):
            place = (place + "; Remote").strip("; ")
        link = j.get("url") or j.get("shortlink") or f"https://apply.workable.com/{slug}/j/{j.get('shortcode')}/"
        out.append(dict(role=j.get("title", ""), location=place, link=link, jd=_text(j.get("description", ""))))
    return out


def f_recruitee(slug):
    d = _get(f"https://{slug}.recruitee.com/api/offers/").json()
    out = []
    for o in d.get("offers", []):
        place = o.get("location") or ", ".join(x for x in (o.get("city"), o.get("country")) if x)
        if o.get("remote"):
            place = (place + "; Remote").strip("; ")
        out.append(dict(role=o.get("title", ""), location=place, link=o.get("careers_url", ""),
                        jd=_text((o.get("description") or "") + "\n" + (o.get("requirements") or ""))))
    return out


def f_breezy(slug):
    d = _get(f"https://{slug}.breezy.hr/json").json()
    out = []
    for j in d if isinstance(d, list) else []:
        loc = j.get("location") or {}
        place = loc.get("name") or ", ".join(x for x in (loc.get("city"), (loc.get("country") or {}).get("name")) if x)
        if loc.get("is_remote"):
            place = (place + "; Remote").strip("; ")
        out.append(dict(role=j.get("name", ""), location=place, link=j.get("url", ""), jd=""))
    return out


def f_smartrecruiters(company):
    d = _get(f"https://api.smartrecruiters.com/v1/companies/{company}/postings?limit=100").json()
    out = []
    for j in d.get("content", []):
        loc = j.get("location") or {}
        place = ", ".join(x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x)
        if loc.get("remote"):
            place = (place + "; Remote").strip("; ")
        out.append(dict(role=j.get("name", ""), location=place,
                        link=f"https://jobs.smartrecruiters.com/{company}/{j.get('id')}", jd=""))
    return out


def f_jazzhr(sub):
    """JazzHR boards ({sub}.applytojob.com/apply), e.g. TechInsights. Added Dec 9 2026."""
    page = _get(f"https://{sub}.applytojob.com/apply").text
    out, seen = [], set()
    for li in re.split(r'(?i)<li[^>]*class="[^"]*list-group-item', page)[1:]:
        a = re.search(r'(?is)<a[^>]+href="(https://[^"]+/apply/[A-Za-z0-9]+/[^"]+)"[^>]*>(.*?)</a>', li)
        if not a or a.group(1) in seen:
            continue
        seen.add(a.group(1))
        loc = re.search(r"(?is)fa-map-marker[^>]*>\s*</i>(.*?)</li>", li)
        out.append(dict(role=_text(a.group(2)), location=_text(loc.group(1)) if loc else "", link=a.group(1), jd=""))
    return out


def f_oracle(host, site):
    """Oracle Recruiting Cloud (CandidateExperience) public job search, e.g. Citco. Added Dec 9 2026."""
    out, seen = [], set()
    for term in SEARCH_TERMS:
        d = _get(f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
                 f"&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={site},"
                 f"keyword=%22{quote(term)}%22,limit=200").json()   # quoted, relevance order: sorting by date ignores the keyword
        for it in d.get("items", []):
            for r in it.get("requisitionList", []):
                link = f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{r.get('Id')}"
                if link in seen:
                    continue
                seen.add(link)
                out.append(dict(role=r.get("Title", ""), location=r.get("PrimaryLocation", ""), link=link, jd=""))
    return out


def f_ultipro(base):
    """UKG / UltiPro job boards (recruiting.ultipro.ca/.../JobBoard/<id>), e.g. Hammond Power
    Solutions. Added Dec 9 2026."""
    base = base.rstrip("/")
    body = {"opportunitySearch": {"Top": 200, "Skip": 0, "QueryString": "",
                                  "OrderBy": [{"Value": "postedDateDesc", "PropertyName": "PostedDate", "Ascending": False}],
                                  "Filters": [{"t": "TermsSearchFilterDto", "fieldName": n, "extra": None, "values": []}
                                              for n in (4, 5, 6)]},
            "matchCriteria": {"PreferredJobs": [], "Educations": [], "LicenseAndCertifications": [], "Skills": [],
                              "hasNoLicenses": False, "SkippedSkills": []}}
    r = HTTP.post(f"{base}/JobBoardView/LoadSearchResults", json=body, timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    for o in r.json().get("opportunities", []):
        locs = o.get("Locations") or []
        a = (locs[0].get("Address") or {}) if locs else {}
        place = ", ".join(x for x in (a.get("City"), (a.get("State") or {}).get("Code"), (a.get("Country") or {}).get("Code")) if x)
        out.append(dict(role=o.get("Title", ""), location=place,
                        link=f"{base}/OpportunityDetail?opportunityId={o.get('Id')}", jd=""))
    return out


READERS = {
    "greenhouse": f_greenhouse, "lever": f_lever, "ashby": f_ashby, "workday": f_workday,
    "rmk": f_rmk, "amazon": f_amazon, "microsoft": f_microsoft, "atlassian": f_atlassian,
    "jobvite": f_jobvite, "icims": f_icims, "rippling": f_rippling, "radancy": f_radancy,
    "avature": f_avature, "google": f_google, "bamboohr": f_bamboohr,
    "workable": f_workable, "recruitee": f_recruitee, "breezy": f_breezy, "smartrecruiters": f_smartrecruiters,
    "jazzhr": f_jazzhr, "oracle": f_oracle, "ultipro": f_ultipro,
}


def read_feed(feed):
    """feed = ["greenhouse", "stripe"] or ["workday", host, tenant, site] etc."""
    kind, *args = feed
    return READERS[kind](*args)


def fetch_target(t):
    """Every posting on this company's own careers feed(s), tagged with the company's name."""
    jobs = []
    for feed in t["feeds"]:
        for j in read_feed(feed):
            if j.get("role") and j.get("link"):
                j["company"] = t["name"]
                jobs.append(j)
    return jobs
