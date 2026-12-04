"""tools/prove/morning.py's alert-number rule for added companies (alert_numbers), and its comparison of a company whose
reader a change replaces (reader:<key>, ServiceNow's go-live on its careers-site feed, 2026-12-04)."""
import importlib.util
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("prove_morning", REPO / "tools" / "prove" / "morning.py")
morning = importlib.util.module_from_spec(spec)
spec.loader.exec_module(morning)

ADDED = {"tiktok", "bytedance"}
T1, T2 = "2026-12-01T21:45:21Z", "2026-12-02T21:45:21Z"


def al(id_, company, kind, at, key=None):
    return {"id": id_, "company": company, "kind": kind, "raised_at": at, "alert_key": key or f"{company}:{kind}:{id_}"}


def old_morning2():
    """The Dec 1 recording's morning 2 as the old code numbers it (proof-28465d7/old-2), with an earlier alert."""
    return [al(686, "deepgram", "slow bleed", T1, "deepgram:slow"),
            al(687, "figma", "error", T2, "figma:error"),
            *(al(688 + i, "adp", "new page", T2, f"adp:page:{i}") for i in range(5)),
            al(693, "progressive", "check gone dark", T2, "progressive:dark")]


def new_morning2():
    """The same morning in the new code: two possible misses on day one, then TikTok's injected error written with
    the other errors, before the late checks' alerts of that second."""
    return [al(686, "deepgram", "slow bleed", T1, "deepgram:slow"),
            al(687, "tiktok", "possible miss", T1), al(688, "bytedance", "possible miss", T1),
            al(689, "figma", "error", T2, "figma:error"),
            al(690, "tiktok", "error", T2),
            *(al(691 + i, "adp", "new page", T2, f"adp:page:{i}") for i in range(5)),
            al(696, "progressive", "check gone dark", T2, "progressive:dark")]


def old_rule(new, added):
    """The rule alert_numbers replaced: in each second, the others' alerts before every added company's."""
    out = []
    for t in sorted({a["raised_at"] for a in new}):
        ours = [a["id"] for a in new if a["raised_at"] == t and a["company"] not in added]
        theirs = [a["id"] for a in new if a["raised_at"] == t and a["company"] in added]
        if ours and theirs and max(ours) > min(theirs):
            out.append(t)
    return out


def test_an_added_companys_error_before_other_companies_late_alerts_passes():
    assert morning.alert_numbers(old_morning2(), new_morning2(), ADDED) == []
    assert old_rule(new_morning2(), ADDED) == [T2]  # what failed the Dec 1 proof's mornings 2 and 3


def test_nothing_added_and_nothing_moved_passes():
    assert morning.alert_numbers(old_morning2(), old_morning2(), set()) == []


def test_another_companys_number_moved_by_anything_else_fails():
    new = new_morning2()
    new[-1]["id"] = 697  # Progressive's alert one further on, with no added company's alert to explain it
    problems = morning.alert_numbers(old_morning2(), new, ADDED)
    assert len(problems) == 1 and "progressive" in problems[0] and "numbered it 693" in problems[0]


def test_other_companies_alerts_in_another_order_fail():
    new = new_morning2()
    new[3]["id"], new[-1]["id"] = 696, 689  # figma's error and Progressive's alert swap numbers
    problems = morning.alert_numbers(old_morning2(), new, ADDED)
    assert {p.split(" (")[1].split(",")[0] for p in problems} == {"figma", "progressive"}


def test_without_the_added_companies_named_their_alerts_fail():
    assert morning.alert_numbers(old_morning2(), new_morning2(), set())


# reader:<key> ------------------------------------------------------------------------------------------------------

def test_a_replaced_readers_alert_in_the_old_version_moves_the_others_by_one():
    """ServiceNow's old reader raised an alert the new one doesn't: the alerts after it are one lower in the new code."""
    old = [al(10, "figma", "error", T1, "figma:error"), al(11, "servicenow", "shape", T1, "servicenow:shape"),
           al(12, "adp", "new page", T1, "adp:page")]
    new = [al(10, "figma", "error", T1, "figma:error"), al(11, "adp", "new page", T1, "adp:page")]
    assert morning.alert_numbers(old, new, {"servicenow"}) == []
    assert morning.alert_numbers(old, new, set())  # not named: ADP's alert moved


def out(tmp, name, asked, jobs=()):
    d = tmp / name
    (d / "emails").mkdir(parents=True)
    (d / "home" / "config").mkdir(parents=True)
    (d / "home" / "config" / "companies.yaml").write_text("companies: []\n")
    tables = {t: [] for t in morning.TABLES}
    tables["jobs"] = [{"company": c, "job_id": j, "title": j} for c, j in jobs]
    (d / "db.json").write_text(json.dumps(tables))
    (d / "requests.json").write_text(json.dumps({"asked": asked, "missing": []}))
    return d


SR = ["GET", "https://careers.smartrecruiters.com/ServiceNow", "", "", "servicenow"]
FEED = ["GET", "https://careers.servicenow.com/jobs/xml/?rss=true", "", "", "servicenow"]
STRIPE = ["GET", "https://boards-api.greenhouse.io/v1/boards/stripe/jobs", "", "", "stripe"]
SITEMAP = ["GET", "https://careers.servicenow.com/sitemap.xml", "", "", ""]  # moves.py J: not ServiceNow's check


def test_the_replaced_readers_own_requests_and_rows_may_differ(tmp_path):
    old = out(tmp_path, "old", [STRIPE, SR, SITEMAP], [("servicenow", "744000155345889"), ("stripe", "1")])
    new = out(tmp_path, "new", [STRIPE, FEED, SITEMAP], [("servicenow", "jbr0002194"), ("stripe", "1")])
    assert morning.compare(old, new, {"reader:servicenow"}) == 0
    assert morning.compare(old, new, set()) == 1


def test_the_replaced_companys_other_requests_are_still_compared(tmp_path):
    """Its liveness and moves reads (the sitemap moves.py J reads) aren't its check's: one gone fails."""
    old = out(tmp_path, "old", [STRIPE, SR, SITEMAP])
    new = out(tmp_path, "new", [STRIPE, FEED])
    assert morning.compare(old, new, {"reader:servicenow"}) == 1


def test_another_companys_rows_still_fail_with_a_reader_named(tmp_path):
    old = out(tmp_path, "old", [STRIPE, SR], [("stripe", "1")])
    new = out(tmp_path, "new", [STRIPE, FEED], [("stripe", "2")])
    assert morning.compare(old, new, {"reader:servicenow"}) == 1
