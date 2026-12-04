"""A careers site's own job feed in Indeed's XML format: every posting, with its description, in one answer.

settings: url: https://careers.servicenow.com/jobs/xml/?rss=true

GET <url> → <source><publisher/><publisherUrl/><lastBuildDate/><job>…</job>…</source>, each job:
  <title/> <apijobid/> (the id in the job's link: jbr0002534) <requisitionid/> <referencenumber/> (JBR0002534)
  <url/> <date/> (the posting date, "Fri, 04 Dec 2026 00:00:00 GMT") <city/> <state/> <country/> <postalcode/>
  <remotetype/> ("Fully remote" or empty) <jobtype/> ("Regular", or empty for internships) <category/>
  <description/> (HTML) <company/> <sourcename/> <lastactivitydate/> <email/>
A job's place is "City, State, Country", with "(Fully remote)" after it when remotetype says so ("[Unknown]", the feed's
placeholder city, is left out: the filters treat an empty place and an unrecognised one alike); its category is the
department and its jobtype the employment type. One answer is one snapshot (no paging), so nothing can shift during a
read. A posting listed twice (one row per city, as Jobvite's feed does) is merged, its places joined.

An answer that isn't XML, or whose root isn't <source>, fails the poll. A posting without an id or title is skipped
and marks the poll degraded; if none is left, the poll fails. The feed gives no total: the site's sitemap, read
daily by moves.py J (settings.yaml liveness.job_lists), is the independent list that a posting missing from the
feed would show up against.

ServiceNow (careers.servicenow.com, December 2026): ServiceNow moved its postings off SmartRecruiters on 2026-12-03 to
a new hiring system behind its Umbraco careers site (its talent community is on servicenow.avature.net, which refuses
public connections). The site's job pages answer scripts 403 (Cloudflare); the feed and sitemap.xml answered scripts
on 2026-12-04, and every request to the host goes through the run's Chrome (host group `servicenow` in settings.yaml).
The feed listed 920 postings, the same 920 ids as the sitemap. See discovery/notes/servicenow.md.
"""
from __future__ import annotations

from email.utils import parsedate_to_datetime

from lxml import etree

from ..models import Job
from .base import Checker, html_text, need, register, report_skipped

PARSER = dict(huge_tree=True, recover=False, resolve_entities=False, no_network=True)
UNKNOWN = "[Unknown]"  # the feed's placeholder city (2 of ServiceNow's 920 on 2026-12-04, no state or country)


def _place(city: str, state: str, country: str, remote: str) -> str:
    parts = []
    for p in (city, state, country):
        if p and p != UNKNOWN and p not in parts:
            parts.append(p)
    place = ", ".join(parts)
    if remote:
        place = f"{place} ({remote})" if place else remote
    return place


@register
class IndeedXml(Checker):
    type = "indeed_xml"

    def describe(self, s):
        return f"GET {s['url']} (every posting in one XML answer)"

    def fetch(self, http, s, ctx=None):
        url = s["url"]
        resp = http.get(url, timeout=120)
        try:
            root = etree.fromstring(resp.content, parser=etree.XMLParser(**PARSER))
        except etree.XMLSyntaxError as e:
            need(False, f"indeed_xml: {url} is not XML ({str(e)[:120]})")
        need(root is not None and root.tag == "source",
             f"indeed_xml: {url}: root element is <{getattr(root, 'tag', None)}>, not <source>")
        jobs: dict[str, Job] = {}
        skipped = 0
        for el in root.iter("job"):
            def t(tag):
                x = el.find(tag)
                return (x.text or "").strip() if x is not None and x.text else ""
            jid, title = t("apijobid").lower(), t("title")
            if not jid or not title:
                skipped += 1
                continue
            place = _place(t("city"), t("state"), t("country"), t("remotetype"))
            if jid in jobs:  # one row per city: one posting, several places
                old = jobs[jid]
                if place and place not in old.location.split("; "):
                    old.location = f"{old.location}; {place}" if old.location else place
                continue
            jobs[jid] = Job(
                id=jid,
                title=title,
                location=place,
                url=t("url"),
                posted=_rfc822_date(t("date")),
                department=t("category"),
                employment_type=t("jobtype"),
                snippet=html_text(t("description")),
            )
        report_skipped(ctx, skipped, len(jobs),
                       f"indeed_xml: {url}: skipped {skipped} postings without an id or title")
        return list(jobs.values())


def _rfc822_date(value: str) -> str | None:
    """'Fri, 04 Dec 2026 00:00:00 GMT' → '2026-12-04'."""
    if not value:
        return None
    try:
        return parsedate_to_datetime(value).date().isoformat()
    except (TypeError, ValueError):
        return None
