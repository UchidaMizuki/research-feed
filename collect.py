#!/usr/bin/env python3
"""Collect the past week's items listed in sources.toml.

    python collect.py          writes weekly/<ISO week>.md and docs/feed.xml
    python collect.py opml     writes feeds.opml

Standard library only (Python 3.11+). Titles, authors, venues and links only; no abstracts.
"""

import datetime as dt
import json
import os
import re
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

ROOT = Path(__file__).parent
REPO = "https://github.com/UchidaMizuki/research-feed"
KEEP_TYPES = {"article", "preprint", "review", "book-chapter", "book", "report", "dissertation"}
TRUNCATED = []  # sources with more new matches than max_per_topic, or more than one page
SEEDS, SEED_REFS = set(), set()  # OpenAlex ids of the seed works, and of the works they cite


def get(url, headers=None, tries=6):
    request = urllib.request.Request(url, headers={"User-Agent": f"research-feed ({REPO})", **(headers or {})})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read()
        except urllib.error.HTTPError as error:  # back off on rate limits and server errors
            if error.code not in (429, 500, 502, 503) or attempt == tries - 1:
                raise
            wait = error.headers.get("Retry-After", "")
            time.sleep(min(int(wait), 120) if wait.isdigit() else 2 ** (attempt + 1))


def parse_date(text):
    if not text:
        return None
    text = text.strip()
    try:
        return parsedate_to_datetime(text).date()
    except (TypeError, ValueError):
        pass
    try:
        return dt.date.fromisoformat(text[:10])
    except ValueError:
        return None  # e.g. NEP's "2026-11"


def parts(term):
    """Quoted phrases and bare words of one search term, lower-cased."""
    return [(a or b).lower() for a, b in re.findall(r'"([^"]+)"|(\S+)', term)]


def matches(text, terms):
    """True if every part of at least one term starts a word in text ("quotient" also matches "quotients")."""
    text = re.sub(r"[\u2010-\u2015]", "-", text.lower())
    return any(all(re.search(rf"\b{re.escape(p)}", text) for p in parts(term)) for term in terms)


def abstract(work):
    """Rebuild an abstract from OpenAlex's inverted index (used only for matching, never stored)."""
    index = work.get("abstract_inverted_index") or {}
    words = sorted((i, w) for w, positions in index.items() for i in positions)
    return " ".join(w for _, w in words)


# --- sources ---------------------------------------------------------------

def openalex(since, filter_=None, terms=None):
    """Works published since `since`. With `terms`, OpenAlex's relevance-ranked search is
    re-checked locally so that only works whose title or abstract contains a term are kept."""
    filters = [f"from_publication_date:{since}"] + ([filter_] if filter_ else [])
    params = {
        "filter": ",".join(filters),
        "per-page": "100",
        "select": "id,doi,title,publication_date,type,authorships,primary_location,referenced_works"
        + (",abstract_inverted_index" if terms else ""),
    }
    if terms:
        params["search"] = " OR ".join(f"({term})" for term in terms)
    time.sleep(1)  # stay well under OpenAlex's rate limit
    data = json.loads(get("https://api.openalex.org/works?" + urllib.parse.urlencode(params)))
    works = [w for w in data["results"] if w.get("type") in KEEP_TYPES and w.get("title")]
    if terms:
        works = [w for w in works if matches(f"{w['title']} {abstract(w)}", terms)]
    if data["meta"]["count"] > len(data["results"]) and not terms:
        TRUNCATED.append(f"{filter_}: first {len(data['results'])} of {data['meta']['count']}")
    for work in works:
        source = (work.get("primary_location") or {}).get("source") or {}
        yield {
            "title": work["title"],
            "link": work.get("doi") or work["id"],
            "date": work.get("publication_date"),
            "authors": [a["author"]["display_name"] for a in work.get("authorships", [])],
            "venue": source.get("display_name") or "",
            **score(work.get("referenced_works") or []),
        }


def load_seeds(dois):
    """Look up the seed works and everything they cite, 50 DOIs per request."""
    for i in range(0, len(dois), 50):
        params = {"filter": "doi:" + "|".join(dois[i:i + 50]), "per-page": "50", "select": "id,referenced_works"}
        for work in json.loads(get("https://api.openalex.org/works?" + urllib.parse.urlencode(params)))["results"]:
            SEEDS.add(work["id"])
            SEED_REFS.update(work.get("referenced_works") or [])


def score(references):
    """3 points per seed cited, 1 per reference shared with the seeds."""
    cited, shared = len(SEEDS.intersection(references)), len(SEED_REFS.intersection(references))
    return {"score": 3 * cited + shared, "cited": cited, "shared": shared}


def local(tag):
    return tag.rsplit("}", 1)[-1]


def feed(url, since, terms=None):
    root = ET.fromstring(get(url))
    for node in root.iter():
        if local(node.tag) not in {"item", "entry"}:
            continue
        fields = {}
        for child in node:
            name = local(child.tag)
            if name == "link" and child.get("href"):
                fields.setdefault("link", child.get("href"))
            elif child.text:
                fields.setdefault(name, child.text.strip())
        date = parse_date(fields.get("pubDate") or fields.get("published") or fields.get("updated") or fields.get("date"))
        if date and date.isoformat() < since:
            continue
        text = f"{fields.get('title', '')} {fields.get('description', '')} {fields.get('summary', '')}".lower()
        if terms is not None and not matches(text, terms):
            continue
        yield {
            "score": 0,
            "title": re.sub(r"\s+", " ", fields.get("title", "")),
            "link": fields.get("link") or fields.get("id", ""),
            "date": date.isoformat() if date else None,
            "authors": [fields["creator"]] if "creator" in fields else [],
            "venue": "",
        }


def releases(repo, since):
    token = os.environ.get("GITHUB_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    for release in json.loads(get(f"https://api.github.com/repos/{repo}/releases?per_page=10", headers)):
        date = (release.get("published_at") or "")[:10]
        if release.get("draft") or release.get("prerelease") or date < since:
            continue
        yield {"title": f"{repo} {release['tag_name']}", "link": release["html_url"], "date": date, "authors": [], "venue": "", "score": 0}


# --- output ----------------------------------------------------------------

def seen_links(week, limit=8):
    """Links listed in earlier weekly files, so an item is reported only once."""
    links = set()
    earlier = [p for p in sorted((ROOT / "weekly").glob("*.md")) if p.stem != week]
    for path in earlier[-limit:]:
        links.update(re.findall(r"\]\((\S+?)\)", path.read_text(encoding="utf-8")))
    return links


def line(item):
    authors = item["authors"]
    who = ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else "")
    parts = [p for p in (who, f"*{item['venue']}*" if item["venue"] else "", item["date"] or "") if p]
    title = item["title"].replace("[", "(").replace("]", ")")
    return f"- [{title}]({item['link']})" + (" — " + ", ".join(parts) if parts else "") + (f" · {reason(item)}" if item["score"] else "")


def reason(item):
    why = [f"cites {item['cited']} seed{'s' * (item['cited'] > 1)}"] if item["cited"] else []
    why += [f"{item['shared']} shared reference{'s' * (item['shared'] > 1)}"] if item["shared"] else []
    return f"score {item['score']} ({', '.join(why)})"


def collect():
    sources = tomllib.loads((ROOT / "sources.toml").read_text(encoding="utf-8"))
    today = dt.date.today()
    since = (today - dt.timedelta(days=sources.get("days", 7))).isoformat()
    week = (today - dt.timedelta(days=7)).strftime("%G-W%V")
    topics = [t for t in sources.get("topics", []) if t.get("status", "active") != "dormant"]
    terms = [term for t in topics for term in t["terms"]]

    tasks = []  # (section, label, thunk)
    if sources.get("citations"):
        cites = "cites:" + "|".join(sources["citations"])
        tasks.append(("Citations", "citations", lambda: openalex(since, cites)))
    limit = sources.get("max_per_topic", 20)
    for t in topics:
        tasks.append((t["name"], t["id"], lambda t=t: openalex(since, terms=t["terms"]), limit))
    for a in sources.get("authors", []):
        tasks.append(("Authors", a["name"], lambda a=a: openalex(since, f"author.id:{a['openalex']}")))
    for j in sources.get("journals", []):
        tasks.append(("Journals", j["name"], lambda j=j: openalex(since, f"primary_location.source.id:{j['openalex']}")))
    for f in sources.get("feeds", []):
        tasks.append(("Feeds", f["name"], lambda f=f: feed(f["url"], since, terms if f.get("filter") else None)))
    for group in sources.get("releases", []):
        for repo in group["repos"]:
            tasks.append(("Releases", repo, lambda repo=repo: releases(repo, since)))

    seen, sections, failed = seen_links(week), {}, []
    try:
        load_seeds(sources.get("seeds", []))
    except Exception as error:
        failed.append(f"seeds: {type(error).__name__}: {error}")
    for section, label, thunk, *cap in tasks:
        try:
            added = 0
            for item in thunk():
                if item["link"] and item["link"] not in seen:
                    if cap and added == cap[0]:
                        TRUNCATED.append(f"{label}: {cap[0]} most relevant new matches kept")
                        break
                    seen.add(item["link"])
                    sections.setdefault(section, []).append(item)
                    added += 1
        except Exception as error:  # one broken source must not stop the run
            failed.append(f"{label}: {type(error).__name__}: {error}")
    for items in sections.values():
        items.sort(key=lambda i: -i["score"])  # stable: ties keep the source's order
    top = sorted((i for xs in sections.values() for i in xs if i["score"]), key=lambda i: -i["score"])
    highlights = top[: sources.get("highlights", 10)]

    lines = [f"# {week}", "", f"Items published from {since} to {today} and not listed in earlier weeks. Collected automatically; not curated.", ""]
    if highlights:
        lines += ["## Most related to the seeds", ""] + [line(i) for i in highlights] + [""]
    for section, items in sections.items():
        lines += [f"## {section}", ""] + [line(i) for i in items] + [""]
    if failed:
        lines += ["## Failed sources", ""] + [f"- {f}" for f in failed] + [""]
    if TRUNCATED:
        lines += ["## Truncated", "", "Sources with more matches than were kept:", ""] + [f"- {q}" for q in TRUNCATED] + [""]
    (ROOT / "weekly").mkdir(exist_ok=True)
    (ROOT / "weekly" / f"{week}.md").write_text("\n".join(lines), encoding="utf-8")

    now = format_datetime(dt.datetime.now(dt.timezone.utc))
    items = [
        f"<item><title>{escape(i['title'])}</title><link>{escape(i['link'])}</link>"
        f"<guid>{escape(i['link'])}</guid><category>{escape(s)}</category>"
        f"<description>{escape(line(i))}</description></item>"
        for s, xs in sections.items() for i in xs
    ]
    rss = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>'
        f"<title>research-feed</title><link>{REPO}</link>"
        f"<description>Weekly research items, {week}</description><lastBuildDate>{now}</lastBuildDate>"
        + "".join(items) + "</channel></rss>\n"
    )
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "feed.xml").write_text(rss, encoding="utf-8")
    shown = {"Most related to the seeds": highlights, **sections} if highlights else sections
    (ROOT / "docs" / "index.html").write_text(page(week, since, today, shown), encoding="utf-8")
    print(f"{week}: {sum(map(len, sections.values()))} items, {len(failed)} failed sources")
    Path(os.environ.get("GITHUB_OUTPUT", os.devnull)).open("a").write(f"week={week}\n")


def page(week, since, today, sections):
    """A single static HTML page: this week's items and links to earlier weeks."""
    def entry(i):
        meta = ", ".join(p for p in (", ".join(i["authors"][:3]) + (" et al." if len(i["authors"]) > 3 else ""), i["venue"], i["date"] or "", reason(i) if i["score"] else "") if p)
        return f'<li><a href={quoteattr(i["link"])}>{escape(i["title"])}</a><br><small>{escape(meta)}</small></li>'
    body = "".join(f"<h2>{escape(s)}</h2><ul>{''.join(entry(i) for i in xs)}</ul>" for s, xs in sections.items())
    weeks = sorted((p.stem for p in (ROOT / "weekly").glob("*.md")), reverse=True)
    archive = " · ".join(f'<a href="{REPO}/blob/main/weekly/{w}.md">{w}</a>' for w in weeks)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>research-feed {week}</title><link rel="alternate" type="application/rss+xml" href="feed.xml">
<style>body{{font-family:system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;line-height:1.5}}li{{margin:.5rem 0}}small{{color:#666}}</style>
</head><body><h1>research-feed {week}</h1>
<p>Items published from {since} to {today} and not listed in earlier weeks. Collected automatically; not curated. <a href="feed.xml">RSS</a> · <a href="{REPO}">Source</a></p>
{body}{metrics_note()}<h2>Earlier weeks</h2><p>{archive}</p></body></html>
"""


def metrics_note():
    """One line on the page from the last row of metrics.csv, if there is one."""
    path = ROOT / "metrics.csv"
    rows = path.read_text(encoding="utf-8").splitlines()[1:] if path.exists() else []
    if not rows:
        return ""
    month, shown, hits, recent, listed = rows[-1].split(",")
    return (f'<h2>How well it works</h2><p>{month}: {hits} of {shown} top items were saved to the maintainer\'s library; '
            f'{listed} of {recent} recent papers they saved had been listed here first. '
            f'<a href="{REPO}/blob/main/metrics.csv">All months</a></p>')


def opml():
    sources = tomllib.loads((ROOT / "sources.toml").read_text(encoding="utf-8"))
    groups = {
        "Journals": [(j["name"], j["feed"]) for j in sources.get("journals", []) if "feed" in j],
        "Feeds": [(f["name"], f["url"]) for f in sources.get("feeds", [])],
        "Releases": [(r, f"https://github.com/{r}/releases.atom") for g in sources.get("releases", []) for r in g["repos"]],
    }
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<opml version="2.0">', "<head><title>research-feed</title></head>", "<body>"]
    for group, feeds in groups.items():
        lines.append(f"<outline text={quoteattr(group)}>")
        lines += [f'<outline type="rss" text={quoteattr(n)} xmlUrl={quoteattr(u)}/>' for n, u in feeds]
        lines.append("</outline>")
    lines += ["</body>", "</opml>", ""]
    (ROOT / "feeds.opml").write_text("\n".join(lines), encoding="utf-8")


def weekly_dois():
    """For each weekly file: the Monday it was published, its top DOIs and all its DOIs."""
    out = []
    for path in sorted((ROOT / "weekly").glob("*.md")):
        year, week = map(int, path.stem.split("-W"))
        text = path.read_text(encoding="utf-8")
        top = text.split("## Most related to the seeds", 1)[1].split("\n## ", 1)[0] if "## Most related" in text else ""
        dois = lambda t: {m.lower() for m in re.findall(r"\]\(https://doi\.org/(\S+?)\)", t)}
        out.append((dt.date.fromisocalendar(year, week, 1) + dt.timedelta(days=7), dois(top), dois(text)))
    return out


def metrics(saved_csv, month=None):
    """Append one row to metrics.csv from a private list of saved papers (doi,added[,published]).

    top_saved/top_shown: top items of the month's weekly files (not already saved) that were saved later.
    recent_listed/recent_saved: papers saved in the month within 60 days of publication that a weekly
    file listed before they were saved. Only counts are written; the input file is never committed.
    """
    import csv
    today = dt.date.today()
    month = month or (today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")
    saved = {}
    with open(saved_csv, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            doi = row["doi"].lower().removeprefix("https://doi.org/").strip()
            if doi:
                saved[doi] = (dt.date.fromisoformat(row["added"][:10]), parse_date(row.get("published")))
    weeks = weekly_dois()
    shown = {}  # top DOI -> first Monday it was listed, for weekly files published in the month
    for published, top, _ in weeks:
        if published.strftime("%Y-%m") == month:
            for doi in top:
                shown.setdefault(doi, published)
    shown = {d: f for d, f in shown.items() if not (d in saved and saved[d][0] < f)}  # drop papers saved before listing
    hits = sum(doi in saved for doi in shown)
    recent = {d: (a, p) for d, (a, p) in saved.items() if a.strftime("%Y-%m") == month and p and 0 <= (a - p).days <= 60}
    listed = sum(any(doi in alldois and published <= added for published, _, alldois in weeks)
                 for doi, (added, _) in recent.items())
    path = ROOT / "metrics.csv"
    rows = path.read_text(encoding="utf-8").splitlines()[1:] if path.exists() else []
    rows = [r for r in rows if not r.startswith(month + ",")]
    rows.append(f"{month},{len(shown)},{hits},{len(recent)},{listed}")
    path.write_text("\n".join(["month,top_shown,top_saved,recent_saved,recent_listed", *sorted(rows)]) + "\n", encoding="utf-8")
    print(rows[-1] if rows else "")


if __name__ == "__main__":
    if sys.argv[1:2] == ["metrics"]:
        metrics(*sys.argv[2:4])
    else:
        opml() if sys.argv[1:] == ["opml"] else collect()
