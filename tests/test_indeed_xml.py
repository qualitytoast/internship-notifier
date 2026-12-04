"""The reader of a careers site's job feed in Indeed's XML format (ServiceNow's careers.servicenow.com, added 2026-12-04):
the recorded read, its places (V4), a feed that is one snapshot (V2), and refused or broken answers (V5)."""
import copy
import re

import pytest

from internwatch.adapters import get_checker
from internwatch.adapters import indeed_xml as ix
from internwatch.adapters.base import FetchContext
from internwatch.http import Cassette, Http
from internwatch.locations import countries, location_decision
from internwatch.models import FetchError, ShapeError

from conftest import REPO

CAS = REPO / "tests" / "fixtures" / "cassettes" / "servicenow-feed.json.gz"
URL = "https://careers.servicenow.com/jobs/xml/?rss=true"


def replay(ctx=None, edit=None):
    cas = Cassette.load(CAS)
    if edit is not None:
        cas = Cassette(exchanges=[edit(copy.deepcopy(e)) for e in cas.exchanges], meta=cas.meta)
    return get_checker("indeed_xml").fetch(Http(replay=cas), cas.meta["settings"], ctx), cas


class Feed:
    """An Http that answers every GET with one body (and counts the requests)."""

    def __init__(self, body: str, status: int = 200):
        self.body, self.status, self.requests = body, status, 0

    def get(self, url, **kw):
        self.requests += 1
        if self.status >= 400:
            raise FetchError(f"HTTP {self.status} for GET {url}")
        return type("R", (), {"content": self.body.encode(), "status": self.status})()


def job(jid="jbr0000001", title="Software Engineer Intern", city="Santa Clara", state="California",
        country="United States of America", remote="", jobtype="", category="Engineering, Product, & Tech",
        date="Wed, 25 Nov 2026 00:00:00 GMT", description="<p>Build <b>things</b>.</p>"):
    def tag(name, value):
        return f"<{name}><![CDATA[{value}]]></{name}>"
    return ("<job>" + tag("title", title) + tag("date", date) + tag("requisitionid", jid.upper())
            + tag("referencenumber", jid.upper()) + tag("apijobid", jid)
            + tag("url", f"https://careers.servicenow.com/jobs/{jid}/slug/") + tag("company", "ServiceNow")
            + tag("city", city) + tag("state", state) + tag("country", country) + tag("postalcode", "")
            + tag("description", description) + tag("jobtype", jobtype) + tag("category", category)
            + tag("remotetype", remote) + "</job>")


def feed(*jobs):
    return ('<?xml version="1.0" encoding="utf-8" standalone="yes"?><source><publisher>ServiceNow</publisher>'
            "<publisherUrl>https://careers.servicenow.com/</publisherUrl>" + "".join(jobs) + "</source>")


def fetch(body, ctx=None):
    http = Feed(body)
    return ix.IndeedXml().fetch(http, {"url": URL}, ctx), http


# the recorded read ------------------------------------------------------------------------------------------------

def test_reads_every_posting_of_the_feed_once():
    """V1: the recorded feed's 919 postings were the careers page's own total ("Displaying 1 to 20 of 919", rendered in
    Chrome the same minute) and the 919 ids of the site's sitemap."""
    ctx = FetchContext()
    jobs, cas = replay(ctx)
    assert len(jobs) == len({j.id for j in jobs}) == cas.meta["count"] == 919
    assert ctx.degraded is None
    assert all(re.fullmatch(r"jbr\d{7}", j.id) for j in jobs)
    assert all(re.fullmatch(rf"https://careers\.servicenow\.com/jobs/{j.id}/[\w%-]+/", j.url) for j in jobs)  # Japanese
    # titles' slugs are percent-encoded
    assert all(j.title and re.fullmatch(r"\d{4}-\d{2}-\d{2}", j.posted or "") for j in jobs)
    assert {j.employment_type for j in jobs} == {"Regular", ""}
    assert sum(1 for j in jobs if j.department) == 898 and all(len(j.snippet) > 500 for j in jobs)  # 21 have no category


def test_one_request_reads_the_whole_list():
    """V2: the feed is one answer, so a posting added or closed during a read can't shift a page under it."""
    _, http = fetch(feed(job("jbr0000001"), job("jbr0000002")))
    assert http.requests == 1


def test_every_place_is_one_the_location_rule_places():
    """V4: every place of the recorded read is placed in a country with nothing left over, except the two postings whose
    city is the feed's placeholder "[Unknown]" (left empty, as the filters treat an unrecognised place)."""
    jobs, _ = replay()
    assert sorted(j.title for j in jobs if not j.location) == [
        "CRM Service Delivery GTM Sr Manager", "Senior Manager, Digital Technology Operating Model & Growth Strategy"]
    places = {j.location for j in jobs if j.location}
    assert not {p for p in places if not countries(p)[0] or countries(p)[1]}
    for p in places:
        assert location_decision(p, ["US"])[:2] == ("US" in countries(p)[0], False), p
    us = [j for j in jobs if j.location and "US" in countries(j.location)[0]]
    assert (len(us), len(jobs) - len(us)) == (485, 434)


@pytest.mark.parametrize("fields, place", [
    (dict(city="Santa Clara", state="California", country="United States of America"),
     "Santa Clara, California, United States of America"),
    (dict(city="Dublin", state="", country="Ireland"), "Dublin, Ireland"),
    (dict(city="Singapore", state="Singapur", country="Singapore"), "Singapore, Singapur"),
    (dict(city="Charlottesville", state="Virginia", country="United States of America", remote="Fully remote"),
     "Charlottesville, Virginia, United States of America (Fully remote)"),
    (dict(city="[Unknown]", state="", country=""), ""),
])
def test_place_is_city_state_country(fields, place):
    (j,), _ = fetch(feed(job(**fields)))
    assert j.location == place


def test_a_posting_gives_its_type_category_date_and_description():
    (j,), _ = fetch(feed(job(jobtype="Regular", category="Security")))
    assert (j.employment_type, j.department, j.posted, j.snippet) == ("Regular", "Security", "2026-11-25",
                                                                      "Build things .")


def test_a_posting_listed_once_per_city_is_one_posting_with_both_places():
    jobs, _ = fetch(feed(job("jbr0000001", city="Kirkland", state="Washington"), job("jbr0000002"),
                         job("JBR0000001", city="San Diego")))
    assert [(j.id, j.location) for j in jobs] == [
        ("jbr0000001", "Kirkland, Washington, United States of America; "
                       "San Diego, California, United States of America"),
        ("jbr0000002", "Santa Clara, California, United States of America")]


# refused and broken answers (V5) ---------------------------------------------------------------------------------

def test_a_refused_feed_fails_the_poll():
    with pytest.raises(FetchError):
        ix.IndeedXml().fetch(Feed("", status=403), {"url": URL}, FetchContext())


@pytest.mark.parametrize("body", [
    "<!DOCTYPE html><html><head><title>Just a moment...</title></head><body></body></html>",  # a challenge page
    '<?xml version="1.0"?><source><job><title>Cut off',  # an answer cut short
    "",
])
def test_an_answer_that_isnt_the_feed_fails_the_poll(body):
    with pytest.raises(ShapeError):
        fetch(body, FetchContext())


def test_a_feed_under_another_root_fails_the_poll():
    with pytest.raises(ShapeError, match="not <source>"):
        fetch('<?xml version="1.0"?><rss><channel></channel></rss>', FetchContext())


def test_a_posting_without_an_id_or_title_is_skipped_and_reported():
    ctx = FetchContext()
    jobs, _ = fetch(feed(job("jbr0000001"), job(""), job("jbr0000003", title="")), ctx)
    assert [j.id for j in jobs] == ["jbr0000001"]
    assert "skipped 2 postings without an id or title" in ctx.degraded


def test_a_feed_of_only_unusable_postings_fails_the_poll():
    with pytest.raises(ShapeError):
        fetch(feed(job(""), job("jbr0000002", title="")), FetchContext())


def test_an_empty_feed_is_an_empty_list_for_the_health_checks_to_judge():
    """The feed itself can't tell an empty board from a broken one: a 0 after a healthy count is health.py's `zero`
    alert, as for every reader."""
    jobs, _ = fetch(feed(), FetchContext())
    assert jobs == []


def test_the_recorded_feed_with_its_entities_and_markup_left_whole():
    """A posting edited in the recording (no id) is skipped while the other 918 are read."""
    def no_id(e):
        e["text"] = e["text"].replace("<apijobid><![CDATA[jbr0002534]]></apijobid>", "<apijobid></apijobid>", 1)
        return e
    ctx = FetchContext()
    jobs, _ = replay(ctx, no_id)
    assert len(jobs) == 918 and "jbr0002534" not in {j.id for j in jobs} and "skipped 1" in ctx.degraded
