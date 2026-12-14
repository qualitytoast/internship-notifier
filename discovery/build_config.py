"""Build config/companies.yaml from discovery: companies_seed.yaml + results/<key>.json + the overrides below.

    .venv/bin/python discovery/build_config.py

Run once after discovery; afterwards config/companies.yaml is the file you edit (and `internwatch add`
appends to it). Re-running regenerates it from discovery, so hand edits made since would be lost.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SEED = yaml.safe_load((ROOT / "discovery" / "companies_seed.yaml").read_text())["companies"]
RESULTS = {p.stem: json.loads(p.read_text()) for p in sorted((ROOT / "discovery" / "results").glob("*.json"))}

# discovery's "custom:<name>" recommendations → the checker that implements them
CHECKER_MAP = {
    "custom:recruiterbox": "recruiterbox", "custom:jobvite": "jobvite", "custom:ashby-hosted": "ashby",
    "custom:shopify-careers": "shopify", "custom:epic-careers": "epic-careers", "custom:talentbrew_sitemap": "talentbrew",
    "custom:ebay": "multi", "custom:panw": "multi", "custom:hubspot": "multi", "custom:amazon": "amazon", "custom:apple": "apple", "custom:uber": "uber",
    "custom:citadel": "citadel", "custom:wordpress_sitemap": "citadel", "custom:citadel-careers": "citadel",
}

# Bookmarks that include Canada (or "North America"): watch Canada too for these companies.
US_CA = {"microsoft", "uber", "procore", "general-motors", "salesforce", "veeva", "autodesk", "stripe"}

ALIASES = {
    "sig": ["Susquehanna International Group", "Susquehanna", "SIG", "Susquehanna International Group (SIG)"],
    "hudson-river-trading": ["HRT"], "imc": ["IMC", "IMC Financial Markets"], "jane-street": ["Jane Street Capital"],
    "two-sigma": ["Two Sigma Investments"], "epic-systems": ["Epic", "Epic Systems"], "block": ["Square", "Cash App", "Afterpay", "TIDAL"],
    "meta": ["Facebook"], "google": ["Alphabet", "YouTube", "DeepMind", "Google DeepMind"],
    "amazon": ["Amazon Web Services", "AWS", "Amazon.com"], "coreweave": ["Weights & Biases", "Weights and Biases"],
    "grubhub": ["Grubhub"], "american-family": ["AmFam", "American Family"], "general-motors": ["GM"],
    "chan-zuckerberg": ["CZI", "Chan Zuckerberg Biohub", "Biohub"], "fidelity": ["Fidelity", "Fidelity Investments"],
    "john-deere": ["Deere", "Deere & Company"], "scale-ai": ["Scale"], "mistral-ai": ["Mistral"], "c3-ai": ["C3.ai", "C3 AI"],
    "xai": ["X.AI"], "together-ai": ["Together"], "ccc": ["CCC"], "capstone": ["Capstone"],
    "point72": ["Cubist Systematic Strategies", "Point72 Asset Management"], "voleon": ["Voleon"], "dv-trading": ["DV Group"],
    "radix": ["Radix"], "wolverine": ["Wolverine"], "squarepoint": ["Squarepoint"], "xtx-markets": ["XTX"],
    "walleye": ["Walleye"], "aqr": ["AQR Capital Management"], "graviton": ["Graviton"], "jump-trading": ["Jump"],
    "voloridge": ["Voloridge"], "transmarket-group": ["TMG"], "gts": ["Global Trading Systems"],
    "electronic-arts": ["EA"], "hugging-face": ["HuggingFace"], "liberty-mutual": ["Liberty Mutual Insurance"],
    "booking": ["Booking Holdings"], "expedia": ["Expedia"], "pitchbook": ["PitchBook Data"], "veeva": ["Veeva"],
    "rocket": ["Rocket Mortgage", "Rocket"], "unity": ["Unity Technologies"], "temporal": ["Temporal Technologies"],
    "bloomberg": ["Bloomberg LP"], "procore": ["Procore Technologies"], "akamai": ["Akamai Technologies"],
    "dell": ["Dell"], "capital-one": ["Capital One"], "paypal": ["Venmo"], "citadel-securities": [],
    "nvidia": ["Nvidia"], "t-mobile": ["TMobile"], "palo-alto-networks": [], "applied-intuition": [],
    "akuna-capital": ["Akuna"], "peak6": ["PEAK6 Investments"], "old-mission": ["Old Mission"],
    "tower-research": ["Tower Research"], "millennium": ["Millennium"],
    "headlands": ["Headlands Tech Holdings", "Headlands Tech"], "virtu": ["Virtu"],
    "trexquant": ["Trexquant Investment"], "schonfeld": ["Schonfeld Strategic Advisors"],
    "castleton-commodities": ["Castleton Commodities"],
    "de-shaw": ["DE Shaw", "D. E. Shaw & Co."],
    "ibm": ["International Business Machines"],
    # added in November 2026 (round: added)
    "zscaler": ["Symmetry Systems"],
    "superhuman": ["Grammarly"],
    "netic": ["Cybernetic Labs"],
    "glossgenius": ["Genius AI"],
    "rivian-vw": ["Rivian and Volkswagen Group Technologies"],
    "comcast": ["NBCUniversal"],
    "verizon": ["Verizon Communications"],
    "cox": ["Cox"],
    "snap": ["Snapchat"],
    "synchrony": ["Synchrony Financial"],
    "walmart": ["Walmart"],
    "hp": ["Hewlett Packard", "Hewlett Packard (HP)", "HP IQ"],
    "jpmorgan-chase": ["JP Morgan Chase"],
    "hilton": ["Hilton Worldwide"],
    "unitedhealth-group": ["Optum", "UnitedHealthcare"],
    "ice": ["NYSE", "ICE"],
    "navy-federal": ["Navy Federal"],
}

# Freshman/sophomore program names that can appear in a posting title without a student word (UNDERCLASSMEN.md
# lists every program found and where it is posted). Generic markers (sophomore, discovery program, …) are in
# config/filters.yaml; these are each company's own program names.
PROGRAM_KEYWORDS: dict[str, list[str]] = {
    "nvidia": ["ignite"],
    "microsoft": ["explore"],
    "google": ["student training in engineering", "associate software developer"],
    "meta": ["meta university"],
    "amazon": ["propel"],
    "uber": ["uber star"],
    "duolingo": ["thrive"],
    "capital-one": ["teip", "first gen focus"],
    "salesforce": ["tech launchpad"],
    "paypal": ["career academy"],
    "goldman-sachs": ["possibilities", "emerging leaders"],
    "citadel": ["discover citadel", "launch"],
    "citadel-securities": ["discover citadel", "ignite"],
    "citadel-securities-programs": ["discover citadel", "ignite", "spark", "software engineering forum"],
    "jane-street": ["fttp", "jsip", "insight", "focus", "bridge"],
    "two-sigma": ["mentor connect"],
    "hudson-river-trading": ["witti", "women in trading"],
    "five-rings": ["link"],
    "liberty-mutual": ["claim your career"],
    "linkedin": ["first play"],
    "electronic-arts": ["pathfinder"],
    "imc": ["launchpad"],
    "voloridge": ["ascend program"],
    "jane-street-programs": ["fttp", "jsip", "insight", "focus", "bridge"],
    "goldman-sachs-programs": ["possibilities", "emerging leaders"],
    # research internships titled without a student word ("PhD Researcher, AI Research")
    "autodesk": ["phd researcher"],
    # Apex Fintech Solutions' interns, a PEAK6 company ("2026 AFS Technology Fintern - Software Engineering")
    "peak6": ["fintern"],
    # added in November 2026: program titles with no student word (candidates/underclassmen_research.md)
    "hartford": ["early immersion program"],
    "usaa": ["accelerate program"],
    "verizon": ["sprinternship"],
    "citi": ["d1 athlete development program"],
    "jpmorgan-chase": ["fellowship program"],
    # Ford's "<role> - Early Career Program, Advanced EV" postings are 6-month roles for current BS/MS students
    # (checked 2026-11-20), not the new-grad programs the phrase means elsewhere (filters.yaml new_grad)
    "ford": ["early career program"],
}

# Hand-tuned settings on top of discovery (each comes from a discovery note).
OVERRIDES: dict[str, dict] = {
    # a capped Workday site split by location takes ~500 requests (Capital One passes 2,000 jobs soon); a posting
    # without a link counts once against the whole site, not again in each location's search (10 Nov 2026)
    "capital-one": {"timeout_minutes": 20, "settings": {"host": "capitalone.wd12.myworkdayjobs.com",
                                                        "tenant": "capitalone", "site": "Capital_One",
                                                        "unlinked_once": True}},
    # CoreWeave folded its Weights & Biases board into the main one on 9 Nov 2026: the 7 postings moved there with
    # their ids, and the board answers 404 (notes/coreweave.md)
    "coreweave": {"settings": {"boards": ["coreweave", "coreweaveu", "coreweaveca", "coreweaveapac"]}, "verified": {
        "feed": "GET https://boards-api.greenhouse.io/v1/boards/{coreweave,coreweaveu,coreweaveca,coreweaveapac}/jobs"}},
    "microsoft": {"big": True, "timeout_minutes": 30, "settings": {
        "host": "apply.careers.microsoft.com", "domain": "microsoft.com", "api": "pcsx", "min_interval": 3.0,
        "quick_queries": [{"filter_employment_type": "internship"}, {"filter_seniority": "Intern"}],
        "count_tolerance": 0.05}},  # Microsoft re-dates postings all day; a 13-minute walk drifts (see notes)
    "nvidia": {"big": True, "timeout_minutes": 30, "settings": {"host": "jobs.nvidia.com", "domain": "nvidia.com",
               "api": "pcsx", "min_interval": 3.0, "quick_queries": [{"filter_job_type": "intern (fixed term)"}],
               "count_tolerance": 0.05}},
    "two-sigma": {"settings": {"list_url": "https://careers.twosigma.com/careers/OpenRoles/", "page_size": 10,
                               "fields": ["location", "department", "employment_type"]}},
    # Bloomberg Industry Group (Bloomberg Law, Tax and Government; owned by Bloomberg) posts on a Workday site of its
    # own, which Boardsweep linked on 15 Nov 2026 with an Engineering Intern on it (65 jobs, 2 interns). Read second,
    # so the Avature site's job ids stay as they were.
    "bloomberg": {"checker": "multi", "settings": {
        "match_urls": ["//bloomberg.wd1.myworkdayjobs.com/"],
        "sources": [
            {"checker": "avature", "settings": {
                "list_url": "https://bloomberg.avature.net/careers/SearchJobs/", "page_size": 12,
                "fields": {"location": ".list-item-location"},
                "total_regex": r'list-controls__text__legend"\s+aria-label="(\d+) results"',
                "second_order": "jobSort=schemaField_3_270_3&jobSortDirection=ASC"}},
            {"checker": "workday", "settings": {"host": "bloomberg.wd1.myworkdayjobs.com", "tenant": "bloomberg",
                                                "site": "Bloombergindustrygroup_External_Career_Site"}}]},
        "verified": {"feed": "GET https://bloomberg.avature.net/careers/SearchJobs/ + POST "
                             "https://bloomberg.wd1.myworkdayjobs.com/wday/cxs/bloomberg/"
                             "Bloombergindustrygroup_External_Career_Site/jobs",
                     "explained": "Bloomberg's Avature site (the careers page's 337 on 15 Nov 2026) plus Bloomberg Industry Group's Workday site (65)"}},
    "synopsys": {"big": True, "timeout_minutes": 10, "settings": {
        "list_url": "https://synopsys.avature.net/careers/SearchJobs/", "page_size": 6,
        "fields": {"employment_type": ".list-item-hireType", "posted": ".list-item-posted"},
        "total_regex": r'list-controls__text__legend"\s+aria-label="(\d+) results"',
        "newest_first_query": "jobSort=postedDate&jobSortDirection=DESC"}},
    "electronic-arts": {"settings": {"list_url": "https://jobs.ea.com/en_US/careers/Home/", "page_size": 20,
                                     "params": {"jobRecordsPerPage": 20}, "total_regex": r'aria-label="(\d+) results"',
                                     "fields": {"location": "span.list-item-location", "employment_type": "span.list-item-workerType",
                                                "department": "span.list-item-department"}}},
    # Aurora and Deepgram keep internships open but unlisted on Ashby (the posting API leaves them out): read by id
    "aurora": {"verified": {"explained":
        "the unlisted internships (watch_ids) are read by id besides the listed postings; 2 Ashby-only postings are "
        "second postings of jobs already on aurora.tech"},
               "settings": {"board": "aurora-operations-inc", "learn_ids": True, "watch_ids": [
        "06daa269-c02b-43a4-88b8-b57a3ba335ef", "12284cdf-e79a-41be-a74f-2c6511f85874",
        "8bd8b0b9-143a-400d-97d0-b3f70d9ee868", "9969d1ef-4498-402f-9afe-68a970934f7c"]}},
    "deepgram": {"settings": {"board": "deepgram", "learn_ids": True,
                              "watch_ids": ["dc8693b5-72ce-4ca3-ab15-9c8434d35da1"]}},
    # Dell takes internships out of its search while they still take applications (ApplyWhenNotPostedFlag)
    "dell": {"settings": {"host": "enterpriseplatform.dell.com", "site": "CX_1001",
                          "job_url": "https://enterpriseplatform.dell.com/hcmUI/CandidateExperience/en/sites/careers/job/{id}",
                          "learn_ids": True, "watch_ids": ["297770", "299057", "299054", "298782"],
                          "match_urls": ["iawmqy.fa.ocs.oraclecloud.com"]}},
    # second boards and sites found by the October 2026 audit (twins of an earlier board's postings are skipped)
    "duolingo": {"settings": {"boards": ["duolingo", "duolingounirecruitment"], "dedupe_requisitions": "across_boards"}},
    "optiver": {"settings": {"boards": ["optiverus", "optiverprivate"]}, "verified": {"explained":
        "optiver.com lists the optiverus board; the unadvertised optiverprivate board is read too"}},
    "jump-trading": {"settings": {"boards": ["jumptrading", "jumpcrypto"]}},
    "millennium": {"checker": "multi", "verified": {"explained":
        "the main search on career.mlp.com; the internships are only in the campus microsite (microsite=campus-site), "
        "read as a second source"}, "settings": {"dedupe": True, "match_urls": ["career.mlp.com"], "sources": [
            {"checker": "eightfold", "settings": {"host": "career.mlp.com", "domain": "mlp.com", "api": "v2"}},
            {"checker": "eightfold", "settings": {"host": "career.mlp.com", "domain": "mlp.com", "api": "v2",
                                                  "params": {"microsite": "campus-site"}}}]}},
    "fidelity": {"checker": "multi", "verified": {"explained":
        "jobs.fidelity.com lists only the FidelityCareers site; the unlinked 'targeted' site (most student postings) "
        "is read too"}, "settings": {"dedupe": True, "match_urls": ["/recruiting/fmr/"], "sources": [
            {"checker": "workday", "settings": {"host": "wd1.myworkdaysite.com", "tenant": "fmr", "site": "FidelityCareers"}},
            {"checker": "workday", "settings": {"host": "wd1.myworkdaysite.com", "tenant": "fmr", "site": "targeted"}}]}},
    "wolfram": {"settings": {"client_id": 42716,
                             "job_url": "https://www.wolfram.com/company/careers/opportunities/#op-{id}-{slug}"}},
    "nutanix": {"settings": {"company_id": "qKr9VfwZ", "slug": "nutanix",
                             "job_url": "https://careers.nutanix.com/en/jobs/{requisitionid}/{slug}/"}},
    "intuit": {"settings": {"sitemap_url": "https://jobs.intuit.com/sitemap.xml", "org_id": 27595, "detail_limit": 40}},
    "ebay": {"checker": "multi", "settings": {"sources": [
        {"checker": "phenom", "settings": {"base_url": "https://jobs.ebayinc.com", "ref_num": "EBAEBAUS", "lang": "en_us",
                                           "country": "us", "page_id": "page15",
                                           "all_fields": ["remote", "country", "state", "category"],
                                           "job_path": "/us/en/job/{jobId}"}},
        {"checker": "ripplematch", "settings": {"company_id": 865}}]}},
    # Workday's robots.txt for this tenant disallows the HTML site (/panwexternalcareers/) but not the CXS JSON
    # API, the only complete source (the Radancy front drops every intern posting); see notes/palo-alto-networks.md
    # plus the unlinked hidden Workday site the October 2026 audit found (its twins of main-site postings are skipped),
    # renamed from hidden-private-pawn-temp-gateway-147258369 on 2026-12-11 (the old name answers 404)
    "palo-alto-networks": {"checker": "multi", "verified": {"explained":
        "Workday is complete: Radancy drops ~111 postings incl.; the unlinked hidden Workday site is read too"},
        "settings": {"dedupe": True, "sources": [
        {"checker": "workday", "settings": {"host": "paloaltonetworks.wd5.myworkdayjobs.com",
                                            "tenant": "paloaltonetworks", "site": "panwexternalcareers"}},
        {"checker": "ripplematch", "settings": {"company_id": 676}},
        {"checker": "workday", "settings": {"host": "paloaltonetworks.wd5.myworkdayjobs.com",
                                            "tenant": "paloaltonetworks", "site": "v3d8g2l6s9y4x1m7"}}]}},
    # the board answers 404 (switched off); the instabase checker also watches the careers page for a move
    "instabase": {"checker": "instabase", "settings": {"board": "instabase", "missing_ok": True,
                                                       "page": "https://www.instabase.com/careers/jobs"}},
    "c3-ai": {"settings": {"boards": ["c3iot", "c3ascend"], "dedupe_requisitions": True}},
    "salesforce": {"settings": {"host": "salesforce.wd12.myworkdayjobs.com", "tenant": "salesforce",
                                                    "sites": ["External_Career_Site", "Futureforce_Internships"],
                                                    "min_interval": 5.0}, "timeout_minutes": 15},
    "t-mobile": {"big": True, "timeout_minutes": 15},
    # added in November 2026: its three Workday sites take 6 minutes (352 s on 2026-11-13), close to the 8 allowed
    "bank-of-america": {"timeout_minutes": 10},
    # linkedin.com disallows all crawlers, but LinkedIn's hiring account on SmartRecruiters has a public career page
    # whose robots.txt allows reading (found in an open list of employer job boards). linkedin.com is never fetched.
    "linkedin": {"checker": "smartrecruiters", "status": "active", "settings": {"company": "LinkedIn3"},
                 "verified": {"feed": "careers.smartrecruiters.com/LinkedIn3", "explained":
                              "LinkedIn's SmartRecruiters career page; linkedin.com, which also lists its jobs, disallows "
                              "all crawlers, so the two can't be compared"}},
    # Phenom copies backed by the real hiring system as the first source (fresher, and either keeps working alone)
    "rocket": {"checker": "multi", "settings": {"dedupe": True, "sources": [
        {"checker": "workday", "settings": {"host": "quickenloans.wd5.myworkdayjobs.com", "tenant": "quickenloans",
                                            "site": "rocket_careers"}},
        {"checker": "phenom", "settings": {"base_url": "https://careers.rocket.com", "ref_num": "RCARCAUS",
                                           "lang": "en_us", "country": "us", "job_path": "/us/en/job/{jobSeqNo}/{slug}"}}]}},
    "yelp": {"checker": "multi", "settings": {"dedupe": True, "sources": [
        {"checker": "icims", "settings": {"portal": "https://uscareers-yelp.icims.com"}},
        {"checker": "phenom", "settings": {"base_url": "https://www.yelp.careers", "ref_num": "YELPUS", "lang": "en_us",
                                           "country": "us", "job_path": "/us/en/job/{jobId}/{slug}"}}]}},
    "autodesk": {"checker": "multi", "verified": {"explained":
        "union of both systems: Workday's 347 postings plus the 88 requisitions only on Eightfold; the Eightfold "
        "careers page (jobs.autodesk.com) shows 386"}, "settings": {"dedupe": True, "sources": [
        {"checker": "workday", "settings": {"host": "autodesk.wd1.myworkdayjobs.com", "tenant": "autodesk", "sites": ["uni", "Ext"]}},
        {"checker": "eightfold", "settings": {"host": "jobs.autodesk.com", "domain": "autodesk.com", "api": "pcsx",
                                              "min_interval": 2.5, "count_tolerance": 0.04}}]}},
    # Campus boards next to the main Greenhouse board (found by probing <board>campus, <board>students, …);
    # the careers pages list only the main board. Toast's and Twilio's are empty between seasons.
    # Klaviyo also lists every posting on an Ashby board since November 2026 (151 of 151 on 10 Nov), a move
    # under way: read second, its copies of Greenhouse postings dropped as twins, so a role posted only there is seen
    "klaviyo": {"checker": "multi", "settings": {
        "dedupe_titles": True, "twin_ids": True,
        "match_urls": ["greenhouse.io/klaviyo/", "greenhouse.io/embed/job_app?for=klaviyo", "greenhouse.io/klaviyocampus/",
                       "greenhouse.io/embed/job_app?for=klaviyocampus", "ashbyhq.com/f40d14d9-07f4-403d-802b-37453deccf0a/"],
        "sources": [
            {"checker": "greenhouse", "settings": {"boards": ["klaviyo", "klaviyocampus"], "missing_ok": True}},
            {"checker": "ashby", "settings": {"board": "f40d14d9-07f4-403d-802b-37453deccf0a"}}]}, "verified": {
        "feed": "GET https://boards-api.greenhouse.io/v1/boards/{klaviyo,klaviyocampus}/jobs + "
                "GET https://api.ashbyhq.com/posting-api/job-board/f40d14d9-07f4-403d-802b-37453deccf0a", "explained":
        "the careers page lists the main board (159); internships and co-ops are on a second board, klaviyocampus"}},
    # Nasdaq left Workday for Greenhouse on 6-7 Dec 2026: both Workday sites answer S22 "permission denied" and redirect
    # to Workday's maintenance page; 119 of the board's 124 postings carry the Workday requisition numbers. The Workday
    # host stays a match_url so SimplifyJobs rows that still link old Workday postings remain Nasdaq's (8 Dec 2026)
    "nasdaq": {"checker": "greenhouse",
               "settings": {"board": "nasdaq", "match_urls": ["nasdaq.wd1.myworkdayjobs.com"]},
               "verified": {"page_total": None, "feed": "GET https://boards-api.greenhouse.io/v1/boards/nasdaq/jobs",
                            "explained": "Nasdaq moved its postings from Workday to this Greenhouse board on 6-7 Dec "
                                         "2026; its careers page refuses scripts, so it can't be counted"}},
    # American Family posted its only Summer 2027 Software Engineering intern (R39666) on the hidden AmFam-Private
    # site, which the daily parallel read had watched since Oct 24 (11 Dec 2026)
    "american-family": {"settings": {"host": "amfam.wd1.myworkdayjobs.com", "tenant": "amfam",
                                     "sites": ["AmFamGroupInternCareers", "Careers", "AmFam-Private"]}},
    # Copart's main site lists a few postings without a link: up to 6 are skipped quietly (9 Dec 2026)
    "copart": {"settings": {"dedupe": True, "twin_ids": True, "match_urls": ["copart.wd12.myworkdayjobs.com"], "sources": [
        {"checker": "workday", "settings": {"host": "copart.wd12.myworkdayjobs.com", "tenant": "copart", "site": "Copart",
                                            "unlinked_ok": 6}},
        {"checker": "workday", "settings": {"host": "copart.wd12.myworkdayjobs.com", "tenant": "copart",
                                            "site": "NPACareers"}}]}},
    # Walmart's Non-WorkdayInternal list changes order while it is paged, so a read skips some postings: from 10 Dec 2026
    # most mornings came up short and the whole site was dropped. A short read is read once more (14 Dec 2026)
    "walmart": {"settings": {"dedupe": True, "twin_ids": True, "match_urls": ["walmart.wd504.myworkdayjobs.com"], "sources": [
        {"checker": "workday", "settings": {"host": "walmart.wd504.myworkdayjobs.com", "tenant": "walmart",
                                            "facets": {"jobFamily": ["e83ebdbd2a0a017e7530ee5947e9e0c3"]},
                                            "past_total": True, "unlinked_ok": 50, "site": "WalmartExternal"}},
        {"checker": "workday", "settings": {"host": "walmart.wd504.myworkdayjobs.com", "tenant": "walmart", "pack": True,
                                            "split_first": True, "past_total": True, "unlinked_ok": 50,
                                            "rewalk": 1, "site": "Non-WorkdayInternal"}}]}},
    # Smartsheet's 2027 internships are only on two side boards SimplifyJobs links to (8 Dec 2026): 5 SWE/PM interns
    # on smartsheetjobads and smartsheetur, none on the main board
    "smartsheet": {"settings": {"boards": ["smartsheet", "smartsheetjobads", "smartsheetur"], "missing_ok": True},
                   "verified": {"feed": "GET https://boards-api.greenhouse.io/v1/boards/{smartsheet,smartsheetjobads,smartsheetur}/jobs",
                                "explained": "the careers page lists the main board; the internships are on smartsheetjobads "
                                             "and smartsheetur"}},
    "toast": {"settings": {"boards": ["toast", "toastcampus"], "missing_ok": True},
              "verified": {"feed": "GET https://boards-api.greenhouse.io/v1/boards/{toast,toastcampus}/jobs"}},
    "twilio": {"settings": {"boards": ["twilio", "twiliostudents"], "missing_ok": True},
               "verified": {"feed": "GET https://boards-api.greenhouse.io/v1/boards/{twilio,twiliostudents}/jobs"}},
    # Expedia posts some roles (2027 internships among them) only on a second Workday site, "private", which
    # SimplifyJobs links to; robots.txt allows it. A second source keeps the public site's job ids unchanged.
    "expedia": {"checker": "multi", "verified": {
        "feed": "POST https://expedia.wd108.myworkdayjobs.com/wday/cxs/expedia/{search,private}/jobs", "explained":
        "public Workday site 'search' (the careers page's 166) plus the postings only on the Workday site 'private'"},
        "settings": {"dedupe": True, "sources": [
            {"checker": "workday", "settings": {"host": "expedia.wd108.myworkdayjobs.com", "tenant": "expedia", "site": "search"}},
            {"checker": "workday", "settings": {"host": "expedia.wd108.myworkdayjobs.com", "tenant": "expedia", "site": "private"}}]}},
    "hubspot": {"checker": "multi", "settings": {"sources": [
        {"checker": "hubspot", "settings": {}}, {"checker": "ripplematch", "settings": {"company_id": 708}}]}},
    # Rockwell posts some co-ops and internships only on RippleMatch (found by checking every company's RippleMatch
    # page); many others are on both, so a RippleMatch role with a Workday role's title is skipped.
    "rockwell-automation": {"checker": "multi", "verified": {"explained":
        "both Workday career sites plus the co-ops and internships Rockwell posts only on RippleMatch"},
        "settings": {"dedupe": True, "dedupe_titles": True, "sources": [
            {"checker": "workday", "settings": {"host": "rockwellautomation.wd1.myworkdayjobs.com",
                                                "tenant": "rockwellautomation",
                                                "sites": ["External_Rockwell_Automation",
                                                          "External-Rockwell-Automation-Early-Careers"]}},
            {"checker": "ripplematch", "settings": {"company_id": 671}}]}},
    # Plaid posts its student roles (the Summer 2027 SWE internship) only on RippleMatch, linked from its careers page
    "plaid": {"checker": "multi", "verified": {"explained":
        "Ashby board (no student roles) plus the student roles Plaid posts only on RippleMatch"}, "settings": {"sources": [
        {"checker": "ashby", "settings": {"board": "plaid"}}, {"checker": "ripplematch", "settings": {"company_id": 718}}]}},
    # Boards the third-party lists link that the careers pages don't, found by the October 2026 board audit. Akuna's
    # holds school-specific copies of its internships, Flow Traders' a Spring 2027 co-op, Visa's most of its interns
    # abroad and its apprentices; Virtu's and Apex's (a PEAK6 company) have posted internships.
    "flow-traders": {"settings": {"boards": ["flowtraders", "ftsp27co-ops"], "missing_ok": True}, "verified": {
        "explained": "flowtraders.com lists the flowtraders board; the term board ftsp27co-ops is read too"}},
    "akuna-capital": {"settings": {"boards": ["akunacapital", "akunacapitaloci"]}, "verified": {
        "explained": "the careers page lists the akunacapital board; the on-campus board akunacapitaloci is read too"}},
    "virtu": {"settings": {"boards": ["virtu", "virturecruitinghidden"]}, "verified": {
        "explained": "the careers page lists the virtu board; the unadvertised virturecruitinghidden board is read too"}},
    # Boardsweep linked AQR's joblinks board ("Job Links") on 2026-11-24: an MIT Micro-Intern posting (AQR Arbitrage,
    # IAP) that the aqr board doesn't list. A program board that may be switched off between programs, hence missing_ok.
    "aqr": {"settings": {"boards": ["aqr", "joblinks"], "missing_ok": True}, "verified": {
        "explained": "the careers page lists the aqr board; the program board joblinks (MIT Micro-Intern) is read too"}},
    "visa": {"settings": {"host": "visa.wd5.myworkdayjobs.com", "tenant": "visa",
                          "sites": ["Visa", "Visa_Early_Careers", "Visa_Talent_Portal"]}, "verified": {
        "explained": "All 23 internships are on Visa_Early_Careers; the unlinked Visa_Talent_Portal site is read too"}},
    "peak6": {"settings": {"host": "peak6group.wd1.myworkdayjobs.com", "tenant": "peak6group",
                           "sites": ["PEAK6", "CapMan", "apexfintechsolutions"]}, "verified": {
        "explained": "The checker reads 1 job more than careers.peak6.com lists under PEAK6 and PEAK6 Capital Management: "
                     "a role of FOCUS (an insurance brand) posted on the PEAK6 site. The site of its company Apex Fintech "
                     "Solutions is read too."}},
    # RippleMatch lists only MongoDB's Learnathon events today; other companies post student-only roles there
    "mongodb": {"checker": "multi", "verified": {"explained":
        "the Greenhouse board plus MongoDB's RippleMatch page"}, "settings": {
        "match_urls": ["greenhouse.io/mongodb/", "greenhouse.io/embed/job_app?for=mongodb"], "sources": [
            {"checker": "greenhouse", "settings": {"board": "mongodb"}},
            {"checker": "ripplematch", "settings": {"company_id": 825}}]}},
    "apple": {"checker": "apple", "settings": {}, "big": True, "verified": {"page_total": None, "explained":
        "reads the complete student slice (Students team + exact-word searches; 306 rows = 251 postings), grouped "
        "by posting; the whole site is ~6,100 posting x location rows and the page shows only '600+'"}},
    "citadel": {"checker": "citadel", "settings": {"base_url": "https://www.citadel.com", "min_interval": 10.0}},
    "citadel-securities": {"checker": "citadel", "settings": {"base_url": "https://www.citadelsecurities.com",
                                                              "min_interval": 10.0}},
    "citadel-securities-programs": {"verified": {"feed": "GET https://www.citadelsecurities.com/sitemap/page.xml",
        "explained": "Each page below a program page (an application or a region) is one role. The programs page "
                     "blocks scripts, so it can't be counted; 11 = the page sitemap on 2026-11-07."}},
    "wolverine": {"settings": {"subdomain": "wolve", "host": "careers.wolve.com"}},
    "amazon": {"settings": {}, "big": True, "verified": {"page_total": None, "explained":
        "reads the complete student slice (intern/apprentice flags + student business categories + keyword sweep, "
        "~850 jobs, ~650 of them student roles); the site's 22,117 jobs exceed its 10,000-hit search cap and the page "
        "shows no total"}},
}


def clean_settings(checker: str, s: dict) -> dict:
    """Keep only the settings our adapters read (discovery notes add descriptive keys)."""
    s = dict(s or {})
    drop = {"content", "dedupe_by", "loader_key", "list_path", "json_var", "org_slug", "url_template", "id",
            "posted", "snippet", "employment_type_from", "card", "title", "id_from_url", "offset_param",
            "detail_for_location", "newest_first", "detail", "detail_only_new", "title_from", "job_url_regex",
            "total_check_url", "never_fetch_prefix", "use_employment_type_note", "health", "page_size_note"}
    if checker == "jibe":
        drop -= {"use_employment_type"}
    return {k: v for k, v in s.items() if k not in drop}


def first_sentence(text: str) -> str:
    m = re.match(r"(.+?[.;])(\s|$)", text or "")
    return (m.group(1) if m else (text or ""))[:240]


def entry(seed: dict) -> dict | None:
    key = seed["key"]
    res = RESULTS.get(key)
    if res is None:
        return None
    ov = OVERRIDES.get(key, {})
    checker = ov.get("checker") or CHECKER_MAP.get(res.get("checker"), res.get("checker"))
    settings = ov.get("settings") or clean_settings(checker, res.get("settings"))
    urls = [res.get("careers_url")] + [u for u in seed.get("urls", []) if u != res.get("careers_url")]
    e = {"key": key, "name": seed["name"], "category": seed.get("category", "")}
    if ALIASES.get(key):
        e["aliases"] = ALIASES[key]
    e["careers_url"] = [u for u in urls if u][:3]
    e["checker"] = checker
    if settings:
        e["settings"] = settings
    if key in US_CA:
        e["locations"] = ["US", "CA"]
    status = ov.get("status") or ("blocked" if res.get("status") == "blocked" else "active")
    if status != "active":
        e["status"] = status
        e["blocked_reason"] = res.get("blocked_reason") or res.get("notes", "")
        e["fallback"] = res.get("fallback") or "SimplifyJobs cross-check; sign up for the company's own job alerts"
    if PROGRAM_KEYWORDS.get(key):
        e["role_keywords"] = PROGRAM_KEYWORDS[key]
    for k in ("big", "timeout_minutes", "full_scan_hours"):
        if k in ov:
            e[k] = ov[k]
    if res.get("settings", {}).get("big") or res.get("big"):
        e.setdefault("big", True)
    ft, pt = res.get("feed_total"), res.get("page_total")
    ver = {"page_total": pt}
    if isinstance(ft, int) and isinstance(pt, int) and ft != pt and res.get("status") == "verified":
        ver["explained"] = first_sentence(res.get("notes", ""))
    ver.update(ov.get("verified") or {})
    e["verified"] = ver
    if seed.get("round"):  # a company added in November 2026: checked after the others (README, Internals)
        e["round"] = seed["round"]
    return e


def build() -> tuple[str, list[str]]:
    """config/companies.yaml's text as discovery would write it, and the seed keys with no discovery result yet."""
    out, missing = [], []
    for seed in SEED:
        e = entry(seed)
        if e is None:
            missing.append(seed["key"])
            continue
        out.append(e)
        # discovery found a second, separate employer behind this bookmark (e.g. Capstone DC vs Capstone)
        for extra in RESULTS[seed["key"]].get("additional_entries") or []:
            RESULTS[extra["key"]] = {**extra, "status": extra.get("status", "verified")}
            sub = entry({"key": extra["key"], "name": extra["name"], "category": "other",
                         "urls": [u for u in seed.get("urls", []) if extra.get("settings", {}).get("host", "~") in u]})
            if sub:
                out.append(sub)
    header = ("# Every company InternWatch watches. One entry per company; see README.md, 'Adding a company'.\n"
              "#   key, name, category      identity (category 'quant' makes generic titles count as quant roles)\n"
              "#   careers_url              official careers page first (health emails link it), then your bookmarks\n"
              "#   checker + settings       which adapter reads the site, and how (src/internwatch/adapters, checkers)\n"
              "#   locations                countries to match (default from filters.yaml: US)\n"
              "#   status: blocked          not polled (automated access disallowed); covered by the SimplifyJobs cross-check\n"
              "#   role_keywords            the company's freshman/sophomore program names (NVIDIA Ignite …): student roles\n"
              "#   big: true                huge site: newest-first quick scans every poll, a full scan once a day\n"
              "#   verified                 discovery evidence: the careers page's own job count (and why it differs)\n")
    text = yaml.safe_dump({"companies": out}, sort_keys=False, allow_unicode=True, width=130, default_flow_style=None)
    return header + text, missing


def main() -> None:
    text, missing = build()
    (ROOT / "config" / "companies.yaml").write_text(text)
    print(f"wrote {text.count(chr(10) + '- key: ')} companies; no discovery result yet for {len(missing)}: {' '.join(missing)}")


if __name__ == "__main__":
    main()
