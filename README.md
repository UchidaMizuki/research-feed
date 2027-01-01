# research-feed

A weekly, automatically collected list of new research items: journal articles, preprints and working papers, software releases, and statistics release pages.

Nothing here is curated. Each Monday a GitHub Actions job queries the sources in [`sources.toml`](sources.toml) for works published in the past 30 days (`days`) that earlier weeks have not listed, and writes:

- `weekly/<ISO week>.md`: the week's items, grouped by topic, journal, feed and release
- `docs/index.html` and `docs/feed.xml`: the same items as a web page and an RSS feed, published at <https://uchidamizuki.com/research-feed/>
- `feeds.opml`: the underlying feeds, for any feed reader

Only titles, authors, venues, dates and links are stored. Abstracts are not copied.

## How it works

```mermaid
flowchart LR
  S[sources.toml] --> A[GitHub Actions, every Monday]
  O[OpenAlex, RSS, GitHub releases] --> A
  A --> W[weekly/ISO week.md]
  A --> P[web page and RSS feed]
  W --> R[maintainer reads, saves papers]
  R -- monthly --> D[seeds and metrics.csv]
  D --> A
```

No AI is involved in collecting or ranking. Items are ranked by citation links to the seed papers, so every rank can be explained.

## Does it work?

Once a month the maintainer compares their reference manager with the weekly files and appends one row to [`metrics.csv`](metrics.csv). Only counts are published, never what was saved:

- `top_saved` of `top_shown`: of the month's "Most related to the seeds" items that were not already in the library, how many were saved afterwards.
- `recent_listed` of `recent_saved`: of papers saved that month within 60 days of publication, how many a weekly file had listed before they were saved. Low coverage points to missing keywords or sources.

DOIs are counted once. With few items a month, read the counts rather than the percentages. Every save is the maintainer's own choice; an assistant saves a paper only when the maintainer picks it. Whether an item could have been found elsewhere is not measured, because there is no honest way to do so.

## Sources

- **Topics:** [OpenAlex](https://openalex.org) searches, each marked active, warm or dormant. Their terms also filter high-volume feeds such as arXiv.
- **Citations and authors:** new works citing selected papers, and new works by selected authors, through OpenAlex.
- **Journals:** collected through OpenAlex by source id, because many publisher feeds refuse automated requests.
- **Feeds:** RSS and Atom (arXiv, RePEc NEP, R and Julia community feeds).
- **Releases:** GitHub releases of selected repositories.
- **Seeds (optional):** published works that define relevance. OpenAlex items are ranked by how many seeds they cite and how many references they share with the seeds. Without seeds, everything is still collected in source order and the "Most related to the seeds" section is left out.
- **Pages:** release calendars that offer no feed are listed in `sources.toml` for reference and are not collected.

Topics and sources are meant to change. Edit `sources.toml`; no code changes are needed.

## Use it for your own field

This repository is a template. Click **Use this template**, replace the lists in `sources.toml`, and run the workflow once. [AGENTS.md](AGENTS.md) has the steps and the rules for agents that read the weekly files.

## Running locally

```sh
python3 collect.py        # weekly/<ISO week>.md and docs/feed.xml
python3 collect.py opml   # feeds.opml
python3 collect.py metrics saved.csv [YYYY-MM]  # one row of metrics.csv; saved.csv = doi,added,published (keep it private)
```

Python 3.11 or later, standard library only. Set `GITHUB_TOKEN` to avoid GitHub API rate limits.
