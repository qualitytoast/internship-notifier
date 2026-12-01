"""ByteDance's own hiring system, behind TikTok's lifeattiktok.com and ByteDance's joinbytedance.com.

settings: site: tiktok | bytedance
POST <api>/search/job/posts {"limit": 5000, "offset": 0, …} → data.job_post_list, data.count: the search API each
site's search page calls (api.lifeattiktok.com and jobs.bytedance.com, both /api/v1/public/supplier). Every request to
these hosts goes through the run's Chrome (host group `bytedance` in settings.yaml), though both answered scripts when
they were added (2026-12-01): the user chose Chrome for them. Neither asks for a token. (jobs.bytedance.com/en/position,
whose older career-site API took a CSRF token it didn't check, now sends visitors to joinbytedance.com, and gives
each city without its state and country.)

A page that is refused (HTTP 4xx/5xx after Http's retries) or answers with a JSON code other than 0 fails the poll:
a partial list is never returned.

Paging is unreliable here: the lists are roughly newest-first (by update, not by id), the API offers no sort, and
on 2026-12-01 three walks of 200 a page in a row each got a posting twice and missed two while the count held at
3,391 (postings sharing a sort key come back in any order). So the whole list is asked for in ONE page of up to PAGE
postings (TikTok's 3,391 in 3.9 s, 15 MB; ByteDance's 1,309 in 2.5 s): one answer is one snapshot, and nothing can
shift under it. Only a list longer than PAGE is paged, and then a walk reads past the first count while its pages are
full and bring new postings, and is clean when the count stayed the same throughout, no posting came twice and it
collected exactly that count. Up to WALKS walks are made until one is clean; the jobs of every walk are returned (one
closed mid-read stays one more day). No clean walk fails the poll.
"""
from __future__ import annotations

from ..models import Job, ShapeError
from .base import Checker, check_total, need, register

PAGE = 5000         # the whole list in one answer: both sites honored 5,000 a page (2026-12-01)
WALKS = 3
MAX_PAGES = 100     # 20,000 postings: an offset the site ignores can't loop forever

SITES = {
    "tiktok": {
        "search": "https://api.lifeattiktok.com/api/v1/public/supplier/search/job/posts",
        "path": "tiktok",
        "url": "https://lifeattiktok.com/search/{id}",
    },
    "bytedance": {
        "search": "https://jobs.bytedance.com/api/v1/public/supplier/search/job/posts",
        "path": "en",
        "url": "https://joinbytedance.com/search/{id}",
    },
}


def place(city: dict | None) -> str:
    """'San Jose, California, United States of America' from a city and its parents (state, country)."""
    names, node = [], city
    while isinstance(node, dict):
        name = node.get("en_name") or node.get("i18n_name") or node.get("name")
        if name and name not in names:
            names.append(name)
        node = node.get("parent")
    return ", ".join(names)


def _text(v) -> str:
    if isinstance(v, dict):
        return v.get("en_us") or v.get("i18n") or v.get("en_name") or ""
    return v or ""


@register
class LifeAtTikTok(Checker):
    type = "lifeattiktok"

    def describe(self, s):
        return f"{SITES[s['site']]['search']} (all postings, {PAGE} a page)"

    def fetch(self, http, s, ctx=None):
        site = s["site"]
        need(site in SITES, f"lifeattiktok: unknown site {site!r}")
        conf = SITES[site]
        headers = {"Content-Type": "application/json", "accept-language": "en-US", "website-path": conf["path"]}
        jobs: dict[str, Job] = {}
        tries = []
        for _ in range(WALKS):
            seen, counts, repeated = self._walk(http, site, conf, headers)
            jobs.update(seen)
            tries.append(f"counts {counts[0]}..{counts[-1]}, {len(seen)} read{', repeats' if repeated else ''}")
            if len(set(counts)) == 1 and not repeated and len(seen) == counts[-1]:
                check_total(len(seen), counts[-1], site, tolerance=0)
                if ctx is not None:
                    ctx.reported_total = counts[-1]
                return list(jobs.values())
        raise ShapeError(f"{site}: the list kept changing during {WALKS} walks ({'; '.join(tries)})")

    def _walk(self, http, site, conf, headers):
        seen: dict[str, Job] = {}
        counts: list[int] = []
        repeated = False
        offset = 0
        for _ in range(MAX_PAGES):
            posts, count = self._page(http, site, conf, headers, offset)
            counts.append(count)
            fresh = 0
            for p in posts:
                job = self._job(site, conf, p)
                if job.id in seen:
                    repeated = True
                else:
                    fresh += 1
                seen[job.id] = job
            offset += len(posts)
            if len(posts) < PAGE:
                return seen, counts, repeated  # a short page is the end of the list
            if offset >= count and not fresh:
                return seen, counts, repeated  # past the count, a full page of postings already read
        raise ShapeError(f"{site}: still reading after {MAX_PAGES} pages ({offset} postings)")

    def _page(self, http, site, conf, headers, offset):
        body = {"recruitment_id_list": [], "job_category_id_list": [], "subject_id_list": [],
                "location_code_list": [], "keyword": "", "limit": PAGE, "offset": offset}
        d = http.post_json(conf["search"], json=body, headers=headers)
        need(isinstance(d, dict), f"{site}: unexpected search answer at offset {offset}")
        need(d.get("code") == 0, f"{site}: search answered code {d.get('code')} {str(d.get('message'))[:120]} "
                                 f"at offset {offset}")
        data = d.get("data")
        need(isinstance(data, dict), f"{site}: search answer without data at offset {offset}")
        posts, count = data.get("job_post_list"), data.get("count")
        need(isinstance(posts, list) and isinstance(count, int), f"{site}: job_post_list or count missing")
        return posts, count

    def _job(self, site, conf, p) -> Job:
        need(isinstance(p, dict) and p.get("id") and p.get("title"), f"{site}: posting without id/title")
        main = p.get("city_info") if isinstance(p.get("city_info"), dict) else {}
        more = [c for c in (p.get("city_list") or []) if isinstance(c, dict) and c.get("code") != main.get("code")]
        places = list(dict.fromkeys(x for x in (place(c) for c in [main, *more]) if x))
        subject = _text((p.get("job_subject") or {}).get("name"))
        snippet = "\n".join(x for x in (subject, p.get("description") or "", p.get("requirement") or "") if x)
        return Job(
            id=str(p["id"]),
            title=p["title"],
            location="; ".join(places),
            url=conf["url"].format(id=p["id"]),
            snippet=snippet,
            department=(p.get("job_category") or {}).get("en_name") or "",
            employment_type=(p.get("recruit_type") or {}).get("en_name") or "",
        )
