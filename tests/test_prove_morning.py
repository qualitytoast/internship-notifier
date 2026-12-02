"""tools/prove/morning.py's alert-number rule for added companies (alert_numbers)."""
import importlib.util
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
