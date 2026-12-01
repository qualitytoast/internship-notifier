"""The reader of ByteDance's hiring system (TikTok's lifeattiktok.com, ByteDance's joinbytedance.com), added 2026-12-01:
replays of the recorded reads, lists that change mid-read (V2), refused pages (V5) and the API's places (V4)."""
import copy
import re

import pytest

from internwatch.adapters import get_checker
from internwatch.adapters import lifeattiktok as tt
from internwatch.adapters.base import FetchContext
from internwatch.http import Cassette, Http
from internwatch.locations import countries, location_decision
from internwatch.models import FetchError, ShapeError

from conftest import REPO

CAS = REPO / "tests" / "fixtures" / "cassettes"
URL = {"tiktok": r"https://lifeattiktok\.com/search/\d{15,}", "bytedance": r"https://joinbytedance\.com/search/\d{15,}"}


def replay(key, ctx=None):
    cas = Cassette.load(CAS / f"{key}.json.gz")
    return get_checker("lifeattiktok").fetch(Http(replay=cas), cas.meta["settings"], ctx), cas


# the recorded reads -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key", ["tiktok", "bytedance"])
def test_reads_every_posting_once_with_the_sites_count(key):
    ctx = FetchContext()
    jobs, cas = replay(key, ctx)
    assert len(jobs) == len({j.id for j in jobs}) == ctx.reported_total == cas.meta["count"] > 1000
    assert ctx.degraded is None
    assert all(re.fullmatch(URL[key], j.url) and j.id in j.url for j in jobs)
    assert all(j.title and j.location and j.employment_type for j in jobs)
    assert {j.employment_type for j in jobs} >= {"Intern", "Regular"}


@pytest.mark.parametrize("key", ["tiktok", "bytedance"])
def test_every_place_is_a_city_state_country_the_location_rule_places(key):
    """V4: every distinct place of the recorded read is placed in a country with no part left over, so the location rule
    decides it (an unplaced one would pass as unsure)."""
    jobs, _ = replay(key)
    places = {j.location for j in jobs}
    unplaced = {p for p in places if not countries(p)[0] or countries(p)[1]}
    assert not unplaced
    for p in places:
        us = "US" in countries(p)[0]
        assert location_decision(p, ["US"])[:2] == (us, False), p


@pytest.mark.parametrize("place, us", [
    ("San Jose, California, United States of America", True),
    ("Seattle, Washington, United States of America", True),
    ("Los Angeles, California, United States of America", True),
    ("Ashburn, Virginia, United States of America", True),
    ("London, England, United Kingdom", False),
    ("Singapore, Singapore", False),
    ("Toronto, Ontario, Canada", False),
    ("Taguig, Metro Manila, Philippines", False),
])
def test_named_places(place, us):
    assert location_decision(place, ["US"])[:2] == (us, False)


def test_place_walks_the_city_up_to_its_country():
    city = {"en_name": "San Jose", "parent": {"en_name": "California",
                                              "parent": {"en_name": "United States of America", "parent": None}}}
    assert tt.place(city) == "San Jose, California, United States of America"
    assert tt.place({"en_name": "Singapore", "parent": {"en_name": "Singapore", "parent": None}}) == "Singapore"


# lists that change during a read (V2) ------------------------------------------------------------------------------

def post(i):
    return {"id": str(7700000000000000000 + i), "title": f"Posting {i}", "recruit_type": {"en_name": "Regular"},
            "city_info": {"en_name": "San Jose", "parent": {"en_name": "California",
                                                            "parent": {"en_name": "United States of America"}}}}


class Site:
    """A search API whose list becomes `after` once `switch_after` pages have been answered."""

    def __init__(self, before, after=None, switch_after=1, refuse=None):
        self.lists, self.switch_after, self.pages, self.refuse = (before, after or before), switch_after, 0, refuse

    def post_json(self, url, json=None, headers=None):
        assert headers["website-path"] in ("tiktok", "en")
        self.pages += 1
        if self.refuse and self.refuse(self.pages):
            return self.refuse(self.pages)()
        cur = self.lists[1] if self.pages > self.switch_after else self.lists[0]
        off, lim = json["offset"], json["limit"]
        return {"code": 0, "message": "ok", "data": {"job_post_list": copy.deepcopy(cur[off:off + lim]),
                                                     "count": len(cur)}}


@pytest.fixture
def small_pages(monkeypatch):
    monkeypatch.setattr(tt, "PAGE", 5)


def plain_walk(site):
    """The read V2 guards against: offsets up to the first page's count, once."""
    got, off, count = {}, 0, None
    while count is None or off < count:
        d = site.post_json("u", json={"offset": off, "limit": tt.PAGE}, headers={"website-path": "tiktok"})["data"]
        count = d["count"] if count is None else count
        got.update((p["id"], p) for p in d["job_post_list"])
        off += tt.PAGE
    return set(got)


L0 = [post(i) for i in range(12)]
NEW = post(99)
CASES = {
    # (a) a posting is added on top after the first page: everything shifts down one
    "grows": [NEW, *L0],
    # (b) a posting of the first page closes after it was read: everything after it shifts up one (posting 5 skipped)
    "shrinks": [p for p in L0 if p["id"] != post(2)["id"]],
    # (c) one added on top and two of the first page closed: everything after them shifts up one (posting 5 skipped)
    "both": [NEW, *(p for p in L0 if p["id"] not in (post(1)["id"], post(2)["id"]))],
}


@pytest.mark.parametrize("case", CASES)
def test_a_list_that_changes_mid_read_loses_no_posting(small_pages, case):
    after = CASES[case]
    ctx = FetchContext()
    ids = {j.id for j in tt.LifeAtTikTok().fetch(Site(L0, after), {"site": "tiktok"}, ctx)}
    there_throughout = {p["id"] for p in L0} & {p["id"] for p in after}
    assert there_throughout <= ids
    if case == "grows":
        assert NEW["id"] in ids
    assert ctx.reported_total == len(after)  # the clean walk's count, checked with tolerance 0


@pytest.mark.parametrize("case", CASES)
def test_a_plain_offset_walk_fails_the_same_cases(small_pages, case):
    """The test above has teeth: a single walk up to the first count misses a posting in each case."""
    after = CASES[case]
    ids = plain_walk(Site(L0, after))
    there_throughout = {p["id"] for p in L0} & {p["id"] for p in after}
    assert not (there_throughout <= ids and (case != "grows" or NEW["id"] in ids))


def test_a_list_shorter_than_a_page_is_one_request():
    """The real page size: the whole list is one answer, a snapshot nothing can shift under (paging lost postings)."""
    site = Site(L0, CASES["both"])
    assert len(tt.LifeAtTikTok().fetch(site, {"site": "tiktok"})) == 12 and site.pages == 1


@pytest.mark.parametrize("key", ["tiktok", "bytedance"])
def test_the_recorded_read_is_one_request(key):
    cas = Cassette.load(CAS / f"{key}.json.gz")
    assert [e["method"] for e in cas.exchanges] == ["POST"] and '"limit":5000' in cas.exchanges[0]["body"].replace(" ", "")


def test_a_steady_list_is_read_in_one_walk(small_pages):
    site = Site(L0)
    assert len(tt.LifeAtTikTok().fetch(site, {"site": "tiktok"})) == 12
    assert site.pages == 3  # 5 + 5 + a short page of 2


def test_reads_past_the_first_count_while_pages_are_full_and_new(small_pages):
    """Ten postings counted, then five more added at the end mid-walk: the walk reads on to the short page."""
    first, grown = L0[:10], L0 + [post(i) for i in range(12, 15)]
    ids = {j.id for j in tt.LifeAtTikTok().fetch(Site(first, grown, switch_after=1), {"site": "tiktok"})}
    assert ids == {p["id"] for p in grown}


def test_a_list_that_never_settles_fails_the_poll(small_pages):
    class Churning(Site):
        def post_json(self, url, json=None, headers=None):
            self.lists = (self.lists[0], [post(1000 + self.pages), *self.lists[1]])  # one more on top every page
            return super().post_json(url, json=json, headers=headers)

    with pytest.raises(ShapeError, match="kept changing during 3 walks"):
        tt.LifeAtTikTok().fetch(Churning(L0, L0, switch_after=0), {"site": "tiktok"})


# refused pages (V5) -------------------------------------------------------------------------------------------------

def http_403():
    raise FetchError("HTTP 403 for POST …/search/job/posts")


def code_refusal():
    return {"code": -9000002, "message": "Server request failed", "data": None}


@pytest.mark.parametrize("site", ["tiktok", "bytedance"])
@pytest.mark.parametrize("refusal", [http_403, code_refusal])
@pytest.mark.parametrize("at_page", [1, 3])  # the first page, and the last of the walk (5 + 5 + 2)
def test_a_refused_page_fails_the_whole_poll(small_pages, site, refusal, at_page):
    src = Site(L0, refuse=lambda n: refusal if n == at_page else None)
    with pytest.raises((FetchError, ShapeError)):
        tt.LifeAtTikTok().fetch(src, {"site": site})
    assert src.pages == at_page  # nothing read after the refusal; no list was returned


@pytest.mark.parametrize("answer", [
    {"code": 0, "data": {"count": 3}},                       # no list
    {"code": 0, "data": {"job_post_list": []}},              # no count
    {"code": 0, "data": None},
    [],
])
def test_a_changed_answer_is_a_shape_error(answer):
    class Odd:
        def post_json(self, url, json=None, headers=None):
            return answer

    with pytest.raises(ShapeError):
        tt.LifeAtTikTok().fetch(Odd(), {"site": "tiktok"})


def test_a_posting_without_id_or_title_is_a_shape_error(small_pages):
    with pytest.raises(ShapeError):
        tt.LifeAtTikTok().fetch(Site([*L0[:3], {"id": "", "title": "x"}]), {"site": "bytedance"})


# TikTok and ByteDance list some of the same postings (V6) -----------------------------------------------------------

def test_a_posting_on_both_sites_is_stored_and_emailed_under_each_company(make_cfg, monkeypatch):
    """10 posting ids were on both sites on 2026-12-01. Accepted by the user: each company stores it and emails it once,
    so it reaches the user twice."""
    from internwatch.db import DB
    from internwatch.runner import RunOptions, Runner

    from conftest import FakeChecker, company, job

    cfg = make_cfg([company("tiktok", name="TikTok", category="big-tech", round="added"),
                    company("bytedance", name="ByteDance", category="big-tech", round="added")])
    base = [job("7700000000000000001", "Senior Software Engineer", location="San Jose, California, United States of America")]
    shared = job("7700000000000000002", "Software Engineer Intern (AI Agent) - 2027 Start",
                 location="San Jose, California, United States of America")
    db = DB(cfg.settings.path("db"))
    r = Runner(cfg, db=db, checker_fn=FakeChecker({"tiktok": [base, base + [shared]], "bytedance": [base, base + [shared]]}))
    monkeypatch.setattr(Runner, "online", lambda self: True)
    opts = RunOptions(crosscheck=False, send=False, scheduled_mail=False, force=True)
    r.run(opts)
    s = r.run(opts)
    assert s.new_matches == 2
    assert db.job("tiktok", shared.id)["matched"] and db.job("bytedance", shared.id)["matched"]
    new = [e for e in db.q("SELECT * FROM emails ORDER BY id") if e["kind"] == "new"]
    assert len(new) == 1 and "ByteDance (1)" in new[0]["subject"] and "TikTok (1)" in new[0]["subject"]


@pytest.mark.parametrize("name, url, owner", [
    ("TikTok", "https://lifeattiktok.com/search/7712474541516687621", "tiktok"),
    ("🔥 TikTok", "https://lifeattiktok.com/search/7712474541516687621", "tiktok"),
    ("ByteDance", "https://jobs.bytedance.com/en/position/7678450462765254965/detail", "bytedance"),
    ("🔥 ByteDance", "https://joinbytedance.com/search/7678450462765254965", "bytedance"),
    # a row crossing over goes to the company its link belongs to: the link outranks the name
    ("TikTok", "https://joinbytedance.com/search/7678450462765254965", "bytedance"),
    ("ByteDance", "https://lifeattiktok.com/search/7712474541516687621", "tiktok"),
    # Trackr's search links carry no posting: the name decides
    ("TikTok", "https://lifeattiktok.com/search?recruitment_id_list=202%2C301&keyword=", "tiktok"),
    ("TikTok Shop", "https://example.com/x", None),
])
def test_simplify_rows_go_to_the_company_by_link_then_name(name, url, owner):
    from internwatch import config as configmod
    from internwatch.crosscheck import CompanyIndex, Row

    cfg = configmod.load(REPO)
    idx = CompanyIndex(cfg.companies)
    assert idx.match(Row("simplify", "k", name, "Software Engineer Intern", "San Jose, CA", url, "", "")) == owner
