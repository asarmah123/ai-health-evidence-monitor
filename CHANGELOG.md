# Changelog

## 2026-12-16

- Maturity labels (display only; stored values and CSV / JSON exports unchanged): the stored `Discovery` is shown
  as "Preprint / early research"; the stored default `Retrospective` of a study that names no design is shown as
  "Design not stated", and the Evidence Maturity filter offers it separately from studies that say retrospective.
  The filter, the item label and the study-design breakdown use one displayed label per event, so a filter option
  selects exactly the events the breakdown counts under it.
- Every item (Home top updates, Evidence list, RSS) shows one badge from its materiality: Formal decision,
  Consultation / proposal, Coverage or payment change, Adoption / procurement, New evidence, News / commentary or
  Other. Formal regulatory decisions and formal HTA recommendations share "Formal decision". Exports keep the
  `materiality` field; the badge follows from it.
- Each item carries a fixed "what this is" line from its materiality (and, for "Other", whether an official body
  published it). The lines are generic: no item-specific claims, no predictions.
- Analysis breaks the Clinical evidence count down by study design (the existing maturity facet, one count per
  event), with a one-line summary on Home. From titles and metadata; not an appraisal of evidence quality. A study
  that names no design shows as "Design not stated" (the stored facet value is unchanged).
- Build health adds source status counts by source type and by jurisdiction group (updated, no new items, failed,
  fallback, validation failure). Global bodies are listed apart from sources that are not jurisdiction-specific
  (journals, preprints, research, news). Counts only; `build.json` carries them and the build validation reconciles them.
- Display and wording only: no classification rule changes.

## 2026-12-15

- Taxonomy 2.73: body panels, the most-active line and the above-norm insight count events, with items in brackets.
- The above-norm insight compares events only with event history; it is off until enough builds exist.
- Relevance scope is AI or digital health, with one curated vocabulary for journals, literature searches and news
  (AI and machine-learning methods, telehealth, remote monitoring, wearables, mobile health and similar terms).
  A bare "algorithm" counts in a title only. AI-scoped literature searches need the same signal in title, abstract or keywords.
- More official regulator sources; the coverage page labels a body's own feed as "official feed" and lists Switzerland separately.
- Official notices that decide nothing (calls for applications, service or tool notices) are not formal decisions.
- Gold scoring counts an item the relevance gate would drop as a miss; gold rows carry only the matched signal terms of
  their abstract, so the score is reproducible without private data.
- Gold: a newsletter digest and an econometric (non-AI) mapping study are re-labelled as excluded.

## 2026-12-14

- Taxonomy 2.72: narrower stage, evidence-type and clinical-area rules from a full-build audit.
- Reports of the same development are grouped as one event; counts show events, with items in brackets.
- Trending and the Home insights rank only terms with enough mentions, and show count, baseline and change together.
- Bare conference-supplement headers are excluded; they name no study.
- Full-build audit register and scoring added to the precision tooling.
- Wording on the economic-endpoint panel, the geography panel and the About page.

## 2026-12-11

- Export column renamed to source_ref.
- Taxonomy 2.71: body roles split into regulator, HTA body and payer / health system.
- Evidence and decision domains grouped on Home and Analysis; formal-decision counts by materiality.
- Taxonomy 2.70: narrower relevance rules for materials-science, trial-sponsor, software-troubleshooting and conference-proceedings false positives.
- Wording aligned across the site, the RSS feeds and the README.
