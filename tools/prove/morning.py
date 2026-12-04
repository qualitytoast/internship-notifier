"""Replayed `run --daily` mornings: record one live morning once, replay it through two versions of InternWatch on
copies of the same database, and compare everything they wrote, sent and asked for.

    python -I tools/prove/morning.py record <dir>                    a live daily run (no email sent, no heartbeat) on
                                                                     a copy of data/: <dir>/base.db (the database
                                                                     before it), <dir>/lists and <dir>/outbox (the kept
                                                                     lists and the emails it reads) and
                                                                     <dir>/morning.json.gz (every HTTP exchange, errors
                                                                     and robots.txt refusals included)
    python -I tools/prove/morning.py replay <version> <dir> <out> [edits]
                                                                     the recorded morning through <version> (a folder
                                                                     with src/ and config/) on a copy of base.db: one
                                                                     worker, the clock frozen at the recording's start,
                                                                     no email sent. Writes <out>/db.json, emails/,
                                                                     requests.json
    python -I tools/prove/morning.py compare <old out> <new out> [added keys…] [reader:<key>…]

edits (comma-separated, for the plan's morning 2 and 3): after:<out> starts from the database an earlier replay
left; day:<n> sets the clock n days after the recording; new:<company>[;<company>…] gives each a new matching
posting; fail:<company>[;…] makes each fail; mailfail makes every email fail to send (with sending on);
reseed:<company>[;…] clears each one's seeded_at first, as `internwatch reseed` does (a reader change's go-live).
A replay that needs a request the recording doesn't have gets an error for it, as an outage would, and the request
is listed. Allowed differences in compare: the added companies' own rows and keys (round: added; a Workday tenant's
state is keyed by its host), a HEALTH email only the new version sends (it is theirs: the others' alerts are
compared row by row), the others' alert numbers moved up by exactly the added companies' alerts numbered before
them (alert_numbers), rows that went from no company to one of them, digest_at on untracked rows (set by
the new code when an email lists them), and the day the weekly archive.org check reads a later round's earlier
companies (listed for review: the check reads a seventh of the round a day, so more companies move the days).
Requests: the first round's must be the same in the same order, a later round must not ask before the first has
finished, and the old version's later-round requests must all be in the new version's, in their order.
reader:<key> names a company of any round whose reader the change replaces (ServiceNow's SmartRecruiters read by its
careers-site feed, 2026-12-04): its rows, keys and alerts are allowed to differ as an added company's are, and the
requests its own checks make (each request is tagged with the company whose check asked for it) are left out of the
request comparison in both versions. Every other request, the liveness and moves checks of that company included, is
compared as before.
"""
from __future__ import annotations

import gzip
import json
import shutil
import sqlite3
import sys
import threading
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MAIN = REPO if (REPO / "data" / "internwatch.db").exists() else REPO.parent / "internship-notifier"
TABLES = {  # table → (key columns, columns left out of the comparison)
    "jobs": (("company", "job_id"), ()),
    "company_state": (("company",), ()),
    "checks": (("run_id", "company"), ("id", "duration")),
    "source_health": (None, ()),
    "alerts": (("id",), ()),
    "kv": (("key",), ()),
    "simplify_rows": (("source", "row_key"), ()),
    "runs": (("id",), ()),
    "emails": (("id",), ("path",)),
}
ADDED = {  # with added companies, rows that take a number (alerts, emails) are matched by what they are, and a run's
    # totals count the added round too: those differences are printed for review, not counted
    "alerts": (("alert_key", "raised_at"), ("id",)),
    "emails": (("created_at", "kind"), ("id", "path", "subject")),
    "runs": (("id",), ("checked", "failed", "new_matches")),
}
SNAPSHOTS = {"lists": ("*.txt",), "outbox": ("*-morning*.eml", "*-digest*.eml")}  # what a morning reads from data/
# besides the database: the lists the first round kept, and the emails crosscheck.backfill_shown reads


def snapshot(out: Path) -> None:
    """The real data/ files a morning reads, as they were when it was recorded."""
    for name, globs in SNAPSHOTS.items():
        (out / name).mkdir(exist_ok=True)
        for g in globs:
            for p in (MAIN / "data" / name).glob(g):
                shutil.copy2(p, out / name / p.name)


def restore(src: Path, h: Path) -> set[str]:
    """Copy a snapshot (or an earlier replay's data/) into a home. Returns the emails already in its outbox."""
    for name in SNAPSHOTS:
        if (src / name).exists():
            shutil.copytree(src / name, h / "data" / name, dirs_exist_ok=True)
    return {p.name for p in (h / "data" / "outbox").glob("*.eml")}


def home(where: Path, version: Path, db: Path) -> Path:
    """A home with the version's config and a copy of the database."""
    if where.exists():
        shutil.rmtree(where)
    (where / "data").mkdir(parents=True)
    shutil.copytree(version / "config", where / "config")
    src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    dst = sqlite3.connect(where / "data" / "internwatch.db")
    src.backup(dst)
    dst.close()
    src.close()
    return where


def record(out: Path) -> None:
    sys.path.insert(0, str(REPO / "src"))
    out.mkdir(parents=True, exist_ok=True)
    h = home(out / "home", REPO, MAIN / "data" / "internwatch.db")
    shutil.copy(h / "data" / "internwatch.db", out / "base.db")
    if (MAIN / "data" / "robots").exists():
        shutil.copytree(MAIN / "data" / "robots", h / "data" / "robots")
    snapshot(out)
    restore(out, h)
    from internwatch import config as configmod, heartbeat, http as httpmod
    from internwatch.db import iso
    from internwatch.runner import RunOptions, Runner
    heartbeat.Heartbeat._ping = lambda self, *a, **kw: None  # the real morning's monitor must not hear of this one
    exchanges, lock, request = [], threading.Lock(), httpmod.Http.request

    def recorded(self, method, url, **kw):
        full, body = httpmod.canonical_url(url, kw.get("params")), httpmod.body_key(kw.get("json"), kw.get("data"))
        e = {"method": method, "url": full, "body": body}
        try:
            r = request(self, method, url, **kw)
        except Exception as err:  # noqa: BLE001 — replayed as the same failure
            e.update(error=type(err).__name__, message=str(err), kind=getattr(err, "kind", None))
            with lock:
                exchanges.append(e)
            raise
        e.update(status=r.status, final_url=r.url, headers=dict(r.headers), text=r.content.decode("utf-8", "replace"))
        with lock:
            exchanges.append(e)
        return r
    httpmod.Http.request = recorded
    cfg = configmod.load(h)
    started = iso()
    s = Runner(cfg).run(RunOptions(daily=True, send=False))
    with gzip.open(out / "morning.json.gz", "wt") as f:
        json.dump({"started": started, "local_date": datetime.now().date().isoformat(), "line": s.line(),
                   "exchanges": exchanges}, f)
    print(f"recorded {len(exchanges)} exchanges: {s.line()} -> {out}")


def replay(version: Path, rec: Path, out: Path, edits: str = "") -> None:
    sys.path.insert(0, str(version / "src"))
    import random
    from internwatch import config as configmod, heartbeat, http as httpmod, mailer, models
    import internwatch
    from internwatch.db import parse_iso
    from internwatch.runner import RunOptions, Runner
    import importlib
    import pkgutil
    for m in pkgutil.walk_packages(internwatch.__path__, "internwatch."):  # modules imported later get the clock too
        if not m.name.endswith("__main__"):  # that one runs the command line
            importlib.import_module(m.name)
    morning = json.load(gzip.open(rec / "morning.json.gz", "rt"))
    edit = dict(e.split(":", 1) if ":" in e else (e, "") for e in edits.split(",") if e)
    from datetime import timedelta
    frozen = parse_iso(morning["started"]) + timedelta(days=float(edit.get("day") or 0))
    import internwatch.db as dbmod

    class Frozen(dbmod.datetime):  # utcnow itself, wherever a reference to it was kept (moves.Ctx's default)
        @classmethod
        def now(cls, tz=None):
            return frozen.astimezone(tz) if tz else frozen.replace(tzinfo=None)
    dbmod.datetime = Frozen
    for mod in list(sys.modules.values()):  # the clock of every module that took utcnow from internwatch.db
        if getattr(mod, "__name__", "").startswith("internwatch") and hasattr(mod, "utcnow"):
            mod.utcnow = lambda: frozen
    random.uniform = lambda lo, hi: (float(lo) + float(hi)) / 2
    heartbeat.Heartbeat._ping = lambda self, *a, **kw: None
    Runner.online = lambda self: True
    queues: dict[tuple, list] = {}
    for e in morning["exchanges"]:
        queues.setdefault((e["method"], e["url"], e["body"]), []).append(e)
    asked, missing, running = [], [], []
    current = threading.local()  # the company whose check is asking (a run's checks run on worker threads)

    def served(self, method, url, *, params=None, json=None, data=None, headers=None, timeout=None, ok_statuses=(),
               check_robots=True, browser=False):  # browser: Citadel's Chrome GETs replay like any GET
        full, body = httpmod.canonical_url(url, params), httpmod.body_key(json, data)
        asked.append([method, full, body, getattr(running[0], "rnd", "") if running else "",  # with its round
                      getattr(current, "company", "")])  # and the company whose check asked ("" outside checks)
        q = queues.get((method, full, body)) or []
        if not q:
            missing.append([method, full, body])
            raise models.FetchError(f"replay: no recorded response for {method} {full[:160]}")
        e = q.pop(0) if len(q) > 1 else q[0]
        if "error" in e:
            cls = getattr(models, e["error"], None) or getattr(httpmod, e["error"], None) or models.FetchError
            err = cls(e["message"])
            if e.get("kind") and not getattr(err, "kind", None):
                err.kind = e["kind"]
            raise err
        resp = httpmod.Resp(e["status"], e.get("final_url") or full, dict(e["headers"]), e["text"].encode("utf-8"))
        if resp.status >= 400 and resp.status not in ok_statuses:
            raise models.FetchError(f"HTTP {resp.status} for {method} {url[:160]}")
        return resp
    httpmod.Http.request = served
    import logging
    out.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=out / "run.log", level=logging.INFO, force=True,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    h = home(out / "home", version, Path(edit["after"]) / "home" / "data" / "internwatch.db" if "after" in edit
             else rec / "base.db")
    already = restore(Path(edit["after"]) / "home" / "data" if "after" in edit else rec, h)
    cfg = configmod.load(h)
    for key in filter(None, edit.get("reseed", "").split(";")):
        db = sqlite3.connect(h / "data" / "internwatch.db")
        db.execute("UPDATE company_state SET seeded_at=NULL WHERE company=?", (key,))
        db.commit()
        db.close()
    from internwatch.runner import run_checker
    from internwatch.models import Job
    new, fail = set(filter(None, edit.get("new", "").split(";"))), set(filter(None, edit.get("fail", "").split(";")))

    def checker_fn(cfg_, c, **kw):
        current.company = c.key
        try:
            o = run_checker(cfg_, c, **kw)
        finally:
            current.company = ""
        if c.key in fail:
            o.jobs, o.error_kind, o.error = None, "error", "HTTP 503 (injected)"
        elif c.key in new and o.jobs is not None:
            o.jobs = o.jobs + [Job(id=f"injected-{c.key}", title="Software Engineer Intern (Summer 2027)",
                                   location="New York, NY", url=f"https://example.com/{c.key}/injected")]
        return o
    send = "mailfail" in edit
    if send:
        mailer.Mailer.ready = lambda self: (True, "")
        mailer.Mailer.send = lambda self, kind, subject, text, html, attachments=None: (False, "SMTP down (injected)", None)
    r = Runner(cfg, checker_fn=checker_fn)
    running.append(r)
    s = r.run(RunOptions(daily=True, send=send, workers=1, retry_delay=0))
    db = sqlite3.connect(h / "data" / "internwatch.db")
    db.row_factory = sqlite3.Row
    dumped = {t: [dict(x) for x in db.execute(f"SELECT * FROM {t}")] for t in TABLES}
    (out / "db.json").write_text(json.dumps(dumped, sort_keys=True, default=str))
    (out / "requests.json").write_text(json.dumps({"asked": asked, "missing": missing}))
    mails = out / "emails"
    mails.mkdir(exist_ok=True)
    for i, p in enumerate(sorted(p for p in (h / "data" / "outbox").glob("*.eml") if p.name not in already)):
        shutil.copy(p, mails / f"{i:02d}-{p.name.split('-', 2)[-1]}")
        shutil.copy(p.with_suffix(".html"), mails / f"{i:02d}-{p.with_suffix('.html').name.split('-', 2)[-1]}")
    print(f"replayed with {internwatch.__file__}: {s.line()}; {len(asked)} requests, {len(missing)} not recorded")


def links(html_path: Path) -> set[str]:
    """Every link in an email: its HTML body and its attachments (the .eml next to it)."""
    import email
    import html as htmllib
    import re
    eml = html_path.with_suffix(".eml")
    texts = [html_path.read_text()]
    if eml.exists():
        for part in email.message_from_bytes(eml.read_bytes()).walk():
            if part.get_content_type() in ("text/html", "text/csv"):
                texts.append(part.get_payload(decode=True).decode("utf-8", "replace"))
    return {htmllib.unescape(u) for t in texts for u in re.findall(r'(?:href="|,)(https?://[^"\s,]+)', t)}


def later_rounds(home: Path, added: set[str]) -> tuple[set[str], set[str]]:
    """From a version's config: the Workday tenant hosts only `added` companies read (moves.py keys a tenant's state
    by its host, wf.wd1.myworkdayjobs.com for Wells Fargo), and the companies of later rounds that are not `added`."""
    import re
    import yaml
    hosts: dict[str, set[str]] = {}
    earlier = set()
    for c in yaml.safe_load((home / "config" / "companies.yaml").read_text())["companies"]:
        if c.get("round") and c["key"] not in added:
            earlier.add(c["key"])
        st = c.get("settings") or {}
        for x in st.get("sources") or [{"checker": c["checker"], "settings": st}]:
            s = x.get("settings") or {}
            if x.get("checker") == "workday" and s.get("host") and s.get("tenant"):
                m = re.match(r"(wd\d+)\.myworkdaysite\.com", s["host"])
                hosts.setdefault(f"{s['tenant']}.{m.group(1)}.myworkdayjobs.com" if m else s["host"], set()).add(c["key"])
    return {h for h, keys in hosts.items() if keys <= added}, earlier


def alert_numbers(old: list[dict], new: list[dict], added: set[str]) -> list[str]:
    """Every other company's alert keeps its old number, moved only by the added companies' alerts numbered before
    it, in either version (so the others also keep their order). An added company's alert takes the next number
    wherever the run raises it: a run writes its error alerts before its late checks' alerts, so an added company's
    error can come before another company's page alert of the same second. A company whose reader changed
    (reader:<key>) can have alerts in the old version too, so the old version's are counted as well. Nothing else may
    move. Alerts are matched by (alert_key, raised_at); one only a version has is the alerts table's own
    difference."""
    was = {(a["alert_key"], a["raised_at"]): a["id"] for a in old if a["company"] not in added}
    theirs_new = sorted(a["id"] for a in new if a["company"] in added)
    theirs_old = sorted(a["id"] for a in old if a["company"] in added)
    problems = []
    for a in sorted((a for a in new if a["company"] not in added), key=lambda a: a["id"]):
        before = sum(1 for t in theirs_new if t < a["id"])
        old_id = was.get((a["alert_key"], a["raised_at"]))
        if old_id is None:
            continue
        before_old = sum(1 for t in theirs_old if t < old_id)
        if a["id"] - before != old_id - before_old:
            problems.append(f"alert {a['id']} ({a['company']}, {a['kind']}, raised {a['raised_at']}): the old code "
                            f"numbered it {old_id}, and {before} of the added companies' alerts come before it"
                            + (f" ({before_old} in the old code)" if before_old else ""))
    return problems


def compare(old_out: Path, new_out: Path, added: set[str]) -> int:
    readers = {a.removeprefix("reader:") for a in added if a.startswith("reader:")}
    added = {a for a in added if not a.startswith("reader:")} | readers
    old, new = json.loads((old_out / "db.json").read_text()), json.loads((new_out / "db.json").read_text())
    problems, review = [], []
    hosts, earlier = later_rounds(new_out / "home", added) if added else (set(), set())
    moved = 0  # reads of the weekly archive.org check that fall on another day for a later round's earlier companies
    for table, (keys, skip) in TABLES.items():
        if added and table in ADDED:
            keys, skip = ADDED[table]
            for x in sorted((r for r in new[table] if r.get("kind") != "watching" and r.get("company") not in added),
                            key=lambda r: r["id"]):
                y = next((r for r in old[table] if all(r[c] == x[c] for c in keys)), {})
                review += [f"{table} {x['id']} {c}: {y.get(c)} -> {x[c]}" for c in skip
                           if c not in ("id", "path") and y.get(c) != x[c]]

        def keyed(rows):
            out = {}
            for r in rows:
                r = {k: v for k, v in r.items() if k not in skip}
                k = tuple(r[c] for c in keys) if keys else json.dumps(r, sort_keys=True)
                out[k] = r
            return out
        a, b = keyed(old[table]), keyed(new[table])
        for k in sorted(set(a) | set(b), key=str):
            ra, rb = a.get(k), b.get(k)
            if ra == rb:
                continue
            ours = rb or ra
            if table == "kv" and any(x in k[0] for x in [*(f":{c}" for c in added), *(f":{h}" for h in hosts),
                                                           "lists:added:", "golive:", "simplify_open:",
                                                           "digest_backfilled"]):
                continue
            if table == "kv" and ":archive:" in k[0] and k[0].rsplit(":", 1)[-1] in earlier:
                # the archive.org check reads a seventh of a round's companies a day, never-read ones first: companies
                # added to the round take the first days, and an earlier company's copy is read some days later
                moved += 1
                continue
            if isinstance(ours, dict) and (ours.get("company") in added or ours.get("tracked_company") in added):
                if table != "simplify_rows" or (ra or {}).get("tracked_company") in (None, *added):
                    continue
            if added and table == "emails" and ours.get("kind") == "watching":
                continue
            if added and table == "emails" and ra is None and rb.get("kind") == "health":
                # a HEALTH email only the new version sends: the alerts of the 198 are compared row by row in the
                # alerts table, so what it tells about can only be the added companies' (a possible miss on their
                # first morning, a failing check)
                review.append(f"emails: a HEALTH email only the new version sends, for the added companies' alerts ({k[0]})")
                continue
            if table == "simplify_rows" and ra and rb and {c for c in ra if ra[c] != rb[c]} == {"digest_at"} \
                    and ra["digest_at"] is None and ra["tracked_company"] is None:
                continue
            problems.append(f"{table} {k}: {ra} -> {rb}")
    ea = sorted(p.name for p in (old_out / "emails").glob("*.html"))
    eb = sorted(p.name for p in (new_out / "emails").glob("*.html"))
    if not added:  # nothing added: every email byte for byte, kind by kind (files written in the same second sort
        # by their kind's name, so the files' order is not the order of sending)
        def kinds_of(names):
            out = {}
            for n in names:
                out.setdefault(n[3:], []).append(n)
            return out
        ka, kb = kinds_of(ea), kinds_of(eb)
        if {k: len(v) for k, v in ka.items()} != {k: len(v) for k, v in kb.items()}:
            problems.append(f"emails: {ea} -> {eb}")
        else:
            for kind in sorted(ka):
                for x, y in zip(ka[kind], kb[kind]):
                    if (old_out / "emails" / x).read_text() != (new_out / "emails" / y).read_text():
                        problems.append(f"emails: {x} differs")
    else:  # the same emails apart from "Now watching", and every link of the old ones still there (but the rows
        # that went to an added company); which jobs were emailed is in the jobs table, compared above
        def by_kind(names):  # morning.html → its files in order; "Now watching" is the added companies' own
            out = {}
            for n in names:
                if "watching" not in n:
                    out.setdefault(n[3:], []).append(n)
            return out
        ka, kb = by_kind(ea), by_kind(eb)
        extra = {k: v for k, v in kb.items() if k not in ka}  # a HEALTH email only the new version sends: see above
        if any(len(ka[k]) != len(kb.get(k, [])) for k in ka) or set(extra) - {"health.html"}:
            problems.append(f"emails: {ea} -> {eb}")
        theirs = {r["url"] for r in new["simplify_rows"] if r.get("tracked_company") in added and r.get("url")}
        for kind in sorted(set(ka) & set(kb)):
            for x, y in zip(ka[kind], kb[kind]):
                lost = links(old_out / "emails" / x) - links(new_out / "emails" / y) - theirs
                if lost:
                    problems.append(f"emails: {x}: {len(lost)} links gone, e.g. {sorted(lost)[:3]}")
    if added:
        problems += alert_numbers(old["alerts"], new["alerts"], added)
    ra = json.loads((old_out / "requests.json").read_text())["asked"]
    rb = json.loads((new_out / "requests.json").read_text())["asked"]
    if readers:  # the reader the change replaces asks other things: its own checks' requests aren't compared
        ra, rb = ([x for x in asked if not (len(x) > 4 and x[4] in readers)] for asked in (ra, rb))
    if all(len(x) > 3 for x in ra + rb):  # replays that noted each request's round
        first = lambda asked: [x[:3] for x in asked if not x[3]]  # noqa: E731
        later = lambda asked: [x[:3] for x in asked if x[3]]  # noqa: E731
        if first(ra) != first(rb):
            problems.append("requests: the first round's requests differ, or are in another order")
        if any(not x[3] for x in rb[next((i for i, x in enumerate(rb) if x[3]), len(rb)):]):
            problems.append("requests: a later round asked before the first round had finished")
        rest = iter(later(rb))  # companies added to a round are read between the old ones, which keep their order
        weekly = [x for x in later(ra) if "//web.archive.org/" in x[1] and x not in later(rb)] if moved else []
        if weekly:
            review.append(f"requests: {len(weekly)} archive.org requests of the old version's later round fall on "
                          f"another day in the new version")
        if not all(any(x == y for y in rest) for x in later(ra) if x not in weekly):
            problems.append("requests: a later round's request of the old version is missing from the new version's, "
                            "or out of order")
    elif [x[:3] for x in rb[:len(ra)]] != [x[:3] for x in ra]:
        problems.append("requests: the old version's requests are not the start of the new version's, in order")
    if moved:
        review.append(f"kv: {moved} keys of the weekly archive.org check differ for earlier companies of a later round "
                      f"(the round has more companies: their copies are read on other days)")
    for p in review:
        print("   review:", p)
    for p in problems[:100]:
        print("  ", p)
    print("PASS" if not problems else f"FAIL ({len(problems)} differences)")
    return 0 if not problems else 1


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "record":
        record(Path(sys.argv[2]))
    elif cmd == "replay":
        replay(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]), sys.argv[5] if len(sys.argv) > 5 else "")
    elif cmd == "compare":
        sys.exit(compare(Path(sys.argv[2]), Path(sys.argv[3]), set(sys.argv[4:])))
