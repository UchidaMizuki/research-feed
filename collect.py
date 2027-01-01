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
import tomllib
import urllib.parse
import urllib.request
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

ROOT = Path(__file__).parent
REPO = "https://github.com/UchidaMizuki/research-feed"
SKIP_TYPES = {"paratext", "erratum", "retraction", "editorial"}
TRUNCATED = []  # OpenAlex queries with more results than one page


def get(url, headers=None):
    request = urllib.request.Request(url, headers={"User-Agent": f"research-feed ({REPO})", **(headers or {})})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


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
    """True if every part of at least one term occurs in text."""
    return any(all(p in text for p in parts(term)) for term in terms)


# --- sources ---------------------------------------------------------------

def openalex(since, filter_=None, query=None):
    filters = [f"from_publication_date:{since}"] + ([filter_] if filter_ else [])
    params = {
        "filter": ",".join(filters),
        "per-page": "100",
        "select": "id,doi,title,publication_date,type,authorships,primary_location",
    }
    if query:
        params["search"] = query
    data = json.loads(get("https://api.openalex.org/works?" + urllib.parse.urlencode(params)))
    if data["meta"]["count"] > len(data["results"]):
        TRUNCATED.append(f"{query or filter_}: {len(data['results'])} of {data['meta']['count']}")
    for work in data["results"]:
        if work.get("type") in SKIP_TYPES or not work.get("title"):
            continue
        source = (work.get("primary_location") or {}).get("source") or {}
        yield {
            "title": work["title"],
            "link": work.get("doi") or work["id"],
            "date": work.get("publication_date"),
            "authors": [a["author"]["display_name"] for a in work.get("authorships", [])],
            "venue": source.get("display_name") or "",
        }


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
        yield {"title": f"{repo} {release['tag_name']}", "link": release["html_url"], "date": date, "authors": [], "venue": ""}


# --- output ----------------------------------------------------------------

def seen_links(limit=8):
    links = set()
    for path in sorted((ROOT / "weekly").glob("*.md"))[-limit:]:
        links.update(re.findall(r"\]\((\S+?)\)", path.read_text(encoding="utf-8")))
    return links


def line(item):
    authors = item["authors"]
    who = ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else "")
    parts = [p for p in (who, f"*{item['venue']}*" if item["venue"] else "", item["date"] or "") if p]
    title = item["title"].replace("[", "(").replace("]", ")")
    return f"- [{title}]({item['link']})" + (" — " + ", ".join(parts) if parts else "")


def collect():
    sources = tomllib.loads((ROOT / "sources.toml").read_text(encoding="utf-8"))
    today = dt.date.today()
    since = (today - dt.timedelta(days=7)).isoformat()
    week = dt.date.fromisoformat(since).strftime("%G-W%V")
    topics = [t for t in sources.get("topics", []) if t.get("status", "active") != "dormant"]
    terms = [term for t in topics for term in t["terms"]]

    tasks = []  # (section, label, thunk)
    if sources.get("citations"):
        cites = "cites:" + "|".join(sources["citations"])
        tasks.append(("Citations", "citations", lambda: openalex(since, cites)))
    for t in topics:
        query = " OR ".join(f"({term})" for term in t["terms"])
        tasks.append((t["name"], t["id"], lambda query=query: openalex(since, query=query)))
    for a in sources.get("authors", []):
        tasks.append(("Authors", a["name"], lambda a=a: openalex(since, f"author.id:{a['openalex']}")))
    for j in sources.get("journals", []):
        tasks.append(("Journals", j["name"], lambda j=j: openalex(since, f"primary_location.source.id:{j['openalex']}")))
    for f in sources.get("feeds", []):
        tasks.append(("Feeds", f["name"], lambda f=f: feed(f["url"], since, terms if f.get("filter") else None)))
    for group in sources.get("releases", []):
        for repo in group["repos"]:
            tasks.append(("Releases", repo, lambda repo=repo: releases(repo, since)))

    seen, sections, failed = seen_links(), {}, []
    for section, label, thunk in tasks:
        try:
            for item in thunk():
                if item["link"] and item["link"] not in seen:
                    seen.add(item["link"])
                    sections.setdefault(section, []).append(item)
        except Exception as error:  # one broken source must not stop the run
            failed.append(f"{label}: {type(error).__name__}: {error}")

    lines = [f"# {week}", "", f"Items published from {since} to {today}. Collected automatically; not curated.", ""]
    for section, items in sections.items():
        lines += [f"## {section}", ""] + [line(i) for i in items] + [""]
    if failed:
        lines += ["## Failed sources", ""] + [f"- {f}" for f in failed] + [""]
    if TRUNCATED:
        lines += ["## Truncated queries", "", "Narrow these terms:", ""] + [f"- {q}" for q in TRUNCATED] + [""]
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
    print(f"{week}: {sum(map(len, sections.values()))} items, {len(failed)} failed sources")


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


if __name__ == "__main__":
    opml() if sys.argv[1:] == ["opml"] else collect()
