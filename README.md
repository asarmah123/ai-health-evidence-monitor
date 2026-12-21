# AI in Health — Clinical, Regulatory & Market Access Evidence Monitor

**Live → https://asarmah123.github.io/ai-health-evidence-monitor/**

A public, rule-based monitor of AI in healthcare, covering research and clinical evidence, regulatory developments, health technology assessment and market access. Designed for clinical AI researchers, healthcare practitioners, developers and professionals in HTA, HEOR, regulatory science and market access.

`Curated public sources` · `regulators, HTA bodies & payers` · `North America · Europe · APAC · LATAM · MEA` · [coverage by jurisdiction](https://asarmah123.github.io/ai-health-evidence-monitor/coverage.html)

Regulators, HTA and payer bodies across many jurisdictions (the count is on the coverage page, rebuilt each day); depth varies by jurisdiction (official database, the body's own feed, or a news search only): see the **[source coverage](https://asarmah123.github.io/ai-health-evidence-monitor/coverage.html)** page.

It pulls public signals from regulators, journals, trial registries and industry press into one briefing, rebuilt daily (scheduled from 07:13 UTC, with retries later in the day).

For researchers and practitioners in HTA, HEOR, regulatory science and market access who need regulatory, evidentiary and payment signals in one place rather than five.

---

## Design principles

- **No language model at runtime.** Classification, ranking and dating are deterministic and reproducible — the same inputs produce the same output.
- **Primary sources first** — official regulator, HTA and registry APIs and feeds wherever available, supplemented by selected industry publications where no primary feed exists.
- **No causal or predictive claims** — it reports what changed and how unusual it is versus a recent baseline, never why or what's next.
- **Signals, not verdicts** — every row is an automated, rule-based classification of a public source, labelled as a *signal* (e.g. market/policy signal) and never a confirmed coding, coverage or payment determination. Each row links to its primary source; verify there before acting.
- **Links and metadata only** — the monitor stores headlines, source links, dates and its own classification metadata. It does **not** reproduce full source article bodies or proprietary code descriptions (e.g. long-form CPT text) — those stay at the source.

---

## Features

- **Follow AI across evidence and decisions** — six evidence and decision domains in a single view, grouped into evidence generation, institutional assessment and routes to adoption.
- **See what matters first** — the day's featured development plus the top-ranked updates, pulled to the top by explicit rule.
- **Spot what's unusual** — stage activity and term mentions compared against their own recent baseline (attention, not importance).
- **Track formal decisions — authorisation, HTA, coverage — where they apply.**
- **Read leading indicators** — trials registering an economic endpoint, peer-reviewed value papers.
- **Compare activity across regions and countries** — regulators, HTA and payer bodies across many jurisdictions; depth varies by jurisdiction, see [coverage](https://asarmah123.github.io/ai-health-evidence-monitor/coverage.html).
- **Explore and filter** — search and filter the feed by stage, region, source type and date.
- **Follow topics** — subscribe to curated evidence streams (FDA authorisations, CMS coverage, NICE evaluations, oncology AI, digital therapeutics…) via a shareable link and a per-topic RSS feed.
- **Subscribe via RSS** — the top-ranked items as a standard feed, plus a feed per Follow topic.
- **Export the daily feed** — each build is available as CSV and JSON.
- **Private by design** — a static site with no server, no tracking and no cookies.

---

## How it's organised

- **Home** — daily briefing: key metrics, featured development, activity by domain and ranked updates.
- **Evidence** — searchable feed, filtered by stage, region, source type and date.
- **Analysis** — decision-related activity, formal decisions, trends and baseline comparisons.
- **Methodology** — pipeline, sources, limitations, privacy and FAQ.
- **About** — purpose, audience and credibility principles.

An **[RSS feed](https://asarmah123.github.io/ai-health-evidence-monitor/feed.xml)** of the top-ranked items is published alongside the site, together with a feed per Follow topic. CSV/JSON exports are provided for transparency and reuse.

---

## Architecture

```
  Public sources (heterogeneous)
  ┌──────────────────────────────────────────────────────────┐
  │  arXiv · PubMed · openFDA · ClinicalTrials.gov ·          │
  │  Federal Register · EMA · NICE · ISPOR · HITAP · RAPS …   │
  └──────────────────────────────┬───────────────────────────┘
                                 │
                    GitHub Actions — daily ETL
                                 │
        ┌────────────────────────┴────────────────────────┐
        │  fetch → normalise → classify (stage / region /  │
        │  body) → deduplicate → rank                      │
        └────────────────────────┬────────────────────────┘
                                 │
                    Static HTML dashboard (GitHub Pages)
```

Everything runs on a schedule and renders to a single static page, so there is nothing to host and nothing to break at request time. Ingestion-path detail (REST APIs, RSS/Atom, E-utilities, scraping) is in **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**.

---

## Data sources

*Representative examples are shown; the full source list and query strings are maintained privately. The **[source coverage](https://asarmah123.github.io/ai-health-evidence-monitor/coverage.html)** page shows, per jurisdiction, how deeply authorisations, guidance, HTA and payer decisions are monitored and what is not. More representative examples are in **[SOURCES.md](SOURCES.md)**.*

| Layer | Examples |
|---|---|
| **Research** | arXiv (cs.AI / cs.LG / cs.CL) |
| **Clinical evidence** | ClinicalTrials.gov, NEJM AI, Lancet Digital Health, Nature Medicine, Cochrane reviews |
| **HEOR & HTA** | ICER, HTAi, ISPOR, PubMed |
| **Regulation** | FDA, EMA, MHRA, PMDA, NMPA (China), CDSCO (India), ANVISA (openFDA, US Federal Register) |
| **Reimbursement** | CMS, US commercial payers (selected), NICE, DiGA, G-BA/IQWiG, CADTH, PBAC, NHSA, CONITEC, ABDM |
| **Industry** | STAT, Fierce, MedTech Dive |

Many bodies outside the US and UK, and US commercial payers, are followed through news searches rather than their own feeds; the [Coverage page](https://asarmah123.github.io/ai-health-evidence-monitor/coverage.html) shows which.

---

## Methodology

- **Deduplication** by exact URL, then near-duplicate collapsing — the same event reported by several outlets is reduced to one when its title shares most of its specific words with the lead report; generic words do not count, and items with different document identifiers (DOI, PMID, NCT, FDA decision number, Federal Register number) are never merged; FDA device records are matched by FDA number only.
- **Classification** into stage, jurisdiction and body is rule-based and auditable.
- **Attribution** — each item shows its real publisher, and every row links to its primary source.
- **Ranking** follows explicit, additive rules (device authorisations, economic-endpoint trials, major-regulator actions, recency); it reflects priority, not confidence, and every item exposes its own "why ranked" breakdown.
- **Dates are never estimated** — read from the source (the feed, or the article's own publication metadata), or recorded as `unknown` and excluded from any date-based figure.
- **Every build is independently checked** — after each rebuild, an automated, rule-based pass recomputes every figure from the underlying items and reconciles it against the published page; discrepancies are flagged so they are corrected proactively.
- **No causal or predictive claims** are made beyond what the counts support; medtech and pharma vendor press releases are excluded to keep the feed independent.

Full definitions are in **[TAXONOMY.md](TAXONOMY.md)**.

---

## Stack

- Python ingestion pipeline
- GitHub Actions scheduled builds
- Static HTML / CSS / JavaScript frontend
- RSS feed generation (main + per-topic) and CSV/JSON export
- GitHub Pages hosting

---

## Licence & colophon

Code: MIT. Data, reports and classifications: CC BY 4.0. Third-party titles and links remain © their publishers.
See [LICENSE](LICENSE) (code) and [LICENSE-DATA](LICENSE-DATA) (data, reports and classifications). Developed with AI-assisted software engineering; the deployed monitor uses no language model at runtime — all classification, ranking and dating are rule-based and reproducible. Static site, rebuilt daily by GitHub Actions — no tracking, analytics or cookies; read state is stored in the browser only. Contributions and corrections welcome (see [CONTRIBUTING.md](CONTRIBUTING.md)). Maintained by [@asarmah123](https://github.com/asarmah123).
