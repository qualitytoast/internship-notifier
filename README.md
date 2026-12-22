# InternWatch

Watches 432 companies' careers sites (431 polled; Wayfair blocked: its site refuses automated clients; 235 of them
added in November and December 2026 and checked in the added round, see Internals) through their
hiring systems' official feeds and emails new internships that pass `config/filters.yaml`. Python 3.12+,
httpx, SQLite. Per-company checkers and evidence: COVERAGE.md. Freshman/sophomore programs: UNDERCLASSMEN.md.
Rules for changing things: CLAUDE.md.

## Running it
- **In use:** run `.venv/bin/internwatch run --daily` by hand each morning (about 40 min: 38 on 2026-11-19, the
  original companies 21 and the added round 17; the four giant store sites' weekly full reads, 11 to 19 min each,
  are off since 2026-12-13). Every company gets a full scan; failed ones are
  retried once later in the same run. Then ONE email goes out: `[InternWatch] <date>:
  N new: Co (n)…` (or "no new roles"), plus untracked-company roles, every open alert and the coverage table.
  `run --daily --emails-only` sends whatever earlier runs couldn't send, without checking any site.
- **Set up but not in use:**
  - `deploy/install_mac_daily.sh HH:MM`: launchd schedule for `run --daily`.
  - `deploy/deploy.sh`: Oracle ARM server with a systemd timer every 15 min (continuous mode: each company
    polled every 30–60 min with jitter, one email per run with new roles).
  - `docker compose up -d --build`: `internwatch daemon`.
- **What "new" means:** a job ID never seen before, not the posting date. A skipped morning loses only a role
  that was posted and removed in between. A company's first successful check records its open postings as a
  baseline, sent as one "Now watching" summary instead of per-role emails. A posting that didn't match and is
  later edited (new title, location or type) or comes back after being removed is judged again, and emailed if it
  now matches; a match is never taken back. A matching posting is emailed again when its id comes back for a new
  round: open again after at least 14 days closed ("reopened"), or retitled for another term ("new term").
- **Secrets:** `.env` (gitignored; template in `.env.example`) holds SMTP_USER, SMTP_PASSWORD (Gmail app
  password), EMAIL_FROM, HEALTHCHECKS_PING_URL, the R2_* keys and ORACLE_SSH_*. The recipient is `email.to` in
  `config/settings.yaml`. SMTP uses certifi, because python.org Python ships without a CA bundle.

## Running on more than one device (Cloudflare R2)
The database can live in a Cloudflare R2 bucket (free plan; `sync.py`), so any device can run InternWatch. It is on
when `.env` has `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID` and `R2_SECRET_ACCESS_KEY`; without them nothing changes.
- **Each command that changes the database** (`run`, `refilter`, `dismiss`, `reseed`, `report`, `digest`,
  `alert-test`; `daemon` around each run) claims the bucket's lock, downloads the newest copy unless this device
  has it (88 MB compressed, Dec 22), runs on the local file as before, uploads a snapshot (5 s to make, then the
  upload: about 35 s at 20 Mbps), and releases the lock. It uploads after a crash too. `status`, `alerts` and
  `liveness` download the newest copy if this device's is older. The snapshot holds the database, `data/lists`
  and `data/robots`; `data/outbox` and `data/logs` stay on each device. The bucket keeps the newest 7 snapshots,
  one per command that changed the database (`sync.keep` in settings.yaml; free for about 3.5 years at 7).
- **Safe by construction:** a copy built on an older snapshot can never replace a newer one (the upload is refused
  and the changes stay on the device); another device's lock stops a command; when an upload fails the lock stays,
  so no device starts from the older copy, until `internwatch sync push` on the device that has the changes.
- **Setting up:** on the device that has the database, add the three lines to `.env`, run `internwatch sync check`
  and then `internwatch sync push --first` (once). On another device: clone, `python -m venv .venv`, `pip install
  -e .`, Google Chrome, copy `.env` over (never by email); its first command downloads the database. On Windows the
  commands are `.venv\Scripts\internwatch …`.
- **Commands:** `sync status` (this device, the bucket, the lock), `sync check` (the key and the bucket's
  conditional writes), `sync push` (upload what a failed upload left), `sync pull --discard-local` (take the
  bucket's copy, keeping this one as `internwatch.db.discarded-<time>`), `sync pull --snapshot <generation>` (go
  back to an older snapshot, listed by `sync status`: a copy of it is uploaded as the newest generation, so every
  device takes it; this device's copy is kept as `internwatch.db.before-snapshot-<time>`), `sync unlock --force` (when the command
  that took the lock was killed on a device you can't reach; a command killed here is taken over by the next one).

## Emails
- **Subject prefixes:**
  - `[InternWatch]`: new roles and the morning email; also "Now watching …" for the first run and for a newly
    added company.
  - `[InternWatch Digest]`: daily at 8:00 America/Chicago, continuous mode only.
  - `[InternWatch HEALTH]`: problems and possible misses, on the day they first appear.
  - `[InternWatch COVERAGE]`: only on request (`internwatch report`).
- **Each row:** company, title linked to the posting, location, term ("unspecified" if none), posted date,
  field tag, `unsure` tags with the reason, `freshman/sophomore`, "repost", "reopened", "new term", "via Simplify".
- **Already open:** roles that were open before InternWatch could judge them but were never emailed (a
  multi-source company's source read for the first time, or a role matching after `refilter --notify`) come once,
  in their own section after the new ones.
- **More than 50 roles:** the body lists 50 roles at most, new and already-open ones together (the new ones first,
  surest first), so Gmail doesn't clip the email at ~102 KB; every list that doesn't fit is attached whole as
  matching-roles.html and .csv (already-open-roles.html and .csv for the already-open ones).
- **Open alerts:** every alert stays in every morning email until it is resolved or dismissed; see Health alerts.
- **Coverage:** the morning email has one line ("196 of 197 checkers healthy") and attaches the whole table as
  coverage.html.
- **Delivery:** every email is also saved in `data/outbox/`. An email that fails to send is retried on the
  next run, and healthchecks.io is told the run failed.

## Health alerts
- **The list of open alerts** (`src/internwatch/alerts.py`): every alert goes on one list in the database and is
  repeated in every run's morning email, below the new roles, until it is resolved or dismissed. A missed day or a
  failed email can't lose one. New ones are marked NEW and also get a `[InternWatch HEALTH]` email on their first day;
  what was resolved since the last run is listed once.
- **Dismissing:** for what won't resolve on its own (a board that shrank for good, a company that stopped hiring
  interns), `internwatch alerts` lists what is open, `internwatch dismiss 17` stops one and
  `internwatch dismiss --kind "new job site?"` stops a whole type. It stays off until its problem clears; if the
  problem comes back later, that's a new alert. A dismissed `board drop` that falls on to 0 shows as `board empty`.
- **When:** after 2 failed polls in a row; each request is already retried 3 times with 2/6/18 s backoff.
- **Kinds, and what resolves each** (every one can also be dismissed):
  - `error`, `timeout`, `shape` (unexpected response or incomplete pagination; the checker needs fixing), `blocked`
    (robots.txt now disallows the feed; mark the company `status: blocked`): the company's next fully healthy poll.
    A `shape` alert also covers one failing source of a multi-source company.
  - A big site's daily full scan failing: a full scan succeeds.
  - `not checked`: a due company was never processed in two runs in a row (skipped at the run time limit, or storing
    its jobs failed). Resolved when it is processed.
  - `zero`: 0 jobs after a nonzero count. Resolved when jobs come back.
  - `drop`: more than 50% fewer jobs at once, from a count of at least 6. Resolved when the count is back above half
    of what it was. Until then InternWatch works from the lower count, so closed postings keep being recorded, and it
    never says "working again".
  - `slow bleed`: under half the company's highest count of the last 30 days, from at least 6 jobs, when no single poll
    lost enough for `drop`. Once per high. Resolved when the count is back above half of it. Amazon, Apple and Jane
    Street's programs are left out: their lists are mostly student roles and fall every season.
  - `internships vanished`: a company with at least 5 student roles loses 90% of them within 3 polls, seen on two polls
    in a row, while its other jobs stay. Every company gets its own alert. Resolved when student roles are back at half.
    Roles closing one by one at a season's end rarely trip it (tests/test_season.py).
  - `board empty`: one board, Workday site, multi source, Eightfold quick query or student slice (Apple's Internships
    team, Meta's Internship label, Amazon's interns) of a company that reads several lists 0 jobs on two polls in a row
    after listing some, while the company total hardly moves. Resolved when it lists jobs again.
  - `board drop`: such a source lost more than half of at least 6 jobs on two polls in a row. Resolved when it is back
    above half.
  - `board quiet`: no new job id on a board for 45 days, whatever its size, even an empty one. The newest date is the
    latest of the feed's own posting dates and the day InternWatch first saw a job there, because Workday's dates stop
    at "30+ days" and many feeds have none. Resolved when a new job id appears.
  - `burst`: a company with `burst: N` in its settings (Western Digital: 100) lists N or more postings in one read
    that were never stored. Its search reaches only its newest 100, so that many between two reads means older ones
    among them may have gone unread; its keyword sweep (Adapters, `sweep`) runs again on such a read for the student
    roles. Judged on any read that brought jobs, once a day. Only dismissing ends it.
  - `moved?`: each careers page is read once a day (3-minute budget, 8 pages at a time, each host at its own pace;
    the pages read are then compared one by one, oldest first) and the job systems it points at are compared
    with what it named before: a new one that isn't configured, or a configured one it stopped mentioning on two reads
    in a row. An iCIMS portal, an Avature portal (bloomberg.avature.net/careers) and an Eightfold domain each count on
    their own, and links to an Eightfold site count too. A portal the page linked on an earlier look, or that a stored
    posting links, isn't new, and every system a page ever named is remembered, so a page that flips back and forth
    alerts once. A read that fails (5xx, timeout, a missing page) is read again first thing the next morning, every
    morning. A page the site refuses (a bot check, HTTP 400, 401, 403, 406 or 429) gets one retry, then waits a week
    until it answers; a robots.txt block just waits. A page in `liveness.chrome_pages` (79 pages, the checks below
    included, whose site refuses scripts but not Chrome: tested 2026-11-19 and 2026-11-20) is read through Chrome instead
    (`browser=True`, Internals). The first look is a silent baseline. About 193
    of 396 pages name a job system in their HTML; the rest are built in the browser or block scripts. The 66 companies
    whose page refuses scripts (`liveness.blocked`) are left out: the checks below watch them instead. Resolved when
    the system is added to the config or the page stops naming it (two reads in a row), or for a system it stopped
    mentioning, when it names it again or it leaves the config.
  - `new site`: a Workday tenant's robots.txt (already cached by the checks, no request) lists a site that isn't
    configured. Sites on myworkdaysite.com can't be seen this way (its robots.txt answers 422). Resolved when the site
    is configured or leaves robots.txt.
  - `new job site?`: a third-party list links a job system the config doesn't name, for any active company: SimplifyJobs'
    full listings.json, speedyapply, sndsh404, zshah101's board registry, Boardsweep, Trackr or RippleMatch's company
    list, read daily. A first look is never silent: Akuna's second board was missed that way. One alert per company and
    job system, however many lists link it. Mirrors of what is read are named in `liveness.aliases`, and a portal a
    stored posting links is known. Resolved when the system is configured or no list links it any more.
    vanshb03's list can name a company but reveal no board: it links everything through go.vansh.nyc, whose robots.txt
    disallows all readers, so those links are never followed.
  - `possible miss`: SimplifyJobs lists an in-field role at a tracked company that the checker never saw although it
    polled afterwards (90 min grace), or saw but the filters rejected. Not when Simplify's own location is outside the
    company's locations too. Resolved when the checker stores it, it matches, or it closes.
  - `check gone dark`: a daily read, careers pages included, missed three mornings in a row: it failed, or time ran out
    before the run reached it. A day with no run isn't a morning, and two runs in a day are one. A weekly read, or a page
    waiting out a refusal, is reported after 14 days instead. A page that has never answered isn't news, but a list or
    board is. Checked last in a run, so the third miss alerts the same morning. Resolved when it answers.
- **Companies whose careers page can't be read** (`src/internwatch/moves.py`; the 66 in `liveness.blocked`, and
  only those): where else they could start posting. Daily runs, before the emails, within 300 s. Every check runs every
  morning except archive.org's, spread over the week. A failed read comes back the next morning, every morning. Only a
  page that refuses waits a week (asking a site that refuses every day teaches nothing, and Citadel's refused page
  shares a host with its feed); third-party lists, Getro and side boards never wait. archive.org keeps one retry. Every
  check's first look is a silent baseline; `internwatch liveness` shows each check's reads, answer rate and recent alerts.
  - W `new site`: a new hidden site (a Disallow line in robots.txt) on their Workday tenants, or any new site on
    Fidelity's myworkdayjobs.com host and on PitchBook's parent Morningstar.
  - P `moved?`: their careers page, and every WordPress page of CTC, GTS and Liberty Mutual (the page API answers
    where the pages don't), name a job system that isn't configured. An iCIMS portal, an Avature site and an
    Eightfold domain each count on their own. 53 of the 66 careers pages are read through Chrome
    (`liveness.chrome_pages`), and Tower's internships page; ServiceNow's through the run's Chrome (host group
    `servicenow`, since 2026-12-04): the rest refuse even Chrome (AllTrails, Dropbox,
    Fidelity, GM, Nutanix, Pinterest, Uber, Zocdoc) or are closed by robots.txt (Fortinet, Goldman, SAS, ZipRecruiter).
  - P/J/A/Getro `posting elsewhere?`: a job id on one of their pages (CTC's job lists, Tower's internships page), on
    their own job list (the sitemaps of Dropbox, Pinterest, Fidelity, GM, Nutanix, ServiceNow, Uber, American
    Family and PayPal's Eightfold copy; Akuna's job file, through Chrome), in archive.org's copies or in Getro's copy, that
    InternWatch has never stored and that a healthy poll on a later run still doesn't have. Resolved when InternWatch
    stores it or it leaves the place it was seen.
  - A: archive.org's copies of the pages of Coinbase, DoorDash, HRT, Meta, OpenAI, UKG and others (new
    student pages, systems named). Copies older than 45 days, bot-check copies and pages the original site's
    robots.txt disallows are skipped. Most companies' copies come in bursts, so this one is slow.
  - N `new page`: a new student or program page in their sitemaps or WordPress page lists, or a new program in
    Goldman's programs feed (ADP's adp.com sitemap and the page sitemaps of Akuna, Citadel, Citadel Securities, CTC,
    GTS, Liberty Mutual and Tower through Chrome). Only dismissing ends it: nothing can tell when
    you have looked.
  - G `new label`: a new experience or source type in Goldman's job API; a new student team label in Meta's own
    poll (no request). Only dismissing ends it.
  - S `posting elsewhere?`: a role matching your filters on a board next to theirs (CTC's ctccampusboard, Liberty
    Mutual's campus iCIMS, American Family's hidden Workday sites, campus boards, RippleMatch for UKG, Expedia and
    Akuna) that isn't a twin of one InternWatch has. These boards are watched, never stored.
  - Getro `new job site?`: Getro's copy of SeatGeek's or OpenAI's careers page (Accel, Thrive) links a job system the
    config doesn't name.
  - What none of this sees: a place no page, list or archive copy links (a board shared only with schools), and
    postings only on Handshake (it needs a login). Kadoa's quant list mirrors one feed per firm, so it can't reveal
    a new place.
- **Boards read but not stored** (`src/internwatch/watch.py`): every board whose `new job site?` alert you dismissed, and
  the mirrors in `liveness.watch_boards`, so a dead board that wakes up or a mirror with roles of its own can't go
  unnoticed. Daily runs, after the checks above, within `watch_seconds`. `posting elsewhere?` alerts on a job only if it
  passes your filters, isn't stored (by id or requisition id, or by title in a location that also passes your rule) and a
  healthy poll on a later run still doesn't have it, because a mirror can simply post first. There is no baseline: the
  other jobs on these boards fail those rules on every read. Each job alerts once; resolved when it's stored or leaves the
  board. A dismissed board answering 404, 410, 422 or an empty page has nothing today and never goes dark. NVIDIA's Workday
  is read every run for its interns (10 requests) and in full weekly (244); T-Mobile's `alumni` site weekly (87), since it
  has no intern worker type. The four giant store sites of the added round (Walmart, CVS Health, Target, Lowe's: 13,000
  to 20,000 jobs each, nearly all store roles) are read the same way: every morning their student roles as the company's
  own check (an intern job family or worker type, or a search for "intern": 2 to 11 requests). Their whole sites were also
  read once a week as watched boards (660 to 1,030 requests, 11 to 21 minutes each), which alerted on a matching role
  outside the student label; those reads are off since 2026-12-13 (commented out in `liveness.watch_boards`; 12 alerts in
  four weeks, none kept), so such a role now reaches you only if a list InternWatch reads carries it. A weekly read starts only if the time left
  covers its last read. Costco's warehouse site (19,300 jobs, 17,400 of them in its warehouses) is read every morning
  for its other categories and an "intern" search (2 requests) and has no weekly whole read: that is 194 pages at the
  5 s its robots.txt asks for, and the filters reject warehouse and depot roles; its technology jobs are on its IT site,
  read whole. Mirrors that are the same
  feed as a polled one need no read, and `internwatch liveness` lists each watched board and the ones that can't be read
  (robots.txt, or no job list): for those, only a role a list carries can surface.
- **healthchecks.io:** pinged at the start and end of each run, so it alerts if no run happens or a run fails
  (no internet, email failure). Set up the check with Period 1 day and Grace 6 hours and put its URL in
  `HEALTHCHECKS_PING_URL` in `.env`: any gap over 30 hours between finished runs alerts, and so does a run that starts
  and never finishes. `internwatch alert-test` sends a real alert. Nothing above can alert when no run happens.
- **Not seen by any of this:** postings that are open but listed nowhere InternWatch reads: unlisted Ashby
  postings with no known id, postings
  only on Handshake (Veeva's 2027 SWE intern) and program pages that aren't watched (Discover Citadel). For
  Handshake, follow the employers on Handshake itself with its alerts on (Veeva, GTS, UKG, PitchBook).

## Matching (config/filters.yaml; try `internwatch test-filters "<title>" --location "<loc>"`)
- **Role:**
  - Counts: a student word (intern, co-op, apprentice, student, summer analyst, winternship…); the hiring
    system's intern flag; freshman/sophomore markers (sophomore, first-year, discovery/insight/explore
    program, career prep…) unless the title has a staff word; per-company `role_keywords` (NVIDIA "ignite"…).
  - Counts but tagged unsure: "Class of 2028–2030"; weak hints (campus, university, early talent, fellowship).
  - Rejected: new-grad/full-time roles, and staff jobs about internships.
- **Term:**
  - Matches: Spring/Summer/Fall 2027–2028, or a bare 2027/2028 in the title. Winter 2027/2028 is unsure.
  - A missing term never rejects. Another term in the title (Summer 2026) rejects; terms only in the
    description never do.
  - Graduation years and dates ("Class of 2029", "2029 grads", "Graduating Spring 2029") are never read as
    terms. An academic year ("2026-27", "Winter 2026/2027") counts as both of its years.
- **Field:**
  - Keyword lists in order Quant, ML/AI, Research, Data, SWE; the first match names the tag. The department
    decides generic titles.
  - `exclude.strong` always rejects. `exclude.fields` rejects unless a field word is present; an "engineer*"
    word outside the excluded phrase makes it unsure instead.
  - Program labels ("…, PhD Student Science Recruiting", "- Campus Recruiting 2027") are ignored.
  - No field found → included as unsure (`Quant?` at quant firms).
- **Location:**
  - US by default, remote-US included; unrecognised locations are unsure.
  - Per company, `locations:` overrides it. Canada is also watched for Microsoft, Uber, Procore, GM,
    Salesforce, Veeva, Autodesk and Stripe.
- **Keyword syntax:** whole words, case-insensitive; a space or hyphen inside is optional; a trailing `*`
  matches any ending; plurals are automatic except for 2-letter words.
- **After editing:** `internwatch refilter` marks open jobs that now match as already notified. With
  `--notify` they go out with the next run, including ones recorded as a baseline. It only ever adds matches:
  a stored match is never taken back, even if the current filters would reject it.

## Companies (config/companies.yaml)
- **Generated:** `discovery/build_config.py` builds it from `discovery/results/*.json` plus its ALIASES,
  OVERRIDES and PROGRAM_KEYWORDS. Change those and rerun it. A company added with `internwatch add` exists only
  in companies.yaml, so a rerun drops it unless it is also given a result file. A test requires a rerun to
  reproduce companies.yaml byte for byte.
- **Entry fields:** key, name, category (`quant` makes generic titles count as quant), careers_url, checker +
  settings, locations, aliases (for matching SimplifyJobs rows), status: blocked + blocked_reason + fallback,
  big (newest-first quick scans each poll, a full scan daily), timeout_minutes, role_keywords, verified
  {page_total, explained, feed}, round: added (see Internals).
- **Verified:** the checker's count equals the live careers page with filters off (±3 jobs or 2%, or the
  difference is explained), and a test fixture is recorded.
- **Adapters** (`src/internwatch/adapters/`):
  - greenhouse {board | boards, missing_ok, dedupe_requisitions: true | across_boards (only a later board's twins
    are skipped)}, lever {site}, ashby {board, mode: hosted, watch_ids, learn_ids}
  - workday {host, tenant, site | sites (prefixes ids with the site), quick_queries, pack (a site that only store
    locations split below the 2,000-job cap is read with many locations per search), split_first (a site at the cap
    is split from its first page, without first reading the capped search's 2,000 jobs, which the split reads again),
    past_total (a search is read on past the total its first page reported while full pages bring new postings:
    jobs posted during the read push the oldest ones there), unlinked_ok (postings listed without a link that are
    skipped quietly)}
  - eightfold {host, domain, api: pcsx | v2, params, quick_queries, count_tolerance}, oracle {host, site, job_url,
    watch_ids, learn_ids}
  - watch_ids: postings read one by one because the company's own list leaves them out while they still take
    applications (Aurora's and Deepgram's unlisted Ashby postings, Dell's delisted Oracle requisitions); a closed
    one is dropped. learn_ids: also read the ids of the company's postings in the latest SimplifyJobs download.
  - any adapter's settings: anchor_host (its host matches SimplifyJobs and list rows only at the start of a link:
    Morgan Stanley's ms.wd5… is inside williams.wd5…)
  - smartrecruiters {company, ignore_search_total, sweep, burst} (the hosted page's groups, or its one flat list where
    a company has that layout, as Arista: walked to its end since 2026-11-20, after the newest-100 search).
    sweep: for a company whose page and newest-100 search leave older postings out (Western Digital: 162 and 100 of
    about 325), the search is also asked for every word a title can pass the role rule with (about 90 keyword
    searches); a hit whose title has one of them is kept. It runs on the first read with the setting, whose finds go
    out once as "already open", and again on a read whose newest 100 are all new (the `burst` alert, Health alerts);
    what only the sweep found is then read from its own page each morning like a watch_ids posting,
    workable {account}, icims {portal}, jibe {host, queries (a giant
    site's slice: these listings only, each to its end)}, phenom {base_url, ref_num},
    avature {list_url, page_size}, applicantpro {subdomain, domain_id}, gem, rippling, jobvite, pinpoint,
    recruiterbox, ripplematch
  - added in batch 6 (2026-11-18): successfactors {host} (SAP SuccessFactors search pages: NetApp, Paramount, Qorvo),
    taleo_tbe {server, dc, org, cws} (a Taleo Business Edition RSS feed: Costco's IT jobs; the server is shared, so
    org and cws identify the site), oleeo {host, feeds | pages} (campus boards: Bank of America's feeds, Morgan
    Stanley's pages, at robots.txt's 10 s), job_sitemap {sitemap, job_url, job_page} (a site whose sitemap is its only
    list a script may read, titles from the addresses: Sandisk, whose new student roles' pages give title, place and
    date; ADP), servicenow {host, portal, page, widget} (Best Buy's portal: one call lists every job; unused since Best Buy was removed on 2026-12-08)
  - added 2026-12-01: lifeattiktok {site: tiktok | bytedance} (ByteDance's own hiring system: TikTok's
    lifeattiktok.com and ByteDance's joinbytedance.com). The whole list is one answer of up to 5,000 postings
    (TikTok's 3,391, ByteDance's 1,309): paging it in 200s lost postings, since postings sharing a sort key come
    back in any order. A longer list is paged, read again until one walk is clean (a steady count, no posting
    twice), up to 3 walks, else the poll fails. Read through Chrome (host group `bytedance`).
  - added 2026-12-04: indeed_xml {url} (a careers site's own job feed in Indeed's XML format, every posting with its
    description in one answer: ServiceNow's careers.servicenow.com, where its postings moved from SmartRecruiters on
    2026-12-03). Place "City, State, Country", category as department, jobtype as employment type. Read through
    Chrome (host group `servicenow`); the site's sitemap, read daily by moves.py J, is the list a posting missing from
    the feed would show up against.
  - multi {sources, dedupe, dedupe_titles, twin_ids}: later sources' ids are prefixed with `<checker>:`;
    dedupe_titles skips a later source's role whose title matches an earlier source's apart from case and
    punctuation (two roles one source lists under the same title are both kept);
    twin_ids keeps a skipped copy's ids with the role that stays and counts it on the copy's board too, so a
    SimplifyJobs row that links the copy is found and a board that only repeats another isn't taken as quiet (set
    for the companies added in November 2026). Each Workday site of an added company is a source of its own with
    dedupe, so a requisition two of its sites list is stored once; from the third batch on dedupe_titles is left
    out, since a subsidiary's board or another site of the same Workday tenant lists different jobs under titles
    the first also uses. Sources are remembered by checker and
    settings, and a source's first answer is its baseline, emailed once as "already open".
- **Custom checkers** (`src/internwatch/checkers/`): google, meta (GraphQL + sitemap fallback), amazon and
  apple (complete student slices), atlassian, goldman, citadel, shopify, epic_careers, talentbrew (Intuit),
  hubspot, instabase (its switched-off Greenhouse board plus a watch on the careers page for a move), deshaw (the
  job list inside deshaw.com/careers), ibm (the search service behind ibm.com/careers), janestreet_programs (Jane
  Street's program sessions, applied for through janestreet.com forms), program_pages (a program page that says
  "Applications are now closed" until a round opens: Goldman's Possibilities and Emerging Leaders Series), blocked.
  - Writing one: a class whose `fetch()` returns `Job(...)`s, with `need(...)` raising ShapeError on anything
    unexpected. Example: `checkers/atlassian.py`.
- **Adding a company:** `internwatch add "<Name>" <url>` detects the hiring system, runs the checker live, asks
  before saving and records a fixture. Compare its count with the careers page, then run
  `internwatch verify <key> --write`.
- **Changing a company's checker:** job ids change, so run `internwatch reseed <key>` or every posting is
  emailed as new.

## Commands
- `run`: `--daily`, `--emails-only`, `--force`, `--company X`, `--mode full|quick`, `--no-send` (outbox only),
  `--no-crosscheck`
- `check <key>`: `--show matches|students|all`, `--details N`, `--record`, `--json`, `--force`
- `verify [keys]`: `--write` (verify.json + COVERAGE.md), `--record`
- `alerts` (what is open), `dismiss <numbers>` or `dismiss --kind "<type>"`
- `add`, `record [keys]`, `coverage`, `refilter [--notify]`, `reseed <keys>`, `status`, `liveness`, `report`,
  `digest`, `alert-test`, `test-filters`, `daemon`
- `sync status|check|push [--first]|pull --discard-local|pull --snapshot <generation>|unlock --force`: the database's copy in R2 (see
  "Running on more than one device")
- Tests (offline, from cassettes in tests/fixtures/cassettes): `.venv/bin/python -m pytest`

## Internals
- **runner.py:**
  - Takes a run lock, runs checkers in parallel (8 workers, one request at a time per host), and gives each
    check a time budget (8 min; the whole run 25 min).
  - Each company's results are saved in one DB transaction, so a Ctrl-C can't half-save them.
  - Also handles seeding, the cross-check, emails and the heartbeat.
  - **Rounds:** companies with `round: added` (added in November 2026) are checked after the others' whole daily
    run: checks, retry, cross-check, page scan, blocked checks and watched boards first run for the original
    companies exactly as before (each round sees the config as `Config.scoped` gives it: its companies and their
    entries in settings.liveness), then the same for the added ones with schedule.rounds.added (workers, time limit,
    budgets). Only the emails wait for the last round. Alerts are recorded round by round, so an original company's
    alert keeps the number it had before rounds existed.
  - A round's time limit bounds its reading (first pass and retry pass) only. The careers-page scan, the blocked
    companies' checks and the watched boards then each get their whole budget, counted from their own start, however
    late the reading ended, so a morning when a vendor holds the reading (Workday's refusals on 2026-11-16 and 17)
    runs longer instead of skipping them. Until 2026-11-17 they had to end five minutes before the round's limit and
    got no time at all on those two mornings, in both rounds, which would have raised `check gone dark` for about
    440 reads on the third.
- **db.py:** SQLite (WAL) with tables jobs, company_state, checks, emails, runs, kv, alerts and simplify_rows. jobs
  keeps every job ever seen: first/last seen, match decision, notified_at, baseline, removed_at, repost_of,
  alt_ids.
- **http.py:**
  - Checks robots.txt (RFC 9309) before every request; an unreachable robots.txt is a temporary error, not a
    block.
  - At least 1 s between requests to a host (per-company min_interval), retries, 429 backoff, conditional GET.
    robots.txt takes its turn like any other request (unpaced until 2026-11-17).
  - Host groups (settings `http.host_groups`): every Workday site (myworkdayjobs.com, myworkdaysite.com) shares one
    pace, 10 requests a second across all threads and rounds, robots.txt included, and a 429 from any of them pauses
    all of them for 60 s, after which the request is asked again (up to 3 pauses); a longer Retry-After is honored
    (up to 15 minutes). The pause can step up (`pause_on_429: [60, 120, 300]`, `escalate_within`), but a rerun on
    2026-11-17 showed longer pauses only read less. Each pause is logged with the 429's headers, the start of its body
    and the requests sent since the last pause. Workday answered 429 to most of its sites on 2026-11-16 and 17, at any
    pace (3 a second from Nov 16): every 429 a Cloudflare challenge (`cf-mitigated: challenge`) to our script.
  - A host group marked `browser: true` (Workday's, since 2026-11-17; `bytedance` since 2026-12-01: lifeattiktok.com,
    jobs.bytedance.com and joinbytedance.com, at 2 a second, chosen though they answered scripts; `servicenow` since
    2026-12-04: careers.servicenow.com, whose job pages refuse scripts, at 1 a second; `rippling` since 2026-12-18:
    ats.rippling.com, whose job API refuses scripts (Rippling, Dusty Robotics), at 1 a second) is read through one
    real Google Chrome per run
    (chrome_session.py). The request is built exactly as httpx would send it and sent with fetch() from a Chrome tab
    on its site; the answer (status, final URL, headers, body bytes) becomes the same Resp. Chrome is given every
    header httpx would send but the ones it sets itself (`CHROME_SETS`: User-Agent, Accept-Encoding, Host, Connection,
    Content-Length, Cookie, Origin, Referer, sec-ch-ua*, sec-fetch-*, and Cache-Control/Pragma "no-cache", which come
    from skipping Chrome's cache so every answer comes from the site). robots.txt, pacing, retries, time budgets and
    recording stay in http.py, unchanged; Chrome is chosen inside `Http.request`, so replays are untouched.
    - One Chrome for the run, started at the first Workday request, in a fresh temporary profile, one normal window
      minimized at once; nothing hidden, nothing clicked. It runs on a thread of its own (async Playwright), and the
      checks' threads hand it their requests, so several are in flight at once and the 10/s pace sets the run's
      length.
    - One tab per site, opened by loading its robots.txt (which the robots check needs anyway), at most 16 open (the
      least recently used idle one closes). Opening a tab takes its own turn in the pace; a GET of robots.txt made to
      open one is answered by that load. Chrome's favicon request is not sent.
    - A redirect to another site (Workday's maintenance page on community.workday.com, which a fetch() can't read)
      is followed as httpx follows it: the target is loaded in a scratch tab. An answer with `cf-mitigated` retires
      its tab, so the next request loads the page again.
    - Failures look as they did: a network failure in Chrome is retried like httpx's, no answer in time counts as a
      timeout, 429 pauses the group. Chrome that can't start (Chrome missing, nobody logged in on the Mac) fails every
      Workday request at once with that reason for the rest of the run.
    - `Runner.run` closes Chrome and deletes its profile at the end of the run, crash or not (an exit handler does it
      for CLI commands). Every profile records its owner (PID and start time); each run first stops and deletes the
      Chrome of runs that were killed, and never one whose owner still runs (another run, a manual command, a proof
      morning on a copy).
    - Measured on 2026-11-17: 2,163 job-list POSTs through Chrome at 3, 5 and 10 a second across 12 sites, all 200,
      none challenged; 19 of 20 sent again through httpx byte-identical (the 20th: the list changed in between).
  - `ssl_context()` = certifi plus the bundled intermediates in certs/.
  - `browser=True` (Citadel's sitemaps, and the 79 pages in `liveness.chrome_pages`, read through it by the page scan
    and moves.py's P, N and J via `liveness.get_page`; listed by URL because most of their hosts also serve script reads
    that work): the GET is made by the real Google Chrome (browser.py), for a site whose
    guard refuses scripts but lets Chrome straight through. A normal window, minimized at once (Chrome's
    hidden mode names itself HeadlessChrome and is challenged); a fresh profile each time, one Chrome at a time.
    Chrome is closed and its profile deleted before the request returns, even on an error. robots.txt, pacing, retries,
    time budgets and record/replay work as for any request. A challenge Chrome is still shown is never clicked: the
    check fails and alerts. Needs Google Chrome installed and you logged in on the Mac when the run starts. Its
    profile records its owner like the run's Chrome (above).
- **crosscheck.py:**
  - Fetches SimplifyJobs' Summer2027 listings.json (with ETag), which its READMEs are built from and which also has
    the early-season roles they leave out. New rows go pending → found / filtered / missed / abroad, within 3 minutes;
    a broken or hanging list raises an alert and costs no email.
  - For blocked or failing companies, the rows are stored as "via Simplify" jobs and emailed.
  - An added company's round gives it the rows with no company that are its (`CrossCheck.adopt`): all its stored
    rows at its go-live, its new ones each morning. A row first seen before its go-live, or already listed in an
    email as an untracked company's role (digest_at, set when an email lists one), is never emailed again by any
    path, and its role is left out of the company's "Now watching" email.
  - Matching uses job ids or requisition ids in the URL, then normalized titles of current postings (open, or
    closed within 30 days; a different year never matches), preferring one in a compatible place.
- **Removals and scans:** a removal is recorded only after a healthy full scan. Big sites' quick scans stop
  after two consecutive pages of known jobs.

## Decisions
- Bookmarks with saved filters are watched as the whole site; InternWatch applies the filters.
- Product management and design are not excluded; they arrive as `field?`. Add `product manag*` to
  exclude.fields to drop them.
- **Second boards:** Klaviyo, Toast and Twilio have Greenhouse campus boards (klaviyocampus, toastcampus,
  twiliostudents). Klaviyo also lists every posting on an Ashby board since November 2026, read after Greenhouse with
  its copies dropped as twins, so a role posted only there is seen. Expedia has a second Workday site, `private`, which robots.txt allows and SimplifyJobs
  links to. Plaid and Rockwell Automation post some student roles only on RippleMatch, which is read for them
  (Rockwell's roles that are also on Workday under the same title are skipped). Found by the October 2026 board audit:
  Flow Traders' term board ftsp27co-ops, Akuna's on-campus board akunacapitaloci, Virtu's virturecruitinghidden, Visa's
  Visa_Talent_Portal, PEAK6's Apex Fintech Solutions site (its "Fintern" roles count through a PEAK6 role keyword) and
  MongoDB's RippleMatch page. Bloomberg also reads Bloomberg Industry Group's Workday site
  (Bloombergindustrygroup_External_Career_Site, since November 2026), after its Avature site.
- **Not double-counted:** Epic Games' and Google's translated postings, and C3 AI's re-posted Ascend
  requisitions.
- **Palo Alto Networks:** robots.txt disallows the HTML job pages but not the JSON API the checker uses, which
  is the only complete source.
- **Capstone:** both `capstone` (Investment Advisors) and `capstone-dc` are watched.
- **Not watched:** Instabase's Greenhouse board is off, so it counts as 0 jobs (missing_ok). Rocket's India
  locale is skipped. xAI was removed on request.
- **LinkedIn:** linkedin.com disallows all crawlers and is never fetched. LinkedIn is read through its public
  SmartRecruiters career page (LinkedIn3), which allows it. The bookmark's other LinkedIn ids (2587638, 39939)
  couldn't be identified.
- **Blocked:** Wayfair (bot challenge; private Greenhouse and Workday boards) is never polled. The SimplifyJobs
  cross-check covers it, and COVERAGE.md lists its fallback.
- **Big sites:** Microsoft, NVIDIA, Amazon, T-Mobile and Synopsys. Amazon (22k jobs, search capped at 10k) and
  Apple are read through their complete student slices.
- **Count tolerances:** a full scan may come up short by 5% at Microsoft and NVIDIA (their internship filters are
  read in full) and by 4% on Autodesk's Eightfold source (`count_tolerance`); elsewhere 1.5%, at least 2 jobs.

## Layout
- `config/`: settings.yaml, companies.yaml, filters.yaml
- `src/internwatch/`: cli, runner, filters, locations, health, alerts, liveness, moves, watch, crosscheck, emails, mailer, db,
  http, detect, report, sync, plus `adapters/` and `checkers/`
- `tests/`
- `tools/prove/`: golden.py (old against new: recorded fixtures, filter verdicts, SimplifyJobs and list matching)
  and morning.py (a live daily run recorded once, replayed through both versions on database copies and compared)
- `deploy/`
- `discovery/`: notes, results, samples, build_config.py
- `data/`: db, outbox, logs, robots cache, kept lists, sync-device.json (this device's name for sync) (gitignored)
