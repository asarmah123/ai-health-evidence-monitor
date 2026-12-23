# Changelog

## 2026-12-23 (link previews on every page)

- Coverage, Corrections and the monthly report pages carry the same link-preview tags as the other pages (title,
  description, preview image).
- Tests: the text-layer check leaves out the item titles a report shows ("CY2027 ...", FDA numbers), as it does the
  feed's titles, and now reads the published report pages.

## 2026-12-23 (export: removed columns)

- docs/data/feed-latest.csv and feed-latest.json, removed columns: `resolved_url` (always blank) and `is_primary`
  (deprecated on 17 December; `cluster_lead` holds the same values). The other columns and their order are unchanged. Use
  `url`, with `link_status`, for the link.

## 2026-12-23 (taxonomy 2.87: one AI vocabulary; abstracts without a DOI)

- The intake filter reads AI terms from the relevance gate's list, so a title that names only a method (mixture of
  experts, neural ODE, vision-language model) passes intake. In a build of 23 December, 212 of 711 collected items pass,
  208 before; all four additions pass the gate.
- "Agent" alone is not an AI term: "AI agent", "conversational agent", "multi-agent system" and the like are. Detection
  log replay: one item leaves, a trial of cholesterol-lowering drugs.
- A journal or preprint item held by its title only, without a DOI in its link, is looked up by the DOI of its PubMed
  record, else on PubMed by its number or exact title (one request a second, cached, fails open). Detection log replay:
  17 of 36 such items get a text; none of them leaves.
- Text inside markup in a PubMed abstract (italics, subscripts) is kept.
- Gold: three rows added (a study whose title names its method, an item without a DOI, a drug "agent" excluded).
- Counting rules 2.87: published counts change from the next build.

## 2026-12-23 (FDA's device list, by update)

- Analysis: the FDA panel shows the latest update of FDA's list of AI-enabled devices: its date, how many devices it
  added, the range of decision dates, and the 10 newest with company, pathway, number and link. It showed up to five
  decisions of the last 90 days.
- docs/data/fda-list-latest.csv: every device of the latest update (number, device, company, pathway, decision date, list
  date, link).
- Briefing: one line while the latest update is at most 30 days old.
- Display only: a listed device is not a feed item, and formal decisions and domain counts do not change. The monthly
  reports are unchanged. No taxonomy change.

## 2026-12-23 (taxonomy 2.86: AI methods by name; Clinical evidence is human health only)

- AI methods named without "AI" count as an AI term, in the relevance check and in the featured-title check:
  retrieval-augmented generation, transformer variants, neural ODEs, multi-task learning, mixture of experts,
  vision-language and diffusion models, YOLO, Segment Anything, flow matching, prompt engineering, multiple-instance and
  weakly supervised learning, attention mechanisms, neuromorphic computing and others; in titles only, a named network.
- Clinical evidence is human health only. A title about plants, animals (veterinary included), ecosystems, energy or
  industrial testing is not published ("not human health") unless it also names patients, clinics or similar. An item
  with no health term in its title, abstract or keywords is not published ("AI without health"); without its abstract
  or registry record it is not judged on this. Health terms added for this check: vaccination, sleep, smoking and vaping, opioids,
  cognitive impairment, pain, well-being and common diseases.
- Detection log replay: 18 Clinical evidence items leave, none of them in the last three builds, and 4 studies kept out
  as "health without AI" are in scope.
- Gold: four rows added (a tomato-disease model and a cough study in horses excluded; a study whose title names its
  method and a study without an abstract kept).
- Counting rules 2.86: published counts change from the next build.

## 2026-12-22 (social preview)

- Link previews use docs/preview-v2.png (the same image under a new path, so cached previews refresh); preview.png
  stays. The home page title, og:title, the new twitter:title and og:image:alt read "AI in Health · Evidence Monitor";
  other pages keep their own titles.

## 2026-12-22 (formal decisions and FDA's list)

- "How this report is made" and Methods → Limitations say what a formal decision is, against FDA's list: decisions the
  monitor identified in its sources as they appeared, while FDA's list is FDA's own later record and can show more.
  No taxonomy change; published report pages are unchanged.

## 2026-12-21 (footer licence, featured eligibility, wording)

- Every page's footer, the reports included, reads "Code: MIT · Data: CC BY 4.0", each linked to its licence file.
- The Clinical evidence (and any Research) featured slot takes only an item whose title names AI or an AI method, in
  the relevance check's vocabulary; the next eligible item takes the slot, or it is omitted. The other slots are
  unchanged. The featured rule on the Briefing and in Methods → Ranking says so.
- "The full source list and query strings are kept private", as in Methods, on Coverage, in the FAQ, the README and
  SOURCES.md.

## 2026-12-22 (taxonomy 2.85: materials science without health use)

- A title about materials science, chemistry or sensor engineering with no health term and no health use is not
  published (relevance: Adjacent AI, "materials science without health use"), outside Regulation and Market access.
  In the last three builds this removes one gas-sensor paper from Clinical evidence.
- Gold: two rows added (the gas-sensor paper excluded; a machine-learning biomarker study kept).
- Counting rules 2.85: published counts change from the next build.

## 2026-12-21 (licence)

- Code: MIT. Data, reports and classifications: CC BY 4.0. Third-party titles and links remain © their publishers.
  The README and a new Licence line on About say so; LICENSE-DATA holds the data licence. The reports' citation is
  unchanged.

## 2026-12-21 (workflow actions pinned)

- The third-party mail action in the daily and weekly workflows is pinned to a full commit SHA (v3.11.0, the
  release its v3 tag pointed to), with the version in a comment.

## 2026-12-21 (Google News links)

- Google News links are no longer decoded. A Google News item keeps its news.google.com link, marked "(via Google
  News)"; `link_status` is "direct" or "via Google News", and `resolved_url` stays in the export, blank. A Google News
  link is still never featured, and the Google News prevalence warning (E12) is unchanged.

## 2026-12-22 (taxonomy 2.84: press-release sites, market reports, abstract lookup)

- Press releases on press-release distribution sites (openPR, EIN Presswire, PRWeb, Newswire, PRLog and the like) are
  treated like wire releases, read from the publisher or the site's address, never the title. Market-research releases
  (market size, share, outlook or forecast; CAGR; an outlook over 20xx to 20xx) are not published in any domain.
- A journal or preprint item that arrives with its title only is looked up by DOI (Crossref, then PubMed, then the
  article page's description; cached, polite, fails open), and the relevance gate reads the abstract. The export's
  `relevance_basis` says where the abstract came from. Graph learning, transfer learning, self-supervised and
  contrastive learning count as AI methods.
- An item whose relevance was read from its title only ranks one point lower.
- Reports: the FDA line reads "FDA’s AI-enabled device list: no <month> entries yet (list updated <date>)", adding the
  number of FDA classification orders listed under regulatory items where the month has one. October and November
  carry an erratum dated 21 December 2026 (version 1 kept; data files unchanged; PDF reprinted with the erratum; listed
  under Errata on "How this report is made"). Report pages show "Updated <date time> UTC" for the build, as every page does, and the report's own
  "Published <date>, version <n>".
- Gold: four rows added (a release on a press-release distribution site and a market report excluded; a title-only
  item whose abstract names an AI method kept; a title-only item whose abstract has no AI term excluded).
- Counting rules 2.84: published counts change from the next build.

## 2026-12-21 (FDA's renamed list)

- FDA renamed its list of AI-enabled devices "Super Intelligence-Enabled Medical Devices" and moved it; the old address
  redirects. The Analysis panel now links the current address and reads "From FDA’s list of Super
  Intelligence-Enabled Medical Devices (formerly AI-enabled)". The monitor's own label stays "FDA AI-enabled device
  decisions". The monthly reports already link the current address and do not change.
- One address for FDA's list serves the Analysis panel and the reports. A new validator check (RP02) compares every
  report link with its item record: FDA's list, each listed device by its FDA number, and every other link with the
  detection log, apart from eight listed official pages.

## 2026-12-21 (complete footers)

- Coverage and Corrections carry the site footer: Reliability (classification accuracy with taxonomy, n and CI;
  decision identification; build status), cite-as with the current taxonomy, page links and data links.
- Report pages say "The site’s accuracy figure does not apply to retrospective reports" instead of the figure, and a
  month's page cites that report and its version.
- Corrections: the 2.75 changes (Regulatory featured slot; an HTA body's name in the access fallback) are logged.
- On a phone the six page tabs stay on one row (tighter spacing and a slightly smaller tab font from 320 px); the
  footer's page links wrap instead of running past the edge.

## 2026-12-21 (monthly reports)

- The Reports tab is on, between Evidence and Methods on every page. It carries retrospective reports (version 1) for
  August, September, October and November 2026, each as a page, PDF, CSV and JSON; December 2026 publishes on
  10 January 2027.
- Economic evaluations are listed after review by the maintainer (August 5, September 3, October 3, November 1).
- The reports have their own RSS feed (reports/feed.xml), and the site has a sitemap (sitemap.xml) listing every page.
- The validator's reports check reads the written site; a stand-in render without one is not checked.

## 2026-12-21 (taxonomy 2.83: digital health needs an AI term; published accuracy figure)

- A named digital-health pathway (DiGA, digital therapeutics, PECAN, FDA's TEMPO pilot) is no longer a technology
  signal, and the methods-paper exception for papers on valuing digital health technologies is removed: digital health
  is published only with an AI term.
- In every domain, Regulation and Market access included, an item about a digital therapeutic or DiGA with no AI term
  is not published (relevance: Adjacent AI, "digital therapeutic without AI").
- Gold: seven rows added (five digital therapeutic, DiGA or methods items without AI excluded, in Industry, HEOR & HTA,
  Regulation and Market access; two digital therapeutics with AI kept); two earlier rows now expect exclusion (a TEMPO
  pilot news item and a methods paper on valuing digital health interventions).
- Counting rules 2.83: published counts change from the next build.
- Accuracy: the footer and Methods give the classification audit of 21 December 2026 (91%, 95% CI 83–96%, n = 79; all
  three of scope, domain and item type correct; measured on taxonomy 2.82; one reviewer), with per-question figures and
  the decision labels as a count. "Re-measurement pending" now reads "measured on taxonomy 2.82 (current 2.83; later
  changes in Corrections)". Decision identification is still not measured.

## 2026-12-20 (taxonomy 2.82: NICE attribution)

- The HTA body NICE is matched only as the uppercase name or its full name, never the word "nice", and never the software
  company of the same name (including contact-centre, customer-experience and stock-market contexts).
- A news-search item counts as NICE's only when its own title or summary names the body.
- Gold: three rows added (the HTA body kept; the software company and an ordinary "nice" excluded).

## 2026-12-20 (polite retry; no taxonomy change)

- Every request names the monitor and its public address. The browser identity used as a fallback for sources that
  refused the monitor, and for decoding news links, is removed: a source that keeps refusing is reported as failed.
- A source that refuses a request, is overloaded or times out (HTTP 403, 415, 429, 502, 503, 504) is asked again up to
  twice, after 30 and 60 seconds or the time its Retry-After header names (at most 120 s). Retries add at most about six
  minutes to a build. 404 and 410 are not retried.
- `build.json` has a `retrieval` section: attempts, final status and recovery per source, without source names.

## 2026-12-20 (consistent labels; no taxonomy change)

- Every item shows one badge, worded the same on the Briefing, in Evidence and in RSS: its item type, and for a secondary
  item "<item type> · Secondary report". This replaces the separate "secondary report" tag.
- Briefing key figures: a zero reads "none identified in monitored records".
- An unresolved Google News link is marked "(via Google News)" on every page.
- An item's badge stays on one line; in the topic streams list a stream with no item reads "none identified".

## 2026-12-20 (caveats and wording; no taxonomy change)

- Caveats are said once per page. Grouping and body attribution are explained in "How to read the counts", and figures
  link there ("How counts work"); a data note keeps only what is specific to its figure. In tables a zero is marked
  "0†" with one footnote: none identified in monitored records, not none made.
- "Materiality" is shown as "Item type" (filter, chips, Methods). The export column `materiality` is unchanged.
- Every item from a secondary source carries a "secondary report" tag, in place of a sentence on some of them. On the
  Briefing it replaces the item-type tag, so each item shows one tag.
- "Design not identified (title/metadata)" now reads "Design not stated in title or summary".
- One build timestamp per page, in the header, with "(over a day old)" added in the browser when the build is more than
  26 hours old. The status line reads "Last update: all sources retrieved" or "Last update: partial (N sources failed)".
- Shares in sentences are rounded, with the exact figure in brackets: "about a third (26 of 79)"; small counts
  stay exact ("1 of 19"). Charts, tables and exports keep exact figures.

## 2026-12-20 (front-page selection; no taxonomy change)

- Featured: in the Regulatory and Market access slots an item from an official channel (a regulator, HTA body or payer) has
  one 30-day window; other items keep the last 72 hours, then 7 days, then a secondary report with a direct link. The
  Clinical evidence slot prefers a journal-indexed article with an identified study design over one without, then a
  preprint, then a registration. An item whose relevance was not checked because only its title was available
  (`relevance_basis`: title only — not gated) is not featured. With fewer than two slots filled the section is not shown.
- Latest (Briefing): newest first by date, items dated in the last 7 days only, the score breaking ties within a day; still
  one entry per source document and at most two from one source. Evidence keeps its importance order.
- Trends: the ▲▼ changes, "highest in N builds", term baselines and the "typical" figure compare only builds counted under
  the same counting rules. After a change the page says that the comparison restarts, until seven comparable earlier
  builds exist; the 30-build chart names the dates of changes inside its window.
- Recent FDA AI-enabled device authorisations: read from the FDA's own list of AI-enabled devices, with the date the list
  was last updated. The earlier search looked for AI terms in device names and missed nearly all listed devices.

## 2026-12-20 (taxonomy 2.81: event listings, relevance gate in Clinical evidence and HEOR & HTA)

- Event and webinar listings (virtual events, webinars, conference and summit announcements, "register now", "join us")
  are excluded in every domain; reports from an event stay.
- Relevance gate: a Clinical evidence or HEOR & HTA item also needs an AI term or a named digital-health pathway;
  methods papers on how digital health technologies are valued, assessed or reimbursed stay.
- The gate reads the title, the full abstract and the keywords (for a trial registration, the registry record) instead of
  the short display summary. A journal, preprint or registry item with no abstract or description available is not
  judged on its title and stays; the new last export column `relevance_basis` records the text read.
- AI terms added: classifier, semi-supervised, automated sleep staging.
- Methods → Classification says which text each rule reads. Each history row records the counting-rules version.
- Gold: three rows added (a value-assessment methods paper kept, an HEOR & HTA item and a clinical item excluded); two rows
  are now expected excluded (a conference listing and a preprint with no AI term in its abstract).

## 2026-12-19 (grouped rule titles)

- The single Briefing and RSS entry for the provisions of one payment rule now reads "<rule>: N payment provisions".
  Display only; each provision stays its own item and development in Evidence and the export.

## 2026-12-19 (local builds)

- A local build stops when its source configuration differs from the private copy (content or number of sources), so
  it cannot use an outdated one unnoticed. The scheduled build is unaffected.

## 2026-12-19 (near-duplicate merge; taxonomy unchanged)

- The near-duplicate merge chained unrelated studies through shared words ("real", "world", "ready") and removed them
  from the site. An item now merges only when it is similar to the cluster's lead; generic words do not count; the
  threshold is higher; and two items with different document identifiers (DOI, PMID, NCT, Federal Register number,
  arXiv id) never merge. A PubMed record and the publisher's own item for the same DOI still merge.
- The grouping of reports into developments follows the same principles: each item is compared with the development's
  lead, never through another member, and different document identifiers are never one development.
- 19 December, items entering the merge: 162; merged away: 34 before, 3 after.

## 2026-12-19 (pre-launch polish; taxonomy unchanged)

- Briefing: the clinical key figure shows only "N of M with design not identified" (the record-status breakdown stays
  in Analysis A2); "Of note" reads "this build's regulatory reports"; Latest shows 8 items; an unresolved Google News
  link reads "(via Google News)" in secondary text.
- Analysis: the A1 legend reads "▲▼ vs the average of the previous 7 builds", as its data note; a figure mentions items
  in small text only when it shows them; A2 says once that study design and record status cover all developments;
  Trending ranks a term only at +50% or more vs its baseline and 3+ mentions; the HEOR & HTA subtype table sits under
  Institutional assessment, with a note above A6 on where formal decisions are monitored directly (counted from the
  coverage table) and a list of up to 5 FDA AI-enabled device authorisations from the last 90 days (FDA publishes
  the list with a lag of about a month).
- Evidence: registry statuses in plain text and no "NA" phase; scraped link text keeps a space at element boundaries
  and the text-layer test reads summaries; the Daily / Weekly / Monthly tag is explained (how often the source is
  checked); one count line ("119 developments (123 items) match"); "Why ranked" sits beside "Mark read".
- Methods: a plain-language overview in the summary box; "classification rules are public; the source list and search
  queries are kept private" replaces "transparent" rules. About: the "For" line names the lead's audience; "Rebuilt
  daily (scheduled from 07:13 UTC, with retries later in the day)".
- Jurisdictions: Analysis A6 (note and table), Methods and Coverage state one generated count in one wording ("N
  jurisdictions or groups"); validate_build fails a build whose published counts differ (B05).
- Coverage and Corrections use the shared header, navigation and title format; Corrections opens the latest taxonomy
  and collapses older ones. Site-wide: a favicon (SVG and ICO, self-contained), a Beta badge after the site name, and
  page tabs that wrap at narrow widths instead of being cut off.

## 2026-12-19 (taxonomy 2.80: relevance gate, vendor press and ranking)

- Relevance gate: a Research or Industry item that is health without AI, AI without health, or basic biology with
  no health term in its title (healthcare relevance "Adjacent AI") is not published. It is in no page, count,
  featured slot, RSS feed or export, and stays in the private detection log. Digital health without an AI term
  (telehealth, an app, a wearable) is not a technology signal, except a named digital-health pathway (DiGA, digital
  therapeutics, PECAN, FDA's TEMPO pilot); "predictive analytics" is an AI term. Health-operations terms (revenue
  cycle, EHR, care coordination, clinician, patient, provider, payer) and named health-AI organisations are health
  signals, and so are the clinical areas, anatomy and diseases (cardiac, myocardial, tumour, stroke, sepsis…), in the
  fetch-time gate, the Adjacent AI gate and the validator alike. A Clinical, Regulatory, HEOR & HTA or Market-access
  item is never Adjacent AI. Methods → Classification → Scope says so. The gold grader and the validator's precision
  check read each row's summary terms for the gate; gold has rows for the 18 December cases, and one
  frozen row (a funding round described only as digital health) is now expected excluded.
- Geography: keys match whole tokens (with demonym endings), so a drug name, "learning-based" or "edema" no longer
  places an item in the EU or Germany.
- Vendor press: a press-release wire item about a company's own product is excluded in every domain, read from the
  feed name, the publisher and the link host; a regulatory approval reported only in such a release is excluded, not
  kept as an unconfirmed report.
- Investor content: stock tips and stock lists ("stocks to buy", "stocks for 2027", "best … stocks", buy / sell ratings,
  ticker lists) are excluded in every domain, read from the title; gold has a row for the 18 December case.
- Round-ups: the news round-up rule no longer moves a journal-indexed article out of its domain.
- Ranking: a trial registration −1 (was +1); an education or training-only news item −1. At equal score an official
  formal decision ranks first and a trial registration or a preprint last (Top updates, RSS, featured slots, Evidence
  importance sort). The Clinical evidence featured slot prefers a journal-indexed article, then a preprint, then a
  trial registration. Methods → Ranking lists the new rules.
- Corrections: six 2.80 entries (relevance, jurisdiction, vendor press, investor content, round-ups, ranking).

## 2026-12-17 (taxonomy 2.79: labels and description)

- Record status: "peer-reviewed article" reads "Journal-indexed article" (export value `journal-indexed article`,
  the same style as the other values), defined in Methods → Classification as indexed as a journal article in a
  bibliographic database, with peer-review status not independently verified. The rule that assigns it is unchanged; no other facet changes.
- Source counts: "N of M daily sources updated" reads "N of M daily sources had new items" (Build details, Methods →
  build health); the source status table reads "Had new items", "No new items", "Failed retrieval" and "Served from
  fallback". Failed retrieval and served from fallback stay separate counts. Methods defines the three outcomes.
- Analysis, Regulators, HTA bodies and Payers: the data notes say that body counts are across all domains and that a
  development is counted under each body its reports name, so body counts need not sum to a domain total.
- Site description: the About lead, the README, the meta and social descriptions of every page, the RSS channel
  descriptions use the new description. The social preview image is redrawn in the site's own fonts: the title, the
  description and a bottom line with the site address, "Daily", "Rule-based" and "Open data".

## 2026-12-17 (taxonomy 2.78: study design and record status; build status)

- Study design and record status are separate. `study_design` keeps the design only (RCT, prospective, retrospective,
  diagnostic accuracy, external validation, real-world, systematic review, meta-analysis, economic evaluation, not
  identified); `preprint` and `trial_registration` are no longer designs. New export column `record_status`
  (peer-reviewed article, preprint, trial registry record, conference abstract, other), appended last; `design_tags`
  is kept. A preprint or a registration keeps its own design where one is identified. Figure A2 has two parts, "Study
  design (where identified)" and "Record status"; Methods → Classification defines both and explains evidence
  maturity 0 as publication status, not research value. The key figure and Figure A2 break the "design not
  identified" count down by record status (the parts sum to the count). The gold grader grades record status where a
  row sets it.
- Build status: "build validated" is replaced by two statuses, "Publication checks: passed" and "Source retrieval:
  complete" or "partial (N of M failed)". Methods → Validation lists what withholds a build and states that a
  validator error and a failed source (up to 30% of sources) do not. The validator reads the two statuses.
- Wording: "N clinical studies" reads "N clinical evidence developments"; a zero count reads "none identified in
  monitored records"; "N failed" reads "N sources failed retrieval".
- Analysis, Regulators: the data note gives the regulatory items by source role (official, secondary, unconfirmed
  reports); the validator checks it (R11).
- Coverage page: the table separates institutional groups, jurisdictions and regional groups, and global and
  multilateral groups, and explains why the Sources column adds up to more than the unique sources.
- Methods → Validation states the accuracy figure in plain terms, including that it does not measure how completely
  decisions are detected. Methods → Sources groups the examples by type (regulators, HTA bodies, payers, registries,
  journals and databases, news), with the same names.

## 2026-12-17 (featured slots require direct links)

- An item whose link is an unresolved Google News redirect is never featured. A secondary report is featured only
  when no primary or official-source item of that domain is dated in the last 7 days, and only with a link to the
  article itself (direct, or a redirect resolved to the article); if none qualifies, the slot is omitted. The windows
  and fallback order are unchanged. The featured rule on the Briefing and in Methods → Ranking says so; the validator's
  H04 Google News check stays as a guard and is now an error.
- Every file the build writes under `docs/` must be in the daily workflow's publish list (test), and every internal
  footer link must resolve to a written, published file (validator R10).

## 2026-12-17 (taxonomy 2.77: evidence depth and validation)

- Decision type at the deciding body's own channel: an official payment provision reads Payment policy, a coverage
  determination Coverage, a regulator's granted authorisation Authorisation, an HTA body's own assessment HTA
  recommendation; never Unknown when the rule family is identified. The gold sets grade decision type again.
- Study design from structured metadata: the indexed publication type decides first, then title and metadata rules.
  New export columns `study_design`, `design_source` (pubtype · title rule · none) and `design_tags`, appended last.
  Methods → Classification defines each design in one line. Figure A2 and the Design filter use it. Study design
  applies to Clinical evidence and Research only: other domains export `not applicable` and show no design label;
  HEOR & HTA items show their subtype instead.
- HEOR & HTA subtype (`heor_subtype`, export column appended last): a table under HEOR & HTA on Analysis and an
  Evidence filter and item label; items with no more specific subtype read "Other / not identified". A methods item is never described as evidence that a product is cost-effective.
- Grouping validation: `tests/cluster_audit.py` draws clusters and near-miss pairs for human review (the review sheet
  stays private) and scores false-merge and false-split rates with Wilson intervals; Methods → Validation shows the
  rates or "pending review".
- Weekly outbound-link check (`link_check.py`, its own workflow, never the daily build): Build details shows only the
  counts; items are never removed.
- Corrections log: `corrections.html` and `corrections.json`, linked from every footer, seeded with the 2.76 changes.
  The validator warns when a taxonomy has no corrections or CHANGELOG entry.
- The accuracy figure states the taxonomy it was measured on ("measured on taxonomy 2.59; re-measurement pending"); the
  validator errors when it is missing. Review templates record their taxonomy.

## 2026-12-17 (taxonomy 2.76: classification rules)

- Reported is not confirmed: an item that is not from the deciding body's own channel carries no decision type, and a
  granted authorisation read anywhere but at a regulator's own channel is "Reported authorisation (unconfirmed)".
- Payment is not coverage: "Payment / coverage" is split into Payment policy, Coverage determination, Coding and
  Coverage or payment (unspecified). Figure A6 shows the split.
- Provisions of one official instrument carry their parent document (new export columns `parent_doc` and
  `parent_doc_id`, appended last). Evidence and the Briefing read "1 of 4 provisions in …"; Figures A6 and A7 note how
  many documents the developments come from.
- Guidance from a professional body (the AMA, specialty societies) is "Professional-body guidance": never a regulator in
  Figure A4 and never a regulatory decision.
- A title naming a cost model, cost-effectiveness, cost-utility, budget impact or resource use goes to HEOR & HTA
  (Economic evaluation, or Methodology for a method), never Clinical evidence.
- Trial registrations have their own bar in Figure A2 ("Trial registration, no results"), never under a study design.
- Failed sources read "3 failed, all clinical-evidence feeds or pages; clinical evidence may be under-counted" (one
  category) or list the categories. The site name and the label before each source name are separated in the text
  layer, and the text-layer test also fails on words joined at element boundaries. Figure A8 shows "Not specified" as a
  line under the regions, not as a ranked bar.
- Gold: values that these rules redefine follow them (evidence type 9, decision type 9, across frozen and rolling); rows
  for the new rules are added to the rolling set. Frozen and rolling gold are 100%.

## 2026-12-17 (audit corrections)

- Text layer: the short labels of the Analysis section tabs (narrow screens) are drawn by CSS, so assistive technology
  and a style-free copy read each tab's full label once. Dual counts read "15 developments · 19 items" (domain bars,
  the Briefing legend, key figures, body and region panels, A6, topic streams, filters), with a real separator and,
  on links, an aria-label. Figure A9's chart and legend are hidden from assistive technology; a collapsible data table
  gives the same numbers. A test reads every page's text without CSS and fails on doubled labels or numbers joined to
  words.
- Exports (CSV / JSON), new columns appended last: `cluster_lead` (yes for the lead report of a development;
  `is_primary` holds the same values, is deprecated and is kept this release), `source_role` (official, journal,
  preprint, trial registry, industry press or other news/commentary, from the primary-source rule) and `link_status`
  (direct, resolved, or unresolved via Google News). `source_ref` now holds the document identifier the item's
  metadata carries (DOI, PMID, NCT, Federal Register document number, official document id), else empty. An empty
  country or region is exported as "not specified".
- Unresolved Google News links carry a small "link via Google News" note; the publisher's homepage is never used as
  the article link. build.json records how many Google News links were resolved and why the others were not.
- Figure A8 counts items with no country or region in their own content as "Not specified"; geography is never
  inferred from the publisher's location.
- Methods (Validation) and Build details say which kinds of source failed, without names, and which domains may be
  under-counted.
- Wording: "Design not stated" reads "Design not identified (title/metadata)"; maturity 0 reads "Preprint, not
  peer-reviewed"; About adds that the monitor is not a substitute for regulatory assessment, critical appraisal of
  evidence, HTA or reimbursement analysis.

## 2026-12-17 (taxonomy 2.75: regulatory slot and access fallback)

- Featured: the Regulatory slot takes only an item from a regulator (source type Regulator) or one that reports a
  formal regulatory decision or a proposed decision. The windows and the secondary fallback are unchanged (72
  hours, then 7 days, then a secondary report); with no such item the slot is left out. The published rule
  (Briefing and Methods) says so.
- Classification (2.75): in the access-stream fallback, the name of an HTA or dual-role body (NICE, CDA-AMC / CADTH,
  G-BA, IQWiG, PBAC, MSAC, Zorginstituut, HAS) is no longer read as a regulatory signal, in the title, summary or the
  body's own feed name. An item whose only signal is such a name goes to HEOR & HTA (Market access when its title
  names payment, reimbursement or coverage) as news / commentary with no decision type: it never counts as a formal
  HTA recommendation or any other decision. Replayed on earlier items, a few move from Regulatory to HEOR & HTA and
  nothing else changes; frozen and rolling gold are unchanged (100%).

## 2026-12-17 (data consistency checks)

- Figure A9 now says what it counts: "Items per build, last 30 builds", the last bar labelled "{items} items
  ({developments} developments)". It counts items because developments per domain are recorded only from 17 Dec
  2026; it switches to developments automatically once 30 builds have them. The last bar is always this build.
- Build history: each row records the build that wrote it (build id and time) and developments per domain; a later
  build on the same day replaces that day's row.
- Every page, the coverage page, build.json and both downloads carry the same build id and build time. Export
  columns `build_id` and `generated_at` are appended last to the CSV and JSON; the JSON's `generated_at` is now the
  build time (it was the time the file was written) and the JSON adds `build_id`.
- Validation: two new error-level checks. One build identity across all pages, build.json and every CSV and JSON
  row; and the same headline totals (developments, items, each domain, formal decisions) on the pages and in the
  downloads.

## 2026-12-16 (uniform spacing)

Display only: no data, count, rule, ranking or wording changes.

- One spacing scale for every page: 28 px between sections, 4 px from a label to its heading, 12 px from a heading
  to its content, the compact Briefing's card and row padding, a 28 px page title (24 px on phones), and the same
  gaps below the masthead and above the footer on all five pages.
- Analysis: 6 px from a figure's caption to the figure, 8 px from the figure to its data note; the "Next" line sits
  one section gap below every panel.
- Evidence: tighter filter area and catalogue rows.
- Methods: summary box and section headings on the same scale; open sections keep a 1.6 line height with even gaps
  between blocks.
- About: blocks, the key-distinction box and the For | Maintained by row on the same gaps.
- Fixed: an About rule also styled Evidence's "All updates" line; that look now comes from the Evidence rule itself.
  Unused spacing rules from earlier layouts are removed.
- Analysis panels no longer show a focus ring when a link or a jump to a section moves focus to them; tabs, links and
  buttons keep their keyboard focus ring.

## 2026-12-16 (compact Briefing)

Display only: no data, count, rule or ranking changes. Other pages unchanged.

- Featured: compact, equal-height cards (domain label, title in a smaller serif up to three lines, the outlined label,
  source · date and "also reported by N"). The per-card "what this is" line is removed from the Briefing only; it
  stays on Evidence and in RSS.
- Latest: compact rows in two columns (title up to two lines, then label · source · date), with the Evidence and
  ranking links beside the LATEST label.
- Section headings on the Briefing are the labels (At a glance, Featured, Latest); the titles and questions under
  Featured and Latest are removed. Sections sit about 28 px apart; the page title is 28 px on desktop.
- On a 1280 × 800 screen the Briefing now fits above the footer.
- Fixed: the About lead-sentence style no longer applies to the featured cards.

## 2026-12-16 (condensed Briefing and About)

Display only: no data, count, rule or ranking changes.

- Briefing: the dateline carries "ⓘ How to read the counts". At a glance shows the key figures, one thin bar of
  developments by domain (decision-related domains in burgundy shades, others grey) with a one-line legend linking
  to Evidence, a link to Analysis, and an "Of note" line with only the points the figures do not already show. The
  featured rule sits in "ⓘ How featured items are chosen". Latest shows four entries. The bottom band is gone; its
  content is in the footer and on About.
- Analysis and Evidence: the units line becomes "ⓘ How to read the counts" beside the page title (with "a zero is
  not proof that none exist"); on Analysis it also notes that the page shows where attention is moving, not the
  whole market. "developments" shows its definition on hover and keyboard focus wherever it labels a number.
- Footer on every page: the classification caveat with the Disclaimer link, and a Reliability line (accuracy with
  its 95% interval, decision identification, coverage, build status) linking to Methods → Validation. Build details
  adds the number of sources.
- About: lead sentence, three blocks (what it covers, what it is not, how it is built), the key distinction, and one
  row with who it is for and who maintains it.
- Methods: the note that only headlines and metadata are shown moves to Sources; Ranking states the featured-item
  rule.

## 2026-12-16 (section panels, Methods and About)

Display only: no data, count, rule or ranking changes.

- Analysis: the side contents are now tabs (Overview · Evidence generation · Institutional assessment · Routes to
  adoption · Over time) that show one section at a time, with arrow-key support. Each section has its own address
  (`#overview`, `#evidence-generation`, `#institutional-assessment`, `#routes-to-adoption`, `#over-time`), the back
  button works, and earlier anchors open the matching section. Each section ends with a link to the next one. On
  narrow screens the tabs form a row under the title. Without JavaScript all sections show in order.
- Methods: a summary box (classification accuracy with its 95% interval, decision-identification accuracy,
  classification method, evidence appraisal) above six sections, one open at a time: Sources, Classification,
  Ranking, Validation, Limitations, Questions. The address opens a section (`#validation`, …), and earlier anchors
  (`#trust-how`, `#build-health`, `#trust`, …) open the section that now holds that content. Without JavaScript
  all sections are open.
- Validation states what the accuracy figure measures, how the sample was drawn, how it was reviewed, the measure
  and the interval, from the review records. Limitations lists known biases.
- Accuracy is shown with its 95% interval wherever it is quoted. Reliability and build-status links go to
  Methods → Validation.
- About: a lead sentence, then three blocks on what it covers, what it is not and how it is built; the key
  distinction between authorisation, HTA and payer decisions; audience and principle cards; maintainer and how to
  cite.

## 2026-12-16 (page restructure)

Display only: no data, count, rule or ranking changes.

- Tab order: Briefing · Analysis · Evidence · Methods · About, in the tabs and the footer on every page. The tab
  reads "Evidence (N)", N = developments; the developments · items pair stays on the page. Old
  addresses and Analysis anchors still work (`#an-landscape` opens Overview, `#an-reliability` opens Methods → Build
  health).
- Every page uses labelled sections: a small caps label above a plain heading, with no section numbers. On Briefing
  and Analysis, a one-line question sits under each heading. Pages are about 1100 px wide, with paired items in two
  or three columns; below 900 px everything stacks in the same reading order.
- Analysis and Methods have an "On this page" side list that follows the scroll. Below 900 px it becomes a row of
  jump links under the page title.
- Briefing: a dateline with the build time (the same time as the header and `build.json`), the title "AI in healthcare today: evidence, regulation, HTA and coverage" and sections At a
  glance · Featured · Domains · Latest. Featured shows up to three slots side by side with one rule line beneath.
  Figure B1 splits into other domains (left) and decision-related domains (right). Latest developments are in two
  columns with a "Browse all N developments in Evidence" link. A bottom band holds About this briefing,
  Reliability and Data, replacing the side column. The key figures read "regulatory decisions detected" and "HTA
  recommendations detected".
- Analysis has nine figures in five sections:
  - Overview: A1.
  - Evidence generation: A2 study design, with the economic-endpoint line and a reconciliation note, and A3 clinical
    areas.
  - Institutional assessment: A4 regulators, A5 HTA bodies and the A6 table (activity, regulatory decisions, HTA
    recommendations, coverage or payment, proposals, adoption / procurement, and a source-coverage row).
  - Routes to adoption: A7 payers, health systems and pathways, and A8 regions and top countries.
  - Over time: A9 trending terms and a 30-build stacked chart of items per build by domain.
- Removed from Analysis: the formal-decision tiles, the "HTA & value evidence" tile and the "Compared with recent
  builds" lines (▲▼ stay in A1). Trend lines read "{term}: {n} mentions | baseline {b} | {+x%}". Build health and
  source status moved to Methods (M1, M2).
- Evidence: Search and filter · Results ("N developments match") · Follow (topic streams in three columns). Results
  are catalogue rows: date, source and label on the left; title and description on the right. A download line closes
  the page. The snapshot line is gone.
- Methods: Reliability (three cards), Pipeline (five steps), Rules (classification | ranking), Build health (M1 | M2)
  and Limitations (limitations | FAQ). About: Purpose, Audience (three cards), Principles and Maintained by.
- Validator:
  - New R08: the A2 study-design count must reconcile with the A1 clinical evidence count, with the matching
    footnote.
  - P01 now also checks tab order, one `h1` per page and no numbered section headings.
  - R01 checks the Evidence tab count against the developments; new R09 checks that the Briefing dateline matches
    the build time in the header.

## 2026-12-16 (consistency pass)

- Counting units: every count by domain or category (Evidence domain chips and the tab label, topic library, the
  Briefing key figures and Figure B1, the Analysis figures and decision table) shows developments first and the item
  count in small text where it differs, e.g. "Regulatory 14 · 19 items". The Evidence list is unchanged (a grouped
  entry opens its group). Key points count formal decisions as developments, as the key figures do. A new validator
  check (R07) recomputes every domain figure and chip.
- A one-line definition of developments, items, mentions and sources at the top of Analysis and Evidence.
- Figure numbers carry a page prefix and are unique across the site: Briefing B1…, Analysis A1…, Methods M1…; each
  figure has a matching id (`fig-a1`).
- Featured: up to three featured slots (Regulatory, Market access, Clinical evidence), each the highest-ranked
  primary or official-source item of that domain dated in the last 72 hours, else the last 7 days; a secondary
  report only when no primary item of that domain is dated in the last 7 days; with nothing in either window the slot
  is omitted. Each slot states its rule ("Why featured").
- Trends and "Compared with recent builds" lead with absolute counts ("{term}: {n} mentions vs baseline {b} per
  build"); the percentage is secondary.
- Analysis: jump links under the page title (Landscape · Evidence · Decisions · Geography · Trends · Reliability).
- Briefing side column "Reliability": classification accuracy (with sample date), decision identification and source
  coverage, each linked to Methods.
- Each page's own title is its single `h1`; the wordmark is no longer a heading.

## 2026-12-16 (later)

- Separate pages: Briefing (`index.html`), Evidence, Analysis, Methods and About are now five static pages with one
  shared header and footer; the tabs are links. Each page carries only its own content. Figure numbers restart on
  each page and the cite-as line appears once per page, in the footer. Old links (`index.html#trust`, `#view-feed`,
  `?topic=…`) move to the page that now holds them. RSS and the CSV / JSON exports are unchanged; on narrow screens the coverage table scrolls sideways inside its
  own box (display only).
- Taxonomy 2.74: a study whose title and summary name no design is stored as `Not stated` (`not_stated` in the
  `evidence_maturity` column of the CSV / JSON exports and in the classification history), no longer as the default
  `Retrospective`. The Design filter, the study-design breakdown and the build history use it. A study that says
  retrospective keeps `Retrospective`. No classification gold row changes (gold does not grade this facet).
- Formal decisions and Key points count what was detected in monitored sources; a zero is shown as a count, never as
  an absence. Each formal-decision figure on Analysis adds how many jurisdictions monitor that kind of decision by
  official feed or database, from the coverage table, out of the same jurisdiction count that Methods and the
  coverage page use (US and UK sub-rows once, the global row left out).
- Briefing: a key-figure strip above the Key points (developments with items, clinical studies, coverage or payment
  changes, formal regulatory decisions and formal HTA recommendations detected), a definition of developments, and
  a build status line in the side column (validated, failed, fallback and source counts, as in `build.json`).
- Evidence: active filters appear as removable chips above the results with a live "X of N items" count and a
  Reset button; when nothing matches, the message names the filters in force and offers a reset. The Clinical
  evidence chip no longer applies a hidden "Primary evidence" filter.
- Analysis spacing after "Compared with recent builds"; layout fixes at 375 px (filters in two columns, key
  figures in two columns, Figure 1 notes wrap).

## 2026-12-16

- Visual refresh (display only; no classification, count, ranking or data changes):
  - Self-hosted Source Serif 4 and Source Sans 3 (SIL Open Font License, licence files in `docs/fonts`); no
    external requests. One burgundy accent, neutral greys, amber only for warnings. Light and dark mode (follows the
    system setting); all text meets 4.5:1 contrast (tested).
  - Tabs read Briefing · Evidence · Analysis · Methods · About (anchors unchanged). The header counts developments
    and items, as the Key points do.
  - Briefing: dateline and title, Key points from fixed count templates (each shown only when its condition holds),
    Figure 1 (developments by domain, events), Latest developments, a side column and one caveat line. The footer
    gives a cite-as line.
  - Featured story: the highest-ranked item of the last 72 hours, else the latest formal or official-body item of
    the last 7 days, else the highest-ranked of the last 7 days; older only when nothing else qualifies. Within each
    step a primary or official-source item comes before a secondary report.
  - Evidence: search, domain chips and filters (region, source type, design, materiality, date; more under "More
    filters"); article-style entries with a neutral outlined label.
  - Analysis: every panel is a numbered figure with a data note; build health and source status move here. Methods
    opens with "How far to trust it" and lists the pipeline as numbered steps.
  - The build history records the number of developments per build; Key points add "typical: about N" once seven
    builds of that history exist.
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
