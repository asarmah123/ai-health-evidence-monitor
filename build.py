#!/usr/bin/env python3
"""
Static AI x HEOR x Market Access feed page generator.

Fetches RSS feeds, the arXiv API, and a few non-RSS pages; classifies, ranks and
dates every item by transparent rule (no language model); renders docs/index.html.

Run:  python build.py            (full build)
"""

import argparse, functools, hashlib, html, json, os, re, sys, time
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin

import feedparser, requests, yaml
from bs4 import BeautifulSoup

try:
    from bs4 import MarkupResemblesLocatorWarning
    import warnings
    warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)
except Exception:
    pass

ROOT = Path(__file__).parent
DOCS = ROOT / "docs"
CACHE = ROOT / "data" / "cache.json"

# GitHub Actions turns a stdout line starting with `::error` / `::warning` / `::notice` into a run annotation. Every
# annotation goes through ci_annotate so the TEST step cannot raise one: the test suite sets this flag, and then the
# same message prints as a plain line. The real build never sets it, so its annotations are unchanged.
# The repo is public, so annotations are public: ci_annotate strips URLs, bare hosts, query strings and
# credential-like pairs from every message (scrub_public); the private history.json holds the detail.
ANNOTATIONS_OFF_ENV = "HEOR_NO_CI_ANNOTATIONS"
_PUB_URL = re.compile(r"\b[a-z][a-z0-9+.\-]*://\S+", re.I)
_PUB_HOST = re.compile(r"\b(?:[a-z0-9\-]+\.){2,}[a-z]{2,}\b(?:/\S*)?", re.I)
_PUB_SECRET = re.compile(r"[\w.\-]*(?:token|key|secret|passw|auth|sig|session|cookie)[\w.\-]*\s*[=:]\s*\S+", re.I)
_PUB_QUERY = re.compile(r"\S*\?\S*=\S*")


def scrub_public(text):
    """Remove URLs, hosts, query strings and credential-like pairs from text bound for a public surface."""
    text = re.sub(r"\s*with url:\s*\S+", "", str(text), flags=re.I)
    for rx in (_PUB_URL, _PUB_QUERY, _PUB_HOST, _PUB_SECRET):
        text = rx.sub("", text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def ci_annotate(level, title, msg):
    title, msg = scrub_public(title), scrub_public(msg)
    if os.environ.get(ANNOTATIONS_OFF_ENV):
        print(f"[ci-annotation {level}, suppressed in tests] {title}: {msg}")
    else:
        print(f"::{level} title={title}::{msg}")
# Every request names the monitor and its public address. No browser identity, no changing agents, no proxies: a source
# that refuses the monitor is asked again later (see "Polite retry"), and if it still refuses it is reported as failed.
USER_AGENT = "AI-in-Health-Evidence-Monitor/1.0 (+https://asarmah123.github.io/ai-health-evidence-monitor/)"
FEED_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}
PAGE_HEADERS = dict(FEED_HEADERS, Accept="text/html, application/xhtml+xml;q=0.9, application/xml;q=0.9, */*;q=0.8")
UA = dict(FEED_HEADERS, Accept="application/json, application/xml;q=0.9, text/html;q=0.9, */*;q=0.8")   # the APIs
LAYERS = ["research", "clinical", "regulation", "heor", "access", "industry"]
# Bump when classification/ranking rules change, so historical analytics stay reproducible.
# 1.1: added Latin America region + European/LATAM HTA & regulator bodies (source expansion).
# 1.2: trend terms counted with a leading word boundary (\bterm) — excludes embedded
#      substrings like "reagent" for "agent"; one-time discontinuity in term history.
# 1.3: native RSS/scrape feeds gated for AI/digital-health relevance (general non-AI items
#      like leadership appointments, drug approvals and epidemiology are dropped).
# 1.4: AI-relevance gate made global — also covers the other broad paths that aren't AI-scoped
#      (general CMS Federal Register notices, whole-journal PubMed, site-scoped news). Only
#      inherently-AI sources are exempt. Further one-time volume reduction in history.
# 1.5: recover clear AI false-negatives — add ambient voice (AI scribes), software-as-a-medical
#      (service+device), digital twin/phenotyping/behavioural; exempt the AI×HTA PubMed query.
# 1.6: also exempt the JAMA/BMJ 'AI in medicine' PubMed queries (AI-scoped, so clinical-titled
#      AI papers were slipping through).
# 1.7: per-source (tier-based) lookback windows — monthly journals get ~45 days, weekly ~21 —
#      and the per-feed cap moved AFTER the relevance gate, so relevant items aren't starved by
#      newer noise. Captures more low-cadence journal papers; a one-time step in volume/history.
# 1.8: healthcare-relevance gate on Google-News items (drops non-health AI noise their loose
#      queries pull — cybersecurity/sport/politics), and a reimbursement-precision reclassifier
#      that keeps only genuine coverage/HTA items in the 'access' stream (rest → regulation).
# 1.9: category-precision pass — (a) AI-keyword gate the ClinicalTrials 'AI/ML' query (drops non-AI
#      drug/cohort trials); (b) health-gate all Google-News URLs, not just gnews-configured ones;
#      (c) drop market-research PR padding; (d) access reclassifier routes company news → industry
#      and excludes private-insurer AI; (e) HEOR reclassifier moves non-economic AI reviews → clinical.
# 2.0: health-only Research — the research layer (frontier-AI newsletters + arXiv) is now health-gated,
#      keeping AI-in-health work and dropping general-AI capability news. Completes the precision pass.
# 2.1: evidence-type + strength metadata — a deterministic item-level layer (RCT, systematic review,
#      regulatory guidance, funding deal, commentary …) with a coarse strength badge (Primary /
#      Secondary / Policy / Market / Commentary). Additive only; stage counts and history unchanged.
# 2.2: research-layer precision — frontier-AI newsletters / company blogs (product launches, training
#      programmes) that passed the health gate are routed to industry; research keeps preprint/journal
#      contributions only. Adds a healthcare-relevance field (Direct clinical / Healthcare operations /
#      Biomedical research / Adjacent AI / General AI).
# 2.3: AI-modality field (Imaging / LLM / CDS / Digital therapeutic / Predictive / Robotics / Monitoring
#      / Drug discovery); finer evidence types for regulation (Authorisation vs AI governance vs
#      Guidance) and industry (Acquisition / Funding round / Partnership / Product launch / Deployment).
# 2.4: precision patch — industry commercial-event type is judged on the title only (teaser summaries
#      no longer misfire 'Funding'/'Deployment'); over-broad triggers tightened; clinical-stage items
#      default to Direct clinical before the 'adjacent AI' net (no demotion on a stray 'agentic').
# 2.5: (Phase 2) evidence-maturity 0–4 lifecycle level for evidence items — Discovery / Retrospective
#      / Prospective / Randomised·synthesis / Real-world — from evidence type + design keywords.
# 2.6: (Phase 2) reimbursement two-signal split — the 'access' stream now labels each item as
#      'HTA / market access' (readiness: appraisals, safety expectations, HTA-body statements) or
#      'Payment / coverage' (the actual coding/coverage/payment decision). HTA precedes payment.
# 2.7: inclusion-rule tightening — (a) Reimbursement is payment/coverage ONLY: HTA/value → HEOR,
#      governance (e.g. HIQA) → Regulatory; (b) HEOR drops corrections/retractions (→ literature) and
#      newsletters/digests (→ industry) and gains subtypes (HTA report / Budget impact / Value framework
#      / Methodology); (c) evidence-maturity shown as a descriptive label instead of L0–L4.
# 2.8: (a) Regulatory precision — generic policy/marketing/adoption news (no regulator source and no
#      regulatory/governance/safety signal) routes to industry; (b) Industry business-event taxonomy
#      gains Executive move / Company strategy / Industry analysis.
# 2.9: 'Market access, reimbursement & coverage' — the stream now also keeps market-access mechanisms
#      (procurement, payment models, adoption pathways), labelled 'Market access', alongside
#      'Payment / coverage' decisions; HTA value assessment still routes to HEOR.
# 2.10: healthcare-relevance precision — reduce 'Adjacent AI' over-tagging by recognising more
#       operations (staff hours, EHR, care costs, health plan) and clinical (behavioural health,
#       renal, hospital, clinician) signals, so healthcare-business items aren't mislabelled adjacent.
# 2.11: metadata precision — modality recall (screening / risk-detection → CDS) and broader commentary
#       detection (editorials, 'in the age of…', research-agenda / policy essays → Commentary), so
#       opinion pieces are separated from empirical evidence. Stage counts unchanged (history stays comparable).
# 2.12: administrative notices (corrections, retractions, errata, author replies) are dropped entirely —
#       they are not evidence and no longer count in Clinical / HEOR / Regulatory (opinion still kept &
#       filterable as Commentary; this is a distinct rule from commentary tagging).
# 2.13: Clinical-evidence precision — (a) veterinary/agriculture/plant-science papers from broad PubMed
#       queries dropped globally; (b) education, bibliometric and framework/opinion papers tagged
#       Commentary (filterable out of the empirical view); (c) pure AI method/model-development papers
#       with no patient validation moved clinical → research; (d) category description broadened to match.
# 2.14: Clinical category opens on Primary-evidence by default (commentary opt-in via the Evidence
#       filter — presentation only, counts unchanged); iPatient/iDoctor perspective tagged Commentary.
# 2.15: enforce the clinical inclusion rule via strength — opinion/perspective (sovereign, algorithmic
#       fairness) and adoption-attitude studies (trust in AI, eHealth literacy) → Commentary; narrative
#       field-summaries ("…challenges and future directions", "paradigm shift") → Review/Secondary. So
#       the default Primary view answers "does it work in patients?"; these stay one filter away.
# 2.16: HEOR precision — HTA-ecosystem commentary/news (broad-news opinion with no evidence signal)
#       labelled "HTA perspective" / Commentary (non-primary) instead of "HEOR / value", so genuine
#       value evidence (models, evaluations, HTA reports) is distinct. Description: "demonstrated"→"assessed".
# 2.17: Market-access precision + UX — EU Joint Clinical Assessment routed to HEOR (it's an HTA
#       mechanism, was landing in Industry); empty-category message is now honest and category-aware
#       (the "Market access" stage is sparse by nature — it fills only when a payer/HTA body acts).
# 2.18: Market-access enrichment — description makes procurement explicit; market-access retention
#       recognises hospital/national purchasing signals (tenders, framework agreements, adoption/
#       diagnostic funds), so purchasing-route access items stay in the stage rather than Industry.
# 2.19: Ranking-only (history-neutral) — within Market access, a formal payer/coverage decision gets
#       a small rank edge over procurement/tender announcements, so reimbursement decisions surface
#       first. Stage counts and classification unchanged.
# 2.20: leak fixes — (a) EU Joint Clinical Assessment now stays in HEOR end-to-end (added to _HEOR_RE
#       so refine_heor doesn't evict what refine_access routed in); (b) out-of-scope filter extended to
#       insect farming / aquaculture / animal-feed and non-health domains (sport).
# 2.21: market-access normalisation — access items now carry structured facets decision_type
#       (Coverage / Payment-coding / Procurement / Funding / Guidance) and payer_type (National HTA /
#       Commercial payer / Hospital-provider / Government), exported for richer analytics. Data-only.
# 2.22: security — CSV/Excel exports are now formula-injection safe (third-party feed titles beginning
#       with = + - @ are prefixed with an apostrophe). Export-only; classification/history unchanged.
# 2.23: geography completeness — country_of also matches the source name, so national regulator / HTA /
#       payer items are placed even when the headline omits the country (US payers, ARPA-H, NUHS added);
#       adoption-attitude leak fixed (AI aversion / trust-and-accept → Commentary); content-attribution
#       principle added to Trust & limitations. Region breakdown will place more items going forward.
# 2.24: maturity sprint — (a) access facets no longer default: decision_type/payer_type are 'Unknown'
#       when unmatched (no false certainty); relabelled (Funding programme, HTA recommendation; HTA
#       agency / National payer / Procurement body / Hospital-system). (b) structured geography from
#       ClinicalTrials.gov location country (strongest source, wins over regex). (c) adoption-attitude
#       phrase family broadened. (d) disclaimer: automated-classification + no-endorsement framing.
#       (e) build.json gains geography_completeness_pct. (f) CSP meta added. No new sources.
# 2.25: review-detection gap — narrative reviews titled "current applications and future perspectives"
#       now classify as Review/Secondary (were leaking as Journal study/Primary).
# 2.26: industry-event fix — 'raises' only reads as a Funding round with a money/round context, so
#       headlines like "AI misdiagnoses raise new liability questions" are no longer Funding round.
# 2.27: CI resilience (no classification change) — errored-source guard: when >30% of sources error
#       (e.g. Google News rate-limiting the runner), the build aborts and holds the last good site
#       instead of publishing a gutted one. Activates under the existing FAIL_ON_DEGRADE env.
# 2.28: overview accuracy — (a) coverage litigation ("court examines…coverage decision") no longer
#       counts as a Coverage decision (facet + hero metric); (b) "HTA & value evidence" tile counts
#       HEOR-stage items (matches the stage/topic), not "items from a PubMed query"; (c) Geography
#       By-region/country counts all placed items (matches completeness metric); (d) hero label
#       "Regulatory actions"→"Regulatory updates" (regulation-stage items include guidance/statements).
# 2.29: featured-story framing — a coverage/regulatory court case now surfaces under a "Legal /
#       litigation" digest bucket with accurate why-it-matters copy, not framed as a regulator's decision.
# 2.30: primary-source links — when the same story appears from both a Google-News redirect and a
#       direct publisher/regulator/journal feed, near-duplicate collapse now keeps the primary link.
# 2.53: classification precision — (a) a Google-News item is never typed as a primary body
#       (Regulator/HTA/Journal) from its publisher name: gnews provenance types by publisher (trade
#       press) else 'Other', since the redirect is a discovery link, not a primary source (fixes an
#       ANVISA/COFEPRIS query typing "Mexico Business News" as Regulator). (b) governance / regulatory-
#       science / methods journal papers with no clinical-validation signal route clinical→research
#       (a governance framework, a CE-mark/FDA approval-timeline analysis, a terminology-standardisation
#       methods study are scholarship, not clinical evidence). (c) curated event-cluster added for the
#       FDA generative-AI guidance thread so multi-outlet coverage collapses to one primary.
# 2.54: full-build audit cleanup — (a) the clinical→research refiner also catches viewpoint / position /
#       benchmark / framework papers (agenda, 'the case for', guardrail, named Challenge, benchmark,
#       'towards a … framework'), still guarded by the clinical-validation signal so real studies stay.
#       (b) roundups/digests ('The Week in Health', 'Weekly Digest', 'Recon:') are routed out of any
#       evidence/regulatory stage to industry — a compilation is not a discrete evidence item. (c) geo:
#       an unambiguous country NAME in a headline (Bulgaria/Romania/Greece/Portugal/Hungary/Czechia)
#       wins over a regulator comparison drawn in the body (fixes a Bulgaria story tagged Germany).
# 2.55: evidence-strength honesty — a non-empirical scholarship paper (viewpoint / position / benchmark /
#       framework / governance / regulatory-science, with no patient/trial/cohort/real-world signal) can no
#       longer carry a 'Primary evidence' badge: strength is downgraded to Methodology / Secondary evidence
#       (parallel to the existing transport-layer gate). Genuine studies keep 'Primary evidence'. The
#       classification-precision eval now grades evidence_type, strength, decision_type and payer_type in
#       addition to stage / source_type / region (7 dimensions).
# 2.56: credibility hardening (Tier 2/3) — (a) new validation checks: link/provenance coherence for
#       Google-News items (publisher present, publisher_url is a homepage, resolved_url host matches
#       publisher — E13/E14/E15), date sanity (implausibly-old + materially-stale — E16/E17), and residual
#       near-duplicate detection (same headline under two links — E18). (b) superlative guard: 'led /
#       most active / top' snapshot claims are suppressed unless the leader clears a floor (>=3) AND
#       strictly beats the runner-up, so thin/tied bases aren't dressed as findings. (c) post-deploy
#       freshness verifier (verify_deploy.py) confirms the LIVE site reached this build. No item's
#       stage/type/strength changes here — display + validation only.
# 2.57: featured-slot fix — OPEN now outranks primary-source in select_featured, so a paywalled item
#       (e.g. 'STAT+:') is featured ONLY when no open candidate exists; an open story (even via a
#       Google-News redirect) is preferred, since a marquee click landing on a paywall is a worse first
#       impression than one that reaches the article.
# 2.58: opinion-column handling — named opinion formats ('[Reporter's Notebook]', op-ed, guest column,
#       analysis piece) are now recognised as Commentary and excluded from the evidence stages, so an
#       analysis column can no longer be typed a 'Regulatory authorisation' (because its title says
#       'approval') nor headline the featured slot as 'a move by a major regulator'. The precision eval
#       now also grades an '(excluded)' outcome, so opinion exclusion is a first-class, tested result.
# 2.59: measurement-and-learning loop (observability; no classification change) — (a) low-confidence
#       REVIEW QUEUE: apply_classification_refiners(trace=True) records each item's refine trail;
#       boundary_reasons() flags the least-certain calls (stage reclassified, ambiguous geography,
#       competing signals, news-type-in-evidence-stage) and the build email lists them for human review.
#       (b) ROLLING precision gold (classification_gold_rolling.json) + run_precision.py grade live
#       accuracy per-facet/per-class with append-only history, separate from the frozen regression gold.
#       (c) sample_for_review.py stratified sampler + promote_reviews.py (boundary→corrected→rolling→
#       frozen promotion path + boundary-queue hit-rate metric). (d) native_url_pct in build.json.
#       (e) EVALUATION.md documents the system, boundaries and the weekly loop. Internal trace keys are
#       stripped before export/embedding.
# 2.60: error-family fixes from the 2026-09-14 fresh sample, generalised from the item-level 09-29 patches
#       (A-10/A-11): (1) a regulator authorisation event is never 'access' unless the headline carries a
#       payment/coverage DECISION; (2) lightweight review formats (quick/brief/mini/short review, primer) are
#       excluded; (3) an LLM evaluated on a non-clinical meta task (exam questions, references/citations,
#       medical writing, coding) is research; (4) FDA-Sentinel phenotype/case-definition algorithms are
#       excluded; (5) every MACRO country is recognised by name in titles (word-bounded) and the region table
#       covers the full country list (+ CT.gov 'Czechia' fix). Frozen + rolling gold unchanged (100%).
#       Also (A-13) a Google-News item whose redirect resolved to the publisher counts as a primary-source
#       link in featured selection and in H04; (A-17) the specialty follow-topics share clinical_area_of with
#       the specialty scan, which now also counts a preprint server's subject category (never a query name).
#       (A-16) general-AI-vendor / AI-newsletter sources form an 'AI-vendor / horizon' subclass: listed and
#       filterable (follow-topic + exported `subclass`), never counted as market access nor featured.
# 2.61: (D4) narrative and scoping reviews are excluded like quick/mini reviews; systematic reviews and
#       meta-analyses stay (68 of 3,212 log items move to excluded, 0 in the 2026-12-02 feed). (D5, cascade
#       P1) refine_access_layer's fallback goes to regulation only with a regulatory signal (title + summary,
#       or a native feed's source name), else straight to industry: double hops on the log 158 → 28, 0 final
#       stages change. (A-24) safety-alert / recall sources need an AI / software / digital-health signal.
#       Frozen + rolling gold unchanged (100%).
# 2.62: (E1) HEOR / HTA carve-out from the D4 exclusion: a non-news narrative or scoping review whose title carries
#       an economic-evaluation / HTA / reimbursement signal is kept and classified normally. Clinical scoping
#       reviews, 'systematic scoping reviews' without that signal and news stories about a review stay excluded.
#       Frozen + rolling gold unchanged (100%).
# 2.63: (2026-12-08 review) new deterministic facet `materiality` — news_commentary | new_evidence |
#       formal_regulatory_decision | formal_hta_recommendation | coverage_or_payment_change | adoption_procurement |
#       other — derived only from fields the build already sets (stage, evidence_type, decision_type; see
#       materiality_from). Shown on each item, filterable, last column of the CSV/JSON export. Frozen + rolling gold
#       carry expect_materiality only where it follows from the already-reviewed labels (graded sparse); no
#       existing label changes.
# 2.64: (2026-12-08 decision 2) materiality: coverage_or_payment_change and adoption_procurement need a non-news
#       source (Regulator or HTA / payer), the same rule as "formal"; commentary about payment or deployment is
#       news_commentary. Only the materiality facet changes; gold expect_materiality updated to follow.
# 2.65: (2026-12-08 G2) NHS England's own channel is typed "HTA / payer" (payer / commissioner) and counted as a
#       payer body, so its own coverage / procurement items can be coverage_or_payment_change / adoption_procurement.
#       DHSC stays "Other". The feed-log has no NHS England row, so no logged materiality changes; gold unchanged.
# 2.66: (2026-12-08 G4) official payer rule documents (a private extension since 2026-12-09). Their evidence type
#       comes from provenance: a proposal is "Consultation / policy" (materiality other, never a payment change); a
#       final decision is "Payment / coverage". Materiality: Consultation / policy -> other (no existing item had
#       that type with a decision type, so no existing output changes). News reports of a decision link to it.
# 2.67: (2026-12-08 H1) new materiality value `proposed_decision`: a formal body's proposal or consultation
#       (evidence type Consultation / policy read at a Regulator or HTA / payer source, e.g. a PROPOSED CMS rule or a
#       regulator's own consultation) is proposed_decision, never coverage_or_payment_change. The same type from
#       any other source (press, news search) stays `other`. Gold has no Consultation / policy row: unchanged.
# 2.68: (2026-12-08 decision 4) a proposal / consultation (Consultation / policy) reported by the press, a news search
#       or any non-official publisher is news_commentary (was other); read at the body's own source it stays
#       proposed_decision. Also (decision 3): a native CMS comment-solicitation section is Consultation / policy even
#       in a final rule. Gold has no Consultation / policy row: unchanged.
# 2.69: (2026-12-10) formal_regulatory_decision excludes, judged on the title / summary at a regulator's own channel:
#       strategy documents and commission / advisory reports (other), conference / agenda news (news_commentary) and
#       medicines notices with no AI / software signal (other).
# 2.70: (2026-12-11) relevance misses: sunscreen formulation / materials design is out of scope; a trial sponsor's
#       name is not an AI signal; "diagnose failures" (software) is not a health signal; conference proceedings
#       collections are dropped. Gate only: no classification rule changed.
# 2.71: (2026-12-11) body roles: "HTA / payer" bodies split into HTA body (assesses value; recommendations inform
#       decisions) and payer / health system (decides coverage, funding, purchasing). A body is shown under its main
#       function; per item, a coverage, payment or procurement change counts a regulator or a body with both
#       functions as payer / health system, and an HTA recommendation counts a body with both functions as an HTA
#       body. BfArM's main function is regulator (its own channel is typed Regulator). The source type "HTA / payer"
#       (materiality rules, gold) and the ranking are unchanged.
# 2.74: (2026-12-16) study design: an evidence item whose title and summary name no design is stored as
#       not_stated (label "Not stated"; was the default Retrospective, level 1), in the item data, the classification
#       history and the CSV / JSON exports. A study that says retrospective keeps Retrospective. No gold row changes
#       (gold does not grade the maturity facet).
# 2.75: (2026-12-17) the access-stream fallback (an access item with no payment, HTA-value or industry signal) no
#       longer reads the name of an HTA or dual-role body (NICE, CDA-AMC / CADTH, G-BA, IQWiG, PBAC, MSAC,
#       Zorginstituut, HAS) as a regulatory signal, in the title, summary or the feed's own name. An item whose only
#       signal is such a name goes to HEOR & HTA (Market access when its title names payment, reimbursement or
#       coverage), as news / commentary with no decision type, so it never counts as a decision. The names keep
#       their meaning everywhere else.
# 2.78: (2026-12-17) study design and record status are separate facets. study_design keeps the design only (RCT,
#       prospective, retrospective, diagnostic accuracy, external validation, real-world, systematic review,
#       meta-analysis, economic evaluation, not identified); the new record_status says what kind of record it is
#       (journal-indexed article, preprint, trial registry record, conference abstract, other). A preprint or a trial
#       registration keeps its own design where one is identified (2.77 gave it the design "preprint" or
#       "trial_registration"). Stage, evidence type and materiality are unchanged.
# 2.79: (2026-12-17) labels only. The record status for a journal or bibliographic-database article is
#       "journal-indexed article", shown as "Journal-indexed article" (was "peer-reviewed article": the rules do not verify
#       peer review). The rule that assigns it is unchanged; no other facet moves.
# 2.80: (2026-12-19) relevance gate, vendor press and ranking. (1) Adjacent AI (a Research or Industry item that is
#       health without AI, AI without health, or a basic-biology title with no health
#       term) is not published; it stays in the private detection log. A care channel alone (telehealth, virtual care)
#       is not a technology signal; nor is digital health without an AI term, except a named digital-health reimbursement
#       pathway (DiGA, digital therapeutics, PECAN, FDA's TEMPO digital-health pilot). (2) Geography keys match whole tokens (with demonym endings): "ema " no longer
#       matches the end of "CagriSema ", "g-ba" no longer matches "learning-based". (3) A press-release wire item about
#       a company's own product is excluded in every domain (read from the feed name, the publisher and the link host),
#       including a regulator approval reported only in such a release; so is investor content (stock tips, stock
#       lists, buy / sell ratings; read from the title). (3b) A journal-indexed article is never a news round-up, and the
#       clinical areas, anatomy and diseases count as health terms in every relevance test. (4) Ranking: a trial registration -1 (was +1
#       for a registered trial); an education or training-only news item or page -1; at equal score an official formal
#       decision ranks first and a trial registration or a preprint last; the Clinical evidence featured slot prefers a
#       journal-indexed article, then a preprint, then a registration.
# 2.81: (2026-12-20) (1) event and webinar listings (virtual event, webinar, conference or summit announcement, "register
#       now", "join us") are excluded in every domain; a report from an event is not a listing. (2) The technology test
#       of the relevance gate extends to Clinical evidence and HEOR & HTA: an AI term or a named digital-health pathway
#       (or a methods paper on valuing digital health technologies). (3) The gate reads the title, the
#       full abstract (or the registry record) and the indexed keywords, not the short display summary; a journal,
#       preprint or registry item whose abstract or description the build does not hold is not judged and stays
#       (export column relevance_basis). New AI terms: classifier, semi-supervised, automated sleep staging.
# 2.82: (2026-12-20) the HTA body NICE is matched only as the uppercase whole word "NICE" or its full name, never the
#       ordinary word "nice", and never the software company (NiCE, NICE Ltd, NICE CXone; contact-centre,
#       customer-experience and stock-market contexts), in every rule that reads the name. A news-search item is NICE's
#       only when its own text names the body, not because a NICE query found it.
# 2.83: (2026-12-21) digital health needs an AI term. (1) A named digital-health pathway (DiGA, digital therapeutics,
#       PECAN, FDA's TEMPO pilot) is no longer a technology signal, and the methods-paper exception (a paper on valuing
#       digital health technologies) is removed: a Research, Clinical evidence, HEOR & HTA or Industry item about
#       digital health is published only with an AI term. (2) In every domain, Regulation and Market access included,
#       an item whose subject (title) is a digital therapeutic or DiGA and whose text has no AI term is not published
#       (adjacent_reason "digital therapeutic without AI"). A journal, preprint or registry item whose abstract the build
#       does not hold is still not judged on its title. Found by the classification audit of 21 December 2026.
# 2.84: (1) a press release on a press-release distribution site (openPR, EIN Presswire, PRWeb, Newswire, PRLog and the
#       like; read from the publisher or the site's address, never the title) is a vendor release, and a market-research
#       release (a market's size, share, outlook or forecast, a CAGR, an outlook over 20xx to 20xx) is excluded, in every
#       domain. (2) A journal or preprint item held by its title only is looked up by DOI (Crossref, PubMed, the article
#       page's description; cached; fails open) and the relevance gate reads the abstract; relevance_basis records
#       "abstract via Crossref / PubMed / publisher". Learning methods named without "AI" (graph learning, transfer
#       learning, self-supervised, contrastive learning) are a technology signal. (3) An item still read from its title
#       only ranks one point lower.
# 2.85: a title about materials science, chemistry or sensor engineering (fabrication, heterojunctions, MXenes,
#       nanocomposites, catalysts, batteries, gas sensing) with no health term and no health use is Adjacent AI
#       ("materials science without health use") in every domain but Regulation and Market access. Found by the review
#       of a gas-sensor paper kept as Clinical evidence on its abstract's boilerplate ("human health protection").
# 2.86: (1) AI methods named without "AI" are a technology signal, in the relevance gate and the featured-title check:
#       retrieval-augmented generation, transformer variants, neural ODEs, multi-task learning, mixture of experts,
#       vision-language models, diffusion models, YOLO, Segment Anything, flow matching, re-rankers, prompt engineering,
#       multiple-instance and weakly supervised learning, attention mechanisms, neuromorphic computing and the like; and,
#       in the title only, a named network ("...Net"). (2) Clinical evidence is human health only: a title about plants,
#       animals (veterinary included), ecosystems, energy or industrial testing is out ("not human health") unless it
#       also names patients, clinics or similar, and an item with no health term in its title, abstract or keywords is
#       out ("AI without health"), judged only when the build holds its abstract or registry record.
# 2.87: (1) one AI vocabulary: the intake filter reads AI terms as the relevance gate does (names_ai), so an item whose
#       title names only a method ("mixture of experts", "neural ODE", "vision-language model") is no longer lost before
#       the gate; digital-health terms still enter and the gate judges them. "Agent" alone is no longer an AI term (it is
#       most often a drug or a contrast agent): "AI agent", "conversational agent", "multi-agent system" and the like are.
#       (2) A journal or preprint item held by its title only and without a DOI in its link is looked up by the DOI of its
#       PubMed record, else on PubMed by its number or its exact title; it fails open as before.
TAXONOMY_VERSION = "2.87"
# The counting rules: (first build date, version) of every change that moves published counts. Each history row records
# the version it was counted under, so a trend compares builds counted the same way. Add a line with any such change
# (it need not be a taxonomy change: 2.80 includes the near-duplicate merge fix of the same day).
COUNTING_RULES = (("2026-12-19", "2.80"), ("2026-12-20", "2.81"), ("2026-12-20", "2.82"), ("2026-12-21", "2.83"), ("2026-12-22", "2.84"), ("2026-12-22", "2.85"), ("2026-12-23", "2.86"),
                  ("2026-12-23", "2.87"))
COUNTING_RULES_VERSION = COUNTING_RULES[-1][1]
# Scope note shown wherever stage / evidence-type / HEOR counts appear (A-18): the counts are a topic
# classification of titles + metadata, never a judgement of evidence quality.
CLASSIFICATION_NOTE = "Topic classification from titles and metadata. Not an assessment of evidence quality."
# Canonical wording (one place): the site, the RSS feeds and the README check read these.
W1_WHAT = ("A public, rule-based monitor of AI in healthcare, covering research and clinical evidence, regulatory "
           "developments, health technology assessment and market access. Designed for clinical AI researchers, "
           "healthcare practitioners, developers and professionals in HTA, HEOR, regulatory science and market "
           "access.")
W3_JOURNEY = ("Six interconnected evidence and decision domains that technologies may encounter at different "
              "stages of development and adoption.")
W3_NOTE = "These dimensions interact, overlap, and are not all required for every technology."
W4_COVERAGE = ("For regulated AI devices, adoption often depends on clinical evidence, authorisation and payment "
               "arrangements; providers may also purchase technologies from their own budgets, alone or alongside "
               "existing reimbursement.")
# Market access category: procurement and reimbursement are distinct mechanisms, not alternatives.
ACCESS_MECHANISMS = ("Procurement and reimbursement are different mechanisms and often work together: a provider may "
                     "purchase a technology while the care it supports is paid through existing reimbursement.")
# Display-only grouping of the six stages into three dimensions plus market context; the stages and every rule
# underneath are unchanged. HEOR, HTA & value is shown once, under institutional assessment: the evidence-maturity
# facet does not separate value evidence from HTA outputs in a way that sums to the category.
DIMENSIONS = (("Evidence generation", "research and clinical evidence", ("research", "clinical")),
              ("Institutional assessment", "regulation, safety and governance; HEOR and HTA", ("regulation", "heor")),
              ("Routes to adoption", "coverage, reimbursement, procurement, commissioning", ("access",)),
              ("Market context", "industry and investment", ("industry",)))
HEOR_PLACEMENT_NOTE = ("HEOR, HTA & value is shown once, under institutional assessment: value evidence and HTA "
                       "outputs are classified together in one category.")
ROLES_NOTE = ("Regulatory authorisation determines whether a regulated technology can be marketed for its intended "
              "use. HTA informs decisions about its value, while payers and healthcare systems determine coverage, "
              "funding and purchasing arrangements.")
PERFORMANCE_NOTE = "Good classification accuracy does not imply complete decision coverage."
# What an item reports (materiality, 2.63), shown next to stage activity; formal decisions are the first three.
DECISION_COUNTS = (("formal_regulatory_decision", "Formal regulatory decisions"),
                   ("formal_hta_recommendation", "Formal HTA recommendations"),
                   ("coverage_or_payment_change", "Coverage or payment changes"),
                   ("proposed_decision", "Proposed decisions / consultations"),
                   ("adoption_procurement", "Adoption / procurement developments"))
FORMAL_DECISIONS = ("formal_regulatory_decision", "formal_hta_recommendation", "coverage_or_payment_change")
DECISION_STAGES = ("regulation", "heor", "access")
W5_SHORT = ("A public, rule-based monitor of AI in healthcare, covering research and clinical evidence, regulatory "
            "developments, HTA and market access.")
# Short labels of the Relevance facet for the home snapshot line (facet counts only).
RELEVANCE_SHORT = {"Direct clinical": "direct clinical", "Healthcare operations": "operations",
                   "Biomedical research": "research", "Adjacent AI": "adjacent AI", "General AI": "general AI"}


def relevance_mix(items):
    """'51 direct clinical · 29 operations · 4 research' from the items' Relevance facet."""
    from collections import Counter
    c = Counter(i.get("relevance") for i in items)
    return " · ".join(f"{c[k]} {v}" for k, v in RELEVANCE_SHORT.items() if c.get(k))
_QA_STATS = {}   # populated by validate_or_abort, read by the build manifest
_QA_DROPPED_BY_SRC = {}   # source -> items dropped by the QA gate (in memory only; the source status reads it)
_REACHABLE_SOURCES = set()   # native feeds that fetched OK with >=1 entry (even if all relevance-filtered)
STAGE_COLOR = {"research": "#6a4c93", "clinical": "#9c2c44", "regulation": "#2f6f9f",
               "heor": "#1f8a70", "access": "#b0842b", "industry": "#64748b"}
TIERS = ["daily", "weekly", "monthly"]

# Respectful pacing: never fire requests faster than one every _MIN_GAP seconds.
_MIN_GAP = 0.5
_last_req = [0.0]


def _throttle():
    dt = time.time() - _last_req[0]
    if dt < _MIN_GAP:
        time.sleep(_MIN_GAP - dt)
    _last_req[0] = time.time()


# ---- Polite retry (2026-12-20) -------------------------------------------------------------------------------------
# A source that refuses a request, is overloaded or times out is asked again at most twice: after 30 s, then 60 s, or
# after the time its Retry-After header names (at most 120 s). 404 and 410 are answers, never retried. All retries of a
# build share one time budget (waits and the repeated requests); once it is spent, the remaining sources fail at their
# first refusal. A dropped connection or an HTTP 500 is asked again once, after 2 s.
RETRY_STATUS = frozenset({403, 415, 429, 502, 503, 504})
RETRY_WAITS = (30, 60)
RETRY_AFTER_MAX = 120
RETRY_BUDGET = 360
_retry_spent = [0.0]
FETCH_LOG = {}              # source -> {attempts, status, recovered}: this build's retrieval (names: private history only)


def reset_fetch_log():
    _retry_spent[0] = 0.0
    FETCH_LOG.clear()


def retry_after_seconds(value, now=None):
    """The wait a Retry-After header asks for (seconds, or an HTTP date), between 0 and RETRY_AFTER_MAX; None if it has
    none that can be read."""
    value = (value or "").strip()
    if re.fullmatch(r"\d+", value):
        return min(int(value), RETRY_AFTER_MAX)
    try:
        from email.utils import parsedate_to_datetime
        d = parsedate_to_datetime(value)
        d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        return min(max(0, int((d - (now or datetime.now(timezone.utc))).total_seconds())), RETRY_AFTER_MAX)
    except (TypeError, ValueError, IndexError):
        return None


def _log_fetch(source, attempts, status):
    """One request's outcome, folded into its source's record: the most attempts any request took, the last failure if
    there was one, and whether the source recovered (a retry was needed and every request then succeeded)."""
    if not source:
        return
    r = FETCH_LOG.setdefault(source, {"attempts": 0, "status": "ok", "recovered": False})
    r["attempts"] = max(r["attempts"], attempts)
    if status != "ok":
        r["status"] = status
    r["recovered"] = r["status"] == "ok" and r["attempts"] > 1


def _is_connection_error(e):
    """A dropped or refused connection (requests.ConnectionError, SSLError), not a timeout or a decoding error."""
    return any(c.__name__ in ("ConnectionError", "ChunkedEncodingError") for c in type(e).__mro__)


def fetch(url, headers=None, timeout=25, source=None, retry=True, ok_status=(), **kw):
    """GET `url` as the monitor, with the polite retry. Returns the response, or raises the last error. `source` names
    the configured source in FETCH_LOG; `ok_status`: error codes that are an answer (returned, not raised)."""
    attempt = 0
    while True:
        attempt += 1
        _throttle()
        t0, wait = time.monotonic(), None
        try:
            r = requests.get(url, headers=headers or FEED_HEADERS, timeout=timeout, **kw)
            if getattr(r, "status_code", 200) not in ok_status:
                r.raise_for_status()
            if attempt > 1:
                _retry_spent[0] += time.monotonic() - t0
            _log_fetch(source, attempt, "ok")
            return r
        except Exception as e:                                # any error is recorded; only refusals and timeouts retry
            if attempt > 1:
                _retry_spent[0] += time.monotonic() - t0
            resp = getattr(e, "response", None)
            code = getattr(resp, "status_code", None)
            timed_out = code is None and "timeout" in type(e).__name__.lower()
            if retry and attempt <= len(RETRY_WAITS) and (code in RETRY_STATUS or timed_out):
                asked = retry_after_seconds((getattr(resp, "headers", None) or {}).get("Retry-After"))
                wait = RETRY_WAITS[attempt - 1] if asked is None else asked
            elif attempt == 1 and (code == 500 or (code is None and _is_connection_error(e))):
                wait = 2
            if wait is None or _retry_spent[0] + wait > RETRY_BUDGET:
                _log_fetch(source, attempt, f"HTTP {code}" if code else type(e).__name__)
                raise
        _retry_spent[0] += wait
        time.sleep(wait)


def get(url, timeout=25, **kw):
    """Fetch a feed or a page (headers=PAGE_HEADERS) as the monitor; see fetch()."""
    return fetch(url, timeout=timeout, **kw)


def retrieval_counts(kinds=None):
    """build.json: this build's retrieval. Per source, without its name (the source list is private): its type,
    attempts, final status and whether a retry recovered it; and the totals."""
    rows = sorted(({"type": ((kinds or {}).get(n) or ["Other feed or page"])[0], **r} for n, r in FETCH_LOG.items()),
                  key=lambda r: (r["type"], -r["attempts"], r["status"]))
    again = [r for r in rows if r["attempts"] > 1]
    return {"sources": len(rows), "retried": len(again), "recovered": sum(1 for r in again if r["recovered"]),
            "failed": sum(1 for r in rows if r["status"] != "ok"), "added_seconds": round(_retry_spent[0]),
            "per_source": rows}


# ------------------------------------------------------------- private store
# The public repo holds code and the rendered site. Everything that represents
# curation or accumulated work — the source list, the commentary cache, the
# trend history and other private data — lives in private storage and is pulled in
# at build time. With no token, the build falls back to local files so you can
# still develop and test offline.

PRIVATE_REPO = os.environ.get("PRIVATE_REPO", "")  # set in workflow env


def _gh_headers(token, raw=True):
    return {"Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json"}


def private_get(path, token):
    """Fetch a file from private storage. Returns (text, sha) or (None, None).

    Transient network failures (SSL resets, connection drops, timeouts) are retried with backoff —
    the private config/history fetch is on the build's critical path, so a single blip must not
    abort the whole run. A real 404 (file absent) returns immediately; it is not a transient error."""
    if not token:
        return None, None
    import base64
    last = None
    for attempt in range(4):   # ~0 + 2 + 4 + 8s of backoff across 4 tries
        try:
            r = requests.get(f"https://api.github.com/repos/{PRIVATE_REPO}/contents/{path}",
                             headers=_gh_headers(token, raw=False), timeout=25)
            if r.status_code == 404:
                return None, None
            r.raise_for_status()
            meta = r.json()
            if meta.get("encoding") == "none" or (not meta.get("content") and meta.get("size")):
                # Files > 1 MiB: the Contents API returns an EMPTY `content`. Decoding that as "" made
                # log_detections rebuild the append-only feed-log from scratch and overwrite the remote
                # (587 → 115 records, 2026-11-14). Fetch the raw body instead; on failure the retry loop
                # below ends in (None, None) — never ("", sha), which would let a caller overwrite.
                rr = requests.get(f"https://api.github.com/repos/{PRIVATE_REPO}/contents/{path}",
                                  headers=_gh_headers(token, raw=True), timeout=60)
                rr.raise_for_status()
                return rr.content.decode("utf-8"), meta["sha"]
            return base64.b64decode(meta["content"]).decode("utf-8"), meta["sha"]
        except Exception as e:   # noqa: BLE001 — network layer raises many types (SSLError, ConnectionError…)
            last = e
            if attempt < 3:
                print(f"! private store read: {type(e).__name__} — retry {attempt + 1}/3", file=sys.stderr)
                time.sleep(2 * (attempt + 1))
    print(f"! private store read: {type(last).__name__} (gave up after 4 tries)", file=sys.stderr)
    return None, None


_PUT_ATTEMPTS = 3


def _put_timeout(n_bytes):
    """(connect, read) timeout for a PUT of `n_bytes` of request body. The feed-log is ~5.6 MB (~7.5 MB base64)
    and growing; a flat 30 s read timeout lost a day's rows on a slow link (A-25). 120 s floor plus 20 s/MB."""
    return (15, max(120, int(120 + 20 * n_bytes / 1_000_000)))


def private_put(path, text, token, sha=None, msg=None, report=None):
    """Write a file back to private storage. Needs Contents: read & write.

    Up to 3 attempts with backoff (2 s, 4 s) and a size-aware timeout. Returns True/False as before; when
    `report` (a dict) is given it is filled with {ok, attempts, error} so the caller can surface a failure.
    A 409/422 (the file's sha moved — possibly because an earlier attempt that timed out did land) is not
    retried with the stale sha: it is reported as a failure for a human to check."""
    rep = report if report is not None else {}
    rep.update({"ok": False, "attempts": 0, "error": None})
    if not token:
        rep["error"] = "no token"
        return False

    def _body():
        import base64
        body = {"message": msg or f"update {path}",
                "content": base64.b64encode(text.encode()).decode()}
        if sha:
            body["sha"] = sha
        return body

    payload = _body()
    timeout = _put_timeout(len(payload["content"]))

    def _once():
        r = requests.put(f"https://api.github.com/repos/{PRIVATE_REPO}/contents/{path}",
                         headers=_gh_headers(token, raw=False), json=payload, timeout=timeout)
        if getattr(r, "status_code", 200) in (409, 422):
            return f"HTTP {r.status_code} (sha conflict — an earlier attempt may have landed)"
        r.raise_for_status()
        return True

    for attempt in range(_PUT_ATTEMPTS):
        rep["attempts"] = attempt + 1
        try:
            res = _once()
        except Exception as e:   # noqa: BLE001 — network layer raises many types
            rep["error"] = type(e).__name__
            if attempt < _PUT_ATTEMPTS - 1:
                print(f"! private store write: {type(e).__name__} — retry {attempt + 1}/{_PUT_ATTEMPTS - 1}",
                      file=sys.stderr)
                time.sleep(2 * (attempt + 1))
            continue
        if res is True:
            rep.update({"ok": True, "error": None})
        else:                                  # sha conflict: never retried with a stale sha
            rep["error"] = res
            print(f"! private store write: {res}", file=sys.stderr)
        return rep["ok"]
    print(f"! private store write: {rep['error']} (gave up after {_PUT_ATTEMPTS} attempts)", file=sys.stderr)
    return rep["ok"]


# ----------------------------------------------------------------- utilities
def uid(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()[:12]


def safe_url(u: str) -> str:
    """Only allow http(s) links; block javascript:/data: and escape for attribute use."""
    u = (u or "").strip()
    if not (u.startswith("http://") or u.startswith("https://")):
        return "#"
    return html.escape(u, quote=True)


def clean(text: str, limit: int = 320) -> str:
    if not text:
        return ""
    text = BeautifulSoup(text, "html.parser").get_text(" ")
    text = re.sub(r"\s+", " ", text).strip()
    return text[: limit - 1] + "…" if len(text) > limit else text


def gate_text(text: str) -> str:
    """2.81: a source's uncut abstract or record text, for the relevance gate only (item key `_text`: never published,
    stored or shown; the published summary keeps its short display cut)."""
    return clean(text, 20000)


FEED_ABSTRACT_MIN = 200                # characters left once the citation line and the repeated title are taken out


def feed_abstract(summary, title):
    """2.81: the abstract a journal or preprint feed carries, or '' when its description is only a citation line
    ("<journal>, Published online: <date>; doi:...") with the title again, or a one-line standfirst."""
    t = gate_text(summary)
    body = re.sub(r"^.{0,80}?\bPublished online:[^;]{0,40};\s*doi:\s*\S+", " ", t)
    body = body.replace(title or "\0", " ").strip()
    return t if len(body) >= FEED_ABSTRACT_MIN else ""


# Written-out feed dates some publishers put in <pubDate> instead of RFC 822 (Fierce Healthcare: "Dec 8, 2026 3:40pm").
# Read exactly as printed: the calendar date is the publisher's own, no timezone shift is applied (J2, 2026-12-09).
_WRITTEN_DATE_FMTS = ("%b %d, %Y %I:%M%p", "%B %d, %Y %I:%M%p", "%b %d, %Y", "%B %d, %Y")


def _written_date(raw):
    s = re.sub(r"\s+", " ", str(raw)).strip()
    s = re.sub(r"(?i)\s*([ap])\.?m\.?$", lambda m: m.group(1).upper() + "M", s)     # "3:40pm" / "3:40 p.m."
    for fmt in _WRITTEN_DATE_FMTS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    raise ValueError(f"not a written date: {raw!r}")


def when_from(entry):
    """Aware datetime for a feed entry, or None if it carries no usable date.
    We never invent a date: undated items are marked, not stamped with 'today'.
    This keeps the site's promise that dates are read from sources, never estimated."""
    st = entry.get("published_parsed") or entry.get("updated_parsed")
    if st:
        try:
            return datetime.fromtimestamp(time.mktime(st), tz=timezone.utc)
        except (OverflowError, ValueError, TypeError):
            pass
    # fallback: some feeds carry the date only as an unstructured string field.
    # Parsed with the stdlib (RFC822 then ISO8601) — still read from the source, never invented.
    from email.utils import parsedate_to_datetime
    for key in ("published", "updated", "dc_date", "date", "pubdate", "issued"):
        raw = entry.get(key)
        if not raw:
            continue
        for parse in (parsedate_to_datetime,
                      lambda r: datetime.fromisoformat(str(r).replace("Z", "+00:00")), _written_date):
            try:
                dt = parse(raw)
                if dt:
                    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError, OverflowError):
                continue
    return None


def load_cache(token=None) -> tuple:
    """Lens commentary cache. Once the lens is on this file IS your commentary corpus,
    so it lives in the private store, not the public repo."""
    text, sha = private_get("cache.json", token)
    if text:
        try:
            return json.loads(text), sha
        except json.JSONDecodeError:
            pass
    if CACHE.exists():                       # local fallback for offline dev
        try:
            return json.loads(CACHE.read_text()), None
        except json.JSONDecodeError:
            pass
    return {}, None


def save_cache(cache: dict, token=None, sha=None) -> None:
    trimmed = dict(sorted(cache.items(), key=lambda kv: kv[1].get("seen", ""), reverse=True)[:1500])
    text = json.dumps(trimmed, indent=1)
    if not private_put("cache.json", text, token, sha, "cache"):
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(text)               # no token → keep it local


# ------------------------------------------------------------------ fetching
# ---- AI-relevance gate for native feeds --------------------------------------------------
# Native RSS/scrape sources publish their WHOLE output — regulator news, journal tables of
# contents, trade press — most of which isn't about AI. The query-based paths (Google-News,
# PubMed, ClinicalTrials, openFDA, Federal Register) are already AI-scoped by their queries;
# native feeds are not. So we apply a deterministic keyword gate to keep only AI / digital-
# health items. Frontier-AI newsletters (layer 'research') and any source flagged `broad: true`
# are exempt. Transparent and tunable — no model.
# 2.87: the AI terms themselves are the relevance gate's (names_ai: one list for intake, gate and featured titles). This is
# only what intake adds to them: digital-health products by name, which the gate then judges (2.83).
_DIGITAL_PRODUCT_RE = re.compile(r"\b(?:samd|diga|avt)\b|software as a medical|digital behavio")      # 'medical' covers device + service


# 2.73: the AI-or-digital test, one curated vocabulary for every gate (journals, literature searches, news): an
# AI / ML method or a digital-health term in the title, summary or (where the source provides them) MeSH headings /
# author keywords. Over-broad words count only when paired: "model" and "prediction" are not terms, and a bare
# "algorithm" counts in the TITLE only ("When an Algorithm Renews a Prescription"), never from the summary alone
# ("... the treatment algorithm used").
_AI_METHOD_RE = re.compile(
    r"random forest|gradient boost|\bxgboost\b|\blightgbm\b|support vector|convolutional|recurrent neural"
    r"|transformer based|vision transformer|transformer (?:model|architecture|network)|\bbert\b"
    r"|super learner|ensemble learning|federated learning|reinforcement learning|unsupervised learning"
    r"|supervised learning|(?<!market )(?<!customer )(?<!patient )segmentation|radiomic|computer vision"
    r"|automated (?:detection|segmentation|quantification|classification|analysis|diagnosis|triage|identification"
    r"|extraction|screening|measurement|assessment)|artificial neural")
_DIGITAL_HEALTH_RE = re.compile(
    r"digital monitoring|remote (?:patient )?monitoring|telemonitoring|wearable|telehealth|telemedicine|teleconsult"
    r"|mobile (?:health|app\w*|phone app\w*)|\bmhealth\b|smartphone|digital therap\w*|digital health|virtual care"
    r"|\bapp based\b|brain computer interface|digital (?:intervention|platform|tool|biomarker|phenotyping|medicine|twin)")
_PAIRED_ALGORITHM_RE = re.compile(
    r"(?:\bai|learning|computer|computerised|computerized|automated|software|detection|diagnostic|screening|triage"
    r"|predictive|classification|segmentation) algorithm|algorithm (?:based|driven|assisted)|\balgorithmic\b")


_BARE_ALGORITHM_RE = re.compile(r"\balgorithms?\b")


def ai_or_digital(title, summary="", keywords=()):
    """2.73: AI or digital-health relevance over title, summary and MeSH / keyword terms. 2.87: an AI term is what the
    relevance gate counts as one (names_ai); intake adds digital-health terms and a bare "algorithm" in the title."""
    rest = " ".join([summary or "", " ".join(k for k in (keywords or ()) if k)])
    if names_ai(title, rest):
        return True
    head = _HYPHENS_RE.sub(" ", (title or "").lower())
    text = head + " " + _HYPHENS_RE.sub(" ", rest.lower())
    return bool(_DIGITAL_HEALTH_RE.search(text) or _DIGITAL_PRODUCT_RE.search(text) or _BARE_ALGORITHM_RE.search(head))


# 2.82: NICE, the HTA body, is the uppercase whole word (incl. "NICE's") or its full name; "nice" and "Nice" are an ordinary
# word, and the software company (NiCE, NICE Ltd, NICE CXone; contact-centre, customer-experience and stock-market
# contexts) is never the body. Every rule that reads the name reads it through body_lower / is_nice_source.
_NICE_FULL_RE = re.compile(r"\bnational institute for health and care excellence\b", re.I)
_NICE_WORD_RE = re.compile(r"(?<![A-Za-z0-9])nice(?![A-Za-z0-9])", re.I)
_NICE_COMPANY_RE = re.compile(
    r"\bNiCE\b|\bNICE (?:Ltd|LTD|Limited|Systems|Actimize|inContact|Cognigy)\b|(?i:\bcxone\b|\bcontact[ -]cent(?:er|re)s?\b"
    r"|\bcall[ -]cent(?:er|re)s?\b|\bcustomer[ -]experiences?\b|\b(?:nasdaq|tase) ?: ?nice\b)"
    r"|\bNICE(?:'s|\u2019s)? (?i:stock|share price|earnings|revenues?|shares (?:rise|rose|fall|fell|jump|drop|slid|slip|surge|climb)\w*)\b")


def body_lower(text):
    """The text in lower case, with "nice" kept only where it names the HTA body (2.82); its full name adds "nice"."""
    text = text or ""
    company = bool(_NICE_COMPANY_RE.search(text))
    text = _NICE_WORD_RE.sub(lambda m: "nice" if m.group() == "NICE" and not company else " ", text)
    return _NICE_FULL_RE.sub(lambda m: m.group() + " nice", text).lower()


def names_nice(text):
    """True when the text names the HTA body NICE (2.82)."""
    return _NICE_WORD_RE.search(body_lower(text)) is not None


def is_nice_source(i):
    """True when the item is NICE's by its source: the body's own channel, or a news-search item from a NICE query whose own
    text names the body (a query name is not content, 2.82)."""
    if "NICE" not in (i.get("source", "") or ""):
        return False
    if not (i.get("gnews") or "news.google.com" in i.get("url", "")):
        return True
    return i.get("publisher") == "NICE" or names_nice((i.get("title", "") or "") + " " + (i.get("summary", "") or ""))


def source_is_body(i, body):
    """True when the item's source names the body (NICE: is_nice_source)."""
    return is_nice_source(i) if body == "NICE" else body in (i.get("source", "") or "")


def _source_lower(i):
    """The source name in lower case, without "nice" where the item is not NICE's (2.82)."""
    src = (i.get("source", "") or "").lower()
    return src if is_nice_source(i) else _NICE_WORD_RE.sub(" ", src)


# Healthcare-relevance gate for Google-News items. Their queries match ambiguous tokens
# (country names, body acronyms like "NoMA"/"DiGA") and pull non-health AI noise — cybersecurity,
# sport, politics, marketing. Native feeds/journals/APIs are inherently health, so this is applied
# ONLY to gnews items (see relevance_gate). Broad vocab: bodies + conditions + modalities.
_HEALTH_RE = re.compile(
    r"health|medic|clinic|patient|hospital|\bcare\b|disease|diagnos|therap|treatment|\bdrug\b"
    r"|pharma|nurse|physician|\bdoctor\b|\bnhs\b|medicare|medicaid|\bfda\b|\bema\b|\bmhra\b|\bnice\b"
    r"|cadth|\bhta\b|reimburs|coverage|\bpayer\b|oncolog|cancer|tumou?r|cardio|cardiac|arrhythmia"
    r"|fibrillation|neuro|radiolog|surger|surgic|surgeon|psychiat|\bmental\b|vaccine|biotech|genom"
    r"|sepsis|\bstroke\b|screening|imaging|diabet|retina|ophthalm|dermat|implant|\bdevice\b|biomarker|digital therapeutic"
    r"|digital health|\bsamd\b|amblyopia|hiqa|iqwig|conitec"
    # clinical / specialty terms so AI-in-health preprints in the Research layer aren't lost
    r"|colonoscop|endoscop|patholog|echocardi|biopsy|histopath|mammograph|\behr\b|\bicu\b|lesion"
    r"|dementia|depress|psycholog|wearable|epidemiolog|prognos|comorbid|readmission")


# 2.70: "diagnose failures / bugs / errors" is software troubleshooting, not a health signal
_SOFTWARE_DIAG_RE = re.compile(r"\bdiagnos\w*\s+(?:the\s+)?(?:failures?|bugs?|errors?|issues?|problems?|crash\w*"
                               r"|outages?|incidents?|faults?)\b")


def _health_relevant(title, summary=""):
    text = body_lower(title + " " + (summary or "")).replace("-", " ")
    text = _SOFTWARE_DIAG_RE.sub(" ", text)
    return _HEALTH_RE.search(text) is not None or has_clinical_term(text)


# Category-1 health-SPECIFICITY gate (title-level, clearly-biomedical terms; deliberately excludes bare
# "diagnostic", which is ML jargon in "diagnostic stress test"). arXiv is general CS/AI, so a research
# item must be MATERIALLY about healthcare/biomedicine — a biomedical term in its TITLE — not merely
# mention health in a multi-domain benchmark or motivation. Drops generic LLM/agent/video/reasoning
# benchmarks (theory-of-mind games, science-domain video generation, LLM robustness) while keeping
# medical foundation models, clinical NLP, biomedical RAG, medical vision-language models, etc.
_BIOMED_TITLE_RE = re.compile(
    r"\bmedic(al|ine)?\b|\bclinic(al)?\b|\bpatient|healthcare|health care|biomed|\bdisease"
    r"|oncolog|cancer|tumou?r|cardio|cardiac|radiolog|retina|ophthalm|patholog|dermat|dental"
    r"|surg|\bicu\b|hospital|\bdrug\b|pharma|genom|\bprotein\b|therapeut|\bwearable\b|nurs"
    r"|physician|\behr\b|electronic health|screening|psychiat|mental health|sepsis|stroke|diabet"
    r"|body.focused repetitive|repetitive behavio|multimorbidit|health informatics|epidemi"
    # clinical procedures / imaging / specialties (clearly biomedical, absent from generic AI benchmarks)
    r"|colonoscop|endoscop|mammograph|biopsy|echocardi|\bmri\b|ultrasound|\bx.ray\b|lesion|dementia"
    r"|arrhythmia|fibrillation|comorbid|prognos|readmission|vaccine|immuno|antibod|\btriage\b"
    r"|rehabilit|prosthes|implant|\bicd\b|neuroimag|histopath|cytolog|glucose|\bcgm\b", re.I)


# ---- Source roles ---------------------------------------------------------------------------------------------
# A few rules depend on what KIND of source an item comes from:
#   ai_native  inherently AI (keyword-filtering would wrongly drop real AI items whose title has no AI keyword)
#   lab_blog   a frontier-lab blog, monitored only as an upstream health-AI capability signal (health-gated)
#   ai_vendor  general-AI vendor / AI newsletter: the 'AI-vendor / horizon' subclass (A-16), listed but never
#              market access and never featured; a trade-press article ABOUT a vendor is ordinary news
#   heor_body  an inherently-HEOR body or journal (always kept in the HEOR stream)
# The source-level assignment comes from the optional private extension (SOURCE_ROLES). Without it, a generic
# fallback reads the item's own link domain or publisher name (never a news-search redirect).
#   ai_scoped_search  an AI-scoped literature search whose results still need an AI or digital-health signal
#              (ai_or_digital) in title, summary or MeSH / keywords, even where the source is also AI-native (2.73)
SOURCE_ROLE_NAMES = ("ai_native", "lab_blog", "ai_vendor", "heor_body", "ai_scoped_search")
_SOURCE_ROLES = {}
_ROLE_DOMAINS = {"ai_native": ("arxiv.org", "ai.nejm.org"),
                 "lab_blog": ("openai.com", "deepmind.google", "deepmind.com"),
                 "ai_vendor": ("openai.com", "deepmind.google", "deepmind.com"),
                 "heor_body": ("ispor.org", "inahta.org", "ohdsi.org")}
_ROLE_PUBLISHERS = {"ai_native": ("arXiv", "NEJM AI"),
                    "heor_body": ("Value in Health", "ISPOR", "INAHTA", "OHDSI")}


def set_source_roles(roles):
    """Install the source-level roles from the optional private extension ({role: iterable of sources})."""
    _SOURCE_ROLES.clear()
    for r in SOURCE_ROLE_NAMES:
        if roles and r in roles:
            _SOURCE_ROLES[r] = frozenset(roles[r])


def has_role(i, role):
    if role in _SOURCE_ROLES:
        return (i.get("source", "") or "") in _SOURCE_ROLES[role]
    url = i.get("url", "") or ""
    if i.get("gnews") or "news.google.com" in url:
        return False
    from urllib.parse import urlparse
    host = urlparse(url).netloc.lower()
    if any(host == d or host.endswith("." + d) for d in _ROLE_DOMAINS.get(role, ())):
        return True
    pubs = _ROLE_PUBLISHERS.get(role, ())
    names = {publisher_name(i), (i.get("journal") or "").split(":")[0].strip()}
    return any(n and n.lower() == p.lower() for n in names for p in pubs)


AI_VENDOR_SUBCLASS = "AI-vendor / horizon"


def is_ai_vendor(i):
    """True for an item from a general-AI-vendor / AI-newsletter source (the 'AI-vendor / horizon' subclass)."""
    return has_role(i, "ai_vendor")


def _ai_native(i):
    # NB: the 'research' layer is NOT exempt here — it is health-gated in relevance_gate
    # (health-only research: keep AI-in-health work, drop general-AI capability news).
    s = i.get("source", "")
    return (has_role(i, "ai_native")
            or s.startswith("FDA — AI device")            # openFDA authorisations
            or bool(i.get("native_payer")))               # G4: official payer items (AI sections selected at source)


# Market-research press-release padding ("… Market Size to Worth USD X Billion by 2035", CAGR
# forecasts). Nominally health, but not evidence — dropped globally.
_PR_JUNK_RE = re.compile(r"market size|\bcagr\b|forecast period|market research report"
                         r"|market.{0,25}(worth|to reach|valued at) (usd|\$|us\$)")
# Administrative notices — corrections, retractions, errata, author replies. Not evidence; dropped
# entirely so they never count in Clinical / HEOR / Regulatory (distinct from opinion, which stays
# and is filterable as Commentary). Matched at title position to avoid catching real studies.
_ADMIN_RE = re.compile(r"\bauthor correction\b|\bcorrection to\b|\bcorrection:|\bretraction\b"
                       r"|\berratum\b|\bcorrigend|expression of concern|\breply to\b")
# Filename-like / non-article titles (audit E10): ingestion artefacts such as INAHTA's
# 'ListS_SFOPH-...' download entries — a raw filename, not a human-readable publication title.
_FILENAME_TITLE_RE = re.compile(r"^\s*lists?_|^\s*download\b|^\s*file[_\s]"
                                r"|\.(pdf|docx?|xlsx?|pptx?|zip|csv)\s*$", re.I)
# Pure education/training programmes (category QA decision 4): dropped from the feed unless they
# carry a material commercial signal (funding/partnership/M&A) — Industry is not an education bucket.
_EDUCATION_RE = re.compile(r"executive (programme|program)|training (programme|program|course)|\bcurriculum\b"
                           r"|\bcertification\b|\bbootcamp\b|masterclass|short course|\bmooc\b"
                           r"|fellowship programme|batch \d+ of|\bcohort\b (programme|intake)|enrol(l|ment)"
                           r"|leadership (?:course|programme|program|training)")   # 2.72
# Commercial-primary signal: when this is the substantive event, an item stays in Industry even if it
# also mentions regulation (a company story about a regulatory development is still commercial).
_COMMERCIAL_PRIMARY_RE = re.compile(
    r"\braises?\b (\$|€|£|us\$|[\d]|funding|capital|series|seed|round|venture)|funding round|series [a-e]\b"
    r"|\bipo\b|acqui|\bmerger\b|buyout|takeover|\bpartnership\b|\bpartners\b|collaborat|joins? forces|\bdeal\b")
# Out-of-scope: veterinary / agriculture / plant-science papers slip in via broad PubMed AI queries
# ("machine learning … crop yield", "abiotic stress in plants", "milk yield in dairy cows"). Not
# human-health evidence — dropped globally, including for otherwise AI-native journal sources.
_OUT_OF_SCOPE_RE = re.compile(
    r"rhizosphere|abiotic stress|biotic stress|photosynth|agronom|agricultur|\bcrops?\b|crop yield"
    r"|dairy (cow|cattle)|milk yield|\bcattle\b|\bpoultry\b|\blivestock\b|veterinar|\bbovine\b"
    r"|molecular farming"                                                   # 2.72: plant-based biomanufacturing
    r"|\bcanine\b|\bfeline\b|\bporcine\b|\bequine\b|transcription factor"
    # insect farming / aquaculture / animal feed, and non-health domains (sport) that slip broad queries
    r"|black soldier fly|\blarvae\b|crude protein|aquaculture|fishmeal|insect (protein|meal|farming|rearing)"
    r"|\bgolf\b|\bpga\b|premier league|\bnba\b|\bnfl\b"
    # materials science / energy / environmental engineering — non-health science that trips broad
    # AI×HEOR queries on generic words (e.g. 'resource utilization', 'machine learning'). Now that
    # PubMed abstracts flow into the gate, these backstop terms catch the paper on its content.
    r"|sodium.ion|lithium.ion|\bcathode\b|\banode\b|polyanion|supercapacitor|perovskite|photovoltaic"
    # 2.70: formulation / materials design of sunscreens (cosmetic materials science, not health AI)
    r"|\bsunscreens?\b.{0,80}\b(?:formulation|engineering|materials?)\b"
    r"|\b(?:formulation|engineering|materials?) of\b.{0,40}\bsunscreens?\b"
    r"|electrocatal|battery (cathode|anode|electrolyte|cell|material|storage|technolog)"
    r"|high.entropy (alloy|engineering|material|oxide)"
    r"|river sediment|dredg(e|ed|ing)|wastewater|sewage sludge|\beffluent\b|geopolymer"
    # synthetic / PROCESS chemistry (drug manufacturing, not clinical/health AI) — targeted so drug
    # DISCOVERY AI ("drug response", "drug discovery") is NOT caught.
    r"|suzuki coupling|cross.coupling|buchwald|drug intermediate|synthetic (route|intermediate)"
    r"|industrial synthesis|reaction (yield|optimi[sz]|condition)")
# Pharmaceutical drug authorisations are out of scope: this monitor tracks AI/software/devices, not
# small-molecule or biologic drug approvals. These slip in via broad news queries when the only "AI"
# token is a vendor/publisher name (e.g. "MedPal AI Highlights MHRA Approval of ... GLP-1 pill").
# Anchored on an approval verb within ~60 chars of a drug token (either order) so a drug-DISCOVERY
# AI paper that merely mentions a molecule is NOT caught.
_DRUG_APPROVAL_RE = re.compile(
    r"(approv|authoris|authoriz|clear(ed|ance)|licen[sc]|green.?light).{0,60}"
    r"\b(glp-?1|weight[- ]loss (pill|drug)|oral (glp|weight|pill)|\bpill\b|tablet|capsule|"
    r"semaglutide|orforglipron|tirzepatide|retatrutide|lecanemab|donanemab)\b"
    r"|\b(glp-?1|weight[- ]loss (pill|drug)|semaglutide|orforglipron|tirzepatide|retatrutide|"
    r"lecanemab|donanemab)\b.{0,60}(approv|authoris|authoriz|clear(ed|ance)|licen[sc]|green.?light)", re.I)
# AI / software / device tokens that KEEP an item in scope even when a drug + approval co-occur (e.g.
# "FDA clears AI algorithm for insulin dosing"). Deliberately excludes bare "AI" so a vendor NAME
# alone (MedPal AI, Doctronic) cannot rescue a pure drug-approval story.
_AI_DEVICE_SCOPE_RE = re.compile(
    r"machine learning|deep learning|\balgorithm\b|software as a medical device|\bsamd\b|neural network|"
    r"large language model|\bllm\b|computer.?aided|clinical decision support|\bcad[et]\b|"
    r"ai[- ](model|device|system|tool|software|diagnostic|algorithm|platform)|medical device|"
    r"imaging ai|predictive model|diagnostic (software|algorithm)", re.I)

# A-24: safety-alert / recall SOURCES (the MHRA drug & device alert feed; any future recall feed) publish every
# medicines defect and device recall. The general AI gate let them through on incidental tokens: "Toradol
# 30 mg/mL" matched the bare 'ml' (millilitres) and ranked #2 on 2026-12-02. An item from such a source is
# admitted only with an explicit AI / software / digital-health signal (no bare 'ml', no unit-like tokens).
_SAFETY_ALERT_SRC_RE = re.compile(r"safety alert|device alert|drug.{0,5}device alert|\brecalls?\b|field safety"
                                  r"|safety notice|medicines? defect|drug-device-alerts", re.I)
_ALERT_DIGITAL_RE = re.compile(
    r"\bai\b|artificial intelligence|machine learning|deep learning|neural network|\balgorithms?\b|\bsoftware\b"
    r"|\bfirmware\b|\bapps?\b|\bdigital\b|\bsamd\b|\bllms?\b|large language model|computer.?aided|\bcad[et]?\b"
    r"|decision support|chatbot|cyber.?security|connected (device|app)|telemonitor"
    r"|remote monitor", re.I)


def is_safety_alert_source(i):
    """True when the item comes from a safety-alert / recall feed (keyed on the curated source name or the
    MHRA alerts URL path), whose output is admitted only with an AI / software / digital-health signal."""
    return bool(_SAFETY_ALERT_SRC_RE.search(i.get("source", "") or "")
                or "gov.uk/drug-device-alerts" in (i.get("url", "") or ""))


_PROCEEDINGS_RE = re.compile(r"\bproceedings of\b.{0,100}\b(?:conference|congress|symposium|meeting|summit)\b"
                             r"|\babstracts? (?:book|from|of) the\b.{0,100}\b(?:conference|congress|meeting)\b", re.I)
# 2.72: a title that is ONLY a generic conference-supplement header ("Abstract Supplement: Biomarkers.") names no study;
# the whole title must match, so a study that merely mentions a supplement is unaffected
_SUPPLEMENT_HEADER_RE = re.compile(
    r"^\s*(?:abstracts?|posters?|meeting|conference|congress)\s+supplement\s*(?:[:\-–—]\s*[A-Za-z][A-Za-z ,&/'-]{0,60})?\.?\s*$"
    r"|^\s*supplement\s*[:\-–—]\s*(?:abstracts?|posters?)\b[A-Za-z ,&/'-]{0,60}\.?\s*$", re.I)


def relevance_gate(items):
    """Global relevance gate. Inherently-AI sources (frontier AI + AI-native health sources) pass
    as-is. Everything else must be AI-relevant; Google-News-backed items must ALSO be health-relevant
    (their loose queries pull non-health AI noise — cybersecurity, sport, marketing, politics); and
    market-research PR padding is dropped everywhere. Deterministic; the one place relevance lives."""
    out = []
    for i in items:
        if _ADMIN_RE.search(i.get("title", "").lower()):
            continue   # correction / retraction / erratum / reply — administrative notice, not evidence
        if _FILENAME_TITLE_RE.search(i.get("title", "")):
            continue   # filename-like / non-article title (e.g. 'ListS_SFOPH-…') — ingestion artefact
        if _PROCEEDINGS_RE.search(i.get("title", "")) or _SUPPLEMENT_HEADER_RE.search(i.get("title", "")):
            continue   # 2.70: a conference's proceedings / abstract collection, not a study (2.72: or its bare header)
        if _EDUCATION_RE.search(i.get("title", "").lower()) and not _COMMERCIAL_PRIMARY_RE.search(
                (i.get("title", "") + " " + i.get("summary", "")).lower()):
            continue   # pure education/training programme, no commercial signal — not evidence (decision 4)
        if _OUT_OF_SCOPE_RE.search((i.get("title", "") + " " + i.get("summary", "")).lower()):
            continue   # veterinary / agriculture / plant-science — not human-health evidence
        _blob = i.get("title", "") + " " + i.get("summary", "")
        if _DRUG_APPROVAL_RE.search(_blob) and not _AI_DEVICE_SCOPE_RE.search(_blob):
            continue   # pharmaceutical drug authorisation (e.g. GLP-1 pill) — tracks AI, not drugs
        if is_safety_alert_source(i) and not _ALERT_DIGITAL_RE.search(_blob.replace("-", " ")):
            continue   # A-24: a medicines defect / device recall with no AI / software / digital signal
        t, s = i.get("title", ""), i.get("summary", "")
        # Broad cross-journal PubMed standing queries scope AI but NOT health, so they pull non-health science (materials
        # chemistry, e-waste, environmental engineering) that merely uses ML. Now that abstracts flow,
        # require health-relevance for these. Targeted at the "PubMed —" standing queries only, so
        # health-JOURNAL feeds (NEJM AI, JAMA, Cochrane, Value in Health…) are unaffected.
        # (Fixes the 'gold recovery from electronic waste' leak without touching journal items.)
        if i.get("source", "").startswith("PubMed") and not _health_relevant(t, s):
            continue
        if i.get("layer") == "research":
            # Health-only research: inherently AI (frontier newsletters + arXiv), but keep only
            # AI-in-health work; drop general-AI capability news.
            if "arxiv" in (i.get("url", "") + i.get("source", "")).lower():
                # arXiv is general CS/AI — require MATERIAL biomedicine (a biomedical term in the
                # TITLE), not a passing health mention in a multi-domain benchmark or motivation.
                # (Drops generic LLM/agent/video/reasoning benchmarks; keeps medical-AI research.)
                if _BIOMED_TITLE_RE.search(i.get("title", "")):
                    out.append(i)
                continue
            if _health_relevant(t, s):   # medRxiv / biomedical journals are inherently health
                out.append(i)
            continue
        if has_role(i, "ai_scoped_search") and not ai_or_digital(t, s, list(i.get("mesh") or [])
                                                                  + list(i.get("keywords") or [])):
            continue   # 2.73: an AI-scoped literature search still needs the signal (no AI-native pass)
        if _ai_native(i):
            out.append(i)
            continue
        # A safety-alert source has already passed its own, explicit signal test above (which includes plain
        # software / app alerts); every other source must pass the AI-or-digital vocabulary (2.73: the same one
        # for journals, literature searches and news).
        # 2.70: a trial sponsor's name ("... Artificial Intelligence Group") is not an AI signal
        _s_ai = s.replace(i["sponsor"], " ") if i.get("sponsor") else s
        if not is_safety_alert_source(i) and not ai_or_digital(
                t, _s_ai, list(i.get("mesh") or []) + list(i.get("keywords") or [])):
            continue
        # Google-News items — whether configured as gnews or as plain Google-News RSS URLs.
        broad = i.get("gnews") or "news.google.com" in i.get("url", "")
        if broad and not _health_relevant(t, s):
            continue   # AI item that isn't clearly about healthcare
        if has_role(i, "lab_blog") and not _health_relevant(t, s):
            continue   # frontier-lab blog with no biomedical bearing (e.g. a consumer product post)
        if _PR_JUNK_RE.search((t + " " + s).lower()):
            continue   # market-research / press-release padding, not evidence
        out.append(i)
    return out


# Reimbursement precision: an item routed to 'access' (Reimbursement & coverage) by its source
# stays there only with a genuine payment/coverage/HTA signal or a payer/HTA-body mention;
# otherwise it's a licensing/governance/company item and is reclassified so the payment stream
# stays clean. (Payer/HTA bodies count; regulators like FDA/EMA/MHRA/Health Canada do not.)
_COVERAGE_RE = re.compile(
    r"reimburs|coverage|\bcovered\b|\bcoding\b|\bcpt\b|\bhcpcs\b|\bntap\b|payment|\bpayer\b|formulary"
    r"|\bdiga\b|health technology assessment|\bhta\b|cost.?effective|budget impact|value assessment"
    r"|\bncd\b|\blcd\b|appraisal|early value assessment|not covered|medicare|medicaid|\bcms\b|\bnice\b"
    r"|cadth|\bg-ba\b|iqwig|\bhiqa\b|\bncpe\b|\bkce\b|conitec|\baifa\b|zorginstituut|\btlv\b|reimbursed")


# Private-insurer AI adoption ("GNP Seguros leverages Palantir…") trips the bare word "coverage"
# but is not a payer coverage decision — route it out unless a public-payer/coding signal is present.
_INSURER_RE = re.compile(r"\bseguros\b|\binsurer\b|insurance (market|compan|firm|giant|group)|underwrit")
_STRONG_PAYER_RE = re.compile(r"\bcms\b|medicare|medicaid|\bnice\b|cadth|\bhiqa\b|reimburs|\bcpt\b"
                              r"|\bhcpcs\b|\bntap\b|formulary|\bhta\b|\bcoding\b|budget impact|cost.?effective")
_INDUSTRY_SIGNAL_RE = re.compile(r"partner|launch|\braise[sd]?\b|\bround\b|acqui|merger|revenue|deploy"
                                 r"|rollout|roll out|commercial|\bdeal\b|collaborat|\bpact\b|series [a-e]\b"
                                 # commercial IP-license / investment deals are company news, NOT a regulatory
                                 # licence: a "term sheet", a tech-licensing agreement, an exclusive/worldwide
                                 # license to a technology, or an equity stake → industry (Telo Genomics case).
                                 r"|term sheet|licensing (agreement|deal)|exclusive .{0,25}licen[sc]e"
                                 r"|worldwide licen[sc]e|equity (stake|investment)")


# A-10 family 1: a regulator AUTHORISATION event (FDA clearance / 510(k) / De Novo / approval / breakthrough
# designation) is regulatory, never market access — even when the headline also mentions payment hopes
# ("…; Medicare payment expected", "eyes reimbursement"). It stays access only when the headline carries an
# actual payment/coverage DECISION (NTAP granted, coverage determination, CPT code, "approved for Medicare…"),
# in which case "FDA-cleared" is just an adjective on the device (the Bayesian-NTAP case).
_CLEARANCE_EVENT_RE = re.compile(
    r"\b(fda|health canada|mhra|tga|pmda|nmpa|cdsco)\b.{0,60}?\b(clearance|clears?|cleared|510\(k\)|de novo"
    r"|approval|approves|approved|authori[sz]ation|authori[sz]es|authori[sz]ed|breakthrough device)"
    r"|\b(clearance|510\(k\)|de novo|authori[sz]ation|approval)\b.{0,40}?\bfrom (the )?(fda|health canada|mhra|tga)\b")
_ACCESS_DECISION_RE = re.compile(
    r"\bntap\b|new technology add.?on|add.?on payment|coverage (decision|determination|polic)|\bncd\b|\blcd\b"
    r"|\bcpt\b|\bhcpcs\b|\bdrg\b|\bapc\b|fee schedule|formulary|will (cover|reimburse|pay)|prior authori"
    r"|(approved|granted|recommended|listed) for (medicare|medicaid|reimbursement|coverage|payment|nhs)"
    r"|reimbursement (approv|decision|granted|code|rate|status)|payment (rate|determination|model)"
    r"|\bdiga\b|early value assessment|\bnice (recommend|guidance)")


def _clearance_not_access(text):
    """True when the text's substantive event is a regulator authorisation with no payment decision."""
    return bool(_CLEARANCE_EVENT_RE.search(text)) and not _ACCESS_DECISION_RE.search(text)


def refine_access_layer(items):
    """Keep only genuine reimbursement/coverage items in the 'access' stream; reclassify the rest.
    Company news → industry, everything else (licences, governance) → regulation. Layer-only move,
    so the stage counts still partition the total."""
    for i in items:
        if i.get("layer") != "access":
            continue
        text = body_lower(i.get("title", "") + " " + i.get("summary", "")).replace("-", " ")
        if _clearance_not_access(text):
            i["layer"] = "regulation"        # an authorisation event, not a coverage decision (A-10)
            continue
        if _INSURER_RE.search(text) and not _STRONG_PAYER_RE.search(text):
            i["layer"] = "industry"          # private-insurer AI adoption, not a coverage decision
        elif _PAY_RE.search(text) or _MARKET_ACCESS_RE.search(text):
            continue                         # payment/coverage decision OR market-access mechanism — stays
        elif _HTA_VALUE_RE.search(text):
            i["layer"] = "heor"              # value / HTA assessment → HEOR
        elif _INDUSTRY_SIGNAL_RE.search(text):
            i["layer"] = "industry"
        else:
            # Cascade P1 (decision D5, 2026-12-02): regulation only with a regulatory signal in the title +
            # summary or, for a NATIVE feed, in the source name (a Google-News query name is query, not
            # content). Otherwise straight to industry: the old regulation default was undone one refiner later
            # by refine_regulation_layer (access → regulation → industry, 126 double hops in the log).
            native = not (i.get("gnews") or "news.google.com" in i.get("url", ""))
            src = _source_lower(i).replace("-", " ")
            # 2.75: an HTA or dual-role body's NAME is not a regulatory signal here (title, summary or feed name);
            # an item whose only signal is that name is the body's news: HEOR & HTA, or Market access when its title
            # names payment, reimbursement or coverage; news / commentary, no decision type (body_news_only)
            reg = _REG_SIGNAL_FALLBACK_RE.search(text) or (native and _REG_SIGNAL_FALLBACK_RE.search(src))
            if reg:
                i["layer"] = "regulation"
            elif _HTA_BODY_NAME_RE.search(text) or (native and _HTA_BODY_NAME_RE.search(src)):
                i["layer"] = "access" if _BODY_NEWS_PAY_RE.search((i.get("title", "") or "").lower()) else "heor"
                i["body_news_only"] = i["layer"]   # kept to the end of the chain (refine_body_news_domain)
            else:
                i["layer"] = "industry"
    return items


# HEOR precision: the 'heor' stream is source-assigned, but broad AI-systematic-review queries land
# methods/clinical papers here (forensic, reporting-quality, oncology) with no economic content.
# Keep genuine value/economic/HTA/RWE evidence; reclassify the rest to 'clinical'. Inherently-HEOR
# bodies/journals are always kept.
# Tightened (category QA): HEOR requires an EXPLICIT economic / value-assessment signal. Bare
# workflow/efficiency/productivity/operational are NOT HEOR triggers (they produced false positives);
# an item needs cost/economics/QALY/HTA/reimbursement/value-assessment/RWE to stay in the value stream.
_HEOR_RE = re.compile(r"\bcosts?\b|cost.?effectiv|cost.?util|cost.?benefit|cost.?minimi|econom"
                      r"|budget impact|budget.impact|\bqaly\b|\bdaly\b|willingness.to.pay"
                      r"|value (assessment|framework|dossier|for money|based)|value.based (care|payment|pricing)"
                      r"|\bhta\b|health technology assessment|reimburs|coverage (decision|determination|polic|recommend)"
                      r"|\bpayer\b|pharmacoeconom|\bpric(e|ing)\b|affordab|disinvest|\bappraisal\b"
                      r"|decision.analytic|resource (use|utili[sz]ation|cost|consumption)"
                      r"|real.world (evidence|cost|data|outcome)|\brwe\b|joint clinical assessment|market access"
                      r"|ai.?augmented evidence"   # B2: value/evidence-competency HEOR content lacking a cost keyword
                      r"|quantitative medicine")   # model-informed drug-development / decision-science value discipline


def refine_heor_layer(items):
    """Keep value/economic/HTA/RWE evidence in the HEOR stream; reclassify broad AI systematic
    reviews and methods papers with no economic signal (from query-based sources) to 'clinical'."""
    for i in items:
        if i.get("layer") != "heor":
            continue
        text = (i.get("title", "") + " " + i.get("summary", "")).lower().replace("-", " ")
        # corrections / retractions belong with the literature, not the value stream
        if _EV_COMMENT.search(text):
            i["layer"] = "clinical"
            continue
        # newsletters / digests / bulletins are organisation updates, not HTA evidence
        if re.search(r"\bdigest\b|weekly roundup|newsletter|bulletin", text):
            i["layer"] = "industry"
            continue
        if not has_role(i, "heor_body") and not _HEOR_RE.search(text):
            i["layer"] = "clinical"
    return items


# A clinical-stage study whose PRIMARY contribution is an economic evaluation belongs in HEOR, not
# clinical evidence (category-2 boundary). Stronger than _HEOR_RE — an explicit economic-evaluation
# signal, not a passing 'cost' mention.
_ECON_EVAL_RE = re.compile(r"cost.?effective|cost.?util|cost.?benefit|cost.?minimi|budget impact|budget.impact"
                           r"|economic impact"                       # 2.72: "clinical and economic impact of ..."
                           r"|\bqaly\b|\bdaly\b|economic evaluation|economic model|willingness.to.pay"
                           r"|value for money|incremental cost|\bicer\b|health.economic")


def refine_clinical_to_heor(items):
    """A clinical-stage study whose primary contribution is an economic evaluation (cost-effectiveness,
    budget impact, QALY, economic model) belongs in HEOR (category-2 boundary: economics ≠ clinical evidence)."""
    for i in items:
        if i.get("layer") != "clinical":
            continue
        text = (i.get("title", "") + " " + i.get("summary", "")).lower().replace("-", " ")
        if _ECON_EVAL_RE.search(text):
            i["layer"] = "heor"
    return items


# Postmarketing safety surveillance / pharmacovigilance (e.g. FDA Sentinel) is a regulatory SAFETY
# activity, not value assessment — its use of AI doesn't make it HEOR (category-4 boundary).
_SAFETY_SURVEILLANCE_RE = re.compile(r"postmarket\w*|pharmacovigilance|safety surveillance"
                                     r"|adverse event (surveillance|reporting|monitoring)|algorithmovigilance"
                                     r"|active surveillance (system|program)")


def refine_safety_surveillance_to_regulation(items):
    """Route postmarketing-safety / pharmacovigilance items out of HEOR (or clinical) to Regulation —
    they concern safety oversight of AI, not assessment of its economic/value contribution."""
    for i in items:
        if i.get("layer") not in ("heor", "clinical"):
            continue
        text = (i.get("title", "") + " " + i.get("summary", "")).lower().replace("-", " ")
        if _SAFETY_SURVEILLANCE_RE.search(text):
            i["layer"] = "regulation"
    return items


def refine_research_layer(items):
    """Research is preprint/journal research only. Frontier-AI newsletters and company blogs that
    passed the health gate — product launches ('Launching Health in ChatGPT'), training programmes,
    capability posts — are not research contributions; route them to industry (market/product news).
    Keyed off source type so it's robust: arXiv/medRxiv/journals stay, newsletters/blogs move."""
    for i in items:
        if i.get("layer") == "research" and source_type(i) not in ("Preprint / research", "Journal / evidence"):
            i["layer"] = "industry"
    return items


# Method vs clinical: a pure AI method / model-development paper (foundation model, self-supervised
# pretraining, new architecture) that reports NO patient or clinical validation is a research
# contribution, not clinical evidence. Move those from clinical → research; anything mentioning a
# patient / trial / cohort / real-world / clinical-outcome signal stays in clinical.
_METHOD_DEV_RE = re.compile(r"foundation model|self.supervised|pre.?train(ing|ed)?|\bpretrain"
                            r"|model architecture|representation learning"
                            # methodological AI contributions (capability, not clinical evaluation) →
                            # Category 1 — provided there's no patient/clinical-validation signal below
                            r"|reporting (guideline|standard|checklist)|guideline for reporting|\bchecklist\b"
                            r"|software (package|toolkit|library)|\br package\b|python (package|library|toolkit)"
                            r"|open.source (tool|package|framework|library)|retrieval.augmented|\brag\b"
                            r"|benchmark(ing)? (method|framework|dataset|suite)|stress.test|red.team(ing)?"
                            r"|jailbreak|adversarial (attack|robustness|example)|fabricated (disease|condition)"
                            # B3: agent / citation-reliability methods papers are research, not clinical
                            # (NOT bare "large language model" — that over-caught a clinical LLM-assisted study)
                            r"|\bcoding agent\b|citation (reliab|accuracy|integrity)")
_CLINICAL_VALID_RE = re.compile(
    r"\bpatient|\btrial\b|\bcohort\b|real.world|diagnostic accuracy|\bprospective|randomi[sz]ed"
    r"|\bscreening\b|\bhospital|point.of.care|deployed|clinical (outcome|validation|trial|dialogue"
    r"|practice|setting|care|workflow)")


def refine_method_papers(items):
    """Pure AI method/model-development papers (no patient/clinical validation) belong in research,
    not clinical evidence. Deterministic, title-keyed; validated studies stay clinical."""
    for i in items:
        if i.get("layer") != "clinical":
            continue
        if source_type(i) not in ("Preprint / research", "Journal / evidence"):
            continue
        ti = i.get("title", "").lower().replace("-", " ")
        # 'hospital data/information/IT' is a data-engineering context, not a clinical SETTING — strip it
        # before the clinical-validation test so an infra/methods paper ('coding agent … hospital data
        # warehouse') is not held in clinical by the bare 'hospital' token.
        ti_clin = _INFRA_HOSPITAL_RE.sub(" ", ti)
        if _METHOD_DEV_RE.search(ti) and not _CLINICAL_VALID_RE.search(ti_clin):
            i["layer"] = "research"
        elif (_LLM_TOKEN_RE.search(ti) and _LLM_META_TASK_RE.search(ti)
              and not _CLINICAL_VALID_RE.search(ti_clin)):
            i["layer"] = "research"          # LLM evaluated on a non-clinical / meta task (A-10 family 3)
    return items


# A-10 family 3: an LLM / chatbot evaluated on a NON-CLINICAL, meta task (exam questions, citing references,
# hallucinated citations, medical writing, coding) is a capability / methods paper → research. The literal
# "coding agent" / "citation reliab…" in _METHOD_DEV_RE only caught the two original items; plural and
# paraphrased forms ("coding agents", "hallucinated references", "USMLE-style questions") stayed clinical.
# An LLM evaluated ON a clinical task, or with a patient/trial signal, stays clinical (guarded above).
_LLM_TOKEN_RE = re.compile(r"large language models?|\bllms?\b|\bgpt.?\d|chatgpt|chatbots?|generative ai"
                           r"|\bgemini\b|\bclaude\b|language models?")
_LLM_META_TASK_RE = re.compile(r"usmle|board.?(exam|certification|style)|licens\w+ exam|exam(ination)? questions"
                               r"|\breferences\b|reference (accuracy|list|fabricat)|\bciting\b|\bcitations?\b"
                               r"|hallucinat\w* (reference|citation)|medical writing|scientific writing"
                               r"|coding agents?|code generation|programming")


# 'hospital data / information system / IT' — a data-engineering context, distinct from a clinical
# hospital setting; used to keep the bare 'hospital' clinical-validation token from firing on infra papers.
_INFRA_HOSPITAL_RE = re.compile(r"hospital (data|information|it\b|record)\w*")


# The regulatory stream should reflect regulatory ACTIONS, not merely originate near regulation.
# Keep items from a regulator, or carrying a regulatory / authorisation / governance / safety signal;
# route generic policy, marketing and adoption news to industry.
_REG_SIGNAL_CORE = (
    r"\bfda\b|\bmhra\b|\bema\b|\btga\b|\bpmda\b|health canada|regulat|guidance|consultation|clearance|cleared"
    r"|authoris|authoriz|\bapproval\b|\bapproved\b|classification|510\(k\)|de novo|\bce mark\b|\bmdr\b|licen[sc]e"
    r"|\bai act\b|\bnist\b|governance|framework|\bstandard|\blaw\b|legislation|compliance|premarket"
    r"|medical device|notified body|marketing author|post.?market|\bhta\b"
    r"|\bsafe\b|safety|oversight|ethic|human (judgement|judgment|oversight)|responsible ai|assurance|trustworth"
    # POLICY-instrument language is itself a regulatory signal — so a body's position/guidance/engagement on AI
    # (e.g. "NICE Listens", CDA-AMC methods guidance, a discussion paper) is staged regulatory/HTA, not demoted
    r"|position statement|discussion paper|real.?world (evidence|data)|methods guid|reporting (guid|standard)"
    r"|request for (feedback|comment)|public (engagement|consultation)|\blistens\b|call for evidence")
# HTA / dual-role BODY names: a regulatory signal for the regulatory stream (refine_regulation_layer keeps such a
# body's position or engagement on AI), but not for the access fallback (2.75: an HTA body's general news is not a
# regulatory item just because the body is named)
_HTA_BODY_NAMES = r"\bnice\b|\bcadth\b|cda.?amc|\bg.?ba\b|\biqwig\b|\bpbac\b|\bmsac\b|zorginstituut|haute autorit"
_REG_SIGNAL_RE = re.compile(_REG_SIGNAL_CORE + "|" + _HTA_BODY_NAMES)
_REG_SIGNAL_FALLBACK_RE = re.compile(_REG_SIGNAL_CORE)
_HTA_BODY_NAME_RE = re.compile(_HTA_BODY_NAMES)
_BODY_NEWS_PAY_RE = re.compile(r"reimburs|coverage|payment|funding|\bfunded\b|\btariff")


def refine_regulation_layer(items):
    """Keep genuine regulatory actions/guidance in the regulatory stream; route generic policy,
    marketing and adoption news (that merely comes from a regulation query) to industry.
    A named regulator's OWN feed is always kept; a Google-News item whose source *name* merely
    carries a regulator token (e.g. an ANVISA/COFEPRIS/CDSCO query pulling a research-centre launch)
    must still show a regulatory signal to stay (audit E4/E5a)."""
    for i in items:
        if i.get("layer") != "regulation":
            continue
        # This filter targets regulator-NAMED Google-News queries pulling marketing/launch stories — it
        # must NOT touch native feeds (Federal Register, MHRA/EMA) or PUBLICATIONS (a PubMed paper whose
        # feed declared 'regulation' is a journal article, and must never be demoted to 'industry').
        if not (i.get("gnews") or "news.google.com" in i.get("url", "")):
            continue
        text = body_lower(i.get("title", "") + " " + i.get("summary", "")).replace("-", " ")
        if not _REG_SIGNAL_RE.search(text):
            i["layer"] = "industry"   # launch / opinion / consumer story via a regulator-named query
    return items


# Out-of-scope / non-primary exclusions: items that reach an evidence/access stage but are NOT
# device-attributed primary evidence. Dropped entirely (→ '(excluded)') without disturbing their
# pre-refiner evidence-type facets. Each pattern is narrow and verified against the frozen set.
# FDA-Sentinel computable phenotypes / case definitions / claims algorithms (A-10 family 4: was only the
# literal "algorithm defined in"; "…Algorithm Validated…", "Phenotype Algorithm…", "Case Definition…" leaked
# into HEOR via Sentinel's always-HEOR source).
_SENTINEL_ALGO_RE = re.compile(r"algorithm|case definition|phenotyp|computable|(claims|code).based (definition|algorithm)", re.I)
_PR_WIRE_SRC_RE = re.compile(r"pr newswire|business ?wire|globe ?newswire|prweb|accesswire|einnews|newswire\.com"
                             # 2.84: press-release distribution sites, by the publisher's name (a news search gives it)
                             r"|\bopenpr\b|\bein presswire\b|^\s*newswire\s*$|\bprlog\b|\bpressat\b|\bissuewire\b"
                             r"|\b24-7 ?press ?release\b", re.I)
# Lightweight, non-substantive review FORMATS (A-10 family 2: was only "quick review"). Decision D4
# (2026-12-02): narrative and scoping reviews are excluded too. Systematic reviews and meta-analyses stay, even
# when the title also names a narrative synthesis or a scoping step (_SYSTEMATIC_REVIEW_RE wins). Rapid,
# umbrella and literature reviews are unchanged.
_QUICK_REVIEW_RE = re.compile(r"\b(quick|brief|mini|short)[ -]?review\b|\ba primer\b", re.I)
_NARRATIVE_SCOPING_RE = re.compile(r"\b(narrative|scoping)[ -]reviews?\b", re.I)
_SYSTEMATIC_REVIEW_RE = re.compile(r"\bsystematic reviews?\b|\bmeta[ -]?analys[ie]s\b", re.I)
# Decision E1 (2026-12-02b): an HEOR / HTA carve-out from (d). A narrative or scoping review whose TITLE carries an
# economic-evaluation / HTA / reimbursement signal is kept and classified normally. Title only (never the query or
# source name), and never for a news story ABOUT a review (Google-News redirect or industry press).
_REVIEW_HEOR_HTA_RE = re.compile(r"economic evaluations?|cost[ -]?effective|cost[ -]?utility|budget[ -]impact"
                                 r"|value for money|health technology assessment|\bhta\b|reimburs", re.I)


def _is_news_item(i):
    return bool(i.get("gnews")) or "news.google.com" in (i.get("url") or "") or i.get("stype") == "Industry press"


_PR_WIRE_HOST_RE = re.compile(r"(?:^|\.)(?:prnewswire|businesswire|globenewswire|prweb|accesswire|einpresswire"
                              r"|newswire|newsfilecorp|openpr|prlog|pressat|issuewire|24-7pressrelease)"
                              r"\.(?:com|ca|co\.uk|de|org|net)$", re.I)
# 2.84: a market-research release, read from the title: a market's size, share, outlook, forecast or growth, a CAGR, or
# an outlook or forecast over a span of years. "Market access" and a study that forecasts something are not one.
_MARKET_REPORT_RE = re.compile(
    r"\bmarket\s+(?:size|share|outlook|forecast|research|report|analysis|trends?|growth|insights?|landscape|competitive)\b"
    r"|\bmarket\b(?!\s+access)[^.:;|]{0,40}\b(?:outlook|forecast)\b|\bcagr\b"
    r"|\b(?:outlook|forecast)\b[^.:;|]{0,12}\b20\d\d\s*(?:to|-|\u2013|\u2014|through)\s*20\d\d\b", re.I)
# a release whose issuer is a public, academic or professional body is not a vendor release (title names the issuer)
_NONCOMMERCIAL_ISSUER_RE = re.compile(r"\buniversit|\bassociation\b|\bsociety\b|\bfoundation\b|\binstitute\b"
                                      r"|\bministry\b|\bgovernment\b|\bcouncil\b|\bnhs\b|\bacademy\b|\bcollege of\b",
                                      re.I)


def is_wire_release(i):
    """2.80: carried by a press-release wire: the feed name, the publisher (a news search names it) or the link host.
    2.84: press-release distribution sites (openPR, EIN Presswire, PRWeb, Newswire, PRLog and the like) too, and the
    publisher's own address as a news search gives it. Never the title."""
    from urllib.parse import urlparse
    names = (i.get("source", "") or "", i.get("publisher", "") or "")
    if any(_PR_WIRE_SRC_RE.search(n) for n in names):
        return True
    hosts = [urlparse(u).netloc.lower() for u in (i.get("resolved_url") or "", i.get("url") or "",
                                                  i.get("publisher_url") or "") if u]
    return any(_PR_WIRE_HOST_RE.search(h) for h in hosts)


def is_market_report(title):
    """2.84: a market-research release (market size, share, outlook or forecast; a CAGR; an outlook over 20xx to 20xx)."""
    return bool(_MARKET_REPORT_RE.search(title or ""))


def is_vendor_release(i):
    """2.80: a wire release about a company's own product (every wire release unless its title names a public,
    academic or professional issuer)."""
    return is_wire_release(i) and not _NONCOMMERCIAL_ISSUER_RE.search(i.get("title", "") or "")


# 2.80: investor content, read from the title: stocks (or shares) to buy or watch, stocks for a year, "best" or
# numbered stock lists, buy / sell ratings and stock price targets, and lists of exchange tickers. A supply ("vaccine
# stocks", "blood stocks") is not a share. A company report that only mentions its share price or its ticker stays.
_SUPPLY_STOCK_RE = re.compile(r"\b(?:vaccines?|blood|medicines?|medications?|antibiotics?|insulin|opioids?|ppe|masks?"
                              r"|kits?|suppl(?:y|ies)|cell|tissue|organ|fish|buffer|emergency)\s+stocks?\b", re.I)
_STOCK_LIST_RE = re.compile(
    r"\bstocks\s+for\s+(?:20\d\d|the\s+(?:next|coming|long)\b)"
    r"|\b(?:best|top|hot(?:test)?)\b[^.:;|?]{0,60}\bstocks\b"
    r"|^\W*(?:\d{1,3}|two|three|four|five|six|seven|eight|nine|ten)\b[^.:;|?]{0,60}\bstocks\b", re.I)
_STOCK_TIP_RE = re.compile(
    r"\b(?:stocks?|shares)\s+to\s+(?:buy|sell|watch|own|hold|consider|avoid)\b"
    r"|\bstocks?\s+(?:picks?|tips?)\b|\bstocks\s+for\s+investors?\b"
    r"|\b(?:stocks?|shares)\b.{0,60}\b(?:price targets?|(?:buy|sell|hold|strong.buy) rating|a (?:buy|sell)\b)"
    r"|\b(?:price targets?|(?:buy|sell|hold|strong.buy) rating)\b.{0,60}\b(?:stocks?|shares)\b"
    r"|\bshould you (?:buy|sell)\b.{0,60}\b(?:stocks?|shares)\b", re.I)
_TICKER_RE = re.compile(r"\((?:NYSE(?: American)?|NASDAQ|Nasdaq|ASX|TSXV?|LSE|AIM|HKEX|SEHK|KOSDAQ|KRX)\s*:\s*[A-Z0-9.]{1,8}\)")


def is_stock_tip(title):
    """2.80: investor content (a stock tip, a stock list, a buy / sell rating, two or more exchange tickers)."""
    t = title or ""
    return (bool(_STOCK_TIP_RE.search(t) or _STOCK_LIST_RE.search(_SUPPLY_STOCK_RE.sub(" ", t)))
            or len(_TICKER_RE.findall(t)) >= 2)


# 2.81: a listing of an event (a virtual event, webinar, conference, summit or workshop; "register now", "join us") is an
# invitation, not a development. Reports of what was said or decided at an event are not listings.
_EVENT_NOUN = r"(?:conference|summit|forum|congress|symposium|workshop|webinar|webcast|expo|masterclass|roundtable|town hall)"
_EVENT_LISTING_RE = re.compile(
    r"\bvirtual (?:event|conference|summit|forum|symposium|workshop|meeting)\b|\bwebinars?\b|\bregister (?:now|today|here)\b"
    r"|\bregistration (?:is )?(?:now )?open\b|\bregistrations? opens?\b|\bjoin us\b|\bsave the date\b"
    r"|^[^:]{0,70}\b" + _EVENT_NOUN + r"(?: 20\d\d)?\s*:"                         # "RAPS Workshop: <topic>"
    r"|^(?:[\w&'\u2019/-]+ ){1,8}" + _EVENT_NOUN + r"(?: 20\d\d)?\s*$"             # the title is the event's name
    r"|\b(?:announces?|announced|to host|will host|invites?)\b[^:;]{0,60}\b" + _EVENT_NOUN + r"\b", re.I)
_EVENT_REPORT_RE = re.compile(
    r"\btakeaways?\b|\brecap\b|\bhighlights?\b|\breport(?:s|ed)? (?:from|on)\b|\bsummary\b|\bproceedings\b|\bkey (?:points|lessons)\b"
    r"|\b(?:at|from|during) (?:the |its |this year's )?(?:[\w&'\u2019/-]+ ){0,6}" + _EVENT_NOUN + r"\b", re.I)


def is_event_listing(i):
    """2.81: the item's title announces or lists an event. A journal article, preprint or trial record never is one."""
    ti = i.get("title", "") or ""
    return bool(_EVENT_LISTING_RE.search(ti) and not _EVENT_REPORT_RE.search(ti)
                and record_status(i) in ("other", "conference abstract"))


def _is_out_of_scope(i):
    src = i.get("source", "")
    ti = i.get("title", "")
    # (a) FDA-Sentinel case-definition 'algorithm' — an epidemiological computable phenotype, not an AI device
    if "sentinel" in src.lower() and _SENTINEL_ALGO_RE.search(ti):
        return True
    # (b) 2.80: a vendor press release (a company's release about its own product on a press-release wire) is
    #     excluded in every domain, as Methods states; a regulator approval reported only in such a release is
    #     excluded too, not kept as an unconfirmed report. (Was: coverage / regulatory claims only, by feed name.)
    if is_vendor_release(i):
        return True
    #     2.84: a market-research release is excluded in every domain
    if is_market_report(ti):
        return True
    #     2.80: investor content (stock tips, stock lists, buy / sell ratings) is excluded in every domain
    if is_stock_tip(ti):
        return True
    #     2.81: event and webinar listings are excluded in every domain
    if is_event_listing(i):
        return True
    # (c) lightweight 'quick review' format — not a substantive evidence contribution
    if _QUICK_REVIEW_RE.search(ti):
        return True
    # (d) D4: a narrative or scoping review, unless it is (also) a systematic review or meta-analysis, or (E1) a
    #     non-news review whose title carries an HEOR / HTA signal
    if (_NARRATIVE_SCOPING_RE.search(ti) and not _SYSTEMATIC_REVIEW_RE.search(ti)
            and not (_REVIEW_HEOR_HTA_RE.search(ti) and not _is_news_item(i))):
        return True
    return False


def refine_out_of_scope_exclusions(items):
    """Drop items that reached an evidence/access stage but are not device-attributed primary evidence:
    FDA-Sentinel case-definition 'algorithms' (epidemiological phenotypes, not AI devices), coverage/
    payment claims carried only by a press-release wire (not a primary payer source, per the golden
    rule), and lightweight 'quick review' formats. Evidence-type facets are computed upstream and
    preserved on the excluded record."""
    return [i for i in items if not _is_out_of_scope(i)]


def refine_commentary_layer(items):
    """Opinion/commentary is not evidence and has no canonical home in the taxonomy (models /
    clinical evidence / regulatory events / economics / coverage / commercial). Per the taxonomy
    hierarchy, GENERAL COMMENTARY IS EXCLUDED — it is not parked in research (which would pollute
    'frontier AI models & methods') nor in industry (a commercial bucket). Uses the same canonical
    determination that types an item 'Commentary' (title/summary keywords + NLM comment/editorial types)."""
    return [i for i in items if classify_evidence(i)[0] != "Commentary"]


# Canonical routing (category QA decisions 2 & 3): the SUBSTANTIVE event decides the category, not
# the source/publisher. Industry holds commercial/company/investment/partnership only.
_REG_EVENT_RE = re.compile(
    r"regulatory sandbox|regulatory (pathway|clearance|approval|status|framework|classification)"
    r"|medical device (status|classification|licen[sc]e|regulation)|are .{0,25}medical devices"
    r"|classif\w+ as (a )?medical device|510\(k\)|de novo|\bce mark\b|marketing authoris"
    r"|premarket|notified body|issues? (draft )?guidance|weighs in"
    # HTA/regulator governance: a body setting out a plan/framework/principles for SAFE/responsible AI
    # adoption or governance is a regulatory action, not industry news (e.g. NICE's AI-adoption plan).
    r"|(plan|framework|approach|roadmap|principles|standards?|strateg\w+) (to|for|on) .{0,45}"
    r"(safe|responsible|trustworthy|ethical|scalable|assured) .{0,20}(ai|artificial intelligence)"
    r"|(safe|responsible|trustworthy|assured|scalable) (and \w+ )?(ai|artificial intelligence) adoption"
    r"|governance (framework|principles|of ai)")
_ACCESS_OVERRIDE_RE = re.compile(
    r"coverage (decision|determination|polic|recommend)|\bncd\b|\blcd\b|reimburs"
    r"|will (cover|reimburse|pay)|prior authoriz|formulary|fee schedule|\bntap\b|\bdrg\b|\bcpt\b|\bhcpcs\b"
    r"|payment (model|rate|determination|framework)|coding decision"
    r"|procure(ment)?|commission(ing|ed)|\btender\b|framework agreement|contract award|purchasing (framework|agreement)"
    r"|\bdiga\b|\bpecan\b|medtech funding mandate|adoption fund|diagnostic fund"
    # deliberately NOT generic research/innovation funding (ARPA-H/Horizon/EU4Health) — that is not
    # market access (category-5 boundary); only adoption/procurement/commissioning funding counts.
    r"|national (procurement|purchasing|commissioning)|access (programme|pathway|fund)")


def refine_research_precision(items):
    """Category 1 = frontier AI models / architectures / benchmarks / methods / capability evaluations
    (healthcare relevance direct OR adjacent). Evidence *synthesis* — reviews, systematic reviews,
    meta-analyses — is not a frontier-AI contribution; route it to clinical. Preprints and model/
    benchmark work (incl. medical foundation models) stay. Commentary is already excluded upstream."""
    for i in items:
        if i.get("layer") != "research":
            continue
        if classify_evidence(i)[0] in ("Review", "Systematic review", "Meta-analysis"):
            i["layer"] = "clinical"
    return items


# Governance / regulatory-science / methods PUBLICATIONS are scholarly work ABOUT how AI is governed,
# approved, standardised or evaluated — not clinical evidence IN patients. When such a journal/preprint
# paper carries no clinical-validation signal (no patient / trial / cohort / real-world outcome), it is
# a Category-1 knowledge contribution, so route clinical → research. This catches value/reg-science
# PubMed papers that fall through the HEOR filter into 'clinical' (a governance framework, a CE-mark/FDA
# approval-timeline analysis, a terminology-standardisation methods study), without touching genuine
# clinical studies (guarded by _CLINICAL_VALID_RE) or non-journal news (guarded by source_type).
_GOV_METHODS_RE = re.compile(
    # governance / regulatory-science / methods signals
    r"governance|regulatory science|reflection paper|risk management framework|dual.?layer"
    r"|semantic interoperab|terminology standardi|methodological study"
    r"|reporting (guideline|standard|checklist)|conformity assessment|notified body"
    r"|\bce.?mark\b|regulatory approval|market authoris|approval pathway|reframing risk"
    # viewpoint / position / benchmark / framework signals (non-empirical scholarship, not clinical
    # evidence): a benchmark/challenge is a methods contribution; an agenda/manifesto/blueprint/'case
    # for'/guardrail/'towards a … framework' is a position piece. \bchallenge\b (singular) matches a
    # named challenge/benchmark but not "current challenges" in a clinical review.
    r"|\bthe case for\b|guardrail|towards a .{0,45}framework|\bagenda\b|\bmanifesto\b|\bblueprint\b"
    r"|\bblind spot\b|\bchallenge\b|\bbenchmark|\brethinking\b|\breimagining\b|\bvision for\b"
    r"|\broadmap\b|position (paper|statement)|call to action")


# 2.76: economic content named in the TITLE is a health-economic paper, never clinical evidence (nor an AI-methods
# paper): it goes to HEOR & HTA, typed Economic evaluation or Methodology (classify_evidence).
_ECON_TITLE_RE = re.compile(r"cost.?model|cost.?effective|cost.?util|budget.?impact|resource (?:use|utili[sz]ation)")
_ECON_METHOD_RE = re.compile(r"\bmethod|\bframework\b|\bestimat|\bforecast|\bpredict")


def refine_economic_titles_to_heor(items):
    """A clinical- or research-stage item whose title names economic content goes to HEOR & HTA (2.76)."""
    for i in items:
        if i.get("layer") in ("clinical", "research") and \
                _ECON_TITLE_RE.search((i.get("title", "") or "").lower().replace("-", " ")):
            i["layer"] = "heor"
    return items


def refine_governance_methods_to_research(items):
    """Non-empirical scholarship — governance / regulatory-science / methods papers AND viewpoint /
    position / benchmark / framework papers — with no clinical-validation signal are Category-1
    contributions, not clinical evidence, so route clinical → research. Runs AFTER
    refine_research_precision so review-typed papers aren't bounced back to clinical. Guarded to
    journal/preprint sources and to items lacking any patient/trial/cohort/real-world signal, so
    genuine clinical studies (and behavioural/qualitative studies) are never moved."""
    for i in items:
        if i.get("layer") != "clinical":
            continue
        if source_type(i) not in ("Preprint / research", "Journal / evidence"):
            continue
        ti = i.get("title", "").lower().replace("-", " ")
        if _GOV_METHODS_RE.search(ti) and not _CLINICAL_VALID_RE.search(ti):
            i["layer"] = "research"
    return items


def refine_roundups_out_of_evidence(items):
    """A roundup / digest / rundown ('The Week in Health', 'Weekly OHDSI Digest', 'Recon:…') is an
    editorial compilation of many stories, not a single discrete evidence item — it must not sit in an
    evidence or regulatory stage. Route any roundup-titled item in a non-industry stage to industry
    (deterministic, keyed on _ROUNDUP_RE, which is precise). A ClinicalTrials record is never a
    roundup and is guarded out; nor (2.80) is a journal-indexed article, whatever its title ("A round-up of
    developments in real-world evidence ...: part 29" is a journal's own review column)."""
    for i in items:
        if i.get("layer") == "industry":
            continue
        if "clinicaltrials" in i.get("url", "") or (
                record_status(i) == "journal-indexed article" and "news.google.com" not in i.get("url", "")):
            continue
        if _ROUNDUP_RE.search(i.get("title", "")):
            i["layer"] = "industry"
    return items


# Commercial/news evidence types that are NOT clinical/research/HEOR evidence. A broad market-access
# news query can drop a plain news, VC-funding or policy story into an evidence stage; a News-typed item
# is not a clinical study, so route it to Industry, where the industry→regulation / industry→access
# refiners (which run next) can re-home genuine policy or coverage stories. Guarded so a real
# trial/journal/RWE item (primary-eligible, or a ClinicalTrials record) is never moved.
_NONEVIDENCE_ETYPES = {"News", "Industry news", "Industry analysis", "Funding round", "Product launch",
                       "Partnership", "Executive move", "Acquisition", "Company strategy"}


def refine_news_out_of_evidence(items):
    """Category coherence: a News/commercial-typed item must not sit in an evidence stage
    (clinical / research / heor). Move it to industry; genuine studies are left untouched."""
    for i in items:
        if i.get("layer") not in ("clinical", "research", "heor"):
            continue
        if "clinicaltrials" in i.get("url", "") or _primary_eligible(i):
            continue   # a real trial / primary-eligible study — never reclassify as news
        if classify_evidence(i)[0] in _NONEVIDENCE_ETYPES:
            i["layer"] = "industry"
    return items


def refine_industry_to_regulation(items):
    """An industry-stage story whose substantive event is a regulatory action (sandbox, device-status
    ruling, regulatory pathway) belongs in Regulation — unless the primary signal is a commercial
    event (funding / M&A / partnership), which keeps it in Industry (decision 3)."""
    for i in items:
        if i.get("layer") != "industry":
            continue
        text = (i.get("title", "") + " " + i.get("summary", "")).lower().replace("-", " ")
        if _REG_EVENT_RE.search(text) and not _COMMERCIAL_PRIMARY_RE.search(text):
            i["layer"] = "regulation"
    return items


def refine_industry_to_access(items):
    """An industry-stage story about a genuine coverage / payment / procurement / funding MECHANISM
    belongs in market access — not ordinary deployment or adoption news (decision 2)."""
    for i in items:
        if i.get("layer") != "industry":
            continue
        text = body_lower(i.get("title", "") + " " + i.get("summary", "")).replace("-", " ")
        if _ACCESS_OVERRIDE_RE.search(text) and not _clearance_not_access(text):
            i["layer"] = "access"            # never promote a clearance story into access (A-10)
    return items


# Canonical stage-refinement pipeline: the ordered sequence of deterministic refiners that turn each
# item's FEED-DECLARED layer into its final stage. Order matters (each refiner assumes the previous
# ones ran), so this is the SINGLE source of truth — the daily build and the classification-precision
# eval both call it, guaranteeing the eval grades exactly what ships. Does NOT include the relevance
# gate (which only drops non-health items) or the de-dup/collapse (which drop but never re-stage).
_CLASSIFICATION_REFINERS = (
    ("refine_out_of_scope_exclusions", "drop non-primary / out-of-scope items (Sentinel phenotypes, PR-wire coverage claims, quick reviews)"),
    ("refine_access_layer", "reimbursement precision: reclassify non-coverage access items"),
    ("refine_heor_layer", "HEOR precision: reclassify non-economic AI reviews to clinical"),
    ("refine_clinical_to_heor", "clinical economic evaluations → HEOR (category-2 boundary)"),
    ("refine_safety_surveillance_to_regulation", "postmarketing safety → Regulation (cat-4 boundary)"),
    ("refine_research_layer", "research precision: newsletters/product news → industry"),
    ("refine_method_papers", "method vs clinical: pure model-dev papers → research"),
    ("refine_regulation_layer", "regulatory precision: generic policy/marketing news → industry"),
    ("refine_commentary_layer", "general commentary is excluded (not evidence)"),
    ("refine_research_precision", "research = models/methods only; reviews → clinical"),
    ("refine_governance_methods_to_research", "governance/reg-science/methods/viewpoint/benchmark papers → research"),
    ("refine_economic_titles_to_heor", "2.76: economic content in the title (cost model, cost-effectiveness, cost-utility, budget impact, resource use) → HEOR & HTA"),
    ("refine_roundups_out_of_evidence", "roundups/digests are compilations, not discrete evidence → industry"),
    ("refine_news_out_of_evidence", "coherence: News/VC/commercial items leave evidence stages"),
    ("refine_industry_to_regulation", "canonical: regulatory-event stories → regulation"),
    ("refine_industry_to_access", "canonical: coverage/procurement/funding → access"),
    ("refine_body_news_domain", "2.75: an HTA body's news reached by its name only stays HEOR & HTA / Market access"),
)


def refine_body_news_domain(items):
    """2.75: an access-fallback item whose only signal was an HTA or dual-role body's name (body_news_only) ends in
    the domain the fallback gave it (HEOR & HTA, or Market access for a payment / coverage title), whatever a later
    refiner did; it is news / commentary with no decision type (materiality, access_facets)."""
    for i in items:
        if i.get("body_news_only") in ("heor", "access"):
            i["layer"] = i["body_news_only"]
    return items


def apply_classification_refiners(items, trace=False):
    """Run the canonical ordered stage-refinement chain (the single source of truth used by both the
    daily build and the precision eval). Mutates + returns items. When trace=True, records on each item
    a '_declared_layer' (its stage before any refiner) and a '_refine_trail' — the ordered list of
    (refiner, from_stage, to_stage) transitions — so the boundary-review queue can surface items whose
    stage was reclassified (the classifier's least-certain calls). These underscore keys are internal and
    are stripped before export/embedding."""
    if trace:
        for it in items:
            it.setdefault("_declared_layer", it.get("layer"))
    for fn_name, _ in _CLASSIFICATION_REFINERS:
        before = {id(it): it.get("layer") for it in items} if trace else None
        items = globals()[fn_name](items)
        if trace:
            for it in items:
                b = before.get(id(it))
                if b is not None and it.get("layer") != b:
                    it.setdefault("_refine_trail", []).append((fn_name, b, it.get("layer")))
    if trace:
        # A-15: hop count per item — >= 2 means two refiners disagreed about the item (a cascade conflict),
        # which boundary_reasons() routes to the human-review queue with priority.
        for it in items:
            it["_refine_hops"] = len(it.get("_refine_trail") or [])
    return items


# A news/industry evidence-type sitting in an EVIDENCE stage is a mismatch (a classifier "shrug" that
# landed a news item among evidence) — surface it. NB: 'Journal study' for a journal item is the normal
# positive label, not a shrug, so it is deliberately NOT here.
_FALLBACK_ETYPES = {"News", "Industry news", "Industry analysis"}
_EVIDENCE_STAGES = {"clinical", "research", "heor", "regulation", "access"}


# Compact country-NAME token list for the geo-ambiguity heuristic (distinct from country_of's fuller
# body-token map — here we only want to notice when a HEADLINE names two+ countries).
_GEO_TOKENS = ("united states", "u.s.", "\busa\b", "uk", "united kingdom", "england", "germany", "france",
               "japan", "china", "australia", "korea", "india", "singapore", "thailand", "canada",
               "switzerland", "italy", "sweden", "netherlands", "belgium", "ireland", "poland", "spain",
               "norway", "finland", "denmark", "austria", "saudi", "israel", "brazil", "mexico",
               "argentina", "bulgaria", "romania", "greece", "portugal", "hungary", "ghana", "nigeria",
               "kenya", "egypt", "taiwan", "malaysia", "indonesia", "vietnam", "philippines")


def _geo_token_count(i):
    """How many DISTINCT country names the title mentions — 2+ means the geography is ambiguous
    (e.g. 'Ghana, China push AI…' or a US firm's deal in Germany), a low-confidence placement."""
    import re as _re
    t = (i.get("title", "") or "").lower()
    return sum(1 for tok in _GEO_TOKENS if (_re.search(tok, t) if "\\b" in tok else tok in t))


def boundary_reasons(i):
    """Deterministically flag WHY an item is a low-confidence classification, for the human-review
    queue. Returns a list of short reason strings (empty = a confident, unremarkable classification).
    Targets exactly the places the deterministic classifier is least sure: a stage reclassified during
    refinement, a Google-News item with unresolved provenance, ambiguous geography, an evidence-type
    that fell through to a generic fallback, or a title carrying competing stage signals."""
    reasons = []
    trail = i.get("_refine_trail") or []
    if len(trail) >= 2:
        # A-15: reclassified >= 2 times = refiners fighting over the item; always queued (validator priority)
        path = " → ".join([trail[0][1]] + [c for _a, _b, c in trail])
        reasons.append(f"multi-hop reclassification ({len(trail)} hops: {path})")
    if trail:
        hops = " → ".join(f"{a}:{b}→{c}" for a, b, c in trail)
        reasons.append(f"stage reclassified in refinement ({hops})")
    # a news/industry evidence-type sitting in an evidence stage = a mismatch worth a look (NOT the
    # routine gnews→'Other' provenance, which is expected and tracked by E12 + the native-URL metric)
    if i.get("layer") in _EVIDENCE_STAGES and i.get("etype") in _FALLBACK_ETYPES:
        reasons.append(f"news-type evidence-type in an evidence stage ({i.get('etype')})")
    if _geo_token_count(i) >= 2:
        reasons.append("ambiguous geography (2+ country tokens in title)")
    # competing stage signals in one title: a regulatory signal AND a commercial/industry signal, or a
    # regulatory signal AND an access/coverage signal — the item could plausibly sit in two stages.
    ti = body_lower(i.get("title", "") + " " + i.get("summary", "")).replace("-", " ")
    fams = []
    if _REG_SIGNAL_RE.search(ti): fams.append("regulatory")
    if _ACCESS_OVERRIDE_RE.search(ti): fams.append("access")
    if _INDUSTRY_SIGNAL_RE.search(ti): fams.append("industry")
    if len(fams) >= 2:
        reasons.append("competing stage signals (" + " + ".join(fams) + ")")
    return reasons


def classify_for_eval(raw):
    """Classify ONE labelled gold item exactly as the build would, for the classification-precision
    eval. `raw` carries title/source/url/summary + declared_layer (the feed's starting stage) and an
    optional gnews flag. Returns a dict of every graded dimension. Faithful to build order: source_type,
    evidence_type/strength and the access facets are computed on the DECLARED layer (build.py computes
    these in the per-item metadata loop, BEFORE the refiner chain), while the final STAGE and region are
    read AFTER the refiner chain — exactly as they appear on the site."""
    i = dict(raw)
    i["layer"] = raw.get("declared_layer", raw.get("layer", "")) or ""
    i["stype"] = source_type(i)
    etype, strength = classify_evidence(i)
    decision, payer = access_facets(i)
    dsig = decision_signal(i)                         # 2.76: what materiality reads (before the refiners, as decision)
    kept = apply_classification_refiners([i])          # → final stage (may DROP commentary/news items)
    if not kept:
        # the refiner chain excluded the item (e.g. opinion/commentary is not evidence) — a real,
        # gradeable outcome. Report a sentinel stage; other facets keep their pre-refiner values.
        return {"stage": "(excluded)", "source_type": i["stype"], "region": region_of(i, institutional_only=True),
                "evidence_type": etype, "strength": strength,
                "decision_type": decision, "payer_type": payer, "materiality": "", "design": "",
                "heor_subtype": "", "record_status": ""}
    i = kept[0]
    if i.get("body_news_only"):                       # 2.75: as the build: no decision type, news / commentary
        decision, payer = access_facets(i)
    return {
        "stage": i["layer"],
        "source_type": i["stype"],
        "region": region_of(i),
        "evidence_type": etype,
        "strength": strength,
        "decision_type": decision,
        "payer_type": payer,
        "materiality": ("news_commentary" if i.get("body_news_only") else
                        materiality_from(i["layer"], i["stype"], etype, dsig, _materiality_text(i))),
        # 2.77: study design (code; publication type when the row carries one) and HEOR & HTA subtype
        "design": study_design(dict(i, etype=etype))[0] or "",
        "heor_subtype": heor_subtype(dict(i, etype=etype)),
        # 2.78: record status (what kind of record), separate from the design
        "record_status": record_status(dict(i, etype=etype)),
    }


def apply_source_caps(items, caps):
    """Cap each whole-feed source (RSS / Google-News) to N items — but AFTER the relevance
    gate, so the N slots go to AI-relevant items instead of being consumed by newer noise
    that then gets filtered out. Newest items are kept; sources without a cap pass through."""
    from collections import defaultdict
    grouped = defaultdict(list)
    for i in items:
        grouped[i["source"]].append(i)
    out = []
    for src, lst in grouped.items():
        n = caps.get(src)
        if n is None:
            out.extend(lst)
        else:
            lst.sort(key=lambda i: i.get("date") or "", reverse=True)   # newest first; undated last
            out.extend(lst[:n])
    return out


def _source_days(s, default):
    """Lookback window (days) for a source. An explicit `lookback:` wins; otherwise it's
    derived from cadence — low-cadence journals need a wider window than daily feeds, or their
    articles fall out of range before they matter (a monthly journal on a 10-day window loses
    most of its issue)."""
    if s.get("lookback") is not None:
        return int(s["lookback"])
    return {"daily": default, "weekly": max(default, 21), "monthly": max(default, 45)}.get(
        s.get("tier", "weekly"), default)


def fetch_rss(sources, now, default_days):
    items, dead, n_empty = [], [], 0
    for s in sources:
        try:
            parsed = feedparser.parse(get(s["url"], source=s["name"]).content)
        except requests.HTTPError as e:
            dead.append(f"{s['name']}: HTTP {getattr(e.response, 'status_code', '?')} [{s['url']}]")
            continue
        except Exception as e:
            dead.append(f"{s['name']}: {type(e).__name__}: {str(e)[:120]} [{s['url']}]")
            continue
        if not parsed.entries:
            # empty feed is not an error — a low-cadence source is often simply quiet.
            # The tier-based health check flags this only for daily sources.
            n_empty += 1                     # counted, never named: the Actions log is public
            continue
        _REACHABLE_SOURCES.add(s["name"])   # reachable with content; relevance filtering is global

        # keep everything in the source's window — the per-source cap is applied AFTER the
        # relevance gate, so the slots go to AI-relevant items, not noise that fills them first.
        cutoff = now - timedelta(days=_source_days(s, default_days))
        for e in parsed.entries:
            when = when_from(e)
            if when is not None and when < cutoff:
                continue
            link = e.get("link")
            title = _strip_title_date_tag(clean(e.get("title", ""), 200))
            if not link or not title:
                continue
            items.append({
                "id": uid(link), "title": title, "url": link,
                "source": s["name"], "tier": s["tier"], "layer": s["layer"],
                # feed date if present; else backfill from the article page (dateless feeds)
                "date": when.strftime("%Y-%m-%d") if when else _article_date(link),
                "summary": clean(e.get("summary", "")),
            })
            if source_type(items[-1]) in ("Journal / evidence", "Preprint / research"):
                items[-1]["_text"] = feed_abstract(e.get("summary", ""), title)      # 2.81: the uncut abstract, if any
    if n_empty:
        print(f"  · {n_empty} feed(s) returned no entries (quiet is normal for low-cadence feeds)", file=sys.stderr)
    return items, dead


def fetch_arxiv(cfg, cutoff, cap):
    cats = " OR ".join(f"cat:{c}" for c in cfg["categories"])
    url = ("https://export.arxiv.org/api/query?"
           f"search_query={requests.utils.quote(cats)}"
           "&sortBy=submittedDate&sortOrder=descending&max_results=120")
    # arXiv can be slow or blocked from cloud IPs, but we must not stall the daily build.
    # Two quick attempts (~45 s worst case), then its own second endpoint (RSS, below), which is asked with the polite
    # retry: a long wait for the API would only delay the same papers.
    parsed, last, tries = None, "unknown error", 0
    for wait in (0, 3):
        tries += 1
        if wait:
            time.sleep(wait)
        try:
            r = requests.get(url, headers=FEED_HEADERS, timeout=20)
            r.raise_for_status()
            p = feedparser.parse(r.content)
            if p.entries:
                parsed = p
                break
            last = "no entries returned"
        except requests.HTTPError as e:
            last = f"HTTP {getattr(e.response, 'status_code', '?')}"
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:80]}"
    if parsed is None:
        # API down (403 to CI runners since 2026-12-02): read the RSS feed for the same categories instead and
        # report the source as "fallback", not errored. Only when the RSS read fails too is arXiv errored.
        rss = arxiv_rss_url(cfg["categories"])
        try:
            r = get(rss, timeout=20, source="arXiv")
            entries = parse_arxiv_rss(r.content)
        except Exception as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            why = f"HTTP {code}" if code else type(e).__name__
            return [], [f"arXiv: {last} [export.arxiv.org]; RSS fallback failed: {why}"], []
        note = f"arXiv: {last} [export.arxiv.org]; served from RSS fallback [{rss.split('://', 1)[1]}]"
        return _rank_arxiv(entries, cfg, cutoff, cap), [], [note]
    _log_fetch("arXiv", tries, "ok")
    return _rank_arxiv(parsed.entries, cfg, cutoff, cap), [], []


ARXIV_RSS = "https://rss.arxiv.org/rss/"
_ARXIV_NS = "{http://arxiv.org/schemas/atom}"
# New submissions and cross-lists are what the API's submittedDate query returns; `replace` / `replace-cross`
# are revised OLD papers, which the API path would not show, so the fallback drops them.
_ARXIV_RSS_KEEP = {"new", "cross"}
_ARXIV_ID = re.compile(r"(\d{4}\.\d{4,5}v\d+|[a-z\-]+(?:\.[A-Z]{2})?/\d{7}v\d+)$")


def arxiv_rss_url(categories):
    """One combined RSS feed for all configured categories (cs.AI + cs.LG + cs.CL), deduplicated by arXiv."""
    return ARXIV_RSS + "+".join(categories)


def parse_arxiv_rss(content):
    """arXiv RSS 2.0 → entries in the API's shape (title, summary, link, published). The link is rebuilt in the
    API's own form, https://arxiv.org/abs/<id>v<n> (from the oai guid), so an item has the same id either way.
    The date is the RSS announcement date (the API's is the submission date). Raises on a non-RSS body."""
    from email.utils import parsedate_to_datetime
    root = ET.fromstring(content)
    ch = root.find("channel")
    if root.tag != "rss" or ch is None:
        raise ValueError("not an RSS feed")
    out = []
    for it in ch.findall("item"):
        if (it.findtext(_ARXIV_NS + "announce_type") or "").strip() not in _ARXIV_RSS_KEEP:
            continue
        m = _ARXIV_ID.search((it.findtext("guid") or "").strip())
        link = f"https://arxiv.org/abs/{m.group(1)}" if m else (it.findtext("link") or "").strip()
        desc = (it.findtext("description") or "").strip()
        summary = re.sub(r"^arXiv:\S+\s+Announce Type:\s*\S+\s*(?:Abstract:\s*)?", "", desc)
        pub = (it.findtext("pubDate") or "").strip()
        try:
            published = parsedate_to_datetime(pub).astimezone(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")
        except (TypeError, ValueError):
            published = ""
        out.append(_ArxivEntry(title=(it.findtext("title") or "").strip(), summary=summary, link=link,
                               published=published))
    return out


class _ArxivEntry(dict):
    """A feed entry as fetch_arxiv reads it: dict access plus `.link`, like feedparser's entries."""
    @property
    def link(self):
        return self["link"]


def _rank_arxiv(entries, cfg, cutoff, cap):
    terms = [t.lower() for t in cfg["boost_terms"]]
    scored = []
    for e in entries:
        when = when_from(e)
        if when is not None and when < cutoff:
            continue
        title = _strip_title_date_tag(clean(e.get("title", ""), 200))
        blob = (title + " " + e.get("summary", "")).lower()
        score = sum(1 for t in terms if t in blob)
        scored.append((score, {
            "id": uid(e.link), "title": title, "url": e.link,
            "source": "arXiv", "tier": "daily", "layer": "research",
            "date": when.strftime("%Y-%m-%d") if when else "",
            "summary": clean(e.get("summary", "")),
        }))
    scored.sort(key=lambda x: -x[0])
    return [it for _, it in scored[:cap]]


_SC_MON = {"jan":1,"feb":2,"mar":3,"apr":4,"may":5,"jun":6,"jul":7,"aug":8,"sep":9,"sept":9,
           "oct":10,"nov":11,"dec":12,"january":1,"february":2,"march":3,"april":4,"june":6,
           "july":7,"august":8,"september":9,"october":10,"november":11,"december":12}
_SC_DMY = re.compile(r"(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(\d{4})\b")
_SC_MDY = re.compile(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})\b")


def _sc_mk(y, mon, d):
    if not mon or not (1 <= d <= 31):
        return ""
    try:
        datetime(y, mon, d)          # validate (rejects e.g. 31 Feb)
        return f"{y:04d}-{mon:02d}-{d:02d}"
    except ValueError:
        return ""


def _scrape_date(a):
    """Read a visible 'DD Month YYYY' / 'Month DD, YYYY' date from the link's own small
    container, if present. Returns 'YYYY-MM-DD' or '' — reads a real date, never invents."""
    node = a
    for _ in range(5):
        node = getattr(node, "parent", None)
        if node is None:
            break
        txt = node.get_text(" ", strip=True)
        if len(txt) > 700:           # too large → multi-article wrapper; stop (avoid wrong date)
            break
        m = _SC_DMY.search(txt)
        if m:
            return _sc_mk(int(m.group(3)), _SC_MON.get(m.group(2).lower()), int(m.group(1)))
        m = _SC_MDY.search(txt)
        if m:
            return _sc_mk(int(m.group(3)), _SC_MON.get(m.group(1).lower()), int(m.group(2)))
    return ""


# Article-page date backfill: scraped index pages and dateless RSS feeds (e.g. Fierce Healthcare)
# yield undated items. Rather than leave them dateless, read the publication date from the ARTICLE'S
# own structured metadata — still a real date read from the source, never invented.
_ART_DATE_RES = (
    re.compile(r'<meta[^>]+(?:property|name)=["\'](?:article:published_time|og:published_time'
               r'|datePublished|publication_date|publish-date|sailthru\.date|date)["\'][^>]*?'
               r'content=["\'](\d{4}-\d{2}-\d{2}[^"\']*)', re.I),
    re.compile(r'content=["\'](\d{4}-\d{2}-\d{2}[^"\']*)["\'][^>]*?(?:property|name)='
               r'["\'](?:article:published_time|datePublished)["\']', re.I),
    re.compile(r'"datePublished"\s*:\s*"(\d{4}-\d{2}-\d{2}[^"]*)"', re.I),
    re.compile(r'<time[^>]+datetime=["\'](\d{4}-\d{2}-\d{2})[^"\']*["\']', re.I),
)


def _article_date(url):
    """Best-effort 'YYYY-MM-DD' from an article page's metadata (read from source, never invented).
    Returns '' on any failure — an undated item stays honestly undated."""
    if not url or not url.startswith("http") or "news.google.com" in url:
        return ""   # gnews URLs are redirects, not the article — no usable metadata
    try:
        head = get(url, headers=PAGE_HEADERS, retry=False).text[:40000]   # a date only: no retry; publication metadata lives in the <head>
    except Exception:
        return ""
    for rx in _ART_DATE_RES:
        m = rx.search(head)
        if m:
            return m.group(1)[:10]
    return ""


# Navigation / topic / index / listing pages are not individual items (audit E8): an ISPOR
# 'HEOR by Topic' landing page is a menu, not a study. Reject these hrefs even when they match.
_SCRAPE_NAV_RE = re.compile(r"/heor-by-topic|/by-topic|/topics?/|/categor(y|ies)/|/tags?/|/search"
                            r"|/archive|/page/\d+")


def fetch_scrape(sources):
    items, dead = [], []
    for s in sources:
        try:
            soup = BeautifulSoup(get(s["url"], headers=PAGE_HEADERS, source=s["name"]).text, "html.parser")
        except requests.HTTPError as e:
            dead.append(f"{s['name']}: HTTP {getattr(e.response, 'status_code', '?')} [{s['url']}]")
            continue
        except Exception as e:
            dead.append(f"{s['name']}: {type(e).__name__}: {str(e)[:120]} [{s['url']}]")
            continue

        seen = set()
        for a in soup.find_all("a", href=True):
            href, text = a["href"], clean(a.get_text(" "), 200)
            if s["match"] not in href or len(text) < 25:
                continue
            if _SCRAPE_NAV_RE.search(href.lower()):
                continue   # navigation / topic / index page, not an individual study or report
            full = urljoin(s["url"], href)
            if full in seen:
                continue
            seen.add(full)
            items.append({
                "id": uid(full), "title": text, "url": full,
                "source": s["name"], "tier": s["tier"], "layer": s["layer"],
                # visible listing date if present; else read the article page's own metadata date
                "date": _scrape_date(a) or _article_date(full),
                "summary": "",
            })
            if len(seen) >= 8:
                break
    return items, dead


def _parse_pubmed_xml(xml_bytes):
    """efetch XML → {pmid: {abstract, pubtype, mesh}}. Best-effort; returns {} on any parse error."""
    out = {}
    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return out
    for art in root.findall(".//PubmedArticle"):
        pmid_el = art.find(".//MedlineCitation/PMID")
        if pmid_el is None or not (pmid_el.text or "").strip():
            continue
        pmid = pmid_el.text.strip()
        abstract = " ".join("".join(t.itertext()) for t in art.findall(".//Abstract/AbstractText")).strip()
        ttl = art.find(".//Article/ArticleTitle")
        ttl = " ".join("".join(ttl.itertext()).split()) if ttl is not None else ""        # 2.87: for the exact-title lookup
        pubtype = [pt.text for pt in art.findall(".//PublicationTypeList/PublicationType") if pt.text]
        mesh = [d.text for d in art.findall(".//MeshHeadingList/MeshHeading/DescriptorName") if d.text]
        keywords = [k.text for k in art.findall(".//KeywordList/Keyword") if k.text]   # 2.73: author keywords
        doi = next((x.text.strip() for x in art.findall("./PubmedData/ArticleIdList/ArticleId")
                    if x.get("IdType") == "doi" and (x.text or "").strip()), "")
        out[pmid] = {"abstract": abstract, "pubtype": pubtype, "mesh": mesh, "keywords": keywords, "doi": doi, "title": ttl}
    return out


def fetch_pubmed(sources, default_days):
    """Pull journal records from PubMed's E-utilities API. Monthly journals get a wider
    reldate window (via _source_days) so an issue's papers aren't lost on a 10-day window.
    esummary gives title/date/pubtype; efetch adds the ABSTRACT + MeSH, so classification reads
    the study's content — not just its title (fixes out-of-scope + weak evidence typing)."""
    base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
    items, dead = [], []
    for s in sources:
        try:
            r = fetch(f"{base}/esearch.fcgi", timeout=25, headers=UA, source=s["name"], params={
                "db": "pubmed", "term": s["query"], "retmax": s.get("max", 8),
                "sort": "date", "datetype": "pdat",
                "reldate": _source_days(s, default_days), "retmode": "json",
            })
            r.raise_for_status()
            pmids = r.json()["esearchresult"]["idlist"]
            if not pmids:
                continue
            time.sleep(0.4)   # NCBI asks for <= 3 requests/sec
            r = fetch(f"{base}/esummary.fcgi", timeout=25, headers=UA, source=s["name"], params={
                "db": "pubmed", "id": ",".join(pmids), "retmode": "json",
            })
            r.raise_for_status()
            res = r.json()["result"]
        except Exception as e:
            dead.append(f"{s['name']}: {type(e).__name__}: {str(e)[:120]} [PubMed E-utilities]")
            continue

        # efetch: abstracts + MeSH the esummary lacks. Best-effort — a failure falls back to authors.
        details = {}
        try:
            time.sleep(0.4)
            fr = fetch(f"{base}/efetch.fcgi", timeout=30, headers=UA, params={
                "db": "pubmed", "id": ",".join(pmids), "rettype": "abstract", "retmode": "xml",
            })
            fr.raise_for_status()
            details = _parse_pubmed_xml(fr.content)
        except Exception:
            details = {}

        for pmid in pmids:
            rec = res.get(pmid)
            if not rec:
                continue
            url = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
            raw = (rec.get("sortpubdate") or rec.get("pubdate") or "")[:10].replace("/", "-")
            date = raw if re.match(r"^\d{4}-\d{2}-\d{2}$", raw) else ""
            authors = ", ".join(a["name"] for a in rec.get("authors", [])[:4])
            det = details.get(pmid, {})
            # publication type: esummary list first, else efetch
            pubtype = [str(p) for p in (rec.get("pubtype") or [])] or det.get("pubtype", [])
            items.append({
                "id": uid(url), "title": clean(rec.get("title", ""), 220), "url": url,
                "source": s["name"], "tier": s["tier"], "layer": s["layer"],
                "date": date,
                "summary": clean(det.get("abstract") or authors, 380),
                "_text": gate_text(det.get("abstract", "")),       # 2.81: the uncut abstract, for the relevance gate
                "pubtype": pubtype,
                "mesh": det.get("mesh", []),
                "keywords": det.get("keywords", []),
                "_doi": det.get("doi", ""),       # internal: the same paper in a publisher feed carries its DOI
                "journal": rec.get("fulljournalname") or rec.get("source", ""),
            })
        time.sleep(0.4)
    return items, dead


def _strip_gnews_source_tag(raw_title):
    """Strip Google News' trailing " - Publisher" and " | Source" tags. The publisher/source name may
    itself contain hyphens (e.g. "CDA-AMC", "Wired-Gov"), so the segment allows hyphens; the negative
    lookahead prevents matching ACROSS another spaced " - " separator (so a legitimate mid-title dash
    isn't over-stripped). Strip " | X" first so a trailing " - Publisher | Source" is fully removed."""
    title = re.sub(r"\s+\|\s+[^|]{1,60}$", "", raw_title)             # " | Source"
    title = re.sub(r"\s+-\s+(?![^|]*\s-\s)[^|]{1,60}$", "", title)    # " - Publisher" (hyphens ok)
    return title


# A trailing " | <date>" is never part of a real headline (e.g. "HTAi Review | November 2, 2026") — it's a
# newsletter/section date tag. Unlike the publisher strip (gnews-only), this is safe to apply to EVERY feed
# because a date suffix is unambiguous and a legitimate headline never ends in a bare " | <date>".
_TITLE_DATE_TAG_RE = re.compile(
    r"\s+\|\s+(?:\w+\.?\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+\w+\.?\s+\d{4}|\d{4}-\d{2}-\d{2})\s*$")
def _strip_title_date_tag(title):
    return _TITLE_DATE_TAG_RE.sub("", title)


def fetch_gnews(sources, now, default_days):
    """Read selected publishers and standing topic queries via Google News."""
    items, dead = [], []
    for s in sources:
        q = requests.utils.quote(s["query"])
        url = f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
        try:
            parsed = feedparser.parse(get(url, source=s["name"]).content)
        except Exception as e:
            dead.append(f"{s['name']} (via Google News): {type(e).__name__}: {str(e)[:100]}")
            continue

        cutoff = now - timedelta(days=_source_days(s, default_days))
        for e in parsed.entries:            # cap applied post-gate (see apply_source_caps)
            when = when_from(e)
            if when is not None and when < cutoff:
                continue
            raw_title = clean(e.get("title", ""), 200)
            m = re.search(r"\s[-|]\s([^-|]+)$", raw_title)      # trailing " - Publisher" or " | Journal"
            publisher = ((e.get("source") or {}).get("title", "") or (m.group(1).strip() if m else ""))
            # Google News can append BOTH a journal tag and a publisher tag, in either order
            # (e.g. "… a l | JHL - Dove Medical Press"). Strip a trailing " - X" and a trailing " | X"
            # (each a short source/journal name) so neither tag survives.
            title = _strip_gnews_source_tag(raw_title)
            # Google News RSS gives no article URL — only the opaque redirect (e.link) + the publisher's
            # HOMEPAGE in <source url="…">. Capture that homepage so provenance keeps the real outlet even
            # when the article link can't be recovered (the article URL genuinely isn't in the feed).
            publisher_url = (e.get("source") or {}).get("href", "") or ""
            items.append({
                "id": uid(e.link), "title": title, "url": e.link,
                "source": s["name"], "tier": s["tier"], "layer": s["layer"],
                "date": when.strftime("%Y-%m-%d") if when else "", "summary": "",
                "gnews": True,   # health-gated in relevance_gate (loose query → non-health noise)
                "publisher": publisher,       # resolved underlying source name, for the primary-evidence gate
                "publisher_url": publisher_url,   # publisher homepage from <source url> (article URL is unavailable)
            })
    return items, dead


# The document identifier an item's own metadata carries (2026-12-17; export column source_ref): an official document
# id, a ClinicalTrials.gov NCT number, a PubMed PMID, a DOI (in the link or the summary), a Federal Register document
# number or an arXiv id. Read from the item's link, title and summary only; empty when none is there.
_REF_NCT_RE = re.compile(r"\b(NCT\d{8})\b")
_REF_PMID_RE = re.compile(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d+)")
_REF_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>?#]+)", re.I)
_REF_FR_RE = re.compile(r"federalregister\.gov/(?:documents|d)/(?:\d{4}/\d{2}/\d{2}/)?(\d{4}-\d{4,6})")
_REF_ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})")


def document_ref(i):
    url = i.get("url", "") or ""
    if "news.google.com" in url:
        url = i.get("resolved_url") or ""
    text = (i.get("title", "") or "") + " " + (i.get("summary", "") or "")
    if i.get("doc_id") and not _REF_FR_RE.search(url):
        return str(i["doc_id"])
    for rx, fmt, where in ((_REF_FR_RE, "FR:{}", url), (_REF_NCT_RE, "{}", url + " " + text),
                           (_REF_PMID_RE, "PMID:{}", url), (_REF_DOI_RE, "DOI:{}", url),
                           (_REF_ARXIV_RE, "arXiv:{}", url), (_REF_DOI_RE, "DOI:{}", text)):
        m = rx.search(where)
        if m:
            v = m.group(1)
            if fmt.startswith("DOI"):
                v = re.sub(r"(v\d+)?(\.full)?[.,;:)\]]*$", "", v)
            return fmt.format(v)
    return ""


def mark_gnews_items(items):
    """Flag Google News items. A Google News item keeps its news.google.com link (the article-specific link the feed
    provides) and is shown "(via Google News)"; the monitor does not decode it. `publisher_url` (the homepage) is
    never used as an article link. Returns the number flagged."""
    n = 0
    for i in items:
        if "news.google.com/rss/articles/" in (i.get("url", "") or ""):
            i["gnews"] = True
            i["resolved_url"] = None
            n += 1
    return n



def link_status(item):
    """direct (the item's own link) \u00b7 via Google News (the link is the Google News article link; never the publisher
    homepage)."""
    if not (item.get("gnews") or "news.google.com" in (item.get("url") or "")):
        return "direct"
    return "via Google News"


# ---- Publisher name (2026-12-09) -----------------------------------------------------------------------------------
# Published items (page, embedded items, RSS, exports) name the PUBLISHER, never the internal feed label (the
# source list is private). Order: the item's own outlet (a news-search item's publisher) > the source entry's
# `publisher` field in the configuration > the group's default > the label's leading name ("MHRA — …" -> "MHRA").
_PUBLISHER_GROUP_DEFAULT = {"pubmed": "PubMed", "ctgov": "ClinicalTrials.gov", "federal_register": "Federal Register",
                            "arxiv": "arXiv", "openfda": "FDA", "gnews": "Google News"}
_PUBLISHER_BY_SOURCE = {}
# The item fields the page script reads; nothing else is embedded in the page (an extension's own fields never ship).
CLIENT_FIELDS = ("id", "title", "url", "resolved_url", "source", "publisher", "gnews", "date", "summary", "why", "layer",
                 "tier", "topics", "score", "region", "country", "stype", "etype", "strength", "relevance", "modality",
                 "materiality", "maturity", "design", "cluster_id", "is_primary", "pdoc", "heor_subtype",
                 "record_status", "tb", "sec")


def set_publishers(cfg):
    """Fill the source-label -> publisher map from the configuration (called once per build)."""
    _PUBLISHER_BY_SOURCE.clear()
    for grp, entries in (cfg or {}).items():
        if not isinstance(entries, list):
            continue
        for e in entries:
            if isinstance(e, dict) and e.get("name"):
                pub = e.get("publisher") or _PUBLISHER_GROUP_DEFAULT.get(grp) or _label_publisher(e["name"])
                _PUBLISHER_BY_SOURCE[e["name"]] = pub


def _label_publisher(label):
    return re.split(r" — | – | \(|: ", label or "", maxsplit=1)[0].strip() or (label or "")


def publisher_name(i):
    """The name shown for an item's origin: its publisher, never the internal feed label."""
    src = i.get("source", "") or ""
    return i.get("publisher") or _PUBLISHER_BY_SOURCE.get(src) or _label_publisher(src)


def link_url(item):
    """The card/export href: the resolved publisher ARTICLE URL when available, else the item's own `url`
    (a Google-News redirect for gnews items — article-specific, not the original source). NEVER the
    publisher HOMEPAGE (`publisher_url`), which is not the article. This is the single source of truth for
    'where a card click goes', shared by the server-rendered cards and (mirrored) by the client JS."""
    return item.get("resolved_url") or item.get("url", "")


def _via_gnews_html(item):
    """The "(via Google News)" note for a SERVER-rendered card — shown for every Google News item (whose href is the
    Google News link, not the publisher article). Empty for native items.
    Mirrors the client feed's inline marker so every prominent card is labeled consistently."""
    if item.get("gnews") and not item.get("resolved_url"):
        return ' <span class="viagn-q">(via Google News)</span>'
    return ""


def fetch_federal_register(sources, lookback):
    """FDA/CMS guidance and notices via the Federal Register API."""
    items, dead = [], []
    since = (datetime.now(timezone.utc) - timedelta(days=lookback)).strftime("%Y-%m-%d")
    for s in sources:
        try:
            r = fetch("https://www.federalregister.gov/api/v1/documents.json",
                             headers=UA, timeout=25, source=s["name"], params={
                                 "per_page": s.get("max", 10), "order": "newest",
                                 "conditions[agencies][]": s["agency"],
                                 "conditions[term]": s["term"],
                                 "conditions[publication_date][gte]": since,
                                 "fields[]": ["title", "html_url", "publication_date", "type", "abstract"],
                             })
            r.raise_for_status()
            results = r.json().get("results", [])
        except Exception as e:
            dead.append(f"{s['name']}: {type(e).__name__}: {str(e)[:120]} [Federal Register API]")
            continue

        for d in results:
            items.append({
                "id": uid(d["html_url"]), "title": clean(d.get("title", ""), 220),
                "url": d["html_url"], "source": s["name"], "tier": s["tier"], "layer": s["layer"],
                "date": d.get("publication_date", "")[:10],
                "summary": clean(d.get("abstract") or d.get("type") or "", 240),
            })
    return items, dead


def fetch_openfda(cfg, lookback):
    """Device authorisations with an AI term in the device name, via the openFDA device APIs: 510(k), PMA and De Novo.
    Note: 510(k) searches device_name, PMA uses trade_name; a 404 means no matches. De Novo decisions (DEN numbers)
    are served by openFDA's 510(k) endpoint: they are queried there with the same device-name terms plus
    `k_number:DEN*`, labelled "De Novo granted" and linked to the FDA De Novo database; the 510(k) pass skips them."""
    if not cfg:
        return [], []
    since = (datetime.now(timezone.utc) - timedelta(days=lookback * 3)).strftime("%Y%m%d")
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    items, dead = [], []

    endpoints = [
        ("510k", "510(k)", "cleared", "device_name", "k_number",
         "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpmn/pmn.cfm?ID=", ""),
        ("pma", "PMA", "approved", "trade_name", "pma_number",
         "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpma/pma.cfm?num=", ""),
        ("510k", "De Novo", "granted", "device_name", "k_number",
         "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpmn/denovo.cfm?id=", "k_number:DEN* AND "),
    ]

    for ep, label, verb, name_field, id_field, base_link, extra in endpoints:
        terms = " OR ".join(f'{name_field}:"{t}"' for t in cfg["terms"])
        query = f'decision_date:[{since} TO {today}] AND {extra}({terms})'
        try:
            r = fetch(f"https://api.fda.gov/device/{ep}.json", headers=UA, timeout=25, ok_status=(404,),
                             source="FDA — AI device authorisations", params={"search": query, "limit": cfg.get("max", 15),
                                     "sort": "decision_date:desc"})
            if r.status_code == 404:          # openFDA's way of saying "no matches"
                continue
            r.raise_for_status()
            results = r.json().get("results", [])
        except requests.HTTPError as e:
            dead.append(f"openFDA {label}: HTTP {getattr(e.response, 'status_code', '?')} [api.fda.gov/device/{ep}]")
            continue
        except Exception as e:
            dead.append(f"openFDA {label}: {type(e).__name__}: {str(e)[:120]} [api.fda.gov/device/{ep}]")
            continue

        for d in results:
            num = d.get(id_field, "")
            if label == "510(k)" and str(num).upper().startswith("DEN"):
                continue                      # a De Novo decision: reported by the De Novo pass, never as a 510(k)
            name = d.get(name_field) or d.get("device_name") or "(unnamed device)"
            who = d.get("applicant", "")
            raw = str(d.get("decision_date", ""))
            if "-" in raw:
                date = raw[:10]
            elif len(raw) == 8:
                date = f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
            else:
                date = ""
            link = f"{base_link}{num}"
            items.append({
                "id": uid(link), "title": f"FDA {label} {verb}: {clean(name, 150)}",
                "url": link, "source": "FDA — AI device authorisations",
                "tier": "weekly", "layer": "regulation", "date": date,
                "summary": clean(" · ".join(x for x in [who, num] if x), 160),
            })
    return items, dead


# ClinicalTrials.gov codes in plain text (2026-12-19); the phase "NA" (not applicable, e.g. a device study) is dropped
CTGOV_STATUS = {"RECRUITING": "Recruiting", "NOT_YET_RECRUITING": "Not yet recruiting",
                "ACTIVE_NOT_RECRUITING": "Active, not recruiting", "ENROLLING_BY_INVITATION": "Enrolling by invitation",
                "COMPLETED": "Completed", "SUSPENDED": "Suspended", "TERMINATED": "Terminated",
                "WITHDRAWN": "Withdrawn", "AVAILABLE": "Available", "NO_LONGER_AVAILABLE": "No longer available",
                "TEMPORARILY_NOT_AVAILABLE": "Temporarily not available", "APPROVED_FOR_MARKETING": "Approved for marketing",
                "WITHHELD": "Withheld", "UNKNOWN": "Status unknown"}
CTGOV_PHASE = {"NA": "", "EARLY_PHASE1": "Early phase 1", "PHASE1": "Phase 1", "PHASE2": "Phase 2",
               "PHASE3": "Phase 3", "PHASE4": "Phase 4"}


def ctgov_status_text(code):
    """'ACTIVE_NOT_RECRUITING' -> 'Active, not recruiting'; an unknown code in sentence case."""
    code = (code or "").strip()
    return CTGOV_STATUS.get(code) or code.replace("_", " ").capitalize()


def ctgov_gate_text(p):
    """2.81: what the relevance gate reads of a registry record besides its brief title: official title, brief summary,
    detailed description, conditions, keywords, interventions and arms; '' when the record has no description. The
    sponsor is left out (its name is not an AI signal)."""
    c, a, d = p.get("conditionsModule", {}), p.get("armsInterventionsModule", {}), p.get("descriptionModule", {})
    if not (d.get("briefSummary") or d.get("detailedDescription")):
        return ""
    parts = [p.get("identificationModule", {}).get("officialTitle"), d.get("briefSummary"), d.get("detailedDescription"),
             *(c.get("conditions") or []), *(c.get("keywords") or [])]
    for x in a.get("interventions") or []:
        parts += [x.get("type"), x.get("name"), x.get("description")]
    for x in a.get("armGroups") or []:
        parts += [x.get("label"), x.get("description")]
    return " ; ".join(str(x) for x in parts if x)


def fetch_ctgov(sources, lookback):
    """ClinicalTrials.gov API v2 — evidence generation as a leading indicator.
    The endpoints are the tell: an economic or utilisation endpoint means someone is
    building a payer dossier, ~18 months before it lands on your desk."""
    items, dead = [], []
    for s in sources:
        try:
            r = fetch("https://clinicaltrials.gov/api/v2/studies", headers=UA, timeout=30, source=s["name"], params={
                "query.term": s["query"],
                "filter.advanced": f"AREA[LastUpdatePostDate]RANGE[{(datetime.now(timezone.utc) - timedelta(days=lookback)).strftime('%Y-%m-%d')},MAX]",
                "pageSize": s.get("max", 10),
                "sort": "LastUpdatePostDate:desc",
            })
            r.raise_for_status()
            studies = r.json().get("studies", [])
        except Exception as e:
            dead.append(f"{s['name']}: {type(e).__name__}: {str(e)[:120]} [ClinicalTrials.gov API v2]")
            continue

        for st in studies:
            p = st.get("protocolSection", {})
            nct = p.get("identificationModule", {}).get("nctId", "")
            if not nct:
                continue
            title = p.get("identificationModule", {}).get("briefTitle", "")
            sponsor = p.get("sponsorCollaboratorsModule", {}).get("leadSponsor", {}).get("name", "")
            phase = ", ".join(x for x in (CTGOV_PHASE.get(v, v) for v in p.get("designModule", {}).get("phases", [])
                                          or []) if x)
            status = ctgov_status_text(p.get("statusModule", {}).get("overallStatus", ""))
            when = p.get("statusModule", {}).get("lastUpdatePostDateStruct", {}).get("date", "")
            outcomes = p.get("outcomesModule", {}).get("primaryOutcomes", []) or []
            primary = outcomes[0].get("measure", "") if outcomes else ""
            bits = " · ".join(x for x in [sponsor, phase, status] if x)
            # structured geography: the trial's location countries (ClinicalTrials.gov's strongest
            # metadata). Use the modal country when the trial is single- or dominant-country; leave
            # blank for genuinely multinational trials rather than guess.
            locs = p.get("contactsLocationsModule", {}).get("locations", []) or []
            ctry = [l.get("country", "") for l in locs if l.get("country")]
            geo = ""
            if ctry:
                from collections import Counter
                top, n = Counter(ctry).most_common(1)[0]
                if n >= len(ctry) * 0.6:                       # one country dominates the sites
                    geo = _CTGOV_GEO.get(top, top)
            items.append({
                "id": uid(nct), "title": clean(title, 200),
                "url": f"https://clinicaltrials.gov/study/{nct}",
                "source": s["name"], "tier": s["tier"], "layer": s["layer"],
                "date": when[:10] if when else "",
                "geo_country": geo, "sponsor": sponsor,
                "summary": clean(f"{bits} — primary endpoint: {primary}" if primary else bits, 220),
                "_text": gate_text(ctgov_gate_text(p)),            # 2.81: for the relevance gate
            })
    return items, dead


# history.json sub-object -> column prefix, for the flat wide CSV
_HIST_NESTED = {"layers": "stage", "regions": "region", "clinical": "clinical",
                "topics": "topic", "bodies": "body", "body_events": "body_event", "terms": "term",
                "qa": "qa", "health": "health"}


def _csv_safe(v):
    """Neutralise spreadsheet formula (CSV) injection. Feed titles are third-party text and the
    exports are meant to open in Excel/Sheets; a cell starting with = + - @ (or a tab / CR) can be
    executed as a formula. Prefix such cells with an apostrophe so they are treated as text."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def _history_wide_csv(hist):
    """Flatten the history rows into a wide, Excel-ready CSV — one row per build, one column
    per metric (stage.*, region.*, topic.*, term.*, qa.*, …). Stable column set across builds;
    list values (e.g. silent sources) become ';'-joined. Leads with a BOM so Excel opens it
    cleanly. Written to private storage each build so verifying/analysing the series is just
    'download one file, open in Excel' — no tooling, no token, no scripts."""
    import csv, io
    seen = {p: [] for p in _HIST_NESTED.values()}
    for row in hist:
        for src, pref in _HIST_NESTED.items():
            d = row.get(src)
            if isinstance(d, dict):
                for k in d:
                    key = f"{pref}.{k}"
                    if key not in seen[pref]:
                        seen[pref].append(key)
    cols = ["date", "total"]
    for pref in _HIST_NESTED.values():
        cols += sorted(seen[pref])
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, restval="")
    w.writeheader()
    for row in sorted(hist, key=lambda r: r.get("date", "")):
        flat = {"date": row.get("date", ""), "total": row.get("total", "")}
        for src, pref in _HIST_NESTED.items():
            d = row.get(src)
            if isinstance(d, dict):
                for k, v in d.items():
                    flat[f"{pref}.{k}"] = (";".join(map(str, v)) if isinstance(v, list) else
                                           json.dumps(v, sort_keys=True, ensure_ascii=False) if isinstance(v, dict)
                                           else v)
        w.writerow({k: _csv_safe(v) for k, v in flat.items()})   # formula-injection safe
    return "﻿" + buf.getvalue()


# K3 (2026-12-09): backfill. A new source's first build, or an item published long before the monitor first
# saw it, is catch-up, not activity: such items are listed as usual but left out of trend comparisons
# (▲/▼ deltas, "highest in N builds", the Key-insights mover / body / term lines, trending terms) and out of
# the feed-log's "new this build" count.
BACKFILL_DAYS = 14


def mark_backfill(items, feed_log_text, today):
    """Set i["backfill"] to "new_source" (first detected in its source's first build), "published_before_detection"
    (published more than BACKFILL_DAYS before first detection) or "". `feed_log_text` is the feed-log as read
    before this build (first_detected per id and per source); an empty log marks no source as new. Undated
    items are never backfill by date (no date is inferred)."""
    first, src_first, start = {}, {}, None
    for line in (feed_log_text or "").splitlines():
        try:
            r = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        fd = (r.get("first_detected") or "")[:10]
        if not fd or not r.get("id"):
            continue
        first[r["id"]] = fd
        src = r.get("source") or ""
        src_first[src] = min(src_first.get(src, fd), fd)
        start = min(start or fd, fd)
    for i in items:
        fd = first.get(i.get("id"), today)
        sf = src_first.get(i.get("source") or "", today)
        d, f = _pdate(i.get("date", "")), _pdate(fd)
        if start and sf > start and fd == sf:
            i["backfill"] = "new_source"
        elif d is not None and f is not None and (f - d).days > BACKFILL_DAYS:
            i["backfill"] = "published_before_detection"
        else:
            i["backfill"] = ""
    return items


def trend_counts(h, key):
    """A history row's counts for trend comparison: its backfill-free `trend` counts when recorded (K3),
    else the plain counts (rows written before K3)."""
    t = (h or {}).get("trend") or {}
    v = t.get(key)
    return v if isinstance(v, dict) else ((h or {}).get(key) or {})


# 2026-12-20: a change of the counting rules is not a change in activity. Trend comparisons (the up and down arrows,
# "highest in N builds", term baselines, "typical") read only builds counted under this build's rules; after a change they
# restart, and until COMPARABLE_MIN earlier builds share the rules the page says so instead of comparing.
COMPARABLE_MIN = 7


def counting_rules_of(row):
    """The counting rules a history row was counted under: recorded since 2.81; the 2.80 rows are told by their taxonomy
    version; '' for any earlier row (not told apart)."""
    v = (row or {}).get("counting_rules")
    if v:
        return v
    return "2.80" if (row or {}).get("taxonomy_version") == "2.80" else ""


def comparable_history(history):
    """(rows, restarted): this build's row (the last) and the unbroken run of earlier rows under the same counting
    rules; restarted = earlier rows under other rules exist and fewer than COMPARABLE_MIN comparable ones precede."""
    history = list(history or [])
    if not history:
        return [], False
    v, k = counting_rules_of(history[-1]), len(history) - 1
    while k > 0 and counting_rules_of(history[k - 1]) == v:
        k -= 1
    rows = history[k:]
    return rows, k > 0 and len(rows) - 1 < COMPARABLE_MIN


def comparison_note(history):
    """'Comparison restarts after the methods change of 20 Dec 2026' while too few comparable builds exist, else ''."""
    rows, restarted = comparable_history(history)
    if not restarted:
        return ""
    d = _pdate(str(rows[0].get("date", "")))
    when = f"{d.day} {d:%b %Y}" if d else "the latest update"
    return (f"Comparison restarts after the methods change of {when} ({len(rows) - 1} of {COMPARABLE_MIN} comparable "
            "earlier builds so far).")


def history_with_row(hist, row):
    """The history with this build's row in place: any row of the same day (an earlier build that day) or of the
    same build (a re-run) is replaced, so each day keeps the latest build's values; order by date."""
    keep = [h for h in (hist or []) if h.get("date") != row.get("date")
            and not (row.get("build_id") and h.get("build_id") == row.get("build_id"))]
    return sorted(keep + [row], key=lambda h: str(h.get("date", "")))


def log_history(items, terms, token=None, health=None, o=None, built_iso=None):
    """One row per build: per-layer, per-region, per-clinical-area and per-topic counts,
    counts for each tracked term, the QA outcome, and a compact per-source health snapshot.
    Persisted to private storage via the GitHub Contents API (SHA-based update) — no
    git push from the Action, so no merge/HEAD state. This is the substrate the Phase-2
    time-series, momentum and per-specialty rollups read; region/clinical counts reuse the
    exact numbers overview_stats renders, so history always matches the published site."""
    path = ROOT / "data" / "history.json"
    text, sha = private_get("history.json", token)
    if text:
        try:
            hist = json.loads(text)
        except json.JSONDecodeError:
            hist = []
    else:
        try:
            hist = json.loads(path.read_text()) if path.exists() else []
        except json.JSONDecodeError:
            hist = []

    # One-shot reset: discard prior rows so the trend series starts fresh from this build.
    # Use after a classification change makes older builds incomparable (set RESET_HISTORY=1
    # for a single run — e.g. the workflow's "reset_history" toggle — then unset).
    if os.environ.get("RESET_HISTORY") == "1":
        print(f"  RESET_HISTORY set — discarding {len(hist)} prior rows; series restarts at this build")
        hist = []

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    blob = " ".join((i["title"] + " " + i.get("summary", "")).lower() for i in items)
    _bc = _body_role_counts(items)
    _bid, _gen = build_identity(built_iso)
    row = {
        "date": today,
        # the build that wrote the row: a later build on the same day replaces it (see below)
        "build_id": _bid,
        "generated_at": _gen,
        "taxonomy_version": TAXONOMY_VERSION,   # stamp the rules used, so a reset/filter is data-driven
        "counting_rules": COUNTING_RULES_VERSION,   # 2.81: builds compare only under the same counting rules
        "total": len(items),
        # 2026-12-16: developments (events) in this build, for the Key points "typical" comparison
        "events_total": event_count(items),
        # 2.74: clinical evidence events by stored study-design label (no stated design: "Not stated")
        "clinical_designs": clinical_design_counts(items),
        "layers": {l: sum(1 for i in items if i["layer"] == l) for l in LAYERS},
        # developments per domain (as A1), recorded from 17 Dec 2026; A9 switches to them at A9_BUILDS rows
        "layer_events": {l: event_count([i for i in items if i["layer"] == l]) for l in LAYERS},
        # Leading word boundary (\bterm): counts the term and its natural suffixes
        # (agent→agents/agentic) but NOT embedded substrings (reagent), so ambiguous short
        # terms aren't inflated. Changed in taxonomy 1.2 — a one-time step in term history.
        "terms": {t: len(re.findall(r"\b" + re.escape(t.lower()), blob)) for t in terms},
        # per-body counts (regulators + payers) so "above/below its recent norm" becomes
        # computable as history accrues — the honest, baseline-backed "what's unusual"
        "bodies": flat_bodies(_bc),
        # 2.73: per-body EVENT counts; the body above-norm insight compares events with events only
        "body_events": flat_bodies(_body_role_counts(items, events=True)),
        # per-region and per-clinical-area counts — reuse overview_stats' numbers so the
        # history matches the rendered site exactly. Empty if o wasn't passed (e.g. tests).
        "regions": dict((o or {}).get("macro", [])),
        "clinical": dict((o or {}).get("focus", [])),
        # what items report (materiality), for the formal-decision share
        "materiality": dict(sorted(((o or {}).get("materiality") or {}).items())),
        # per-topic counts across the full Follow-topic registry (zeros kept, so the
        # time-series has a stable column set as topics come and go from a build).
        "topics": {t["slug"]: sum(1 for i in items if t["slug"] in i.get("topics", []))
                   for t in TOPICS},
        # QA outcome for this build — published/dropped/blanked + the pass flag. Only
        # validated builds reach log_history, so passed is always True here by construction.
        "qa": {**_QA_STATS, "passed": True},
    }
    # K3: the same layer / term / body counts without backfill items — what trend comparisons read
    _fresh = [i for i in items if not i.get("backfill")]
    _fblob = " ".join((i["title"] + " " + i.get("summary", "")).lower() for i in _fresh)
    _fbc = _body_role_counts(_fresh)
    row["backfill"] = len(items) - len(_fresh)
    row["trend"] = {
        "layers": {l: sum(1 for i in _fresh if i["layer"] == l) for l in LAYERS},
        "terms": {t: len(re.findall(r"\b" + re.escape(t.lower()), _fblob)) for t in terms},
        "bodies": flat_bodies(_fbc),
        "body_events": flat_bodies(_body_role_counts(_fresh, events=True)),
    }
    if health:
        # compact health footprint, so "dead 1 day vs dead 5 days" becomes visible over time
        row["health"] = {
            "contributing": health.get("contributing"),
            "expected": health.get("expected"),
            "silent": health.get("zero_steady", []),
            "failed": health.get("failed", []),
            "fallback": health.get("fallback", []),
            "detail": health.get("detail", {}),     # {source: {status, error_type, message}}, scrubbed
            "undated": health.get("undated", 0),
            # {source: {attempts, status, recovered}} of every source retried or failed; absent = first attempt, ok
            "retrieval": {n: dict(r) for n, r in sorted(FETCH_LOG.items()) if r["attempts"] > 1 or r["status"] != "ok"},
        }
    hist = history_with_row(hist, row)                            # one row per day, the latest build wins
    hist = hist[-400:]                                            # ~13 months
    text_out = json.dumps(hist, indent=1)
    if not private_put("history.json", text_out, token, sha, f"history {today}"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text_out)
    # also write a flat, Excel-ready wide CSV of the whole series alongside history.json,
    # so the owner can just download one file and open it in Excel to verify/analyse —
    # no flattening script or token needed.
    wide = _history_wide_csv(hist)
    _, wsha = private_get("history-wide.csv", token)
    if not private_put("history-wide.csv", wide, token, wsha, f"history-wide {today}"):
        path.parent.mkdir(parents=True, exist_ok=True)
        (path.parent / "history-wide.csv").write_text(wide, encoding="utf-8")
    return row, hist


# ── Prospective evidence corpus (schema 2) ───────────────────────────────────────────────────────
# ---- Private extensions (optional; 2026-12-09) -----------------------------------------------------------------
# Some extraction logic is kept in a private repository and loaded at build time, if available, through this hook.
# PRIVATE_EXTENSIONS_DIR names a folder holding an `extractors` package (a local checkout of the private repo, or the
# CI step's sparse checkout outside docs/). Contract v1: API_VERSION = 1, SOURCE_GROUPS (the configuration groups it
# handles), fetch(cfg, ctx) -> (items, dead, stats) returning plain items, and optionally link_news(items, is_news).
# Without it those configuration groups are skipped with a neutral notice. Nothing from the extension is copied into
# docs/ and its stats are never printed (the Actions log is public).
PRIVATE_EXT_ENV = "PRIVATE_EXTENSIONS_DIR"
PRIVATE_EXT_API = 1
_PRIVATE_EXT = None


def load_private_extensions(path=None):
    """(module or None, status). Never raises: a broken or incompatible extension is reported and not used."""
    path = path or os.environ.get(PRIVATE_EXT_ENV, "")
    if not path:
        return None, "not configured"
    init = Path(path) / "extractors" / "__init__.py"
    if not init.exists():
        return None, "not found"
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("private_extractors", init,
                                                      submodule_search_locations=[str(init.parent)])
        mod = importlib.util.module_from_spec(spec)
        sys.modules["private_extractors"] = mod
        spec.loader.exec_module(mod)
    except Exception as e:                           # never fatal; the type only (no paths or messages)
        sys.modules.pop("private_extractors", None)
        return None, f"failed to load ({type(e).__name__})"
    if getattr(mod, "API_VERSION", None) != PRIVATE_EXT_API or not callable(getattr(mod, "fetch", None)):
        return None, "incompatible"
    return mod, f"loaded (contract v{PRIVATE_EXT_API})"


def private_groups(ext=None):
    """The configuration groups handled by the extension (or, without it, those a private extension would handle)."""
    return tuple(getattr(ext, "SOURCE_GROUPS", None) or PRIVATE_SOURCE_GROUPS)


# configuration groups that only a private extension can read (config keys only; no rules)
PRIVATE_SOURCE_GROUPS = ("cms_payment_rules", "cms_coverage_database", "official_listing")
# every configured source group, for coverage and feed diagnostics (arXiv and openFDA are added separately)
SOURCE_GROUPS_ALL = ("rss", "gnews", "federal_register", "pubmed", "ctgov", "scrape") + PRIVATE_SOURCE_GROUPS


def run_private_extensions(ext, cfg, lookback_days, token=None):
    """(items, dead, notice). With no extension: no items, and the notice says how many configured sources were
    skipped (the caller drops those groups from the configuration, so nothing reports them as silent)."""
    n_cfg = sum(len(cfg.get(g) or []) for g in private_groups(ext))
    if ext is None:
        return [], [], (f"private extensions not available: {n_cfg} configured source(s) skipped" if n_cfg
                        else "private extensions not available")
    ctx = {"lookback_days": lookback_days, "ua": UA, "token": token, "private_get": private_get,
           "private_put": private_put, "data_dir": str(ROOT / "data")}
    try:
        items, dead, _stats = ext.fetch(cfg, ctx)
    except Exception as e:
        ci_annotate("warning", "Private extension", f"fetch raised {type(e).__name__}")
        return [], [], f"private extensions failed ({type(e).__name__}); {n_cfg} configured source(s) skipped"
    names = [e["name"] for g in private_groups(ext) for e in (cfg.get(g) or [])]
    errors = {failed_source_name(d, names): source_error_detail(d, "errored")[1]["error_type"] for d in dead or []}
    for n in names:                                           # the extension makes its own requests: one attempt each
        _log_fetch(n, 1, errors.get(n, "ok"))
    return list(items or []), list(dead or []), f"private extensions: {len(items or [])} items"


def drop_private_groups(cfg, ext):
    """Without the extension, the groups it would read are left out of the configuration for this build."""
    if ext is not None:
        return cfg
    return {k: v for k, v in cfg.items() if k not in private_groups(None)}


# The detection log is the DURABLE, item-level prospective dataset — not a rolling view. Each published item
# is retained once with its full CONTEMPORANEOUS classification and provenance. The classifier's verdict
# at first detection is frozen; a genuine later reclassification appends a dated snapshot, so history is
# reconstructable and never silently overwritten. Every field is a classification label, not a determination.
SCHEMA_VERSION = 3


# Optional private extension: extra per-record fields for the private log (re-derived every build). Without it
# the log carries identity + classification only, and nothing in the public site, feeds or exports changes.
def _ext_hook(name):
    return getattr(_PRIVATE_EXT, name, None) if _PRIVATE_EXT is not None else None


def _record_context(token=None):
    f = _ext_hook("record_context")
    if f is None:
        return None
    try:
        return f({"token": token, "private_get": private_get, "data_dir": str(ROOT / "data"), "root": str(ROOT)})
    except Exception:
        return None


def _record_defaults():
    f = _ext_hook("record_defaults")
    return dict(f()) if f else {}


def _record_fields(item, context):
    f = _ext_hook("record_fields")
    return dict(f(item, context)) if f else {}


def _record_summary(text, context):
    f = _ext_hook("record_summary")
    try:
        return dict(f(text, context)) if f else {}
    except Exception:
        return {}


def _canonical_url(item):
    """Best available canonical link. Google-News redirect URLs are not canonical — prefer a resolved
    publisher link if we already have one, else return the raw url unchanged. Never guesses a URL."""
    url = item.get("url", "") or ""
    if "news.google.com" in url:
        return item.get("canonical") or item.get("resolved_url") or url
    return url


def _content_hash(item):
    """Deterministic content fingerprint at detection time (title|source|url) — a reproducibility
    anchor, NOT a raw snapshot. The monitor records identity only; raw-source capture is out of scope."""
    import hashlib
    basis = "|".join([(item.get("title") or ""), (item.get("source") or ""), (item.get("url") or "")])
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def item_classification(item, classified_at=None, build_id=None):
    """One dated CLASSIFICATION snapshot for the prospective dataset — the monitor's contemporaneous verdict
    on a single item. Holds only classification variables (+ its version stamps); identity, the three
    dates and provenance live on the record, so re-versioning history never touches them."""
    _et, _str = item.get("etype"), item.get("strength")
    if _et is None:
        _et, _str = classify_evidence(item)
    _mat = item.get("maturity")
    return {
        "classified_at": classified_at,
        "build_id": build_id,
        "taxonomy_version": TAXONOMY_VERSION,
        "stage": item.get("layer", ""),
        "evidence_type": _et,
        "strength": _str,
        "relevance": item.get("relevance") or healthcare_relevance(item),
        "modality": item.get("modality") or ai_modality(item),
        "maturity": ("" if _mat is None else _mat),
        "jurisdiction": {"country": item.get("country", ""), "region": item.get("region", "")},
        "body_role": item.get("stype") or source_type(item),
        "clinical_area": clinical_area_of(item),
        "reimbursement_pathway": reimbursement_pathway_of(item),
        "decision_type": item.get("decision_type") or access_facets(item)[0],
        "payer_type": item.get("payer_type") or access_facets(item)[1],
        "topics": list(item.get("topics", [])),
        "rank_score": item.get("score", 0),
    }


# Substantive classification fields — a change in ANY of these (or the taxonomy) is a real
# reclassification worth a new snapshot. The version stamps (classified_at/build_id) always differ, so
# they are deliberately excluded — otherwise every rebuild would append noise.
_CLASSIFICATION_KEYS = ("taxonomy_version", "stage", "evidence_type", "strength", "relevance",
                        "modality", "maturity", "jurisdiction", "body_role", "clinical_area",
                        "reimbursement_pathway", "decision_type", "payer_type", "topics", "rank_score")


def _classification_changed(prev, cur):
    return any((prev or {}).get(k) != cur.get(k) for k in _CLASSIFICATION_KEYS)


def _legacy_to_record(r):
    """Upgrade a pre-schema (flat, 6-field) detection line to a schema-2 record WITHOUT inventing a
    classification: the item's contemporaneous monitor verdict was never stored, so we say so
    explicitly rather than back-fill today's classifier and mislabel it 'historical'."""
    return {
        "schema": SCHEMA_VERSION,
        "id": r.get("id"), "url": r.get("url"), "title": r.get("title"),
        "source": r.get("source"), "date": r.get("date"), "first_detected": r.get("first_detected"),
        "canonical_url": None, "retrieved_at": None, "content_hash": None, "snapshot_ref": None,
        **_record_defaults(),
        "historical_classification_available": False,
        "first_classification": None,
        "classification_history": [],
    }


def build_detection_records(existing_text, items, today, retrieved_at=None, context=None, stats=None):
    """Pure, network-free core of the prospective evidence log (schema 3). Append-only + WRITE-ONCE for
    classification:
      • a NEW item → a full record with its contemporaneous classification frozen as first_classification;
      • an already-logged item → classification NEVER overwritten (a real change/taxonomy bump APPENDS a
        dated snapshot; an unchanged re-observation appends nothing);
      • a pre-schema line → upgraded once (idempotent), no fabricated classification.
    Extra per-record fields from the optional private extension are re-derived every build (`context` is
    what its record_context returned). The six original top-level fields (id/url/title/source/date/
    first_detected) are preserved. Returns (out_text, new_count, reclassified_count)."""
    retrieved_at = retrieved_at or today
    records, index = [], {}
    for line in (existing_text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("schema") is None:              # one-time, idempotent legacy upgrade
            r = _legacy_to_record(r)
        records.append(r)
        # A-26: `id` is the log's unique key (url-or-id collapsed two rows sharing a URL into one index slot)
        index[r.get("id")] = r
    # Refresh every existing record to schema 3 + re-derive the extension fields from stored fields (title +
    # source + stored country + current stage). Cheap and deterministic.
    for r in records:
        fc = r.get("first_classification") or {}
        country = (fc.get("jurisdiction") or {}).get("country", "")
        # the stage comes from the record's CURRENT stored classification (latest snapshot); a legacy row with no
        # classification has none.
        hist = r.get("classification_history") or []
        layer = ((hist[-1] if hist else fc) or {}).get("stage", "")
        pseudo = {"title": r.get("title", ""), "source": r.get("source", ""), "summary": "", "country": country,
                  "layer": layer}
        r.update(_record_fields(pseudo, context))
        r["schema"] = SCHEMA_VERSION
    new = reclassified = new_backfill = 0
    for i in items:
        key = i.get("id")
        if not key:
            continue
        snap = item_classification(i, classified_at=today, build_id=today)
        # INVARIANT: every non-legacy classification snapshot carries the taxonomy it was produced under,
        # so verdicts made under different rules are never silently treated as comparable.
        assert snap.get("taxonomy_version"), "classification snapshot must carry taxonomy_version"
        rec = index.get(key)
        if rec is None:                          # NEW → full prospective record
            rec = {
                "schema": SCHEMA_VERSION,
                "id": i.get("id"), "url": i.get("url"), "title": i.get("title"),
                "source": i.get("source"), "date": i.get("date"), "first_detected": today,
                "canonical_url": _canonical_url(i), "retrieved_at": retrieved_at,
                "content_hash": _content_hash(i), "snapshot_ref": None,
                "historical_classification_available": True,
                "first_classification": snap,
                "classification_history": [snap],
            }
            rec.update(_record_fields(i, context))   # same inputs as the refresh (title + source, D1)
            if "backfill" in i:                  # K3: catch-up items are logged, flagged, and not counted as new
                rec["backfill"] = bool(i["backfill"])
            records.append(rec)
            index[key] = rec
            if i.get("backfill"):
                new_backfill += 1
            else:
                new += 1
        else:                                    # EXISTING → append only on real change; never overwrite
            rec.update(_record_fields(i, context))   # re-derived (title + source, D1)
            # INVARIANT: first_classification is immutable once written. A later classifier change can ONLY
            # append to classification_history — the answer to "what did the monitor classify when it first
            # observed this evidence?" must never be lost. rec["first_classification"] is never reassigned.
            hist = rec.get("classification_history") or []
            latest = hist[-1] if hist else rec.get("first_classification")
            if latest is not None and _classification_changed(latest, snap):
                rec["classification_history"] = hist + [snap]   # append-only; first_classification frozen
                reclassified += 1
    out = "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n"
    if stats is not None:
        stats["new_backfill"] = new_backfill
    return out, new, reclassified


def record_urls(text):
    """Every item address in the detection log (url and canonical_url), for the report link check; None without a log."""
    if not text:
        return None
    out = set()
    for ln in text.splitlines():
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        out |= {d[k] for k in ("url", "canonical_url") if d.get(k)}
    return out


def read_feed_log(token=None):
    """(text, sha) of the feed-log: private storage with a token, else the local data/ copy."""
    text, sha = private_get("feed-log.jsonl", token)
    path = ROOT / "data" / "feed-log.jsonl"
    if not text and path.exists():
        text = path.read_text(encoding="utf-8")
    return text, sha


def log_detections(items, token=None, preloaded=None):
    """Append-only PROSPECTIVE EVIDENCE LOG (schema 3) — the durable, item-level prospective dataset. Each newly
    published item is recorded ONCE with its full contemporaneous classification, provenance and THREE dates
    (publication `date`, `first_detected`, `retrieved_at`), plus any fields of the optional private extension.
    Classification is write-once + append-only. Pre-schema lines are upgraded once with no fabricated
    classification. Persisted to the private store (local `data/` fallback); never published. Never fatal."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    retrieved_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    path = ROOT / "data" / "feed-log.jsonl"
    text, sha = preloaded if preloaded is not None else read_feed_log(token)
    context = _record_context(token)
    _st = {}
    out, new, reclassified = build_detection_records(text, items, today, retrieved_at, context, stats=_st)
    new_backfill = _st.get("new_backfill", 0)
    extra = _record_summary(out, context)
    note = extra.pop("note", "")
    msg = (f"detection log {today} (+{new} new, +{new_backfill} backfill, {reclassified} reclassified"
           + (f"; {note}" if note else "") + ")")
    # A-25: with a token (CI) the private repo is the ONLY destination. A failed PUT used to fall back to a local
    # data/ file that CI discards, so a day's new rows vanished with one stderr line. Now it is LOUD: a GitHub
    # error annotation here, `feed_log.write_ok: false` in build.json, and an L01 WARN in the validation output.
    # Without a token (local development) the local file is the intended destination, as before.
    put = {}
    if token:
        ok = private_put("feed-log.jsonl", out, token, sha, msg, report=put)
        if not ok:
            ci_annotate("error", "Detection log write FAILED", f"the detection log was NOT written to the private store "
                  f"({put.get('error')}, {put.get('attempts')} attempts) — today's {new} new rows are not logged")
        write_ok = bool(ok)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(out, encoding="utf-8")
        write_ok = None                      # local development: no private write attempted
    return {**extra, "new": new, "new_backfill": new_backfill, "reclassified": reclassified,
            "write_ok": write_ok, "write_error": put.get("error"), "write_attempts": put.get("attempts", 0)}


# No language model is used anywhere in this build. Classification, ranking, dating
# and every count are rule-based and reproducible. (Earlier revisions carried an
# LLM "editor's take" and per-item "HEOR lens"; both were removed to keep the
# deterministic, no-model guarantee true end to end.)


# ----------------------------------------------------------------- trends
# Reads data/history.json (written by log_history). Renders signal tiles, a
# volume sparkline, and rising/falling terms. No LLM, no CDN: term counts are
# deterministic and auditable — you can always see why something spiked.

# --------------------------------------------------------- overview analytics
MACRO = {
    "United States": "North America", "Canada": "North America",
    "United Kingdom": "Europe", "European Union": "Europe", "Germany": "Europe", "France": "Europe",
    "Japan": "Asia-Pacific", "China": "Asia-Pacific", "Australia": "Asia-Pacific",
    "South Korea": "Asia-Pacific", "India": "Asia-Pacific", "Singapore": "Asia-Pacific",
    "Thailand": "Asia-Pacific", "Hong Kong": "Asia-Pacific", "Taiwan": "Asia-Pacific", "Malaysia": "Asia-Pacific",
    "Pakistan": "Asia-Pacific", "Bangladesh": "Asia-Pacific", "Sri Lanka": "Asia-Pacific",
    "Indonesia": "Asia-Pacific", "Philippines": "Asia-Pacific", "Vietnam": "Asia-Pacific", "New Zealand": "Asia-Pacific",
    "Switzerland": "Europe", "Italy": "Europe", "Sweden": "Europe", "Netherlands": "Europe",
    "Belgium": "Europe", "Ireland": "Europe", "Poland": "Europe", "Spain": "Europe",
    "Norway": "Europe", "Finland": "Europe", "Denmark": "Europe", "Austria": "Europe",
    "Bulgaria": "Europe", "Romania": "Europe", "Greece": "Europe", "Portugal": "Europe",
    "Hungary": "Europe", "Czechia": "Europe",
    "Saudi Arabia": "Middle East & Africa", "United Arab Emirates": "Middle East & Africa",
    "Israel": "Middle East & Africa", "South Africa": "Middle East & Africa",
    "Egypt": "Middle East & Africa", "Turkey": "Europe", "Nigeria": "Middle East & Africa",
    "Kenya": "Middle East & Africa", "Qatar": "Middle East & Africa", "Ghana": "Middle East & Africa",
    "Brazil": "Latin America", "Mexico": "Latin America", "Argentina": "Latin America",
    "Colombia": "Latin America", "Chile": "Latin America",
    # A-11 (2026-12-01 country audit): every country the feed/log named, plus the rest of the world list, so a
    # newly named country can never fall out of 'By region' (A13). Ambiguous English words (Georgia, Jordan,
    # Chad, Niger, Guinea, Mali) are deliberately absent — they would false-match people/places/words.
    "Afghanistan": "Asia-Pacific", "Cambodia": "Asia-Pacific", "Kazakhstan": "Asia-Pacific", "Laos": "Asia-Pacific",
    "Mongolia": "Asia-Pacific", "Myanmar": "Asia-Pacific", "Nepal": "Asia-Pacific", "Uzbekistan": "Asia-Pacific",
    "Albania": "Europe", "Armenia": "Europe", "Azerbaijan": "Europe", "Belarus": "Europe", "Bosnia": "Europe",
    "Croatia": "Europe", "Cyprus": "Europe", "Estonia": "Europe", "Iceland": "Europe", "Latvia": "Europe",
    "Lithuania": "Europe", "Luxembourg": "Europe", "Malta": "Europe", "Moldova": "Europe", "North Macedonia": "Europe",
    "Russia": "Europe", "Serbia": "Europe", "Slovakia": "Europe", "Slovenia": "Europe", "Ukraine": "Europe",
    "Algeria": "Middle East & Africa", "Angola": "Middle East & Africa", "Bahrain": "Middle East & Africa",
    "Botswana": "Middle East & Africa", "Cameroon": "Middle East & Africa", "Ethiopia": "Middle East & Africa",
    "Iran": "Middle East & Africa", "Iraq": "Middle East & Africa", "Ivory Coast": "Middle East & Africa",
    "Kuwait": "Middle East & Africa", "Lebanon": "Middle East & Africa", "Libya": "Middle East & Africa",
    "Malawi": "Middle East & Africa", "Morocco": "Middle East & Africa", "Mozambique": "Middle East & Africa",
    "Namibia": "Middle East & Africa", "Oman": "Middle East & Africa", "Rwanda": "Middle East & Africa",
    "Senegal": "Middle East & Africa", "Sudan": "Middle East & Africa", "Syria": "Middle East & Africa",
    "Tanzania": "Middle East & Africa", "Tunisia": "Middle East & Africa", "Uganda": "Middle East & Africa",
    "Yemen": "Middle East & Africa", "Zambia": "Middle East & Africa", "Zimbabwe": "Middle East & Africa",
    "Bolivia": "Latin America", "Costa Rica": "Latin America", "Cuba": "Latin America",
    "Dominican Republic": "Latin America", "Ecuador": "Latin America", "El Salvador": "Latin America",
    "Guatemala": "Latin America", "Honduras": "Latin America", "Jamaica": "Latin America",
    "Nicaragua": "Latin America", "Panama": "Latin America", "Paraguay": "Latin America", "Peru": "Latin America",
    "Uruguay": "Latin America", "Venezuela": "Latin America",
}

# A-11 wiring: country NAMES the title matcher recognises for every MACRO country (word-bounded, so "oman" ⊄
# "woman" and "india" ⊄ "indiana"). Before this, ~15 MACRO countries (Pakistan, Hong Kong, Taiwan, Nigeria,
# Kenya, Sri Lanka, even France / United States by name) had no title token, so 'Pakistan and China …' placed
# only China. Aliases where the plain name is not how headlines write it; "England"/"UK" are deliberately NOT
# aliases ("New England Journal", "UK" as substring) — UK keeps its institutional tokens (NHS/NICE/MHRA).
_COUNTRY_NAME_ALIASES = {
    "United States": ("united states",), "United Kingdom": ("united kingdom", "britain"),
    "South Korea": ("south korea",), "Turkey": ("turkey", "türkiye"), "Vietnam": ("vietnam", "viet nam"),
    "Ivory Coast": ("ivory coast", "côte d'ivoire", "cote d'ivoire"), "Czechia": ("czechia", "czech republic"),
    "United Arab Emirates": ("united arab emirates",), "Bosnia": ("bosnia",),
}
_COUNTRY_NAME_RES = [
    (label, re.compile(r"\b(" + "|".join(re.escape(a) for a in _COUNTRY_NAME_ALIASES.get(label, (label.lower(),)))
                       + r")\b"))
    for label in MACRO if label != "European Union"]

# Superlative-credibility guard. The feed is curated (not a census), so "led / most active / top"
# claims on a thin or tied base ('Asia-Pacific led with 2', 'ANVISA most active regulator (1)') read as
# stronger findings than the counts support. Only assert leadership when the leader clears a floor AND
# strictly beats the runner-up; otherwise the claim is dropped (a quiet build needs no superlative).
_MIN_LEADER = 3
def _clear_leader(ranked, floor=_MIN_LEADER):
    r = sorted(ranked, key=lambda x: x[1], reverse=True) if ranked else []
    if not r or r[0][1] < floor:
        return None
    if len(r) > 1 and r[1][1] >= r[0][1]:      # tied with the runner-up → no clear leader
        return None
    return r[0]

# body -> main function (2.71). Regulators determine whether a regulated technology can be marketed; HTA bodies
# assess value and their recommendations inform decisions; payers / health systems decide coverage, funding and
# purchasing; professional societies set standards but make no binding decisions.
BODY_ROLE = {
    # regulators (market authorisation)
    "FDA": "regulator", "EMA": "regulator", "MHRA": "regulator",
    "PMDA": "regulator", "NMPA": "regulator", "TGA": "regulator", "MFDS": "regulator",
    "HSA": "regulator", "CDSCO": "regulator", "SFDA": "regulator", "SAHPRA": "regulator",
    "BfArM": "regulator", "MOHAP": "regulator", "Swissmedic": "regulator", "Health Canada": "regulator",
    "Fimea": "regulator", "ANVISA": "regulator", "COFEPRIS": "regulator", "ANMAT": "regulator",
    # HTA bodies (assess value; recommendations inform decisions)
    "NICE": "hta", "IQWiG": "hta", "HAS": "hta", "CADTH": "hta", "PBAC": "hta", "MSAC": "hta", "NECA": "hta",
    "HITAP": "hta", "ACE": "hta", "ICER": "hta", "KCE": "hta", "NCPE": "hta", "HIQA": "hta", "AOTMiT": "hta",
    "RedETS": "hta", "CONITEC": "hta", "Zorginstituut": "hta", "TLV": "hta", "NoMA": "hta",
    # payers / health systems (decide coverage, funding, purchasing); NHS England, England's commissioner (2.65),
    # is matched by SOURCE only (not in SAFE_TEXT_BODIES)
    "CMS": "payer", "NHS England": "payer", "Chuikyo": "payer", "NHSA": "payer", "Amgros": "payer",
    "G-BA": "payer", "HIRA": "payer", "AIFA": "payer",
    # professional societies & HTA networks (no binding decisions)
    "ISPOR": "professional", "HTAi": "professional", "INAHTA": "professional", "AMA": "professional",
}
# other names a body is matched by in titles and summaries (2.76)
BODY_TEXT_ALIASES = {"AMA": ("american medical association",)}
# bodies with both assessment and decision functions (2.71): shown under BODY_ROLE, counted per item by what it reports
DUAL_ROLE_BODIES = {"NICE", "CONITEC", "Zorginstituut", "TLV", "NoMA", "G-BA", "HIRA", "AIFA", "BfArM"}
_PAYER_MATERIALITY = ("coverage_or_payment_change", "adoption_procurement")
BODY_ROLE_LABEL = {"regulator": "regulator", "hta": "HTA body", "payer": "payer or health system",
                   "professional": "professional society"}


def body_role_for(body, mat):
    """A named body's role for one item (2.71): its main function (BODY_ROLE), unless the item reports otherwise.
    A coverage, payment or procurement change counts a regulator (e.g. a DiGA directory listing) or a body with both
    functions as payer / health system; an HTA recommendation counts a body with both functions as an HTA body."""
    role = BODY_ROLE[body]
    if mat in _PAYER_MATERIALITY and (role == "regulator" or body in DUAL_ROLE_BODIES):
        return "payer"
    if mat == "formal_hta_recommendation" and body in DUAL_ROLE_BODIES:
        return "hta"
    return role


def flat_bodies(bc):
    """{body: items} over regulators, HTA bodies and payers (a body counted under two roles on different items is
    summed), for the history rows and the most-active lines."""
    out = {}
    for role in ("regulator", "hta", "payer"):
        for name, cnt in (bc or {}).get(role, []):
            out[name] = out.get(name, 0) + cnt
    return out




def body_count_text(o, name):
    """'3 events, 8 items' where a body's events and items differ, else the single count (2.73)."""
    ev = flat_bodies(o.get("body_events") or {}).get(name)
    it = flat_bodies(o.get("bodies") or {}).get(name, 0)
    if ev is None or ev == it:
        return f"{it}"
    return f"{ev} events, {it} items"


def body_display_role(bc, name):
    """The role a body was counted under most often in this build (ties: regulator, then HTA body, then payer)."""
    n = {r: dict((bc or {}).get(r, [])).get(name, 0) for r in ("regulator", "hta", "payer")}
    return BODY_ROLE_LABEL[max(("regulator", "hta", "payer"), key=lambda r: (n[r], -("regulator", "hta", "payer").index(r)))]

# bodies distinctive enough to match safely in free text (no source feed of their own).
# Ambiguous acronyms (HAS, NICE, CMS, FDA, ACE) are matched by SOURCE only, never text.
SAFE_TEXT_BODIES = {"AMA", "PMDA", "NMPA", "TGA", "MFDS", "HSA", "CDSCO", "SFDA", "SAHPRA",
                    "PBAC", "MSAC", "HIRA", "NECA", "Chuikyo", "MHRA", "BfArM", "IQWiG",
                    "G-BA", "ISPOR", "HTAi", "HITAP", "CADTH", "MOHAP",
                    "ICER", "AIFA", "TLV", "Zorginstituut", "Swissmedic", "Health Canada", "INAHTA", "NHSA",
                    "KCE", "NCPE", "HIQA", "AOTMiT", "RedETS", "Amgros", "Fimea",
                    "ANVISA", "COFEPRIS", "ANMAT", "CONITEC"}
                    # NoMA (Norway) deliberately NOT free-text matched: "noma" is also a
                    # disease word (and other acronyms), so it would false-positive. It stays
                    # in BODY_ROLE and would match only via a dedicated source name.

# source-type: a cross-cutting lens for the Evidence filter — what KIND of source an
# item is, independent of its stage. Rule-based on source name / URL only.
_ST_REGULATOR = ("FDA", "EMA", "MHRA", "Federal Register", "PMDA", "NMPA", "TGA", "MFDS",
                 "SFDA", "Swissmedic", "Health Canada", "MOHAP", "HSA", "CDSCO", "SAHPRA",
                 "ANVISA", "COFEPRIS", "ANMAT", "BfArM")
_ST_PAYER = ("CMS", "NICE", "G-BA", "IQWiG", "HAS", "CADTH", "PBAC", "MSAC",
             "HIRA", "NECA", "AIFA", "TLV", "Zorginstituut", "HITAP", "ACE", "ICER", "NHSA",
             "KCE", "NCPE", "HIQA", "AOTMiT", "RedETS", "Amgros", "NoMA", "Fimea", "CONITEC",
             # 2.65 (2026-12-08 G2): NHS England is England's payer / commissioner. DHSC stays "Other" (government
             # policy, never a formal decision). A Google-News item is still typed by its publisher only.
             "NHS England")
_ST_JOURNAL = ("PubMed", "NEJM", "Lancet", "Nature", "npj", "JAMIA", "JAMA", "BMJ",
               "Cochrane", "Health Affairs", "Value in Health", "PharmacoEconomics", "Ground Truths")
_ST_INDUSTRY = ("STAT", "Endpoints", "Fierce", "MedTech", "MassDevice", "MobiHealth")
# Canonical journal/preprint publisher domains — the reliable half of the source registry: a
# journal is identified by its domain even when the source *name* doesn't carry a journal token
# (e.g. npj Digital Medicine served from nature.com). Repairs the source_type→eligibility gate.
_JOURNAL_DOMAINS = ("nature.com", "thelancet.com", "jamanetwork.com", "bmj.com", "nejm.org",
                    "academic.oup.com", "sciencedirect.com", "link.springer.com", "onlinelibrary.wiley.com",
                    "cochranelibrary.com", "pubmed.ncbi.nlm.nih.gov", "doi.org", "jamia")
_PREPRINT_DOMAINS = ("arxiv.org", "medrxiv.org", "biorxiv.org")


def source_type(i):
    s = i.get("source", "")
    u = i.get("url", "").lower()
    if "clinicaltrials" in u:
        return "Trial registry"
    if any(d in u for d in _PREPRINT_DOMAINS) or "arxiv" in s.lower() or "medrxiv" in s.lower():
        return "Preprint / research"
    # Google-News items are a discovery REDIRECT (news.google.com), not a primary body. Their `source`
    # is the PUBLISHER name — which must never be read as a regulator/HTA/journal token (e.g. an
    # ANVISA/COFEPRIS query surfacing a trade outlet like "Mexico Business News" must not be typed
    # 'Regulator'). Type a gnews item by its publisher only: trade press, else 'Other'.
    if i.get("gnews") or "news.google.com" in u:
        if any(k in s for k in _ST_INDUSTRY):
            return "Industry press"
        return "Other"
    if any(k in s for k in _ST_REGULATOR):
        return "Regulator"
    if any(k in s for k in _ST_PAYER):
        return "HTA / payer"
    if any(k in s for k in _ST_JOURNAL):
        return "Journal / evidence"
    if any(k in s for k in _ST_INDUSTRY):
        return "Industry press"
    # domain backstop (source registry): a journal is a journal by its canonical domain even when
    # the source *name* carries no journal token. Google-News items sit on news.google.com and are
    # unaffected — they must be resolved by publisher, not treated as journal evidence.
    if any(d in u for d in _JOURNAL_DOMAINS):
        return "Journal / evidence"
    return "Other"


# --- evidence-type + strength metadata ---------------------------------------
# A second, item-level layer on top of the source-assigned stage: WHAT KIND of evidence each
# item is (RCT, systematic review, regulatory guidance, funding deal, commentary …) and how much
# evidential weight it carries. Deterministic keyword/source rules — the point is that a press
# release should not visually compete with an RCT. 'strength' is the coarse badge; 'etype' the
# fine label. Both are descriptive, never a quality rating of the underlying work.
_EV_COMMENT = re.compile(r"\beditorial\b|\bopinion\b|\bviewpoint\b|\bperspective\b|\bcommentary\b"
                         r"|\bcomment\b|\breply\b|correction|retraction|\berratum\b|\bessay\b"
                         # named opinion-column formats: analysis journalism, not a discrete event —
                         # e.g. a "[Reporter's Notebook]" on Korea's approval-vs-reimbursement gap must
                         # not be typed a 'Regulatory authorisation' or featured as a regulator move.
                         r"|reporter'?s notebook|\bop.?ed\b|guest (post|essay|column)|\banalysis piece\b"
                         r"|research agenda|call to action|position (paper|statement)|in the age of"
                         r"|reimagining|commercial determinant"
                         # non-primary scholarship: bibliometrics, education studies, framework/opinion
                         r"|bibliometric|scientometric|citation analysis"
                         r"|medical education|professions education|nursing education|clinical education"
                         r"|\bcurriculum\b|medical student|virtual simulation|financiali[sz]ation"
                         r"|towards a framework|framework for implementing|\bipatient\b|\bidoctor\b"
                         # opinion / perspective and adoption-attitude studies — not clinical evidence
                         r"|\bsovereign|algorithmic fairness|ehealth literacy|e.health literacy"
                         r"|digital health adoption|trust in ai\b|trust in artificial intelligence"
                         r"|\bai aversion\b|trust and accept|technology acceptance|acceptance of ai"
                         r"|accept(ing)? ai|attitudes toward|perceptions of ai|willingness to use"
                         r"|patient acceptance|clinician acceptance|user acceptance"
                         r"|public acceptance|societal acceptance|acceptance of artificial intelligence"
                         r"|acceptability of (ai|artificial|the (ai|tool|system|technolog))"
                         # workforce / adoption advocacy opinion — not an industry/commercial signal
                         r"|seek a seat at the table|fight(ing)? (expanding|the rise of|against)"
                         r"|won.?t (fix|solve) .* burnout|will not (fix|solve) .* burnout"
                         r"|(nurses|physicians|clinicians|doctors|workers) (fight|resist|revolt|push back|demand)"
                         # rhetorical-question opinion pieces ("…are scribes part of the solution?")
                         r"|part of the (solution|answer|problem)|the (solution|answer) to .{0,25}burnout")
_EV_DEAL = re.compile(r"\braises?\b|funding round|series [a-e]\b|acquisition|acquires|\bmerger\b|\bipo\b"
                      r"|\binvest|partnership|\bpartners\b|\bpact\b|\brevenue\b|\blaunch|rolls? out|\bdeal\b")
_EV_META = re.compile(r"meta.analysis")
_EV_SYS = re.compile(r"systematic review|scoping review|narrative review|literature review|umbrella review")
# Narrative field-summaries / perspectives titled as "advances, challenges and future directions" —
# review articles, not primary studies. Title-keyed to avoid summary-teaser false positives.
_EV_REVIEW = re.compile(r"future directions|future perspectives|paradigm shift|research progress"
                        r"|advances and challenges|challenges and (future|opportunities|perspectives)"
                        r"|innovations, challenges|current applications|\ban overview\b|current status and"
                        # forward-looking capability/competence essays (viewpoint-style HEOR/field pieces
                        # framed as "the next core competence …") are narrative reviews, not value evidence
                        r"|core competenc|next frontier|state of the art in")
_EV_ECON = re.compile(r"cost.?effective|cost.?util|cost.?benefit|budget impact|economic evaluation"
                      r"|\bqaly\b|pharmacoeconom|willingness.to.pay|value assessment")
_EV_RWE = re.compile(r"real.world|registry.based|observational|\brwe\b|post.?market|pharmacovigilance"
                     r"|safety surveillance")
_EV_RCT = re.compile(r"randomi[sz]ed (controlled )?trial|\brct\b")
_EV_PROTO = re.compile(r"study protocol|trial protocol|protocol for")
# regulation: separate market-access permission from AI-governance policy
_EV_GOV = re.compile(r"\bai act\b|\bnist\b|governance|ethics framework|transparency code"
                     r"|risk management framework|assurance framework|responsible ai|\bstandards?\b for")
# 2.72: a title that PROPOSES / SEEKS / PLANS / DRAFTS / CONSULTS ON / APPLIES FOR an authorisation reports no granted one
_EV_NOT_GRANTED = re.compile(r"\bpropos\w*|\bseek(?:s|ing)?\b|\bsought\b|\bplans?\b|\bplanned\b|\bplanning\b|\bdraft\w*"
                             r"|\bconsult\w*|\bappl(?:y|ies|ied|ying) for\b|\bfil(?:es|ed|ing) for\b|\bintends? to\b")
_EV_AUTH = re.compile(r"clearance|cleared|510\(k\)|de novo|authoris|authoriz|\bapproval\b|\bapproved\b"
                      r"|ce mark|\bmdr\b|licen[sc]e|classification|premarket|marketing author")
# industry: commercial-event subtype
_EV_ACQ = re.compile(r"acqui|\bmerger\b|buyout|takeover")
# 'raises' only counts as funding with a money/round context — not "raises questions/concerns".
_EV_FUND = re.compile(r"raises? (\$|€|£|us\$|[\d]|funding|capital|seed|series|a (series|seed|round)|venture)"
                      r"|funding round|series [a-e]\b|\bfunding\b|\binvestment\b|\binvestor|\binvests\b"
                      r"|\bipo\b|venture round|seed round")
_EV_PARTN = re.compile(r"partnership|\bpartners\b|\bpact\b|collaborat|alliance|licensing|\bink(s|ed)?\b|joins? forces")
_EV_LAUNCH = re.compile(r"launch|unveil|introduc|debut|\breleases?\b|rolls? out|white label")
_EV_DEPLOY = re.compile(r"\bdeploy|go(es)? live|now live|enterprise (contract|agreement|rollout)")
# A genuine leadership CHANGE needs a move ACTION, not merely a C-suite title in the headline —
# "Cigna's CMO on AI" (a Q&A) and "plan for AI's retirement" (retiring systems) are not exec moves.
# Branch 1: an appointment verb WITHIN ~30 chars of a leadership role. Branch 2: a departure. Branch 3:
# a change-qualified role ("new/first/interim CEO"). Operates on the lowercased title (`ti`).
_EV_ROLE = (r"(ceo|cfo|coo|cto|cmo|ciso|chief|head of|president|\bdirector\b|officer|\bvp\b|svp|evp"
            r"|executive)")
_EV_EXEC = re.compile(
    r"(appoints?|hires?|names?|selects?|picks?|taps?|elects?|installs?|promotes?|recruits?|welcomes?"
    r"|elevat\w+)\b.{0,30}" + _EV_ROLE
    + r"|joins? as\b|steps? down|\bdeparts?\b|resigns?|\bexits? as\b|retires? as\b"
    + r"|\b(new|first|incoming|interim|next) " + _EV_ROLE)
_EV_STRAT = re.compile(r"\bstrategy\b|strategic (plan|shift|pivot)|restructur|\bpivots?\b|expands? into"
                       r"|enters? the .* market|\broadmap\b|repositions?")
_EV_ANALYSIS = re.compile(r"\banalysis\b|\boutlook\b|\btrends?\b|state of|the future of|explainer|deep dive"
                          r"|\bexplains\b|\bq&a\b")
# reimbursement two-signal split: HTA / market-access (the readiness step) → Payment / coverage
# (the actual decision). A payment signal is a coding/coverage/payment action; everything else in
# the reimbursement stream (appraisals, safety expectations, HTA-body statements) is market access.
_PAY_RE = re.compile(r"reimburs|\bcovered\b|coverage (decision|determination|pathway)|\bcoding\b|\bcpt\b"
                     r"|\bhcpcs\b|\bntap\b|\bdrg\b|payment|\btariff\b|formulary|\bdiga\b|medicare|medicaid"
                     r"|\bncd\b|\blcd\b|copay|fee schedule|positive recommendation"
                     r"|recommends? (funding|reimbursement|coverage)|will (cover|pay|reimburse)")
# value / HTA readiness (the step before payment) — routes non-payment access items to the HEOR stage
_HTA_VALUE_RE = re.compile(r"benefit assessment|\bappraisal\b|health technology assessment|\bhta\b"
                           r"|cost.?effective|cost.?util|budget impact|economic evaluation"
                           r"|value (assessment|framework|dossier|for money)|\bqaly\b|coverage recommendation"
                           r"|reimbursement review|early value assessment|joint clinical assessment")
_EV_BIA = re.compile(r"budget impact|budget.impact")
# market-access mechanisms (procurement, payment models, adoption pathways) — these belong in the
# reimbursement/market-access stream alongside coverage decisions, distinct from HTA value assessment.
_MARKET_ACCESS_RE = re.compile(
    r"market access|procure|payment model|reimbursement (pathway|model|framework)"
    r"|coverage with evidence|access pathway|funding pathway|adoption pathway"
    r"|value based (care|payment|contract|purchas)|managed entry|risk shar"
    r"|medicines funding|patient access|purchasing (framework|agreement)"
    # provider procurement (a hospital / health system / national purchaser buys or implements) — a mechanism of
    # its own, alone or alongside reimbursement; a vendor winning a contract is Industry
    r"|\btender\b|framework agreement|call for tender|national (tender|procurement)"
    r"|health.system contract|adoption fund|diagnostic fund")


# Access normalisation — structured facets for market-access items, for analytics / filtering /
# trend analysis (per reviewer). Deterministic; populated only for the 'access' stage.
_DT_COVERAGE = re.compile(r"coverage (decision|determination|polic)|\bncd\b|\blcd\b|will (cover|reimburse)"
                          r"|reimbursement (decision|recommendation)|positive recommendation|prior authoriz|\bcovered\b|medical policy")
_DT_CODING = re.compile(r"\bcpt\b|\bhcpcs\b|\bntap\b|\bdrg\b|fee schedule|\bcoding\b|\btariff\b|payment (model|rate)|add.on payment")
_DT_PROCURE = re.compile(r"procure|\btender\b|framework agreement|purchasing|supply chain|contract award|sam\.gov|find a tender")
_DT_FUNDING = re.compile(r"\bfunding\b|arpa.h|eu4health|horizon europe|innovation (fund|programme|program)|\bgrant\b|\bfund\b")
_DT_HTA_REC = re.compile(r"health technology assessment|\bhta\b|\bappraisal\b|early value assessment|\beva\b"
                         r"|benefit assessment|\bguidance\b|recommends?|reimbursement review")

# Litigation about a coverage decision is not itself a payer decision — don't count it as one.
_LITIGATION_RE = re.compile(r"\bcourt\b|court case|lawsuit|\blitigation\b|\bsued\b|\bsues\b|plaintiff"
                            r"|class action|legal challenge|files? (a )?suit|\bjudge\b")
# Reference-guide genre (law-firm country chapters, comparative practice guides). These are secondary
# reference publications, not discrete regulator ACTIONS — keep them in the feed but never let one
# headline the featured card as "a move by a major regulator".
_REFERENCE_GUIDE_RE = re.compile(
    r"laws and regulations\s+\d{4}|legal guide|\biclg\b|\bchambers\b|practice guide|comparative guide"
    r"|country comparison|jurisdictional guide|q&a guide|\bhandbook\b", re.I)

# Multi-topic ROUNDUP / digest headlines (e.g. RAPS "Recon: FDA releases … ; Industry warns …") bundle
# several stories and are not a single focused event — so they must never win the FEATURED slot over a
# dedicated story. They still appear in the feed; they are just excluded from the digest/featured pick.
_ROUNDUP_RE = re.compile(
    r"\brecon\b|reconnaissance|round[\s-]?up|\brundown\b|\bwrap[\s-]?up\b|\bin brief\b|week in review"
    r"|(this|the) week in\b|weekly (digest|brief|recap|review|rundown|roundup|wrap)|news briefing|daily briefing"
    r"|what we'?re reading|\bnewsletter\b|\bdigest\b(?!ive)", re.I)

# Paywalled / subscriber-only headlines (e.g. "STAT+:") should not lead the FEATURED marquee — a marquee
# click into a paywall is a poor first impression. They still appear normally in the feed.
_PAYWALL_RE = re.compile(r"^\s*STAT\+|subscribers?[\s-]only|\bpaywall\b", re.I)

def _access_decision_type(text):
    # No silent default — an unmatched access item is 'Unknown', never assumed to be a coverage decision.
    if _LITIGATION_RE.search(text): return "Unknown"     # coverage litigation ≠ a coverage decision
    if _DT_COVERAGE.search(text): return "Coverage"
    if _DT_CODING.search(text):   return "Payment / coding"
    if _DT_PROCURE.search(text):  return "Procurement"
    if _DT_FUNDING.search(text):  return "Funding programme"
    if _DT_HTA_REC.search(text):  return "HTA recommendation"
    return "Unknown"

_PT_COMMERCIAL = re.compile(r"unitedhealth|\baetna\b|\bcigna\b|\bhumana\b|elevance|\banthem\b|blue cross"
                            r"|\bbcbs\b|kaiser|\binsurer\b|insurance (compan|group|giant)")
_PT_HTA = re.compile(r"\bnice\b|cadth|\bicer\b|\bg.ba\b|iqwig|\bhas\b|\btlv\b|\bpbac\b|\bmsac\b|\bneca\b|aihta"
                     r"|inahta|conitec|zorginstituut|\baifa\b|health technology assessment|\bhta\b")
_PT_NATIONAL = re.compile(r"\bcms\b|medicare|medicaid|\bhira\b|\bnhsa\b|\bdiga\b|bfarm"
                          r"|national (payer|insurance|health service|health insurance)")
_PT_PROCURE = re.compile(r"find a tender|sam\.gov|nhs supply chain|\btender\b|framework agreement|contract award|procure|purchasing")
_PT_HOSPITAL = re.compile(r"\bnhs\b|hospital|health system|health board|veterans affairs|\bprovider\b|\btrust\b")

def _payer_type(source, text):
    # No silent default — an unmatched access item is 'Unknown', never assumed to be a specific payer.
    s = source + " " + text
    if _PT_COMMERCIAL.search(s): return "Commercial payer"
    if _PT_HTA.search(s):        return "HTA agency"
    if _PT_NATIONAL.search(s):   return "National payer"
    if _PT_PROCURE.search(s):    return "Procurement body"
    if _PT_HOSPITAL.search(s):   return "Hospital / system"
    return "Unknown"

# ---- materiality (2.63) -----------------------------------------------------------------------------------------
# How material an item is, as a label a reader can filter on. Derived ONLY from existing fields, in this order:
# Inputs: stage, source_type (body role), evidence_type, decision_type.
#   1. not published (stage "(excluded)")                                     -> "" (no label)
#   2. opinion (evidence_type Commentary / HTA perspective)                     -> news_commentary
#   2b. a proposal or consultation (evidence_type Consultation / policy) FROM an official source (Regulator or
#      HTA / payer), e.g. a PROPOSED CMS rule                                   -> proposed_decision (2.67)
#      (never a decision; reported by the press, a news search or any other publisher it is news_commentary, 2.68)
#   3. coverage / payment (decision_type Coverage, Payment / coding; or evidence_type Payment / coverage)
#      FROM an official source (Regulator or HTA / payer)                       -> coverage_or_payment_change
#   4. HTA output (decision_type HTA recommendation, or evidence_type HTA report) FROM an HTA / payer source
#                                                                               -> formal_hta_recommendation
#      (an "HTA report" type from a journal is a paper ABOUT HTA: new_evidence at step 7)
#   5. adoption (decision_type Procurement, Funding programme; or evidence_type Deployment) FROM an official source
#                                                                               -> adoption_procurement
#      (2.64, decision 2026-12-08: steps 3 and 5 need a non-news source, the same rule as "formal" at steps 4 and
#      6; commentary about payment or deployment from the press, a news search or a podcast is news_commentary)
#   6. regulator act (evidence_type Regulatory authorisation, Regulatory guidance, Rule / legislation,
#      Enforcement / safety) FROM a Regulator source                            -> formal_regulatory_decision
#      ("formal" means read at the official source: the same event reported by the press or a law firm, or a
#      workshop / webinar typed as guidance, is news_commentary at step 8)
#   7. a study, trial, review or economic evaluation (evidence strength Primary / Secondary evidence types)
#                                                                               -> new_evidence
#   8. news, commercial and company events                                     -> news_commentary
#   9. anything else (programmes, governance, generic market access) -> other
# decision_type is set on access-stage items (2.77: also on a regulator's own authorisation and an HTA body's own
# assessment, which materiality reads from the evidence type), so steps 3-5 come from the headline of an access item or
# from the evidence type; source_type (the body role) decides whether an HTA or regulatory item is "formal". The label says what KIND of event an item reports; it is not a verdict on its impact.
MATERIALITY_LABEL = {"formal_regulatory_decision": "Formal regulatory decision",
                     "formal_hta_recommendation": "Formal HTA recommendation",
                     "coverage_or_payment_change": "Coverage or payment change",
                     "proposed_decision": "Proposed decision / consultation",
                     "adoption_procurement": "Adoption / procurement", "new_evidence": "New evidence",
                     "news_commentary": "News / commentary", "other": "Other"}
MATERIALITY_VALUES = ("formal_regulatory_decision", "formal_hta_recommendation", "coverage_or_payment_change",
                      "proposed_decision", "adoption_procurement", "new_evidence", "news_commentary", "other")
# 2026-12-16: every item shows ONE badge from its materiality (seven badges; the two formal kinds share "Formal
# decision") and ONE fixed "what this is" line from its materiality (+ the body
# role for "Other"). Display only: no rule changes. The lines are generic on purpose: never an item-specific claim,
# never a prediction. Exports keep the materiality field; the badge follows from it (SCHEMA.md).
BADGE_ORDER = ("formal", "proposal", "coverage", "adoption", "evidence", "news", "other")
BADGE_LABEL = {"formal": "Formal decision", "proposal": "Consultation / proposal",
               "coverage": "Coverage or payment change", "adoption": "Adoption / procurement",
               "evidence": "New evidence", "news": "News / commentary",
               "other": "Other"}
BADGE_OF_MATERIALITY = {"formal_regulatory_decision": "formal", "formal_hta_recommendation": "formal",
                        "coverage_or_payment_change": "coverage", "proposed_decision": "proposal",
                        "adoption_procurement": "adoption", "new_evidence": "evidence",
                        "news_commentary": "news", "other": "other"}
# 2026-12-16: badges are a neutral outline with the label written out (no colour coding; contrast tested via THEME)
WHAT_THIS_IS = {
    "formal_regulatory_decision": "Formal determination published by the regulator. Check scope and intended use at "
                                  "the source.",
    "formal_hta_recommendation": "HTA recommendation; funding follows separately and varies by system.",
    "coverage_or_payment_change": "Payer or health-system document; check scope, codes and effective date at the "
                                  "source.",
    "proposed_decision": "Proposal open for comment — not a final decision; no immediate coverage or payment "
                         "consequence.",
    "adoption_procurement": "Adoption, procurement or funding notice from an official body; check scope and timing at "
                            "the source.",
    "new_evidence": "Study or review detected from title and metadata; not an appraisal of its quality.",
    "news_commentary": "",                  # the badge says "Secondary report", on every secondary item
    "other_official": "Notice from an official body that records no decision; see the source for what it covers.",
    "other": "Not a decision, study or news report; see the source for what it covers.",
}


def _materiality_of(i):
    """The item's materiality as set by render(), derived the same way when not yet set."""
    return (i.get("materiality") if "materiality" in i else materiality(i)) or "other"


def badge_of(i):
    """The item's badge key (BADGE_ORDER) from its materiality; an item without one reads "Other"."""
    return BADGE_OF_MATERIALITY.get(_materiality_of(i), "other")


SECONDARY_TAG = "Secondary report"


def is_secondary(i):
    """A secondary report: not published by the body, journal, registry or preprint server itself. A research document
    linked directly on its publisher's own site (a society's good-practice report) is not a report about another source."""
    if is_primary_source(i):
        return False
    own = (_materiality_of(i) == "new_evidence" and (i.get("stype") or source_type(i)) != "Industry press"
           and "news.google.com" not in link_url(i))
    return not own


def what_this_is(i):
    """The fixed "what this is" line for an item: from its materiality, and for "other" its body role."""
    m = _materiality_of(i)
    if m == "other" and (i.get("stype") or source_type(i)) in _MAT_OFFICIAL_ST:
        return WHAT_THIS_IS["other_official"]
    return WHAT_THIS_IS.get(m, WHAT_THIS_IS["other"])


def badge_text(i):
    """The one badge of an item, the same on every page and in RSS: its type, and for a secondary report
    "News / commentary \u00b7 Secondary report"."""
    return BADGE_LABEL[badge_of(i)] + (f" \u00b7 {SECONDARY_TAG}" if is_secondary(i) else "")


def badge_html(i):
    return f'<span class="bdg bdg-{badge_of(i)}">{html.escape(badge_text(i))}</span>'


_MAT_OPINION_ET = {"Commentary", "HTA perspective"}
_MAT_OFFICIAL_ST = {"Regulator", "HTA / payer"}      # the body's own channel (not trade press, news search, other)
# 2.76: "Payment / coverage" is split by what the item records (payment is not coverage); an authorisation that is
# not read at a regulator's own channel is reported, not confirmed; a professional body's guidance is its own type.
PAYMENT_ETYPES = ("Payment policy", "Coverage determination", "Coding", "Coverage or payment (unspecified)")
REPORTED_AUTH = "Reported authorisation (unconfirmed)"
PROF_GUIDANCE = "Professional-body guidance"
_PAY_POLICY_RE = re.compile(r"fee schedule|\bopps\b|\bpfs\b|payment rates?\b|\bapcs?\b|separate payment|\bntap\b"
                            r"|new technology add.on payment|outpatient prospective payment")
_COV_DET_RE = re.compile(r"\bncds?\b|\blcds?\b|coverage (?:decision|determination)s?\b")
_CODING_RE = re.compile(r"\bcodes?\b|\bcoding\b|\bcpt\b|\bhcpcs\b")


def payment_kind(text):
    """The payment evidence type a coverage / payment item reads as, from its (lower-case) text (2.76)."""
    if _PAY_POLICY_RE.search(text):
        return "Payment policy"
    if _COV_DET_RE.search(text):
        return "Coverage determination"
    if _CODING_RE.search(text):
        return "Coding"
    return "Coverage or payment (unspecified)"


# 2.76: a professional body (the AMA, a specialty society or college) issuing guidance, principles or a position
_PROF_BODY_RE = re.compile(r"\bama\b|\bbma\b|\b(?:american|british|world) medical association\b"
                           r"|\b(?:american|british|european|royal|canadian|australian|national|international) "
                           r"(?:college|society|academy) (?:of|for)\b|\broyal college\b|\bsociety (?:of|for)\b"
                           r"|\bacr\b|\brsna\b|\basco\b|\besmo\b")
_PROF_GUIDE_RE = re.compile(r"guidance|guideline|principles|\bpolicy\b|position (?:statement|paper)|\bstatement\b"
                            r"|recommendation|\bframework\b|\bstandards?\b|consensus|toolkit|code of (?:conduct|practice)"
                            r"|\burges?\b|\bcalls? (?:on|for)\b")


def _professional_guidance(title):
    """True when the title has a professional body issue guidance (the body named before the guidance word)."""
    b, g = _PROF_BODY_RE.search(title), _PROF_GUIDE_RE.search(title)
    return bool(b and g and b.start() < g.start())


_MAT_COVERAGE_DT, _MAT_HTA_DT, _MAT_ADOPT_DT = {"Coverage", "Payment / coding", "Payment policy"}, \
    {"HTA recommendation"}, \
    {"Procurement", "Funding programme"}
_MAT_REG_ET = {"Regulatory authorisation", "Regulatory guidance", "Rule / legislation", "Enforcement / safety"}
_MAT_EVIDENCE_ET = {"Journal study", "RCT", "Real-world evidence", "Preprint", "Trial registry", "Study protocol",
                    "Meta-analysis", "Systematic review", "Review", "Economic evaluation", "Budget impact",
                    "HEOR / value", "Methodology", "Value framework", "HTA report"}
_MAT_NEWS_ET = {"News", "Industry news", "Industry analysis", "Funding round", "Acquisition", "Partnership",
                "Product launch", "Company strategy", "Executive move", "Legal / litigation",
                REPORTED_AUTH} | _MAT_REG_ET


# 2.69 (2026-12-10): read at a regulator's own channel, these are not regulator acts (step 6), judged on the text:
# a strategy document or a commission / advisory report -> other; conference or agenda news -> news_commentary;
# a medicines notice with no AI / software signal -> other.
_MAT_STRATEGY_RE = re.compile(r"\bstrateg(?:y|ies)\b|\broadmap\b|\bblueprint\b|\bwhite paper\b|\bvision for\b"
                              r"|\b(?:business|corporate) plan\b", re.I)
_MAT_REPORT_RE = re.compile(r"\b(?:independent|expert|advisory|ai) commission\b|\bcommission (?:led|report|sets out|recommend)"
                            r"|\brecommendations of\b.{0,60}\bcommission\b|\bindependent review\b"
                            r"|\badvisory (?:committee|panel|group|board|council)\b.{0,40}\b(?:report|recommend)", re.I)
_MAT_EVENT_RE = re.compile(r"\bagenda\b|\bconference\b|\bsummit\b|\bsymposium\b|\bkeynote\b|\bwebinar\b"
                           r"|\bworkshop\b|\bannual meeting\b|\bexpo\b|\bspeech\b", re.I)
_MAT_MEDICINES_RE = re.compile(r"\bmedicines? (?:recall|defect)|\bdrug (?:alert|recall)|\bmedicines? notification"
                               r"|\bEL\(\d{2}\)A/", re.I)


# 2.73: a call for applications / evidence or a service, tool or portal notice at a regulator's own channel decides
# nothing (formal-decision materiality is for granted authorisations and decisions)
_MAT_NOTICE_RE = re.compile(
    r"^\s*apply (?:for|to)\b|\bapplications? (?:are )?(?:now )?open\b|\bcall for (?:evidence|applications|input|"
    r"participants|expressions)\b|^\s*new in \w+|\b(?:protocol |compliance )?checker\b|\bchatbot for\b"
    r"|\bportal (?:is )?(?:now )?(?:live|available|open)\b|\bnow available in\b", re.I)


def _regulator_non_decision(text):
    """'' when the text reads as a regulator act, else the materiality it gets instead (2.69)."""
    if not text:
        return ""
    if _MAT_NOTICE_RE.search(text):
        return "other"
    if _MAT_MEDICINES_RE.search(text) and not _ALERT_DIGITAL_RE.search(text):
        return "other"
    if _MAT_STRATEGY_RE.search(text) or _MAT_REPORT_RE.search(text):
        return "other"
    if _MAT_EVENT_RE.search(text):
        return "news_commentary"
    return ""


def materiality_from(stage, source_type, evidence_type, decision_type, text=""):
    if stage == "(excluded)":
        return ""
    if evidence_type in _MAT_OPINION_ET:
        return "news_commentary"
    if evidence_type == PROF_GUIDANCE:       # 2.76: never a decision; a trade-press report of it is news
        return "news_commentary" if source_type == "Industry press" else "other"
    official = source_type in _MAT_OFFICIAL_ST
    if evidence_type == "Consultation / policy":
        # 2.66 / 2.67: a proposal or consultation (e.g. a proposed CMS rule) is never a decision
        return "proposed_decision" if official else "news_commentary"     # 2.68: reported, not the body's own
    if decision_type in _MAT_COVERAGE_DT or evidence_type in PAYMENT_ETYPES:
        return "coverage_or_payment_change" if official else "news_commentary"
    if (decision_type in _MAT_HTA_DT or evidence_type == "HTA report") and source_type == "HTA / payer":
        return "formal_hta_recommendation"
    if decision_type in _MAT_ADOPT_DT or evidence_type == "Deployment":
        return "adoption_procurement" if official else "news_commentary"
    if evidence_type in _MAT_REG_ET and source_type == "Regulator":
        return _regulator_non_decision(text) or "formal_regulatory_decision"
    if evidence_type in _MAT_EVIDENCE_ET:
        return "new_evidence"
    if evidence_type in _MAT_NEWS_ET:
        return "news_commentary"
    return "other"


# 2.77: HEOR & HTA subtype. Rule-based from title, publication type and source role; HEOR & HTA stage only.
HEOR_SUBTYPES = ("Cost-effectiveness / cost-utility", "Cost-consequence / budget impact", "Resource use / RWE",
                 "Methodology", "HTA output", "HTA-body news", "Other / not identified")
# what each subtype is: never a claim about a product (an item about methods is not evidence that a tool is
# cost-effective)
HEOR_SUBTYPE_NOTE = {
    "Cost-effectiveness / cost-utility": "An economic evaluation comparing costs with health outcomes; read the "
                                         "source for its setting, comparator and assumptions.",
    "Cost-consequence / budget impact": "Costs or budget consequences of adopting a technology in a given setting.",
    "Resource use / RWE": "Use of health-care resources or real-world data, not a full economic evaluation.",
    "Methodology": "About methods for economic evaluation or evidence synthesis, not about whether any product "
                   "offers value.",
    "HTA output": "An assessment or recommendation from the HTA body's own channel.",
    "HTA-body news": "News or statements from an HTA body; not an assessment or recommendation.",
    "Other / not identified": "Health-economic or HTA content without a more specific subtype.",
}
_HS_METHOD_RE = re.compile(r"\bmethod|\bframework\b|\bestimat|\bforecast|reporting (?:standard|guideline)|\bchecklist\b"
                           r"|\bguidance on (?:conducting|reporting)|evidence synthesis|(?:language models?|\bllms?\b|\bai\b"
                           r"|machine learning|automat\w*)[\w\s-]{0,30}\b(?:for|in|to)\b[\w\s-]{0,30}(?:abstract screening"
                           r"|literature screening|data extraction|systematic (?:literature )?reviews\b|evidence synthes)")
_HS_OUTPUT_RE = re.compile(r"\brecommend|\bappraisal\b|assessment report|technology assessment of|\bguidance\b"
                           r"|early value assessment|benefit assessment|\bverdict\b|\bopinion\b")
_HS_CE_RE = re.compile(r"cost.?effective|cost.?util|\bqalys?\b|\bicer\b|incremental cost|willingness.to.pay")
_HS_BI_RE = re.compile(r"budget.?impact|cost.?consequence|cost.?saving|cost.?minimi|cost (?:analysis|comparison)"
                       r"|economic impact|cost.?benefit|cost.?model")
_HS_RU_RE = re.compile(r"resource (?:use|utili[sz]ation)|health ?care utili[sz]ation|length of stay|readmission"
                       r"|real.world|claims data|\bcosts? of\b")


def heor_subtype(i):
    """The HEOR & HTA subtype of an item in that stage (2.77), else ''. HTA output only from the HTA body's own channel
    (source type HTA / payer); an HTA body's other items are HTA-body news."""
    if i.get("layer") != "heor":
        return ""
    st = i.get("stype") or source_type(i)
    et = i.get("etype") or classify_evidence(i)[0]
    ti = (i.get("title", "") or "").lower().replace("-", " ")
    ti = re.sub(r"mixed methods?", "", ti)            # a study design, not a methods paper
    pt = " ".join(str(x) for x in (i.get("pubtype") or [])).lower()
    if i.get("body_news_only"):
        return "HTA-body news"
    if st == "HTA / payer" and (et == "HTA report" or _HS_OUTPUT_RE.search(ti)) and not _MAT_EVENT_RE.search(ti):
        return "HTA output"
    if et == "Methodology" or _HS_METHOD_RE.search(ti):
        return "Methodology"
    if _HS_CE_RE.search(ti):
        return "Cost-effectiveness / cost-utility"
    if _HS_BI_RE.search(ti) or et == "Budget impact":
        return "Cost-consequence / budget impact"
    if _HS_RU_RE.search(ti) or et == "Real-world evidence" or "observational study" in pt:
        return "Resource use / RWE"
    if st == "HTA / payer":
        return "HTA-body news"
    if et == "Economic evaluation":
        return "Cost-effectiveness / cost-utility"
    return "Other / not identified"


_ECON_CLAIM_RE = re.compile(r"\bis cost.?effective|\bproves?\b|\bshows? (?:value|cost)|evidence (?:that|of) [^.]*?"
                            r"(?<!not )(?<!no )cost.?effective(?! is not)|\bvalue for money\b", re.I)


def econ_claim_free(text):
    """True when a fixed text makes no claim that a product is cost-effective or offers value (2.77). A negated
    mention ("not evidence that a tool is cost-effective") is allowed."""
    t = re.sub(r"\bnot (?:evidence|a claim|proof)\b[^.;]*", "", text or "", flags=re.I)
    return not _ECON_CLAIM_RE.search(t)


def heor_subtype_counts(items):
    """[(subtype, developments, items)] for the HEOR & HTA stage, in HEOR_SUBTYPES order (zeros omitted)."""
    ev, it = {}, {}
    for i in items:
        if i.get("layer") != "heor":
            continue
        v = i["heor_subtype"] if "heor_subtype" in i else heor_subtype(i)
        ev.setdefault(v, set()).add(i.get("cluster_id") or ("ev-" + str(i.get("id", ""))))
        it[v] = it.get(v, 0) + 1
    return [(v, len(ev[v]), it[v]) for v in HEOR_SUBTYPES if v in ev]


def heor_subtype_table(items):
    """Analysis: the HEOR & HTA split by subtype (a small table, not a figure)."""
    rows = heor_subtype_counts(items)
    body = "".join(f'<tr><th scope="row">{html.escape(v)}</th><td>{units_html(n, k)}</td></tr>' for v, n, k in rows) \
        or f'<tr><td colspan="2">HEOR &amp; HTA developments: {NONE_IDENTIFIED}.</td></tr>'
    return ('<div class="dtabw"><table class="dtab dtab-fit hst"><caption>HEOR &amp; HTA developments by subtype'
            '</caption><thead><tr><th scope="col">Subtype</th><th scope="col">Developments</th></tr></thead>'
            f'<tbody>{body}</tbody></table><p class="psub">Rule-based from title, publication type and source role. '
            'HTA output: an assessment or recommendation from the HTA body’s own channel only. Methodology items '
            'are about methods, not evidence that any product offers value.</p></div>')


def heor_subtype_methods_html():
    """Methods -> Classification: the HEOR & HTA subtypes, one line each."""
    return ('<h3 class="m-h">HEOR &amp; HTA subtype</h3><ul class="principles">'
            + "".join(f'<li><b>{html.escape(v)}.</b> {html.escape(HEOR_SUBTYPE_NOTE[v])}</li>' for v in HEOR_SUBTYPES)
            + '</ul>')


def materiality(i):
    if i.get("body_news_only"):
        return "news_commentary"              # 2.75: an HTA body's news, reached by its name only: never a decision
    et = i.get("etype") or classify_evidence(i)[0]
    dt = decision_signal(i)        # 2.76: the text's decision signal; materiality_from applies the channel rule
    return materiality_from(i.get("layer", ""), i.get("stype") or source_type(i), et, dt, _materiality_text(i))


def decision_signal(i):
    """The decision type an access item's text signals, whatever channel it came from ('' off the access stage and
    for an HTA body's news). The published decision_type (access_facets) keeps it only at the deciding body's own
    channel; materiality reads the signal and applies the same channel rule itself."""
    if i.get("layer") != "access" or i.get("body_news_only"):
        return ""
    return _access_decision_type((i.get("title", "") + " " + i.get("summary", "")).lower().replace("-", " "))


# 2.77: the decision type an official payment evidence type records
_DT_OF_PAYMENT_ET = {"Payment policy": "Payment policy", "Coverage determination": "Coverage", "Coding": "Payment / coding"}


def access_facets(i):
    """(decision_type, payer_type) for access-stage items; ('', '') otherwise. Unmatched access items
    are 'Unknown' rather than defaulted, so growth never manufactures false certainty. 2.76: an item that is not
    from the deciding body's own channel (a regulator or an HTA body / payer) has no decision type. 2.77: at that
    channel the decision type follows the identified rule family: an official payment provision is Payment policy, a
    coverage determination Coverage, a code assignment Payment / coding; a regulator's granted authorisation (Regulatory
    stage) is Authorisation; an HTA body's own assessment report (HEOR & HTA stage) is HTA recommendation."""
    layer = i.get("layer")
    if layer in ("regulation", "heor"):
        st = i.get("stype") or source_type(i)
        et = i.get("etype") or classify_evidence(i)[0]
        if layer == "regulation" and st == "Regulator" and et == "Regulatory authorisation":
            return "Authorisation", ""
        if layer == "heor" and st == "HTA / payer" and et == "HTA report" and not i.get("body_news_only"):
            return "HTA recommendation", ""
        return "", ""
    if layer != "access":
        return "", ""
    text = body_lower(i.get("title", "") + " " + i.get("summary", "")).replace("-", " ")
    if i.get("body_news_only"):
        return "", _payer_type(_source_lower(i), text)   # 2.75: no decision type
    if (i.get("stype") or source_type(i)) not in _MAT_OFFICIAL_ST:
        return "", _payer_type(_source_lower(i), text)   # 2.76: reported, not the deciding body's own
    et = i.get("etype") or classify_evidence(i)[0]
    if et in _DT_OF_PAYMENT_ET:                                     # 2.77: the identified rule family
        return _DT_OF_PAYMENT_ET[et], _payer_type(_source_lower(i), text)
    return _access_decision_type(text), _payer_type(_source_lower(i), text)


# --- source registry: which sources may carry 'Primary evidence' -------------
# Provenance gate. Google News / plain RSS is a TRANSPORT layer, not an evidence source: an item
# only carries 'Primary evidence' if it resolves to a genuine evidence source — a peer-reviewed
# journal, a preprint server, a trial registry, a regulator/HTA primary document, or an official
# study repository / RWE network. For a transport item, the underlying publisher is resolved first.
_PRIMARY_ELIGIBLE_ST = {"Journal / evidence", "Preprint / research", "Trial registry",
                        "Regulator", "HTA / payer"}
_ST_STUDY_REPO = ("PCORnet", "Sentinel", "OHDSI", "EHDEN", "DARWIN")

def _primary_eligible(i):
    st = i.get("stype") or source_type(i)
    if st in _PRIMARY_ELIGIBLE_ST:
        return True
    if any(k in i.get("source", "") for k in _ST_STUDY_REPO):
        return True
    pub = (i.get("publisher", "") or "").lower()   # resolved underlying publisher (Google News)
    if pub and (any(k.lower() in pub for k in _ST_JOURNAL) or any(d in pub for d in _JOURNAL_DOMAINS)):
        return True
    return False


# regulatory sub-types (per audit v3.1): a sandbox/programme is not 'Guidance'.
_EV_REG_RULE = re.compile(r"\brule(s)?\b|legislation|statut|decree|final rule|regulations? (20\d\d|come into|enter into)")
_EV_REG_ENFORCE = re.compile(r"recall|safety (alert|notice|communication)|field safety|enforcement"
                             r"|warning letter|suspend|withdrawn from market|market withdrawal")
_EV_REG_PROGRAMME = re.compile(r"sandbox|pilot (programme|program|scheme)|regulatory (programme|initiative)"
                               r"|innovation (pathway|programme|program)")
_EV_REG_CONSULT = re.compile(r"consultation|call for (evidence|input|comment)|request for (comment|information)"
                             r"|\brfi\b|for comment|seeks views|invites? comment")


def classify_evidence(i):
    """Return (etype, strength). Wraps the core rules with two strength gates: (1) a transport layer
    (Google News / unresolved 'Other') can never carry 'Primary evidence'; (2) a non-empirical
    scholarship paper — viewpoint / position / benchmark / framework / governance / regulatory-science —
    is not clinical PRIMARY evidence, so its strength badge is downgraded to Methodology / Secondary.
    Both gates only ever DOWNGRADE strength; a genuine study (patient/trial/cohort/real-world signal)
    keeps 'Primary evidence'."""
    et, strn = _classify_core(i)
    if et == "Regulatory authorisation" and (i.get("stype") or source_type(i)) != "Regulator":
        return REPORTED_AUTH, strn          # 2.76: reported elsewhere, not read at the regulator's own channel
    if strn == "Primary evidence" and not _primary_eligible(i):
        return "News", "Market signal"
    if strn == "Primary evidence" and (i.get("stype") or source_type(i)) != "Preprint / research":
        # journal / research / clinical / heor scholarship only (preprints keep their provenance label)
        if i.get("layer") in ("research", "clinical", "heor") or (i.get("stype") or source_type(i)) == "Journal / evidence":
            ti = i.get("title", "").lower().replace("-", " ")
            if _GOV_METHODS_RE.search(ti) and not _CLINICAL_VALID_RE.search(ti):
                return "Methodology", "Secondary evidence"
    return et, strn


def _classify_core(i):
    """Return (etype, strength). Order matters: overrides (commentary, deals) first, then
    study designs, then a source-type / stage backbone."""
    st = i.get("stype") or source_type(i)
    layer = i.get("layer", "")
    t = (i.get("title", "") + " " + i.get("summary", "")).lower().replace("-", " ")
    ti = i.get("title", "").lower().replace("-", " ")   # title only — summaries are promo teasers
    if i.get("native_payer"):
        # G4 (2.66): a native payer item's type comes from its provenance, never from words in its (templated) text:
        # a proposal (or a comment solicitation) is a consultation, never a payment change; a decision is a payment
        # decision. `decision_status` is set by the private extension that produced the item.
        if i.get("decision_status") == "proposal":
            return "Consultation / policy", "Policy signal"
        return payment_kind((str(i.get("doc_label") or "") + " " + ti).lower()), "Policy signal"   # 2.76
    if is_fda_decision(i):
        # FDA's own 510(k), De Novo or PMA record is a decision by what it is: a word in the device's name ("planning",
        # "draft") never makes it a proposal
        return "Regulatory authorisation", "Policy signal"
    if _LITIGATION_RE.search(ti):
        # cross-cutting signal — a court case about coverage/regulation is NOT itself a coverage or
        # regulatory decision (audit E7). Typed distinctly and excluded from the access ranking boost.
        return "Legal / litigation", "Policy signal"
    pt = i.get("pubtype") or []
    pt = " ".join(str(x) for x in pt).lower() if isinstance(pt, list) else str(pt).lower()
    if pt:   # NLM publication type — the most reliable evidence-type signal (PubMed items only)
        if any(x in pt for x in ("comment", "editorial", "letter")):
            return "Commentary", "Commentary"
        if "meta-analysis" in pt:
            return "Meta-analysis", "Secondary evidence"
        if "systematic review" in pt:
            return "Systematic review", "Secondary evidence"
        if "randomized controlled trial" in pt:
            return "RCT", "Primary evidence"
        if "review" in pt:
            # a policy/opinion piece indexed as a generic 'review' (e.g. a narrative review of digital-
            # health adoption / infrastructure) is commentary, not clinical evidence — defer to _EV_COMMENT.
            if _EV_COMMENT.search(t):
                return "Commentary", "Commentary"
            return "Review", "Secondary evidence"
    if _EV_COMMENT.search(t):
        return "Commentary", "Commentary"
    if _professional_guidance(ti):
        return PROF_GUIDANCE, "Policy signal"          # 2.76: never a regulator act
    if layer == "industry" or st == "Industry press":
        # commercial-event type is judged on the TITLE, so teaser summaries don't misfire
        if _EV_ACQ.search(ti):
            return "Acquisition", "Market signal"
        if _EV_FUND.search(ti):
            return "Funding round", "Market signal"
        if _EV_EXEC.search(ti):
            return "Executive move", "Market signal"
        if _EV_PARTN.search(ti):
            return "Partnership", "Market signal"
        if _EV_LAUNCH.search(ti):
            return "Product launch", "Market signal"
        if _EV_DEPLOY.search(ti):
            return "Deployment", "Market signal"
        if _EV_STRAT.search(ti):
            return "Company strategy", "Market signal"
        if _EV_ANALYSIS.search(ti):
            return "Industry analysis", "Market signal"
        # else fall through to the backbone → "Industry news"
    # Preprint precedence: a preprint's provenance overrides RWE/RCT/title keywords (an arXiv paper
    # about 'real-world' evaluation is a Preprint, not real-world evidence).
    if (i.get("stype") or source_type(i)) == "Preprint / research":
        return "Preprint", "Primary evidence"
    # Regulatory routing precedence: a regulator's announcement is policy, not a study design — so a
    # sandbox/guidance whose summary merely mentions 'real-world evidence' is NOT typed RWE (audit E5b).
    # Keyed on the STAGE (not source name): an item from a regulator-named source that was routed to
    # industry must NOT be typed 'Regulatory guidance' just because its source carries a regulator token.
    if layer == "regulation":
        if _EV_GOV.search(t):          return "AI governance", "Policy signal"
        if _EV_AUTH.search(t):
            if _EV_NOT_GRANTED.search(ti): return "Consultation / policy", "Policy signal"   # 2.72: not granted
            return "Regulatory authorisation", "Policy signal"
        if _EV_REG_ENFORCE.search(t):  return "Enforcement / safety", "Policy signal"
        if _EV_REG_PROGRAMME.search(t): return "Regulatory programme", "Policy signal"
        if _EV_REG_CONSULT.search(t):  return "Consultation / policy", "Policy signal"
        if _EV_REG_RULE.search(ti):    return "Rule / legislation", "Policy signal"
        return "Regulatory guidance", "Policy signal"
    if _EV_META.search(t):
        return "Meta-analysis", "Secondary evidence"
    if _EV_SYS.search(t):
        return "Systematic review", "Secondary evidence"
    if _EV_REVIEW.search(ti):
        return "Review", "Secondary evidence"
    if _EV_BIA.search(t):
        return "Budget impact", "Secondary evidence"
    if _EV_ECON.search(t):
        return "Economic evaluation", "Primary evidence"
    if layer in ("clinical", "research", "heor") and st != "Trial registry" and _ECON_TITLE_RE.search(ti):
        if _ECON_METHOD_RE.search(ti):            # 2.76: a cost-modelling method
            return "Methodology", "Secondary evidence"
        return "Economic evaluation", "Primary evidence"
    if _EV_RWE.search(t):
        return "Real-world evidence", "Primary evidence"
    if st == "Trial registry":
        return "Trial registry", "Primary evidence"
    if _EV_RCT.search(t):
        return "RCT", "Primary evidence"
    if _EV_PROTO.search(t):
        return "Study protocol", "Primary evidence"
    # source-type / stage backbone
    if layer == "access":
        # a coding/coverage/payment action is 'Payment / coverage'; procurement, payment models and
        # adoption pathways are 'Market access' (HTA value assessment is routed to HEOR upstream)
        if _PAY_RE.search(t):
            return payment_kind(t), "Policy signal"          # 2.76: payment is not coverage
        return "Market access", "Policy signal"
    if layer == "heor":
        # HTA-ecosystem commentary/news — opinion pieces from broad news feeds with no evidence
        # signal — are kept in the value stage (HEOR readers follow HTA policy debate) but labelled
        # non-primary, distinct from genuine value evidence (models, evaluations, HTA reports).
        broad = i.get("gnews") or "news.google.com" in i.get("url", "")
        if broad and not re.search(r"evaluation|economic model|budget impact|cost.?effective|analysis"
                                   r"|\bstudy\b|\breport\b|assessment|appraisal|\btrial\b|\breview\b"
                                   r"|framework|dossier|guidance|recommend|reimburs|coverage|\bqaly\b", t):
            return "HTA perspective", "Commentary"
        if re.search(r"benefit assessment|\bappraisal\b|hta report|health technology assessment", t):
            return "HTA report", "Secondary evidence"
        if re.search(r"value framework|value assessment|value dossier|value for money", t):
            return "Value framework", "Secondary evidence"
        if re.search(r"methodolog|reporting (completeness|standard|guideline)|\btripod\b|\bchecklist\b", t):
            return "Methodology", "Secondary evidence"
        return "HEOR / value", "Secondary evidence"
    # Genuine preprints (arXiv/medRxiv/bioRxiv) were already typed 'Preprint' by the preprint-precedence
    # rule above. A research- or clinical-stage paper reaching here came from a JOURNAL (or other
    # non-preprint source), so it is a journal study — do NOT label Lancet/npj/NEJM/JAMIA articles
    # 'Preprint' merely because they sit in the research stage.
    if st == "Journal / evidence" or layer in ("research", "clinical"):
        return "Journal study", "Primary evidence"
    return "Industry news", "Market signal"


# --- healthcare-relevance metadata -------------------------------------------
# WHERE in healthcare an item applies — separates direct clinical work from operations, upstream
# biomedical research, and merely AI-adjacent capability. Deterministic; complements the evidence
# type. Prevents category leakage (e.g. an ops copilot or a general-capability post reading as
# clinical research). Ordered: operations & biomedical are checked before the broad clinical net.
_REL_OPS = re.compile(r"\bscribe|ambient (voice|scribe|documentation)|documentation burden|revenue cycle"
                      r"|\brcm\b|prior author|\bbilling\b|\bcoding\b|scheduling|staffing|workflow|throughput"
                      r"|back office|call cent|customer service|\bclaims\b|administrative|operational"
                      r"|note taking|\bcopilot\b|contact cent|staff hours|\behr\b|electronic health record"
                      r"|care cost|cost control|health plan|patient throughput")
_REL_BIO = re.compile(r"drug discovery|drug design|genomic|\bgenome\b|\bprotein\b|molecul|\bcompound\b"
                      r"|target identification|biomarker discovery|scientific computing|preclinical"
                      r"|in silico|\bomics\b|sequencing|small molecule|\bassay\b|scientific discovery")
_REL_CLIN = re.compile(r"clinical|patient|diagnos|treatment|therap|\bdisease\b|\btrial\b|oncolog|cardio"
                       r"|radiolog|imaging|screening|triage|decision support|prognos|surger|surgic|\bicu\b"
                       r"|sepsis|\bstroke\b|tumou?r|cancer|mental health|colonoscop|endoscop|patholog"
                       r"|echocard|retina|dementia|depress|arrhythmia|diabet|behavio(u)?ral health"
                       r"|\bkidney\b|renal|\bhospital\b|clinician")


HEALTH_SYSTEM_LAYERS = ("clinical", "regulation", "access", "heor")
AI_GATED_HEALTH_LAYERS = ("clinical", "heor")       # 2.81: health by domain, but published only with a technology signal
# 2.80: Methods → Classification → Scope
SCOPE_NOTE = ("Published items are about AI in health. A Research, Clinical evidence, HEOR & HTA or Industry item that is "
              "health without AI (digital health counts only with an AI term), and a Research or Industry item that is AI "
              "without health or basic biology with no health focus (healthcare relevance: Adjacent AI), is not published: "
              "it is in no page, count, featured slot, RSS feed or export. In every domain, Regulation and Market access "
              "included, an item about a digital therapeutic or DiGA with no AI term (digital therapeutic without AI) is "
              "not published either. Event and webinar listings are not published in any "
              "domain. A press release on a press-release wire or a press-release distribution site (read from the publisher "
              "or the site's address, never the title) about a company's own product is not published in any domain; a "
              "regulatory approval reported only in such a release is not counted as a report. A market-research release "
              "(a market's size, share, outlook or forecast, a CAGR, an outlook over a span of years) is not published in "
              "any domain. Investor content (stock tips, stock lists, buy or sell ratings) is not published either. Outside "
              "Regulation and Market access, materials science or sensor engineering with no health use (read from the "
              "title) is not published. Clinical evidence is human health only: an item about plants, animals (veterinary "
              "included), ecosystems, energy or industrial testing (read from the title), unless the title also names "
              "patients, clinics or similar, or an item with no health term in its title, abstract or keywords, is not "
              "published. The health-term check is made only when the build holds the abstract or registry record.")
# 2.81: Methods → Classification: which text each rule reads
RULE_TEXT_NOTE = ("Relevance: title, full abstract and keywords where available; for a trial registration, the titles, "
                  "summary, detailed description, conditions, interventions and arms. Other facets: title and metadata "
                  "(source, date, publication type and a short summary where the source gives one). A journal or preprint "
                  "item that arrives with its title only is looked up by its DOI, or on PubMed by its PubMed number or exact title "
                  "when it has no DOI: the abstract via Crossref, PubMed or the "
                  "publisher (the article page's own description), and the relevance gate then reads it (the export records "
                  "\u201cabstract via Crossref\u201d, \u201cvia PubMed\u201d or \u201cvia publisher\u201d). A journal, preprint or "
                  "registry item in Clinical evidence or HEOR & HTA whose abstract or description is still not available to the "
                  "build is not judged on its title alone: it stays, and the export records \u201c" "title only \u2014 not gated"
                  "\u201d (relevance_basis); it ranks one point lower. Before that, an intake filter keeps items that mention AI (the same "
                  "vocabulary as the relevance gate) or digital health in the title, short summary or keywords.")
ADJACENT_AI = "Adjacent AI"
# 2.80: the technology test of the relevance facet: an AI term, an AI method or a paired "algorithm". Digital health
# without an AI term (an app, a wearable, telehealth, "digital health") is not a technology signal. 2.83: nor is a named
# digital-health pathway (DiGA, digital therapeutics, PECAN, FDA's TEMPO pilot).
_REL_AI_TERMS_RE = re.compile(
    r"\b(?:ai|ml|nlp|llms?)\b|artificial intelligence|machine learning|deep learning|neural network"
    r"|large language model|language models?|foundation model|\bgenerative\b|computer vision"
    r"|natural language processing|predictive model|predictive analytics?|clinical decision support|decision support"
    r"|computer aided|autonomous|ambient voice|radiomics|automated (?:detection|diagnosis|triage)|chatbot|chatgpt"
    r"|\bgpt\b|agentic|\brobot\w*|information extraction|digital twin"
    r"|\bclassifiers?\b|\bsemi ?supervised\b|automated sleep (?:staging|scoring|stagers?)"                        # 2.81
    # 2.87: a software agent, not a drug ("cytotoxic agents", "a novel oral agent", "multi-agent chemotherapy")
    r"|\b(?:ai|artificial|intelligence|social|llm|gpt|language model|autonomous|conversational|virtual|intelligent|software|voice|chat|dialogue|embodied"
    r"|reasoning|coding|computer use) agents?\b|\bagent to agent\b"
    r"|\bmulti ?agents? (?:ai|llm|system|framework|architecture|model|workflow|pipeline|approach|collaborat|orchestrat|debate)"
    # 2.84: learning methods an abstract names without "AI" or "machine learning"
    r"|graph (?:learning|neural)|transfer learning|representation learning|self supervised|contrastive learning"
    # 2.86: AI methods named without "AI" (matched on lower-case text with hyphens as spaces)
    r"|retrieval augment(?:ed|ation)|\brag\b(?! (?:gtpase|complex|gene|protein|deficien|recombin))"
    r"|\b(?:ode|swin|temporal|graph|conventional|nested|text|ft|time series|multimodal|hierarchical|pre ?trained"
    r"|swinunetr) transformers?\b"
    r"|\btransformers?(?= (?:based|encoder|decoder|baseline|backbone|block|layer|classifier|framework|module))"
    r"|neural (?:odes?\b|ordinary differential equations?)|multi ?task (?:deep )?learning"
    r"|mixtures? of experts|\bmoe (?:model|framework|architecture|network)"
    r"|(?:vision|visual) language (?:foundation )?(?:models?|model?ling|pre ?training)|\b(?:l?vlm|mllm)s?\b"
    r"|visual question answering|\bvqa\b"
    r"|(?<!drift )(?<!bass )\bdiffusion (?:probabilistic |generative )?models?\b"
    r"|\byolo\w*|segment anything|\bmedsam\b|flow matching|(?:rectified|normali[sz]ing) flows?"
    r"|\bre ?rank(?:ers?|ing)\b|prompt (?:optimi[sz]ation|engineering|tuning)|information bottleneck"
    r"|multiple instance learning|weakly supervised"
    r"|multimodal (?:representation )?learning(?!.{0,40}(?:student|educat|curricul|teach))"
    r"|(?:distributionally )?robust learning|belief state learning"
    r"|(?:cross|self|gated|multi head|graph) attention|tabular generat(?:ors?|ive|ion)|neuromorphic")
# 2.86: a named network in a title ("PathNet", "CellSAM"), read case-sensitively on the title as published; dataset and
# statistics names are not networks
_NAMED_NETWORK_RE = re.compile(r"\b(?!ImageNet|PhysioNet|MedNet|Elastic-?Net|BayesNet|RadImageNet)"
                               r"[A-Z][A-Za-z0-9]*-?Net\b|\b[A-Z][a-z]+SAM\b")


def names_ai(title, rest=""):
    """2.87: the one AI vocabulary, read by the intake filter, the relevance gate and the featured-title check: an AI term,
    an AI method or a paired "algorithm" in the title or the rest of the text, or a named network in the title."""
    t = _HYPHENS_RE.sub(" ", ((title or "") + " " + (rest or "")).lower())
    return bool(_REL_AI_TERMS_RE.search(t) or _AI_METHOD_RE.search(t) or _PAIRED_ALGORITHM_RE.search(t)
                or _NAMED_NETWORK_RE.search(title or ""))


# 2.83: an item whose subject (title) is a digital therapeutic or DiGA; without an AI term it is out in every domain
_DTX_SUBJECT_RE = re.compile(r"\bdiga\b|digitale gesundheitsanwendung|digital health applications?"
                             r"|digital therap\w*|prescription digital|\bdtx\b")
DTX_WITHOUT_AI = "digital therapeutic without AI"
# 2.85: a title about materials science, chemistry or sensor engineering with no health term and no health use (a
# biosensor, a body fluid, a wearable, an implant) is "materials science without health use" in every domain but
# Regulation and Market access. Read from the title: an abstract's boilerplate ("human health protection") is not a use.
MATERIALS_WITHOUT_HEALTH = "materials science without health use"
_MATERIALS_TITLE_RE = re.compile(
    r"\bfabricat\w*|heterojunction|schottky|\bmxenes?\b|ti3c2|nanocomposite|nanosheet|nanowire|thin films?\b|perovskite"
    r"|electrocatal|photocatal|\bcatalys[ti]|\bbatter(?:y|ies)\b|supercapacitor|chemiresist|gas sens\w*|\bno2\b|\bnh3\b"
    r"|\bh2s\b|\bcorrosion\b|\balloys?\b|semiconductor", re.I)
_MATERIALS_HEALTH_USE_RE = re.compile(
    r"\bbio\w*|virus|viral|sars|covid|bacteri|pathogen|\bblood|sweat|breath|urine|saliva|glucose|wearable|implant"
    r"|exhal|tissue|wound|x.?ray|imaging", re.I)


def is_materials_without_health(title):
    """2.85: see MATERIALS_WITHOUT_HEALTH."""
    t = title or ""
    return (bool(_MATERIALS_TITLE_RE.search(t)) and not _MATERIALS_HEALTH_USE_RE.search(t)
            and not has_health_signal(t, ""))
# 2.86: Clinical evidence is human health only. A title about plants, animals (veterinary included), ecosystems, energy or
# industrial testing is out unless it also names patients, clinics or similar; "disease", "health" or "screening" alone do
# not make it human ("a tomato disease detection model").
NOT_HUMAN_HEALTH = "not human health"
_NON_HUMAN_TITLE_RE = re.compile(
    r"\btomato|\bcrops\b|\bcrop (?:disease|yield|production|protection|growth|health)|\brice (?:root|plant|lea|crop|yield|paddy|grain"
    r"|field|blast)|\bwheat\b|\bmaize\b|\bsaffron\b|\bdrought\b|\bvegetation\b|\bplant (?:disease|lea|triterpen|phenotyp|patholog)"
    r"|\bagricultur|\bveterinar|\bhorses?\b|\bequine\b|\bcattle\b|\bcows?\b|\bbovine\b|\blivestock\b|\bpoultry\b|\bbroilers?\b"
    r"|\bpiglets?\b|\bsheep\b|(?<!robot )(?<!robotic )(?<!guide )\bdogs?\b|\bcanines?\b|\bfelines?\b|\bcats\b|\baquacultur"
    r"|(?:terrestrial|marine|aquatic|forest) ecosystem|\bwatershed\b|\boil spills?\b|waste.to.energy|fuel ethanol"
    r"|\bsmart grids?\b|\bwind (?:turbine|farm)|non.?destructive testing|\bcosmetic products?\b|milk spoilage", re.I)
_HUMAN_TITLE_RE = re.compile(
    r"\bpatient|\bclinic|\bhospital|\bcancer|\btumou?r|\bsurg|\bchild|\badults?\b|\bmedic|\btherap|\bdiagnos|zoonos|zoonotic"
    r"|allerg|\bdental|\borthodont|\bteeth\b|\btooth\b|maxilla|\bimpact(?:ed|ion)\b", re.I)
_VETERINARY_PHRASE_RE = re.compile(r"\bveterinar\w*(?:\s+\w+)?", re.I)          # "veterinary medicine" names no human care
# 2.86: health terms the shared vocabulary misses, read for Clinical evidence only
_CLINICAL_HEALTH_EXTRA_RE = re.compile(
    r"\bvaccinat|\bimmuni[sz]ation|\bsleep\b|polysomnograph|\bsmoking\b|\bcigarette|\bvaping\b|\bnicotine\b|\btobacco\b|\bopioid"
    r"|substance use|\bcannabis\b|cognitive impairment|\bpain\b|well.?being|emotional (?:support|distress)"
    r"|arthrit|asthma|\bcopd\b|\bobes|pregnan|\bfractures?\b|epilep|\bseizure|\bautis|parkinson|alzheimer|migraine"
    r"|hypertens|\bmortality\b|\bsymptom", re.I)


def is_non_human_subject(title):
    """2.86: see NOT_HUMAN_HEALTH. Read from the title."""
    t = title or ""
    return bool(_NON_HUMAN_TITLE_RE.search(t)) and not _HUMAN_TITLE_RE.search(_VETERINARY_PHRASE_RE.sub(" ", t))


def clinical_without_health(i):
    """2.86: no health term in the title, abstract, registry record or keywords. Judged only when the build holds the
    abstract or record: a title alone, or with a short summary, is not enough."""
    title, text = i.get("title", "") or "", relevance_text(i)
    return bool(i.get("_text")) and not has_health_signal(title, text) and not _CLINICAL_HEALTH_EXTRA_RE.search(title + " " + text)
# 2.80: a basic-biology title (proteins, genes, cells, molecules) with no health term in the title is AI without health:
# the title, not a motivating sentence in the abstract, says what the work is about. Drug discovery and drug design
# are health.
_REL_BASIC_BIO_TITLE_RE = re.compile(r"\bprotein|\bgen(?:e|es|etic|omic\w*|ome)\b|single.cell|\bcell(?:s|ular)?\b"
                                     r"|molecul|\bomics\b|sequencing|transcript", re.I)
_REL_HEALTH_TITLE_RE = re.compile(
    r"\bmedic(?:al|ines?)?\b|\bclinic(al)?\b|\bpatient|healthcare|health care|\bhealth\b|\bdisease|oncolog|cancer|tumou?r"
    r"|cardio|cardiac|radiolog|retina|ophthalm|patholog|dermat|dental|surge(?:on|ry)|surgic|\bicu\b|hospital|\bdrug|pharma"
    r"|therapeut|\bwearable\b|nurs|physician|\behr\b|screening|psychiat|mental health|sepsis|stroke|diabet"
    r"|epidemi|colonoscop|endoscop|mammograph|biopsy|echocardi|\bmri\b|ultrasound|\bx.ray\b|lesion|dementia"
    r"|arrhythmia|fibrillation|comorbid|prognos|readmission|vaccine|immuno|antibod|\btriage\b|rehabilit"
    r"|prosthes|implant|neuroimag|histopath|cytolog|glucose|diagnos|syndrome|disorder|infect|antimicrob"
    r"|variant interpretation|pathogenic|angiograph|\bct\b|\bmr\b|\bbrain\b|aneurysm|vascular|\bheart|\becgs?\b|\bekgs?\b"
    r"|electrocardiog|electroencephalog|\beeg\b|myocard|emergency (?:room|department)|older adults|geriatric|prescri"
    r"|\bhedis\b|biologics?\b|life sciences?|lab(?:oratory)? (?:tests?|results)|\btest results\b|\bblood\b|\blungs?\b"
    r"|\bliver\b|\bkidneys?\b|renal|hepat|pulmon|malignan|biomed|ligand|degrader|\bdna\b.{0,40}\bvariant", re.I)
# health-operations terms (revenue cycle, the health record, care coordination, clinicians, patients, providers, payers)
_REL_HEALTH_OPS_RE = re.compile(r"revenue cycle|\brcm\b|prior auth|\bscribes?\b|ambient (?:voice|scribe|documentation|ai)"
                                r"|documentation burden|electronic health record|\behrs?\b|health plans?|care cost"
                                r"|patient throughput|care coordination|\bclinicians?\b|\bpatients?\b|\bproviders?\b"
                                r"|\bpayers?\b", re.I)
# named organisations (capitalised): the major electronic-health-record vendors and health-AI organisations already
# named in this code or its tests; a story about them is health
_EHR_VENDOR_RE = re.compile(r"\b(?:Epic|Cerner|Oracle Health|MEDITECH|athenahealth|CHAI|Coalition for Health AI"
                            r"|Hippocratic AI|Tempus|Aidoc|Viz\.ai|Waystar|Doctronic)\b")


def has_health_signal(title, summary=""):
    """2.80: a health term in the title or summary (the gate's vocabulary), a health term in the title (the wider
    title vocabulary), a health-operations term, or a named electronic-health-record vendor or health-AI
    organisation. The gate's vocabulary includes the clinical areas, anatomy and diseases (has_clinical_term)."""
    t = _FIGURATIVE_CLINICAL_RE.sub(" ", (title or "") + " " + (summary or ""))
    return (_health_relevant(title, summary) or bool(_REL_HEALTH_TITLE_RE.search(t))
            or bool(_REL_HEALTH_OPS_RE.search(t)) or bool(_EHR_VENDOR_RE.search(t)))


_HYPHENS_RE = re.compile("[-\u2010\u2011\u2012\u2013]")       # 2.81: typographic hyphens too ("machine\u2011learning")
BASIS_TITLE_ONLY = "title only \u2014 not gated"
_GATE_RECORD_TYPES = ("Journal / evidence", "Preprint / research", "Trial registry")


def relevance_basis(i):
    """2.81: the text the relevance gate judged the item on (export column). A journal, preprint or registry item in
    Clinical evidence or HEOR & HTA whose abstract or description the build does not hold is not judged: it stays."""
    if i.get("layer", "") in HEALTH_SYSTEM_LAYERS and i.get("layer") not in AI_GATED_HEALTH_LAYERS:
        return "not applied in this domain"
    if has_role(i, "ai_native"):
        return "AI-only source"
    st = i.get("stype") or source_type(i)
    if i.get("_text"):
        if i.get("_text_via"):                                                   # 2.84: abstract lookup
            return f"abstract via {i['_text_via']}"
        return "title and registry record" if st == "Trial registry" else "title, full abstract and keywords"
    if st in _GATE_RECORD_TYPES and i.get("layer") in AI_GATED_HEALTH_LAYERS:
        return BASIS_TITLE_ONLY
    return "title and short summary"


# 2.84: abstract lookup for a journal or preprint item the build holds by its title only. DOI → Crossref's abstract →
# PubMed (by DOI) → the article page's description. Polite (one request a second, the monitor's own User-Agent), cached
# by DOI; a lookup that fails leaves the item as it was (title only — not gated: it stays).
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>?#]+)", re.I)
ABSTRACT_RETRY_DAYS = 3                  # a DOI with no abstract anywhere is asked again after 3 days
# the content runs to the matching quote, so an apostrophe inside a double-quoted description does not end it
_DESC_META_RE = re.compile(r'<meta\s+[^>]*?(?:name|property)\s*=\s*["\'](?:citation_abstract|dc\.description|description'
                           r'|og:description)["\'][^>]*?content\s*=\s*(?P<q>["\'])(?P<c>.*?)(?P=q)', re.I | re.S)
_DESC_META_RE2 = re.compile(r'<meta\s+[^>]*?content\s*=\s*(?P<q>["\'])(?P<c>.*?)(?P=q)[^>]*?(?:name|property)\s*=\s*["\']'
                            r'(?:citation_abstract|dc\.description|description|og:description)["\']', re.I | re.S)
_WORD5_RE = re.compile(r"[a-z]{5,}")


def item_doi(i):
    """2.84: the item's DOI: its doi field, a DOI in its link (doi.org, bioRxiv, medRxiv), an npj / Nature article link,
    or "doi:" in its summary; '' when there is none."""
    if (i.get("doi") or "").startswith("10."):
        return i["doi"].strip()
    url = i.get("url", "") or ""
    m = _DOI_RE.search(url)
    if m:
        return m.group(1).rstrip(".,;)")
    m = re.search(r"nature\.com/articles/(s\d{5}-\d{3}-\d{5}-[0-9a-z])", url, re.I)
    if m:
        return "10.1038/" + m.group(1)
    m = re.search(r"\bdoi:\s*(10\.\d{4,9}/\S+)", i.get("summary", "") or "", re.I)
    return m.group(1).rstrip(".,;)") if m else ""


def _plain_abstract(text):
    t = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    t = re.sub(r"\s+", " ", t).strip()
    return re.sub(r"^(?:abstract|summary)\s*[:.]?\s+", "", t, flags=re.I)


def _page_description(page, title):
    """The article page's own description, when it reads as this article's: 100 characters or more, sharing two words
    of five letters or more with the title (a site-wide description does not)."""
    tw = set(_WORD5_RE.findall((title or "").lower()))
    for rx in (_DESC_META_RE, _DESC_META_RE2):
        for m in rx.finditer(page or ""):
            d = _plain_abstract(m.group("c"))
            if len(d) >= 100 and len(tw & set(_WORD5_RE.findall(d.lower()))) >= 2:
                return d
    return ""


def _default_get(url, params=None, **kw):
    import requests
    hdr = PAGE_HEADERS if not ("api.crossref.org" in url or "eutils" in url) else UA
    return requests.get(url, params=params, headers=hdr, timeout=20, allow_redirects=True)


def _lookup_abstract(doi, it, get, sleep):
    """(text, via) or ('', '')."""
    try:
        r = get(f"https://api.crossref.org/works/{doi}")
        if r.ok:
            a = _plain_abstract(((r.json() or {}).get("message") or {}).get("abstract", ""))
            if len(a) >= 40:
                return a, "Crossref"
    except Exception:
        pass
    sleep(1)
    try:
        r = get("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
                params={"db": "pubmed", "term": f"{doi}[doi]", "retmode": "json"})
        ids = (r.json() or {}).get("esearchresult", {}).get("idlist", []) if r.ok else []
        if len(ids) == 1:
            sleep(1)
            r = get("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
                    params={"db": "pubmed", "id": ids[0], "rettype": "abstract", "retmode": "xml"})
            a = (_parse_pubmed_xml(r.content).get(ids[0]) or {}).get("abstract", "") if r.ok else ""
            if len(a) >= 40:
                return a, "PubMed"
    except Exception:
        pass
    sleep(1)
    try:
        u = it.get("url", "") or ""
        page_url = u if u.startswith("http") and not re.search(r"news\.google\.|pubmed\.ncbi", u) else f"https://doi.org/{doi}"
        r = get(page_url)
        d = _page_description(r.text, it.get("title", "")) if r.ok else ""
        if d:
            return d, "publisher"
    except Exception:
        pass
    return "", ""


# 2.87: an item without a DOI: PubMed by its PMID (a PubMed link), else by its exact title
_PMID_RE = re.compile(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d{4,9})\b|ncbi\.nlm\.nih\.gov/pubmed/(\d{4,9})\b", re.I)
TITLE_LOOKUP_MIN_WORDS = 5               # a shorter title ("Editorial", "AI in medicine") can be another paper's


def item_pmid(i):
    m = _PMID_RE.search(i.get("url", "") or "")
    return (m.group(1) or m.group(2)) if m else ""


def _title_key(t):
    """A title for an exact comparison: letters and digits only, lower case, accents folded."""
    t = unicodedata.normalize("NFKD", html.unescape(t or "")).lower()
    return " ".join(re.findall(r"[^\W_]+", "".join(c for c in t if not unicodedata.combining(c))))


def _record_doi(i):
    """The item's DOI, else the one its PubMed record carries."""
    return item_doi(i) or (i.get("_doi") or "").strip()


def abstract_key(i):
    """The identifier an abstract is looked up by, as a cache key: DOI, else PMID, else the whole title; '' for none (a
    title cut by its source, or too short to be one paper's)."""
    doi, pmid = _record_doi(i), item_pmid(i)
    if doi or pmid:
        return "abs:" + (doi.lower() or "pmid:" + pmid)
    t = (i.get("title", "") or "").strip()
    key = _title_key(t)
    if t.endswith(("\u2026", "...")) or len(key.split()) < TITLE_LOOKUP_MIN_WORDS:
        return ""
    return "abs:title:" + key


def _lookup_pubmed(it, get, sleep):
    """(abstract, 'PubMed') by PMID or exact title, or ('', ''). A title search counts only when exactly one record has
    the same title. A record without an abstract gives its DOI, which is then looked up as any other."""
    base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
    pmid, want = item_pmid(it), _title_key(it.get("title", ""))
    try:
        ids = [pmid] if pmid else []
        if not ids:
            r = get(f"{base}/esearch.fcgi", params={"db": "pubmed", "retmode": "json", "retmax": 5, "term": f'"{want}"[Title]'})
            ids = (r.json() or {}).get("esearchresult", {}).get("idlist", []) if r.ok else []
            if not ids:
                return "", ""
            sleep(1)
        r = get(f"{base}/efetch.fcgi", params={"db": "pubmed", "id": ",".join(ids), "rettype": "abstract", "retmode": "xml"})
        recs = _parse_pubmed_xml(r.content) if r.ok else {}
        hits = [v for k, v in recs.items() if (k == pmid if pmid else _title_key(v["title"]) == want)]
        if len(hits) == 1 and len(hits[0]["abstract"]) >= 40:
            return hits[0]["abstract"], "PubMed"
        if len(hits) == 1 and hits[0]["doi"]:
            sleep(1)
            return _lookup_abstract(hits[0]["doi"], it, get, sleep)
    except Exception:
        pass
    return "", ""


def attach_abstracts(items, cache, get=None, sleep=None, now=None):
    """2.84: for each journal or preprint item the relevance gate would read by its title only, look up the abstract by
    DOI (2.87: without one, on PubMed by PMID or exact title) and hold it as the text the gate reads (`_text`,
    `_text_via`). Returns counts for the build log. Fails open."""
    get, sleep = get or _default_get, sleep or time.sleep
    now = now or datetime.now(timezone.utc)
    stats = {"candidates": 0, "found": 0}
    asked = False
    for it in items:
        if relevance_basis(it) != BASIS_TITLE_ONLY or (it.get("stype") or source_type(it)) == "Trial registry":
            continue
        doi, key = _record_doi(it), abstract_key(it)
        if not key:
            continue
        stats["candidates"] += 1
        hit = cache.get(key) or {}
        fresh = hit.get("text") or (hit.get("seen", "") >= (now - timedelta(days=ABSTRACT_RETRY_DAYS)).isoformat())
        if not fresh:
            if asked:
                sleep(1)
            text, via = _lookup_abstract(doi, it, get, sleep) if doi else _lookup_pubmed(it, get, sleep)
            asked = True
            hit = {"seen": now.isoformat(), "text": text, "via": via}
            cache[key] = hit
        if hit.get("text"):
            it["_text"], it["_text_via"] = hit["text"], hit["via"]
            stats["found"] += 1
            stats[hit["via"]] = stats.get(hit["via"], 0) + 1
    return stats


def relevance_text(i):
    """2.81: the text the relevance gate reads besides the title: the published summary, the uncut abstract or registry
    text the build holds (`_text`), and the indexed keywords and MeSH terms. A trial sponsor's name is left out."""
    s = i.get("summary", "") or ""
    if i.get("sponsor"):
        s = s.replace(i["sponsor"], " ")
    return " ; ".join(x for x in [s, i.get("_text") or "", *(i.get("keywords") or []), *(i.get("mesh") or [])] if x)


def has_tech_signal(i):
    """2.80: an AI term, AI method or paired "algorithm" in the title, summary, full abstract or keywords (2.81:
    relevance_text), or an AI-native source (arXiv, NEJM AI). 2.83: a named digital-health pathway (DiGA, digital
    therapeutics, PECAN, FDA's TEMPO pilot) is not a technology signal."""
    if names_ai(i.get("title", ""), relevance_text(i)):
        return True
    return has_role(i, "ai_native")


def is_dtx_without_ai(i):
    """2.83: the title is about a digital therapeutic or DiGA and nothing the gate reads has an AI term. A journal,
    preprint or registry item whose abstract the build does not hold is not judged on its title (relevance_basis)."""
    if not _DTX_SUBJECT_RE.search(_HYPHENS_RE.sub(" ", (i.get("title", "") or "").lower())):
        return False
    if relevance_basis(i) == BASIS_TITLE_ONLY:
        return False
    return not has_tech_signal(i)


def adjacent_reason(i, title_only=False):
    """2.80: why an item is Adjacent AI, or '' when it is not. Research and Industry items take every test. 2.81: a
    Clinical evidence or HEOR & HTA item needs the technology signal too (health without AI), only when the build
    holds its abstract or description (relevance_basis). 2.83: in every domain, Regulation
    and Market access included, an item about a digital therapeutic or DiGA with no AI term is out ("digital
    therapeutic without AI"); otherwise Regulatory and Market access items are never Adjacent AI.
    'health without AI': no AI term (digital health counts only with one); 'AI without health': no health term;
    'basic biology': a title about proteins, genes or cells with no health term.
    2.86: a Clinical evidence item must be human health: 'not human health' (is_non_human_subject) or 'AI without health'
    (clinical_without_health).
    With title_only (a graded gold row that stores no summary text) only the title-decidable test runs: the absence of
    an AI or a health signal cannot be read from a title alone."""
    layer = i.get("layer", "")
    if not title_only and is_dtx_without_ai(i):
        return DTX_WITHOUT_AI
    if layer not in ("regulation", "access") and is_materials_without_health(i.get("title", "")):
        return MATERIALS_WITHOUT_HEALTH                                               # 2.85
    if layer == "clinical" and is_non_human_subject(i.get("title", "")):
        return NOT_HUMAN_HEALTH                                                       # 2.86
    if layer == "clinical" and not title_only and has_tech_signal(i) and clinical_without_health(i):
        return "AI without health"                                                    # 2.86
    if layer in AI_GATED_HEALTH_LAYERS:
        if title_only or has_tech_signal(i) or relevance_basis(i) == BASIS_TITLE_ONLY:
            return ""
        return "health without AI"
    if layer in HEALTH_SYSTEM_LAYERS:
        return ""
    title, summary = i.get("title", "") or "", relevance_text(i)
    if not title_only and not has_tech_signal(i):
        return "health without AI"
    if not title_only and not has_health_signal(title, summary):
        return "AI without health"
    if (_REL_BASIC_BIO_TITLE_RE.search(title.replace("-", " ")) and not _REL_HEALTH_TITLE_RE.search(title)):
        return "basic biology"
    return ""


def graded_adjacent_reason(raw, stage, summary="", title_only=False):
    """2.80: the relevance gate for a graded row (the gold grader and tests): the row classified to `stage`, read
    with the summary text it stores; '' when it is published."""
    if not stage or stage == "(excluded)":
        return ""
    # the stored signal terms stand for the abstract the build reads
    return adjacent_reason(dict(raw, layer=stage, summary=summary or "", _text=summary or ""), title_only=title_only)


def is_adjacent(i):
    """2.80: Adjacent AI items are not published: not on any page, in no count, featured slot, RSS feed or export.
    They stay in the private detection log."""
    return bool(adjacent_reason(i))


def split_adjacent(items):
    """(published, adjacent): the relevance gate of 2.80, applied after the refiner chain and deduplication."""
    pub, adj = [], []
    for i in items:
        (adj if is_adjacent(i) else pub).append(i)
    return pub, adj


def healthcare_relevance(i):
    """Direct clinical / Healthcare operations / Biomedical research / Adjacent AI / General AI.
    2.80: Adjacent AI is decided by adjacent_reason (health without AI, AI without health, basic biology). A Research or
    Industry item with both signals and no more specific match is Direct clinical (Research) or Healthcare operations
    (Industry)."""
    t = (i.get("title", "") + " " + i.get("summary", "")).lower().replace("-", " ")
    layer = i.get("layer", "")
    if is_adjacent(i):
        return ADJACENT_AI
    if _REL_OPS.search(t):
        return "Healthcare operations"
    if _REL_BIO.search(t):
        return "Biomedical research"
    if _REL_CLIN.search(t):
        return "Direct clinical"
    # a health-system-stage item is Direct clinical by default — checked BEFORE the 'adjacent'
    # net, so a clinical model that merely says 'agentic'/'foundation model' isn't demoted.
    if layer in HEALTH_SYSTEM_LAYERS:
        return "Direct clinical"
    return "Healthcare operations" if layer == "industry" else "Direct clinical"


# --- AI-modality metadata ----------------------------------------------------
# WHAT KIND of AI the item is about. Deterministic; blank when no clear signal (policy/funding
# items often have none — better empty than guessed). Ordered most-specific first.
_MOD_DTX = re.compile(r"digital (behavio(u)?ral )?therapeutic|\bdiga\b|prescription digital|\bdtx\b|serious game")
_MOD_IMG = re.compile(r"imaging|radiolog|echocard|colonoscop|endoscop|mammograph|\bmri\b|x ray|ultrasound"
                      r"|retinal|dermatolog|histopath|pathology|computer vision|vision language|optical diagnos"
                      r"|\bcadx\b|neuroimaging")
_MOD_LLM = re.compile(r"large language model|\bllm\b|generative|chatbot|foundation model|\bgpt\b"
                      r"|ambient (voice|scribe|documentation)|\bscribe|natural language|clinical dialogue"
                      r"|conversational|\bnlp\b")
_MOD_CDS = re.compile(r"decision support|\bcds\b|risk model|risk stratif|\bpredict|early warning|\btriage\b"
                      r"|clinical alert|prognostic|screening|risk detection|early detection|risk assessment")
_MOD_ROBO = re.compile(r"\brobot|telesurgery")
_MOD_MON = re.compile(r"wearable|remote monitoring|continuous glucose|\bcgm\b|smart home|biosensor|\bsensor"
                      r"|remote patient")
_MOD_DRUG = re.compile(r"drug discovery|drug design|target identification|small molecule"
                       r"|protein (structure|folding|design)|molecular")
_MOD_PRED = re.compile(r"machine learning|deep learning|predictive analytic|classification|neural network|\balgorithm")


def ai_modality(i):
    t = (i.get("title", "") + " " + i.get("summary", "")).lower().replace("-", " ")
    for rx, lab in ((_MOD_DTX, "Digital therapeutic"), (_MOD_IMG, "Imaging AI"),
                    (_MOD_LLM, "Generative AI / LLM"), (_MOD_CDS, "Clinical decision support"),
                    (_MOD_ROBO, "Robotics"), (_MOD_MON, "Remote monitoring"),
                    (_MOD_DRUG, "Drug discovery AI"), (_MOD_PRED, "Predictive ML")):
        if rx.search(t):
            return lab
    return ""


# --- evidence-maturity (Phase 2) ---------------------------------------------
# A 0–4 evidence-maturity level for evidence-bearing items (research / clinical / HEOR): how far the
# evidence has matured, from model discovery to real-world use. Deterministic — from the evidence
# type plus a prospective/retrospective keyword check. Blank for policy/market items, where the
# concept doesn't apply. Descriptive ordering aid, never a quality judgement of the work.
# label is a SHORT descriptive term shown on the card (the numeric level lives in the export)
_MATURITY_ETYPE = {
    "Real-world evidence": (4, "Real-world"),
    "RCT": (3, "Randomised"),
    "Meta-analysis": (3, "Synthesis"),
    "Systematic review": (2, "Synthesis"),
    "Trial registry": (2, "Trial registration"),   # 2.76: no results yet; its own bar
    "Study protocol": (2, "Prospective"),
    "Economic evaluation": (2, "Economic model"),
    "Budget impact": (2, "Economic model"),
    "HTA report": (2, "HTA"),
    "Value framework": (2, "Value"),
    "Methodology": (1, "Methodology"),
    "HEOR / value": (2, "Value evidence"),
    "Preprint": (0, "Discovery"),          # stored value; displayed "Preprint / early research" (DESIGN_DISPLAY)
}
_MATURITY_LEVELS = {0: "Discovery", 1: "Retrospective validation", 2: "Prospective evaluation",
                    3: "Randomised / synthesis", 4: "Real-world evidence"}


# The stored study-design / maturity labels (the facet's vocabulary; exports keep these values).
DESIGN_ORDER = ["Discovery", "Retrospective", "Prospective", "Randomised", "Real-world", "Synthesis",
                "Economic model", "HTA", "Value", "Value evidence", "Methodology", "Trial registration", "Not stated"]
DESIGN_NOT_STATED_VALUE, DESIGN_NOT_STATED_LABEL = "not_stated", "Not stated"   # 2.74: stored value and label
# Display only (2026-12-16): the stored "Discovery" reads "Preprint / early research" on every page; the stored
# "Not stated" (2.74) reads "Design not stated". One display label per item, used by the item facet, the Evidence
# Design filter and the study-design breakdown alike.
DESIGN_DISPLAY = {"Discovery": "Preprint, not peer-reviewed", "Not stated": "Design not stated in title or summary",
                  "Trial registration": "Trial registration, no results"}
DESIGN_CAPTION = "From titles and metadata; not an appraisal of evidence quality."
# 2.74: a study that names no design is stored as not_stated ("Not stated"), shown as "Design not stated".
DESIGN_NOT_STATED = DESIGN_DISPLAY["Not stated"]
# A2 and Methods share the definition; Methods adds how it is stored and what a preprint or a registration shows
DESIGN_NOT_STATED_DEF = ("\u201cDesign not stated in title or summary\u201d: no design the rules recognise in the title, "
                         "the short summary or the indexed publication type.")
DESIGN_NOT_STATED_NOTE = (DESIGN_NOT_STATED_DEF + " It is stored as not_stated. A preprint or a trial registration keeps "
                          "its own design where one is stated; that it is a preprint or a registration is its record "
                          "status.")
DESIGN_DISPLAY_ORDER = [DESIGN_DISPLAY.get(l, l) for l in DESIGN_ORDER]   # the maturity facet's labels


def _design_display_order():
    """2.77: the study-design labels in display order (A2, the Design filter)."""
    return [STUDY_DESIGN_LABEL[d] for d in STUDY_DESIGNS + ("not_stated",)]


# 2.77: study design from structured metadata. Publication type (NLM, PubMed items) > title / metadata rules >
# "Design not stated in title or summary". 2.78: a preprint or a trial registration is a record status
# (record_status), not a design: it keeps its own design where one is identified.
STUDY_DESIGNS = ("rct", "prospective", "retrospective", "diagnostic_accuracy", "external_validation", "real_world",
                 "systematic_review", "meta_analysis", "economic_evaluation")
STUDY_DESIGN_LABEL = {"rct": "RCT", "prospective": "Prospective", "retrospective": "Retrospective",
                      "diagnostic_accuracy": "Diagnostic accuracy", "external_validation": "External validation",
                      "real_world": "Real-world", "systematic_review": "Systematic review",
                      "meta_analysis": "Meta-analysis", "economic_evaluation": "Economic evaluation",
                      "not_stated": DESIGN_NOT_STATED}
STUDY_DESIGN_DEF = {
    "rct": "participants randomly allocated to the AI intervention or a comparator.",
    "prospective": "participants or data followed forward from the start of the study, including trials that are not "
                   "randomised.",
    "retrospective": "existing records or images analysed after the fact.",
    "diagnostic_accuracy": "the tool's sensitivity, specificity or diagnostic performance against a reference "
                           "standard.",
    "external_validation": "a model or tool tested on data from outside its development setting (or indexed as a "
                           "validation study).",
    "real_world": "use in routine practice, registries or observational data rather than a controlled study.",
    "systematic_review": "a structured, reproducible search and appraisal of published studies.",
    "meta_analysis": "a statistical pooling of results across studies.",
    "economic_evaluation": "costs and outcomes compared (cost-effectiveness, cost-utility, budget impact, resource use).",
}
DESIGN_SOURCES = ("pubtype", "title rule", "none")
# study design applies to Clinical evidence and Research items only; every other domain exports "not applicable"
# and shows no design label (HEOR & HTA items show their subtype instead)
STUDY_DESIGN_NA = "not applicable"
STUDY_DESIGN_LAYERS = ("research", "clinical")
# publication type -> design, in order of precedence (the first that applies is the primary design)
_PT_DESIGN = (("meta-analysis", "meta_analysis"), ("systematic review", "systematic_review"),
              ("randomized controlled trial", "rct"), ("equivalence trial", "rct"),
              ("validation study", "external_validation"),
              ("clinical trial", "prospective"), ("controlled clinical trial", "prospective"),
              ("pragmatic clinical trial", "prospective"), ("observational study", "observational"))
# title / metadata rules, in order of precedence
_SD_TEXT = (("meta_analysis", re.compile(r"meta.?analys")),
            ("systematic_review", re.compile(r"systematic (?:literature )?review")),
            ("rct", re.compile(r"randomi[sz]ed (?:controlled |clinical )?trial|\brct\b")),
            ("external_validation", re.compile(r"external(?:ly)? validat|independent validation"
                                               r"|multi.?(?:centre|center|site) validation")),
            ("diagnostic_accuracy", re.compile(r"diagnostic (?:accuracy|performance)|sensitivity and specificity"
                                               r"|(?:positive|negative) predictive value")),
            ("prospective", re.compile(r"\bprospective")),
            ("retrospective", re.compile(r"\bretrospective")),
            ("real_world", re.compile(r"real.world|\bobservational\b|registry.based|\brwe\b"
                                      r"|claims data|\bdeployed\b|routine (?:clinical )?(?:care|practice)"
                                      r"|longitudinal study|service evaluation|following the introduction")),
            ("economic_evaluation", re.compile(r"cost.?effective|cost.?util|budget.?impact|cost.?model"
                                               r"|resource (?:use|utili[sz]ation)|economic evaluation")))
_SD_ETYPE = {"Meta-analysis": "meta_analysis", "Systematic review": "systematic_review", "RCT": "rct",
             "Real-world evidence": "real_world", "Economic evaluation": "economic_evaluation",
             "Budget impact": "economic_evaluation", "Study protocol": "prospective"}
# evidence types that are not studies: no design (an HTA report, a value framework, an opinion, a methods paper)
# (a news report of a study keeps the design its title names, as in 2.76)
_SD_NONSTUDY_ET = {"Commentary", "HTA report", "Value framework", "HTA perspective", "Methodology", "Market access",
                   "Legal / litigation", "Professional-body guidance", "Regulatory guidance"}


def study_design(i):
    """(primary design, secondary design tags, design source) for a Clinical evidence or Research item;
    (STUDY_DESIGN_NA, [], "none") for every other domain; (None, [], "none") for an evidence item that is not a
    study. Source: "pubtype" (the NLM publication type decided it), "title rule" (title,
    summary, evidence type or provenance), "none" (no design identified: "not_stated")."""
    if i.get("layer", "") not in STUDY_DESIGN_LAYERS:
        return STUDY_DESIGN_NA, [], "none"
    if i.get("body_news_only"):
        return None, [], "none"
    et = i.get("etype") or classify_evidence(i)[0]
    st = i.get("stype") or source_type(i)
    pt = i.get("pubtype") or []
    pt = [str(x).lower() for x in (pt if isinstance(pt, list) else [pt])]
    t = (i.get("title", "") + " " + i.get("summary", "")).lower().replace("-", " ")
    text = [v for v, rx in _SD_TEXT if rx.search(t)]
    if et in _SD_ETYPE and _SD_ETYPE[et] not in text:
        if et == "Study protocol":                 # a protocol names its own design; prospective only if none
            if not text:
                text.append(_SD_ETYPE[et])
        else:
            text.insert(0, _SD_ETYPE[et])
    # 2.78: a preprint or a trial registration is read like any other study (its record status is separate)
    if et in _SD_NONSTUDY_ET and not any(p in pt for p, _d in _PT_DESIGN):
        return None, [], "none"
    from_pt = []
    for p, d in _PT_DESIGN:
        if p in pt:
            if d == "observational":          # prospective / retrospective when the text says so, else real-world
                d = next((x for x in ("prospective", "retrospective") if x in text), "real_world")
            if d not in from_pt:
                from_pt.append(d)
    if from_pt:
        primary = from_pt[0]
        return primary, [d for d in from_pt[1:] + text if d != primary and d in STUDY_DESIGNS
                         and d not in from_pt[:1]], "pubtype"
    if text:
        return text[0], [d for d in dict.fromkeys(text[1:]) if d != text[0]], "title rule"
    return "not_stated", [], "none"


# 2.78: record status, what kind of record an item is (separate from its study design). Read from provenance and
# the indexed publication type: a trial registry record; a preprint; a conference abstract (indexed as a congress
# or meeting abstract, or titled as an abstract supplement or proceedings); a journal-indexed article (2.79:
# a journal or bibliographic-database item that is not an editorial, comment, letter, news item,
# erratum or retraction notice); otherwise other (news, press, an official document, a web page). The rules do not
# verify peer review.
RECORD_STATUSES = ("journal-indexed article", "preprint", "trial registry record", "conference abstract", "other")
RECORD_STATUS_LABEL = {"journal-indexed article": "Journal-indexed article", "preprint": "Preprint (not peer-reviewed)",
                       "trial registry record": "Trial registry record", "conference abstract": "Conference abstract",
                       "other": "Other"}
RECORD_STATUS_DEF = {
    "journal-indexed article": "indexed as a journal article in a bibliographic database; peer-review status is not "
                       "independently verified.",
    "preprint": "posted on a preprint server; not yet peer-reviewed.",
    "trial registry record": "a trial registration; it reports a planned or ongoing study, not its results.",
    "conference abstract": "indexed as a congress or meeting abstract, or titled as an abstract supplement or "
                           "conference proceedings.",
    "other": "any other record: news and press, official documents and web pages.",
}
# record statuses a card shows next to the design (a journal-indexed article and "other" show none)
RECORD_STATUS_CARD = ("preprint", "trial registry record", "conference abstract")
_RS_ABSTRACT_PT = ("congress", "meeting abstract")
_RS_ABSTRACT_RX = re.compile(r"^abstract supplement|^abstracts?\b|\bproceedings of\b"
                             r"|\b(?:conference|congress|meeting) abstracts?\b")
_RS_NOT_ARTICLE_PT = ("editorial", "comment", "letter", "news", "newspaper article", "published erratum",
                      "retraction of publication", "expression of concern", "interview", "biography", "portrait")
_RS_NOT_ARTICLE_RX = re.compile(r"^(?:conference|meeting) report\b|^(?:erratum|corrigendum|correction|retraction)\b")


def record_status(i):
    """2.78: what kind of record the item is: one of RECORD_STATUSES (every item has one)."""
    st = i.get("stype") or source_type(i)
    et = i.get("etype") or classify_evidence(i)[0]
    pt = i.get("pubtype") or []
    pt = [str(x).lower() for x in (pt if isinstance(pt, list) else [pt])]
    if st == "Trial registry" or et == "Trial registry":
        return "trial registry record"
    if st == "Preprint / research" or et == "Preprint" or "preprint" in pt:
        return "preprint"
    if st != "Journal / evidence":
        return "other"
    t = (i.get("title", "") or "").strip().lower()
    if any(p in pt for p in _RS_ABSTRACT_PT) or _RS_ABSTRACT_RX.search(t):
        return "conference abstract"
    if any(p in pt for p in _RS_NOT_ARTICLE_PT) or _RS_NOT_ARTICLE_RX.search(t) or et == "Commentary":
        return "other"
    return "journal-indexed article"


def _sd_of(i):
    return (i["study_design"], i.get("design_tags") or [], i.get("design_source") or "none") \
        if "study_design" in i else study_design(i)


# 2026-12-17: the Methods source examples, grouped by type; a body sits in the group of its main function (BODY_ROLE).
METHODS_SOURCE_GROUPS = (
    ("Regulators", ("FDA (openFDA)", "EMA", "MHRA", "PMDA", "NMPA", "Health Canada", "Swissmedic", "TGA", "MFDS",
                    "SFDA", "ANVISA", "COFEPRIS")),
    ("HTA bodies", ("NICE", "IQWiG", "HAS", "CADTH", "PBAC", "MSAC", "TLV", "Zorginstituut", "HITAP", "ACE",
                    "CONITEC")),
    ("Payers", ("CMS", "G-BA", "HIRA", "AIFA")),
    ("Registries", ("ClinicalTrials.gov", "EU CTR (EudraCT)")),
    ("Journals and databases", ("PubMed (E-utilities)", "US Federal Register", "NEJM AI", "Lancet Digital Health",
                                "Nature Medicine", "JAMIA", "Value in Health", "PharmacoEconomics", "medRxiv",
                                "arXiv (cs.AI / cs.LG / cs.CL)")),
    ("News", ("STAT", "Fierce", "MedTech Dive", "MassDevice", "AI lab blogs; standards news")),
)


# 2026-12-20: shown under the examples (the same sentence as README and SOURCES.md)
METHODS_SOURCE_NOTE = ("Many bodies outside the US and UK, and US commercial payers, are followed through news searches rather "
                       "than their own feeds; the Coverage page shows which.")


def methods_source_groups_html():
    note = html.escape(METHODS_SOURCE_NOTE).replace("Coverage page", '<a href="coverage.html">Coverage page</a>')
    return ("\n  ".join(f'<details class="faqi"><summary>{html.escape(g)}</summary>{html.escape(", ".join(ns))}</details>'
                        for g, ns in METHODS_SOURCE_GROUPS) + f'\n  <p class="abt" id="source-note">{note}</p>')


def study_design_methods_html():
    """Methods -> Classification: the study-design set, one line each, and the precedence rule (2.77); record status
    and what evidence maturity 0 means (2.78)."""
    return ('<h3 class="m-h">Study design</h3><p class="abt">Study design applies to Clinical evidence and '
            'Research items only. Items in other domains carry no design label (export: “not applicable”); HEOR '
            '&amp; HTA items carry their subtype instead. Precedence: the publication type indexed with a journal '
            'article (where the source provides one) decides first; then title and metadata rules; otherwise '
            f'“{html.escape(DESIGN_NOT_STATED)}”. An item fitting two designs has a primary design and '
            'secondary tags (export columns study_design, design_tags, design_source). A preprint or a trial '
            'registration keeps its own design where one is identified.</p><ul class="principles">'
            + "".join(f'<li><b>{html.escape(STUDY_DESIGN_LABEL[d])}.</b> {html.escape(STUDY_DESIGN_DEF[d])}</li>'
                      for d in STUDY_DESIGNS) + '</ul>'
            + '<h3 class="m-h" id="record-status">Record status</h3><p class="abt">What kind of record an item is, '
            'separate from its study design (export column record_status). Every item has one; it is read from the '
            'source and the indexed publication type.</p><ul class="principles">'
            + "".join(f'<li><b>{html.escape(RECORD_STATUS_LABEL[r])}:</b> {html.escape(RECORD_STATUS_DEF[r])}</li>'
                      for r in RECORD_STATUSES) + '</ul>'
            + f'<p class="abt" id="maturity">{html.escape(MATURITY_ZERO_NOTE)}</p>')


# 2.78: evidence maturity 0 is publication status, not research value
MATURITY_ZERO_NOTE = ("Evidence maturity (export column evidence_maturity, 0\u20134) orders evidence items by how far "
                      "the evidence has developed. Level 0 marks a preprint: it records publication status (not yet "
                      "peer-reviewed), not the research value of the work.")


def design_display(i):
    """The study-design label shown for an item (2.77: the study design facet); "Unknown" (no label) outside
    Clinical evidence and Research and for items that are not studies."""
    d = _sd_of(i)[0]
    return STUDY_DESIGN_LABEL.get(d, "Unknown") if d and d != STUDY_DESIGN_NA else "Unknown"


def event_designs(items):
    """{(stage, event key): display label}: each event in a stage reads the label of its primary report (else its
    first report in that stage), so the Maturity filter and the breakdown count the same events."""
    rep = {}
    for i in items:
        k = (i.get("layer"), i.get("cluster_id") or ("ev-" + str(i.get("id", ""))))
        if k not in rep or (i.get("is_primary", True) and not rep[k].get("is_primary", True)):
            rep[k] = i
    return {k: design_display(i) for k, i in rep.items()}


def assign_designs(items):
    """Set each item's display `design` (page only): its event's label, "" when that is Unknown."""
    ed = event_designs(items)
    for i in items:
        lab = ed[(i.get("layer"), i.get("cluster_id") or ("ev-" + str(i.get("id", ""))))]
        i["design"] = "" if lab == "Unknown" else lab
    return items


def clinical_design_counts(items):
    """{stored study-design label: events} for the Clinical evidence stage (the private history row, 2.74)."""
    from collections import Counter
    rep = {}
    for i in items:
        if i.get("layer") != "clinical":
            continue
        k = i.get("cluster_id") or ("ev-" + str(i.get("id", "")))
        if k not in rep or (i.get("is_primary", True) and not rep[k].get("is_primary", True)):
            rep[k] = i
    return dict(Counter((i.get("maturity_lab") if "maturity_lab" in i else evidence_maturity(i)[1]) or "Unknown"
                        for i in rep.values()))


# record status nouns (singular, plural), for the design-not-identified breakdown
RECORD_STATUS_NOUN = {"journal-indexed article": ("journal-indexed article", "journal-indexed articles"),
                      "preprint": ("preprint", "preprints"),
                      "trial registry record": ("trial registry record", "trial registry records"),
                      "conference abstract": ("conference abstract", "conference abstracts"),
                      "other": ("other record", "other records")}


def _clinical_event_reps(items):
    """{event key: the report that speaks for it} for the Clinical evidence stage: its primary report, else its
    first (as event_designs and the record-status breakdown)."""
    rep = {}
    for i in items:
        if i.get("layer") != "clinical":
            continue
        k = i.get("cluster_id") or ("ev-" + str(i.get("id", "")))
        if k not in rep or (i.get("is_primary", True) and not rep[k].get("is_primary", True)):
            rep[k] = i
    return rep


def design_not_identified_by_status(items):
    """[(record status, events)]: the clinical evidence developments with no design stated, by the record status
    of the same report; the parts sum to the design-not-identified count."""
    from collections import Counter
    c = Counter(x.get("record_status") or record_status(x) for x in _clinical_event_reps(items).values()
                if design_display(x) == DESIGN_NOT_STATED)
    return [(r, c[r]) for r in RECORD_STATUSES if c.get(r)]


def design_not_identified_text(items, total=None):
    """'about two-thirds (30 of 46) with design not stated in title or summary: 14 journal-indexed articles, 10
    preprints, 5 trial registry records, 1 other record' (A2)."""
    parts = design_not_identified_by_status(items)
    d = sum(n for _r, n in parts)
    total = len(_clinical_event_reps(items)) if total is None else total
    out = f"{share_text(d, total)} with design not stated in title or summary"
    return out + (": " + ", ".join(f"{n} {RECORD_STATUS_NOUN[r][n != 1]}" for r, n in parts) if parts else "")


def design_not_identified_short(items, total=None):
    """'about 70% (42 of 60) with design not stated in title or summary' (the Briefing key figure; the record-status
    breakdown is in Analysis A2)."""
    d = sum(n for _r, n in design_not_identified_by_status(items))
    total = len(_clinical_event_reps(items)) if total is None else total
    return f"{share_text(d, total)} with design not stated in title or summary"


def clinical_record_status_breakdown(items):
    """2.78: [(record status label, events)] for the Clinical evidence stage: one count per event, read from its
    primary report (as the study-design breakdown). Every event has a record status."""
    from collections import Counter
    rep = {}
    for i in items:
        if i.get("layer") != "clinical":
            continue
        k = i.get("cluster_id") or ("ev-" + str(i.get("id", "")))
        if k not in rep or (i.get("is_primary", True) and not rep[k].get("is_primary", True)):
            rep[k] = i
    c = Counter(x.get("record_status") or record_status(x) for x in rep.values())
    return [(RECORD_STATUS_LABEL[r], c[r]) for r in RECORD_STATUSES if c.get(r)]


def record_status_reconciliation(covered, total, design_covered=None):
    """The A2 record-status footnote. When study design and record status both cover all developments, the design
    footnote says so for both and this one is empty (one sentence, 2026-12-19)."""
    if covered == total and design_covered == total:
        return ""
    if covered == total:
        return f"Record status covers all {total} clinical evidence developments."
    return f"Record status covers {covered} of {total} clinical evidence developments."


RECORD_STATUS_NOTE = ("Record status is publication status (journal-indexed article, preprint, trial registry record, "
                      "conference abstract or other), not a measure of research value.")


def clinical_design_breakdown(items):
    """[(design label, events)] for the Clinical evidence stage, from the existing maturity facet (2026-12-16). One count
    per event (as the Clinical evidence count), read from its primary report; no design label reads "Unknown"."""
    from collections import Counter
    c = Counter(lab for (stage, _k), lab in event_designs(items).items() if stage == "clinical")
    shown = _design_display_order() + ["Unknown"]
    return [(l, c[l]) for l in shown if c.get(l)] + [(l, n) for l, n in sorted(c.items()) if l not in shown]


def evidence_maturity(i):
    """Return (level 0–4, short label) for evidence items; (None, '') for policy/market items. 2.74: a study whose
    title and summary name no design returns ("not_stated", "Not stated") (was the default (1, "Retrospective"))."""
    if i.get("layer", "") not in ("research", "clinical", "heor"):
        return None, ""
    et = i.get("etype") or classify_evidence(i)[0]
    if et == "Commentary":
        return None, ""
    if et in _MATURITY_ETYPE:
        return _MATURITY_ETYPE[et]
    t = (i.get("title", "") + " " + i.get("summary", "")).lower()
    if "prospective" in t:
        return 2, "Prospective"
    if re.search(r"\bretrospective", t):
        return 1, "Retrospective"
    return DESIGN_NOT_STATED_VALUE, DESIGN_NOT_STATED_LABEL   # 2.74: no stated design (was Retrospective)


# ClinicalTrials.gov country names → the canonical labels used in MACRO / the checks below.
_CTGOV_GEO = {"Korea, Republic of": "South Korea", "Iran, Islamic Republic of": "Iran",
              "Russian Federation": "Russia", "Viet Nam": "Vietnam", "Türkiye": "Turkey",
              "Turkey (Türkiye)": "Turkey", "Türkiye (Turkey)": "Turkey",
              # was "Czech Republic" — not a MACRO key, so every Czech trial lost its region (A-11 audit)
              "Czechia": "Czechia", "Taiwan": "Taiwan", "Hong Kong": "Hong Kong"}


@functools.lru_cache(maxsize=None)
def _geo_key_re(key):
    """2.80: a geography key matches as a whole token, never inside a longer word: "ema " (the EMA) must not match
    the end of a drug name ("CagriSema "), "g-ba" not "learning-based", "india" not "Indiana". A key that starts with a
    letter or digit needs a non-alphanumeric character before it; one that ends with a letter or digit may take a
    demonym ending ("Korean", "Japanese", "Indian") and then needs a non-alphanumeric character after it. An edge that
    is a space or punctuation is unchanged."""
    pat = re.escape(key)
    if key[:1].isalnum():
        pat = r"(?<![a-z0-9])" + pat
    if key[-1:].isalnum():
        pat = pat + r"(?:n|ns|ese|ian|ians|an|ans|i|is)?(?![a-z0-9])"
    return re.compile(pat)


def country_of(i, find_all=False):
    """Best-effort country/jurisdiction for an item. Structured metadata (a trial's location country
    from ClinicalTrials.gov) wins; then unambiguous source substrings; then content; then source name.
    With find_all=True, ignore the single-jurisdiction shortcuts and instead return the LIST of every
    country NAMED IN THE TITLE, ordered by first appearance (used by region_of for multi-region
    headlines like 'Ghana, China …'). Title-only and content-based — never query geography."""
    if not find_all:
        if i.get("geo_country"):
            return i["geo_country"]
    src = i.get("source", "")
    if not find_all:
        if any(k in src for k in ("FDA", "CMS")):
            return "United States"
        if is_nice_source(i):
            return "United Kingdom"
        if "EMA" in src:
            return "European Union"
        if "DiGA" in src:
            return "Germany"
    # content first (most specific); then fall back to the source name — national regulator / HTA /
    # payer sources encode their own geography (e.g. 'Canada — CADTH'), so items get placed even when
    # the headline omits the country. Trade-press / journal source names carry no country token.
    checks = [
        ("United States", ["ntap", "medicare", "medicaid", "510(k)", "de novo", "u.s. food and drug",
                           "unitedhealthcare", "aetna", "cigna", "humana", "elevance", "anthem",
                           "blue cross", "kaiser permanente", "arpa-h", "veterans affairs", "sam.gov"]),
        # Unambiguous country NAMES first, so a story ABOUT a country (in its headline) is placed
        # there even when the body draws a comparison to another market's regulator (audit: a
        # "Bulgaria lags on digital therapeutics" story mentioning Germany's DiGA must be Bulgaria).
        ("Bulgaria", ["bulgaria"]), ("Romania", ["romania"]), ("Greece", ["greece", "greek"]),
        ("Portugal", ["portugal"]), ("Hungary", ["hungary"]), ("Czechia", ["czechia", "czech republic"]),
        ("Germany", ["diga", "bfarm", "g-ba", "nub-"]),
        ("France", ["pecan", "cnedimts", "lppr", "haute autorite"]),
        ("Japan", ["pmda", "japan", "chuikyo", "mhlw"]),
        ("China", ["nmpa", "nhsa", "china"]),
        ("Australia", ["tga", "pbac", "msac", "australia"]),
        ("South Korea", ["mfds", "hira", "neca", "south korea", "korea"]),
        ("India", ["cdsco", "india"]),
        ("Singapore", ["hsa singapore", "singapore", "agency for care effectiveness", "nuhs", "singhealth", "synapxe"]),
        ("Thailand", ["hitap", "thailand", "thai fda"]),
        ("Malaysia", ["malaysia"]),   # B4
        ("Canada", ["cadth", "health canada", "canada"]),
        ("Switzerland", ["swissmedic", "switzerland"]),
        ("Italy", ["aifa", "italy"]),
        ("Sweden", ["tlv", "sweden", "tandvard"]),
        ("Netherlands", ["zorginstituut", "netherlands"]),
        ("Belgium", ["kce", "belgium"]),
        ("Ireland", ["ncpe", "hiqa", "ireland"]),
        ("Poland", ["aotmit", "poland"]),
        ("Spain", ["redets", "aemps", "spain"]),
        ("Norway", ["legemiddelverket", "norway"]),
        ("Finland", ["fimea", "finland"]),
        ("Denmark", ["amgros", "denmark"]),
        ("Austria", ["aihta", "austria", "austrian"]),
        ("Saudi Arabia", ["sfda", "saudi"]),
        ("South Africa", ["sahpra", "south africa"]),
        ("Ghana", ["ghana"]),   # B4
        ("United Arab Emirates", ["uae", "united arab emirates", "mohap", "dubai health", "abu dhabi"]),
        ("Israel", ["israel", "israeli"]),
        ("Brazil", ["anvisa", "conitec", "brazil", "brasil"]),
        ("Mexico", ["cofepris", "mexico"]),
        ("Argentina", ["anmat", "argentina"]),
        ("United Kingdom", ["nice", " nhs", "mhra", "ukca", "early value assessment"]),
        ("European Union", ["ema ", "ce mark", "ce-mark", "eudamed", "european commission", "eu ai act", "joint clinical assessment"]),
    ]
    def _names(text):
        """(position, label) for every MACRO country NAMED in text (word-bounded; A-11 wiring)."""
        out = []
        for label, rx in _COUNTRY_NAME_RES:
            m = rx.search(text)
            if m:
                out.append((m.start(), label))
        return out

    def _match(text):
        for label, keys in checks:
            if any(_geo_key_re(k).search(text) for k in keys):
                return label
        named = _names(text)                   # no institutional/explicit token → first country NAMED
        return min(named)[1] if named else None
    if find_all:
        # every country whose key appears IN THE TITLE, ordered by first appearance; distinct labels.
        title = body_lower(i.get("title", ""))
        hits = list(_names(title))
        for label, keys in checks:
            positions = [m.start() for m in (_geo_key_re(k).search(title) for k in keys) if m]
            if positions:
                hits.append((min(positions), label))
        ordered = []
        for _, label in sorted(hits):
            if label not in ordered:
                ordered.append(label)
        return ordered
    # content wins. Source-name geography is a *native-feed* convenience only (a body's own feed
    # encodes its jurisdiction). It is NEVER applied to Google-News items: a query's country is
    # query_geography, not content_geography — a WHO/global story found via an APAC query is not
    # Asian, and a generic story found via the China query is not Chinese. (audit E9)
    content = _match(body_lower(i.get("title", "") + " " + i.get("summary", "")))
    if content:
        return content
    if i.get("gnews") or "news.google.com" in i.get("url", ""):
        return None
    return _match(src.lower())


# Institutional geography: a named regulator / payer / HTA body or statutory programme unambiguously
# fixes a jurisdiction even in a Google-News headline (e.g. 'Medicare', 'FDA', 'NICE', 'DiGA'). A BARE
# country NAME in a gnews headline does NOT — that is query geography, not content geography (audit E9).
# Body/programme tokens ONLY (never topic words like 'reimbursement'/'coverage', which name no jurisdiction).
_AUTHORITY_GEO_RE = re.compile(
    r"\bntap\b|medicare|medicaid|510\(k\)|de novo|\bfda\b|\bcms\b|\bnice\b|\bnhs\b|\bmhra\b|ukca"
    r"|\bema\b|ce.?mark|eudamed|european commission|\beu ai act\b|\bdiga\b|bfarm|g-ba|\bnub\b"
    r"|pmda|mhlw|chuikyo|nmpa|nhsa|\btga\b|pbac|msac|mfds|hira|\bneca\b|cdsco|hitap|cadth"
    r"|health canada|swissmedic|aifa|\btlv\b|zorginstituut|\bkce\b|ncpe|hiqa|aotmit|redets|aemps"
    r"|fimea|amgros|aihta|sfda|sahpra|anvisa|conitec|cofepris|anmat|haute autorite|cnedimts")


GEO_NOT_SPECIFIED = "not specified"       # 2026-12-17: an item with no country / region in its own content


def region_of(i, institutional_only=False):
    """Macro-region for an item. When the TITLE names 2+ countries in DIFFERENT macro-regions
    (e.g. 'Ghana, China push AI …' → 'Middle East & Africa; Asia-Pacific'), return them '; '-joined
    in first-appearance order — the honest placement for a genuinely cross-region headline, matching
    the boundary-review 'ambiguous geography' flag. Otherwise the single macro-region of country_of();
    single-country items are byte-for-byte unchanged.

    institutional_only=True (used for EXCLUDED / non-event items): a Google-News headline whose only
    geo signal is a bare country name yields no region — an incidental country mention in a non-event
    piece is not a jurisdiction (E9). A named body/programme (Medicare, FDA, NICE…) still anchors it."""
    regions = []
    for label in country_of(i, find_all=True):
        r = MACRO.get(label)
        if r and r not in regions:
            regions.append(r)
    if len(regions) >= 2:
        return "; ".join(regions)
    c = country_of(i) or ""
    region = MACRO.get(c, "") if c else ""
    if institutional_only and region and (i.get("gnews") or "news.google.com" in i.get("url", "")):
        blob = body_lower(i.get("title", "") + " " + i.get("summary", ""))
        if not _AUTHORITY_GEO_RE.search(blob):
            return ""   # bare-country mention in a non-event gnews headline — not content geography
    return region


def _body_role_counts(items, events=False):
    """Count items by named body, split into regulators / HTA bodies / payers / professional (2.71: each body's
    role for the item comes from body_role_for). Distinctive bodies (SAFE_TEXT_BODIES) are also matched in
    title/summary, so APAC/MEA bodies surfacing via standing queries are captured even without a
    dedicated source feed. One body per role per item, to avoid over-counting.
    2.73: with events=True each body counts EVENTS (distinct cluster_id; an unclustered item is its own event)."""
    from collections import Counter
    out = {"regulator": Counter(), "hta": Counter(), "payer": Counter(), "professional": Counter()}
    seen = set()
    for i in items:
        src = i.get("source", "")
        text = (src + " " + i.get("title", "") + " " + i.get("summary", "")).lower()
        matched = set()
        mat = prof = None
        for b in BODY_ROLE:
            if source_is_body(i, b) or (b in SAFE_TEXT_BODIES and re.search(rf"\b{re.escape(b.lower())}\b", text)) \
                    or any(a in text for a in BODY_TEXT_ALIASES.get(b, ())):
                if mat is None:
                    mat = i.get("materiality") or materiality(i)
                role = body_role_for(b, mat)
                if role == "regulator":
                    if prof is None:     # 2.76: a professional body's guidance never counts a regulator
                        prof = (i.get("etype") or classify_evidence(i)[0]) == PROF_GUIDANCE
                    if prof:
                        continue
                if role in matched:
                    continue
                matched.add(role)
                if events:
                    key = (role, b, i.get("cluster_id") or i.get("id"))
                    if key in seen:
                        continue
                    seen.add(key)
                out[role][b] += 1
    return {k: v.most_common() for k, v in out.items()}


def _econ_endpoint(i):
    econ = ("cost", "economic", "utilisation", "utilization", "budget", "resource",
            "length of stay", "quality-adjusted", "qaly", "cost-effective", "resource use")
    return "clinicaltrials" in i["url"] and any(w in i.get("summary", "").lower() for w in econ)


# A genuine regulator DEVICE authorisation of a product — De Novo / 510(k) / PMA / marketing
# authorisation / medical-device licence granted. Used by the Authorisation gate and the FDA feed so a
# real authorisation reported via NEWS (not only the openFDA API) is counted — otherwise the gate reads
# 0 on a day the page elsewhere shows and trends an actual FDA De Novo authorisation.
_DEVICE_AUTH_EVENT_RE = re.compile(
    r"\bde novo\b|510\(k\)|\bpma\b|premarket (clearance|approval|authoris|authoriz)"
    r"|market(ing)? authoris(ation|ed|é)|grant(s|ed)? (a )?(de novo|clearance|marketing authoris|authoris)"
    r"|receives? .{0,30}(medical device licen[cs]e|clearance|marketing authoris)"
    r"|clears? .{0,25}(device|algorithm|software|system)", re.I)


def _is_device_authorisation(i):
    """A genuine device authorisation — from the openFDA API OR reported via news. Excludes rule/
    requirement changes (e.g. 'software NOW NEEDS a licence') which are not a product authorisation."""
    if i.get("source", "").startswith("FDA — AI device"):
        return True
    if i.get("layer") != "regulation":
        return False
    return bool(_DEVICE_AUTH_EVENT_RE.search((i.get("title", "") + " " + i.get("summary", ""))))


def _is_fda_authorisation(i):
    """A device authorisation specifically by the FDA — openFDA API or FDA-attributed news."""
    if i.get("source", "").startswith("FDA — AI device"):
        return True
    txt = i.get("title", "") + " " + i.get("summary", "")
    low = txt.lower()
    if re.search(r"saudi fda|\bsfda\b", low):
        return False   # Saudi FDA (SFDA) is a DIFFERENT regulator — not a US-FDA authorisation
    return "fda" in low and i.get("layer") == "regulation" and bool(_DEVICE_AUTH_EVENT_RE.search(txt))


SPECIALTIES = [
    ("Radiology & imaging", ["radiolog", "imaging", "mammogra", "ct scan", "mri", "x-ray", "radiograph"]),
    ("Cardiology", ["cardio", "cardiac", "heart", "coronary", "ecg", "echocardiog", "arrhythmia"]),
    ("Oncology", ["oncolog", "cancer", "tumour", "tumor", "carcinoma", "malignan"]),
    ("Ophthalmology", ["ophthalmo", "retina", "diabetic retinopathy", "glaucoma", "fundus"]),
    ("Pathology", ["patholog", "histolog", "biopsy", "cytolog"]),
    ("Neurology", ["neurolog", "brain", "stroke", "alzheimer", "seizure", "epilep"]),
    ("Gastroenterology", ["gastro", "endoscop", "colonoscop", "adenoma", "polyp"]),
    ("Dermatology", ["dermatolog", "skin lesion", "melanoma"]),
    ("Mental health", ["mental health", "psychiatr", "depression", "anxiety", "cbt"]),
    ("Endocrine / diabetes", ["diabet", "endocrin", "glucose", "insulin"]),
    ("Pulmonology", ["pulmonar", "lung", "respirator", "copd"]),
]

# 2.80: the clinical vocabulary of the relevance tests (the fetch-time gate, the Adjacent AI gate and the validator's
# scope check read the same one): the clinical-area keywords above, read from a word's start, plus anatomy and disease
# terms they leave out. Figurative uses ("AI brain drain", "at the heart of", "AI anxiety") are not clinical.
_CLINICAL_AREA_TERMS = tuple(re.escape(k).replace(r"\-", ".") + (r"(?:s|osis|ectomy)?\b" if k == "polyp" else r"\b" if k in ("cbt", "mri", "ecg") else "")
                             for _label, _keys in SPECIALTIES for k in _keys)
_ANATOMY_DISEASE_TERMS = (
    "myocard", "pericard", "aort", "valvular", "angina", "angiogra", "angioplast", "aneurysm", "vascular", "thrombo",
    "embolism", "h(?:a)?emorrhag", "isch(?:a)?emi", "infarct", r"stent(?:s|ing)?\b", "hypertensi", r"sepsis\b", r"septic\b",
    r"kidneys?\b", r"renal\b", "nephro", "dialysis", r"livers?\b", "hepat", "cirrhos", "pancrea", r"bowel\b", "colorectal",
    "prostat", "breast cancer", "cervical", "ovarian", "uter(?:us|ine)", "obstetric", "gyn(?:a)?ecolog", "pregnan", "preterm",
    "neonat", "p(?:a)?ediatric", "geriatric", "leuk(?:a)?emi", "lymphom", "myelom", "sarcom", "gliom", "neoplas", "metasta",
    "parkinson", "multiple sclerosis", "neuropath", "dementia", "autis", r"adhd\b", "schizophren", "bipolar disorder", "suicid",
    "orthop(?:a)?edic", "arthrit", "arthroplast", "osteopor", r"fractures?\b", "spinal", "musculoskeletal", "asthma", "pneumon",
    "tubercul", r"hiv\b", "malaria", "influenza", "covid", "infectious disease", "an(?:a)?emi[ac]", "obes(?:e|ity)", "thyroid",
    "dental", "dentist", "cornea", "cataract", "an(?:a)?esthe", "intensive care", "emergency department", "amyloid",
    "rheumat", r"lupus\b", "cystic fibrosis", "ultrasound", "tomograph",
    r"trauma(?:tic)?\b", r"(?:peri|pre|post|intra)[ \-]?operative", "missense")
_CLINICAL_TERM_RE = re.compile(r"\b(?:" + "|".join(_CLINICAL_AREA_TERMS + _ANATOMY_DISEASE_TERMS) + ")", re.I)
_FIGURATIVE_CLINICAL_RE = re.compile(
    r"\bbrain (?:drain|rot|power|trust|teaser)\b|\bbrain(?:storm|child|power)\w*|\bgoogle brain\b|\bai brains?\b"
    r"|\b(?:at|to|in) the (?:very )?heart of\b|\bheartland\b|\bheart of (?:the|a)\b"
    r"|\b(?:ai|job|investor|market|worker|workplace) anxiety\b|\banxiety (?:about|over) (?:ai|jobs?|automation)\b", re.I)


def has_clinical_term(text):
    """2.80: the text names a clinical area, an anatomical site or a disease."""
    return bool(_CLINICAL_TERM_RE.search(_FIGURATIVE_CLINICAL_RE.sub(" ", text or "")))


# Reimbursement-pathway lexicon — module-level so it is the single source of truth for BOTH the
# per-item dataset field (reimbursement_pathway_of) and the Overview pathway tally (overview_stats).
REIMB_PATHWAYS = [
    ("NTAP", ["ntap", "new technology add-on"]),
    ("CPT / coding", ["cpt code", "cpt category", "coding"]),
    ("DiGA", ["diga"]),
    ("PECAN / France", ["pecan"]),
    ("NICE EVA", ["early value assessment", "nice eva"]),
    ("LCD / MAC", ["local coverage", "lcd "]),
    ("Reimbursement (general)", ["reimburse", "coverage decision", "payer"]),
]


def clinical_area_of(item):
    """The clinical specialty label(s) one item matches (SPECIALTIES keywords over title+summary).
    Multi-label — a paper can touch several specialties. Single source of truth for the per-item
    prospective-dataset field AND the clinical_focus aggregate, so the two can never diverge.
    Also the follow-topics' matcher (A-17). A preprint server's SUBJECT CATEGORY ('medRxiv — Oncology') is
    content classification and counts; a curated search-query name never does (query ≠ content)."""
    blob = (item.get("title", "") + " " + item.get("summary", "")).lower()
    blob = _NON_ONCOLOGIC_MALIGNANT_RE.sub(" ", blob)        # 2.72
    src = item.get("source", "") or ""
    if _SUBJECT_CATEGORY_SRC_RE.match(src) and not (item.get("gnews") or "news.google.com" in item.get("url", "")):
        blob += " " + src.lower()
    return [label for label, keys in SPECIALTIES if any(k in blob for k in keys)]


# 2.72: "malignant" names a cancer except in these non-oncology phrases (malignant ventricular arrhythmia,
# malignant hypertension / hyperthermia, neuroleptic malignant syndrome, malignant otitis externa)
_NON_ONCOLOGIC_MALIGNANT_RE = re.compile(r"malignant (?:ventricular )?(?:arrhythmi\w*|tachy\w*|fibrillation)"
                                         r"|malignant (?:hypertension|hyperthermia|otitis)|neuroleptic malignant")
_SUBJECT_CATEGORY_SRC_RE = re.compile(r"^(medrxiv|biorxiv)\s+—\s+", re.I)   # server-assigned subject category


def reimbursement_pathway_of(item):
    """The reimbursement-pathway label(s) one item mentions (REIMB_PATHWAYS keywords over
    title+summary). Multi-label. Single source of truth for the per-item field AND the Overview tally."""
    blob = body_lower(item.get("title", "") + " " + item.get("summary", ""))
    return [label for label, keys in REIMB_PATHWAYS if any(k in blob for k in keys)]


def event_key(i):
    """The development an item reports: its event cluster, else the item itself (2.72)."""
    return i.get("cluster_id") or ("ev-" + str(i.get("id", "")))


def event_counts_by(items, labels_of):
    """{label: developments} where labels_of(item) gives the item's label(s); a development counts once per label."""
    sets = {}
    for i in items:
        labs = labels_of(i)
        for lab in ([labs] if isinstance(labs, str) else (labs or [])):
            if lab:
                sets.setdefault(lab, set()).add(event_key(i))
    return {k: len(v) for k, v in sets.items()}


UNITS_LEGEND = ("Developments: distinct developments after grouping reports of the same event \u00b7 Items: "
                "individual source documents \u00b7 Mentions: term matches in titles and metadata \u00b7 Sources: "
                "monitored feeds, databases and searches.")


def units_html(e, n, cls="tpi"):
    """Developments first; the item count as small secondary text where it differs. The text layer reads
    "15 developments \u00b7 19 items" (the word "developments" is visually hidden; the separator is real text)."""
    return (f'{e}<span class="vh"> {_dev_word(e)}</span><span class="{cls}"> \u00b7 {n} items</span>' if e != n
            else f"{e}")


def _dev_word(e):
    return "development" if e == 1 else "developments"


def dual_count_text(e, n):
    """'15 developments \u00b7 19 items', or '15 developments' where the counts agree (aria-labels, the text layer)."""
    return f"{e} {_dev_word(e)}" + (f" \u00b7 {n} item{'' if n == 1 else 's'}" if e != n else "")


VH_SEP = '<span class="vh"> \u00b7 </span>'      # a separator for the text layer only (visually hidden)


def _plain(fragment):
    """The text of an HTML fragment (for an aria-label)."""
    return html.unescape(re.sub(r"<[^>]+>", "", fragment or "")).strip()


def clinical_focus(items):
    counts = {}
    for i in items:
        for label in clinical_area_of(i):
            counts[label] = counts.get(label, 0) + 1
    out = [(label, counts[label]) for label, _ in SPECIALTIES if counts.get(label)]
    out.sort(key=lambda x: -x[1])
    return out


_ORG_HINTS = ("univ", "hospital", "institut", "inc", "ltd", "corp", "gmbh", "co.", "co ",
              "center", "centre", "foundation", "college", "health", "medical", "clinic",
              "llc", " ag", " ab", " sa", "nhs", "trust", "agency", "assoc", "society",
              "consortium", "network", "laborator", "labs", "pharma", "therapeut", "science",
              "systems", "technolog", "genom", "diagnostic", "imaging", "school", "company",
              "department", "national", "academy", "board", "council", "ministry", "authority",
              "group", "plc", "biosci")


def _is_org(name):
    """Keep organisations, drop individual investigator names (ClinicalTrials.gov lists some
    sponsors as a person). Keyword + shape rules, no ML."""
    low = name.lower()
    if any(h in low for h in _ORG_HINTS):
        return True
    if any(ch.isdigit() for ch in name) or any(ch in name for ch in ".,&/()"):
        return True
    toks = name.split()
    if len(toks) == 1:
        return True
    if 2 <= len(toks) <= 3 and all(t[:1].isupper() and t.replace("-", "").replace("'", "").isalpha() for t in toks):
        return False
    return True


def active_orgs(items):
    """Sponsors and applicants, from fields we already parse: ClinicalTrials.gov
    summaries begin 'Sponsor · Phase · …'; openFDA authorisations are 'Applicant · number'.
    Directional — name formatting varies across sources."""
    from collections import Counter
    c = Counter()
    for i in items:
        if not ("clinicaltrials" in i["url"] or i["source"].startswith("FDA — AI device")):
            continue
        name = (i.get("summary", "").split(" · ")[0] or "").split(" — ")[0].strip()
        if len(name) < 3 or name.lower() in ("unknown", "n/a"):
            continue
        if not _is_org(name):
            continue
        c[name] += 1
    return c.most_common(8)


def overview_stats(items):
    """Everything the Overview tab needs, derived from today's items with a
    market-access lens. No LLM — all rules, all auditable."""
    # A-16: AI-vendor / horizon items are listed but never counted as market access (see is_ai_vendor).
    ma = [i for i in items if not is_ai_vendor(i)]
    reg = [i for i in ma if i["layer"] in ("regulation", "access")]
    clears = [i for i in ma if i["source"].startswith("FDA — AI device")]
    # Authorisation gate: any genuine device authorisation, whether from the openFDA API or reported via
    # news — so a visible FDA De Novo is not undercounted as 0.
    authorisations = [i for i in ma if _is_device_authorisation(i)]
    # Only CLINICAL-stage trials belong in the "N AI trials … economic endpoint" denominator; a trial
    # reclassified to HEOR (an economic/cost-effectiveness study) is value evidence, not a pending trial,
    # and is counted under HTA & value evidence instead — otherwise the denominator contradicts itself.
    trials = [i for i in items if "clinicaltrials" in i["url"] and i["layer"] == "clinical"]
    econ = [i for i in trials if _econ_endpoint(i)]
    papers = [i for i in items if i["layer"] == "heor"]   # actual HTA/value-stage evidence, not "from a PubMed query"

    # evidence vs access balance
    research = sum(1 for i in items if i["layer"] in ("research", "clinical", "heor"))
    access = sum(1 for i in ma if i["layer"] in ("regulation", "access", "industry"))

    # reimbursement-pathway chatter — which access route is in the news (shared per-item lexicon)
    pcount = {}
    for i in ma:
        for label in reimbursement_pathway_of(i):
            pcount[label] = pcount.get(label, 0) + 1
    pathways = [(label, pcount[label]) for label, _ in REIMB_PATHWAYS if pcount.get(label)]
    pathways.sort(key=lambda x: -x[1])

    layers = {k: sum(1 for i in items if i["layer"] == k) for k in LAYERS}
    # 2.72: distinct events per stage (several reports of one development count once); items stay in `layers`
    layer_events = {k: event_count([i for i in items if i["layer"] == k]) for k in LAYERS}
    # the two market-access gates, as concrete decisions — litigation about coverage is not a decision
    coverage_actions = [i for i in ma if i["layer"] == "access"
                        and any(source_is_body(i, k) for k in ("CMS", "NICE", "Federal"))
                        and not _LITIGATION_RE.search((i.get("title", "") + " " + i.get("summary", "")).lower())]

    # geography: country + macro-region over ALL placed items (regulatory bodies, trial locations, …),
    # so the panel matches the geography-completeness metric; only mapped regions are counted.
    from collections import Counter
    countries = Counter(c for c in (country_of(i) for i in items) if c)
    macro = Counter(r for r in (MACRO.get(country_of(i)) for i in items) if r)
    # 2026-12-17: items with no region in their own content (counted in A8 as "Not specified"; never inferred)
    _ns_items = [i for i in items if not MACRO.get(country_of(i) or "")]
    # bodies by role (over all items, so ISPOR/HTAi in any layer are caught)
    bodies = _body_role_counts(items)
    # what each item reports (materiality, 2.63), derived exactly as render() derives it; no item is changed here
    _mat = [(i.get("layer"), i.get("materiality") or materiality(i)) for i in items]
    materiality_counts = Counter(m for _l, m in _mat)
    decision_activity = {k: (layers.get(k, 0), Counter(m for l, m in _mat if l == k)) for k in DECISION_STAGES}
    # developments (events) next to every item count shown by domain or category
    _mat_of = lambda i: i.get("materiality") or materiality(i)
    materiality_events = event_counts_by(items, _mat_of)
    decision_events = {k: event_counts_by([i for i in items if i["layer"] == k], _mat_of) for k in DECISION_STAGES}

    return {
        "reg": reg, "clears": clears, "authorisations": authorisations,
        "trials": trials, "econ": econ, "papers": papers,
        "research": research, "access": access, "pathways": pathways,
        "layers": layers, "layer_events": layer_events, "events_total": event_count(items),
        "coverage_actions": coverage_actions,
        "materiality": materiality_counts, "decision_activity": decision_activity,
        "materiality_events": materiality_events, "decision_events": decision_events,
        "country_events": event_counts_by(items, lambda i: country_of(i)),
        "macro_events": event_counts_by(items, lambda i: MACRO.get(country_of(i))),
        "focus_events": event_counts_by(items, clinical_area_of),
        "pathway_events": event_counts_by(ma, reimbursement_pathway_of),
        "papers_events": event_count(papers), "econ_events": event_count(econ),
        "focus": clinical_focus(items),
        "countries": countries.most_common(), "macro": macro.most_common(),
        "macro_not_specified": len(_ns_items), "macro_not_specified_events": event_count(_ns_items),
        "bodies": bodies,
        "body_events": _body_role_counts(items, events=True),    # 2.73: what the body panels and lines count
        "featured_pool": [i for i in items if i.get("is_primary", True)],   # 2026-12-16: featured candidates
    }


def link_native_items(items, ext=None):
    """G4: link each news report (Google News or trade press) of a native payer decision to the native item, through
    the private extension's link_news (if loaded): the news item gets native_ref and never leads the featured slot.
    Without the extension there are no native items, so nothing is linked."""
    ext = ext if ext is not None else _PRIVATE_EXT
    if ext is None or not hasattr(ext, "link_news"):
        return items
    return ext.link_news(
        items, is_news=lambda i: bool(i.get("gnews") or "news.google.com" in (i.get("url") or "")
                                      or (i.get("stype") or source_type(i)) == "Industry press"))


def _digest(o):
    """Highest-consequence items pulled to the top by rule."""
    picks, seen = [], set()

    def add(items, why):
        for i in items:
            if i["id"] in seen or is_ai_vendor(i):   # A-16: horizon items never lead / feature
                continue
            if i.get("native_ref"):                  # G4: a news report of an official payer decision: the official item leads
                continue
            seen.add(i["id"])
            picks.append((why, i))

    def _islit(i):
        return bool(_LITIGATION_RE.search((i.get("title", "") + " " + i.get("summary", "")).lower()))
    def _isref(i):
        return bool(_REFERENCE_GUIDE_RE.search(i.get("title", "")))
    def _isround(i):
        return bool(_ROUNDUP_RE.search(i.get("title", "")))
    add(o["clears"], "Device authorisations")
    add(o["econ"], "Trials · economic endpoint")
    # genuine regulatory and coverage ACTIONS lead; litigation is demoted BELOW them — a court case is
    # not itself an authorisation, coverage or regulatory decision, so it must not lead the featured card.
    # Reference-guide chapters (ICLG-style "Laws and Regulations 2026") and multi-topic ROUNDUPS (RAPS
    # "Recon", weekly rundowns) are excluded — neither is a single focused event.
    add([i for i in o["reg"] if i["layer"] == "regulation" and not _islit(i) and not _isref(i) and not _isround(i)], "Regulatory actions")
    add([i for i in o["reg"] if i["layer"] == "access" and not _islit(i) and not _isround(i)], "Coverage / access")
    add([i for i in o["reg"] if _islit(i)], "Legal / litigation")
    return picks[:8]


# Featured-story windows in days: the last 72 hours (today and the two days before) and the last 7 days.
FEATURED_RECENT_DAYS, FEATURED_MAX_DAYS = 2, 7


def _featurable(it):
    t = it.get("title", "") or ""
    blob = t + " " + (it.get("summary") or "")
    if is_ai_vendor(it) or it.get("native_ref"):
        return False
    if _PAYWALL_RE.search(t) or _REFERENCE_GUIDE_RE.search(t) or _ROUNDUP_RE.search(t):
        return False
    if _LITIGATION_RE.search(blob.lower()):
        return False
    if _DRUG_APPROVAL_RE.search(blob) and not _AI_DEVICE_SCOPE_RE.search(blob):
        return False
    return True


PRIMARY_SOURCE_TYPES = ("Regulator", "HTA / payer", "Journal / evidence", "Trial registry", "Preprint / research")


def is_primary_source(it):
    """A primary or official-source item: published by the body, journal, registry or preprint server itself (source
    type), not trade press, news or other secondary reports, and not reached through Google News."""
    return ((it.get("stype") or source_type(it)) in PRIMARY_SOURCE_TYPES
            and "news.google.com" not in link_url(it))


# The role of an item's source, from the same rule (2026-12-17; export column source_role): a primary or official
# source is official (a regulator, HTA body or payer), a journal, a preprint server or a trial registry; anything else
# (including every item reached through Google News) is industry press or other news / commentary.
_SOURCE_ROLE_OF_TYPE = {"Regulator": "official", "HTA / payer": "official", "Journal / evidence": "journal",
                        "Preprint / research": "preprint", "Trial registry": "trial registry"}
SOURCE_ROLES = ("official", "journal", "preprint", "trial registry", "industry press", "other news/commentary")


def source_role(it):
    st = it.get("stype") or source_type(it)
    if is_primary_source(it):
        return _SOURCE_ROLE_OF_TYPE[st]
    return "industry press" if st == "Industry press" else "other news/commentary"


# Featured slots (2026-12-16, consistency pass): up to three, one per domain. Each is the highest-ranked primary or
# official-source item of that domain dated in the last 72 hours, else in the last 7 days; a secondary report (same
# windows) only when no primary item is dated in the last 7 days; no item in either window, no slot (no filler).
# 2026-12-17: an item whose link is a Google News link is never featured, and a secondary report is
# featured only with a link that opens the article itself (direct); if none
# qualifies, the slot is omitted.
FEATURED_SLOTS = (("regulation", "Regulatory"), ("access", "Market access"), ("clinical", "Clinical evidence"))
# 2026-12-17: the Regulatory slot takes only an item from a regulator (its source type) or one that reports a formal
# regulatory decision or a proposed decision; the windows and the secondary fallback are unchanged
REGULATORY_SLOT_MATERIALITY = ("formal_regulatory_decision", "proposed_decision")


def regulatory_slot_eligible(it):
    return ((it.get("stype") or source_type(it)) == "Regulator"
            or (it.get("materiality") or materiality(it)) in REGULATORY_SLOT_MATERIALITY)
FEATURED_WINDOWS = ((FEATURED_RECENT_DAYS, "the last 72 hours"), (FEATURED_MAX_DAYS, "the last 7 days"))
# 2026-12-20: formal decisions are rarer than news, so an official-channel item (a regulator's, HTA body's or payer's own
# publication) in the Regulatory or Market access slot has one 30-day window; every other item keeps the windows above
FEATURED_OFFICIAL_DAYS = 30
FEATURED_OFFICIAL_LAYERS = ("regulation", "access")
FEATURED_MIN_SLOTS = 2               # with fewer slots filled the Featured section is not shown
FEATURED_WHY_OFFICIAL = ("The highest-ranked official-source {domain} item dated in the last 30 days, by the published "
                         "ranking rules.")


def featured_max_days(it, layer):
    """The oldest an item may be in a slot: 30 days for an official-channel item in Regulatory or Market access."""
    return (FEATURED_OFFICIAL_DAYS if layer in FEATURED_OFFICIAL_LAYERS and source_role(it) == "official"
            else FEATURED_MAX_DAYS)


FEATURED_WHY = ("The highest-ranked primary or official-source {domain} item dated in {window}, by the published "
                "ranking rules.",
                "The highest-ranked {domain} item with a direct link to the article dated in {window}, by the "
                "published ranking rules; no primary or official-source {domain} item is dated in the last 7 days.")


def featured_link_ok(it):
    """2026-12-17: a featured item links to the article itself (link_status direct); a Google News link is never
    featured, in any slot or tier."""
    return link_status(it) != "via Google News"


def featured_gate_read(it):
    """2026-12-20: an item the relevance gate could not judge (title only: the build holds no abstract or registry
    description) stays in the feed but is never featured."""
    return (it.get("relevance_basis") or relevance_basis(it)) != BASIS_TITLE_ONLY


# 2026-12-21: the Clinical evidence and Research slots take only an item whose title names AI or an AI method (the
# relevance gate's vocabulary); the other slots are unchanged
FEATURED_AI_TITLE_LAYERS = ("clinical", "research")


def featured_title_has_ai(it):
    return names_ai(it.get("title", ""))


def featured_candidates(o):
    """The featurable candidates: every primary report (o["featured_pool"]); without it, the digest picks."""
    pool = o.get("featured_pool")
    return [it for it in (list(pool) if pool is not None else [it for _w, it in _digest(o)])
            if _featurable(it) and featured_gate_read(it)]


def _featured_rank(it):
    return rank_score({"url": "", "title": "", "summary": "", "source": "", **it})[0]


def featured_slots(o, today=None):
    """[{layer, label, item, days, primary, why}] in slot order; a domain with no item in its window has no slot.
    shown_slots is what the Briefing shows."""
    today = today or datetime.now(timezone.utc).date()
    cands = featured_candidates(o)
    out, used = [], set()

    def age(it):
        d = _pdate(it.get("date", ""))
        return (today - d).days if d else None

    def order(it, layer=""):   # rank, then (2.80) the tie-break, then an open link before a redirect, then the newer
        d = _pdate(it.get("date", "")) or datetime.min.date()
        pref = (clinical_slot_pref(it),) if layer == "clinical" else ()
        return pref + (-_featured_rank(it), tie_rank(it), "news.google.com" in link_url(it), -d.toordinal())
    for layer, label in FEATURED_SLOTS:
        dom = [it for it in cands if it.get("layer") == layer and doc_key(it) not in used
               and (layer != "regulation" or regulatory_slot_eligible(it))
               and (layer not in FEATURED_AI_TITLE_LAYERS or featured_title_has_ai(it))]
        if layer in FEATURED_OFFICIAL_LAYERS:
            win = [it for it in dom if source_role(it) == "official" and age(it) is not None
                   and age(it) <= FEATURED_OFFICIAL_DAYS and featured_link_ok(it)]
            if win:
                pick = sorted(win, key=lambda it: order(it, layer))[0]
                used.add(doc_key(pick))
                out.append({"layer": layer, "label": label, "item": pick, "days": FEATURED_OFFICIAL_DAYS,
                            "primary": True, "why": FEATURED_WHY_OFFICIAL.format(domain=label)})
                continue
        for primary in (True, False):
            hit = None
            for days, wtxt in FEATURED_WINDOWS:
                win = [it for it in dom if age(it) is not None and age(it) <= days
                       and is_primary_source(it) == primary and featured_link_ok(it)]
                if win:
                    hit = (sorted(win, key=lambda it: order(it, layer))[0], days, wtxt)
                    break
            if hit:
                pick, days, wtxt = hit
                used.add(doc_key(pick))
                out.append({"layer": layer, "label": label, "item": pick, "days": days, "primary": primary,
                            "why": FEATURED_WHY[0 if primary else 1].format(domain=label, window=wtxt)})
                break
    return out


def shown_slots(o, today=None):
    """The slots the Briefing shows: all that are filled, or none when fewer than FEATURED_MIN_SLOTS are (2026-12-20)."""
    sl = featured_slots(o, today)
    return sl if len(sl) >= FEATURED_MIN_SLOTS else []


def select_featured(o, today=None):
    """The first featured slot as (label, item), or None."""
    sl = featured_slots(o, today)
    return (sl[0]["label"], sl[0]["item"]) if sl else None


# Plain-language, honest reasons for why an item is the day's top story. We state the
# RULE that surfaced it — never an invented explanation of significance.
WHY_TEXT = {
    "Device authorisations": "Regulatory clearance is the first step toward deployment. "
                             "FDA publication may lag the decision date.",
    "Trials · economic endpoint": "An economic endpoint marks a trial designed to support the "
                                  "reimbursement case, not just clinical validation.",
    "Regulatory actions": "Developments from a major regulator or HTA body can shape whether, and how, an AI "
                          "product reaches patients.",
    "Coverage / access": "A coverage, reimbursement or procurement move — how an AI product actually "
                         "reaches routine clinical use.",
    "Legal / litigation": "A legal or court case bearing on how AI is regulated, covered or used — an "
                          "emerging signal to watch, not a settled decision.",
}

# Short, factual significance line per digest group — explains why the CATEGORY matters
# for market access, not why any specific event happened. Descriptive, never causal.
WHY_MATTERS = {
    "Device authorisations": "Authorisation is the first step from evidence toward commercial deployment.",
    "Trials · economic endpoint": "Economic endpoints build the reimbursement case, not just clinical proof.",
    "Regulatory actions": "Developments from a major regulator or HTA body can shape whether, and how, an AI "
                          "product reaches patients.",
    "Legal / litigation": "Litigation and legal challenges can reshape AI coverage, liability and regulation ahead of any formal decision.",
}

# Category (not cause) for each tracked term — lets Trends say WHAT KIND of signal a
# term is, without claiming why it moved.
TERM_CLASS = {
    "NTAP": "Payment / reimbursement", "CPT": "Payment / reimbursement",
    "reimbursement": "Payment / reimbursement", "coverage": "Payment / reimbursement",
    "DiGA": "Payment / reimbursement", "digital therapeutic": "Payment / reimbursement",
    "Early Value Assessment": "Payment / reimbursement",
    "health technology assessment": "HEOR / evidence", "cost-effectiveness": "HEOR / evidence",
    "real-world evidence": "HEOR / evidence", "systematic review": "HEOR / evidence",
    "EU AI Act": "Regulatory", "510(k)": "Regulatory", "De Novo": "Regulatory",
    "software as a medical device": "Regulatory", "predetermined change control": "Regulatory",
    "large language model": "AI capability", "agent": "AI capability", "foundation model": "AI capability",
    "validation": "Evaluation / safety", "bias": "Evaluation / safety", "hallucination": "Evaluation / safety",
}


# Display-only aliases to disambiguate terms whose bare word is ambiguous.
# Matching still uses the raw term; only the rendered label changes.
TERM_DISPLAY = {"coverage": "Coverage (reimbursement)", "agent": "AI agent"}

# Transparent, rules-based importance score. Every point is attributable to a named
# reason (shown to the user), so ranking is explainable — never a black box.
MAJOR_BODIES = ("FDA", "CMS", "EMA", "NICE", "MHRA", "G-BA", "HAS", "CADTH", "PMDA")
TRIAL_REG_POINTS, TRAINING_POINTS = "\u22121", "\u22121"      # 2.80 (display; rank_score applies -1 / -1)
TITLE_ONLY_POINTS = "\u22121"                                   # 2.84 (display; rank_score applies -1)
# 2.80: education or training only: the title names a course, programme, webinar or training, and no decision,
# evidence or commercial signal (the relevance gate already drops pure programmes with no commercial signal)
_TRAINING_TITLE_RE = re.compile(r"\btraining\b|\beducation(?:al)?\b|\bwebinars?\b"
                                r"|\b(?:online|short|free|certificate|training) courses?\b|\bcourses? (?:on|in|for)\b"
                                r"|\bupskill\w*|\bcurricul\w*|\bmasterclass\w*|\bbootcamps?\b"
                                r"|\bfellowships?\b|\bacademy\b", re.I)
_TRAINING_NOT_ONLY_RE = re.compile(r"\btrial\b|\bstudy\b|randomi[sz]ed|cohort|evaluat|\breview\b|\bapprov|clearance|authori[sz]|recommend"
                                   r"|guidance|reimburs|coverage|\bfunding\b|raises?\b|acqui|partnership|model training"
                                   r"|training data|trained on|training set", re.I)


def is_training_only(i):
    """2.80: an item about education or training only (title-based): a news item or web page (record status other)
    about a course, programme or training. A study of an education intervention is evidence, not training-only."""
    t = i.get("title", "") or ""
    if not _TRAINING_TITLE_RE.search(t) or _TRAINING_NOT_ONLY_RE.search(t):
        return False
    return (i.get("record_status") or record_status(i)) == "other"


# 2.80: at equal score, an official formal decision (formal materiality, read at the deciding body's own channel)
# ranks first and a trial registration or a preprint last. Used as the tie-break of every ranked list (Top updates,
# RSS, featured slots, the Evidence importance sort).
def tie_rank(i):
    """0 official formal decision · 1 other · 2 trial registration or preprint."""
    rs = i.get("record_status") or record_status(i)
    if rs in ("trial registry record", "preprint"):
        return 2
    mat = i.get("materiality") or materiality(i)
    if mat in FORMAL_DECISIONS and source_role(i) == "official":
        return 0
    return 1


# The Clinical evidence featured slot prefers, within its window, a journal-indexed article with an identified study
# design, then one whose design is not stated (2026-12-20), then a preprint, then a trial registration (2.80)
CLINICAL_SLOT_PREF = {"journal-indexed article": 0, "preprint": 3, "trial registry record": 4}


def clinical_slot_pref(it):
    rs = it.get("record_status") or record_status(it)
    if rs == "journal-indexed article":
        design = it["study_design"] if "study_design" in it else study_design(it)[0]
        return 1 if design in ("", "not_stated", "not applicable", None) else 0
    return CLINICAL_SLOT_PREF.get(rs, 2)


def rank_score(i):
    """Return (score, [reasons]) for one item. Higher = more consequential for a
    market-access reader. Purely deterministic — no model, no inference."""
    s, reasons = 0, []
    src, layer, url = i.get("source", ""), i.get("layer", ""), i.get("url", "")

    if src == "FDA — AI device authorisations":
        s += 5; reasons.append("New device authorisation")
    if any(source_is_body(i, b) for b in MAJOR_BODIES):
        s += 3; reasons.append("Major regulator / HTA body")

    # litigation is a cross-cutting legal signal, not a coverage/regulatory decision — it does not
    # earn the access/regulation decision boost (audit E7), so a court case can't top the feed.
    _litig = bool(_LITIGATION_RE.search(i.get("title", "").lower()))
    if layer == "access" and not _litig:
        s += 3; reasons.append("Reimbursement / coverage")
        # within market access, a formal payer/coverage decision outranks a procurement/tender
        # announcement — so reimbursement decisions surface above purchasing news.
        if _PAY_RE.search((i.get("title", "") + " " + i.get("summary", "")).lower().replace("-", " ")):
            s += 1; reasons.append("Formal payer / coverage decision")
    elif layer == "regulation" and not _litig:
        s += 2; reasons.append("Regulatory / authorisation")

    if _econ_endpoint(i):
        s += 4; reasons.append("Trial with an economic endpoint")
    # 2.80: a trial registration reports a planned or ongoing study, not results: -1 (was +1 for a registered trial)
    if "clinicaltrials" in url or record_status(i) == "trial registry record":
        s -= 1; reasons.append(f"Trial registration (planned or ongoing study): {TRIAL_REG_POINTS}")
    # 2.80: an item about education or training only (a course, programme or webinar) -1
    if is_training_only(i):
        s -= 1; reasons.append(f"Education or training only: {TRAINING_POINTS}")
    # 2.84: an item whose relevance was read from its title only (no abstract found) -1, so items confirmed from text lead
    if (i.get("relevance_basis") or relevance_basis(i)) == BASIS_TITLE_ONLY:
        s -= 1; reasons.append(f"Relevance read from the title only: {TITLE_ONLY_POINTS}")
    if layer == "heor":
        s += 2; reasons.append("HEOR / value evidence")

    if i.get("tier") == "daily":
        s += 1; reasons.append("High-cadence source")

    d = _pdate(i.get("date", ""))
    if d:
        from datetime import datetime, timezone
        age = (datetime.now(timezone.utc).date() - d).days
        if age <= 2:
            s += 2; reasons.append("Published in the last 2 days")
        elif age <= 7:
            s += 1; reasons.append("Published this week")

    return s, reasons


# K2 (2026-12-09): recency on the front page only. An item published more than RECENCY_DAYS before the build
# loses RECENCY_PENALTY points in the Top-updates ranking; Evidence order, filters, "Why ranked" and the exported
# `score` keep rank_score unchanged. An undated item gets no penalty (its age is unknown, never inferred).
RECENCY_DAYS, RECENCY_PENALTY = 14, 3
TOP_N, TOP_PER_SOURCE = 5, 2          # K1: Top updates length and per-source cap


def front_score(i, today=None):
    """(score, reasons) for the front page: rank_score minus the recency penalty."""
    s, reasons = rank_score(i)
    d = _pdate(i.get("date", ""))
    today = today or datetime.now(timezone.utc).date()
    if d is not None and (today - d).days > RECENCY_DAYS:
        s -= RECENCY_PENALTY
        reasons = reasons + [f"Published more than {RECENCY_DAYS} days ago (front page only, −{RECENCY_PENALTY})"]
    return s, reasons


# "How ranking works" (Sources tab): the same rules as rank_score / front_score / select_top_updates.
RANKING_SUMMARY = "Every item gets an additive score from named rules; each item's “Why ranked” lists the points it earned."
RANKING_RULES_HTML = f"""<ul class="principles">
    <li>New FDA device authorisation: +5. Major regulator or HTA body (FDA, CMS, EMA, NICE, MHRA, G-BA, HAS, CADTH, PMDA): +3.</li>
    <li>Reimbursement / coverage: +3, and +1 more for a formal payer or coverage decision. Regulatory / authorisation: +2. A court case earns neither.</li>
    <li>Trial with an economic endpoint: +4. HEOR / value evidence: +2. High-cadence (daily) source: +1.</li>
    <li>Trial registration (a planned or ongoing study, not results): {TRIAL_REG_POINTS}. Education or training only: {TRAINING_POINTS}. Relevance read from the title only (no abstract found): {TITLE_ONLY_POINTS}.</li>
    <li>Published in the last 2 days: +2; in the last 7 days: +1.</li>
    <li><b>On the front page only</b> (Top updates): published more than {RECENCY_DAYS} days ago: −{RECENCY_PENALTY}; an undated item gets no penalty. The list shows one entry per source document (the AI items of one Federal Register rule appear as one entry) and at most {TOP_PER_SOURCE} of the top {TOP_N} from the same source. The RSS feeds use the same order.</li>
    <li><b>Briefing, Latest</b>: newest first by date, items dated in the last 7 days only; the score breaks ties within a day. One entry per source document and at most {TOP_PER_SOURCE} from the same source.</li>
    <li>Evidence, its filters and the CSV / JSON exports use the score without the front-page penalty, unchanged.</li>
  </ul>"""


# K1 (2026-12-09): the front page (Top updates + featured story) shows at most ONE entry per source document.
# The items of one source document (items sharing `doc_id`, e.g. the sections of one payer rule) become one entry;
# every other item is its own document. Top updates also takes at most TOP_PER_SOURCE of its entries from one source.


def doc_key(i):
    """The source document an item comes from, when several items can share one (a Federal Register rule)."""
    return ("doc", i["doc_id"]) if i.get("doc_id") else ("item", i.get("id"))


def parent_doc_line(i):
    """'1 of 4 provisions in <document>' for a provision of one official instrument (2.76), else ''."""
    if not i.get("parent_doc"):
        return ""
    n = i.get("parent_doc_n") or 1
    return f"1 of {n} provisions in {i['parent_doc']}" if n > 1 else f"A provision of {i['parent_doc']}"


def assign_parent_docs(items):
    """Provisions of one official instrument (items sharing `doc_id`, set by the extension that produced them) carry
    their parent document (2.76): parent_doc (its title, `doc_label`), parent_doc_id (the Federal Register number
    where the item's own link carries one, else the document id), parent_doc_n (provisions in this build) and the
    display line `pdoc`. Idempotent."""
    n = {}
    for i in items:
        if i.get("doc_id"):
            n[i["doc_id"]] = n.get(i["doc_id"], 0) + 1
    for i in items:
        if not i.get("doc_id"):
            continue
        ref = document_ref(i)
        i["parent_doc"] = str(i.get("doc_label") or i.get("title", "").split(": ", 1)[0])
        i["parent_doc_id"] = ref if ref.startswith("FR:") else str(i["doc_id"])
        i["parent_doc_n"] = n[i["doc_id"]]
        i["pdoc"] = parent_doc_line(i)
    return items


def doc_development_note(items):
    """'N developments from M documents' over items, where the provisions of one official instrument share a document
    (2.76); '' when every development is its own document."""
    ev, docs = set(), set()
    for i in items:
        ev.add(i.get("cluster_id") or ("ev-" + str(i.get("id", ""))))
        docs.add(("doc", i["doc_id"]) if i.get("doc_id") else ("ev", i.get("cluster_id") or i.get("id")))
    if len(docs) >= len(ev):
        return ""
    return f"{len(ev)} development{'s' if len(ev) != 1 else ''} from {len(docs)} document{'s' if len(docs) != 1 else ''}"


def doc_groups(items):
    """{doc_key: [items]} in feed order."""
    g = {}
    for i in items:
        g.setdefault(doc_key(i), []).append(i)
    return g


def doc_group_title(members):
    """'<document label>: N <counted noun>' when the items name what is counted (`doc_group_counted`, 2026-12-19), else
    '<document label>: <noun> for N AI technologies'. The label and nouns come from the items (`doc_label`,
    `doc_group_noun`; when members differ, `doc_group_noun_mixed`), set by the extension that produced them."""
    m0 = members[0]
    prefix = m0.get("doc_label") or m0.get("title", "").split(": ", 1)[0]
    counted = next((m["doc_group_counted"] for m in members if m.get("doc_group_counted")), "")
    if counted:
        return f"{prefix}: {len(members)} {counted}"
    nouns = {m.get("doc_group_noun") or "decisions" for m in members}
    noun = nouns.pop() if len(nouns) == 1 else (m0.get("doc_group_noun_mixed") or "decisions")
    return f"{prefix}: {noun} for {len(members)} AI technologies"


def front_entry(members, score=None):
    """One front-page entry for a document's items: the item itself, or the group (title, rule URL without
    the section anchor, Evidence search term that lists the group)."""
    score = score or (lambda i: rank_score(i)[0])
    best = max(members, key=score)
    base = {"source": best.get("source", ""), "publisher": publisher_name(best),
            "date": best.get("date", ""), "items": list(members), "score": score(best), "lead": best,
            "also": list(best.get("also_reported_by") or [])}
    if len(members) < 2:
        return {**base, "group": False, "title": best.get("title", ""), "url": link_url(best), "term": ""}
    return {**base, "group": True, "title": doc_group_title(members),
            "url": (best.get("url") or "").split("#", 1)[0],
            "term": (best.get("doc_label") or best.get("title", "").split(": ", 1)[0]) + ":"}


def select_top_updates(items, n=TOP_N, per_source=TOP_PER_SOURCE, today=None, score=None):
    """Top updates: highest front-page score first (K2 recency penalty; stable on feed order), one entry per
    source document, at most `per_source` entries from one source."""
    score = score or (lambda i: front_score(i, today)[0])
    items = [i for i in items if i.get("is_primary", True)]     # 2.72: one entry per event
    ents = [front_entry(m, score) for m in doc_groups(items).values()]
    ents.sort(key=lambda e: (-e["score"], tie_rank(e["lead"])))      # 2.80: tie-break
    out, per = [], {}
    for e in ents:
        if per.get(e["source"], 0) >= per_source:
            continue
        per[e["source"]] = per.get(e["source"], 0) + 1
        out.append(e)
        if len(out) == n:
            break
    return out


BRIEFING_LATEST_DAYS = 7


def latest_updates(items, n, skip=(), today=None, per_source=TOP_PER_SOURCE):
    """The Briefing's "Latest" (2026-12-20): newest first by date; only entries dated in the last BRIEFING_LATEST_DAYS days
    (an undated or future-dated one never shows); the front-page rank breaks ties within a day. One entry per source
    document and at most `per_source` from one source, as in Top updates. skip: document keys already featured."""
    today = today or datetime.now(timezone.utc).date()
    ents = []
    for e in select_top_updates(items, n=len(items) + 1, per_source=len(items) + 1, today=today):
        d = _pdate(e["date"] or "")
        if d is not None and 0 <= (today - d).days <= BRIEFING_LATEST_DAYS and doc_key(e["lead"]) not in skip:
            ents.append((d, e))
    ents.sort(key=lambda x: -x[0].toordinal())                        # stable: rank order within a day
    out, per = [], {}
    for _d, e in ents:
        if per.get(e["source"], 0) < per_source:
            per[e["source"]] = per.get(e["source"], 0) + 1
            out.append(e)
    return out[:n]


def rss_entries(items, n=40, today=None):
    """RSS order (2026-12-10): the front-page rules. One entry per source document, front-page score (recency
    penalty), at most TOP_PER_SOURCE of the first TOP_N entries from one source; the rest follow by score."""
    score = lambda i: front_score(i, today)[0]
    items = [i for i in items if i.get("is_primary", True)]     # 2.72: one entry per event
    ents = sorted((front_entry(m, score) for m in doc_groups(items).values()),
                  key=lambda e: (-e["score"], tie_rank(e["lead"])))          # 2.80: tie-break
    head, per = [], {}
    for e in ents:
        if len(head) == TOP_N:
            break
        if per.get(e["source"], 0) < TOP_PER_SOURCE:
            per[e["source"]] = per.get(e["source"], 0) + 1
            head.append(e)
    taken = {id(e) for e in head}
    return (head + [e for e in ents if id(e) not in taken])[:n]


def also_reported_text(pubs):
    """'also reported by N: A, B, C' (2.72 event clusters)."""
    pubs = list(pubs or [])
    return f"also reported by {len(pubs)}: {', '.join(pubs)}" if pubs else ""


def also_reported_html(pubs):
    return f' · <span class="also">{html.escape(also_reported_text(pubs))}</span>' if pubs else ""


def featured_entry(items, hi):
    """The featured story as shown: a member of a multi-item document is shown as its document's group."""
    return front_entry(doc_groups(items).get(doc_key(hi), [hi]))


# Plain-language expansions for acronyms shown in the panels, surfaced as hover
# tooltips (<abbr>) so non-specialists aren\u2019t lost. Educational only; no data change.
GLOSSARY = {
    "FDA": "US Food and Drug Administration",
    "EMA": "European Medicines Agency",
    "MHRA": "UK Medicines and Healthcare products Regulatory Agency",
    "NICE": "UK National Institute for Health and Care Excellence",
    "CMS": "US Centers for Medicare & Medicaid Services",
    "CADTH": "Canada\u2019s Drug Agency (formerly CADTH)",
    "IQWiG": "Germany\u2019s Institute for Quality and Efficiency in Health Care",
    "G-BA": "Germany\u2019s Federal Joint Committee (Gemeinsamer Bundesausschuss)",
    "HAS": "France\u2019s Haute Autorit\u00e9 de Sant\u00e9",
    "BfArM": "Germany\u2019s Federal Institute for Drugs and Medical Devices \u2014 regulator that also runs the DiGA reimbursement fast-track",
    "HIRA": "South Korea\u2019s Health Insurance Review & Assessment Service",
    "PBAC": "Australia\u2019s Pharmaceutical Benefits Advisory Committee",
    "MSAC": "Australia\u2019s Medical Services Advisory Committee",
    "PMDA": "Japan\u2019s Pharmaceuticals and Medical Devices Agency",
    "NMPA": "China\u2019s National Medical Products Administration",
    "TGA": "Australia\u2019s Therapeutic Goods Administration",
    "MFDS": "South Korea\u2019s Ministry of Food and Drug Safety",
    "HSA": "Singapore\u2019s Health Sciences Authority",
    "SFDA": "Saudi Food and Drug Authority",
    "SAHPRA": "South African Health Products Regulatory Authority",
    "NHSA": "China\u2019s National Healthcare Security Administration",
    "AIFA": "Italy\u2019s Medicines Agency (Agenzia Italiana del Farmaco) \u2014 drug regulator and pricing / reimbursement authority",
    "TLV": "Sweden\u2019s Dental and Pharmaceutical Benefits Agency",
    "ICER": "US Institute for Clinical and Economic Review",
    "Zorginstituut": "Netherlands\u2019 National Health Care Institute",
    "Swissmedic": "Switzerland\u2019s therapeutic products authority",
    "ACE": "Singapore\u2019s Agency for Care Effectiveness",
    "NECA": "South Korea\u2019s National Evidence-based Healthcare Collaborating Agency",
    "Chuikyo": "Japan\u2019s Central Social Insurance Medical Council",
    "HITAP": "Thailand\u2019s Health Intervention and Technology Assessment Program",
    "MOHAP": "UAE Ministry of Health and Prevention",
    "Health Canada": "Canada\u2019s federal health department",
    "ISPOR": "The Professional Society for Health Economics and Outcomes Research",
    "HTAi": "Health Technology Assessment international",
    "INAHTA": "International Network of Agencies for Health Technology Assessment",
    "DiGA": "Germany\u2019s fast-track reimbursement path for digital health apps",
    "NTAP": "US Medicare New Technology Add-on Payment",
    "CPT": "US Current Procedural Terminology billing codes",
}


def gloss(lbl):
    """Wrap a known acronym in an <abbr> tooltip; otherwise just escape it."""
    v = str(lbl)
    if v in GLOSSARY:
        return f'<abbr title="{html.escape(GLOSSARY[v])}">{html.escape(v)}</abbr>'
    return html.escape(v)


def _fmt_date(d):
    """Human-readable date for the Top Story ('21 Jul 2026'); honest when missing."""
    dt = _pdate(d)
    return f"{dt.day} {dt.strftime('%b %Y')}" if dt else "date unknown"


_KIND = {"research": "Research", "clinical": "Clinical", "regulation": "Regulatory",
         "heor": "Health economics", "access": "Reimbursement", "industry": "Industry"}


# ---- 2026-12-16 visual refresh: numbered figures, key points, article-style entries -------------------------------
FIG_NUM = "\u00a7"          # placeholder, numbered per page view by number_figures()
DECISION_LAYERS = ("regulation", "heor", "access")      # decision-related domains: burgundy bars
# 2.79: the regulator, HTA-body and payer panels count bodies across all domains (A4, A5, A7)
BODY_COUNTS_NOT_EXCLUSIVE = ("Body counts are across all domains, and a development is counted under each body its reports "
                             "name, so body counts need not sum to a domain total.")
# Figure 5 column headers (short, so the table fits the main column)
FIG_LAYER_LABEL = {"research": "Research", "clinical": "Clinical evidence", "regulation": "Regulatory",
                   "heor": "HEOR & HTA", "access": "Market access", "industry": "Industry & investment"}
HEADER_COUNTS = "{e} developments ({n} items)"     # masthead; the same counts as the first Key point
CAVEAT_LINE = "Automated, rule-based classification from titles and metadata \u2014 not an appraisal of evidence quality."
# 2026-12-20: said once per page, in "How to read the counts"; a figure links there ("How counts work")
BODY_PANEL_NOTE = "Bodies: attributed by rule from the source and the title. " + BODY_COUNTS_NOT_EXCLUSIVE
COUNTS_ID = "how-counts"
COUNTS_LINK = f'<a class="cntlink" href="#{COUNTS_ID}">How counts work</a>'
CITE_AS = "Cite as: Sarmah A. AI in Health Evidence Monitor. Daily build {date}, taxonomy {version}."
MAINTAINER = "Archita Sarmah, PhD"
DATELINE = "Daily briefing \u00b7 {weekday} {date}"       # the time is in the header only
BRIEFING_TITLE = "AI in healthcare today: evidence, regulation, HTA and coverage"
# Page sections: (anchor, label, h2 title, guiding question, short label for the narrow jump row). The guiding
# question is shown on the Briefing and Analysis only.
BRIEFING_SECTIONS = (("b-glance", "At a glance", "", ""),          # label only: the label is the h2
                     ("b-featured", "Featured", "", ""),
                     ("b-latest", "Latest", "", ""))
BRIEFING_LATEST_N = 8
COUNTS_DETECTED = "Detected: found in monitored sources; a zero is not proof that none exist."
ANALYSIS_SCOPE_NOTE = "Shows where attention is moving, not the whole market."
OF_NOTE_LABEL = "Of note:"
ANALYSIS_SECTIONS = (("overview", "Overview", "Developments by domain", "Where is activity today?", "Overview"),
                     ("evidence-generation", "Evidence generation", "Study design and clinical areas",
                      "What evidence is being produced?", "Evidence generation"),
                     ("institutional-assessment", "Institutional assessment", "Regulators, HTA bodies and formal decisions",
                      "What are regulators and HTA bodies doing?", "Assessment"),
                     ("routes-to-adoption", "Routes to adoption", "Payers, pathways and geography",
                      "Where are adoption signals, and where is activity detected?", "Adoption"),
                     ("over-time", "Over time", "Trends over 30 builds", "What is shifting?", "Over time"))
# Methods: one-open accordion, (id, title, description)
METHODS_SECTIONS = (("sources", "Sources", "Coverage, collection frequency and data handling"),
                    ("classification", "Classification", "Taxonomy, grouping and item types"),
                    ("ranking", "Ranking", "Prioritisation rules"),
                    ("validation", "Validation", "Accuracy, quality checks and build health"),
                    ("limitations", "Limitations", "Coverage gaps, uncertainty and known biases"),
                    ("questions", "Questions", "Frequently asked methodology questions"))
# old Methods anchors -> the accordion section that now holds that content
METHODS_ALIASES = {"trust-how": "validation", "trust": "validation",
                   "build-health": "validation", "an-reliability": "validation", "reliability": "validation",
                   "pipeline": "sources", "rules": "classification", "faq": "questions"}
EVIDENCE_SECTIONS = (("ev-search", "Search and filter", "Find developments"), ("ev-results", "Results", ""),
                     ("ev-follow", "Follow", "Topic streams"))
ABOUT_SECTIONS = (("purpose", "Purpose", "What it is, and is not"),
                  ("distinction", "Key distinction", "Different decisions, different bodies"),
                  ("audience", "For", ""), ("maintained", "Maintained by", ""),     # these two: one row, label only
                  ("licence", "Licence", ""))
# the licence line: README, About and LICENSE-DATA (2026-12-21); the reports' cite block is unchanged
LICENCE_LINE = ("Code: MIT. Data, reports and classifications: CC BY 4.0. Third-party titles and links remain \u00a9 "
                "their publishers.")
# the "For" line names the audience of the lead (W1_WHAT), in the same order (2026-12-19)
ABOUT_AUDIENCE = ("Clinical AI researchers \u00b7 healthcare practitioners \u00b7 developers \u00b7 HTA, HEOR, regulatory "
                  "science and market access")
REBUILT_LINE = "Rebuilt daily (scheduled from 07:13 UTC, with retries later in the day)."
ABOUT_BUILT = ("Reproducible rules, no language model; dates from the source; no causal claims; open source, "
               "no tracking.")
ABOUT_NOT_SUBSTITUTE = ("It is not a substitute for regulatory assessment, critical appraisal of evidence, HTA or "
                        "reimbursement analysis.")
ABOUT_LEAD = W1_WHAT                 # 2.79: the About lead and the README's first paragraph are one text
# old Analysis anchors -> the section panel that now holds that content
ANCHOR_ALIASES = {"an-landscape": "overview", "an-overview": "overview", "an-evidence": "evidence-generation",
                  "an-evidence-generation": "evidence-generation", "an-decisions": "institutional-assessment",
                  "an-assessment": "institutional-assessment", "an-geography": "routes-to-adoption",
                  "an-adoption": "routes-to-adoption", "an-trends": "over-time", "an-over-time": "over-time",
                  "an-reliability": "methods.html#validation"}
FEATURED_RULE_LINE = ("Featured, per domain. Regulatory and Market access: the highest-ranked item from an official channel "
                      "(a regulator, HTA body or payer) dated in the last 30 days. Otherwise, and for Clinical evidence: "
                      "the highest-ranked primary or official-source item dated in the last 72 hours, else the last 7 days; a secondary report only when no primary or official-source item of "
                      "that domain is dated in the last 7 days, and only with a direct link to the article. A domain with "
                      "no item in its window has no slot, and with fewer than two slots filled the section is not shown. "
                      "Clinical evidence prefers a journal-indexed article with an identified study design, then one "
                      "whose design is not stated, then a preprint, then a trial registration. An item the relevance "
                      "check could read only by its title (no abstract or registry description available) is not featured. "
                      "The Regulatory slot takes only an item from a regulator, or one that reports a formal "
                      "regulatory decision or a proposed decision. Clinical evidence and Research: only an item whose "
                      "title names AI or an AI method (the relevance check\u2019s vocabulary).")
A6_COLS = (("formal_regulatory_decision", "Regulatory decisions"), ("formal_hta_recommendation", "HTA recommendations"),
           ("coverage_or_payment_change", "Coverage or payment"), ("proposed_decision", "Proposals"),
           ("adoption_procurement", "Adoption / procurement"))
A6_COVERAGE = {"formal_regulatory_decision": "authorisations", "formal_hta_recommendation": "hta",
               "coverage_or_payment_change": "payer"}
ZERO_MARK = "0\u2020"                  # a zero in a table; one footnote under the table explains it
ZERO_FOOTNOTE = "\u2020 None identified in monitored records, not none made."


def zero_footnote_html(table):
    """The one footnote under a table that has a marked zero, else ''."""
    return f'<p class="zfoot">{ZERO_FOOTNOTE}</p>' if ZERO_MARK in table else ""


def table_count_html(e, n):
    """A table cell's count: units_html, or the marked zero."""
    return ZERO_MARK if not e and not n else units_html(e, n)


def design_reconciliation(covered, total, record_covered=None):
    """The A2 footnote: how much of the clinical evidence count (A1) the study-design distribution covers; when record
    status covers all of them too, one sentence for both."""
    if covered == total and record_covered == total:
        return f"Study design and record status cover all {total} clinical evidence developments."
    if covered == total:
        return f"Covers all {total} clinical evidence developments."
    return (f"Study-design distribution covers {covered} of {total} clinical evidence developments; the remaining "
            f"{total - covered} have no applicable study-design classification.")


# 2026-12-17: regulatory items by source role (A4 data note). official: the regulator's or an official body's own channel;
# unconfirmed reports: a reported authorisation that no official source confirms; secondary: every other report.
REG_ROLE_LINE = ("By source role: official {official} \u00b7 secondary {secondary} \u00b7 unconfirmed reports "
                 "{unconfirmed} (regulatory items).")
REG_ROLE_DEF = ("Official: the regulator's or an official body's own channel; unconfirmed reports: a reported "
                "authorisation that no official source confirms; secondary: every other report.")


def regulatory_role_counts(items):
    """{official, secondary, unconfirmed}: the Regulatory domain's items by source role (2026-12-17)."""
    c = {"official": 0, "secondary": 0, "unconfirmed": 0}
    for i in items:
        if i.get("layer") != "regulation":
            continue
        if (i.get("etype") or classify_evidence(i)[0]) == REPORTED_AUTH:
            c["unconfirmed"] += 1
        elif source_role(i) == "official":
            c["official"] += 1
        else:
            c["secondary"] += 1
    return c


def regulatory_role_html(items):
    c = regulatory_role_counts(items)
    return (f'<span class="roles" data-official="{c["official"]}" data-secondary="{c["secondary"]}" '
            f'data-unconfirmed="{c["unconfirmed"]}">{html.escape(REG_ROLE_LINE.format(**c))}</span> '
            + html.escape(REG_ROLE_DEF))


def section_html(sid, label, title, body, question="", beside=""):
    """A page section: a small caps label above a plain serif h2, an optional guiding question, the body. Without a
    title the label is the section's heading. `beside`: an element shown next to the label (an info toggle)."""
    if not title:
        head = f'<h2 class="sec-l">{html.escape(label)}</h2>'
    else:
        head = f'<p class="sec-l">{html.escape(label)}</p>'
    if beside:
        head = f'<div class="sec-lrow">{head}{beside}</div>'
    return (f'<section class="psec" id="{sid}">{head}'
            + (f'<h2 class="sec-h">{html.escape(title)}</h2>' if title else "")
            + (f'<p class="sec-q">{html.escape(question)}</p>' if question else "") + body + '</section>')


def info_toggle(label, lines, cls="", tid=""):
    """A small expandable note ("ⓘ How to read the counts"): native details/summary, keyboard accessible; without
    JavaScript it works the same."""
    body = ('<ul>' + "".join(f"<li>{html.escape(x)}</li>" for x in lines) + '</ul>') if len(lines) > 1 else \
        f'<p>{html.escape(lines[0])}</p>'
    return (f'<details class="howto{(" " + cls) if cls else ""}"{f" id={chr(34)}{tid}{chr(34)}" if tid else ""}><summary><span class="howto-i" aria-hidden="true">'
            f'\u24d8</span> {html.escape(label)}</summary><div class="howto-b">{body}</div></details>')


def counts_lines(extra=()):
    """The lines of "How to read the counts": the developments definition, the other units, and "detected"."""
    return [DEVELOPMENTS_DEF] + UNITS_LEGEND.rstrip(".").split(" \u00b7 ")[1:] + [COUNTS_DETECTED] + list(extra)


def counts_toggle(extra=()):
    return info_toggle("How to read the counts", [x if x.endswith(".") else x + "." for x in counts_lines(extra)],
                       tid=COUNTS_ID)


def dterm(word="developments"):
    """'developments' where it labels a number: a focusable term with its definition on hover and focus."""
    return (f'<span class="dterm" tabindex="0" aria-describedby="def-dev" data-def="{html.escape(DEVELOPMENTS_DEF)}">'
            f'{html.escape(word)}</span>')


def toc_html(entries, cls="toc", label="On this page"):
    """Side contents ("On this page"): [(anchor, label, short label)]; the short label is used in the narrow jump row."""
    def _a(a, full, short):
        if short and short != full:
            # the short label (narrow screens) is CSS-generated from data-s, so the text layer reads the full label
            # once; the accessible name is the full label on every width
            return (f'<a class="hs" href="#{a}" aria-label="{html.escape(full)}" data-s="{html.escape(short)}">'
                    f'<span class="toc-f">{html.escape(full)}</span></a>')
        return f'<a href="#{a}">{html.escape(full)}</a>'
    return (f'<nav class="{cls}" aria-label="{html.escape(label)}"><p class="toc-h">On this page</p><ul>'
            + "".join(f"<li>{_a(a, f, sh)}</li>" for a, f, sh in entries) + '</ul></nav>')
# Key points: fixed count templates only, each shown only when its condition holds (no interpretation, no causal or
# evaluative words). (singular, plural) where the count decides the verb.
KEY_POINT_TEMPLATES = {
    "developments": ("{e} development was detected in monitored sources{typical}.",
                     "{e} developments were detected in monitored sources{typical}."),
    "typical": " (typical: about {t})",
    "clinical": ("{c} was a clinical evidence development.", "{c} were clinical evidence developments."),
    "clinical_design": ("{c} was a clinical evidence development, with no study design stated in the title or summary.",
                        "{c} were clinical evidence developments; {d} had no study design stated in the title or summary."),
    # 2026-12-16: one count line; a zero reads as a count detected in monitored sources, never as absence
    "formal": "Detected in monitored sources: {parts}.",
    "formal_none": "{names}: none identified in monitored records.",
    "payment": ("{p} coverage or payment change", "{p} coverage or payment changes"),
    "regulatory": ("{r} formal regulatory decision", "{r} formal regulatory decisions"),
    "hta": ("{h} formal HTA recommendation", "{h} formal HTA recommendations"),
    "cluster": "One {body}{kind} accounted for {k} of this build\u2019s regulatory reports.",
}
KEY_POINT_CLUSTER_MIN = 3
KEY_POINT_TYPICAL_MIN, KEY_POINT_TYPICAL_WINDOW = 7, 28   # "typical" needs 7+ earlier builds with an events total
_CLUSTER_KIND = {"proposed_decision": "consultation", "formal_regulatory_decision": "decision",
                 "formal_hta_recommendation": "recommendation", "coverage_or_payment_change": "coverage or payment change"}


def _and_list(xs):
    """'a', 'a and b', 'a, b and c'."""
    xs = list(xs)
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


SHARE_WORDS = ((1, 2, "half"), (1, 3, "a third"), (2, 3, "two-thirds"), (1, 4, "a quarter"), (3, 4, "three-quarters"))


SHARE_MIN_N, SHARE_MIN_TOTAL = 5, 10


def share_text(n, total):
    """A share in a prose sentence (never in a chart, table or export), the exact figure always given: 'about a third
    (26 of 79)'. A fraction word only within 3 percentage points of the true share, else the nearest 5%; a total under 10 or a count under 5 as the exact count ('4 of 5',
    '1 of 19'); 'none' and 'all' only when exactly true. Integer arithmetic, so no float edge."""
    if total < SHARE_MIN_TOTAL:
        return f"{n} of {total}"
    if n == 0 or n == total:
        return "all" if n else "none"
    if n < SHARE_MIN_N:
        return f"{n} of {total}"
    exact = f"({n} of {total})"
    # |n/total - p/q| <= 3/100, the nearest word first
    near = sorted((abs(n * q - p * total) / (total * q), w) for p, q, w in SHARE_WORDS
                  if 100 * abs(n * q - p * total) <= 3 * total * q)
    if near:
        return f"about {near[0][1]} {exact}"
    pct = 5 * ((40 * n + total) // (2 * total))                     # the nearest 5%, halves up
    if pct in (0, 100):                                             # not zero, not all: never "about 0%" or "about 100%"
        return f"{'under 5%' if pct == 0 else 'over 95%'} {exact}"
    return f"about {pct}% {exact}"


def _pl(n, pair):
    return pair[0] if n == 1 else pair[1]


def _cap1(t):
    return t[:1].upper() + t[1:]


def _item_body(i):
    """The first monitored body named by an item's source or title (the body-panel attribution rule), or ''."""
    src = i.get("source", "")
    text = (src + " " + i.get("title", "") + " " + i.get("summary", "")).lower()
    for b in BODY_ROLE:
        if source_is_body(i, b) or (b in SAFE_TEXT_BODIES and re.search(rf"\b{re.escape(b.lower())}\b", text)):
            return b
    return ""


def key_points(items, o, history=None):
    """3-4 Key points from the fixed templates (KEY_POINT_TEMPLATES); plain text, each only when its condition holds."""
    T = KEY_POINT_TEMPLATES
    out = []
    n, e = len(items), o.get("events_total", len(items))
    # "typical" compares events with events: shown only once the history carries an events total per build
    _comp, _restart = comparable_history(history)
    prior = [h["events_total"] for h in ([] if _restart else _comp[:-1])
             if isinstance(h.get("events_total"), int) and not isinstance(h.get("events_total"), bool)]
    prior = prior[-KEY_POINT_TYPICAL_WINDOW:]
    typical = (T["typical"].format(t=f"{sum(prior) / len(prior):.0f}") if len(prior) >= KEY_POINT_TYPICAL_MIN
               else "")
    out.append(_pl(e, T["developments"]).format(e=e, typical=typical))
    c = (o.get("layer_events") or {}).get("clinical", o["layers"].get("clinical", 0))
    if c:
        d = dict(clinical_design_breakdown(items)).get(DESIGN_NOT_STATED, 0)
        out.append(_pl(c, T["clinical_design"] if d else T["clinical"]).format(c=c, d=share_text(d, c)))
    mc = o.get("materiality_events") or o.get("materiality") or {}      # developments, as the key-figure strip
    p, r, h = (mc.get("coverage_or_payment_change", 0), mc.get("formal_regulatory_decision", 0),
               mc.get("formal_hta_recommendation", 0))
    parts = [(p, _pl(p, T["payment"]).format(p=p), "coverage or payment changes"),
             (r, _pl(r, T["regulatory"]).format(r=r), "formal regulatory decisions"),
             (h, _pl(h, T["hta"]).format(h=h), "formal HTA recommendations")]
    found, none = [t for v, t, _n in parts if v], [nm for v, _t, nm in parts if not v]
    line = T["formal"].format(parts=_and_list(found)) if found else ""
    if none:                                       # 2026-12-17: a zero reads "none identified in monitored records"
        line = (line + " " if line else "") + T["formal_none"].format(names=_cap1(_and_list(none)))
    out.append(line)
    reg = [i for i in items if i.get("layer") == "regulation"]
    groups = {}
    for i in reg:
        groups.setdefault(i.get("cluster_id") or ("ev-" + str(i.get("id", ""))), []).append(i)
    if groups:
        big = max(groups.values(), key=len)
        if len(big) >= KEY_POINT_CLUSTER_MIN:
            lead = next((i for i in big if i.get("is_primary", True)), big[0])
            body = _item_body(lead)
            kind = _CLUSTER_KIND.get(_materiality_of(lead), "development")
            out.append(T["cluster"].format(body=(body + " ") if body else "", kind=kind, k=len(big)))
    return out[:4]


def of_note(items, o, history=None):
    """The Briefing's "Of note" points: the Key points the key-figure strip does not already show — the developments
    line only when it carries the "typical" comparison, and the largest regulatory cluster. Each only when its
    condition holds; [] when none does."""
    kp = key_points(items, o, history)
    out = [kp[0]] if KEY_POINT_TEMPLATES["typical"].split("{")[0] in kp[0] else []
    cl = KEY_POINT_TEMPLATES["cluster"].split("{")[0]
    return out + [x for x in kp if x.startswith(cl)]


# 2026-12-16: the Briefing's key-figure strip (counts only), above the Key points
KEY_FIGURES = (("developments", "developments"), ("clinical", "clinical evidence developments"),
               ("coverage_or_payment_change", "coverage or payment changes detected"),
               ("formal_regulatory_decision", "regulatory decisions detected"),
               ("formal_hta_recommendation", "HTA recommendations detected"))
DEVELOPMENTS_DEF = ("Developments: distinct developments after grouping reports of the same event; the item count "
                    "is in small text where it differs.")


def key_figures(items, o):
    """[(key, label, developments, small text)] for the key-figure strip: the same numbers as the Key points;
    the item count is the small text where it differs."""
    mc, me = o.get("materiality") or {}, o.get("materiality_events") or o.get("materiality") or {}
    n, e = len(items), o.get("events_total", len(items))
    out = []
    for k, lbl in KEY_FIGURES:
        if k == "developments":
            v, m = e, n
        elif k == "clinical":
            v = (o.get("layer_events") or {}).get("clinical", o["layers"].get("clinical", 0))
            out.append((k, lbl, v, design_not_identified_short(items, v)))
            continue
        else:
            v, m = me.get(k, 0), mc.get(k, 0)
        out.append((k, lbl, v, f"{m} items" if (m != v or k == "developments") else ""))
    return out


# a key figure whose count is zero reads "<name>: none identified in monitored records"
KEY_FIGURE_NAME = {"clinical": "Clinical evidence developments",
                   "coverage_or_payment_change": "Coverage or payment changes",
                   "formal_regulatory_decision": "Regulatory decisions",
                   "formal_hta_recommendation": "HTA recommendations"}


def key_figures_html(items, o):
    def _cell(k, lbl, v, sm):
        if not v and k in KEY_FIGURE_NAME:
            return (f'<li class="kf-c" data-kf="{k}" data-v="0"><span class="kf-l">'
                    f'{html.escape(KEY_FIGURE_NAME[k])}:</span> <span class="kf-z">{NONE_IDENTIFIED}</span></li>')
        return (f'<li class="kf-c" data-kf="{k}" data-v="{v}"><span class="kf-v">{v}</span> <span class="kf-l">'
                + (dterm(lbl) if k == "developments" else html.escape(lbl)) + '</span>'
                + (f'{VH_SEP}<span class="kf-s">{html.escape(sm)}</span>' if sm else "") + '</li>')
    cells = "".join(_cell(*x) for x in key_figures(items, o))
    return f'<ul class="kf" aria-label="Key figures">{cells}</ul>'


def domain_stack_html(o):
    """The Briefing's thin stacked bar of developments by domain (decision-related domains in burgundy shades, the
    others grey), a one-line legend with the counts (each a link to that domain in Evidence), and "Analysis →"."""
    ev, it = o.get("layer_events") or {}, o["layers"]
    vals = {k: ev.get(k, it.get(k, 0)) for k in LAYERS}
    tot = sum(vals.values()) or 1
    seg = "".join(f'<span style="width:{vals[k] / tot * 100:.2f}%;background:var(--st-{k})"></span>'
                  for k in LAYERS if vals[k])
    aria = "Developments by domain: " + ", ".join(f"{FIG_LAYER_LABEL[k]} {vals[k]}" for k in LAYERS)
    def _dual(k):                 # the visible count is developments; the text layer adds the unit and the items
        e, n = vals[k], it.get(k, 0)
        return f'<span class="vh"> {_dev_word(e)}' + (f' \u00b7 {n} items' if e != n else "") + '</span>'
    leg = VH_SEP.join(
        f'<a class="dsl" aria-label="{html.escape(FIG_LAYER_LABEL[k])}: {dual_count_text(vals[k], it.get(k, 0))}" '
        f'href="evidence.html?layer={k}" data-layer="{k}" data-items="{it.get(k, 0)}">'
        f'<i style="background:var(--st-{k})"></i>{html.escape(FIG_LAYER_LABEL[k])} '
        f'<b data-events="{vals[k]}">{vals[k]}</b>{_dual(k)}</a>' for k in LAYERS)
    return (f'<div class="dsbar" role="img" aria-label="{html.escape(aria)}">{seg}</div>'
            f'<p class="dsleg">{leg}{VH_SEP}<a class="dsmore" href="analysis.html">Analysis \u2192</a></p>')


# Source coverage for the formal-decision columns of A6, from the coverage table: in how many of the jurisdictions the
# site counts everywhere (coverage_jurisdiction_count: the US and UK sub-rows count once, the global / multilateral
# row is left out, a jurisdiction needs at least one source) that kind of decision is monitored by an official feed
# or database in at least one of its rows. One denominator on every page.
_COV_OFFICIAL_DEPTH = ("database", "official feed")


def coverage_unit(key):
    """The jurisdiction a coverage-table row belongs to (us-fda, us-cms, us-other -> us; uk-mhra, uk-nice -> uk)."""
    return key.split("-")[0] if key.startswith(("us-", "uk-")) else key


def coverage_official_count(summary, cat):
    """Jurisdictions (as coverage_jurisdiction_count counts them) with an official feed or database for `cat`."""
    return len({coverage_unit(r["key"]) for r in summary
                if r.get("sources") and r["key"] != "global" and r.get(cat) in _COV_OFFICIAL_DEPTH})


FDA_LIST_N, FDA_UPDATE_LINE_DAYS = 10, 30
FDA_RECENT_LAG = "The FDA updates this list periodically, so the latest decisions appear with a delay."
# 2026-12-20: the panel reads the FDA's own list of AI-enabled devices. The earlier query searched openFDA for AI words in
# the device NAME, which hardly any listed device has ("BoneXpert", "Rapid Platform"), so it found almost none of them (4 of 276 for January to September 2026).
# 2026-12-21: FDA renamed the list "Super Intelligence-Enabled Medical Devices" and moved it (content current as of
# 9 December 2026); the old address redirects here. One address for the Analysis panel and the monthly reports.
FDA_AI_LIST_PAGE = ("https://www.fda.gov/medical-devices/super-intelligence-enabled-medical-devices/"
                    "list-super-intelligence-enabled-medical-devices")
_FDA_DEVICE_LINK = (("DEN", "De Novo", "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpmn/denovo.cfm?id="),
                    ("K", "510(k)", "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpmn/pmn.cfm?ID="),
                    ("P", "PMA", "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpma/pma.cfm?id="))


def fda_device_url(num):
    """The FDA database page of a listed device, by its number (De Novo, 510(k) or PMA); FDA's list otherwise."""
    return next((u + num for p, _k, u in _FDA_DEVICE_LINK if num.startswith(p)), FDA_AI_LIST_PAGE)


def _us_date(s):
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", s or "")
    return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}" if m else ""


def fda_list_page(page_html):
    """(CSV link, date the page was last updated) from the FDA list page; '' for what it does not give."""
    m = re.search(r'href="([^"]+)"[^>]*>\s*(?:<[^>]+>\s*)*Download a CSV', page_html or "", re.I)
    txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page_html or ""))
    d = re.search(r"Content current as of:?\s*(\d{1,2}/\d{1,2}/\d{4})", txt, re.I)
    return (html.unescape(m.group(1)) if m else ""), _us_date(d.group(1) if d else "")


def parse_fda_list(text):
    """The FDA list's CSV as rows: {number, device, company, pathway, date (of the decision), url}."""
    import csv, io
    out = []
    for r in csv.DictReader(io.StringIO((text or "").lstrip("\ufeff"))):
        name, num = (r.get("Device") or "").strip(), (r.get("Submission Number") or "").strip().upper()
        if not name or not num:
            continue
        kind, link = next((k for p, k, _u in _FDA_DEVICE_LINK if num.startswith(p)), ""), fda_device_url(num)
        who = (r.get("Company") or "").strip()
        out.append({"number": num, "device": name, "company": who, "pathway": kind,
                    "date": _us_date(r.get("Date of Final Decision")), "url": link})
    return out


def fetch_fda_list(get=None):
    """(rows, updated, error): the FDA's public list of AI-enabled devices, from the CSV its page links to."""
    get = get or fetch
    try:
        p = get(FDA_AI_LIST_PAGE, headers=PAGE_HEADERS, timeout=60)
        p.raise_for_status()
        link, updated = fda_list_page(p.content.decode("utf-8", errors="replace"))
        if not link:
            return [], updated, "no CSV link on the page"
        c = get(urljoin(FDA_AI_LIST_PAGE, link), headers=UA, timeout=90)
        c.raise_for_status()
        rows = parse_fda_list(c.content.decode("utf-8-sig", errors="replace"))
        return rows, updated, "" if rows else "the CSV has no rows"
    except Exception as e:
        return [], "", type(e).__name__


# 2026-12-23: FDA adds devices to its list in batches, a few times a year. The site shows the latest update (the devices
# the list gained, not the whole list) on Analysis, one line on the Briefing while it is recent, and a CSV of all of them.
# Display only: a listed device is never made a feed item, so no count of items, developments or decisions moves.
# The numbers read so far are kept in the build's cache. The first read has nothing to compare with: the update of
# 9 December 2026 added the decisions after 29 June 2026, the latest of the list before it.
FDA_LIST_STATE = "fda-list:state"
FDA_LIST_SEED = {"updated": "2026-12-09", "latest": "2026-09-30", "previous_latest": "2026-06-29"}
FDA_LIST_CSV = "fda-list-latest.csv"


def fda_list_panel(rows, updated, error, cache, now=None):
    """The latest update of FDA's list: {ok, updated (page date), list_date, n, first, last, rows (newest decision
    first)}. Reads and writes the stored state in cache; n is 0 when what was added is not known."""
    if error or not rows:
        return {"ok": False, "updated": updated, "list_date": "", "n": 0, "first": "", "last": "", "rows": []}
    now = now or datetime.now(timezone.utc)
    st, nums = dict(cache.get(FDA_LIST_STATE) or {}), {r["number"] for r in rows}
    if st.get("numbers"):
        new = nums - set(st["numbers"])
        if new:
            st.update(list_date=updated or now.date().isoformat(), added=sorted(new))
    elif max(r["date"] for r in rows) == FDA_LIST_SEED["latest"]:
        st.update(list_date=FDA_LIST_SEED["updated"],
                  added=sorted({r["number"] for r in rows if r["date"] > FDA_LIST_SEED["previous_latest"]}))
    st.update(numbers=sorted(nums | set(st.get("numbers") or [])), seen=now.isoformat())
    cache[FDA_LIST_STATE] = st
    keep = set(st.get("added") or [])
    add = sorted({r["number"]: r for r in rows if r["number"] in keep}.values(), key=lambda r: r["device"].lower())
    add.sort(key=lambda r: r["date"], reverse=True)
    dates = [r["date"] for r in add if r["date"]]
    return {"ok": True, "updated": updated, "list_date": st.get("list_date", ""), "n": len(add),
            "first": min(dates, default=""), "last": max(dates, default=""), "rows": add}


def month_range_text(first, last):
    """"July-September 2026" (en dash), "September 2026" or "December 2026-February 2027"."""
    a, z = _pdate(first or ""), _pdate(last or "")
    if not a or not z:
        return ""
    if (a.year, a.month) == (z.year, z.month):
        return f"{z:%B %Y}"
    return (f"{a:%B}" if a.year == z.year else f"{a:%B %Y}") + f"\u2013{z:%B %Y}"


def _day_text(iso):
    d = _pdate(iso or "")
    return f"{d.day} {d:%b %Y}" if d else ""


def fda_list_html(p):
    """Analysis -> Institutional assessment: the latest update of FDA's list of AI-enabled devices (up to 10 devices, all
    in the CSV). p: fda_list_panel; None (not fetched, e.g. a test page) shows nothing."""
    if p is None:
        return ""
    head = '<div class="fdar" id="fda-list"><h3 class="subh">Recent FDA AI-enabled device authorisations</h3><p class="psub">'
    link = f'<a href="{FDA_AI_LIST_PAGE}" rel="noopener">FDA\u2019s list</a>'
    about = ("The list is FDA\u2019s Super Intelligence-Enabled Medical Devices (formerly AI-enabled). "
             f"{html.escape(FDA_RECENT_LAG)} This panel is for reference: it adds no feed items and no formal decisions.")
    if not p.get("ok"):
        return head + f"{link} could not be read in this build. {about}</p></div>"
    if not p["n"]:
        on = f", updated {html.escape(_day_text(p['updated']))}" if p.get("updated") else ""
        return head + f"{link}{on}. {about}</p></div>"
    def short(t):
        return t if len(t) <= 110 else t[:109].rstrip() + "\u2026"
    li = "".join(f'<li><a href="{safe_url(r["url"])}" rel="noopener">{html.escape(short(r["device"]))}</a><span class="fdar-m">'
                 + "".join(_DOT + html.escape(x) for x in (r["company"], r["pathway"], r["number"], _day_text(r["date"])) if x)
                 + '</span></li>' for r in p["rows"][:FDA_LIST_N])
    s = "" if p["n"] == 1 else "s"
    return (head + f'{link}, updated {html.escape(_day_text(p["list_date"]))}: {p["n"]} device{s} added '
            f'(decisions {_day_text(p["first"])}\u2013{_day_text(p["last"])}). {about}</p><ul class="fdar-l">{li}</ul>'
            f'<p class="psub">{min(p["n"], FDA_LIST_N)} of {p["n"]} shown, newest decision first. '
            f'<a href="data/{FDA_LIST_CSV}" download>Download all {p["n"]} (CSV)</a></p></div>')


def fda_update_line_html(p, today):
    """The Briefing's one line on FDA's list, while its latest update is at most 30 days old; '' otherwise."""
    d = _pdate((p or {}).get("list_date") or "")
    if not p or not p["n"] or not d or not 0 <= (today - d).days <= FDA_UPDATE_LINE_DAYS:
        return ""
    s = "" if p["n"] == 1 else "s"
    return (f'<p class="psub fdaup"><a href="analysis.html#fda-list">FDA updated its AI-device list on {d.day} {d:%B %Y}: '
            f'{p["n"]} device{s} added (decided {month_range_text(p["first"], p["last"])}) \u2192</a></p>')


def write_fda_list_csv(p):
    """docs/data/fda-list-latest.csv: every device of the latest update. A failed read, or an update whose additions are
    not known, leaves the published file as it is."""
    if not p or not p.get("ok") or not p["n"]:
        return
    import csv, io
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["number", "device", "company", "pathway", "decision_date", "list_date", "link"])
    for r in p["rows"]:
        w.writerow([_csv_safe(x) for x in (r["number"], r["device"], r["company"], r["pathway"], r["date"], p["list_date"], r["url"])])
    (DOCS / "data").mkdir(parents=True, exist_ok=True)
    (DOCS / "data" / FDA_LIST_CSV).write_text(buf.getvalue(), encoding="utf-8-sig")


def a6_direct_note_html(cov_summary):
    """The note above A6: in how many jurisdictions formal decisions are monitored directly (an official feed or
    database), from the coverage table; elsewhere through news searches."""
    if not cov_summary:
        return ""
    tot = coverage_jurisdiction_count(cov_summary)
    reg, hta, pay = (coverage_official_count(cov_summary, c) for c in ("authorisations", "hta", "payer"))
    return (f'<p class="a6-direct">Of {jurisdictions_text(tot)}, formal decisions are monitored directly in '
            f'{share_text(reg, tot)} for regulatory decisions, {share_text(hta, tot)} for HTA and {share_text(pay, tot)} '
            'for payers; elsewhere through news searches.</p>')


# 2026-12-17: the build status is two statuses. "Publication checks: passed" (a published build passed every check that
# withholds a build); "Source retrieval: complete", or "partial (N of M failed)" when a source failed retrieval.
PUBLICATION_CHECKS = "Publication checks: passed"


def build_status_counts(health):
    """The build's source counts as build.json records them: errored_sources, fallback_sources, sources_expected."""
    h = health or {}
    return {"failed": len(h.get("failed", []) or []), "fallback": len(h.get("fallback", []) or []),
            "sources": h.get("expected") or 0}


def source_retrieval_status(health):
    """'Source retrieval: complete' or 'Source retrieval: partial (N of M failed)' (2026-12-17)."""
    c = build_status_counts(health)
    if not c["failed"]:
        return "Source retrieval: complete"
    return f"Source retrieval: partial ({c['failed']} of {c['sources']} failed)"


def build_status_line(health):
    """The build's two statuses, as Build details (every page's footer) states them."""
    return f"{PUBLICATION_CHECKS} \u00b7 {source_retrieval_status(health)}"


def last_update_status(health):
    """The status line (footer, Analysis), without a time (the header has the one timestamp): 'Last update: all sources
    retrieved' or 'Last update: partial (1 source failed)'. The two detailed statuses are in Build details."""
    n = build_status_counts(health)["failed"]
    return ("Last update: all sources retrieved" if not n else
            f"Last update: partial ({n} source{'' if n == 1 else 's'} failed)")


def failed_retrieval_text(n):
    """'1 source failed retrieval' / '8 sources failed retrieval' (2026-12-17)."""
    return f"{n} source failed retrieval" if n == 1 else f"{n} sources failed retrieval"


def figure_html(title, body, note="", sub="", fid="", num=None, counts=False):
    """A numbered figure: 'Figure n. Title', an optional subtitle, the body, and a 'Data note.' line with what is
    specific to the figure (none when nothing is). counts=True adds the "How counts work" link. The note and the
    subtitle mention small item counts only when the body shows one."""
    n = FIG_NUM if num is None else str(num)
    return (f'<figure class="fig"{f" id={chr(34)}{fid}{chr(34)}" if fid else ""}>'
            f'<figcaption class="fig-t"><span class="fig-n">Figure {n}.</span> {title}</figcaption>'
            + (f'<div class="fig-s">{sub}</div>' if sub else "") + body
            + (f'<p class="fig-note"><b>Data note.</b> {note}{" " + COUNTS_LINK if counts else ""}</p>' if note else
               f'<p class="fig-note">{COUNTS_LINK}</p>' if counts else "") + '</figure>')


FIG_PREFIX = {"overview": "B", "feed": "E", "analysis": "A", "sources": "M", "about": "C"}
_FIG_RE = re.compile(r'<figure class="fig"(?P<a>[^>]*)>(?P<b>(?:(?!<figure).)*?)<span class="fig-n">Figure '
                     + FIG_NUM + r'\.</span>', re.S)


def number_figures(fragment, prefix="", start=1):
    """Number the figures of one page in order with the page's prefix: Figure A1, Figure A2, ...; a figure without an
    id gets id="fig-a1" (unique across the site)."""
    k = [start - 1]

    def _n(m):
        k[0] += 1
        num = f"{prefix}{k[0]}"
        a = m.group("a") if ' id="' in m.group("a") else f' id="fig-{num.lower()}"' + m.group("a")
        return f'<figure class="fig"{a}>{m.group("b")}<span class="fig-n">Figure {num}.</span>'
    return _FIG_RE.sub(_n, fragment)


def domain_bars_html(o, show_items=False, extra=None):
    """Developments by domain in two half-columns: the domains that are not decision-related on the left (evidence
    generation, market context), the decision-related ones on the right; events, not items. One scale for both."""
    ev, it = o.get("layer_events") or {}, o["layers"]
    vals = {k: ev.get(k, it.get(k, 0)) for k in LAYERS}
    peak = max(vals.values() or [1]) or 1
    halves = ([d for d in DIMENSIONS if not set(d[2]) & set(DECISION_LAYERS)],
              [d for d in DIMENSIONS if set(d[2]) & set(DECISION_LAYERS)])
    cols = []
    for dims in halves:
        cols.append(_domain_bar_rows(dims, vals, it, peak, extra))
    return ('<div class="hbars" role="group" aria-label="Developments by domain">'
            + "".join(f'<div class="hcol">{c}</div>' for c in cols) + '</div>')


def _domain_bar_rows(dims, vals, it, peak, extra):
    out = ""
    for name, _hint, ks in dims:
        out += f'<div class="fig-grp">{html.escape(name)}</div>'
        for j, k in enumerate(ks):
            if j:
                out += VH_SEP          # consecutive bars do not run together in the text layer
            e, n = vals[k], it.get(k, 0)
            small = f'<small>{VH_SEP}{n} items</small>' if e != n else ""
            ex = (extra or {}).get(k)
            if ex:
                small += f'<small class="hb-d">{VH_SEP}{ex}</small>'
            # the text layer reads "Regulatory: 15 developments \u00b7 19 items \u00b7 \u25b22"; so does the link's name
            name = f"{FIG_LAYER_LABEL[k]}: {dual_count_text(e, n)}" + (f" \u00b7 {_plain(ex)}" if ex else "")
            out += (f'<a class="hb" aria-label="{html.escape(name)}" href="evidence.html?layer={k}" data-layer="{k}" '
                    f'data-items="{n}">'
                    f'<span class="hb-l">{html.escape(FIG_LAYER_LABEL[k])}<span class="vh">: </span></span>'
                    f'<span class="hb-t"><span class="hb-f{" dec" if k in DECISION_LAYERS else ""}" '
                    f'style="width:{e / peak * 100:.1f}%"></span></span>'
                    f'<span class="hb-v" data-events="{e}">{e}<span class="vh"> {_dev_word(e)}</span>{small}</span></a>')
    return out


# 2026-12-17 (2026-12-17): a zero count reads as none identified in the records the monitor reads, never as absence
NONE_IDENTIFIED = "none identified in monitored records"
NONE_SHORT = "none identified"          # the topic streams list: one line per stream, nothing cut off
DESIGN_SHADES = ("var(--ds-0)", "var(--ds-1)", "var(--ds-2)", "var(--ds-3)", "var(--ds-4)")


def design_colour(label, idx):
    if label == DESIGN_NOT_STATED:
        return "var(--ds-ns)"
    if label == "Unknown":
        return "var(--ds-unk)"
    return DESIGN_SHADES[idx % len(DESIGN_SHADES)]


_DOT = " \u00b7 "


def entry_html(e, lead=False, why=None, flag="Featured"):
    """One article-style entry: outlined label, serif title, source · jurisdiction · date, the 'what this is' line."""
    i = e["lead"]
    jur = country_of(i) or ""
    meta = [html.escape(e["publisher"])] + ([html.escape(jur)] if jur else []) + [html.escape(e["date"] or "date unknown")]
    if e["group"]:
        meta.append(f'{len(e["items"])} items')
    also = e.get("also") or []
    also_t = (f' \u00b7 <span class="also-n" title="{html.escape(", ".join(also))}">also reported by {len(also)}</span>'
              if also else "")
    href = safe_url(link_url(i))
    term = ' target="_blank" rel="noopener"'
    src_link = ""
    if e["group"]:      # 2026-12-16: the title opens the group in Evidence; the source document is linked
        from urllib.parse import quote
        href = "evidence.html?q=" + quote(e["term"])
        term = f' class="tbgroup" data-term="{html.escape(e["term"])}"'
        src_link = (f' \u00b7 <a class="srcdoc" href="{safe_url(e["url"])}" target="_blank" rel="noopener">source '
                    'document</a>')
    why_html = ""
    if why:
        _lbl = "Why featured" if lead else "Why it matters"
        why_html = f'<p class="art-why"><b>{_lbl}:</b> {html.escape(WHY_TEXT.get(why, why))}</p>'
    return (f'<article class="art{" lead" if lead else ""}"><div class="art-k">{badge_html(i)}'
            + (f'{VH_SEP}<span class="art-flag">{html.escape(flag)}</span>' if lead else "") + '</div>'
            f'<h3 class="art-t"><a href="{href}"{term}>{html.escape(e["title"])}</a></h3>'
            f'<div class="art-m">{_DOT.join(meta)}{_via_gnews_html(i) if not e["group"] else ""}{also_t}{src_link}</div>'
            + (f'<p class="art-w">{html.escape(what_this_is(i))}</p>' if what_this_is(i) else "") + f'{why_html}</article>')


def _compact_parts(e):
    """(href, link attributes, meta list) shared by the compact Briefing card and row."""
    i = e["lead"]
    href, term = safe_url(link_url(i)), ' target="_blank" rel="noopener"'
    if e["group"]:      # the title opens the group in Evidence
        from urllib.parse import quote
        href = "evidence.html?q=" + quote(e["term"])
        term = f' class="tbgroup" data-term="{html.escape(e["term"])}"'
    meta = [html.escape(e["publisher"]), html.escape(e["date"] or "date unknown")]
    if not e["group"] and parent_doc_line(i):
        meta.append(html.escape(parent_doc_line(i)))           # 2.76: "1 of 4 provisions in ..."
    return href, term, meta


def featured_card_html(e, label):
    """A compact featured card: the domain label, the title (smaller serif, at most three lines), the outlined
    materiality label, source · date (+ "also reported by N")."""
    i = e["lead"]
    href, term, meta = _compact_parts(e)
    also = e.get("also") or []
    also_t = (f' \u00b7 <span class="also-n" title="{html.escape(", ".join(also))}">also reported by {len(also)}</span>'
              if also else "")
    src = (f' \u00b7 <a class="srcdoc" href="{safe_url(e["url"])}" target="_blank" rel="noopener">source document</a>'
           if e["group"] else "")
    return (f'<article class="fc"><p class="fc-k"><span class="art-flag">{html.escape(label)}</span></p>'
            f'<h3 class="fc-t"><a href="{href}"{term}>{html.escape(e["title"])}</a></h3>'
            f'<div class="fc-m">{badge_html(i)}{VH_SEP}<span class="fc-s">{_DOT.join(meta)}'
            f'{_via_gnews_html(i) if not e["group"] else ""}{also_t}{src}</span></div></article>')


def latest_row_html(e):
    """A compact Latest row: the title (serif, at most two lines), then label · source · date (+ via Google News)."""
    i = e["lead"]
    href, term, meta = _compact_parts(e)
    return (f'<article class="lr"><h3 class="lr-t"><a href="{href}"{term}>{html.escape(e["title"])}</a></h3>'
            f'<div class="lr-m">{badge_html(i)}{VH_SEP}<span class="lr-s">{_DOT.join(meta)}'
            f'{_via_gnews_html(i) if not e["group"] else ""}</span></div></article>')


def overview_html(items, cov_pub, o, history=None, take="", cov_summary=None, health=None, built_at=None):
    assign_parent_docs(items)                                     # 2.76: "1 of 4 provisions in ..."
    # ---- pipeline pulse: one cell per category, mirrors the Feed tabs
    _cmp_note = comparison_note(history)
    prior = [] if _cmp_note else comparable_history(history)[0][:-1]
    SHORT = {"research": "Research", "clinical": "Clinical", "heor": "HEOR",
             "regulation": "Regulatory", "access": "Reimbursement", "industry": "Industry"}
    LONG = {"research": "AI research", "clinical": "Clinical",
            "heor": "Health economics (HEOR)", "regulation": "Regulatory",
            "access": "Reimbursement", "industry": "Industry"}
    JLABEL = {"research": "Research", "clinical": "Clinical evidence",
              "regulation": "Regulatory", "heor": "HEOR & HTA",
              "access": "Market access", "industry": "Industry & investment"}
    # K3: comparisons use each build's backfill-free counts (history rows' `trend`); displayed counts don't change
    _tl_today = ((history or [{}])[-1].get("trend") or {}).get("layers") or o["layers"]

    def _tnow(k):
        return _tl_today.get(k, o["layers"].get(k, 0))

    def pdelta(k):
        base = [trend_counts(h, "layers")[k] for h in prior[-7:] if k in trend_counts(h, "layers")]
        if len(base) < 2:
            return ""
        avg = sum(base) / len(base)
        d = _tnow(k) - avg
        if abs(d) < 1.5:
            return '<span class="pd flat">±0</span>'
        a, c = ("▲", "up") if d > 0 else ("▼", "down")
        return f'<span class="pd {c}">{a}{abs(d):.0f}</span>'
    def _rarity(k):
        seq = [trend_counts(h, "layers")[k] for h in prior
               if isinstance(h.get("layers"), dict) and k in trend_counts(h, "layers")]
        if len(seq) < 5:
            return ""
        cur = _tnow(k)
        run_hi = run_lo = 0
        for v in reversed(seq):
            if cur > v: run_hi += 1
            else: break
        for v in reversed(seq):
            if cur < v: run_lo += 1
            else: break
        if run_hi >= 5:
            return f'<span class="jnote">highest in {run_hi + 1} builds</span>'
        if run_lo >= 5:
            return f'<span class="jnote">lowest in {run_lo + 1} builds</span>'
        return ""
    def _evn(k):
        """2.72: '12 events (17 items)' where several items report one development, else the item count."""
        n, e = o["layers"].get(k, 0), (o.get("layer_events") or {}).get(k, o["layers"].get(k, 0))
        return f"{e} events ({n} items)" if e != n else f"{n}"

    def _jstep(k):
        return (f'<div class="jstep" role="button" tabindex="0" data-goto="feed" data-layer="{k}" data-label="{html.escape(LAYER_NAV[k][0])}" data-desc="{html.escape(LAYER_NAV[k][1])}" style="border-left:4px solid {STAGE_COLOR[k]}"><div class="jlabel">{JLABEL[k]}</div>'
                f'<div class="jval">{_evn(k)} {pdelta(k)}{_rarity(k)}</div></div>')
    # the six stages, grouped for display into three dimensions plus market context (no ordering implied)
    journey_html = '<div class="journey">' + "".join(
        f'<div class="jdim"><div class="jdim-h">{html.escape(name)} <span class="jdim-n">{html.escape(hint)}</span></div>'
        + "".join(_jstep(k) for k in ks) + '</div>' for name, hint, ks in DIMENSIONS) + '</div>'
    # compact one-line strip for the Home page, grouped the same way (detailed counts live in Analysis)
    JSHORT = {"research": "Research", "clinical": "Clinical", "regulation": "Regulatory",
              "heor": "HEOR &amp; HTA", "access": "Market access", "industry": "Industry"}
    _jnodes = []
    for k in LAYERS:
        _on = o["layers"].get(k, 0) > 0
        _st = f'background:{STAGE_COLOR[k]};border-color:{STAGE_COLOR[k]}' if _on else ''
        _jnodes.append(
            f'<button class="jnode" data-goto="feed" data-layer="{k}" '
            f'data-label="{html.escape(LAYER_NAV[k][0])}" data-desc="{html.escape(LAYER_NAV[k][1])}" '
            f'title="{JSHORT[k]}: {_evn(k)} today">'
            f'<span class="jdot{" on" if _on else ""}" style="{_st}"></span>'
            f'<span class="jnl">{JSHORT[k]}</span></button>')
    _jn = dict(zip(LAYERS, _jnodes))
    journey_strip = ('<div class="jstrip">' + '<span class="jsep">·</span>'.join(
        f'<span class="jgrp"><span class="jgrp-h">{html.escape(name)}</span>' + "".join(_jn[k] for k in ks) + '</span>'
        for name, _hint, ks in DIMENSIONS) + '</div>')

    _da = o.get("decision_activity") or {}
    def _act(k):            # developments, with the item count as small secondary text where it differs
        n, e = o["layers"].get(k, 0), (o.get("layer_events") or {}).get(k, o["layers"].get(k, 0))
        return table_count_html(e, n)

    _de = o.get("decision_events") or {}


    # must-not-miss digest
    picks = _digest(o)
    if picks:
        from collections import OrderedDict
        groups = OrderedDict()
        for why, i in picks:
            groups.setdefault(why, []).append(i)
        boxes = ""
        for why, gitems in groups.items():
            gitems = sorted(gitems, key=lambda i: -rank_score(i)[0])
            grows = "".join(
                f'<a class="dig" href="{safe_url(link_url(i))}" target="_blank" rel="noopener">'
                f'<span class="dttl">{html.escape(i["title"])}</span>'
                f'<span class="dsrc">{html.escape(publisher_name(i))} · {i["date"] or "date unknown"}{_via_gnews_html(i)}</span></a>'
                for i in gitems)
            wm = WHY_MATTERS.get(why, "")
            wm_html = f'<div class="digwhy"><b>Why it matters:</b> {wm}</div>' if wm else ""
            boxes += (f'<details class="digbox"><summary class="digbox-h">{why}'
                      f'<span class="digbox-n">{len(gitems)}</span></summary>{wm_html}{grows}</details>')
        _WHY_PHRASE = {"Device authorisations": "new device authorisations",
                       "Trials · economic endpoint": "trials with an economic endpoint",
                       "Legal / litigation": "legal and litigation developments",
                       "Regulatory actions": "actions from a major regulator (FDA, CMS, EMA, NICE)"}
        _cats = "; ".join(_WHY_PHRASE[w] for w in groups if w in _WHY_PHRASE) or "the day\u2019s highest-consequence updates"
        digest = f'<details class="ovsec" open><summary class="secsum">Priority updates</summary><div class="seccap">The highest-consequence updates today, pulled to the top by rule — {_cats}.</div><div class="digboxes">{boxes}</div></details>'
    else:
        digest = ('<details class="ovsec" open><summary class="secsum">Priority updates</summary>'
                  '<div class="seccap">The highest-consequence updates today, pulled to the top by rule — new device authorisations, trials with an economic endpoint, and actions from a major regulator (FDA, CMS, EMA, NICE).</div>'
                  '<div class="dnote">No device authorisations, economic-endpoint trials, or major '
                  'regulatory actions today. A quiet day.</div></details>')

    # --- shared bar-panel builder ---
    def bar_panel(title, sub, rows, empty, color="", items_of=None, dec=False, note="", counts=False):
        # 2026-12-16: a numbered figure; events with "N items" as small secondary text (no wrapping)
        if rows:
            head = title + (f" (top 6 of {len(rows)})" if len(rows) > 6 else "")
            peak = rows[0][1] or 1

            def _val(lbl, n):          # 2.73: events, with the item count where it differs
                return units_html(n, (items_of or {}).get(lbl, n))
            bars = "".join(
                f'<div class="trow"><div class="tn">{gloss(lbl)}</div>'
                f'<div class="tb"><div class="tf{" dec" if dec else ""}" style="width:{n/peak*100:.0f}%"></div></div>'
                f'<div class="tp">{_val(lbl, n)}</div></div>' for lbl, n in rows[:6])
            return f'<div class="panel">{figure_html(head, bars, note=note, sub=sub, counts=counts)}</div>'
        return f'<div class="panel">{figure_html(title, f"<p class=psub>{empty}</p>", note=note, sub=sub, counts=counts)}</div>'

    bodies = o.get("bodies", {})
    body_ev = o.get("body_events") or bodies          # 2.73: panels count events (items in brackets)

    def _ev_rows(role):
        return sorted(body_ev.get(role, []), key=lambda r: (-r[1], -dict(bodies.get(role, [])).get(r[0], 0), r[0]))
    GEO_C = "#5f6b7a"
    def _by_events(rows, ev):          # [(label, developments)] sorted, from item rows and an event map
        if not ev:
            return list(rows)
        return sorted(((lbl, ev.get(lbl, n)) for lbl, n in rows), key=lambda r: (-r[1], r[0]))

    def geo_rows(rows, items_of):
        if not rows:
            return f'<div class="psub" style="margin-bottom:2px">{_cap1(NONE_IDENTIFIED)}</div>'
        peak = rows[0][1] or 1
        return "".join(
            f'<div class="trow"><div class="tn">{gloss(lbl)}</div>'
            f'<div class="tb"><div class="tf" style="width:{n/peak*100:.0f}%"></div></div>'
            f'<div class="tp">{units_html(n, items_of.get(lbl, n))}</div></div>' for lbl, n in rows[:6])
    _nc = len(o.get("countries", []))
    _clabel = f"By country (top 6 of {_nc})" if _nc > 6 else "By country"
    geo_panel = ('<div class="panel">' + figure_html(
        "Geography", f'<div class="subh">By region</div>'
                     f'{geo_rows(_by_events(o.get("macro", []), o.get("macro_events")), dict(o.get("macro", [])))}'
                     f'<div class="subh">{_clabel}</div>'
                     f'{geo_rows(_by_events(o.get("countries", []), o.get("country_events")), dict(o.get("countries", [])))}',
        sub="detected activity, not the level of AI development or adoption") + '</div>')
    regulators_panel = bar_panel("Regulators", "", _ev_rows("regulator"), "Regulator events: " + NONE_IDENTIFIED + ".",
                                 items_of=dict(bodies.get("regulator", [])),
                                 note=regulatory_role_html(items), counts=True)
    hta_panel = bar_panel("HTA bodies", "", _ev_rows("hta"), "HTA body events: " + NONE_IDENTIFIED + ".",
                          items_of=dict(bodies.get("hta", [])), counts=True)
    payers_panel = bar_panel("Payers &amp; health systems", "", _ev_rows("payer"),
                             "Payer and health-system events: " + NONE_IDENTIFIED + ".",
                             items_of=dict(bodies.get("payer", [])), counts=True)
    clinfocus = bar_panel("Clinical areas", "", _by_events(o.get("focus", []), o.get("focus_events")),
                          "Clinical areas: " + NONE_IDENTIFIED + ".", items_of=dict(o.get("focus", [])),
                          note="One development can match more than one area.")
    pathway = bar_panel("Coverage &amp; payment pathways", "", _by_events(o.get("pathways", []), o.get("pathway_events")),
                        "Coverage and payment pathways: " + NONE_IDENTIFIED + ".", items_of=dict(o.get("pathways", [])))

    # compact coverage summary (full detail lives on the Coverage tab)
    cov_mini = coverage_mini_html(cov_pub)

    # ---- "At a glance" hero: deterministic executive summary (no LLM needed) ----
    # Editor's take removed — an LLM-written banner conflicts with the deterministic
    # positioning; `take` is retained in the signature but no longer rendered.

    # ---- today's brief: level-1 scannable counts (all real, from this build) ----
    def _bm(v, singular, hot=False, note=""):
        cls = "brief-v hot" if (hot and v) else "brief-v"
        if v == 1:
            label = singular
        elif singular.endswith("y"):
            label = singular[:-1] + "ies"                # study -> studies
        else:
            label = singular + "s"
        label = label[0].upper() + label[1:] if label else label
        note_html = f'<div class="brief-note">{note}</div>' if note else ""
        return (f'<div class="brief-m"><div class="{cls}">{v}</div>'
                f'<div class="brief-l">{label}</div>{note_html}</div>')
    _totp = [sum(h["layers"].values()) for h in prior if isinstance(h.get("layers"), dict) and h.get("layers")]
    _updnote = f"typical ~{sum(_totp)/len(_totp):.0f}" if len(_totp) >= 3 else ""
    def _evnote(k=None, base=""):
        n = len(items) if k is None else o["layers"].get(k, 0)
        e = o.get("events_total", n) if k is None else (o.get("layer_events") or {}).get(k, n)
        extra = f"{n} items" if e != n else ""
        return " · ".join(x for x in (extra, base) if x)
    _ev_all = o.get("events_total", len(items))
    _ev_reg = (o.get("layer_events") or {}).get("regulation", o["layers"].get("regulation", 0))
    _ev_cli = (o.get("layer_events") or {}).get("clinical", o["layers"].get("clinical", 0))
    metrics = ('<div class="brief">'
               + _bm(_ev_all, "update", note=_evnote(None, _updnote))
               + _bm(_ev_reg, "regulatory<br>update", hot=True, note=_evnote("regulation"))
               + _bm(len(o["coverage_actions"]), "coverage &amp; payment<br>development", hot=True)
               + _bm(_ev_cli, "clinical<br>study", note=_evnote("clinical"))
               + '</div>')
    cta = '<button class="cta" data-goto="feed">Browse all evidence \u2192</button>'

    # ---- top updates: the five highest-ranked headlines, scannable ----
    # K1: one entry per source document (a rule's AI items → one grouped entry), at most 2 per source
    _ranked = select_top_updates(items)
    if _ranked:
        def _trow(n, e):
            if e["group"]:      # opens the group in Evidence (search on the rule label); href = the rule itself
                return (f'<a class="tbrow tbgroup" href="{safe_url(e["url"])}" data-term="{html.escape(e["term"])}" '
                        f'target="_blank" rel="noopener"><span class="tbn">{n}</span>'
                        f'<span class="tbc"><span class="tbt">{html.escape(e["title"])}</span>'
                        f'<span class="tbs">{badge_html(e["lead"])}{VH_SEP} {html.escape(e["publisher"])} · '
                        f'{e["date"] or "date unknown"} · {len(e["items"])} items</span>'
                        f'<span class="tbw">{html.escape(what_this_is(e["lead"]))}</span></span></a>')
            i = e["lead"]
            return (f'<a class="tbrow" href="{safe_url(link_url(i))}" target="_blank" rel="noopener">'
                    f'<span class="tbn">{n}</span>'
                    f'<span class="tbc"><span class="tbt">{html.escape(i["title"])}</span>'
                    f'<span class="tbs">{badge_html(i)}{VH_SEP} {html.escape(publisher_name(i))} · {i["date"] or "date unknown"}'
                    + (f' · {html.escape(parent_doc_line(i))}' if parent_doc_line(i) else "")
                    + f'{_via_gnews_html(i)}{also_reported_html(e["also"])}</span>'
                    f'<span class="tbw">{html.escape(what_this_is(i))}</span></span></a>')
        _rows = "".join(_trow(n, e) for n, e in enumerate(_ranked, 1))
        top_updates = ('<div class="sec">Top updates</div>'
                       '<div class="seccap">Ranked automatically by published rules. <span class="lnk" data-goto="sources" data-anchor="ranking">How ranking works</span></div>'
                       f'<div class="tbrief">{_rows}</div>')
    else:
        top_updates = ""

    # ---- trending topics: tracked terms gaining mentions vs their recent baseline ----
    trending = ""
    if not _cmp_note and len(prior) >= 3:
        _ranked, _low = trend_movers(history)
        _mv = [r for r in _ranked if r[0] > 0]
        if _mv or _low:
            _chips = "".join(
                f'<button class="tchip" data-term="{html.escape(_t)}">'
                f'{html.escape(TERM_DISPLAY.get(_t, _t))}<span class="tchip-n">{_trend_counts_txt(_now, _avg, _pct)}</span></button>'
                for _pct, _t, _now, _avg in _mv[:6])
            trending = figure_html(
                "Trending topics", (f'<div class="tchips">{_chips}</div>' if _mv else "") + _low_counts_html(_low),
                sub="mentions in this build vs the 28-day baseline: absolute, baseline, change",
                note=f'Terms with the largest increase vs their 28-day baseline, ranked only with {TREND_FLOOR}. '
                     'Select one to see the updates behind it.')

    # ---- the Briefing (index.html): labelled sections, then the bottom band ----
    _now = built_at or datetime.now(timezone.utc)          # the build time: header, dateline and build.json agree
    _date_long = f"{_now.day} {_now:%B %Y}"
    _e_all = o.get("events_total", len(items))
    _BS = {k: (lbl, t, q) for k, lbl, t, q in BRIEFING_SECTIONS}

    def _bsec(k, body):
        lbl, t, q = _BS[k]
        return section_html(k, lbl, t, body, q)
    kf_html = key_figures_html(items, o)
    _on = of_note(items, o, history)
    kp_html = (f'<p class="ofnote"><b>{OF_NOTE_LABEL}</b> ' + " ".join(html.escape(t) for t in _on) + '</p>'
               if _on else "")
    _slots = shown_slots(o)                  # Regulatory, Market access, Clinical evidence; an empty slot is omitted
    _fkeys = {doc_key(sl["item"]) for sl in _slots}
    _cells = "".join(f'<div class="slot">' + featured_card_html(featured_entry(items, sl["item"]),
                                                                 f'Featured \u00b7 {sl["label"]}') + '</div>'
                     for sl in _slots)
    # 2026-12-20: fewer than two slots filled -> no Featured section at all (no empty heading)
    featured = (section_html("b-featured", *_BS["b-featured"][:2], f'<div class="grid g{len(_slots)} slots">{_cells}</div>',
                             _BS["b-featured"][2], beside=info_toggle("How featured items are chosen", [FEATURED_RULE_LINE]))
                if _slots else "")
    _ents = [latest_row_html(e) for e in latest_updates(items, BRIEFING_LATEST_N, skip=_fkeys)]
    _half = (len(_ents) + 1) // 2
    latest = (f'<div class="grid g2 lcols"><div class="lcol">{"".join(_ents[:_half])}</div>'
              f'<div class="lcol">{"".join(_ents[_half:])}</div></div>' if _ents else
              f'<p class="psub">No development is dated in the last {BRIEFING_LATEST_DAYS} days.</p>')
    # the Evidence and ranking links sit beside the LATEST label (one line saved)
    browse = (f'<p class="browse"><a href="evidence.html">All {_e_all} development{"" if _e_all == 1 else "s"} in Evidence \u2192</a>'
              ' \u00b7 <a href="methods.html#ranking">How ranking works</a></p>')
    home = ('<div class="bpg"><div class="ptop">'
            f'<p class="dateline">{html.escape(DATELINE.format(weekday=f"{_now:%A}", date=_date_long))}</p>'
            f'{counts_toggle()}</div>'
            f'<h1 class="btitle">{html.escape(BRIEFING_TITLE)}</h1>'
            + _bsec("b-glance", kf_html + domain_stack_html(o) + kp_html
                    + fda_update_line_html(o.get("fda_list"), _now.date()))
            + featured
            + section_html("b-latest", *_BS["b-latest"][:2], latest, _BS["b-latest"][2], beside=browse) + '</div>')

    # ---- Analysis (analysis.html): five sections, nine figures ----
    _AS = {k: (lbl, t, q) for k, lbl, t, q, _s in ANALYSIS_SECTIONS}

    _ids = [a for a, *_r in ANALYSIS_SECTIONS]

    def _asec(k, body):
        lbl, t, q = _AS[k]
        i = _ids.index(k)
        nxt = (f'<p class="nextsec"><a class="nextsec-a" href="#{_ids[i + 1]}">Next: {html.escape(_AS[_ids[i + 1]][0])} '
               '\u2192</a></p>') if i + 1 < len(_ids) else ""
        return section_html(k, lbl, t, body + nxt, q)
    # A1 developments by domain, with the change vs the previous builds
    a1 = figure_html("Developments by domain",
                     domain_bars_html(o, show_items=True,
                                      extra={k: VH_SEP.join(x for x in (pdelta(k), _rarity(k)) if x) for k in LAYERS}),
                     sub=dterm() + ("" if _cmp_note else "; \u25b2\u25bc vs the average of the previous 7 builds made under "
                                                         "the same counting rules"),
                     note=(html.escape(_cmp_note) + " " if _cmp_note else "") + html.escape(HEOR_PLACEMENT_NOTE),
                     counts=True)
    # A2 study design (+ the economic-endpoint line and the reconciliation with A1)
    _dsg = clinical_design_breakdown(items)
    _dsum = sum(n for _l, n in _dsg)
    _rsg = clinical_record_status_breakdown(items)                   # 2.78
    _rsum = sum(n for _l, n in _rsg)
    _clin = (o.get("layer_events") or {}).get("clinical", o["layers"].get("clinical", 0))

    def _stack(rows, what):
        _dt = sum(n for _l, n in rows) or 1
        _seg = "".join(f'<span style="width:{n / _dt * 100:.2f}%;background:{design_colour(l, k)}" '
                       f'title="{html.escape(l)}: {n}"></span>' for k, (l, n) in enumerate(rows))
        _leg = VH_SEP.join(f'<span class="dsg-c"><i style="background:{design_colour(l, k)}"></i>'
                           f'<span class="dsg-l">{html.escape(l)}</span><span class="vh">: </span>'
                           f'<span class="dsg-n">{n}</span></span>' for k, (l, n) in enumerate(rows))
        return (f'<div class="dstack" role="img" aria-label="Clinical evidence events by {what}">{_seg}</div>'
                f'<div class="dsg">{_leg}</div>')
    if _dsg:
        _dni = design_not_identified_by_status(items)
        _dbody = ('<div class="subh">Study design (where stated)</div>' + _stack(_dsg, "study design")
                  + (f'<p class="dni" data-total="{sum(n for _r, n in _dni)}" '
                     + " ".join(f'data-{r.replace(" ", "-")}="{n}"' for r, n in _dni) + '>'
                     + html.escape(_cap1(design_not_identified_text(items, _clin))) + '</p>' if _dni else "")
                  + '<div class="subh">Record status</div>' + _stack(_rsg, "record status"))
    else:
        _dbody = '<p class="psub">Clinical evidence developments: ' + NONE_IDENTIFIED + '.</p>'
    _econ = ((f'<p class="econ"><b>Economic-endpoint trials:</b> {share_text(len(o["econ"]), len(o["trials"]))} '
              'among registered AI trials in this build.' if o["econ"] else
              f'<p class="econ"><b>Economic-endpoint trials:</b> {NONE_IDENTIFIED} ({len(o["trials"])} registered AI '
              'trials in this build).') + ' A registered endpoint is not a published economic evaluation.</p>')
    a2 = ('<div class="panel">' + figure_html(
        "Clinical evidence by study design and record status", _dbody + _econ,
        sub=f"{_dsum} clinical evidence events",
        note=(f'{html.escape(DESIGN_NOT_STATED_DEF)} ' if any(l == DESIGN_NOT_STATED for l, _n in _dsg) else "")
        + f'{html.escape(RECORD_STATUS_NOTE)}'
        + f' <span class="recon" data-covered="{_dsum}" data-total="{_clin}">'
          f'{html.escape(design_reconciliation(_dsum, _clin, _rsum if _dsg else None))}</span>'
        + (f' <span class="rrecon" data-covered="{_rsum}" data-total="{_clin}">'
           f'{html.escape(record_status_reconciliation(_rsum, _clin, _dsum))}</span>' if _dsg else "")) + '</div>')
    # A3 clinical areas; A4 regulators; A5 HTA bodies
    a3 = clinfocus
    a4, a5 = regulators_panel, hta_panel
    # A6 activity, formal decisions and source coverage
    _cov_m = coverage_jurisdiction_count(cov_summary) if cov_summary else 0

    def _a6cell(k, mk):
        n = _da[k][1].get(mk, 0)
        v = (_de.get(k) or {}).get(mk, n) if _de else n
        return (f'<td class="fd">{units_html(v, n)}</td>' if (mk in FORMAL_DECISIONS and v)
                else f"<td>{table_count_html(v, n)}</td>")
    _cov_row = ""
    if cov_summary:
        _cov_row = ('<tr class="covrow"><th scope="row">Source coverage (official feed or database, of '
                    f'{jurisdictions_text(_cov_m)})</th><td>\u2014</td>'
                    + "".join(f'<td data-cov="{mk}">{coverage_official_count(cov_summary, A6_COVERAGE[mk])}</td>'
                              if mk in A6_COVERAGE else "<td>\u2014</td>" for mk, _l in A6_COLS) + '</tr>')
    a6_table = ('<div class="dtabw"><table class="dtab dtab-fit a6"><thead><tr><th scope="col">Domain</th>'
                '<th scope="col">Activity (developments)</th>'
                + "".join(f'<th scope="col">{html.escape(lbl)}</th>' for _k, lbl in A6_COLS) + '</tr></thead><tbody>'
                + "".join(f'<tr><th scope="row">{html.escape(FIG_LAYER_LABEL[k])}</th><td>{_act(k)}</td>'
                          + "".join(_a6cell(k, mk) for mk, _l in A6_COLS) + '</tr>'
                          for k in DECISION_STAGES if k in _da)
                + _cov_row + '</tbody></table></div>')
    _cp = [i for i in items if i.get("layer") in DECISION_STAGES and _materiality_of(i) == "coverage_or_payment_change"]
    _cpk = {}
    for i in _cp:                     # 2.76: payment is not coverage — developments by what the item records
        k = i.get("etype") or classify_evidence(i)[0]
        k = k if k in PAYMENT_ETYPES else "Coverage or payment (unspecified)"
        _cpk.setdefault(k, set()).add(i.get("cluster_id") or ("ev-" + str(i.get("id", ""))))
    _kinds = [(k, len(_cpk.get(k, ()))) for k in PAYMENT_ETYPES]
    a6_table += ('<p class="a6-split"><b>Coverage or payment, by kind:</b> '
                 + _DOT.join(f'{html.escape(k)}: {n or ZERO_MARK}' for k, n in _kinds) + '</p>')
    a6_table += zero_footnote_html(a6_table)
    _cp_docs = doc_development_note(_cp)
    a6 = figure_html("Activity, formal decisions and source coverage", a6_table,
                     sub="Activity: developments by domain \u00b7 Formal decisions: regulatory decisions, HTA "
                         "recommendations and coverage or payment changes detected \u00b7 Source coverage: "
                         "jurisdictions or groups monitored by an official feed or database",
                     note="Non-zero formal-decision counts are highlighted."
                          + (f" Coverage or payment: {_cp_docs}; each provision of an official instrument is a "
                             "development." if _cp_docs else ""))
    # A7 payers, health systems and pathways; A8 regions and top countries
    def _rows(rows, items_of, dec=False):
        if not rows:
            return f'<div class="psub">{_cap1(NONE_IDENTIFIED)}</div>'
        peak = max(n for _l, n in rows[:6]) or 1
        return "".join(
            f'<div class="trow"><div class="tn">{gloss(lbl)}</div>'
            f'<div class="tb"><div class="tf{" dec" if dec else ""}" style="width:{n/peak*100:.0f}%"></div></div>'
            f'<div class="tp">{units_html(n, items_of.get(lbl, n))}</div></div>' for lbl, n in rows[:6])

    def _subh(t, rows):
        return f'<div class="subh">{t}' + (f' <span class="subh-n">top 6 of {len(rows)}</span>' if len(rows) > 6
                                           else "") + '</div>'
    _pay = _ev_rows("payer")
    _pay_docs = doc_development_note([i for i in items if i.get("parent_doc")
                                      and _materiality_of(i) in _PAYER_MATERIALITY])
    _pw = _by_events(o.get("pathways", []), o.get("pathway_events"))
    a7 = ('<div class="panel">' + figure_html(
        "Payers, health systems and pathways",
        _subh("Payers and health systems", _pay) + _rows(_pay, dict(bodies.get("payer", [])))
        + _subh("Coverage and payment pathways", _pw) + _rows(_pw, dict(o.get("pathways", []))),
        note=(f"Payers: {_pay_docs}; each provision of an official instrument is a development." if _pay_docs else ""),
        counts=True)
        + '</div>')
    _mac = _by_events(o.get("macro", []), o.get("macro_events"))
    _cty = _by_events(o.get("countries", []), o.get("country_events"))
    _mac_items = dict(o.get("macro", []))
    _ns = ""
    if o.get("macro_not_specified"):      # counted, never inferred from the publisher; a line, not a ranked bar
        _nse = o.get("macro_not_specified_events", o["macro_not_specified"])
        _ns = (f'<p class="geo-ns">Not specified: {o["macro_not_specified"]} items'
               + (f' ({_nse} developments)' if _nse != o["macro_not_specified"] else "") + '</p>')
    a8 = ('<div class="panel">' + figure_html(
        "Regions and top countries",
        _subh("By region", _mac) + _rows(_mac, _mac_items) + _ns
        + _subh("By country", _cty) + _rows(_cty, dict(o.get("countries", []))),
        sub="detected activity, not the level of AI development or adoption",
        note="Not specified: no country or region in the item's own content; "
             "it is never inferred from the publisher's location.") + '</div>')
    a9 = a9_html(history, o, built_at)
    _status = (f'<p class="bline">{html.escape(last_update_status(health))} \u2014 '
               '<a href="methods.html#validation">see Methods</a></p>') if health else ""
    analysis = (
        _asec("overview", f'<p class="seccap">{W3_JOURNEY} {W3_NOTE} Where activity concentrates in the current '
              'build — by evidence and decision domain, region, regulator, specialty and coverage route.</p>' + a1)
        + _asec("evidence-generation", f'<div class="grid g2">{a2}{a3}</div>')
        + _asec("institutional-assessment", f'<div class="grid g2">{a4}{a5}</div>' + heor_subtype_table(items)
                + fda_list_html(o.get("fda_list")) + a6_direct_note_html(cov_summary) + a6)
        + _asec("routes-to-adoption", f'<div class="grid g2">{a7}{a8}</div>')
        + _asec("over-time", a9)
        + _status)
    return home, analysis


A9_MIN_BUILDS = 4
A9_BUILDS = 30
A9_EVENTS_FROM = "17 Dec 2026"


def a9_uses_developments(rows):
    """A9 counts developments once every build in its window has them per domain (history rows from 17 Dec 2026)."""
    return len(rows) >= A9_BUILDS and all(isinstance(r.get("layer_events"), dict) for r in rows[-A9_BUILDS:])


def _a9_current_row(o, built_at=None):
    """This build's A9 values, from the same counts as A1 (so the last bar never comes from an older history row)."""
    d = (built_at or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
    lay = dict(o.get("layers") or {})
    return {"date": d, "counting_rules": COUNTING_RULES_VERSION, "layers": lay, "layer_events": dict(o.get("layer_events") or lay),
            "total": sum(lay.values()), "events_total": o.get("events_total", sum(lay.values()))}


def _svg_stack30(rows, key="layers"):
    """The A9 chart: one bar per build, stacked by domain, without text (the axis labels are HTML, so the chart can
    stretch to its minimum height on a narrow screen without distorting text). key: "layers" (items) or
    "layer_events" (developments, items in the tooltips)."""
    W, H = 720, 160
    n = len(rows)
    cw = W / max(n, 1)
    bw = min(cw * 0.72, 34)
    totals = [sum(int(r.get(key, {}).get(k, 0)) for k in LAYERS) for r in rows]
    peak = max(totals or [1]) or 1
    parts = [f'<line x1="0" y1="{H}" x2="{W}" y2="{H}" style="stroke:var(--line-2)" vector-effect="non-scaling-stroke"/>']
    for idx, r in enumerate(rows):
        x, acc = idx * cw + (cw - bw) / 2, 0.0
        for k in LAYERS:
            v = int(r.get(key, {}).get(k, 0))
            n_it = int(r.get("layers", {}).get(k, 0))
            val = (f"{v} developments" + (f" ({n_it} items)" if n_it != v else "")) if key == "layer_events" \
                else f"{v} items"
            h = v / peak * (H - 4)
            if h > 0.3:
                parts.append(f'<rect x="{x:.1f}" y="{H - acc - h:.1f}" width="{bw:.1f}" height="{h:.1f}" '
                             f'style="fill:var(--st-{k})"><title>{html.escape(str(r.get("date", "")))} \u00b7 '
                             f'{FIG_LAYER_LABEL[k]}: {val}</title></rect>')
            acc += h
    # hidden from assistive technology with its legend (a9_html); the same numbers are in the data table
    return (f'<svg class="a9c" viewBox="0 0 {W} {H}" preserveAspectRatio="none" focusable="false" aria-hidden="true">'
            f'{"".join(parts)}</svg>'), peak


def _a9_table(rows, key, unit):
    """The A9 data table: one row per build, the chart's value per domain and the total; with developments, the
    items too. Collapsed by default."""
    dev = key == "layer_events"
    head = ('<tr><th scope="col">Build</th>' + "".join(f'<th scope="col">{html.escape(FIG_LAYER_LABEL[k])}</th>'
                                                       for k in LAYERS)
            + '<th scope="col">Total</th>' + ('<th scope="col">Items</th>' if dev else "") + '</tr>')
    body = ""
    for r in rows:
        vals = [int((r.get(key) or {}).get(k, 0)) for k in LAYERS]
        body += (f'<tr><th scope="row">{html.escape(str(r.get("date", "")))}</th>'
                 + "".join(f"<td>{v or ZERO_MARK}</td>" for v in vals) + f"<td>{sum(vals) or ZERO_MARK}</td>"
                 + (f"<td>{sum(int(v) for v in (r.get('layers') or {}).values())}</td>" if dev else "") + "</tr>")
    return (f'<details class="a9d"><summary>Data table: {unit} per build, last {len(rows)} builds</summary>'
            f'<div class="dtabw"><table class="dtab dtab-fit a9t"><caption>{unit.capitalize()} per build by domain'
            f'</caption><thead>{head}</thead><tbody>{body}</tbody></table></div>{zero_footnote_html(body)}</details>')


def _rule_changes(rows):
    """The dates (D Mon YYYY) in a window of history rows at which the counting rules changed."""
    out = []
    for a, b in zip(rows, rows[1:]):
        d = _pdate(str(b.get("date", "")))
        if d and counting_rules_of(a) != counting_rules_of(b):
            out.append(f"{d.day} {d:%b %Y}")
    return out


def a9_html(history, o=None, built_at=None):
    """A9: the trending terms (count first) and the last 30 builds stacked by domain. Items until 30 builds carry
    developments per domain, then developments (items in the tooltips). The last bar is this build (from o)."""
    hist = [h for h in (history or []) if isinstance(h.get("layers"), dict)]
    if o:
        hist = history_with_row(hist, _a9_current_row(o, built_at))
    note = comparison_note(history)
    prior = comparable_history(history)[0][:-1]
    if note:
        lines = f'<p class="psub">{html.escape(note)}</p>'
    elif history and len(prior) >= 3:
        movers, low = trend_movers(history)
        movers = [m for m in movers if m[0] > 0]
        lines = (f'<ul class="tlist">' + "".join(f"<li>{trend_line(t, n, a)}</li>" for _p, t, n, a in movers[:7])
                 + '</ul>' if movers else
                 f'<p class="psub">No term meets the ranking floor in this build ({TREND_FLOOR}).</p>') \
            + _low_counts_html(low)
    else:
        lines = (f'<p class="psub">Term trends need a few builds of history: {len(history or [])} on record so '
                 'far.</p>')
    dev = a9_uses_developments(hist)
    unit = "developments" if dev else "items"
    if len(hist) >= A9_MIN_BUILDS:
        rows = hist[-A9_BUILDS:]
        svg, peak = _svg_stack30(rows, "layer_events" if dev else "layers")
        last = rows[-1]
        _n = last.get("total", sum(int(v) for v in (last.get("layers") or {}).values()))
        _e = last.get("events_total")
        if dev:
            last_lbl = f"{_e} developments ({_n} items)"
        else:
            last_lbl = f"{_n} items" + (f" ({_e} developments)" if isinstance(_e, int) else "")
        lgd = ('<div class="lgd a9l"><span class="lgd-k">Burgundy: decision-related domains</span>'
               + "".join(f'<span><i style="background:var(--st-{k})"></i>{html.escape(FIG_LAYER_LABEL[k])}</span>'
                         for k in DECISION_LAYERS)
               + '<span class="lgd-k">Grey: other domains</span>'
               + "".join(f'<span><i style="background:var(--st-{k})"></i>{html.escape(FIG_LAYER_LABEL[k])}</span>'
                         for k in LAYERS if k not in DECISION_LAYERS) + '</div>')
        chart = (f'<div class="a9vis" aria-hidden="true"><div class="a9w"><div class="a9y">{peak} {unit}</div>{svg}'
                 f'<div class="a9x"><span>{html.escape(str(rows[0].get("date", "")))}</span>'
                 f'<span>{html.escape(str(rows[-1].get("date", "")))}: <span class="a9last">{html.escape(last_lbl)}'
                 '</span></span></div></div>' + lgd + '</div>'
                 + _a9_table(rows, "layer_events" if dev else "layers", unit))
    else:
        chart = (f'<p class="psub">The 30-build chart needs {A9_MIN_BUILDS} builds of history: {len(hist)} on '
                 'record so far.</p>')
    unit_note = ("The chart counts developments per build; items are in the tooltips." if dev else
                 f"Items, because developments per domain are recorded only from {A9_EVENTS_FROM}; the figure "
                 f"switches to developments once {A9_BUILDS} builds have them.")
    return figure_html(f"Trending terms and {unit} per build", f'<div class="subh">Trending terms</div>{lines}'
                       f'<div class="subh">{unit.capitalize()} per build, last {A9_BUILDS} builds</div>{chart}',
                       sub=f"mentions in this build vs the 28-day baseline per build; {unit} per build over the last "
                           f"{A9_BUILDS} builds",
                       note=(f"Counting rules changed within this window ({_and_list(_chg)}): bars before and after a change "
                             "are not directly comparable. " if (_chg := _rule_changes(hist[-A9_BUILDS:])) else "") +
                            f'Terms are ranked only with {TREND_FLOOR}. '
                            + unit_note)


# --------------------------------------------------------- optional panel (disabled)
# Disabled placeholders. They return empty/None so nothing extra is emitted; they exist only to
# keep the call sites in main()/overview_html working when the optional panel is turned off.
def load_coverage_public():
    return None


def coverage_public_html(pub):
    return ""


def coverage_mini_html(pub):
    return ""


# 2.72: a term is RANKED as a mover only with at least TREND_MIN_NOW mentions in this build and a 28-day baseline of
# at least TREND_MIN_BASE per build; smaller counts are listed as "low counts, not ranked" (a +200% on 1 -> 3 is noise)
TREND_MIN_NOW, TREND_MIN_BASE = 3, 1.0
TREND_MIN_PCT = 50          # 2026-12-19: a term is ranked only at +50% or more vs its baseline
TREND_FLOOR = (f"{TREND_MIN_NOW}+ mentions in this build, +{TREND_MIN_PCT}% or more vs the baseline and a baseline of "
               f"{TREND_MIN_BASE:.0f}+ per build")


def trend_movers(history, window=28):
    """(ranked, low): ranked = [(pct, term, now, avg)] for terms meeting the count floors, highest pct first;
    low = [(term, now, avg)] for terms mentioned this build that do not. The baseline reads comparable builds only."""
    today, prior = history[-1], comparable_history(history)[0][:-1]
    ranked, low = [], []
    for term, now in trend_counts(today, "terms").items():
        if now <= 0:
            continue
        base = [trend_counts(h, "terms").get(term, 0) for h in prior[-window:]]
        avg = sum(base) / len(base) if base else 0
        if now >= TREND_MIN_NOW and avg >= TREND_MIN_BASE and (now - avg) / avg * 100 >= TREND_MIN_PCT:
            ranked.append((((now - avg) / avg) * 100, term, now, avg))
        else:
            low.append((term, now, avg))
    ranked.sort(key=lambda r: -r[0])
    low.sort(key=lambda r: (-r[1], r[0]))
    return ranked, low


def trend_line(term, now, avg):
    """'{term}: {n} mentions | baseline {b} | {+x%}' (HTML; the percentage in small secondary text)."""
    pct = ((now - avg) / avg * 100) if avg else 0.0
    cls = TERM_CLASS.get(term, "")
    return (f'<b>{html.escape(TERM_DISPLAY.get(term, term))}</b>'
            f': {now} mention{"" if now == 1 else "s"} <span class="tsep">|</span> baseline {avg:.1f} '
            f'<span class="tsep">|</span> <span class="tpct">{"+" if pct >= 0 else "−"}{abs(pct):.0f}%</span>'
            + (f' <span class="tclass tcin">{html.escape(cls)}</span>' if cls else ""))


def _trend_counts_txt(now, avg, pct):
    return f"{now} this build · baseline {avg:.1f} · {'+' if pct >= 0 else ''}{pct:.0f}%"


def _low_counts_html(low, n=8):
    if not low:
        return ""
    names = ", ".join(f"{html.escape(TERM_DISPLAY.get(t, t))} ({now} mention{'' if now == 1 else 's'})"
                      for t, now, _a in low[:n])
    more = f" and {len(low) - n} more" if len(low) > n else ""
    return f'<div class="tlow">Below the ranking floor, not ranked: {names}{more}.</div>'


def _vol_level(now, lo, hi, n):
    if hi == lo:
        return "in line with its recent range"
    if now == hi and n >= 5:
        return f"the highest across the last {n} builds"
    pos = (now - lo) / (hi - lo)
    if pos >= 0.75:
        return "elevated versus its recent range"
    if pos <= 0.25:
        return "quiet versus its recent range"
    return "typical for its recent range"


def trends_html(items, history):
    """Trends TAB: top trend (count-led) + build volume + biggest term shifts (classified) + orgs."""
    if not history:
        return ''   # first-build notice is surfaced at the top of the Analysis view instead
    prior = comparable_history(history)[0][:-1]
    note = comparison_note(history)
    if note:
        return ('<div class="sec" id="an-trends">Trending topics</div>' f'<div class="seccap">{html.escape(note)}</div>')

    movers, low = [], []
    if len(prior) >= 3:
        movers, low = trend_movers(history)

    if len(prior) >= 3 and movers and movers[0][0] > 0:
        rows = "".join(f"<li>{trend_line(term, now, avg)}</li>" for _pct, term, now, avg in movers[:7])
        trending = ('<h2 class="sec" id="an-trends">Trends</h2>'
                    + figure_html("Trending topics", f'<ul class="tlist">{rows}</ul>{_low_counts_html(low)}',
                                  sub="mentions in this build vs the 28-day baseline per build",
                                  note=f'Terms with the largest increase vs their 28-day baseline, ranked only with '
                                       f'{TREND_FLOOR}.'))
    elif len(prior) >= 3:
        trending = ('<div class="sec" id="an-trends">Trending topics</div>'
                    '<div class="seccap">No term meets the ranking floor in this build '
                    f'({TREND_FLOOR}).</div>{_low_counts_html(low)}')
    else:
        need = max(3 - len(prior), 1)
        trending = ('<div class="sec" id="an-trends">Trending topics</div>'
                    f'<div class="seccap">Accruing — term trends need a few days of history. ~{need} more to go.</div>')

    return trending


# ------------------------------------------------------------------- render
# 2026-12-16 (visual refresh): self-hosted fonts (SIL Open Font License; licence files ship next to them in
# docs/fonts). Source Serif 4 for headings, item and figure titles; Source Sans 3 for UI, body and tables. No external
# requests: the files are copied from assets/fonts into docs/fonts by write_fonts().
FONT_FILES = ("SourceSerif4-Regular.ttf.woff2", "SourceSerif4-Semibold.ttf.woff2", "SourceSans3VF-Upright.ttf.woff2")
FONT_LICENCES = ("SourceSerif4-OFL.md", "SourceSans3-OFL.md")
FONT_FACE_CSS = (
    '@font-face{font-family:"Source Serif 4";src:url(fonts/SourceSerif4-Regular.ttf.woff2) format("woff2");'
    'font-weight:400;font-style:normal;font-display:swap}'
    '@font-face{font-family:"Source Serif 4";src:url(fonts/SourceSerif4-Semibold.ttf.woff2) format("woff2");'
    'font-weight:600;font-style:normal;font-display:swap}'
    '@font-face{font-family:"Source Sans 3";src:url(fonts/SourceSans3VF-Upright.ttf.woff2) format("woff2");'
    'font-weight:200 900;font-style:normal;font-display:swap}')
# The colour tokens (light, dark): one burgundy accent; amber only for warnings. validate / tests check contrast.
THEME = {"light": {"bg": "#ffffff", "bg-soft": "#f6f5f2", "ink": "#1c1b1a", "ink-2": "#3a3836", "mute": "#5d5a56",
                   "faint": "#6a6763", "accent": "#8E2A2A", "warn-ink": "#5e3c00", "warn-bg": "#fff4e2"},
         "dark": {"bg": "#161514", "bg-soft": "#201f1d", "ink": "#ecebe7", "ink-2": "#d4d1cc", "mute": "#b3afa9",
                  "faint": "#a7a39d", "accent": "#e7a3a0", "warn-ink": "#f3d08f", "warn-bg": "#2f2410"}}


def write_fonts():
    """Copy the self-hosted font files and their OFL licences into docs/fonts (no external font requests)."""
    import shutil
    src = Path(__file__).resolve().parent / "assets" / "fonts"
    dst = DOCS / "fonts"
    dst.mkdir(parents=True, exist_ok=True)
    for n in FONT_FILES + FONT_LICENCES:
        if (src / n).exists():
            shutil.copyfile(src / n, dst / n)


CSS = FONT_FACE_CSS + r"""
:root{color-scheme:light dark;
 --bg:#ffffff;--bg-soft:#f6f5f2;--ink:#1c1b1a;--ink-2:#3a3836;--mute:#5d5a56;--faint:#6a6763;--line:#e4e1dc;--line-2:#cdc9c2;
 --accent:#8E2A2A;--accent-ink:#8E2A2A;--bar-dec:#8E2A2A;--bar-oth:#8f8b85;--bar-bg:#efede9;--focus:#8E2A2A;
 --warn-bg:#fff4e2;--warn-line:#d9a441;--warn-ink:#5e3c00;
 --st-regulation:#8E2A2A;--st-heor:#b4615b;--st-access:#d8a19b;--st-research:#4f4c48;--st-clinical:#85817b;--st-industry:#bbb7b0;
 --ds-0:#3a3836;--ds-1:#6a6763;--ds-2:#8f8b85;--ds-3:#aeaaa3;--ds-4:#c8c4bd;--ds-ns:#e2dfd9;--ds-unk:#f0eeea;
 --serif:"Source Serif 4",Georgia,"Times New Roman",serif;
 --sans:"Source Sans 3",-apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
@media(prefers-color-scheme:dark){:root{
 --bg:#161514;--bg-soft:#201f1d;--ink:#ecebe7;--ink-2:#d4d1cc;--mute:#b3afa9;--faint:#a7a39d;--line:#33312e;--line-2:#4a4743;
 --accent:#e7a3a0;--accent-ink:#e7a3a0;--bar-dec:#d98a86;--bar-oth:#8a8680;--bar-bg:#2b2926;--focus:#e7a3a0;
 --warn-bg:#2f2410;--warn-line:#a27a2e;--warn-ink:#f3d08f;
 --ds-0:#d4d1cc;--ds-1:#aeaaa4;--ds-2:#8a8680;--ds-3:#6c6964;--ds-4:#55524e;--ds-ns:#3d3b38;--ds-unk:#2c2a28;
 --st-regulation:#d98a86;--st-heor:#b86e69;--st-access:#8f4f4b;--st-research:#d4d1cc;--st-clinical:#a29e98;--st-industry:#6f6b66}}
*{box-sizing:border-box}
/* spacing scale: one set of gaps for every page */
:root{--sp-sec:28px;--sp-lab:4px;--sp-head:12px;--sp-lc:8px;--sp-blk:10px;--sp-gut:24px;--sp-card:8px;--sp-row:5px;
 --sp-line:3px;--sp-cap:6px;--sp-note:8px;--sp-pad:16px;--sp-mh:16px;--sp-foot:28px;--h1:28px}
html{-webkit-text-size-adjust:100%}
body{margin:0;padding:24px 24px 64px;background:var(--bg);color:var(--ink);
 font:16px/1.6 var(--sans);font-variant-numeric:tabular-nums}
.wrap{max-width:1100px;margin:0 auto}
a{color:var(--accent-ink);text-decoration:underline;text-decoration-thickness:1px;text-underline-offset:2px}
a:hover{text-decoration-thickness:2px}
:focus-visible{outline:2px solid var(--focus);outline-offset:2px;border-radius:2px}
/* panels and sections that only script or a #link focuses (tabindex=-1; Tab never lands on them): no ring, which
   browsers otherwise draw after a jump with no mouse use; tabs, links and buttons keep their keyboard ring */
[role=tabpanel][tabindex="-1"]:focus,[role=tabpanel][tabindex="-1"]:focus-visible,
.psec[tabindex="-1"]:focus,.psec[tabindex="-1"]:focus-visible,.acc[tabindex="-1"]:focus{outline:none}
.lnk{color:var(--accent-ink);cursor:pointer;text-decoration:underline;text-decoration-thickness:1px;text-underline-offset:2px}
.lnk:hover{text-decoration-thickness:2px}
/* masthead */
.mh{margin:0 0 var(--sp-mh)}
.mh-top{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:8px 24px;padding-bottom:8px}
.mh-word{font:600 14px/1.2 var(--sans);letter-spacing:.16em;text-transform:uppercase;color:var(--ink);margin:0}
.mh-dot{color:var(--accent);padding:0 .25em}
.beta{display:inline-block;margin-left:8px;padding:0 5px;font:600 10.5px/1.6 var(--sans);letter-spacing:.08em;color:var(--accent-ink);border:1px solid var(--accent);border-radius:3px;vertical-align:2px}
.sub{color:var(--mute);font-size:13px;margin:0}
.sub b{font-weight:600;color:var(--ink-2)}
.mh-rule{height:2px;background:var(--accent);margin:0}
.stalenote{background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--warn-ink);padding:8px 12px;margin:12px 0 0;font-size:14px}
.tabs{display:flex;gap:4px;border-bottom:1px solid var(--line);margin:0;position:sticky;top:0;background:var(--bg);z-index:10;
 overflow-x:auto;scrollbar-width:none;-webkit-overflow-scrolling:touch}
.tabs::-webkit-scrollbar{display:none}
.tab{flex:none;font-size:15px;padding:12px 12px 10px;color:var(--mute);cursor:pointer;border-bottom:2px solid transparent;white-space:nowrap;background:none;border-top:0;border-left:0;border-right:0;font-family:var(--sans)}
.tab:first-child{padding-left:0}
.tab:hover{color:var(--ink)}
.tab.on{color:var(--ink);font-weight:600;border-bottom-color:var(--accent)}
.tabcount{color:var(--faint);font-weight:400}
.view{display:none}.view.on{display:block}
.ptitle{font:600 var(--h1)/1.2 var(--serif);letter-spacing:-.01em;color:var(--ink);margin:0 0 var(--sp-head)}
.units{font-size:13.5px;color:var(--mute);line-height:1.55;margin:0 0 8px}
.jump{font-size:14.5px;margin:0 0 12px;line-height:1.9}
.jump a{color:var(--accent-ink)}
.jump .jdot{color:var(--faint)}
.tpi,.ni,.tabitems{font-size:.85em;color:var(--mute);font-weight:400}
.tpct{font-size:.85em;color:var(--mute)}
.tlist{margin:0;padding-left:18px}
.tlist li{font-size:15px;line-height:1.6;color:var(--ink-2);margin:0 0 4px}
.rel{list-style:none;margin:0;padding:0}
.rel li{margin:0 0 4px;line-height:1.5}
a.tab{text-decoration:none}
a.hb{color:inherit;text-decoration:none}
.mh-word a{color:inherit;text-decoration:none}
.vh{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}
.skip{position:absolute;left:-9999px;top:0}
.skip:focus{left:16px;top:8px;z-index:20;background:var(--bg);padding:6px 10px;outline:2px solid var(--focus)}
.fstate{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px 16px;margin:0;padding:var(--sp-card) 0;border-top:1px solid var(--line);border-bottom:1px solid var(--line)}
.activef{display:flex;flex-wrap:wrap;align-items:center;gap:6px;min-width:0}
.af-h{font-size:13px;color:var(--mute);margin-right:2px}
.afchip{display:inline-flex;align-items:center;gap:6px;font:13.5px var(--sans);color:var(--ink);background:var(--bg-soft);border:1px solid var(--line-2);border-radius:999px;padding:3px 10px;cursor:pointer;max-width:100%;text-align:left}
.afchip:hover{border-color:var(--ink-2)}
.afchip span{color:var(--mute)}
.fcount{display:flex;align-items:center;gap:12px;margin-left:auto;font-size:14px;color:var(--ink-2);white-space:nowrap}
.fcount b{color:var(--ink)}
.dnote.empty p{margin:0 0 8px;color:var(--ink-2)}
.srcdoc{color:var(--mute)}
.col{max-width:760px}
/* type */
h2,h3,.serif{font-family:var(--serif)}
.seccap{font-size:15px;color:var(--mute);margin:0 0 var(--sp-head);line-height:1.6;max-width:70ch}
.sec{font:600 22px/1.3 var(--serif);color:var(--ink);margin:var(--sp-sec) 0 var(--sp-note);letter-spacing:-.005em}
.sec:first-child,.sec.nomt{margin-top:0}
.subh{font:600 13px/1.4 var(--sans);letter-spacing:.06em;text-transform:uppercase;color:var(--ink-2);margin:var(--sp-gut) 0 var(--sp-note)}
.subh-n{font-weight:400;text-transform:none;letter-spacing:0;color:var(--mute);font-size:14px;margin-left:8px}
.abt{font-size:16px;color:var(--ink-2);line-height:1.7;max-width:70ch;margin:0 0 16px}
.abt.scope{font-size:15px;color:var(--mute)}
.dnote{border-top:1px solid var(--line);border-bottom:1px solid var(--line);padding:12px 0;font-size:14px;color:var(--mute);margin:0 0 16px}
.firstrun{font-size:14px;color:var(--mute);border-left:2px solid var(--line-2);padding:4px 12px;margin:0 0 16px}
abbr[title]{text-decoration:underline dotted;text-underline-offset:2px;cursor:help}
/* briefing */
.dateline{font:600 13px/1.4 var(--sans);letter-spacing:.08em;text-transform:uppercase;color:var(--mute);margin:0 0 var(--sp-lab)}
.btitle{font:600 var(--h1)/1.2 var(--serif);letter-spacing:-.012em;color:var(--ink);margin:0 0 var(--sp-head)}
.kf{list-style:none;margin:0 0 var(--sp-blk);padding:0;display:grid;grid-template-columns:repeat(5,minmax(0,1fr));border-top:1px solid var(--ink);border-bottom:1px solid var(--line)}
.kf-c{padding:12px 12px 12px 0;border-right:1px solid var(--line);margin-right:12px}
.kf-c:last-child{border-right:0;margin-right:0}
.kf-v{display:block;font:600 30px/1.1 var(--serif);color:var(--ink);font-variant-numeric:lining-nums tabular-nums}
.zfoot{font-size:13px;line-height:1.5;color:var(--mute);margin:6px 0 0}
.cntlink{white-space:nowrap}
.kf-z{display:block;margin-top:4px;font:500 14px/1.35 var(--sans);color:var(--ink-2)}
.kf-l{display:block;font-size:13.5px;line-height:1.35;color:var(--ink-2);margin-top:4px}
.kf-s{display:block;font-size:12.5px;color:var(--mute)}
.kf-m{font-size:11px;line-height:0}
.kf-m a{color:var(--accent-ink);text-decoration:none}
.tcov{font-size:13px;color:var(--mute);line-height:1.45;margin-top:6px}
.bstat{font-variant-numeric:tabular-nums}
/* figures */
.fig{margin:0 0 var(--sp-sec);padding:0}
.fig-t{font:600 17px/1.4 var(--serif);color:var(--ink);margin:0 0 var(--sp-lab)}
.fig-n{font-weight:600}
.fig-s{font-size:14px;color:var(--mute);margin:0 0 var(--sp-cap)}
.fig-note{font-size:13.5px;color:var(--mute);margin:var(--sp-note) 0 0;padding-top:var(--sp-note);border-top:1px solid var(--line);line-height:1.55}
.fig-note b{color:var(--ink-2);font-weight:600}
.fig-grp{font:600 12px/1.4 var(--sans);letter-spacing:.07em;text-transform:uppercase;color:var(--mute);margin:var(--sp-head) 0 var(--sp-lab)}
.fig-grp:first-of-type{margin-top:0}
.hb{display:grid;grid-template-columns:160px minmax(0,1fr) 96px;align-items:center;gap:12px;padding:4px 0;cursor:pointer;
 background:none;border:0;width:100%;text-align:left;font:inherit;color:inherit}
.hb:hover .hb-l{color:var(--accent-ink)}
.hb-l{font-size:15px;color:var(--ink)}
.hb-t,.hb-f{display:block}
.hb-t{height:12px;background:var(--bar-bg)}
.hb-f{height:12px;background:var(--bar-oth)}
.hb-f.dec{background:var(--bar-dec)}
.hb-v{font-size:15px;text-align:right;white-space:nowrap;color:var(--ink)}
.hb-v small{display:block;font-size:12px;color:var(--mute);line-height:1.2}
.hb-v small.hb-d{white-space:normal}
.hb-d .pd,.hb-d .jnote{font-size:12px;color:var(--mute);margin:0 0 0 4px}
.lgd{display:flex;flex-wrap:wrap;gap:4px 16px;font-size:13px;color:var(--mute);margin:8px 0 0}
.lgd i{display:inline-block;width:10px;height:10px;margin-right:6px;vertical-align:-1px}
/* latest developments */
.ld-cap{font-size:14px;color:var(--mute);margin:0 0 8px}
.art{border-top:1px solid var(--line);padding:16px 0 16px}
.art:last-child{border-bottom:1px solid var(--line)}
.art-k{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0 0 6px}
.art-t{font:600 19px/1.35 var(--serif);margin:0 0 var(--sp-line);letter-spacing:-.003em}
.art-t a{color:var(--ink);text-decoration:none}
.art-t a:hover{text-decoration:underline;text-decoration-thickness:1px}
.art-m{font-size:14px;color:var(--mute);margin:0 0 6px}
.art-w,.what{font-size:15px;color:var(--ink-2);margin:0;line-height:1.55}
.pdoc{font-size:13.5px;color:var(--mute);margin:4px 0 0;line-height:1.45}
.geo-ns{font-size:13.5px;color:var(--mute);margin:8px 0 0;line-height:1.45}
.a6-split{font-size:13.5px;color:var(--ink-2);margin:var(--sp-note) 0 0;line-height:1.55}
.a6-split b{font-weight:600}
.art-why{font-size:14px;color:var(--mute);margin:6px 0 0}
.art-why b{color:var(--ink-2);font-weight:600}
.art-flag{font:600 12px/1.4 var(--sans);letter-spacing:.07em;text-transform:uppercase;color:var(--accent-ink)}
.art.read{opacity:.55}
.bdg{display:inline-block;font:400 11px/1.6 var(--sans);letter-spacing:.02em;color:var(--faint);background:transparent;
 border:1px solid var(--line);padding:0 6px;border-radius:2px;white-space:nowrap}
.quietday{font:600 19px/1.4 var(--serif);color:var(--mute)}
/* side column */
.side{font-size:14.5px;color:var(--ink-2);border-top:2px solid var(--ink);padding-top:8px}
.side section{padding:12px 0;border-bottom:1px solid var(--line)}
.side-h{font:600 12px/1.4 var(--sans);letter-spacing:.08em;text-transform:uppercase;color:var(--mute);margin:0 0 4px}
.side p{margin:0;line-height:1.55}
/* tables */
.dtabw{overflow-x:auto;margin:4px 0 8px}
.dtab{border-collapse:collapse;font-size:14px;min-width:100%}
.dtab th,.dtab td{border-bottom:1px solid var(--line);padding:6px 8px;text-align:right;vertical-align:bottom;white-space:nowrap}
.dtab thead th{font-weight:600;color:var(--mute);font-size:13px;border-bottom:1px solid var(--line-2)}
.dtab tbody th{text-align:left;font-weight:400;color:var(--ink)}
.dtab td.fd{color:var(--accent-ink);font-weight:600}
.dtab-fit{table-layout:fixed;width:100%;min-width:0}
.dtab-fit th,.dtab-fit td{white-space:normal;overflow-wrap:break-word;hyphens:manual}
.dtab-fit thead th{line-height:1.3;vertical-align:bottom}
.dtab-fit th:first-child{width:22%;text-align:left}
.sst.dtab-fit th:first-child{width:34%}
.dtab-fit th,.dtab-fit td{padding:6px 4px}
.dtab .tpi{display:block;font-size:12px;color:var(--mute);font-weight:400;line-height:1.2}
.sst caption{caption-side:top;text-align:left;font:600 14px/1.4 var(--sans);color:var(--ink-2);padding:8px 0 4px}
.sst tr.sst-tot th,.sst tr.sst-tot td{font-weight:600;border-bottom:1px solid var(--line-2)}
/* stat blocks */
.tiles{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:0 var(--sp-gut);border-top:1px solid var(--line)}
.tiles.g2{grid-template-columns:repeat(2,minmax(0,1fr))}
.tile{padding:12px 0;border-bottom:1px solid var(--line)}
.tl{font-size:14px;color:var(--ink-2);font-weight:600}
.tsub{font-size:13.5px;color:var(--mute)}
.tv{font:600 28px/1.2 var(--serif);margin:4px 0 2px;color:var(--ink)}
.ts{font-size:13.5px;color:var(--mute);line-height:1.45}
/* panels (bar lists) */
.panels{display:grid;grid-template-columns:1fr 1fr;gap:0 32px}
.panel{min-width:0}
.ph{font:600 17px/1.4 var(--serif);margin:0 0 4px}
.psub{font-size:13.5px;color:var(--mute);margin-bottom:8px}
.trow{display:grid;grid-template-columns:132px minmax(0,1fr) auto;align-items:center;gap:10px;margin-bottom:6px}
.tn{font-size:14px;min-width:0;overflow-wrap:anywhere}.tn.dim,.tp.dim{color:var(--faint)}
.tb{height:8px;background:var(--bar-bg)}
.tf{height:8px;background:var(--bar-oth)}.tf.dec{background:var(--bar-dec)}.tf.down{background:var(--line-2)}
.tp{font-size:14px;color:var(--ink);text-align:right;white-space:nowrap;min-width:32px}
.tpi{display:block;font-size:11.5px;color:var(--mute);line-height:1.15}
.tcount{font-size:12.5px;color:var(--mute);text-align:right;white-space:nowrap;grid-column:3}
.tzero{text-align:right;font-size:13px;color:var(--mute);white-space:nowrap;grid-column:2/4}
.tnm{display:block}
.tclass{display:block;font-size:11px;color:var(--faint);text-transform:uppercase;letter-spacing:.03em}
.tclass.tcin{display:inline;margin-left:4px}
.tlow{font-size:14px;color:var(--mute);margin:8px 0 0}
.tmcard{border-left:3px solid var(--line-2);padding:4px 0 4px 16px;margin:4px 0 12px}
.tmcard-l{font:600 12px/1.4 var(--sans);letter-spacing:.07em;text-transform:uppercase;color:var(--mute)}
.tmcard-t{font:600 20px/1.3 var(--serif);display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.tmcard-s{font-size:14px;color:var(--mute);margin-top:2px}
.tmcard-pct{color:var(--ink)}
.newmini{font-size:11px;font-weight:600;text-transform:uppercase;color:var(--mute);border:1px solid var(--line-2);padding:0 5px;margin-left:6px}
.volnow{font-size:15px;margin:4px 0}
.ott{font-size:14px;color:var(--ink-2);margin:2px 0 8px}
/* study design stacked bar */
.dstack{display:flex;height:20px;background:var(--bar-bg);margin:8px 0 8px}
.dstack span{display:block;height:20px;border-right:2px solid var(--bg)}
.dsg{display:flex;flex-wrap:wrap;gap:4px 18px;margin:4px 0 0}
.dni{margin:6px 0 2px;font-size:13px;color:var(--mute)}
.dsg-c{display:inline-flex;gap:6px;align-items:baseline;font-size:14px}
.dsg-c i{display:inline-block;width:10px;height:10px}
.dsg-n{font-weight:600}
/* build health */
.bh{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:0 var(--sp-gut);border-top:1px solid var(--line);margin:0 0 8px}
.bh-m{padding:10px 0;border-bottom:1px solid var(--line)}
.bh-v{font:600 22px/1.2 var(--serif);color:var(--ink)}
.bh-l{font-size:13px;color:var(--mute);margin-top:2px;line-height:1.35}
/* trends chips */
.tchips{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 16px}
.tchip{display:inline-flex;align-items:center;gap:8px;font:inherit;font-size:14px;color:var(--ink);background:none;border:1px solid var(--line-2);border-radius:999px;padding:4px 12px;cursor:pointer}
.tchip:hover{border-color:var(--accent)}
.tchip-n{font-size:12.5px;color:var(--mute)}
/* evidence */
.searchbar{margin:0 0 var(--sp-blk)}
.search{width:100%;font:16px var(--sans);padding:10px 12px;border:1px solid var(--line-2);border-radius:2px;background:var(--bg);color:var(--ink)}
.search:focus{outline:2px solid var(--focus);outline-offset:1px}
.search::placeholder{color:var(--faint)}
.chiprow{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 var(--sp-blk)}
.dchip,button.f{display:inline-flex;align-items:center;gap:6px;font:14px var(--sans);color:var(--ink-2);background:none;border:1px solid var(--line-2);border-radius:999px;padding:4px 12px;cursor:pointer;white-space:nowrap}
.dchip:hover,button.f:hover{border-color:var(--ink-2)}
.dchip.on,button.f.on{border-color:var(--ink);color:var(--ink);font-weight:600;box-shadow:inset 0 0 0 1px var(--ink)}
.dchip .n,button.f .n{color:var(--mute);font-weight:400}
.ddot{width:8px;height:8px;border-radius:50%;background:var(--bar-oth);flex:none}
.ddot.dec{background:var(--bar-dec)}
.fbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0 0 var(--sp-blk)}
.sortl{font-size:13.5px;color:var(--mute);display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line-2);border-radius:999px;padding:2px 4px 2px 12px}
.sortsel{font:14px var(--sans);padding:3px 6px;border:0;background:transparent;color:var(--ink);cursor:pointer;max-width:190px}
.sortsel option{background:var(--bg);color:var(--ink)}
.moref{margin:0 0 var(--sp-blk)}
.moref>summary{cursor:pointer;font-size:14px;color:var(--accent-ink);padding:4px 0;list-style:none}
.moref>summary::-webkit-details-marker{display:none}
.moref>summary::before{content:"+ "}
.moref[open]>summary::before{content:"\2212  "}
.moref .fbar{margin-top:8px}
.spacer{flex:1}.count{color:var(--mute);font-size:14px;margin:0 0 8px}
.cat-head{font:600 17px/1.35 var(--serif);color:var(--ink-2);margin:0 0 var(--sp-lab)}
.cat-lead{font-size:14.5px;color:var(--mute);line-height:1.55;max-width:70ch;margin:0 0 var(--sp-note)}
.card{border-top:1px solid var(--line);padding:var(--sp-card) 0}
.card.read{opacity:.55}
.meta,.art-f{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;font-size:13px;color:var(--mute);margin:var(--sp-line) 0 0}
.src{font-size:14px;color:var(--mute)}
.viagn-q{font-size:12px;color:var(--mute);white-space:nowrap}
.ev,.mat,.geo,.mod,.rel,.tag{font-size:13px;color:var(--mute)}
.mat{color:var(--ink-2)}
h3{font-size:19px;margin:0 0 6px;font-weight:600;line-height:1.35}
h3 a{color:var(--ink);text-decoration:none}h3 a:hover{text-decoration:underline}
.summ{font-size:15px;color:var(--ink-2);margin:var(--sp-line) 0}
.also{font-size:14px;color:var(--mute);margin:4px 0}.also summary{cursor:pointer}.also ul{margin:6px 0 0 18px;padding:0}.also li{margin:3px 0}
.acts{margin-top:var(--sp-lab);display:flex;flex-wrap:wrap;gap:4px 16px;align-items:flex-start}
.acts button{background:none;border:none;padding:0;font:13.5px/1.5 var(--sans);color:var(--mute);cursor:pointer;text-decoration:underline;text-underline-offset:2px;flex:none}
.whyrank{flex:1 1 220px;min-width:0}
.whyrank>summary{line-height:1.5}
.tierleg{font-size:13px;color:var(--mute);margin:0 0 8px}
.tierl{font-size:13.5px;color:var(--mute);margin-right:4px}
.acts button:hover{color:var(--ink)}
.whyrank>summary{cursor:pointer;font-size:13.5px;color:var(--mute);list-style:none;text-decoration:underline;text-underline-offset:2px}
.whyrank>summary::-webkit-details-marker{display:none}
.whyrank ul{margin:6px 0 2px;padding-left:18px}
.whyrank li{font-size:13.5px;color:var(--mute);line-height:1.5}
.dl-line{font-size:14px;color:var(--mute);margin:var(--sp-sec) 0 0}
/* follow topics */
.tpc-lib{display:grid;grid-template-columns:repeat(2,1fr);gap:8px var(--sp-gut);margin:4px 0 8px}
.tpc-grp{min-width:0}
.tpc-h{font:600 12px/1.4 var(--sans);letter-spacing:.07em;text-transform:uppercase;color:var(--mute);margin:4px 0 4px}
.tpc{display:flex;align-items:center;gap:8px;max-width:100%;padding:4px 0;border-bottom:1px solid var(--line)}
.tpc-strip{display:flex;flex-wrap:wrap;gap:8px}
.tpc-strip .tpc{border:1px solid var(--line-2);border-radius:999px;padding:2px 10px}
.tpc-star{font:inherit;font-size:15px;line-height:1;color:var(--mute);background:none;border:none;cursor:pointer;padding:0 2px;flex:none}
.tpc-star.on{color:var(--accent-ink)}
.tpc-l{font-size:14.5px;color:var(--ink-2);cursor:pointer;flex:1 1 auto;min-width:0}
.tpc-l:hover{color:var(--accent-ink)}
.tpc-n{font-size:13px;color:var(--mute)}
.tpc-zero{opacity:.7}
.tpc-rss{font-size:11.5px;font-weight:600;letter-spacing:.04em;color:var(--mute);border:1px solid var(--line-2);padding:0 5px;text-decoration:none;flex:none}
#your-topics{margin:0 0 4px}
.tpc-your-h{font:600 12px/1.4 var(--sans);letter-spacing:.07em;text-transform:uppercase;color:var(--mute);margin:0 0 6px}
.tpc-your{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px}
.tpc-chip{font-size:14px;color:var(--ink-2);border:1px solid var(--line-2);border-radius:999px;padding:2px 10px;cursor:pointer}
/* methods */
.trust{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:0 var(--sp-gut);border-top:1px solid var(--line);margin:0 0 8px}
.trust>div{padding:12px 0;border-bottom:1px solid var(--line);font-size:14.5px;color:var(--ink-2);line-height:1.55}
.trust h3{font:600 16px/1.35 var(--serif);margin:0 0 4px}
.steps{counter-reset:st;list-style:none;margin:0 0 8px;padding:0}
.steps li{counter-increment:st;position:relative;padding:8px 0 8px 40px;border-top:1px solid var(--line);font-size:15px;color:var(--ink-2);line-height:1.6}
.steps li::before{content:counter(st);position:absolute;left:0;top:8px;font:600 18px/1.4 var(--serif);color:var(--accent-ink)}
.steps b{color:var(--ink);font-weight:600}
.principles{margin:0 0 8px;padding-left:20px}
.principles li{font-size:15px;color:var(--ink-2);line-height:1.6;margin-bottom:8px}.principles b{color:var(--ink);font-weight:600}
.faq{margin:0 0 var(--sp-gut)}
.faqi{border-top:1px solid var(--line);padding:10px 0;font-size:15px;color:var(--ink-2);line-height:1.62}
.faqi summary{font-weight:600;color:var(--ink);cursor:pointer}
.faqi[open] summary{margin-bottom:6px}
.cite{font-size:14px;color:var(--ink-2);border-left:3px solid var(--line-2);padding:4px 12px;margin:0 0 16px}
/* footer */
.pagefoot{font-size:13.5px;color:var(--mute);line-height:1.7;margin-top:var(--sp-foot);border-top:1px solid var(--line-2);padding-top:var(--sp-pad)}
.pagefoot p{margin:0 0 6px}
.pagefoot .cite{border:0;padding:0;margin:0 0 6px;font-size:13.5px;color:var(--ink-2)}
.fdot{color:var(--faint)}
.discmore{display:inline}
.discmore>summary{display:inline;cursor:pointer;color:var(--accent-ink);list-style:none;text-decoration:underline;text-underline-offset:2px}
.discmore>summary::-webkit-details-marker{display:none}
.discmore[open]{display:block;margin:6px 0 0}
/* misc retained */
.split{height:8px;background:var(--bar-bg);overflow:hidden;margin:4px 0 6px}
.sfill{height:8px;background:var(--bar-oth)}
.slab{display:flex;justify-content:space-between;font-size:12.5px;color:var(--mute)}
.spark svg{width:100%;height:52px;display:block;margin-top:6px}
.sparl{font-size:12px;color:var(--mute);margin-top:6px}
.pd{font-size:12px;margin-left:2px;color:var(--mute)}
/* page sections, grids and side contents */
.pg{max-width:1100px}
.psec{margin:0 0 var(--sp-sec);scroll-margin-top:56px}
.sec-l{font:600 12px/1.4 var(--sans);letter-spacing:.12em;text-transform:uppercase;color:var(--accent-ink);margin:0 0 var(--sp-lab)}
h2.sec-l{margin-bottom:var(--sp-lc)}
.sec-h{font:600 24px/1.3 var(--serif);color:var(--ink);margin:0 0 var(--sp-lab);letter-spacing:-.005em}
.sec-q{font:italic 15px/1.5 var(--serif);color:var(--mute);margin:0 0 var(--sp-head)}
.sec-h+.seccap,.sec-h+div,.sec-h+ul,.sec-h+.grid{margin-top:var(--sp-head)}
.grid{display:grid;gap:var(--sp-gut);align-items:start}
.grid>.psec{margin-bottom:0}
.grid.g1{grid-template-columns:minmax(0,1fr)}
.grid.g2{grid-template-columns:repeat(2,minmax(0,1fr))}
.grid.g3{grid-template-columns:repeat(3,minmax(0,1fr))}
.grid>*{min-width:0}
.grid .fig{margin-bottom:0}
.hbars{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 32px;align-items:start}
.hcol{min-width:0}
.hbars .hb{grid-template-columns:132px minmax(0,1fr) 84px}
.browse{font-size:14px;margin:0 0 0 auto}
.econ{font-size:14px;color:var(--ink-2);margin:12px 0 0;line-height:1.5}
.recon{color:var(--ink-2)}
.a6 tr.covrow th,.a6 tr.covrow td{background:var(--bg-soft);color:var(--ink-2);font-size:13px}
.a6 th:first-child{width:22%}
.a6 th,.a6 td{overflow-wrap:normal;hyphens:auto}
.bline{font-size:14px;color:var(--mute);margin:0;padding-top:12px;border-top:1px solid var(--line)}
.tsep{color:var(--faint);padding:0 2px}
.a9w{position:relative;margin:4px 0 0}
.a9c{display:block;width:100%;height:auto;min-height:180px;max-height:220px;background:none}
.a9y{font-size:12px;color:var(--mute);margin:0 0 2px}
.a9x{display:flex;justify-content:space-between;font-size:12px;color:var(--mute);margin:2px 0 0}
.lgd-k{font-weight:600;color:var(--ink-2)}
.grid.g2.bhg{grid-template-columns:minmax(0,2fr) minmax(0,3fr)}
.bhg .bh{grid-template-columns:repeat(2,minmax(0,1fr))}
.bhg .sst thead th{font-size:12px;overflow-wrap:normal;hyphens:auto}
.bhg .sst.dtab-fit th:first-child{width:30%}
.searchbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.searchbar .search{flex:1 1 320px;width:auto}
.withtoc{display:grid;grid-template-columns:184px minmax(0,1fr);gap:0 40px;align-items:start}
.tocmain{min-width:0}
.toc{position:sticky;top:64px;font-size:14px}
.toc-h{font:600 12px/1.4 var(--sans);letter-spacing:.08em;text-transform:uppercase;color:var(--mute);margin:0 0 8px}
.toc ul{list-style:none;margin:0;padding:0;border-left:1px solid var(--line)}
.toc li{margin:0}
.toc a{display:block;padding:4px 0 4px 12px;margin-left:-1px;border-left:2px solid transparent;color:var(--ink-2);text-decoration:none}
.toc a:hover{color:var(--accent-ink)}
.toc a.on{color:var(--ink);font-weight:600;border-left-color:var(--accent)}
.card3{border-top:2px solid var(--ink);padding-top:var(--sp-card);font-size:14.5px;color:var(--ink-2);line-height:1.55}
.card3 h3{font:600 17px/1.35 var(--serif);margin:0 0 var(--sp-lab)}
.card3 p{margin:0}
.perf{font-size:15px;color:var(--ink-2);margin:16px 0 0}
.steps5{list-style:none;margin:0 0 var(--sp-gut);padding:0;display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:16px;counter-reset:st}
.steps5 li{counter-increment:st;border-top:2px solid var(--ink);padding-top:8px;font-size:14px;line-height:1.55;color:var(--ink-2)}
.steps5 li::before{content:counter(st);display:block;font:600 18px/1.3 var(--serif);color:var(--accent-ink)}
.steps5 b{color:var(--ink);display:block}
.m-h{font:600 17px/1.35 var(--serif);margin:var(--sp-gut) 0 var(--sp-head)}
.grid>div>.m-h:first-child,.grid>div>h3:first-child{margin-top:0}
.crow{display:grid;grid-template-columns:232px minmax(0,1fr);gap:var(--sp-gut);align-items:start}
.c-l{font-size:13.5px;color:var(--mute);line-height:1.5}
.c-d{font-weight:600;color:var(--ink-2)}
.c-l .art-k{margin:var(--sp-line) 0 0}
.tpc-lib{grid-template-columns:repeat(3,minmax(0,1fr))}
.tpc-col{min-width:0}
.tpc-grp{margin:0 0 12px}
.footnav{margin:0 0 6px}
/* compact Briefing */
.bpg .slots{align-items:stretch;margin:0}
.bpg .slot{display:flex}
.fc{display:flex;flex-direction:column;width:100%;border-top:2px solid var(--ink);padding:var(--sp-card) 0 0}
.fc-k{margin:0 0 2px}
.fc-t{font:600 16px/1.28 var(--serif);margin:0 0 var(--sp-cap);display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.fc-t a,.lr-t a{color:var(--ink);text-decoration:none}
.fc-t a:hover,.lr-t a:hover{text-decoration:underline;text-decoration-thickness:1px}
.fc-m,.lr-m{margin-top:auto;display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;font-size:13.5px;color:var(--mute);line-height:1.45}
.lcols{row-gap:0}
.lr{border-top:1px solid var(--line);padding:var(--sp-row) 0}
.lcol .lr:last-child{border-bottom:1px solid var(--line)}
.lr-t{font:600 15px/1.3 var(--serif);margin:0 0 var(--sp-line);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
/* page top: title or dateline with the counts toggle; info toggles; the developments definition */
.ptop,.sec-lrow{position:relative;display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 16px}
.ptop{margin:0}
.howto>summary{list-style:none;cursor:pointer;font:400 13.5px/1.4 var(--sans);color:var(--mute);white-space:nowrap}
.howto>summary::-webkit-details-marker{display:none}
.howto>summary:hover,.howto[open]>summary{color:var(--accent-ink)}
.howto>summary:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
.howto-i{font-size:14px;color:var(--accent-ink)}
.howto-b{position:absolute;left:0;top:100%;z-index:6;width:min(560px,100%);background:var(--bg);border:1px solid var(--line-2);
 border-top:2px solid var(--accent);padding:12px 16px;font-size:14px;line-height:1.55;color:var(--ink-2)}
.howto-b ul{margin:0;padding-left:18px}.howto-b li{margin:0 0 4px}.howto-b p{margin:0}
.dterm{text-decoration:underline dotted;text-underline-offset:3px;cursor:help;position:relative}
.dterm:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
.dterm:hover::after,.dterm:focus::after{content:attr(data-def);position:absolute;left:0;top:calc(100% + 6px);z-index:7;
 width:max-content;max-width:min(300px,80vw);white-space:normal;background:var(--ink);color:var(--bg);font:400 13px/1.45 var(--sans);
 letter-spacing:0;text-transform:none;padding:8px 10px;text-align:left}
.mh .dterm::after{left:auto;right:0}
/* Briefing: domain stack, Of note */
.dsbar{display:flex;height:12px;background:var(--bar-bg);margin:4px 0 8px}
.dsbar span{display:block;height:100%}
.dsleg{display:flex;flex-wrap:wrap;gap:4px 18px;margin:0 0 var(--sp-blk);font-size:14px;color:var(--ink-2)}
.dsl{color:inherit;text-decoration:none;white-space:nowrap}
.dsl:hover{color:var(--accent-ink);text-decoration:underline}
.dsl i{display:inline-block;width:10px;height:10px;margin-right:6px;vertical-align:-1px}
.dsl b{font-weight:600;color:var(--ink);font-variant-numeric:tabular-nums}
.dsmore{margin-left:auto;white-space:nowrap}
.ofnote{font-size:15px;line-height:1.6;color:var(--ink);border-left:3px solid var(--accent);background:var(--bg-soft);padding:var(--sp-cap) var(--sp-pad);margin:0}
/* About: one row, footer lines */
.abrow{margin:0 0 var(--sp-sec);row-gap:var(--sp-sec)}
.abline{font-size:16px;line-height:1.6;color:var(--ink-2);margin:0}
.abname{font:600 17px/1.4 var(--serif);color:var(--ink)}
.fcav,.frel{color:var(--ink-2)}
/* Analysis section panels */
.psec[hidden]{display:none}
.nextsec{margin:var(--sp-sec) 0 0;padding-top:var(--sp-blk);border-top:1px solid var(--line);font-size:15px}
.antabs.js a.on{color:var(--ink);font-weight:600;border-left-color:var(--accent)}
/* Methods: summary box and one-open accordion, one reading column */
.mcol{max-width:700px}
.msum{border:1px solid var(--line);border-left:3px solid var(--accent);padding:var(--sp-head) var(--sp-pad);margin:0 0 var(--sp-sec)}
.msum ul{list-style:none;margin:0;padding:0;font-size:15px;line-height:1.6;color:var(--ink-2)}
.msum-o{margin:0 0 10px;padding-bottom:10px;border-bottom:1px solid var(--line)}
.msum-o p{margin:0;font-size:16px;line-height:1.55;color:var(--ink)}
.accs{border-bottom:1px solid var(--line)}
.acc{border-top:1px solid var(--line)}
.acc>summary{list-style:none;cursor:pointer;display:grid;grid-template-columns:minmax(0,1fr) auto;gap:2px 16px;padding:var(--sp-head) var(--sp-pad)}
.acc>summary::-webkit-details-marker{display:none}
.acc>summary:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
.acc-h{font:600 20px/1.3 var(--serif);margin:0;color:var(--ink)}
.acc-d{grid-column:1;font-size:14px;color:var(--mute)}
.acc-i{grid-row:1/span 2;grid-column:2;align-self:center;color:var(--accent-ink);font:600 22px/1 var(--sans)}
.acc-i::before{content:"+"}
.acc[open] .acc-i::before{content:"\2212"}
.acc[open]>summary,.acc[open]>.acc-b{background:var(--bg-soft)}
.acc[open]>summary{border-bottom:1px solid var(--line)}
.acc-b{padding:var(--sp-pad);line-height:1.6}
.acc-b>*{margin-top:0;margin-bottom:var(--sp-blk)}
.acc-b>*:last-child{margin-bottom:0}
.acc-b>.m-h{margin:var(--sp-gut) 0 var(--sp-head)}
.acc-b>.m-h:first-child{margin-top:0}
.acc-b .abt,.acc-b .faqi,.acc-b .principles li,.acc-b .facts,.acc-b .steps5 li{line-height:1.6}
.acc .steps5{grid-template-columns:minmax(0,1fr);gap:8px}
.acc .steps5 li{border-top:0;padding-top:0}
.acc .steps5 li::before{display:inline;margin-right:6px}
.acc .steps5 b{display:inline}
.facts{margin:0 0 12px;display:grid;grid-template-columns:150px minmax(0,1fr);gap:6px 16px;font-size:15px;line-height:1.55}
.facts dt{font-weight:600;color:var(--ink)}
.facts dd{margin:0;color:var(--ink-2)}
/* About */
p.lead{font:400 22px/1.45 var(--serif);color:var(--ink);max-width:820px;margin:0 0 var(--sp-sec)}
.kbox{border-left:3px solid var(--accent);background:var(--bg-soft);padding:var(--sp-head) var(--sp-pad);font-size:16px;line-height:1.6;color:var(--ink-2);max-width:820px}
.kbox p{margin:0 0 var(--sp-blk)}.kbox p:last-child{margin:0}
.grid.g2x2{grid-template-columns:repeat(2,minmax(0,1fr))}
/* mobile */
@media(max-width:899px){
 .grid.g2,.grid.g3,.grid.g2.bhg,.grid.g2x2,.hbars,.tpc-lib,.steps5{grid-template-columns:minmax(0,1fr)}
 .antabs.js ul{flex-wrap:nowrap;overflow-x:auto;gap:0 18px;scrollbar-width:none}
 .antabs.js li+li::before{content:none}
 .antabs.js a{display:block;white-space:nowrap;text-decoration:none;color:var(--ink-2);padding:6px 0;border-bottom:2px solid transparent}
 .antabs.js a.on{border-bottom-color:var(--accent);font-weight:600}
 .facts{grid-template-columns:minmax(0,1fr);gap:2px 0}
 .facts dd{margin-bottom:8px}
 p.lead{font-size:19px}
 .withtoc{grid-template-columns:minmax(0,1fr);gap:8px}
 .toc{position:static;font-size:14px;margin:0 0 8px}
 .toc-h{display:none}
 .toc ul{display:flex;flex-wrap:wrap;gap:4px 0;border-left:0}
 .toc li+li::before{content:"\00b7";color:var(--faint);padding:0 6px}
 .toc a{display:inline;padding:0;margin:0;border:0;color:var(--accent-ink);text-decoration:underline;text-underline-offset:2px}
 .toc a.on{font-weight:400}
 .toc a.hs .toc-f{display:none}
 .toc a.hs::after{content:attr(data-s)}
 .crow{grid-template-columns:minmax(0,1fr);gap:4px}
 .c-l{display:flex;flex-wrap:wrap;gap:2px 10px;align-items:center}
 .c-l .art-k{margin:0}
 .a9c{min-height:140px}
 .a6.dtab-fit{table-layout:auto;min-width:560px}
 .a6 th,.a6 td{overflow-wrap:normal;hyphens:auto}
 .a9t.dtab-fit{table-layout:auto;min-width:640px}
 .a9t th,.a9t td{overflow-wrap:normal;white-space:nowrap}
 .a6 tr.covrow th{min-width:150px}
}
@media(max-width:640px){
:root{--h1:24px}
.kf{grid-template-columns:repeat(2,minmax(0,1fr))}.kf-c{border-right:0;margin-right:0;padding:10px 0;border-bottom:1px solid var(--line)}.kf-c:first-child{grid-column:1/-1}.kf-c:last-child{border-bottom:0}.kf-v{font-size:26px}
.hbars .hb{grid-template-columns:112px minmax(0,1fr) 72px}
.sec-h{font-size:21px}
.fstate{align-items:flex-start}.fcount{margin-left:0}
 body{padding:16px 16px 48px}
 .tabs{margin:0 -16px;padding:0 6px;flex-wrap:nowrap;gap:0;overflow-x:auto;scrollbar-width:none}
 .tab{font-size:clamp(12px,3.5vw,14.5px);padding:11px clamp(2px,0.9vw,7px) 9px}
 .browse{margin-left:0;flex-basis:100%}
 .hb{grid-template-columns:112px minmax(0,1fr) 72px;gap:8px}
 .hb-l{font-size:14px}
 .art-t{font-size:18px}
 .panels{grid-template-columns:1fr}
 .tiles,.tiles.g2,.bh,.trust{grid-template-columns:1fr}
 .trow{grid-template-columns:112px minmax(0,1fr) auto}
 .tpc-lib{grid-template-columns:1fr}
 .sortsel{max-width:150px}
 .fbar{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px}
 .fbar .sortl{flex-direction:column;align-items:stretch;gap:0;border-radius:6px;padding:4px 8px;font-size:12px;min-width:0}
 .fbar .sortsel{max-width:none;width:100%;padding:2px 0;font-size:14px}
 .moref .fbar button.f{justify-content:center}
 .chiprow{gap:6px}
 .dchip{padding:3px 10px;font-size:13.5px}
 .afchip{font-size:13px}
}
"""

# 2026-12-08: freshness. The page is static, so "n h ago" is computed in the browser from the build time baked into
# the header (data-built). A build older than 36 h gets a visible notice: the daily build may be delayed or failing.
# 2026-12-14: the notice is not in the static HTML at all (a text-only reader of a fresh page sees no warning); the
# script creates and inserts it only when the build is actually stale. Its wording is assembled from STALE_H so the
# page source never carries the warning sentence either.
FRESHNESS_FN = ("const STALE_H=36,DAY_H=26;"
                "function freshness(builtIso,nowMs){const b=Date.parse(builtIso);if(isNaN(b))return null;"
                "const ms=Math.max(0,nowMs-b);const h=Math.floor(ms/3600000);"
                "return {hours:h,stale:ms>STALE_H*3600000,label:h<1?'less than 1 h ago':h+' h ago',"
                "day:ms>DAY_H*3600000};}"
                "function agoText(f){return '('+f.label+')'+(f.day?' (over a day old)':'');}"
                "function staleNotice(f){if(!f||!f.stale)return null;"
                "return {head:'This page is older than '+STALE_H+' hours',"
                "rest:'. The daily build may be delayed or failing, "
                "so recent items may be missing.'};}")
FRESHNESS_JS = FRESHNESS_FN + (
    "(function(){const el=document.getElementById('fresh');if(!el)return;"
    "const f=freshness(el.dataset.built,Date.now());if(!f)return;"
    "const a=document.getElementById('fresh-ago');if(a)a.textContent=agoText(f);"
    "const t=staleNotice(f);if(!t)return;"
    "const s=document.createElement('div');s.id='stale';s.className='stalenote';s.setAttribute('role','status');"
    "const b=document.createElement('b');b.textContent=t.head;s.appendChild(b);"
    "s.appendChild(document.createTextNode(t.rest));el.insertAdjacentElement('afterend',s);})();")

COMMON_JS = r"""
(function(){
  const tb=document.querySelector('.tabs');
  if(tb){const f=()=>tb.classList.toggle('end',tb.scrollLeft+tb.clientWidth>=tb.scrollWidth-4);
    tb.addEventListener('scroll',f,{passive:true}); window.addEventListener('resize',f); f();
    const on=tb.querySelector('.tab.on'); if(on&&on.offsetLeft+on.offsetWidth>tb.clientWidth-24){tb.scrollLeft=on.offsetLeft+on.offsetWidth-tb.clientWidth+40;f();}}
  // Analysis: the side contents become a tablist; one section panel at a time; the hash names the panel
  const tl=document.querySelector('nav.antabs');
  if(tl){
    const links=[...tl.querySelectorAll('a[href^="#"]')], ids=links.map(a=>a.getAttribute('href').slice(1));
    const panels=ids.map(id=>document.getElementById(id));
    if(links.length&&panels.every(Boolean)){
      tl.classList.add('js');
      const ul=tl.querySelector('ul'); ul.setAttribute('role','tablist'); ul.setAttribute('aria-label','Analysis sections');
      ul.querySelectorAll('li').forEach(li=>li.setAttribute('role','presentation'));
      links.forEach((a,i)=>{a.id='tab-'+ids[i];a.setAttribute('role','tab');a.setAttribute('aria-controls',ids[i]);
        panels[i].setAttribute('role','tabpanel');panels[i].setAttribute('aria-labelledby','tab-'+ids[i]);panels[i].tabIndex=-1;});
      const sel=id=>{let k=ids.indexOf(id);if(k<0)k=0;
        links.forEach((a,i)=>{const on=i===k;a.classList.toggle('on',on);a.setAttribute('aria-selected',on?'true':'false');
          a.tabIndex=on?0:-1;panels[i].hidden=!on;});return panels[k];};
      const fromHash=()=>{const h=decodeURIComponent(location.hash.slice(1));if(!h)return [ids[0],null];
        if(ids.includes(h))return [h,null];const el=document.getElementById(h);const pn=el&&el.closest('[role=tabpanel]');
        return pn?[pn.id,el]:[ids[0],null];};
      const top=pn=>{const r=pn.getBoundingClientRect();if(r.top<0||r.top>innerHeight)pn.scrollIntoView();};
      const go=(id,push)=>{if(push&&location.hash.slice(1)!==id)history.pushState(null,'','#'+id);return sel(id);};
      const arrive=()=>{const [h,el]=fromHash();const pn=sel(h);if(el)el.scrollIntoView();else if(location.hash)top(pn);};
      arrive();
      window.addEventListener('popstate',arrive); window.addEventListener('hashchange',arrive);
      tl.addEventListener('click',e=>{const a=e.target.closest('a[role=tab]');if(!a)return;e.preventDefault();
        top(go(a.getAttribute('href').slice(1),true));});
      tl.addEventListener('keydown',e=>{const i=links.indexOf(document.activeElement);if(i<0)return;
        const n={ArrowRight:i+1,ArrowDown:i+1,ArrowLeft:i-1,ArrowUp:i-1,Home:0,End:links.length-1}[e.key];
        if(n===undefined)return;e.preventDefault();const j=(n+links.length)%links.length;links[j].focus();go(ids[j],true);});
      document.addEventListener('click',e=>{const a=e.target.closest('a.nextsec-a');if(!a)return;e.preventDefault();
        const pn=go(a.getAttribute('href').slice(1),true);pn.scrollIntoView();pn.focus({preventScroll:true});});
    }
  }
  // a figure's counts link: opens the page's counts explanation (without JavaScript the link goes to it)
  document.addEventListener('click',e=>{const a=e.target.closest('a.cntlink');if(!a)return;
    const d=document.getElementById(a.getAttribute('href').slice(1));if(!d)return;e.preventDefault();d.open=true;
    d.scrollIntoView({block:'center'});d.querySelector('summary').focus({preventScroll:true});});
  // Methods: a one-open accordion; all sections are open without JavaScript; the hash opens and scrolls to one
  const acc=[...document.querySelectorAll('details.acc')];
  if(acc.length){
    const only=d=>acc.forEach(x=>{if(x!==d)x.open=false;});
    const arrive=()=>{const h=decodeURIComponent(location.hash.slice(1));const el=h&&document.getElementById(h);
      const d=el&&el.closest('details.acc');if(!d)return;d.open=true;only(d);el.scrollIntoView();};
    acc.forEach(d=>{d.open=false;d.addEventListener('toggle',()=>{if(!d.open)return;only(d);
      if(location.hash.slice(1)!==d.id)history.replaceState(null,'','#'+d.id);});});
    arrive(); window.addEventListener('hashchange',arrive);
  }
  document.addEventListener('keydown',e=>{
    if(e.key!=='Enter'&&e.key!==' ') return;
    const t=e.target.closest('[role=button]'); if(t&&t.tagName!=='BUTTON'){e.preventDefault();t.click();}
  });
})();
"""

JS = r"""
const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
const DEF={layer:'all',topic:'all',q:'',tier:'all',region:'all',stype:'all',mat:'all',matl:'all',hsub:'all',dwin:'all',
           strength:'all',relevance:'all',modality:'all',hideRead:false};
const F=Object.assign({},DEF);
let sort='importance';
// the control behind each filter (a select), and the order and names of the active-filter chips
const SEL={region:'#fregion',stype:'#fstype',mat:'#fmat',matl:'#fmateriality',hsub:'#fsub',dwin:'#fdate',
           strength:'#fstrength',relevance:'#frel',modality:'#fmod'};
const FNAME={layer:'Domain',topic:'Topic',q:'Search',region:'Region',stype:'Source type',mat:'Design',
             matl:'Item type',hsub:'HEOR & HTA subtype',dwin:'Date',tier:'Cadence',strength:'Evidence',relevance:'Relevance',
             modality:'Modality',hideRead:'Read items'};
function withinDays(d,n){ if(!d) return false; const t=Date.parse(d); if(isNaN(t)) return false; return (Date.now()-t) <= (n+1)*864e5; }
const FKEY='aiheor_follow_v1';
function followed(){ try{return JSON.parse(localStorage.getItem(FKEY)||'[]')}catch(e){return[]} }
function toggleFollow(slug){ let a=followed(); a=a.includes(slug)?a.filter(x=>x!==slug):a.concat([slug]); try{localStorage.setItem(FKEY,JSON.stringify(a))}catch(e){} renderFollowState(); }
function renderFollowState(){ const f=followed();
  $$('.tpc-star').forEach(b=>{const on=f.includes(b.dataset.follow); b.textContent=on?'★':'☆'; b.classList.toggle('on',on);});
  const box=$('#your-topics'); if(box){ box.innerHTML = f.length
    ? ('<div class="tpc-your-h">Your topics</div><div class="tpc-your">'+f.map(s=>`<span class="tpc-chip" data-topic="${s}" role="button" tabindex="0">${esc((TOPIC_LABELS&&TOPIC_LABELS[s])||s)}</span>`).join('')+'</div>')
    : ''; } }
const KEY='aiheor_read_v1';
let read; try{ read=new Set(JSON.parse(localStorage.getItem(KEY)||'[]')); }catch(e){ read=new Set(); }
const save=()=>{ try{localStorage.setItem(KEY,JSON.stringify([...read]));}catch(e){} };
const LABEL={daily:'Daily',weekly:'Weekly',monthly:'Monthly'};
const EVC={'Primary evidence':'ev-prim','Secondary evidence':'ev-sec','Policy signal':'ev-pol','Market signal':'ev-mkt','Commentary':'ev-com'};
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const safeUrl=u=>(/^https?:\/\//i.test(u||'')?u:'#');
// href decision, mirroring build.link_url: the item's own url (resolved_url is blank)
// (a Google-News redirect for gnews items). NEVER publisher_url (the homepage), which is not the article.
const hrefOf=i=>(i.resolved_url||i.url||'');
const chipOf=v=>document.querySelector('.dchip[data-layer="'+v+'"]');

function valueText(k){ const v=F[k];
  if(k==='layer'){ const c=chipOf(v); return c?c.dataset.label:v; }
  if(k==='topic') return (TOPIC_LABELS&&TOPIC_LABELS[v])||v;
  if(k==='q') return '“'+v+'”';
  if(k==='tier') return LABEL[v]||v;
  if(k==='hideRead') return 'hidden';
  const s=SEL[k]&&$(SEL[k]);
  if(s){ const o=[...s.options].find(o=>o.value===v); if(o) return o.text; }
  return v; }
function activeKeys(){ return Object.keys(FNAME).filter(k=>F[k]!==DEF[k]); }
function syncControls(){
  Object.entries(SEL).forEach(([k,s])=>{ const el=$(s); if(el) el.value=F[k]; });
  const qq=$('#q'); if(qq && qq.value.trim()!==F.q) qq.value=F.q;
  $$('[data-tier]').forEach(b=>b.classList.toggle('on',b.dataset.tier===F.tier));
  const h=$('#hide'); if(h) h.classList.toggle('on',F.hideRead);
  $$('.dchip').forEach(c=>{ const on=(c.dataset.layer||'all')===F.layer; c.classList.toggle('on',on); c.setAttribute('aria-pressed',on?'true':'false'); });
}
function syncUrl(){ try{ const p=new URLSearchParams();
  if(F.topic!=='all') p.set('topic',F.topic); if(F.layer!=='all') p.set('layer',F.layer); if(F.q) p.set('q',F.q);
  const s=p.toString(); history.replaceState(null,'',s?('?'+s):location.pathname); }catch(e){} }
function clearKey(k){ F[k]=DEF[k]; }
function resetAll(){ Object.assign(F,DEF); }
function update(){ syncControls(); syncUrl(); render(); }

function matches(i){
  const ql=F.q.toLowerCase();
  return (F.tier==='all'||i.tier===F.tier)
    && (F.layer==='all'||i.layer===F.layer)
    && (F.topic==='all'||(i.topics||[]).includes(F.topic))
    && (F.region==='all'||i.region===F.region)
    && (F.stype==='all'||i.stype===F.stype)
    && (F.strength==='all'||i.strength===F.strength)
    && (F.relevance==='all'||i.relevance===F.relevance)
    && (F.modality==='all'||i.modality===F.modality)
    && (F.mat==='all'||i.design===F.mat)
    && (F.matl==='all'||i.materiality===F.matl)
    && (F.hsub==='all'||i.heor_subtype===F.hsub)
    && (F.dwin==='all'||withinDays(i.date,+F.dwin))
    && !(F.hideRead&&read.has(i.id))
    && (!ql||((i.title+' '+i.source+' '+(i.summary||'')).toLowerCase().includes(ql)));
}
function render(){
  const list=ITEMS.filter(matches);
  const byDateDesc=(a,b)=>(b.date||'').localeCompare(a.date||'');
  const cmp={
    importance:(a,b)=>((b.score||0)-(a.score||0))||((a.tb??1)-(b.tb??1))||byDateDesc(a,b),
    newest:byDateDesc,
    geography:(a,b)=>(a.country||'zzz').localeCompare(b.country||'zzz')||((b.score||0)-(a.score||0)),
    source:(a,b)=>(a.publisher||a.source).localeCompare(b.publisher||b.source)||byDateDesc(a,b),
  }[sort]||((a,b)=>(b.score||0)-(a.score||0));
  list.sort(cmp);
  // 2.72 event clusters: a secondary report nests under its primary when the primary is listed too
  const listed=new Set(list.map(i=>i.id)), nested={};
  const isNested=i=>i.cluster_id&&i.is_primary===false&&listed.has(i.cluster_id.slice(3));
  list.forEach(i=>{ if(isNested(i)) (nested[i.cluster_id]=nested[i.cluster_id]||[]).push(i); });
  const shown=list.filter(i=>!isNested(i));
  const alsoHtml=i=>{ const s=(i.is_primary&&nested[i.cluster_id])||[]; if(!s.length) return '';
    const pubs=[...new Set(s.map(x=>x.publisher||x.source))].join(', ');
    return `<details class="also"><summary>Also reported by ${s.length}: ${esc(pubs)}</summary><ul>${s.map(x=>`<li><a href="${esc(safeUrl(hrefOf(x)))}" target="_blank" rel="noopener">${esc(x.title)}</a> <span class="src">${esc(x.publisher||x.source)} · ${x.date||'date unknown'}</span></li>`).join('')}</ul></details>`; };
  // heading of the list: the topic, the search, the domain, else all updates
  const h=$('#cat-head'), l=$('#cat-lead');
  if(F.topic!=='all'){ const T=valueText('topic'); h.textContent=T; l.textContent='Following “'+T+'”: items in this build tagged to this topic.'; }
  else if(F.q){ h.textContent='Search results'; l.textContent='Items matching '+valueText('q')+' in the latest build.'; }
  else if(F.layer!=='all'){ const c=chipOf(F.layer); h.textContent=c?c.dataset.label:'Updates'; l.textContent=c?c.dataset.desc:''; }
  else { h.textContent='All updates'; l.textContent=''; }
  // active filters: one removable chip each, then the live count and Reset
  const act=activeKeys();
  const named=act.map(k=>`${FNAME[k]}: ${esc(valueText(k))}`);
  $('#activef').innerHTML = act.length
    ? '<span class="af-h">Active filters</span>'+act.map((k,n)=>`<button type="button" class="afchip" data-clear="${k}" aria-label="Remove filter ${esc(FNAME[k])}: ${esc(valueText(k))}">${named[n]} <span aria-hidden="true">×</span></button>`).join('')
    : '';
  // one count line: "119 developments (123 items) match" (items only where they differ); the live region says the same
  const nev=new Set(list.map(i=>i.cluster_id||('ev-'+i.id))).size;
  const dw=nev===1?'development':'developments', iw=list.length!==nev?` (${list.length} item${list.length===1?'':'s'})`:'';
  const rn=$('#res-n'), rw=$('#res-h .dterm'), ri=$('#res-i'); if(rn) rn.textContent=nev; if(rw) rw.textContent=dw; if(ri) ri.textContent=iw;
  $('#count').innerHTML = `<span class="vh">${nev} ${dw}${iw} match</span>`+(read.size?`${read.size} read`:'');
  $('#feed').innerHTML = shown.map(i=>`
    <article class="card crow ${read.has(i.id)?'read':''}">
      <div class="c-l"><div class="c-d">${i.date||'date unknown'}</div>
      <div class="c-s">${esc(i.publisher||i.source)}${i.country?` · ${esc(i.country)}`:''}${(i.gnews&&!i.resolved_url)?' <span class="viagn-q">(via Google News)</span>':''}</div>
      <div class="art-k">${(()=>{const b=BADGE_OF[i.materiality||'other']||'other';return `<span class="bdg bdg-${b}" title="${esc(MATL[i.materiality]||'Other')} (rule-based)">${esc(BADGE[b]+(i.sec?' · '+SECONDARY:''))}</span>`;})()}</div></div>
      <div class="c-r">
      <h3 class="art-t"><a href="${esc(safeUrl(hrefOf(i)))}" target="_blank" rel="noopener">${esc(i.title)}</a></h3>
      ${whatOf(i)?`<div class="what">${esc(whatOf(i))}</div>`:''}
      ${i.pdoc?`<div class="pdoc">${esc(i.pdoc)}</div>`:''}
      <div class="meta"><span class="tag ${i.tier}" title="How often the source is checked: ${esc(LABEL[i.tier]||'')}">${LABEL[i.tier]}</span>
        ${i.etype?`<span class="ev ${EVC[i.strength]||''}" title="${esc(i.strength||'')}">${esc(i.etype)}</span>`:''}
        ${i.design?`<span class="mat" title="Study design (from title and metadata): ${esc(i.design)}">${esc(i.design)}</span>`:''}
        ${RS_CARD[i.record_status]?`<span class="mat rst" title="Record status (rule-based): ${esc(RS_CARD[i.record_status])}">${esc(RS_CARD[i.record_status])}</span>`:''}
        ${i.heor_subtype?`<span class="mat hsub" title="HEOR and HTA subtype (rule-based): ${esc(i.heor_subtype)}">${esc(i.heor_subtype)}</span>`:''}
        ${i.modality?`<span class="mod">${esc(i.modality)}</span>`:''}
        ${i.relevance&&i.relevance!=='Direct clinical'?`<span class="rel">${esc(i.relevance)}</span>`:''}</div>
      ${i.summary?`<div class="summ">${esc(i.summary.length>200?i.summary.slice(0,200).replace(/\s+\S*$/,'')+'…':i.summary)}</div>`:''}
      ${alsoHtml(i)}
      <div class="acts">
        <button type="button" data-i="${esc(i.id)}">${read.has(i.id)?'Mark unread':'Mark read'}</button>
        ${(i.why&&i.why.length)?`<details class="whyrank"><summary>Why ranked · ${i.score}</summary><ul>${i.why.map(w=>`<li>${esc(w)}</li>`).join('')}</ul></details>`:''}
      </div></div>
    </article>`).join('') || (act.length
      ? `<div class="dnote empty"><p>0 of ${ITEMS.length} items match ${named.join(' · ')}.</p><button type="button" class="f" data-reset>Reset all filters</button></div>`
      : `<div class="dnote empty"><p>0 items in this build.</p></div>`);
  $$('.acts button[data-i]').forEach(b=>b.onclick=()=>{const id=b.dataset.i;read.has(id)?read.delete(id):read.add(id);save();render();});
}
document.addEventListener('click',e=>{
  const st=e.target.closest('.tpc-star'); if(st){ e.preventDefault(); toggleFollow(st.dataset.follow); return; }
  const tp=e.target.closest('[data-topic]'); if(tp){ e.preventDefault(); goToTopic(tp.dataset.topic); return; }
  const cl=e.target.closest('[data-clear]'); if(cl){ clearKey(cl.dataset.clear); update();
    const nx=$('.afchip')||$('#q'); if(nx) nx.focus(); return; }
  if(e.target.closest('[data-reset]')){ resetAll(); update(); const qq=$('#q'); if(qq) qq.focus(); }
});
function goToTopic(slug){ resetAll(); F.topic=slug; update(); window.scrollTo(0,0); }
$$('.dchip').forEach(c=>c.onclick=()=>{ F.layer=c.dataset.layer||'all'; update(); });
$$('[data-tier]').forEach(b=>b.onclick=()=>{ F.tier=b.dataset.tier; update(); });
const hb=$('#hide'); if(hb) hb.onclick=()=>{ F.hideRead=!F.hideRead; update(); };
const sortSel=$('#sort'); if(sortSel) sortSel.onchange=()=>{ sort=sortSel.value; render(); };
Object.entries(SEL).forEach(([k,s])=>{ const el=$(s); if(el) el.onchange=()=>{ F[k]=el.value; update(); }; });
const fr=$('#freset'); if(fr) fr.onclick=()=>{ resetAll(); update(); };
const qi=$('#q'); if(qi) qi.oninput=()=>{ F.q=qi.value.trim(); syncUrl(); render(); };
// links from the other pages: evidence.html?layer=…, ?q=…, ?topic=…
(function(){ try{ const p=new URLSearchParams(location.search);
  const t=p.get('topic'), ly=p.get('layer'), qv=p.get('q');
  if(t && TOPIC_LABELS && TOPIC_LABELS[t]) F.topic=t;
  if(ly && chipOf(ly)) F.layer=ly;
  if(qv) F.q=qv.trim();
}catch(e){} })();
syncControls(); render(); renderFollowState();
"""
# 2.78: the record statuses a card shows, with their labels (from RECORD_STATUS_CARD / RECORD_STATUS_LABEL)
JS = ("const RS_CARD=" + json.dumps({r: RECORD_STATUS_LABEL[r] for r in RECORD_STATUS_CARD}, separators=(",", ":"))
      + ";" + JS)

LAYER_LABEL = {"research": "AI research & models", "clinical": "Clinical evidence & trials",
               "heor": "HEOR, HTA & value assessment", "regulation": "Regulatory, safety & authorisation",
               "access": "Market access, reimbursement & coverage", "industry": "Industry, investment & partnerships"}

# how the six layers cluster on the Feed tab
# Browse by stage: grouped like Analysis (DIMENSIONS); display only, stages unchanged
LAYER_GROUPS = [(name, list(ks)) for name, _hint, ks in DIMENSIONS]

# self-explanatory name + what the feed represents (shown at the top of each list)
LAYER_NAV = {
    "research": ("AI research & models",
        "Can AI do this? Frontier AI research, models, methods and evaluation techniques that are "
        "directly relevant to healthcare or biomedical AI — an early signal of emerging capabilities. "
        "Generic AI benchmarks and methods with no material biomedical focus are excluded."),
    "clinical": ("Clinical evidence & trials",
        "Does it work in patients? Clinical studies, trials and real-world evaluations "
        "assessing AI performance, safety or effectiveness in healthcare settings."),
    "heor": ("HEOR, HTA & value assessment",
        "How is the clinical, economic and broader healthcare value of AI technologies assessed, and how can "
        "this evidence inform adoption and funding decisions? Health technology assessment, "
        "health economics, cost-effectiveness, budget impact, reimbursement evidence and frameworks for "
        "evaluating the clinical, economic and system value of AI-enabled healthcare technologies."),
    "regulation": ("Regulatory, safety & authorisation",
        "Regulatory, safety and governance developments — what requirements, expectations and authorisations "
        "apply to the technology? Regulatory guidance, AI governance requirements, safety expectations and "
        "AI-enabled medical device authorisations. Guidance and consultations are not authorisations; an "
        "authorisation is a formal regulatory determination."),
    "access": ("Market access, reimbursement & coverage",
        "How is AI reaching clinical practice? Coverage decisions, reimbursement policies, procurement "
        "and commissioning programmes, payer guidance, and other mechanisms that translate evidence and "
        "authorisation into routine clinical use. " + ACCESS_MECHANISMS),
    "industry": ("Industry, investment & partnerships",
        "Who is doing business around healthcare AI? Commercial strategy, investment and M&A, "
        "partnerships and licensing, product launches, vendor/procurement decisions, build-vs-buy, "
        "and enterprise adoption involving a commercial actor. Regulatory, reimbursement, "
        "clinical-evidence, HEOR/HTA and broad digital-health policy signals live in their own categories."),
}


def _topic_text(i):
    return (i.get("source", "") + " " + i.get("title", "") + " " + i.get("summary", "")).lower()


# Follow-topics registry — curated saved filters, grouped by the three pillars plus clinical
# areas. Every item is tagged at build time with the topics it matches (deterministic rules
# only). Slugs are permanent: they become RSS feed names and shareable ?topic= URLs.
TOPICS = [
    {"slug": "ai-clinical-studies", "pillar": "Evidence", "label": "AI clinical studies",
     "pred": lambda i: i["layer"] == "clinical"},
    {"slug": "economic-endpoint-trials", "pillar": "Evidence", "label": "Economic-endpoint trials",
     "pred": lambda i: _econ_endpoint(i)},
    {"slug": "hta-value-evidence", "pillar": "Evidence", "label": "HTA & value evidence",
     "pred": lambda i: i["layer"] == "heor"},
    {"slug": "ai-research", "pillar": "Evidence", "label": "AI research & models",
     "pred": lambda i: i["layer"] == "research"},
    {"slug": "fda-ai-authorisations", "pillar": "Authorisation", "label": "FDA AI authorisations",
     "pred": _is_fda_authorisation},
    {"slug": "ema-activity", "pillar": "Authorisation", "label": "EMA activity",
     "pred": lambda i: "EMA" in i.get("source", "")},
    {"slug": "mhra-updates", "pillar": "Authorisation", "label": "MHRA updates",
     "pred": lambda i: "MHRA" in i.get("source", "")},
    {"slug": "regulatory-activity", "pillar": "Authorisation", "label": "All regulatory activity",
     "pred": lambda i: i["layer"] == "regulation"},
    {"slug": "cms-coverage", "pillar": "Coverage", "label": "CMS coverage and payment developments",
     "pred": lambda i: "CMS" in i.get("source", "")},
    {"slug": "nice-evaluations", "pillar": "Coverage", "label": "NICE evaluations",
     "pred": is_nice_source},
    {"slug": "ntap-activity", "pillar": "Coverage", "label": "NTAP activity",
     "pred": lambda i: "ntap" in _topic_text(i) or "new technology add-on" in _topic_text(i)},
    {"slug": "cpt-coding", "pillar": "Coverage", "label": "CPT / coding activity",
     "pred": lambda i: "cpt" in _topic_text(i)},
    {"slug": "diga-updates", "pillar": "Coverage", "label": "DiGA updates",
     "pred": lambda i: "diga" in _topic_text(i)},
    {"slug": "reimbursement-coverage", "pillar": "Coverage", "label": "All reimbursement & coverage",
     "pred": lambda i: i["layer"] == "access"},
    # A-17: the specialty follow-topics share ONE matcher with the Analysis specialty scan
    # (clinical_area_of: title + summary, SPECIALTIES vocabulary). They used to read the SOURCE name too —
    # tagging every item from a 'Radiology & Imaging' feed or a specialty-named query (query ≠ content, as
    # for geography, E9) — with a narrower vocabulary, so the two counts diverged (A08) on most builds.
    {"slug": "oncology-ai", "pillar": "Clinical area", "label": "Oncology AI",
     "pred": lambda i: "Oncology" in clinical_area_of(i)},
    {"slug": "cardiology-ai", "pillar": "Clinical area", "label": "Cardiology AI",
     "pred": lambda i: "Cardiology" in clinical_area_of(i)},
    {"slug": "radiology-imaging-ai", "pillar": "Clinical area", "label": "Radiology & imaging AI",
     "pred": lambda i: "Radiology & imaging" in clinical_area_of(i)},
    {"slug": "mental-health-ai", "pillar": "Clinical area", "label": "Mental-health AI",
     "pred": lambda i: "Mental health" in clinical_area_of(i)},
    {"slug": "digital-therapeutics", "pillar": "Clinical area", "label": "Digital therapeutics",
     "pred": lambda i: any(w in _topic_text(i) for w in ("digital therapeutic", "dtx", "diga"))},
    # A-16: general-AI-vendor / newsletter items stay listed and filterable here (own RSS feed), but are
    # excluded from market-access figures and the featured slot.
    {"slug": "ai-vendor-horizon", "pillar": "Horizon", "label": "AI-vendor / horizon",
     "pred": is_ai_vendor},
]
TOPIC_BY_SLUG = {t["slug"]: t for t in TOPICS}
POPULAR_TOPICS = ["fda-ai-authorisations", "cms-coverage", "nice-evaluations",
                  "economic-endpoint-trials", "oncology-ai", "digital-therapeutics"]
TOPIC_PILLARS = ["Evidence", "Authorisation", "Coverage", "Clinical area", "Horizon"]
# the topic library in three columns (display grouping of the pillars; the topics are unchanged)
TOPIC_COLUMNS = ((("Evidence", ("Evidence",)), ("Horizon", ("Horizon",))),
                 (("Authorisation and coverage", ("Authorisation", "Coverage")),),
                 (("Clinical areas", ("Clinical area",)),))


def tag_topics(items):
    """Attach each item's matching topic slugs (used by the feed, Follow library and RSS)."""
    for i in items:
        i["topics"] = [t["slug"] for t in TOPICS if t["pred"](i)]
    return items


def _topic_counts(items):
    c = {t["slug"]: 0 for t in TOPICS}
    for i in items:
        for s in i.get("topics", []):
            if s in c:
                c[s] += 1
    return c


def _topic_events(items):
    ev = event_counts_by(items, lambda i: i.get("topics", []))
    return {t["slug"]: ev.get(t["slug"], 0) for t in TOPICS}


_TOPIC_HELP = "Follow an evidence stream — open it in Evidence, save it in this browser, or subscribe via RSS."


def _topic_row(t, count, events=None):
    slug = t["slug"]
    events = count if events is None else events
    zero = " tpc-zero" if count == 0 else ""
    return (f'<div class="tpc{zero}">'
            f'<button class="tpc-star" data-follow="{slug}" aria-label="Save {html.escape(t["label"])} in this browser">☆</button>'
            f'<span class="tpc-l" role="button" tabindex="0" data-topic="{slug}">{html.escape(t["label"])}'
            + (f': <span class="tpc-n">{NONE_SHORT}</span>' if count == 0
               else f' <span class="tpc-n">{units_html(events, count, "ni")}</span>')
            + f'</span>{VH_SEP}'
            f'<a class="tpc-rss" href="feed-{slug}.xml" title="RSS feed" aria-label="RSS feed: {html.escape(t["label"])}" '
            f'target="_blank" rel="noopener">RSS</a>'
            f'</div>')


def popular_topics_html(items):
    # Home strip: a curated teaser showing only topics with activity today
    counts, events = _topic_counts(items), _topic_events(items)
    rows = "".join(_topic_row(TOPIC_BY_SLUG[s], counts[s], events[s]) for s in POPULAR_TOPICS
                   if s in TOPIC_BY_SLUG and counts.get(s, 0) > 0)
    if not rows:
        return ""
    return ('<div class="sec">Follow topics</div>'
            f'<div class="seccap">{_TOPIC_HELP}</div>'
            f'<div class="tpc-strip">{rows}</div>')


def topic_library_html(items):
    # Evidence library: the full tracked vocabulary — every topic with its count (incl. 0),
    # grouped by pillar. Zeros are kept on purpose; they show what the monitor covers.
    counts, events = _topic_counts(items), _topic_events(items)

    def grp(title, pillars):
        rows = "".join(_topic_row(t, counts.get(t["slug"], 0), events.get(t["slug"], 0)) for t in TOPICS
                       if t["pillar"] in pillars)
        return f'<div class="tpc-grp"><h3 class="tpc-h">{html.escape(title)}</h3>{rows}</div>' if rows else ""
    cols = "".join(f'<div class="tpc-col">{"".join(grp(t, ps) for t, ps in col)}</div>' for col in TOPIC_COLUMNS)
    return (f'<p class="seccap">{_TOPIC_HELP}</p>'
            '<div id="your-topics"></div>'
            f'<div class="tpc-lib">{cols}</div>')


def _rss_xml(title, desc, subset):
    from email.utils import format_datetime
    base = "https://asarmah123.github.io/ai-health-evidence-monitor/"
    now_rfc = format_datetime(datetime.now(timezone.utc))
    sep = " · "
    parts = []
    for e in subset:                                  # front-page entries (rss_entries): an item or a document group
        d = _pdate(e.get("date", ""))
        pub = f"<pubDate>{format_datetime(datetime(d.year, d.month, d.day, tzinfo=timezone.utc))}</pubDate>" if d else ""
        link = safe_url(e["url"])
        lead = e.get("lead") or {}
        _what = what_this_is(lead)
        dsc = html.escape(badge_text(lead) + (": " + _what if _what else "") + sep
                          + e["publisher"] + sep + (e.get("date") or "date unknown")
                          + (sep + also_reported_text(e.get("also")) if e.get("also") else ""))
        title_html = html.escape(e["title"])
        parts.append(
            f"<item><title>{title_html}</title>"
            f"<link>{html.escape(link)}</link>"
            f'<guid isPermaLink="true">{html.escape(link)}</guid>'
            f"<description>{dsc}</description>{pub}</item>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<?xml-stylesheet type="text/xsl" href="feed.xsl"?>\n'
            '<rss version="2.0"><channel>'
            f'<title>{html.escape(title)}</title>'
            f'<link>{base}</link>'
            f'<description>{html.escape(desc)}</description>'
            '<language>en-gb</language>'
            f'<lastBuildDate>{now_rfc}</lastBuildDate>'
            + "".join(parts) + '</channel></rss>')


def write_rss(items):
    """Static RSS 2.0 of the day's highest-ranked items — same data as the page, honest dates."""
    ranked = rss_entries(items)
    (DOCS / "feed.xml").write_text(
        _rss_xml("AI in Health — Evidence Monitor",
                 W5_SHORT,
                 ranked), encoding="utf-8")
    (DOCS / "feed.xsl").write_text(FEED_XSL, encoding="utf-8")


def write_topic_feeds(items):
    """One RSS feed per Follow topic (feed-<slug>.xml) — deterministic subsets of the build."""
    for t in TOPICS:
        subset = rss_entries([i for i in items if t["slug"] in i.get("topics", [])])
        title = "AI in Health — " + t["label"]
        desc = t["label"] + " — " + W5_SHORT
        (DOCS / ("feed-" + t["slug"] + ".xml")).write_text(_rss_xml(title, desc, subset), encoding="utf-8")
    print(f"  topic feeds written: {len(TOPICS)}")


_MANIFEST_SOURCE_HEALTH = (("daily_sources_updated", "daily_updated"), ("daily_sources_expected", "daily_expected"),
                           ("weekly_monthly_search_sources", "weekly_monthly_search"),
                           ("weekly_monthly_search_sources_updated", "weekly_monthly_search_updated"),
                           # pre-rename keys kept as aliases (same value) for a deprecation period (2026-12-08 G1)
                           ("weekly_monthly_sources", "weekly_monthly_search"),
                           ("weekly_monthly_sources_updated", "weekly_monthly_search_updated"),
                           ("failed_sources", "failed"))


def build_identity(built_iso=None):
    """(build_id, generated_at) of this build: the CI run id (else the build time's digits) and the build time.
    Every page, the manifest, the history row and both exports carry the same pair."""
    from datetime import datetime, timezone
    gen = built_iso or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (os.environ.get("GITHUB_RUN_ID", "") or re.sub(r"[^0-9]", "", gen)[:14]), gen


def build_identity_meta(built_iso=None):
    """The two <meta> tags that stamp a page with its build."""
    bid, gen = build_identity(built_iso)
    return f'<meta name="build-id" content="{html.escape(bid)}"><meta name="generated-at" content="{html.escape(gen)}">'


def write_manifest(items, health, feed_log=None, built_iso=None):
    """Machine-readable build manifest (docs/build.json): build metadata for debugging,
    telemetry and any future API/export. Not user-facing. A failed QA gate aborts before
    this runs, so a manifest only ever describes a validated, published build."""
    from datetime import datetime, timezone
    _bid, _gen = build_identity(built_iso)
    manifest = {
        "build_id": _bid,
        "generated_at": _gen,
        "taxonomy_version": TAXONOMY_VERSION,
        "git_commit": os.environ.get("GITHUB_SHA", ""),
        "items_published": len(items),
        "sources_contributing": health.get("contributing"),
        "sources_expected": health.get("expected"),
        "silent_sources": len(health.get("zero_steady", [])),
        # the Briefing's status line reads these three (build_status_counts)
        "errored_sources": build_status_counts(health)["failed"],
        "fallback_sources": build_status_counts(health)["fallback"],       # count only; the detail stays in history
        # 2026-12-08: the headline health line (native daily sources against native daily sources; weekly and
        # monthly feeds and news searches, quiet is normal)
        **{k: (health.get("source_health") or {}).get(f) for k, f in _MANIFEST_SOURCE_HEALTH},
        "undated_items": health.get("undated"),
        # 2026-12-16: status counts by source type and jurisdiction group (counts only; totals reconcile above)
        "source_status": health.get("source_status"),
        "geography_placed": sum(1 for i in items if i.get("region")),
        "geography_completeness_pct": (round(100 * sum(1 for i in items if i.get("region")) / len(items), 1)
                                       if items else 0.0),
        # Operational objective: raise the share of items that link to a NATIVE article URL (a direct
        # publisher/regulator/journal page) rather than an unresolvable Google-News redirect. This is the
        # tracked lever for link-provenance quality — grow it by adding native feeds (not more validators).
        "native_url_pct": (round(100 * sum(1 for i in items
                                           if "news.google.com" not in (i.get("url") or "")) / len(items), 1)
                           if items else 0.0),
        "gnews_redirect_items": sum(1 for i in items if "news.google.com" in (i.get("url") or "")),
        # 2026-12-20: attempts, final status and recovery per source, without names (the source list is private)
        "retrieval": retrieval_counts(health.get("source_kinds")),
        "qa": dict(_QA_STATS),
        "qa_passed": True,
        # A-25: the private feed-log write result. write_ok false = today's new rows were NOT logged (loud: also
        # an L01 WARN in validation). null = no private write attempted (local build without a token).
        "feed_log": {k: (feed_log or {}).get(k) for k in ("write_ok", "write_error", "write_attempts", "new",
                                                           "new_backfill")},
    }
    (DOCS / "build.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"  build.json written (taxonomy v{TAXONOMY_VERSION})")


# ---- Source coverage page (docs/coverage.html) — 2026-12-08; source list private since 2026-12-09 ------------------
# Built from the live configuration at build time. PUBLISHED: one row per jurisdiction only: the depth per category
# (database / feed only / news search only / not monitored / n/a), the number of sources and the named gaps. NOT
# published: source or feed names, official URLs, per-source limits, query strings (the source list is private).
# The per-source rows are computed in memory for the counts and the B02 check only.
COV_CATS = (("authorisations", "Authorisations"), ("guidance", "Guidance & policy"),
            ("hta", "HTA decisions"), ("payer", "Payer / coverage decisions"))
COV_JURISDICTIONS = (
    ("us-fda", "United States — FDA"),
    ("us-cms", "United States — CMS"),
    ("us-other", "United States — other HTA & payers (ICER, commercial payers)"),
    ("eu", "European Union — EMA & EU HTA"),
    ("uk-mhra", "United Kingdom — MHRA"),
    ("uk-nice", "England — NICE & NHS England"),
    ("de", "Germany — BfArM / G-BA / IQWiG / InEK"),
    ("fr", "France — HAS / ANSM"),
    ("ca", "Canada"),
    ("au", "Australia"),
    ("jp", "Japan"),
    ("cn", "China"),
    ("kr", "South Korea"),
    ("in", "India"),
    ("it", "Italy"),
    ("se", "Sweden"),
    ("nl", "Netherlands"),
    ("ch", "Switzerland — Swissmedic"),
    ("eu-other", "Other Europe (BE, IE, PL, ES, Nordics, AT)"),
    ("apac-other", "Other Asia-Pacific (Singapore, Thailand)"),
    ("latam", "Latin America (Brazil, Mexico, Argentina)"),
    ("mea", "Middle East & Africa (Saudi Arabia, UAE, South Africa)"),
    ("global", "Global / multilateral (WHO, OECD, IMDRF, HTA networks)"),
)
# Cells that do not apply: the body in that row makes no decision of that kind, so "not monitored" would misstate a
# gap (2026-12-08 decision 3). Shown as "n/a" only while no source covers the cell; a covered cell shows its depth.
COV_NOT_APPLICABLE = {
    ("us-fda", "hta"), ("us-fda", "payer"),           # FDA authorises and regulates; no HTA or coverage decisions
    ("us-cms", "authorisations"),                     # CMS pays; it does not authorise devices
    ("us-other", "authorisations"),                   # ICER and commercial payers do not authorise devices
    ("uk-mhra", "hta"), ("uk-mhra", "payer"),         # MHRA regulates; NICE / NHS England assess and pay
    ("ch", "hta"), ("ch", "payer"),                   # Swissmedic regulates; Swiss HTA and coverage are federal (FOPH)
    ("uk-nice", "authorisations"),                    # NICE / NHS England do not authorise devices
    ("eu", "payer"),                                  # no EU-level payer: coverage is national
    ("global", "payer"),                              # multilateral bodies make no coverage decisions
}
# 2026-12-15: an Authorisations cell may read "official feed" / "database" only where a source publishes
# authorisation decisions. In these rows device authorisation is not by the monitored body (EU: notified bodies,
# EUDAMED; Switzerland: notified-body conformity assessment, swissdamed registration), so no official feed or
# database fills the cell, whatever its configuration says. A news search tagged for it still shows "news search
# only", as in other rows; with none, the cell reads "not monitored" and the gap is named below.
COV_AUTHORISATIONS_UNPUBLISHED = {"eu", "ch"}
# Known gaps worth naming, per jurisdiction (what a reader might assume is covered but is not).
COV_NOT_MONITORED = {
    "us-fda": "AI devices whose public authorisation record does not identify them as AI; FDA web news outside "
              "the Federal Register",
    "us-cms": "LCD full text (licence-gated); MAC bulletins and billing articles; some payer tables are not yet monitored; "
              "HCPCS/CPT code files",
    "us-other": "Commercial payer medical policies are not read directly (news search only)",
    "eu": "Notified-body CE certificates and EUDAMED (EU device authorisation is not by EMA); JCA reports are found "
          "by news search only",
    "uk-mhra": "MHRA device registrations (PARD) database",
    "uk-nice": "NICE guidance database (only the NICE news page and news searches)",
    "de": "BfArM DiGA directory, InEK NUB lists and G-BA decision database (news search only)",
    "fr": "ANSM (not monitored); HAS opinions found by news search only; PECAN found by news search only",
    "ca": "Health Canada MDALL licence database; CDA-AMC reports found by site-scoped news search only",
    "au": "ARTG (TGA) database; PBAC/MSAC outcomes found by news search only",
    "jp": "PMDA approvals database and Chuikyo minutes (news search only)",
    "cn": "NMPA approvals database (news search only); NHSA decisions found by news search only",
    "kr": "MFDS approvals database; HIRA decisions found by news search only",
    "in": "CDSCO device registration database (news search only); ABDM and other payer programmes found by news search only",
    "it": "AIFA/regional HTA decisions (news search only)",
    "se": "TLV decisions database (news search only)",
    "nl": "Zorginstituut package advice database (news search only)",
    "ch": "Device authorisations (conformity assessment by notified bodies; swissdamed registration); federal HTA "
          "and coverage decisions (FOPH)",
    "eu-other": "National HTA and payer databases (news search only)",
    "apac-other": "HSA (Singapore) register; HITAP reports via its own feed only; ACE evaluations (Singapore) found by news search only",
    "latam": "ANVISA, COFEPRIS and ANMAT registers; CONITEC reports (news search only)",
    "mea": "SFDA, SAHPRA and MOHAP registers (news search only)",
    "global": "—",
}
# 2026-12-09: each source's jurisdiction and body come from its own entry in the private configuration:
#   jurisdiction: {<key>: [<categories>]}   (or a bare key / list of keys: no category)
#   body: regulator | HTA | payer | journal | ...
# Categories are the four COV_CATS; sources that feed evidence, trials, research or trade news carry no category.
# A source without a (known) jurisdiction is Unclassified, which validate_build reports (B02).
_COV_DEPTH_RANK = {"database": 3, "official feed": 2, "news search only": 1}
_OFFICIAL_BODIES = {"regulator", "HTA", "payer", "government", "HTA network", "multilateral body", "standards body",
                    "professional society", "registry"}


def _cov_rule(entry):
    """(body, {jurisdiction: [categories]}) from a source entry's own `jurisdiction` / `body` fields."""
    raw = (entry or {}).get("jurisdiction")
    if isinstance(raw, str):
        raw = {raw: []}
    elif isinstance(raw, (list, tuple)):
        raw = {k: [] for k in raw}
    known = dict(COV_JURISDICTIONS)
    cats = {c for c, _ in COV_CATS}
    jur = {k: [c for c in (v or []) if c in cats] for k, v in (raw or {}).items() if k in known}         if isinstance(raw, dict) else {}
    return ((entry or {}).get("body") or "unclassified") if jur else "unclassified", jur


def _cov_depth(group, body):
    if group in ("federal_register", "pubmed", "ctgov", "arxiv", "openfda", "cms_payment_rules",
                 "cms_coverage_database"):
        return "database"
    if group == "gnews":
        return "news search only"
    return "official feed" if body in _OFFICIAL_BODIES else "feed"


def source_coverage(cfg, health=None, history=None, built_iso=""):
    """(rows, summary). rows: one dict per configured source (in memory only: name, jurisdiction, body, depth —
    never published). summary: one dict per jurisdiction, {category: depth label}, the number of sources and the
    named gaps (the published page)."""
    srcs = []
    for grp in SOURCE_GROUPS_ALL:
        for e in cfg.get(grp, []):
            srcs.append((grp, e))
    if cfg.get("arxiv"):
        srcs.append(("arxiv", dict(cfg["arxiv"], name="arXiv")))
    if cfg.get("openfda"):
        srcs.append(("openfda", dict(cfg["openfda"], name="FDA — AI device authorisations")))
    rows = []
    for grp, e in srcs:
        body, jur = _cov_rule(e)
        rows.append({
            "source": e["name"],
            "jurisdiction": "; ".join(dict(COV_JURISDICTIONS)[j] for j in jur) or "Unclassified",
            "body": body,
            "_jur": jur, "_depth": _cov_depth(grp, body),
        })
    summary = []
    for key, label in COV_JURISDICTIONS:
        cells = {}
        for cat, _ in COV_CATS:
            best = None
            for r in rows:
                if (cat == "authorisations" and key in COV_AUTHORISATIONS_UNPUBLISHED
                        and r["_depth"] != "news search only"):
                    continue
                if cat in r["_jur"].get(key, []):
                    if best is None or _COV_DEPTH_RANK.get(r["_depth"], 2) > _COV_DEPTH_RANK.get(best, 2):
                        best = r["_depth"]
            cells[cat] = ({"feed": "feed only"}.get(best, best)       # 2.73: a body's own feed reads "official feed"
                          or ("n/a" if (key, cat) in COV_NOT_APPLICABLE else "not monitored"))
        n = sum(1 for r in rows if key in r["_jur"])
        summary.append({"key": key, "jurisdiction": label, "sources": n, **cells,
                        "not_monitored": COV_NOT_MONITORED.get(key, "")})
    return rows, summary


# 2026-12-17: the coverage table in three groups. A row that names bodies ("United States \u2014 FDA") is an
# institutional group; the global / multilateral row is its own group; every other row is a jurisdiction or a regional
# group of jurisdictions.
COV_GROUPS = (("institutional", "Institutional groups: named bodies within one jurisdiction"),
              ("jurisdiction", "Jurisdictions and regional groups"),
              ("global", "Global and multilateral groups"))
COV_ROW_TOTAL_NOTE = ("A source can serve several jurisdictions or groups (a news search or a multilateral feed, for "
                      "example), so the Sources column adds up to {total}, more than the {unique} unique sources.")


def coverage_group(s):
    """'institutional', 'jurisdiction' or 'global' for a coverage summary row (2026-12-17)."""
    if s.get("key") == "global":
        return "global"
    return "institutional" if " \u2014 " in s.get("jurisdiction", "") else "jurisdiction"


def coverage_jurisdiction_count(summary):
    """Jurisdictions (or regional groups) with at least one source, counting the US and UK sub-rows once and
    leaving out the global / multilateral row. This is the N in every published "N jurisdictions or groups"."""
    return len({s["key"].split("-")[0] if s["key"].startswith(("us-", "uk-")) else s["key"]
                for s in summary if s["sources"] and s["key"] != "global"})


def jurisdictions_text(n):
    """The one wording of the count on every page (Analysis A6 and its note, Methods, Coverage); validate_build checks
    that the published counts agree (B05)."""
    return f"{n} jurisdiction{'' if n == 1 else 's'} or groups"


# Limits of the monitoring methods, as published: generic on purpose (the extraction rules are private).
COVERAGE_LIMITS = (
    ("Payer and coverage decisions", "official payer rule documents, AI-relevant sections only; proposals are not "
                                     "decisions."),
    ("Device authorisations", "official authorisation databases; publication can lag the decision."),
    ("Feeds and pages", "only what a body publishes in its own feed or news page."),
    ("News search", "finds what news sites report; it is not a register of decisions."),
)


CORRECTIONS_FIELDS = ("date", "taxonomy", "page", "facet", "what", "why")


def load_corrections(path=None):
    """The corrections log (corrections.json at the repository root): {"entries": [...]}, oldest first."""
    p = Path(path) if path else Path(__file__).resolve().parent / "corrections.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"entries": []}


def write_corrections(built_iso="", health=None):
    """docs/corrections.html + docs/corrections.json: what changed, where and why (no source names)."""
    log = load_corrections()
    esc = html.escape
    by_tax = {}
    for e in log["entries"]:
        by_tax.setdefault(e["taxonomy"], []).append(e)
    _tax = list(reversed(list(by_tax.items())))
    secs = "".join(
        f'<details class="corrg"{" open" if k == 0 else ""}><summary><span class="sec">Taxonomy {esc(t)}</span>'
        f'<span class="corrn">{len(es)} entr{"y" if len(es) == 1 else "ies"}</span></summary>'
        f'<div class="covscroll" role="region" tabindex="0" '
        f'aria-label="Corrections, taxonomy {esc(t)}"><table class="cov"><thead><tr><th scope="col">Date</th>'
        '<th scope="col">Page</th><th scope="col">Facet</th><th scope="col">What changed</th><th scope="col">Why</th>'
        '</tr></thead><tbody>'
        + "".join(f'<tr><td>{esc(e["date"])}</td><td>{esc(e["page"])}</td><td>{esc(e["facet"])}</td>'
                  f'<td>{esc(e["what"])}</td><td>{esc(e["why"])}</td></tr>' for e in es)
        + '</tbody></table></div></details>' for k, (t, es) in enumerate(_tax))
    _shown = (datetime.strptime(built_iso, "%Y-%m-%dT%H:%M:%SZ").strftime("%d %b %Y %H:%M UTC")
              if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", built_iso or "") else "")
    page = f"""<!DOCTYPE html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
{build_identity_meta(built_iso or None)}
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; base-uri 'self'; form-action 'self'">
<title>{page_title("Corrections")}</title>
<meta name="description" content="{html.escape(W5_SHORT)}">
{social_meta(page_title("Corrections"), html.escape(W5_SHORT), LIVE_SITE + "corrections.html")}
<style>{CSS}
.covscroll{{overflow-x:auto;max-width:100%;margin:8px 0 22px}}
.covscroll:focus{{outline:2px solid var(--focus);outline-offset:2px}}
.cov{{border-collapse:collapse;width:100%;min-width:640px;font-size:12.5px;margin:0}}
.cov th,.cov td{{border-bottom:1px solid var(--line);padding:5px 6px;text-align:left;vertical-align:top}}
.cov thead th{{font-size:12.5px;color:var(--mute);font-weight:600;background:var(--bg-soft)}}
.covwrap{{max-width:1180px}}
.corrg{{margin:0 0 6px}} .corrg>summary{{cursor:pointer;display:flex;align-items:baseline;gap:10px}}
.corrg>summary .sec{{display:inline}} .corrn{{font-size:13px;color:var(--mute)}}
</style>
{FAVICON_LINKS}
</head><body><div class="wrap covwrap">
{masthead_html(None, _shown, built_iso)}
<main id="main"><h1 class="ptitle">Corrections</h1>
<div class="sub">{len(log["entries"])} entries · newest taxonomy first; earlier taxonomies are collapsed · <a href="corrections.json">JSON</a></div>
<div class="abt">Each change to how items are classified or counted, the page and facet it affects, and why. Counts are
from the build of the stated date. A taxonomy change reclassifies past items in the current build; history rows
keep the taxonomy they were built with.</div>
{secs}
</main>
{footer_html(built_iso, health)}
</div>
<script>{COMMON_JS + FRESHNESS_JS}</script>
</body></html>"""
    DOCS.mkdir(parents=True, exist_ok=True)
    (DOCS / "corrections.html").write_text(page, encoding="utf-8")
    (DOCS / "corrections.json").write_text(json.dumps(log, indent=1, ensure_ascii=False), encoding="utf-8")


LINK_CHECK = None   # the weekly outbound-link check's summary (private repo), read once per build


def link_check_line(summary):
    """Build details: 'Outbound links (weekly check, 14 Dec 2026): N checked, N broken.' Counts only; '' without a
    check."""
    if not summary or not summary.get("checked"):
        return ""
    d = str(summary.get("checked_at", ""))[:10]
    try:
        when = f"{int(d[8:10])} {datetime(int(d[:4]), int(d[5:7]), 1).strftime('%b')} {d[:4]}"
    except (ValueError, IndexError):
        when = d
    return f"Outbound links (weekly check, {when}): {int(summary['checked'])} checked, {int(summary.get('broken', 0))} broken."


def load_cluster_validation(path=None):
    """The scored grouping review (cluster_validation.json, written by tests/cluster_audit.py --score), or None."""
    p = Path(path) if path else Path(__file__).resolve().parent / "cluster_validation.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def cluster_validation_line(v):
    """Methods -> Validation: the two grouping error rates with Wilson 95% CIs and n, or 'pending review'."""
    if not v or not v.get("false_merge", {}).get("n") or not v.get("false_split", {}).get("n"):
        return "Grouping of reports into developments: pending review."
    m, f = v["false_merge"], v["false_split"]
    return (f"Grouping of reports into developments: false-merge rate {round(100 * m['k'] / m['n'])}% (95% CI "
            f"{m['lo']}\u2013{m['hi']}%; n = {m['n']} clusters); false-split rate {round(100 * f['k'] / f['n'])}% "
            f"(95% CI {f['lo']}\u2013{f['hi']}%; n = {f['n']} near-miss pairs).")


def write_coverage(cfg, health=None, history=None, built_iso="", built=""):
    """docs/coverage.html (public): the per-jurisdiction summary only. No per-source table and no source CSV
    (a stale docs/data/source-coverage.csv from an earlier build is removed)."""
    rows, summary = source_coverage(cfg, health, history, built_iso)
    esc = html.escape
    depth_cls = {"database": "d3", "official feed": "d2", "feed only": "d2", "news search only": "d1", "not monitored": "d0", "n/a": "na"}
    def _row(s):
        return (f'<tr><th scope="row">{esc(s["jurisdiction"])}</th>'
                + "".join(f'<td class="{depth_cls[s[c]]}">{esc(s[c])}</td>' for c, _ in COV_CATS)
                + f'<td>{s["sources"]}</td><td class="gap">{esc(s["not_monitored"])}</td></tr>')
    _ncol = len(COV_CATS) + 3
    srows = "".join(
        f'<tbody><tr class="covg"><th scope="colgroup" colspan="{_ncol}">{esc(glabel)}</th></tr>'
        + "".join(_row(s) for s in summary if coverage_group(s) == g) + '</tbody>'
        for g, glabel in COV_GROUPS if any(coverage_group(s) == g for s in summary))
    _row_total = sum(s["sources"] for s in summary)
    _multi = (f'<p class="abt" id="row-totals">{esc(COV_ROW_TOTAL_NOTE.format(total=_row_total, unique=len(rows)))}</p>'
              if _row_total > len(rows) else "")
    limits = "".join(f"<li><b>{esc(k)}:</b> {esc(v)}</li>" for k, v in COVERAGE_LIMITS)
    n_jur = coverage_jurisdiction_count(summary)
    page = f"""<!DOCTYPE html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
{build_identity_meta(built_iso or None)}
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; base-uri 'self'; form-action 'self'">
<title>{page_title("Coverage")}</title>
<meta name="description" content="{html.escape(W5_SHORT)}">
{social_meta(page_title("Coverage"), html.escape(W5_SHORT), LIVE_SITE + "coverage.html")}
<style>{CSS}
.covscroll{{overflow-x:auto;max-width:100%;margin:8px 0 22px}}
.covscroll:focus{{outline:2px solid var(--focus);outline-offset:2px}}
.cov{{border-collapse:collapse;width:100%;min-width:640px;font-size:12.5px;margin:0}}
.cov th,.cov td{{border-bottom:1px solid var(--line);padding:5px 6px;text-align:left;vertical-align:top}}
.cov thead th{{font-size:12.5px;color:var(--mute);font-weight:600;background:var(--bg-soft)}}
.cov .d3{{color:var(--ink);font-weight:600}} .cov .d2{{color:var(--ink-2)}} .cov .d1{{color:var(--mute)}} .cov .d0{{color:var(--faint)}}
.cov .na{{color:var(--faint);font-style:italic}}
.cov .gap{{color:var(--mute)}}
.cov tr.covg th{{background:var(--bg-soft);color:var(--ink-2);font-weight:600;padding-top:9px}}
.covwrap{{max-width:1180px}}
</style>
{FAVICON_LINKS}
</head><body><div class="wrap covwrap">
{masthead_html(None, built, built_iso)}
<main id="main"><h1 class="ptitle">Source coverage</h1>
<div class="sub">{len(rows)} sources · {jurisdictions_text(n_jur)} with at least one source</div>
<div class="abt">Depth varies by jurisdiction. <b>database</b>: the monitor queries an official API or database.
<b>official feed</b>: it reads the body's own feed or news listing. <b>feed only</b>: it reads a feed that is not
the body's own. <b>news search only</b>: it finds items through a
news search. <b>not monitored</b>: no source covers it, a real gap.
<b>n/a</b>: the body in that row makes no decision of that kind (for example, CMS does not authorise devices).
{SOURCE_LIST_LINE}</div>
<div class="sec">By jurisdiction and group</div>
{_multi}
<div class="covscroll" role="region" aria-label="Coverage by jurisdiction and group (scrolls sideways on narrow screens)" tabindex="0"><table class="cov"><thead><tr><th>Jurisdiction or group</th>{"".join(f"<th>{esc(l)}</th>" for _, l in COV_CATS)}<th>Sources</th><th>Notably not monitored</th></tr></thead>
{srows}</table></div>
<div class="sec">Limits</div>
<ul class="principles">{limits}</ul>
</main>
{footer_html(built_iso, health)}
</div>
<script>{COMMON_JS + FRESHNESS_JS}</script>
</body></html>"""
    DOCS.mkdir(parents=True, exist_ok=True)
    (DOCS / "coverage.html").write_text(page, encoding="utf-8")
    stale = DOCS / "data" / "source-coverage.csv"          # no longer published (2026-12-09)
    if stale.exists():
        stale.unlink()
    print(f"  coverage: docs/coverage.html ({len(rows)} sources, {jurisdictions_text(n_jur)}; summary only)")
    return rows, summary


def write_export(items, built_iso=None):
    """Machine-readable export of the current build — docs/data/feed-latest.{json,csv}.
    One row per published item, the same deterministic, rule-classified dataset the site
    renders, so analysts and reproducible research can consume it programmatically without
    scraping the HTML. Static and backend-free; the JSON is self-describing (build time +
    taxonomy version) so a downloaded file is traceable to the rules that produced it. This
    is the substrate a future API/enterprise export builds on. Called after render(), so
    each item already carries its score, jurisdiction and source-type."""
    from datetime import datetime, timezone
    import csv, io
    data_dir = DOCS / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    cols = ["id", "title", "url", "source", "publisher_url", "via_gnews", "feed", "source_type", "stage",
            "evidence_type", "evidence_strength", "evidence_maturity", "healthcare_relevance", "ai_modality",
            "decision_type", "payer_type", "region", "country", "date", "score", "topics", "subclass", "materiality",
            "source_ref", "cluster_id", "build_id", "generated_at",
            # 2026-12-17: provenance. 2026-12-23: resolved_url (always blank) and is_primary (now cluster_lead) removed
            "cluster_lead", "source_role", "link_status",
            # 2.76: the official instrument a provision belongs to (title, document id), else empty
            "parent_doc", "parent_doc_id", "study_design", "design_source", "design_tags", "heor_subtype",
            # 2.78: what kind of record the item is (appended last): journal-indexed article, preprint, trial
            # registry record, conference abstract or other (2.79: "journal-indexed article" was "peer-reviewed article")
            "record_status",
            # 2.81: what the relevance gate read (appended last)
            "relevance_basis"]
    _bid, _gen = build_identity(built_iso)

    def row_of(i):
        _et, _str = (i.get("etype"), i.get("strength"))
        if _et is None:
            _et, _str = classify_evidence(i)
        return {
            "id": i.get("id", ""),
            "title": i.get("title", ""),
            "url": i.get("url", ""),                                # the item's own link (gnews → redirect)
            "source": publisher_name(i),                            # the publisher, never the internal feed label
            "publisher_url": i.get("publisher_url", ""),            # publisher homepage (gnews items; else blank)
            "via_gnews": ("yes" if (i.get("gnews") or "news.google.com" in (i.get("url") or "")) else ""),
            "feed": "",                     # retired 2026-12-09 (the internal feed label is private); kept, empty
            "source_type": i.get("stype") or source_type(i),
            "stage": i.get("layer", ""),
            "evidence_type": _et,
            "evidence_strength": _str,
            "evidence_maturity": ("" if i.get("maturity") is None else i.get("maturity")),
            "healthcare_relevance": i.get("relevance") or healthcare_relevance(i),
            "ai_modality": i.get("modality", ai_modality(i)),
            "decision_type": i.get("decision_type") or access_facets(i)[0],
            "payer_type": i.get("payer_type") or access_facets(i)[1],
            "region": i.get("region") or GEO_NOT_SPECIFIED,     # 2026-12-17: explicit, never inferred
            "country": i.get("country") or GEO_NOT_SPECIFIED,
            "date": i.get("date", ""),           # "" = date unknown (never guessed)
            "score": i.get("score", 0),
            "topics": ";".join(i.get("topics", [])),
            # A-16: 'AI-vendor / horizon' for general-AI-vendor / newsletter items (listed, never market access)
            "subclass": AI_VENDOR_SUBCLASS if is_ai_vendor(i) else "",
            "materiality": i.get("materiality") or materiality(i),   # 2.63
            # 2026-12-17: the document identifier the item's own metadata carries (DOI, PMID, NCT, Federal Register
            # document number, official document id), else empty
            "source_ref": document_ref(i),
            "cluster_id": i.get("cluster_id") or ("ev-" + str(i.get("id", ""))),   # 2.72: the event it reports
            "build_id": _bid,                    # the build this row was published in (same on every page)
            "generated_at": _gen,
            "cluster_lead": "yes" if i.get("is_primary", True) else "no",   # the lead report of its development
            "source_role": source_role(i),
            "link_status": link_status(i),
            "parent_doc": i.get("parent_doc", ""),
            "parent_doc_id": i.get("parent_doc_id", ""),
            "study_design": _sd_of(i)[0] or "",
            "design_source": _sd_of(i)[2] if _sd_of(i)[0] not in (None, STUDY_DESIGN_NA) else "",
            "design_tags": ";".join(_sd_of(i)[1]),
            "heor_subtype": i["heor_subtype"] if "heor_subtype" in i else heor_subtype(i),
            "record_status": i.get("record_status") or record_status(i),
            "relevance_basis": i.get("relevance_basis") or relevance_basis(i),
        }

    rows = [row_of(i) for i in items]
    payload = {
        "build_id": _bid,
        "generated_at": _gen,
        "taxonomy_version": TAXONOMY_VERSION,
        "count": len(rows),
        "fields": cols,
        "notice": ("Deterministic, rule-classified aggregation of public sources. Every row "
                   "links to its source; verify there before acting. Empty date = "
                   "no usable date at source (never estimated). URL semantics: when via_gnews=yes, `url` "
                   "is an article-specific Google News REDIRECT (a discovery link, not the canonical "
                   "publisher URL); `publisher_url` is the outlet homepage (provenance only — never the article). "
                   "For non-gnews rows, `url` is the native article URL. `link_status`: direct or via Google "
                   "News. `cluster_lead` = yes for the lead report of a development. `source_role`: official, "
                   "journal, preprint, trial registry, industry press or other news/commentary. `source_ref`: the "
                   "document identifier in the item's metadata (DOI, PMID, NCT, FR document number, official "
                   "document id), else blank. Empty country or region: \"not specified\" (never inferred from "
                   "the publisher's location)."),
        "items": rows,
    }
    (data_dir / "feed-latest.json").write_text(
        json.dumps(payload, indent=1, ensure_ascii=False), encoding="utf-8")

    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols)
    w.writeheader()
    for r in rows:
        w.writerow({k: _csv_safe(v) for k, v in r.items()})   # formula-injection safe
    # utf-8-sig: Excel then opens accented source names / em-dashes correctly
    (data_dir / "feed-latest.csv").write_text(buf.getvalue(), encoding="utf-8-sig")
    print(f"  export: docs/data/feed-latest.json + .csv ({len(rows)} items)")


# XSLT so the RSS renders as a friendly page in a browser, while staying a valid feed for readers.
FEED_XSL = '''<?xml version="1.0" encoding="UTF-8"?>
<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">
<xsl:output method="html" encoding="UTF-8" indent="yes"/>
<xsl:template match="/rss/channel">
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title><xsl:value-of select="title"/> — RSS feed</title>
<style>
:root{color-scheme:light}
body{margin:0;background:#f6f5f2;color:#1a1a1a;font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
.wrap{max-width:720px;margin:0 auto;padding:40px 22px 60px}
.badge{display:inline-block;font-size:11px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:#9c2c2c;background:#f7ecec;border:1px solid #ecd9d9;border-radius:20px;padding:4px 12px;margin-bottom:14px}
h1{font-size:24px;margin:0 0 6px}
.desc{color:#555;margin:0 0 18px}
.note{font-size:13px;color:#5a5a5a;background:#fff;border:1px solid #e6e4df;border-radius:10px;padding:12px 15px;margin-bottom:26px}
.note a{color:#1f6feb;text-decoration:none}
.item{padding:14px 0;border-top:1px solid #e6e4df}
.item .t{display:block;font-size:16px;font-weight:600;color:#1a1a1a;text-decoration:none;line-height:1.4}
.item .t:hover{color:#1f6feb}
.item .m{font-size:12.5px;color:#8a8a8a;margin-top:4px}
.foot{margin-top:30px;font-size:12px;color:#a5a5a5}
</style></head><body><div class="wrap">
<div class="badge">RSS feed</div>
<h1><xsl:value-of select="title"/></h1>
<p class="desc"><xsl:value-of select="description"/></p>
<div class="note">This is a live RSS feed. To subscribe, copy this page's URL into a feed reader such as Feedly, Inoreader or Thunderbird. Or <a><xsl:attribute name="href"><xsl:value-of select="link"/></xsl:attribute>return to the monitor</a>.</div>
<xsl:for-each select="item">
<div class="item">
<a class="t"><xsl:attribute name="href"><xsl:value-of select="link"/></xsl:attribute><xsl:value-of select="title"/></a>
<div class="m"><xsl:value-of select="description"/></div>
</div>
</xsl:for-each>
<div class="foot">Updated <xsl:value-of select="lastBuildDate"/></div>
</div></body></html>
</xsl:template>
</xsl:stylesheet>
'''


# ---------------------------------------------------------- Over-time analytics (Phase 2)
# Deterministic, static inline-SVG charts from the accrued history. No JS, no CDN — same
# no-dependency, reproducible ethos as the rest of the engine. Descriptive only.
_STAGE_JLABEL = {"research": "Research", "clinical": "Clinical", "regulation": "Regulatory",
                 "heor": "HEOR & HTA", "access": "Market access", "industry": "Industry"}


def _svg_stacked(rows, normalize=False, height=180):
    """One bar per build, segmented by the six stages (colours from STAGE_COLOR).
    normalize=True renders a 100% mix. Pure function of `rows`; segments carry <title>
    tooltips (no script). Stage counts partition the build total, so the bars reconcile."""
    keys = LAYERS
    W, H = 720, height
    x0, x1, yt, yb = 44, 712, 12, height - 24
    n = len(rows)
    cw = (x1 - x0) / max(n, 1)
    bw = min(cw * 0.72, 34)
    totals = [sum(int(r.get("layers", {}).get(k, 0)) for k in keys) for r in rows]
    maxtot = max(totals) or 1
    parts = [f'<line x1="{x0}" y1="{yb}" x2="{x1}" y2="{yb}" style="stroke:var(--line-2)"/>']
    if not normalize:
        parts.append(f'<text x="{x0-6}" y="{yt+8}" text-anchor="end" font-size="10" style="fill:var(--mute)">{maxtot}</text>')
        parts.append(f'<text x="{x0-6}" y="{yb}" text-anchor="end" font-size="10" style="fill:var(--mute)">0</text>')
    for idx, r in enumerate(rows):
        tot = totals[idx]
        x = x0 + idx * cw + (cw - bw) / 2
        scale = (yb - yt) / (1.0 if normalize else maxtot)
        acc = 0.0
        for k in keys:
            v = int(r.get("layers", {}).get(k, 0))
            share = (v / tot) if (normalize and tot) else v
            h = share * scale
            if h > 0.4:
                parts.append(
                    f'<rect x="{x:.1f}" y="{yb-acc-h:.1f}" width="{bw:.1f}" height="{h:.1f}" '
                    f'style="fill:var(--st-{k})" rx="0.5"><title>{html.escape(str(r.get("date","")))} · '
                    f'{_STAGE_JLABEL[k]}: {v}</title></rect>')
            acc += h
    if rows:
        parts.append(f'<text x="{x0}" y="{H-6}" font-size="10" style="fill:var(--mute)">{html.escape(str(rows[0].get("date","")))}</text>')
        parts.append(f'<text x="{x1}" y="{H-6}" text-anchor="end" font-size="10" style="fill:var(--mute)">{html.escape(str(rows[-1].get("date","")))}</text>')
    return f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" style="max-width:720px;height:auto">{"".join(parts)}</svg>'


def overtime_html(history):
    """Free 'Over time' section for the Analysis tab — Market activity + Domain mix,
    from the accrued history. Guarded until enough daily builds exist; descriptive only."""
    hist = [h for h in (history or []) if isinstance(h.get("layers"), dict)]
    MIN_BUILDS = 4
    if len(hist) < MIN_BUILDS:
        return ('<h2 class="sec">Over time</h2>'
                f'<div class="dnote">Historical trends unlock as daily builds accumulate — '
                f'{len(hist)} on record so far. This view fills in automatically over the coming days.</div>')
    rows = hist[-30:]

    def _tot(r):
        return r.get("total") or sum(int(v) for v in r["layers"].values())

    latest = _tot(rows[-1])
    wk_txt = ""
    if len(hist) >= 8:
        pv = _tot(hist[-8])
        if pv:
            d = (latest - pv) / pv * 100
            wk_txt = f' · {"+" if d >= 0 else ""}{d:.0f}% vs ~7 builds ago'

    def _comm(r):
        t = _tot(r)
        return ((r["layers"].get("regulation", 0) + r["layers"].get("access", 0)) / t * 100) if t else 0
    cs_now = _comm(rows[-1])

    def _formal(r):          # share of items reporting a formal decision (materiality); None before it was logged
        m, t = r.get("materiality"), _tot(r)
        return (sum(m.get(k, 0) for k in FORMAL_DECISIONS) / t * 100) if (isinstance(m, dict) and t) else None
    fd_now = _formal(rows[-1])
    # compare to ~7 builds ago (not the window start, which can be an incomplete early row)
    if len(hist) >= 8:
        cs_ref, cs_ref_txt = _comm(hist[-8]), "~7 builds ago"
    else:
        cs_ref, cs_ref_txt = _comm(rows[0]), "at the start of this window"

    lgd = "".join(
        f'<span><i style="background:var(--st-{k})"></i>{_STAGE_JLABEL[k]}</span>' for k in LAYERS)
    _note = (f'How the picture is changing across the last {len(rows)} daily builds. '
             'Descriptive trends only — this view gets richer as history accumulates.')
    return (
        '<h2 class="sec">Over time</h2>'
        + figure_html("Daily evidence volume", f'<div class="ott"><b>{latest}</b> items in the latest build{wk_txt}</div>'
                      f'{_svg_stacked(rows, normalize=False)}<div class="lgd">{lgd}</div>',
                      note=_note, sub="items per build, by stage")
        + figure_html("Domain mix", '<div class="ott">'
                      + (f'Formal decisions: <b>{fd_now:.0f}%</b> of items · decision-related activity: '
                         if fd_now is not None else 'Decision-related activity: ')
                      + f'<b>{cs_now:.0f}%</b> of the latest build vs {cs_ref:.0f}% {cs_ref_txt}</div>'
                      f'{_svg_stacked(rows, normalize=True)}<div class="lgd">{lgd}</div>',
                      note=_note, sub="share of items by stage over time")
    )


PRECISION_REPORT_URL = "https://github.com/asarmah123/ai-health-evidence-monitor/blob/main/precision_report.md"


def fresh_accuracy_line(templates=None, rolling=None):
    """2026-12-10: the Methodology accuracy line, from the same data as precision_report.md (run_precision's
    pooled human-reviewed fresh samples, Wilson 95% range, latest review date). "" when there is no sample."""
    import glob
    try:
        import run_precision as rp
    except ImportError:
        return ""
    here = Path(__file__).resolve().parent
    if templates is None:
        templates = glob.glob(str(here / "review_template*.json"))
    if rolling is None:
        rolling = rp._load(str(here / "classification_gold_rolling.json")) or []
    rows, per = rp.human_verdicts(templates, rolling)
    n, k = len(rows), sum(1 for _u, v in rows if v == "ok")
    dates = sorted(d for s in per.values() for d in s["reviewed"])
    if not n or not dates:
        return ""
    lo, hi = rp.wilson(k, n)
    return (f"Classification accuracy is checked against human-reviewed samples; latest: {100*k/n:.0f}% "
            f"({100*lo:.0f}–{100*hi:.0f}%), sample of {dates[-1]}.")


# 2026-12-21: the published classification audit (counts only; the review records stay private). 80 published
# developments (lead items) from the 7 live builds of 19-20 December 2026, de-duplicated (173), labelled as the taxonomy
# 2.82 rules give them: every formal decision, at least 8 per domain where available, the rest by domain and source type,
# fixed random seed. Three questions per item (in scope: AI in health; domain; item type); "unsure" is left out of n.
ACCURACY_AUDIT = {"date": "2026-12-21", "taxonomy": "2.82", "reviewers": 1, "sampled": 80, "frame": 173, "builds": 7,
                  "all_three": (72, 79),
                  "questions": (("In scope (AI in health)", 74, 79), ("Domain", 75, 80), ("Item type", 78, 80)),
                  "decisions": (5, 5, "all coverage or payment changes")}


def _wilson_pct(k, n, z=1.96):
    """(pct, lo, hi) as whole percentages, halves up: the share and its 95% Wilson score interval."""
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / den
    r = lambda x: int(100 * x + 0.5)
    return (200 * k + n) // (2 * n), r(max(0.0, centre - half)), r(min(1.0, centre + half))


def audit_accuracy_stats(a=None):
    """{pct, lo, hi, n, k, date, taxonomy, measure} of the published audit, or None without one."""
    a = ACCURACY_AUDIT if a is None else a
    if not a:
        return None
    k, n = a["all_three"]
    pct, lo, hi = _wilson_pct(k, n)
    return {"pct": pct, "lo": lo, "hi": hi, "n": n, "k": k, "date": a["date"], "taxonomy": a["taxonomy"],
            "measure": "all three of scope, domain and item type correct"}


def _short_date(iso):
    """'2026-12-21' -> '21 Dec 2026'."""
    import calendar
    return f"{int(iso[8:10])} {calendar.month_abbr[int(iso[5:7])]} {iso[:4]}"


def accuracy_sentence(st=None):
    """The accuracy figure as the footer and Methods -> Validation quote it (2026-12-21), or None."""
    st = fresh_accuracy_stats() if st is None else st
    if not st:
        return None
    if st.get("measure"):
        n_rev = ACCURACY_AUDIT.get("reviewers", 1)
        return (f"Classification accuracy {st['pct']}% (95% CI {st['lo']}\u2013{st['hi']}%; n = {st['n']}; "
                f"{st['measure']}; measured on taxonomy {st['taxonomy']}, sampled {_short_date(st['date'])}; "
                + ("one reviewer" if n_rev == 1 else f"{n_rev} reviewers") + ")")
    return "Classification accuracy " + accuracy_ci_text(st)


def accuracy_question_lines(a=None):
    """Methods -> Validation: the audit per question, each with its interval and n."""
    a = ACCURACY_AUDIT if a is None else a
    out = []
    for q, k, n in (a or {}).get("questions", ()):
        pct, lo, hi = _wilson_pct(k, n)
        out.append(f"{q}: {pct}% (95% CI {lo}\u2013{hi}%; n = {n})")
    return out


def decision_labels_line(a=None):
    """Methods -> Validation: how many formal decisions in the audit carried the right item type; a count, never a
    percentage (a percentage needs a larger sample)."""
    a = ACCURACY_AUDIT if a is None else a
    if not a or not a.get("decisions"):
        return ""
    k, n, what = a["decisions"]
    return f"{k} of {n} formal decisions correctly labelled ({what})"


def fresh_accuracy_stats(templates=None, rolling=None):
    """{pct, lo, hi, n, date} of the fresh-sample classification accuracy (as fresh_accuracy_line), or None.
    2026-12-21: with no templates named, the published audit (ACCURACY_AUDIT) is the figure."""
    if templates is None and rolling is None and ACCURACY_AUDIT:
        return audit_accuracy_stats()
    import glob
    try:
        import run_precision as rp
    except ImportError:
        return None
    here = Path(__file__).resolve().parent
    if templates is None:
        templates = glob.glob(str(here / "review_template*.json"))
    if rolling is None:
        rolling = rp._load(str(here / "classification_gold_rolling.json")) or []
    rows, per = rp.human_verdicts(templates, rolling)
    n, k = len(rows), sum(1 for _u, v in rows if v == "ok")
    dates = sorted(d for s in per.values() for d in s["reviewed"])
    if not n or not dates:
        return None
    lo, hi = rp.wilson(k, n)
    return {"pct": round(100 * k / n), "lo": round(100 * lo), "hi": round(100 * hi), "n": n, "date": dates[-1],
            "taxonomy": measured_taxonomy(per, rolling)}


def measured_taxonomy(per, rolling=()):
    """2.77: the taxonomy the reviewed sample was classified under: the contributing review templates'
    taxonomy_version, and that of promoted rolling-gold rows with a verdict; None when not recorded. Mixed versions
    report the latest."""
    vs = set()
    for src in per:
        if src == "rolling gold (promoted)":
            vs.update(r.get("taxonomy_version") for r in rolling if (r.get("verdict") or "").strip())
            continue
        try:
            vs.add(json.loads(Path(src).read_text(encoding="utf-8")).get("taxonomy_version"))
        except (OSError, ValueError):
            vs.add(None)
    vs.discard(None)
    return max(vs, key=lambda v: tuple(int(x) for x in v.split("."))) if vs else None


def accuracy_taxonomy_note(st=None):
    """'measured on taxonomy 2.59; re-measurement pending' (or without the pending clause when current)."""
    st = fresh_accuracy_stats() if st is None else st
    if not st or not st.get("taxonomy"):
        return "taxonomy not recorded"
    return (f"measured on taxonomy {st['taxonomy']}"
            + ("" if st["taxonomy"] == TAXONOMY_VERSION
               else f" (current {TAXONOMY_VERSION}; later changes in Corrections)"))


def accuracy_plain_line(st=None):
    """Methods -> Validation, in plain terms: what the accuracy figure measures and what it does not (2026-12-17)."""
    st = fresh_accuracy_stats() if st is None else st
    if not st:
        return ("Classification accuracy: not yet measured in a human-reviewed sample. Nor is how completely "
                "decisions are detected.")
    if st.get("measure"):
        return f"{accuracy_sentence(st)}. {_cap1(accuracy_taxonomy_note(st))}. This does not measure how completely decisions are detected."
    tax = st.get("taxonomy")
    # the interval and the measured-on taxonomy travel with the percentage wherever it is quoted (validator T01)
    out = (f"Classification accuracy {st['pct']}% (95% CI {st['lo']}\u2013{st['hi']}%"
           + (f"; measured on taxonomy {tax}" if tax else "") + f") in a human-reviewed sample of {st['n']} items")
    if tax and tax != TAXONOMY_VERSION:
        out += f"; the current taxonomy ({TAXONOMY_VERSION}) has not yet been re-measured"
    return out + ". This does not measure how completely decisions are detected."


def month_year(iso):
    """'2026-09-14' -> 'September 2026'."""
    import calendar
    try:
        return f"{calendar.month_name[int(iso[5:7])]} {int(iso[:4])}"
    except (ValueError, IndexError):
        return iso


def accuracy_ci_text(st=None):
    """'72% (95% CI 52–86%; n = 25; September 2026)': the classification accuracy as it is quoted on every page, or
    None without a reviewed sample."""
    st = fresh_accuracy_stats() if st is None else st
    if not st:
        return None
    if st.get("measure"):
        return accuracy_sentence(st)[len("Classification accuracy "):]
    return (f"{st['pct']}% (95% CI {st['lo']}\u2013{st['hi']}%; n = {st['n']}; {month_year(st['date'])}; "
            f"{accuracy_taxonomy_note(st)})")


def materiality_ci_text():
    """Decision-identification accuracy as quoted on every page (with its interval), or None until measured."""
    import re as _re
    m = _re.search(r"latest: (\d+%) \((\d+)\u2013(\d+)%\), sample of (\S+?)\.$", fresh_materiality_line() or "")
    return f"{m.group(1)} (95% CI {m.group(2)}\u2013{m.group(3)}%; {month_year(m.group(4))})" if m else None


METHODS_OVERVIEW = (
    "The monitor collects public items about AI in health from regulators, HTA bodies, payers, trial registries, "
    "journals and industry press.",
    "Published rules sort each item by domain, by what it reports and by priority; no language model is involved.",
    "It finds and organises evidence; it does not appraise evidence quality or say why something happened.")


def methods_summary_lines():
    """The four lines of the Methods summary box."""
    acc, mat = accuracy_ci_text(), materiality_ci_text()
    return [f"Classification accuracy: {acc}." if acc else "Classification accuracy: not yet measured.",
            f"Decision-identification accuracy: {mat}." if mat else "Decision-identification accuracy: not yet measured.",
            "Classification: rule-based; no language model.",
            "Evidence appraisal: not performed."]


def accuracy_facts(templates=None, rolling=None):
    """Facts about the accuracy figure, from the review records only: {n, k, lo, hi, date, of_total, stratified}.
    of_total / stratified come from the review templates that contributed verdicts (None when unknown)."""
    import glob
    try:
        import run_precision as rp
    except ImportError:
        return None
    here = Path(__file__).resolve().parent
    if templates is None:
        templates = glob.glob(str(here / "review_template*.json"))
    if rolling is None:
        rolling = rp._load(str(here / "classification_gold_rolling.json")) or []
    rows, per = rp.human_verdicts(templates, rolling)
    n, k = len(rows), sum(1 for _u, v in rows if v == "ok")
    dates = sorted(d for x in per.values() for d in x["reviewed"])
    if not n or not dates:
        return None
    lo, hi = rp.wilson(k, n)
    of_total, strata = 0, []
    for src in per:
        try:
            t = json.loads(Path(src).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        of_total += int(t.get("of_total") or 0)
        strata += [str(r.get("why_sampled", "")) for r in t.get("items", []) if r.get("verdict")]
    return {"n": n, "k": k, "lo": round(100 * lo), "hi": round(100 * hi), "date": dates[-1],
            "of_total": of_total or None,
            "stratified": bool(strata) and all(x.startswith(("stratum", "boundary")) for x in strata),
            "boundary": sum(1 for x in strata if x.startswith("boundary"))}


def accuracy_facts_html(f=None):
    """Validation -> "About the accuracy figure": only what the review records show."""
    if f is None and ACCURACY_AUDIT:
        return audit_facts_html()
    f = accuracy_facts() if f is None else f
    if not f:
        return '<p class="abt">Not yet measured: no human-reviewed sample.</p>'
    when = f"{int(f['date'][8:10])} {month_year(f['date'])}"
    sample = (f"{f['n']} items" + (f" of the {f['of_total']} in the build" if f["of_total"] else "")
              + (", drawn by stratum (domain \u00d7 source type)" if f["stratified"] else "")
              + (f", plus {f['boundary']} boundary case" + ("s" if f["boundary"] != 1 else "") if f["boundary"] else "")
              + f"; reviewed {when}.")
    rows = (("What was classified", "Each sampled item\u2019s classification as a whole: domain, source type, region, "
                                    "evidence type and evidence strength, and decision and payer type where they apply. "
                                    "An item counts as correct only if every label was marked correct."),
            ("Sample", sample),
            ("Reviewer", "One human review per item; there is no second review, so inter-rater agreement is not "
                         "measured."),
            ("Measure", f"Overall classification accuracy: {f['k']} of {f['n']} items correct. Per-domain figures are "
                        "not reported at this sample size."),
            ("Interval", f"95% Wilson score interval: {f['lo']}\u2013{f['hi']}%."),
            ("Taxonomy", _cap1(accuracy_taxonomy_note()) + "."))
    return ('<dl class="facts">' + "".join(f"<dt>{html.escape(a)}</dt><dd>{html.escape(b)}</dd>" for a, b in rows)
            + '</dl><p class="abt"><b>A small sample: treat the figure as indicative, not precise.</b></p>')


def audit_facts_html(a=None):
    """Validation -> "About the accuracy figure" for the published audit (2026-12-21)."""
    a = ACCURACY_AUDIT if a is None else a
    st = audit_accuracy_stats(a)
    k, n = a["all_three"]
    unsure = a["sampled"] - n
    rows = (("What was classified", "Three questions per item: is it in scope (AI in health), is its domain correct, "
                                    "is its item type correct. An item counts as correct only if all three were "
                                    "marked correct."),
            ("Sample", f"{a['sampled']} published developments (lead items) from the {a['builds']} live builds of "
                       f"19\u201320 December 2026, de-duplicated ({a['frame']} in all), labelled as the taxonomy "
                       f"{a['taxonomy']} rules give them: every formal decision, at least 8 per domain where available, "
                       "the rest by domain and source type, with a fixed random seed. "
                       + (f"{unsure} item marked unsure is" if unsure == 1 else f"{unsure} items marked unsure are")
                       + f" left out (n = {n}); reviewed {_short_date(a['date'])}."),
            ("Reviewer", "One reviewer; there is no second review, so inter-rater agreement is not measured."
             if a.get("reviewers", 1) == 1 else f"{a['reviewers']} reviewers."),
            ("Measure", f"{k} of {n} items correct on all three."),
            ("Per question", "; ".join(accuracy_question_lines(a)) + ". \u201cUnsure\u201d answers are left out of n."),
            ("Decision labels", decision_labels_line(a) + "."),
            ("Interval", f"95% Wilson score interval: {st['lo']}\u2013{st['hi']}%."),
            ("Taxonomy", _cap1(accuracy_taxonomy_note(st)) + "."))
    return ('<dl class="facts">' + "".join(f"<dt>{html.escape(x)}</dt><dd>{html.escape(y)}</dd>" for x, y in rows)
            + '</dl><p class="abt"><b>A small sample: treat the figure as indicative, not precise.</b></p>')


def fresh_accuracy(templates=None, rolling=None):
    """(percent, sample date) of the fresh-sample classification accuracy, or None (as fresh_accuracy_line)."""
    import re as _re
    m = _re.search(r"latest: (\d+%) \([^)]*\), sample of (\S+?)\.$", fresh_accuracy_line(templates, rolling) or "")
    return (m.group(1), m.group(2)) if m else None


# 2026-12-17: what withholds a build (the checks behind "Publication checks: passed"), and what does not. Each clause is a
# guard in this file or in the daily workflow: the regression tests (workflow), qa_gate, the FAIL_ON_DEGRADE source
# guards, the output guard. The validator (validate_build.py) runs on every build and alerts; it does not withhold.
PUBLICATION_CHECKS_HTML = (
    "<b>Publication checks.</b> A build is withheld, and the previous published build stays live, when any of these "
    "fails: the regression tests of the classification and ranking rules; the item checks (no valid item, or more than "
    "25% of items without a title, a source, a domain or a link); source health (more than 20% of daily sources "
    "returning nothing, or more than 30% of all sources failing retrieval); or the output checks (the pages and the "
    "RSS feed must be complete and well-formed). A published build therefore reads \u201cPublication checks: "
    "passed\u201d. The validator (counts, links, featured slots and page consistency) runs on every build and its "
    "result is published in validation.json; a validator error alerts the maintainer and does not withhold the build. "
    "<b>Failed sources.</b> A source that fails retrieval does not withhold the build unless more than 30% of sources "
    "fail: the build is published with \u201cSource retrieval: partial (N of M failed)\u201d, and the domains the "
    "failed sources feed are listed under Build health.")


RETRY_NOTE = ("Sources that refuse a request are retried up to twice with a delay; the monitor identifies itself and does "
              "not disguise automated access.")


def footer_reliability(health=None):
    """The footer's Reliability line (every page): accuracy with its interval, decision identification, coverage and
    the build status."""
    st = fresh_accuracy_stats()
    parts = [accuracy_sentence(st) if st and st.get("measure") else
             f"classification accuracy {st['pct']}% (95% CI {st['lo']}\u2013{st['hi']}%; n = {st['n']}; "
             f"{accuracy_taxonomy_note(st)})" if st
             else "classification accuracy: not yet measured",
             f"decision identification: {materiality_ci_text() or 'not yet measured'}", "coverage: exploratory"]
    if health:
        parts.append(last_update_status(health))
    return parts


# 2026-12-21: footer separators may break after the dot, so the page links wrap on a narrow phone
FOOT_DOT = '<span class="fdot">&#160;\u00b7 </span>'


# 2026-12-22: what a formal decision is, set against FDA's list ('How this report is made' and Methods -> Limitations)
FORMAL_VS_FDA_LIST = ("Formal decisions are those the monitor identified in its sources as they appeared. FDA\u2019s list "
                      "is FDA\u2019s own later record, so it can show more decisions than the monitor\u2019s sources "
                      "reported at the time.")
# 2026-12-21: the private source list, in Methods' wording (Coverage, Methods, FAQ, README, SOURCES.md)
SOURCE_LIST_LINE = "Representative examples are shown; the full source list and query strings are kept private."
# 2026-12-21: the licence in every page's footer, the reports included
FOOTER_LICENCE_HTML = ('Code: <a href="https://github.com/asarmah123/ai-health-evidence-monitor/blob/main/LICENSE" '
                       'rel="noopener">MIT</a> \u00b7 Data: <a href="https://github.com/asarmah123/ai-health-evidence-'
                       'monitor/blob/main/LICENSE-DATA" rel="noopener">CC BY 4.0</a>')


def footer_html(built_iso="", health=None, extra_top="", extra_bottom=""):
    """The site footer every page but the reports shares (Briefing, Analysis, Evidence, Methods, About, Coverage,
    Corrections): caveat, Reliability (accuracy with taxonomy, n and CI; decision identification; build status), cite-as
    with the current taxonomy, page links and the data links."""
    bd = (_pdate(built_iso[:10]) if built_iso else None) or datetime.now(timezone.utc).date()
    cite_as = CITE_AS.format(date=bd.isoformat(), version=TAXONOMY_VERSION)
    rel = ("Reliability: " + html.escape(" \u00b7 ".join(footer_reliability(health)))
           + ' \u00b7 <a href="methods.html#validation">Methods \u2192 Validation</a>')
    nav = FOOT_DOT.join(f'<a href="{fn}">{lbl}</a>' for _t, fn, lbl in site_tabs())
    links = FOOT_DOT.join(['<a href="coverage.html">Coverage</a>', '<a href="corrections.html">Corrections</a>',
                           '<a href="feed.xml">RSS</a>', '<a href="data/feed-latest.csv" download>CSV</a>',
                           '<a href="data/feed-latest.json" download>JSON</a>',
                           '<a href="https://github.com/asarmah123/ai-health-evidence-monitor" rel="noopener">GitHub</a>',
                           FOOTER_LICENCE_HTML, "No tracking"])
    return f"""<footer class="pagefoot">
{extra_top}  <p class="fcav">{html.escape(CAVEAT_LINE)} <a href="methods.html#limitations">Disclaimer</a></p>
  <p class="frel">{rel}</p>
  <p class="cite" id="cite">{html.escape(cite_as)}</p>
  <nav class="footnav" aria-label="Pages">{nav}</nav>
  <p>{links}</p>
{extra_bottom}</footer>"""


def reliability_lines():
    """The Briefing's three Reliability lines (label, value), each linked to Methods."""
    return [("Classification accuracy", accuracy_ci_text() or "not yet measured"),
            ("Decision identification", materiality_ci_text() or "not yet measured"),
            ("Source coverage", "exploratory")]


def audit_line(path=None):
    """2026-12-14: the full-build audit sentence for the Methodology page, from PROMOTED audit measures only
    (promote_reviews.py --audit writes audit_metrics.json). "" until a filled register has been promoted."""
    here = Path(__file__).resolve().parent
    p = Path(path) if path else here / "audit_metrics.json"
    try:
        metrics = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    try:
        import audit_register as ar
    except ImportError:
        return ""
    return ar.methodology_line(metrics)


def fresh_materiality_line(templates=None):
    """Decision identification (materiality): agreement on reviewed sample rows that carry a materiality verdict
    (materiality_verdict: ok | wrong | ambiguous; machine first-pass rows excluded). 'Not yet measured' until some do."""
    import glob
    try:
        import run_precision as rp
    except ImportError:
        rp = None
    here = Path(__file__).resolve().parent
    if templates is None:
        templates = glob.glob(str(here / "review_template*.json"))
    rows = []
    for t in templates:
        try:
            d = json.loads(Path(t).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for r in (d.get("items", []) if isinstance(d, dict) else d if isinstance(d, list) else []):
            if not isinstance(r, dict) or not r.get("reviewed_on"):
                continue
            if rp and rp.is_machine_reviewer(r.get("reviewer", "")):
                continue
            v = str(r.get("materiality_verdict", "")).strip().lower()
            if v in ("ok", "wrong"):
                rows.append((v, r["reviewed_on"]))
    if not rows or rp is None:
        return "Not yet measured: reviewed samples do not yet carry a materiality verdict."
    n, k = len(rows), sum(1 for v, _d in rows if v == "ok")
    lo, hi = rp.wilson(k, n)
    return (f"Checked against human-reviewed samples; latest: {100*k/n:.0f}% ({100*lo:.0f}–{100*hi:.0f}%), "
            f"sample of {max(d for _v, d in rows)}.")


# the published pages, in tab order: (view key, file, tab label)
SITE_PAGES = (("overview", "index.html", "Briefing"), ("analysis", "analysis.html", "Analysis"),
              ("feed", "evidence.html", "Evidence"), ("sources", "methods.html", "Methods"),
              ("about", "about.html", "About"))


# Monthly reports (reports.py): on since 2026-12-21 (August-November 2026 retrospective reports). Off, a build writes
# nothing under docs/reports/ and no page links to them. On needs docs/reports/ in the workflow's publish list; a test
# keeps the two in step.
REPORTS_ENABLED = True
REPORTS_DATA = ROOT / "reports"


def site_tabs(with_reports=None):
    """The page tabs in order; Reports sits between Evidence and Methods when the reports are on."""
    on = REPORTS_ENABLED if with_reports is None else with_reports
    return tuple(t for p in SITE_PAGES for t in
                 ((("reports", "reports/index.html", "Reports"), p) if on and p[0] == "sources" else (p,)))


SITE_NAME = "AI in Health Evidence Monitor"
# 2026-12-22: the home page title, og:title, twitter:title and every page's og:image:alt
HOME_TITLE = "AI in Health \u00b7 Evidence Monitor"
LIVE_SITE = "https://asarmah123.github.io/ai-health-evidence-monitor/"
# 2026-12-19: a simple burgundy mark, self-contained (docs/favicon.svg, docs/favicon.ico; no external asset)
FAVICON_LINKS = ('<link rel="icon" href="favicon.ico" sizes="32x32">\n'
                 '<link rel="icon" href="favicon.svg" type="image/svg+xml">')
BETA_BADGE = '<span class="vh"> </span><span class="beta">Beta</span>'


def page_title(label):
    """The title format every page shares: 'Label — AI in Health Evidence Monitor'."""
    return f"{label} \u2014 {SITE_NAME}"


def social_meta(title, desc, url):
    """The link-preview tags of a page (og: and twitter:). title and desc: already escaped; url: the page's live address."""
    img = LIVE_SITE + "preview-v2.png"
    return "\n".join((
        '<meta property="og:type" content="website">', f'<meta property="og:title" content="{title}">',
        f'<meta name="twitter:title" content="{title}">', f'<meta property="og:description" content="{desc}">',
        f'<meta name="twitter:description" content="{desc}">', f'<meta property="og:url" content="{url}">',
        f'<meta property="og:image" content="{img}">', '<meta property="og:image:width" content="1200">',
        '<meta property="og:image:height" content="630">', f'<meta property="og:image:alt" content="{HOME_TITLE}">',
        f'<meta name="twitter:image" content="{img}">', '<meta name="twitter:card" content="summary_large_image">'))


def masthead_html(cur, built="", built_iso="", header_counts="", n_dev=None, tabs=None, home="index.html", fresh=None):
    """The shared header: skip link, wordmark with the Beta badge, the build time (and counts where the page has
    them) and the page tabs. cur: the current page's view key (None on Coverage and Corrections). tabs, home, fresh:
    the report pages' own links and time."""
    tabs = "\n".join(
        f'  <a class="tab{" on" if tab == cur else ""}" href="{fn}" data-tab="{tab}"'
        + (' aria-current="page"' if tab == cur else "") + f'>{lbl}'
        + (f' <span class="tabcount">({n_dev})</span>' if tab == "feed" and n_dev is not None else "")
        + '</a>'
        for tab, fn, lbl in (tabs or site_tabs()))
    fresh = fresh if fresh is not None else (f'<div class="sub fresh" id="fresh" data-built="{html.escape(built_iso or "")}" '
             f'data-shown="{html.escape(built or "")}"><b>Updated {html.escape(built or "")}</b> <span id="fresh-ago">'
             f'</span>{" · " + header_counts if header_counts else ""}</div>') if built else ""
    return f"""<a class="skip" href="#main">Skip to content</a>
<header class="mh">
<div class="mh-top">
<p class="mh-word"><a href="{home}">AI in Health<span class="vh"> </span><span class="mh-dot">\u00b7</span><span class="vh"> </span>Evidence Monitor</a>{BETA_BADGE}</p>
{fresh}
</div>
<div class="mh-rule"></div>
<nav class="tabs" aria-label="Sections">
{tabs}
</nav>
</header>"""


def write_reports(built_iso=None):
    """The Reports tab, only when it is switched on; off, nothing is imported, read or written. Returns the files.
    2.84: the page header shows the build time (built_iso), as every other page does."""
    if not REPORTS_ENABLED:
        return []
    import reports
    data = reports.load(REPORTS_DATA)
    when = (built_iso or "")[:16] or (reports.latest_published(data) if data["months"] else "")
    return reports.write(sys.modules[__name__], data, DOCS, when)


def sitemap_xml(report_files=()):
    """docs/sitemap.xml: every published page (the tabs, Coverage, Corrections and the report pages); no downloads."""
    from xml.sax.saxutils import escape
    pages = [f for _k, f, _l in SITE_PAGES] + ["coverage.html", "corrections.html"]
    pages += sorted(f for f in report_files if f.startswith("reports/") and f.endswith(".html"))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "".join(f"<url><loc>{escape(LIVE_SITE + f)}</loc></url>\n" for f in pages) + "</urlset>\n")


def write_sitemap(report_files=()):
    (DOCS / "sitemap.xml").write_text(sitemap_xml(report_files), encoding="utf-8")


def read_rendered_pages(docs=None):
    """The five pages joined in tab order (what the validator's render checks read), or None when index.html is
    missing. A page that is missing is skipped (the validator reports it)."""
    d = Path(docs) if docs else DOCS
    if not (d / "index.html").exists():
        return None
    return "\n".join((d / fn).read_text(encoding="utf-8") for _t, fn, _l in SITE_PAGES if (d / fn).exists())


def render(items, hubs, dead, built, overview="", cov_html="", trend_html="", health=None, o=None, history=None, show_coverage=True, analysis_extra="", n_jurisdictions=None, built_iso=None):
    order = {t: n for n, t in enumerate(TIERS)}
    # dated items first (newest first); undated ("") sort naturally to the bottom
    items.sort(key=lambda i: i["date"], reverse=True)
    items.sort(key=lambda i: order.get(i["tier"], 9))

    counts = {k: sum(1 for i in items if i["layer"] == k) for k in LAYERS}
    _comp, _restart = comparable_history(history)
    prior_h = [] if _restart else _comp[:-1]                                  # builds under the same counting rules only
    _tl_now = ((history or [{}])[-1].get("trend") or {}).get("layers") or counts   # K3: without backfill

    def cat_delta(k):
        base = [trend_counts(h, "layers")[k] for h in prior_h[-7:]
                if isinstance(h.get("layers"), dict) and k in trend_counts(h, "layers")]
        if len(base) < 2:
            return ""
        d = _tl_now.get(k, counts.get(k, 0)) - sum(base) / len(base)
        if abs(d) < 1.5:
            return ""
        a, c = ("\u25B2", "up") if d > 0 else ("\u25BC", "down")
        return f'<span class="pd {c}">{a}{abs(d):.0f}</span>'

    tier_btns = "".join(
        f'<button class="f{" on" if t == "all" else ""}" data-tier="{t}">{l}</button>'
        for t, l in [("all", "All"), ("daily", "Daily"), ("weekly", "Weekly"), ("monthly", "Monthly")])

    directory_html = ""
    for gname, keys in LAYER_GROUPS:
        cards = ""
        for k in keys:
            title, desc = LAYER_NAV[k]
            cards += (f'<div class="cat" role="button" tabindex="0" data-layer="{k}" data-label="{html.escape(title)}" '
                      f'data-desc="{html.escape(desc)}" style="border-left:4px solid {STAGE_COLOR.get(k, chr(35)+"ccc")}">'
                      f'<div class="cat-t">{html.escape(title)}<span class="cat-n">{counts.get(k,0)}</span>{cat_delta(k)}</div>'
                      f'<div class="cat-d">{html.escape(desc)}</div></div>')
        directory_html += (f'<div class="catgrp"><div class="grp-h">{html.escape(gname)}</div>'
                           f'<div class="catgrid">{cards}</div></div>')

    # (reference-hub panels removed from Methodology — the placeholder section was retired)
    first_build_note = ('<div class="firstrun">First build: historical comparisons will appear after future runs.</div>'
                        if (not history or len(history) < 2) else '')
    topic_library = topic_library_html(items)
    # (show_coverage / cov_html are kept for the call signature; the coverage page is docs/coverage.html)

    # 2026-12-08: the reach claim is computed from the coverage page's own jurisdiction count (no "25+ markets")
    reach = ("regulators, HTA and payer bodies across "
             + (jurisdictions_text(n_jurisdictions) if n_jurisdictions else "several jurisdictions or groups")
             + "; depth varies by jurisdiction")
    meta_desc = W5_SHORT                                 # meta + og description (canonical W5)

    if not built_iso:                                    # derive the ISO build time from the display string
        try:
            built_iso = datetime.strptime(built, "%d %b %Y %H:%M UTC").strftime("%Y-%m-%dT%H:%M:00Z")
        except (ValueError, TypeError):
            built_iso = ""

    # fresh, stateless build-status object baked into the page each run
    undated = sum(1 for i in items if not i.get("date"))
    # 2026-12-08: daily sources against daily sources. Weekly/monthly feeds and searches are quiet by design, so
    # the old "contributing / all expected" ratio read as failure on a normal day.
    sh = (health or {}).get("source_health")
    if not sh:
        _n = len({i["source"] for i in items})
        sh = {"daily_updated": _n, "daily_expected": _n, "weekly_monthly_search": 0, "weekly_monthly_search_updated": 0,
              "failed": len((health or {}).get("failed", {failed_source_name(d) for d in dead})),
              "fallback": len((health or {}).get("fallback", []))}
    status_short = (f"{build_status_line(health)} · " if health else "") + f"{sh['daily_updated']} of {sh['daily_expected']} {DAILY_HAD_NEW}"
    # 2026-12-09: counts only; source names stay in the private build history
    failure_line = failure_breakdown_line((health or {}).get("failed_kinds"), sh["failed"])
    status_full = (f"{status_short} · {failed_retrieval_text(sh['failed'])} · {sh['fallback']} served from fallback · "
                   f"{undated} undated this run"
                   + (f" · {build_status_counts(health)['sources']} sources" if health else "")
                   + f". {failure_line}"
                   + (f" {link_check_line(LINK_CHECK)}" if link_check_line(LINK_CHECK) else ""))
    _m1_html = (
        '<figure class="fig"><figcaption class="fig-t"><span class="fig-n">'
        f'Figure {FIG_NUM}.</span> Build health, {html.escape(built)}</figcaption>'
        '<div class="bh">'
        f'<div class="bh-m"><div class="bh-v">{sh["daily_updated"]}/{sh["daily_expected"]}</div>'
        f'<div class="bh-l">{DAILY_HAD_NEW}</div></div>'
        f'<div class="bh-m"><div class="bh-v">{sh["weekly_monthly_search"]}</div><div class="bh-l">weekly, monthly '
        f'&amp; news-search sources (quiet is normal) · {sh["weekly_monthly_search_updated"]} had new items</div></div>'
        f'<div class="bh-m"><div class="bh-v">{sh["failed"]}</div><div class="bh-l">'
        f'{"source" if sh["failed"] == 1 else "sources"} failed retrieval</div></div>'
        f'<div class="bh-m"><div class="bh-v">{sh["fallback"]}</div><div class="bh-l">served from fallback</div></div>'
        f'<div class="bh-m"><div class="bh-v">{undated}</div><div class="bh-l">undated \u00b7 shown as \u201cdate unknown\u201d</div></div>'
        f'<div class="bh-m"><div class="bh-v" style="font-size:15px">{built}</div><div class="bh-l">last built</div></div>'
        '</div>'
        '<p class="fig-note"><b>Data note.</b> Daily sources are native feeds and APIs with a daily cadence; they are expected to '
        'have new items every build. Weekly and monthly feeds and news searches are often quiet for days; that is '
        f'normal, not a failure. <span id="source-count-defs">{html.escape(SOURCE_COUNT_DEFS)}</span> Served from '
        'fallback: read from its backup endpoint (counted separately).</p></figure>')
    _m2_html = source_status_html((health or {})["source_status"]) if (health or {}).get("source_status") else ""
    _safeguards = (f'<p class="abt" id="publication-checks">{PUBLICATION_CHECKS_HTML}</p>'
                   f'<p class="abt" id="retry-note">{html.escape(RETRY_NOTE)}</p>')

    # attach a transparent importance score + reasons + jurisdiction, so the feed can
    # sort by importance/geography and show each item WHY it ranks where it does
    for i in items:
        i["score"], i["why"] = rank_score(i)
        _c = country_of(i) or ""
        i["country"] = _c
        i["region"] = region_of(i)
        i["stype"] = source_type(i)
        i["etype"], i["strength"] = classify_evidence(i)
        i["relevance"] = healthcare_relevance(i)
        i["relevance_basis"] = relevance_basis(i)                                     # 2.81
        i["modality"] = ai_modality(i)
        i["maturity"], i["maturity_lab"] = evidence_maturity(i)
        i["study_design"], i["design_tags"], i["design_source"] = study_design(i)     # 2.77
        i["record_status"] = record_status(i)                                         # 2.78
        i["decision_type"], i["payer_type"] = access_facets(i)   # market-access normalisation
        i["materiality"] = materiality(i)                         # 2.63: derived from the fields above
        i["heor_subtype"] = heor_subtype(i)                        # 2.77
        i["tb"] = tie_rank(i)                                      # 2.80: tie-break at equal score
    assign_designs(items)                                         # display label of the maturity facet (2026-12-16)
    assign_parent_docs(items)                                     # 2.76: provisions carry their parent document

    # Google News items keep their news.google.com link and are shown "(via Google News)" (no decoding)
    print(f"  gnews: {mark_gnews_items(items)} item(s) linked via Google News")

    # Evidence-tab filter options, from what's actually in this build
    _REG_ORDER = ["North America", "Europe", "Asia-Pacific", "Latin America", "Middle East & Africa"]
    _regs = [r for r in _REG_ORDER if any(i.get("region") == r for i in items)]
    _ST_LABEL = {"HTA / payer": "HTA body or payer"}     # display only (2.71); the value is unchanged
    _ST_ORDER = ["Regulator", "HTA / payer", "Trial registry", "Journal / evidence",
                 "Preprint / research", "Industry press", "Other"]
    _stys = [s for s in _ST_ORDER if any(i.get("stype") == s for i in items)]
    _STR_ORDER = ["Primary evidence", "Secondary evidence", "Policy signal", "Market signal", "Commentary"]
    _strs = [s for s in _STR_ORDER if any(i.get("strength") == s for i in items)]
    _REL_ORDER = ["Direct clinical", "Healthcare operations", "Biomedical research", "Adjacent AI", "General AI"]
    _rels = [s for s in _REL_ORDER if any(i.get("relevance") == s for i in items)]
    _MOD_ORDER = ["Imaging AI", "Generative AI / LLM", "Clinical decision support", "Digital therapeutic",
                  "Predictive ML", "Remote monitoring", "Robotics", "Drug discovery AI"]
    _mods = [s for s in _MOD_ORDER if any(i.get("modality") == s for i in items)]
    _mats = [s for s in _design_display_order() if any(i.get("design") == s for i in items)]
    region_opts = ('<option value="all">All regions</option>'
                   + "".join(f'<option value="{html.escape(r)}">{html.escape(r)}</option>' for r in _regs))
    stype_opts = ('<option value="all">All source types</option>'
                  + "".join(f'<option value="{html.escape(s)}">{html.escape(_ST_LABEL.get(s, s))}</option>'
                            for s in _stys))
    strength_opts = ('<option value="all">All evidence</option>'
                     + "".join(f'<option value="{html.escape(s)}">{html.escape(s)}</option>' for s in _strs))
    relevance_opts = ('<option value="all">All relevance</option>'
                      + "".join(f'<option value="{html.escape(s)}">{html.escape(s)}</option>' for s in _rels))
    modality_opts = ('<option value="all">All modalities</option>'
                     + "".join(f'<option value="{html.escape(s)}">{html.escape(s)}</option>' for s in _mods))
    _matl = [v for v in MATERIALITY_VALUES if any(i.get("materiality") == v for i in items)]
    materiality_opts = ('<option value="all">All item types</option>'
                        + "".join(f'<option value="{v}">{MATERIALITY_LABEL[v]}</option>' for v in _matl))
    subtype_opts = ('<option value="all">All subtypes</option>'
                    + "".join(f'<option value="{html.escape(v)}">{html.escape(v)}</option>' for v in HEOR_SUBTYPES
                              if any(i.get("heor_subtype") == v for i in items)))
    maturity_opts = ('<option value="all">All designs</option>'
                     + "".join(f'<option value="{html.escape(s)}">{html.escape(s)}</option>' for s in _mats))
    date_opts = ('<option value="all">Any date</option>'
                 '<option value="7">Last 7 days</option>'
                 '<option value="30">Last 30 days</option>'
                 '<option value="90">Last 90 days</option>')

    # strip internal underscore-prefixed keys (e.g. _declared_layer / _refine_trail from the boundary
    # trace) so nothing internal ships to the client
    # 2026-12-09: only the fields the page script reads ship (CLIENT_FIELDS); `source` is the publisher name
    _client_items = [{**{k: i[k] for k in CLIENT_FIELDS if k in i}, "source": publisher_name(i),
                      "publisher": publisher_name(i), **({"sec": 1} if is_secondary(i) else {})}   # sec: a secondary report
                     for i in items]
    items_json = (json.dumps(_client_items).replace("<", "\\u003c").replace(">", "\\u003e")
                  .replace("&", "\\u0026").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))
    topic_labels_json = json.dumps({t["slug"]: t["label"] for t in TOPICS})
    # 2026-12-16 visual refresh: domain chips (grey or burgundy dot), cite-as line, numbered Analysis figures
    from collections import Counter
    _lc = Counter(i.get("layer") for i in items)
    _le = (o or {}).get("layer_events") or {k: event_count([i for i in items if i.get("layer") == k]) for k in LAYERS}
    _e_all = (o or {}).get("events_total", event_count(items))
    domain_chips = ('<button type="button" class="dchip cat on" data-layer="all" data-label="All updates" '
                    'data-desc="Every source across all six categories, unfiltered.">All '
                    f'<span class="n">{units_html(_e_all, len(items), "ni")}</span></button>'
                    + "".join(f'<button type="button" class="dchip cat" data-layer="{k}" '
                              f'data-label="{html.escape(LAYER_NAV[k][0])}" data-desc="{html.escape(LAYER_NAV[k][1])}">'
                              f'<span class="ddot{" dec" if k in DECISION_LAYERS else ""}" aria-hidden="true"></span>'
                              f'{html.escape(FIG_LAYER_LABEL[k])} <span class="n">'
                              f'{units_html(_le.get(k, _lc.get(k, 0)), _lc.get(k, 0), "ni")}</span></button>'
                              for k in LAYERS))
    header_counts = (HEADER_COUNTS.format(e=(o or {}).get("events_total", len(items)), n=len(items))
                     .replace(" developments ", f" {dterm()} ", 1))
    analysis_page = analysis_extra          # the five Analysis sections (overview_html); trend_html is not used
    analysis_toc = toc_html([(a, l, sh) for a, l, _t, _q, sh in ANALYSIS_SECTIONS if f'id="{a}"' in analysis_page],
                            cls="toc antabs", label="Analysis sections")
    DOCS.mkdir(parents=True, exist_ok=True)
    # 2026-12-16: five static pages (Briefing = index.html, Evidence, Analysis, Methods, About) with one shared
    # header and footer. Each page carries only its own view; figure numbers restart on each page; the cite-as line is
    # in the footer only. Only the Evidence page embeds the items (its filters run in the browser).
    _ES = {k: (l, t) for k, l, t in EVIDENCE_SECTIONS}
    evidence_body = (f'<div class="pg"><div class="ptop"><h1 class="ptitle">Evidence</h1>{counts_toggle()}</div>'
                     + section_html("ev-search", _ES["ev-search"][0], _ES["ev-search"][1], f"""
  <div class="searchbar"><input id="q" class="search" type="search" autocomplete="off" aria-label="Search the latest build"
    placeholder="Search the latest build: title, source, regulator, country, HTA body">
    <label class="sortl">Sort
        <select id="sort" class="sortsel">
          <option value="importance">Importance</option>
          <option value="newest">Newest</option>
          <option value="geography">Geography</option>
          <option value="source">Source</option>
        </select></label></div>
  <div class="chiprow" role="group" aria-label="Domain">{domain_chips}</div>
  <div class="fbar">
      <label class="sortl">Region <select id="fregion" class="sortsel">{region_opts}</select></label>
      <label class="sortl">Source type <select id="fstype" class="sortsel">{stype_opts}</select></label>
      <label class="sortl">Design <select id="fmat" class="sortsel">{maturity_opts}</select></label>
      <label class="sortl">Item type <select id="fmateriality" class="sortsel">{materiality_opts}</select></label>
      <label class="sortl">Date <select id="fdate" class="sortsel">{date_opts}</select></label></div>
  <details class="moref"><summary>More filters</summary><div class="fbar"><span class="tierg" role="group" aria-label="How often the source is checked"><span class="tierl">Source checked:</span> {tier_btns}</span>
      <label class="sortl">Evidence <select id="fstrength" class="sortsel">{strength_opts}</select></label>
      <label class="sortl">Relevance <select id="frel" class="sortsel">{relevance_opts}</select></label>
      <label class="sortl">Modality <select id="fmod" class="sortsel">{modality_opts}</select></label>
      <label class="sortl">HEOR &amp; HTA subtype <select id="fsub" class="sortsel">{subtype_opts}</select></label>
      <button type="button" class="f" id="hide">Hide read</button></div></details>
  <div class="fstate"><div id="activef" class="activef"></div>
    <div class="fcount"><span id="count" class="count" role="status" aria-live="polite"><span class="vh">{_e_all} {"development" if _e_all == 1 else "developments"}{f" ({len(items)} items)" if len(items) != _e_all else ""} match</span></span>
      <button type="button" class="f" id="freset">Reset</button></div></div>""")
                     + f"""<section class="psec" id="ev-results"><p class="sec-l">{html.escape(_ES["ev-results"][0])}</p>
  <h2 class="sec-h" id="res-h"><span id="res-n">{_e_all}</span> {dterm("development" if _e_all == 1 else "developments")}<span id="res-i">{f" ({len(items)} items)" if len(items) != _e_all else ""}</span> match</h2>
  <p class="tierleg">Daily, Weekly, Monthly: how often the source is checked.</p>
  <div id="feed-list">
    <p class="cat-head" id="cat-head">All updates</p>
    <div class="cat-lead" id="cat-lead"></div>
    <div id="feed"></div>
  </div></section>"""
                     + section_html("ev-follow", _ES["ev-follow"][0], _ES["ev-follow"][1], topic_library)
                     + '<p class="dl-line">Download this build \u2014 <a href="data/feed-latest.csv" download>CSV</a> \u00b7 '
                       '<a href="data/feed-latest.json" download>JSON</a> \u00b7 <a href="feed.xml">RSS</a></p></div>')
    analysis_body = (f'<div class="pg"><div class="ptop"><h1 class="ptitle">Analysis</h1>'
                     f'{counts_toggle([BODY_PANEL_NOTE, ANALYSIS_SCOPE_NOTE])}</div><div class="withtoc">{analysis_toc}'
                     f'<div class="tocmain">{first_build_note}{analysis_page}</div></div></div>')
    _steps = (("Collect", "Curated primary sources \u2014 regulators, HTA bodies, journals and trial registries \u2014 supplemented by selected industry publications where primary feeds are unavailable. Chosen for relevance, not volume; general feeds are filtered to AI and digital-health items by keyword rules. The rules are public; the source list and search queries are kept private."),
              ("Group", "Merge exact duplicates by link, then collapse near-duplicate stories about the same event into one; reports of one development are grouped and counted once."),
              ("Classify", "Assign an evidence stage, what each item reports (its item type) and its facets by rule; the classification rules are public."),
              ("Rank", "Prioritise by explicit signals \u2014 authorisations, economic-endpoint trials, major-regulator actions, recency."),
              ("Validate", "Every build must pass the publication checks before it is published; a build that fails is withheld and the previous published build stays live. Rebuilt automatically every morning as a static site."))
    _m_sources = ('<h3 class="m-h">How it works</h3><ol class="steps5">'
                  + "".join(f'<li><b>{html.escape(t)}.</b> {html.escape(d)}</li>' for t, d in _steps) + '</ol>'
                  + f"""<h3 class="m-h">What we monitor</h3>
  <p class="abt">Curated public sources spanning regulators, HTA bodies, payer organisations, trial registries, peer-reviewed journals and selected industry publications. Coverage: {reach} (<a href="coverage.html">see coverage</a>). {SOURCE_LIST_LINE} <a href="coverage.html"><b>Source coverage</b></a> shows, per jurisdiction, how deeply authorisations, guidance, HTA and payer decisions are monitored and what is not.</p>
  {methods_source_groups_html()}
<h3 class="m-h">Coverage and cadence</h3>
  <p class="abt">{ROLES_NOTE}</p>
  <p class="abt"><b>Coverage philosophy.</b> {W4_COVERAGE} The monitor prioritises primary sources — regulators, HTA agencies, trial registries and peer-reviewed literature — supplemented by established trade press where primary feeds are unavailable. Medtech and pharma vendor press releases are excluded to keep the feed independent; frontier-AI lab blogs are monitored only as an upstream capability signal.</p>
  <p class="abt"><b>Cadence.</b> Rebuilt once each morning. Most updates are a day or two old; device authorisations reflect the FDA’s ~30-day publishing lag.</p>
<h3 class="m-h">Privacy and technical details</h3>
  <p class="abt">No accounts, tracking cookies or personal-data storage — your read/unread state stays in your browser only. The site is rebuilt daily from curated public APIs, feeds and official publications and served as a static site via GitHub Pages. An <a href="feed.xml">RSS feed</a> of the top-ranked items is also available, and the current build can be downloaded as <a href="data/feed-latest.csv" download>CSV</a> or <a href="data/feed-latest.json" download>JSON</a>. The engine is open source. {SOURCE_LIST_LINE} Coverage depth per jurisdiction is on the <a href="coverage.html">source coverage</a> page.</p>
  <p class="abt"><b>Headlines, linked to their origin.</b> We surface titles, links and short factual metadata with attribution — never full articles. All content remains © its original publisher; open the linked source to read and cite it.</p>
""")
    _m_classification = ('<p class="abt">By deterministic rules based on source, terminology and evidence signals \u2014 no machine-learning model decides an item\u2019s stage, region or body. The classification rules are public; the source list and search queries are kept private. ' + html.escape(CLASSIFICATION_NOTE) + '</p>'
                         '<h3 class="m-h">Grouping</h3>'
                         f'<p class="abt">{html.escape(DEVELOPMENTS_DEF)}</p><p class="abt">{html.escape(UNITS_LEGEND)}</p>'
                         f'<h3 class="m-h">Domains</h3><details class="faqi"><summary>The {len(LAYERS)} domains</summary>'
                         '<ul class="principles">' + "".join(f'<li><b>{html.escape(FIG_LAYER_LABEL[k])}.</b> {html.escape(LAYER_NAV[k][1])}</li>' for k in LAYERS) + '</ul></details>'
                         f'<h3 class="m-h" id="scope">Scope</h3><p class="abt">{html.escape(SCOPE_NOTE)}</p>'
                         f'<h3 class="m-h" id="text-read">Which text each rule reads</h3><p class="abt">{html.escape(RULE_TEXT_NOTE)}</p>'
                         '<h3 class="m-h">Item type</h3>'
                         '<p class="abt"><b>Item type: what an item reports</b> (export column materiality)<b>.</b> ' + html.escape("; ".join(MATERIALITY_LABEL[v] for v in MATERIALITY_VALUES)) + '.</p>'
                         f'<h3 class="m-h">Study design not stated</h3><p class="abt">{html.escape(DESIGN_NOT_STATED_NOTE)}</p>'
                         + study_design_methods_html() + heor_subtype_methods_html())
    _m_ranking = (f'<p class="abt">{html.escape(RANKING_SUMMARY)}</p>'
                  f'<p class="abt" id="featured-rule"><b>Featured items.</b> {html.escape(FEATURED_RULE_LINE)}</p>'
                  f'<details class="faqi"><summary>Full ranking rules</summary>{RANKING_RULES_HTML}</details>')
    _audit = audit_line()
    _m_validation = (f'<p class="abt" id="accuracy-plain">{html.escape(accuracy_plain_line())}</p>' + _safeguards
                     + '<h3 class="m-h" id="accuracy-figure">About the accuracy figure</h3>' + accuracy_facts_html()
                     + f'<p class="abt" id="cluster-validation"><b>Grouping.</b> '
                       f'{html.escape(cluster_validation_line(load_cluster_validation()))}</p>'
                     + '<ul class="principles">'
                     f'<li><b>Decision identification (materiality).</b> {html.escape(fresh_materiality_line())}</li>'
                     '<li><b>Source coverage.</b> <a href="coverage.html">See coverage</a>; recall measurement is exploratory.</li>'
                     f'<li>{html.escape(PERFORMANCE_NOTE)} <a href="{PRECISION_REPORT_URL}">Precision report \u2192</a></li>'
                     + (f'<li><b>Full-build audit.</b> {html.escape(_audit)}</li>' if _audit else '') + '</ul>'
                     + '<h3 class="m-h">Build health</h3>'
                     + f'<p class="abt" id="failed-sources"><b>Failed sources.</b> {html.escape(failure_line)}</p>'
                     + _m1_html + _m2_html)
    _m_limitations = """<ul class="principles">
    <li><b>No language model.</b> Classification, ranking and dating are rule-based and reproducible.</li>
    <li><b>No invented dates.</b> Dates are read from the source; when none exists the item reads “date unknown” and is excluded from date-based figures.</li>
    <li><b>Formal decisions and FDA’s list.</b> In the monthly reports, FDA’s list of AI-enabled devices is a separate line, counted by FDA number and never added to formal decisions. """ + FORMAL_VS_FDA_LIST + """</li>
    <li><b>No causal claims.</b> We report what changed and how unusual it is — never why, beyond what the counts support.</li>
    <li><b>Ranking is priority, not confidence.</b> Order follows explicit additive rules; every item shows its own “Why ranked” breakdown.</li>
    <li><b>Informational only — automated classification.</b> Evidence stages, primary/secondary strength and market-access facets (decision and payer type) are generated by rules and a fixed taxonomy for triage — they are automated intelligence signals, not authoritative determinations, and may contain errors.</li>
    <li><b>What can be missed.</b> Classification reads titles and metadata (source, date, a short summary where the source gives one), and the relevance check reads abstracts where available; no rule reads a paper’s full text. Items that don’t mention AI, use other terminology, are in local languages, or appear only in databases, payer bulletins or procurement notices can be missed. Depth of monitoring varies by jurisdiction: see <a href="coverage.html">source coverage</a>.</li>
    <li><b>A signal, not proof.</b> A code, an HTA recommendation, an authorisation or a trial registration is a signal, not proof of reimbursement, implementation, superiority or efficacy.</li>
    <li><b>Verify against the source.</b> An automated monitor can miss, misclassify or fail to date an item, and sources may change or retract. Nothing here is medical, regulatory, reimbursement, legal or investment advice, and inclusion of an item implies no endorsement.</li>
  </ul>
  <h3 class="m-h">Known biases</h3>
  <ul class="principles">
    <li><b>English-language bias.</b> Titles are matched against English terms, so items published only in other languages are under-represented.</li>
    <li><b>Reliance on news search.</b> Where no direct feed exists, coverage depends on news search, which can miss or delay official items.</li>
    <li><b>Titles, metadata and abstracts only.</b> Classification reads titles and metadata, and the relevance check also reads abstracts; neither reads full text.</li>
    <li><b>Uneven depth by jurisdiction.</b> Monitoring depth differs between jurisdictions: see <a href="coverage.html">source coverage</a>.</li>
  </ul>"""
    _m_questions = """<div class="faq">
    <details class="faqi"><summary>How often does it update?</summary>Once each morning, rebuilt automatically. Most updates are a day or two old; FDA device authorisations reflect the agency’s ~30-day publishing lag.</details>
    <details class="faqi"><summary>Where do the items come from?</summary>Curated public sources — regulator, HTA and payer feeds, trial registries and peer-reviewed journals (primary sources wherever available), supplemented by selected industry publications where no primary feed exists. Ingested via public APIs, feeds, official publications and, where needed, tightly scoped news queries. Representative examples are shown; the full source list and query strings are kept private. Coverage depth per jurisdiction is on the <a href="coverage.html">source coverage</a> page.</details>
    <details class="faqi"><summary>How is each item classified?</summary>By deterministic rules based on source, terminology and evidence signals — no machine-learning model decides an item’s stage, region or body. The classification rules are public; the source list and search queries are kept private. Every ranking exposes its own “Why ranked” breakdown.</details>
    <details class="faqi"><summary>Why does an item show “date unknown”?</summary>Dates are read from the source. When a source exposes no usable date, the item is shown as “date unknown” rather than guessed, and it is excluded from any date-based figure.</details>
    <details class="faqi"><summary>Does it use AI to write or interpret the feed?</summary>No. No language model writes summaries, scores impact, or interprets any item. Classification, ranking, dating and every count come from published rules with no model, so the same inputs reproduce the same output.</details>
    <details class="faqi"><summary>A source I expected is missing — why?</summary>Coverage is deliberately curated for regulatory, clinical and reimbursement relevance, not volume, and medtech and pharma vendor press releases are excluded. Suggestions are welcome via the repository.</details>
  </div>"""
    _mbody = {"sources": _m_sources, "classification": _m_classification, "ranking": _m_ranking,
              "validation": _m_validation, "limitations": _m_limitations, "questions": _m_questions}
    _msum = ('<section class="msum" aria-labelledby="msum-h"><p class="sec-l" id="msum-h">Methodological summary</p><ul>'
             + "".join(f"<li>{html.escape(x)}</li>" for x in methods_summary_lines()) + '</ul></section>')
    _msum = _msum.replace('</p><ul>', '</p><div class="msum-o">' + "".join(
        f'<p>{html.escape(x)}</p>' for x in METHODS_OVERVIEW) + '</div><ul>', 1)
    methods_body = ('<div class="pg mcol"><h1 class="ptitle">Methods</h1>' + _msum
                    + '<div class="accs">'
                    + "".join(f'<details class="acc" id="{k}" open><summary><h2 class="acc-h">{html.escape(t)}</h2>'
                              f'<span class="acc-d">{html.escape(d)}</span><span class="acc-i" aria-hidden="true"></span>'
                              f'</summary><div class="acc-b">{_mbody[k]}</div></details>'
                              for k, t, d in METHODS_SECTIONS)
                    + '</div></div>')
    _AB = {k: (l, t) for k, l, t in ABOUT_SECTIONS}
    _ab = lambda k, body: section_html(k, _AB[k][0], _AB[k][1], body)
    _card = lambda t, body: f'<div class="card3"><h3>{html.escape(t)}</h3><p>{body}</p></div>'
    _dot = '<span class="fdot">&#160;\u00b7&#160;</span>'
    about_body = ('<div class="pg"><h1 class="ptitle">About</h1>'
                  f'<p class="lead">{html.escape(ABOUT_LEAD)}</p>'
                  + _ab("purpose", '<div class="grid g3 cards">'
                        + _card("What it covers", "Healthcare AI evidence, regulation, reimbursement and market signals. "
                                "It combines public signals from regulators, HTA bodies, payer organisations, trial "
                                "registries, journals and industry sources into one daily briefing. " + REBUILT_LINE)
                        + _card("What it is not", "A general AI news feed, investment advice or predictive analytics. "
                                "The monitor supports automated evidence discovery; it does not appraise evidence quality. "
                                + html.escape(ABOUT_NOT_SUBSTITUTE))
                        + _card("How it is built", html.escape(ABOUT_BUILT)
                                + ' <a class="lnk" href="methods.html">Methods \u2192</a>')
                        + '</div>')
                  + _ab("distinction", f'<div class="kbox"><p>{ROLES_NOTE}</p><p>These can apply alone or together, '
                        'and not every technology needs all of them.</p></div>')
                  + '<div class="grid g2 abrow">'
                  + _ab("audience", f'<p class="abline">{html.escape(ABOUT_AUDIENCE)}</p>')
                  + _ab("maintained", f'<p class="abline"><span class="abname">{html.escape(MAINTAINER)}</span>{_dot}'
                        '<a href="https://github.com/asarmah123" rel="noopener">@asarmah123</a>' + _dot
                        + 'corrections and source suggestions via <a href="https://github.com/asarmah123/ai-health-evidence-monitor" rel="noopener">GitHub</a>'
                        + _dot + '<a href="coverage.html">Source coverage</a>' + _dot + '<a href="#cite">How to cite</a></p>')
                  + '</div>'
                  + _ab("licence", f'<p class="abline">{html.escape(LICENCE_LINE)}{_dot}'
                        '<a href="https://github.com/asarmah123/ai-health-evidence-monitor/blob/main/LICENSE" rel="noopener">LICENSE</a>'
                        + _dot + '<a href="https://github.com/asarmah123/ai-health-evidence-monitor/blob/main/LICENSE-DATA" '
                        'rel="noopener">LICENSE-DATA</a></p>')
                  + '</div>')
    bodies = {"overview": overview or '<div class="dnote">The Briefing populates on the next build.</div>',
              "feed": evidence_body, "analysis": analysis_body, "sources": methods_body, "about": about_body}
    bodies = {k: number_figures(v, FIG_PREFIX[k]) for k, v in bodies.items()}
    # old single-page anchors (index.html#trust, #view-feed, ?topic=...) move to the page that now holds them
    _index_ids = set(re.findall(r'\bid="([^"]+)"', bodies["overview"]))
    old_anchors = {}
    for tab, fn, _l in SITE_PAGES[1:]:
        old_anchors.update({x: f"{fn}#{x}" for x in re.findall(r'\bid="([^"]+)"', bodies[tab])
                            if x not in _index_ids})
    for tab, fn, _l in SITE_PAGES[1:]:                     # a tab name opens the top of its page
        old_anchors.update({a: fn for a in (tab, "view-" + tab)})
    old_anchors.update({"evidence": "evidence.html", "methods": "methods.html", "coverage": "coverage.html"})
    old_anchors.update({a: (t if ".html" in t else f"analysis.html#{t}") for a, t in ANCHOR_ALIASES.items()})
    old_anchors.update({a: f"methods.html#{t}" for a, t in METHODS_ALIASES.items() if a not in ANCHOR_ALIASES})
    old_anchors.pop("overview", None)                      # the Briefing's own tab name, not an Analysis panel

    def _alias_js(amap):                                   # an old anchor opens the panel / section that holds it
        return ("(function(){var A=" + json.dumps(amap, sort_keys=True) + ";"
                "function f(){var h=decodeURIComponent(location.hash.slice(1));"
                "if(h&&A[h]){if(A[h].indexOf('.html')>0)location.replace(A[h]);"
                "else history.replaceState(null,'','#'+A[h]);}}"
                "f();window.addEventListener('hashchange',f);})();")
    alias_js = _alias_js(ANCHOR_ALIASES)
    redirect_js = ("(function(){var M=" + json.dumps(old_anchors, sort_keys=True) + ";var s=location.search,"
                   "h=decodeURIComponent(location.hash.slice(1));"
                   "if(/[?&](topic|q|layer)=/.test(s)){location.replace('evidence.html'+s);return;}"
                   "if(h&&M[h])location.replace(M[h]);})();")
    _base = "https://asarmah123.github.io/ai-health-evidence-monitor/"
    _title = HOME_TITLE
    data_js = (f"const ITEMS={items_json};const TOPIC_LABELS={topic_labels_json};const MATL={json.dumps(MATERIALITY_LABEL)};"
               f"const BADGE={json.dumps(BADGE_LABEL)};const SECONDARY={json.dumps(SECONDARY_TAG)};const BADGE_OF={json.dumps(BADGE_OF_MATERIALITY)};"
               f"const WHAT={json.dumps(WHAT_THIS_IS)};const OFFICIAL_ST={json.dumps(sorted(_MAT_OFFICIAL_ST))};"
               "const whatOf=i=>{const m=i.materiality||'other';return (m==='other'&&OFFICIAL_ST.includes(i.stype))"
               "?WHAT.other_official:(m in WHAT?WHAT[m]:WHAT.other);};")
    page_foot = footer_html(built_iso, health, f'  <span id="def-dev" hidden>{html.escape(DEVELOPMENTS_DEF)}</span>\n',
                            f'  <details class="discmore"><summary>Build details</summary>{html.escape(status_full)}</details>\n')
    for tab, fn, lbl in SITE_PAGES:
        title = _title if tab == "overview" else page_title(lbl)
        url = _base + ("" if tab == "overview" else fn)
        head_js = (f"<script>{redirect_js}</script>\n" if tab == "overview" else
                   f"<script>{alias_js}</script>\n" if tab == "analysis" else
                   f"<script>{_alias_js(METHODS_ALIASES)}</script>\n" if tab == "sources" else "")
        page_js = (data_js + JS if tab == "feed" else "") + COMMON_JS + FRESHNESS_JS
        (DOCS / fn).write_text(f"""<!DOCTYPE html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
{build_identity_meta(built_iso)}
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; base-uri 'self'; form-action 'self'">
{head_js}<title>{title}</title>
<meta name="description" content="{html.escape(meta_desc)}">
<link rel="canonical" href="{url}">
{social_meta(title, html.escape(meta_desc), url)}
<link rel="alternate" type="application/rss+xml" title="AI in Health" href="feed.xml">
{FAVICON_LINKS}
<style>{CSS}</style>
</head><body><div class="wrap">
{masthead_html(tab, built, built_iso, header_counts, _e_all)}

<main id="main">
<div id="view-{tab}" class="view on">{bodies[tab]}</div>
</main>

{page_foot}
</div>
<script>{page_js}</script>
</body></html>""", encoding="utf-8")
    write_corrections(built_iso or "", health)            # 2.77: the corrections log every footer links to


# Per-source failure detail for the PRIVATE history row (health.detail): the error type and a short, scrubbed
# message, so a failure can be diagnosed without the Actions log. Scrubbed of URLs, request paths / query strings
# and anything shaped like a key, token or password; at most 120 characters.
_ERR_BRACKET = re.compile(r"\s*\[[^\]]*\]")
_ERR_WITH_URL = re.compile(r"\s*with url:\s*\S+", re.I)
_ERR_URL = re.compile(r"\b[a-z][a-z0-9+.\-]*://\S+", re.I)
_ERR_SECRET = re.compile(r"[\w.\-]*(?:token|key|secret|passw|auth|sig|session|cookie)[\w.\-]*\s*[=:]\s*\S+", re.I)
_ERR_QUERY = re.compile(r"\S*\?\S*=\S*")


# fetcher failure lines that do not start with the configured source name: line prefix -> source
_FAILED_ALIASES = (("openFDA ", "FDA \u2014 AI device authorisations"),)
_VIA_GNEWS = " (via Google News)"


def failed_source_name(line, expected=()):
    """The configured source a fetcher's failure line belongs to. Lines read '<source>: <error>',
    '<source> (via Google News): <error>' (a news search) or 'openFDA <endpoint>: <error>' (one endpoint of the
    source 'FDA \u2014 AI device authorisations'). The name must match the configured source, or a failed source
    is counted as failed in the headline health numbers but not in the source status tables."""
    for pre, name in _FAILED_ALIASES:
        if line.startswith(pre):
            return name
    for n in sorted(expected, key=len, reverse=True):         # longest first: a name may contain another
        if line.startswith((n + ":", n + _VIA_GNEWS + ":")):
            return n
    name = line.split(":")[0].strip()
    return name[:-len(_VIA_GNEWS)] if name.endswith(_VIA_GNEWS) else name


def source_error_detail(line, status):
    """'<source>: <error> [<where>]' (the fetchers' failure line) -> (source, {status, error_type, message})."""
    name, _, rest = line.partition(":")
    rest = rest.strip()
    m = re.match(r"HTTP (?:\d{3}|\?)", rest) or re.match(r"([A-Za-z_][\w.]*):\s", rest)
    etype = (m.group(1) if m and m.lastindex else m.group(0)) if m else re.split(r"\s*[\[;]", rest)[0][:40]
    msg = _ERR_BRACKET.sub("", rest)
    for rx in (_ERR_WITH_URL, _ERR_URL, _ERR_SECRET, _ERR_QUERY):
        msg = rx.sub("", msg)
    msg = re.sub(r"\s+", " ", msg).strip()
    if len(msg) > 120:
        msg = msg[:119] + "…"
    return name.strip(), {"status": status, "error_type": etype, "message": msg}


def diagnostics(items, cfg, dead, fallback=(), qa_dropped=None):
    """Self-check printed to the build log every run. Verifies each source contributes,
    that item source/layer match the config, and that dates are sane. Catches a feed
    silently breaking or being mis-attributed."""
    from collections import Counter
    print("\n===== FEED DIAGNOSTICS =====")

    # expected source -> layer, from config + the two hardcoded fetchers
    expected = {}
    for grp in SOURCE_GROUPS_ALL:
        for e in cfg.get(grp, []):
            expected[e["name"]] = e["layer"]
    expected["arXiv"] = "research"
    expected["FDA — AI device authorisations"] = "regulation"

    by_src = Counter(i["source"] for i in items)
    by_layer = Counter(i["layer"] for i in items)

    # cadence per source — only DAILY-tier feeds are "steady", so a zero for them is worth
    # flagging as possible breakage. Weekly/monthly feeds and standing Google-News queries
    # (and irregular regulators) are quiet by design: an empty 10-day window is normal.
    tier_of = {}
    for grp in SOURCE_GROUPS_ALL:
        for e in cfg.get(grp, []):
            tier_of[e["name"]] = e.get("tier", "weekly")
    tier_of["arXiv"] = "daily"
    tier_of["FDA — AI device authorisations"] = "weekly"

    # Google-News standing queries are intermittent by nature — a narrow query can be empty
    # on any given day — so they are never "steady". Only true daily publisher/API feeds are.
    gnews_names = {e["name"] for e in cfg.get("gnews", [])}
    def _steady(n):
        return tier_of.get(n) == "daily" and n not in gnews_names

    # 1. per-source counts + zero-yield flags
    print(f"sources contributing: {len(by_src)} / {len(expected)} expected")
    failed = {failed_source_name(d, expected) for d in dead}
    # a source served from its fallback endpoint (arXiv RSS when the API fails) delivered what it could: not
    # errored, and an empty fallback day (no RSS announcement at weekends) is not "silent / possible breakage"
    fell_back = {failed_source_name(d, expected) for d in fallback} - failed
    # reachable-but-empty (fetched OK, all items relevance-filtered) is quiet, NOT breakage —
    # so the AI-relevance gate can't spuriously trip the degrade abort on a low-AI-news day.
    steady_zero = [n for n in expected if _steady(n) and by_src.get(n, 0) == 0
                   and n not in failed and n not in _REACHABLE_SOURCES and n not in fell_back]
    relevance_quiet = [n for n in expected if _steady(n) and by_src.get(n, 0) == 0
                       and n not in failed and n in _REACHABLE_SOURCES]
    quiet = [n for n in expected if not _steady(n) and by_src.get(n, 0) == 0 and n not in failed]
    if steady_zero:
        print(f"  ! DAILY sources with zero items (possible breakage): {len(steady_zero)}")
    else:
        print("  ✓ every daily, non-failed source produced an item (or was relevance-filtered)")
    if relevance_quiet:
        print(f"  · daily feeds reachable but no AI-relevant items today (normal): {len(relevance_quiet)}")
    if quiet:
        print(f"  · quiet weekly/monthly feeds & queries (zero is normal): {len(quiet)}")

    # 2. mis-attribution: item source/layer disagreeing with config
    mism = []
    for i in items:
        exp = expected.get(i["source"])
        if exp and exp != i["layer"]:
            mism.append(f"{i['source']}→{i['layer']} (expected {exp})")
    if mism:
        print(f"  ! LAYER MISMATCH: {len(mism)} item(s) from {len({m.split('→')[0] for m in mism})} source(s)")
    else:
        print("  ✓ every item's layer matches its source's configured bucket")

    # 3. unknown sources (item source not in config) — should only be transformed names
    unknown = {s for s in by_src if s not in expected}
    if unknown:
        print(f"  ! sources not in config (verify): {len(unknown)}")

    # 4. date sanity
    from datetime import datetime, timezone, timedelta
    today = datetime.now(timezone.utc).date()
    horizon = today - timedelta(days=cfg["settings"]["lookback_days"] + 5)
    future = [i["id"] for i in items if _pdate(i["date"]) and _pdate(i["date"]) > today]
    stale = [i["id"] for i in items if _pdate(i["date"]) and _pdate(i["date"]) < horizon]
    print(f"  dates: {len(future)} future-dated, {len(stale)} older than lookback+5d "
          f"({'ok' if not future else 'CHECK future dates'})")

    # 5. layer distribution of actual items
    print("  layer counts:", dict(by_layer))

    # 6. undated items — dates are never estimated, so track how many carry no date,
    #    and which sources they come from (scrape link-lists are undated by design;
    #    a normally-dated RSS feed showing up here signals a date-parsing problem).
    undated = [i["id"] for i in items if not i.get("date")]
    undated_by_src = Counter(i["source"] for i in items if not i.get("date"))
    print(f"  undated items (shown as 'date unknown'): {len(undated)}")
    if undated_by_src:
        print(f"    from {len(undated_by_src)} source(s)")
    print("============================\n")

    health = {
        "contributing": len(by_src),
        "expected": len(expected),
        "failed": sorted(failed),
        "fallback": sorted(fell_back),
        "detail": _source_detail(dead, fallback, fell_back, expected),
        "zero_steady": sorted(steady_zero),
        "quiet": sorted(quiet),
        "undated": len(undated),
        "undated_by_src": dict(undated_by_src.most_common()),
        "by_layer": dict(by_layer),
        # 2026-12-08: the health cadence of every expected source, and the headline health numbers built from
        # it. Decision 1 (2026-12-08): a "daily source" is a NATIVE feed or API with a daily tier, exactly the
        # set _steady() watches for silence; a Google-News search is "news search" and counts with weekly and
        # monthly feeds (quiet is normal), whatever its configured tier. validate_build recomputes source_health
        # from items + source_tiers and checks no news search is counted daily.
        "source_tiers": {n: health_cadence(n, tier_of, gnews_names) for n in sorted(expected)},
        "news_searches": sorted(gnews_names & set(expected)),
        "source_health": source_health_counts(by_src, {n: health_cadence(n, tier_of, gnews_names) for n in expected},
                                              failed, fell_back),
        # 2026-12-16: each source's type and jurisdiction group (in memory: names never published) and the published
        # status counts built from them; validate_build (B04) recomputes the counts from items + these fields
        "qa_dropped_by_source": {n: c for n, c in sorted((qa_dropped or {}).items()) if n in expected},
    }
    health["source_kinds"] = source_kinds(cfg, expected)
    health["failed_kinds"] = failed_kinds(cfg, failed, health["source_kinds"])    # categories only, no names
    health["source_status"] = source_status_counts(health["source_kinds"], by_src, failed, fell_back,
                                                   health["qa_dropped_by_source"])
    _emit_ci_health(health)
    return health


# ---- source status (2026-12-16): counts by source type and jurisdiction group, never names -------------------------------
# Each expected source gets ONE status, in this order: failed (returned an error) > fallback (read from its backup
# endpoint) > updated (at least one item published this build) > validation failure (items fetched but every one
# dropped by the publication checks) > no new items.
SOURCE_STATUSES = ("updated", "no new items", "failed", "fallback", "validation failure")
SOURCE_STATUS_LABEL = {"updated": "Had new items", "no new items": "No new items", "failed": "Failed retrieval",
                       "fallback": "Served from fallback", "validation failure": "Validation failure"}
# 2.79: the source counts say what happened ("had new items", not "updated"); one definition, in Methods
DAILY_HAD_NEW = "daily sources had new items"
SOURCE_COUNT_DEFS = ("Had new items: retrieved successfully and contributed at least one item. No new items: "
                     "retrieved successfully, nothing new. Failed retrieval: returned an error.")
SOURCE_TYPE_ORDER = ("Database or API", "Official feed or page", "Other feed or page", "News search")
_SOURCE_TYPE_OF_DEPTH = {"database": "Database or API", "official feed": "Official feed or page",
                         "feed": "Other feed or page", "news search only": "News search"}
JURISDICTION_GROUPS = ("United States", "United Kingdom", "Europe", "Asia-Pacific", "Americas (other)",
                       "Middle East & Africa", "Global bodies (WHO, OECD, IMDRF, HTA networks)", "Several regions",
                       "Not jurisdiction-specific (journals, preprints, research, news)")
# 2026-12-16: a source tagged "global" is a global body when it is that body's own feed or page (source type
# "Official feed or page"); a global journal, literature or preprint database, trade feed or news search is not
# jurisdiction-specific. Sources with no jurisdiction are not jurisdiction-specific either.
JUR_GLOBAL_BODIES = "Global bodies (WHO, OECD, IMDRF, HTA networks)"
JUR_NOT_SPECIFIC = "Not jurisdiction-specific (journals, preprints, research, news)"
_JUR_GROUP_OF = {"us-fda": "United States", "us-cms": "United States", "us-other": "United States",
                 "uk-mhra": "United Kingdom", "uk-nice": "United Kingdom",
                 "eu": "Europe", "de": "Europe", "fr": "Europe", "it": "Europe", "se": "Europe", "nl": "Europe",
                 "ch": "Europe", "eu-other": "Europe",
                 "au": "Asia-Pacific", "jp": "Asia-Pacific", "cn": "Asia-Pacific", "kr": "Asia-Pacific",
                 "in": "Asia-Pacific", "apac-other": "Asia-Pacific",
                 "ca": "Americas (other)", "latam": "Americas (other)", "mea": "Middle East & Africa",
                 "global": "global"}


def source_kinds(cfg, expected):
    """{source: [type, jurisdiction group]} for every expected source, from its configuration group and its own
    jurisdiction / body fields (the coverage rules). In memory only."""
    entries = {}
    for grp in SOURCE_GROUPS_ALL:
        for e in cfg.get(grp, []):
            entries.setdefault(e["name"], (grp, e))
    entries.setdefault("arXiv", ("arxiv", dict(cfg.get("arxiv") or {}, name="arXiv")))
    entries.setdefault("FDA — AI device authorisations",
                       ("openfda", dict(cfg.get("openfda") or {}, name="FDA — AI device authorisations")))
    out = {}
    for n in sorted(expected):
        grp, e = entries.get(n, ("", {}))
        body, jur = _cov_rule(e)
        groups = {_JUR_GROUP_OF[k] for k in jur if k in _JUR_GROUP_OF}
        stype = _SOURCE_TYPE_OF_DEPTH[_cov_depth(grp, body)]
        group = groups.pop() if len(groups) == 1 else ("Several regions" if groups else JUR_NOT_SPECIFIC)
        if group == "global":
            group = JUR_GLOBAL_BODIES if stype == "Official feed or page" else JUR_NOT_SPECIFIC
        out[n] = [stype, group]
    return out


def failed_kinds(cfg, failed, kinds):
    """[[source type, domain]] for each failed source, sorted (no names): its type as the status tables count it and
    the domain its configuration assigns."""
    layer = {}
    for v in (cfg or {}).values():
        for e in (v if isinstance(v, list) else []):
            if isinstance(e, dict) and e.get("name"):
                layer.setdefault(e["name"], e.get("layer", "") or "")
    layer.setdefault("arXiv", ((cfg or {}).get("arxiv") or {}).get("layer", "") or "")
    layer.setdefault("FDA — AI device authorisations", ((cfg or {}).get("openfda") or {}).get("layer", "") or "")
    return sorted([(kinds.get(n) or ["Other feed or page"])[0], layer.get(n, "")] for n in failed)


_FAILED_TYPE_NOUN = {"Database or API": ("database or API", "databases or APIs"),
                     "Official feed or page": ("feed", "feeds"),
                     "Other feed or page": ("feed or page", "feeds or pages"),
                     "News search": ("news search", "news searches")}
# the domain as a modifier ("a regulatory feed") and as a name ("regulation may be under-counted")
_FAILED_DOMAIN_ADJ = {"research": "research", "clinical": "clinical-evidence", "regulation": "regulatory",
                      "heor": "HEOR & HTA", "access": "market-access", "industry": "industry & investment"}
_FAILED_DOMAIN_NAME = {"research": "research", "clinical": "clinical evidence", "regulation": "regulation",
                       "heor": "HEOR & HTA", "access": "market access", "industry": "industry & investment"}


def failure_breakdown_line(kinds, n=0):
    """'3 sources failed retrieval, all clinical-evidence feeds or pages; clinical evidence may be under-counted.'
    (one category) or '3 sources failed retrieval: 1 regulatory feed, 2 market-access news searches; regulation and market access may be under-counted.'
    Categories only, never names. Without categories, the count alone."""
    if not kinds:
        return f"{failed_retrieval_text(n)}." if n else "No source failed retrieval this build."
    groups = {}
    for t, lay in kinds:
        groups[(lay, t)] = groups.get((lay, t), 0) + 1
    parts, doms = [], []
    for (lay, t), c in groups.items():
        sing, plur = _FAILED_TYPE_NOUN.get(t, (t.lower(), t.lower()))
        adj = _FAILED_DOMAIN_ADJ.get(lay, "")
        parts.append((c, f"{adj + ' ' if adj else ''}{sing if c == 1 else plur}"))
        name = _FAILED_DOMAIN_NAME.get(lay, "")
        if name and name not in doms:
            doms.append(name)
    if len(parts) == 1 and parts[0][0] > 1:
        out = f"{failed_retrieval_text(len(kinds))}, all {parts[0][1]}"
    else:
        out = f"{failed_retrieval_text(len(kinds))}: " + ", ".join(f"{c} {w}" for c, w in parts)
    if doms:
        names = doms[0] if len(doms) == 1 else ", ".join(doms[:-1]) + " and " + doms[-1]
        out += f"; {names} may be under-counted"
    return out + "."


def source_status_of(name, by_src, failed, fell_back, qa_dropped):
    if name in failed:
        return "failed"
    if name in fell_back:
        return "fallback"
    if by_src.get(name, 0) > 0:
        return "updated"
    if (qa_dropped or {}).get(name, 0) > 0:
        return "validation failure"
    return "no new items"


def source_status_counts(kinds, by_src, failed, fell_back, qa_dropped):
    """{"totals", "by_type", "by_jurisdiction_group"}: status counts (SOURCE_STATUSES) per row. Counts only."""
    zero = lambda: {st: 0 for st in SOURCE_STATUSES}
    tot, by_t, by_g = zero(), {t: zero() for t in SOURCE_TYPE_ORDER}, {g: zero() for g in JURISDICTION_GROUPS}
    for n, (t, g) in kinds.items():
        st = source_status_of(n, by_src, failed, fell_back, qa_dropped)
        tot[st] += 1
        by_t[t][st] += 1
        by_g[g][st] += 1
    return {"totals": tot, "by_type": {t: r for t, r in by_t.items() if any(r.values())},
            "by_jurisdiction_group": {g: r for g, r in by_g.items() if any(r.values())}}


def source_status_html(ss):
    """The two Build-health status tables (counts only)."""
    def table(cap, head, rows):
        th = "".join(f'<th scope="col">{SOURCE_STATUS_LABEL[st]}</th>' for st in SOURCE_STATUSES)
        body = "".join(f'<tr><th scope="row">{html.escape(k)}</th>'
                       + "".join(f"<td>{r[st]}</td>" for st in SOURCE_STATUSES)
                       + f"<td>{sum(r.values())}</td></tr>" for k, r in rows.items())
        t = ss["totals"]
        body += ('<tr class="sst-tot"><th scope="row">All sources</th>'
                 + "".join(f"<td>{t[st]}</td>" for st in SOURCE_STATUSES) + f"<td>{sum(t.values())}</td></tr>")
        return (f'<div class="dtabw"><table class="dtab dtab-fit sst"><caption>{cap}</caption><thead><tr>'
                f'<th scope="col">{head}</th>{th}<th scope="col">Total</th></tr></thead><tbody>{body}</tbody></table></div>')
    return (f'<figure class="fig"><figcaption class="fig-t"><span class="fig-n">Figure {FIG_NUM}.</span> Source '
            'status by type and jurisdiction group</figcaption>'
            + table("Source status by type", "Source type", ss["by_type"])
            + table("Source status by jurisdiction group", "Jurisdiction group", ss["by_jurisdiction_group"])
            + '<p class="fig-note"><b>Data note.</b> Counts only. Each source is counted once: failed retrieval (returned an '
              'error), then served from fallback (read from its backup endpoint), then had new items (contributed at '
              'least one item this build), then validation failure (items fetched but all withheld by the publication '
              'checks), else no new items. Weekly and monthly feeds and news searches often have no new items; that '
              'is normal.</p></figure>')


def health_cadence(name, tier_of, gnews_names):
    """The cadence a source is judged by in the headline health line: "news search" for every Google-News search
    (often empty in the window, so never expected daily), else its configured tier (2026-12-08 decision 1)."""
    return "news search" if name in gnews_names else tier_of.get(name, "weekly")


def source_health_counts(by_src, tiers, failed, fallback):
    """Headline source health: daily sources updated / expected, weekly, monthly & news-search sources (quiet is
    normal), failed and fallback. `tiers` maps every expected source to its health cadence (health_cadence)."""
    daily = [n for n, t in tiers.items() if t == "daily"]
    periodic = [n for n, t in tiers.items() if t != "daily"]
    return {"daily_updated": sum(1 for n in daily if by_src.get(n, 0) > 0), "daily_expected": len(daily),
            "weekly_monthly_search": len(periodic),
            "weekly_monthly_search_updated": sum(1 for n in periodic if by_src.get(n, 0) > 0),
            "failed": len(failed), "fallback": len(fallback)}


def _source_detail(dead, fallback, fell_back, expected=()):
    detail = {}
    for line in dead:
        _n, d = source_error_detail(line, "errored")
        detail.setdefault(failed_source_name(line, expected), d)
    for line in fallback:
        _n, d = source_error_detail(line, "fallback")
        n = failed_source_name(line, expected)
        if n in fell_back:
            detail.setdefault(n, d)
    return dict(sorted(detail.items()))


def _emit_ci_health(health):
    """Surface pipeline health to GitHub Actions: inline warning annotations plus a
    job-summary table. Additive only — these prints are harmless when run locally.
    Set FAIL_ON_DEGRADE to make the job fail when >20% of steady sources go silent.
    The repo is public, so the job summary gives COUNTS ONLY (no source or query names, no raw failure lines);
    per-source detail is in the private history.json (health.failed / fallback / detail)."""
    steady, failed = health["zero_steady"], health["failed"]
    # 2026-12-09: counts only (the Actions log is public); names are in the private build history
    if steady:
        ci_annotate("warning", "Feed silent", f"{len(steady)} daily source(s) produced 0 items this run (possible breakage)")
    if failed:
        ci_annotate("warning", "Feed error", f"{len(failed)} source(s) returned an error this run")
    if health.get("fallback"):
        ci_annotate("notice", "Feed fallback",
                    f"{len(health['fallback'])} source(s) served from a fallback endpoint this run")

    summ = os.environ.get("GITHUB_STEP_SUMMARY")
    if summ:
        lines = [
            "### AI-in-Health build health", "",
            f"- Sources contributing: **{health['contributing']} / {health['expected']}**",
            f"- Silent daily feeds (possible breakage): **{len(steady)}**",
            f"- Errored: **{len(failed)}**",
            f"- Served from a fallback endpoint: **{len(health.get('fallback', []))}**",
            f"- Quiet (weekly/monthly feeds & queries — zero is normal): **{len(health['quiet'])}**",
            f"- Undated items: **{health['undated']}** from **{len(health.get('undated_by_src', {}))}** source(s)", "",
            "Per-source detail is in the private build history.", "",
        ]
        try:
            with open(summ, "a", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
        except OSError:
            pass

    if os.environ.get("FAIL_ON_DEGRADE"):
        exp = health["expected"] or 1
        frac = len(steady) / exp
        if frac > 0.20:
            ci_annotate("error", "Pipeline degraded", f"{len(steady)} steady sources "
                  f"({frac:.0%}) produced nothing — exceeds the 20% threshold")
            sys.exit(1)
        # errored-source guard: a network outage (e.g. Google News rate-limiting the runner) can knock
        # out a large block of sources at once and publish a gutted build over the good one. Abort
        # instead, so the previous validated site stays live.
        efrac = len(failed) / exp
        if efrac > 0.30:
            ci_annotate("error", "Pipeline degraded", f"{len(failed)} sources ({efrac:.0%}) errored — "
                  f"exceeds the 30% threshold; holding the last good build rather than publishing a partial one")
            sys.exit(1)


def _pdate(s):
    from datetime import datetime
    try:
        return datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


# Words that carry no story identity — grammar, news/regulatory boilerplate, and very
# generic nouns. Stripped before comparing titles so only distinctive tokens remain.
_DUP_STOP = {
    "the","a","an","and","or","of","for","to","in","on","with","by","from","at","as","is",
    "are","be","was","were","that","this","it","its","their","after","over","into","amid",
    "following","up","out","new","news","update","updates","report","reports","announce",
    "announces","announced","receive","receives","received","get","gets","secure","secures",
    "launch","launches","launched","first","could","may","will","says","said","help","make",
    "using","use","used","based","via","amp","health","care","medical","device","devices",
    "system","systems","technology","tech","digital","data","company","inc","ltd","corp",
    "corporation","cleared","clearance","approval","approved","approve","recommend",
    "recommends","recommended","recommendation","license","licence","authorisation",
    "authorization","authorised","authorized","guidance","draft","final","rule","ruling",
    "us","uk","eu","platform","solution","solutions","service","services",
}


def _dup_tokens(title):
    t = re.sub(r"[^a-z0-9 ]", " ", (title or "").lower()).replace("licence", "license")
    return {w for w in t.split() if len(w) >= 3 and w not in _DUP_STOP}


# 2026-12-19: words that many unrelated titles share. They never count towards the similarity of two titles, here or in
# the grouping into developments (_EVENT_GENERIC, compared as stems).
_GENERIC_TITLE_WORDS = frozenset("""
    real world ready health healthcare care medical medicine clinical clinician clinicians patient patients hospital hospitals
    disease diseases diagnosis diagnostic treatment therapy risk outcome outcomes human national global international novel
    artificial intelligence intelligent machine deep learning generative agentic agent agents large language model models
    modeling modelling llm llms neural network networks foundation algorithm algorithms software tool tools digital data
    study studies trial trials cohort review reviews systematic analysis analyses evaluation evaluating evaluate evaluated
    evidence research protocol prospective retrospective randomized randomised controlled multicenter multicentre comparison
    comparative comparing compared versus validation validating validated development developing develop assessment assess
    assessing performance accuracy quality impact effect effects effectiveness role approach approaches method methods
    framework frameworks application applications implementation implementing integration integrating prediction predicting
    predict predictive detection detecting screening support supported assisted powered driven enabled automated automatic
    improve improves improving intervention interventions regulation regulatory market markets toward towards among between
    across within during through than not has have had can how what why who when which more most all our your you non
""".split())
# two titles report one story: at least this many specific words in common, and most of the shorter title or a good part
# of both. Set on the 16-19 December builds: same-story pairs score above it, different studies well below.
DUP_MIN_SHARED, DUP_MIN_CONTAINMENT, DUP_MIN_JACCARD = 3, 0.7, 0.4


def _dup_specific(title):
    return _dup_tokens(title) - _GENERIC_TITLE_WORDS


# an FDA device record names its decision in the link: 510(k) K…, De Novo DEN…, PMA P… (with its supplement)
_FDA_NUMBER_RE = re.compile(r"accessdata\.fda\.gov/[^?#]*\?(?:[^#]*&)?(?:id|num)=([A-Z]{1,3}\d{5,}(?:S\d+)?)\b", re.I)


def fda_number(i):
    """The FDA decision number of an FDA device record (from its link), else ''."""
    m = _FDA_NUMBER_RE.search(i.get("url", "") or "")
    return m.group(1).upper() if m else ""


def is_fda_decision(i):
    """True for a 510(k), De Novo or PMA record read at the FDA's own channel (its link carries the FDA number)."""
    return bool(fda_number(i)) and (i.get("stype") or source_type(i)) == "Regulator"


def _materiality_text(i):
    """The text the non-decision wording rules read; empty for an FDA device decision, whose text is a device name."""
    return "" if is_fda_decision(i) else (i.get("title", "") or "") + " " + (i.get("summary", "") or "")


def document_ids(i):
    """The document identifiers of the item's own record: from its link (a trial registration, PubMed record, DOI,
    FDA decision number, Federal Register document or arXiv paper) and, for a PubMed record, the DOI PubMed lists; else document_ref. A
    study that only cites a registration in its abstract is not that registration."""
    url = i.get("url", "") or ""
    ref = document_ref({"url": url, "resolved_url": i.get("resolved_url") or "", "doc_id": i.get("doc_id")})
    out = {ref} if ref else set()
    if fda_number(i):
        out.add("FDA:" + fda_number(i))
    if i.get("_doi"):
        out.add("DOI:" + i["_doi"])
    if not out and document_ref(i):
        out.add(document_ref(i))
    return {x.lower() for x in out}


def different_documents(a, b):
    """True when both items carry a document identifier (DOI, PMID, NCT, FDA decision number, Federal Register number,
    arXiv id) and none is the same: two documents, never one story twice."""
    ia, ib = document_ids(a), document_ids(b)
    return bool(ia and ib and not ia & ib)


def duplicate_similarity(a, b):
    """0 when items a and b are not the same story; else how much of the shorter title's specific words they share."""
    # an FDA device record is matched by its FDA number only, never by title: every number is its own decision, and the
    # titles share their wording ("FDA 510(k) cleared: ...")
    na, nb = fda_number(a), fda_number(b)
    if na or nb:
        return 1.0 if na == nb else 0.0
    # G4: two official payer items are distinct decisions by construction (two parts of one document, or two documents
    # on the same service) - never one story twice
    if (a.get("native_payer") and b.get("native_payer")) or different_documents(a, b):
        return 0.0
    same = document_ids(a) & document_ids(b)
    if any(not x.startswith("fr:") for x in same):
        return 1.0
    if same and a.get("url") != b.get("url"):      # two provisions of one Federal Register document
        return 0.0
    ta, tb = _dup_specific(a.get("title", "")), _dup_specific(b.get("title", ""))
    if not ta or not tb:
        return 0.0
    shared = len(ta & tb)
    cont, jac = shared / min(len(ta), len(tb)), shared / len(ta | tb)
    if ta == tb and shared >= 2:
        return 1.0
    return cont if shared >= DUP_MIN_SHARED and (cont >= DUP_MIN_CONTAINMENT or jac >= DUP_MIN_JACCARD) else 0.0


def near_duplicate_clusters(items):
    """[[lead, member, ...]] of item indexes. The lead is the most complete record (a primary link over a Google News
    redirect, then dated, then the fullest title, then the highest rank). An item joins a cluster only when it is
    similar to that cluster's lead, never through another member (2026-12-19: no chaining)."""
    def key(n):
        i = items[n]
        return (0 if "news.google.com" in i.get("url", "") else 1, 1 if i.get("date") else 0,
                len(i.get("title", "")), rank_score(i)[0], -n)
    clusters = []
    for n in sorted(range(len(items)), key=key, reverse=True):
        best = max(((duplicate_similarity(items[c[0]], items[n]), -k) for k, c in enumerate(clusters)), default=(0, 0))
        if best[0] > 0:
            clusters[-best[1]].append(n)
        else:
            clusters.append([n])
    return clusters


def collapse_near_duplicates(items):
    """Collapse the SAME story surfaced by several outlets (e.g. via Google-News queries): different URLs, near-identical
    titles. Deterministic; keeps each cluster's lead. Exact-URL de-dup runs first; this catches what that can't."""
    keep = sorted(c[0] for c in near_duplicate_clusters(items))
    if len(keep) < len(items):
        print(f"  near-duplicate stories collapsed: {len(items) - len(keep)}")
    return [items[n] for n in keep]


# Curated event clusters — the SAME event where outlets use SYNONYMS the token-overlap collapse can't
# match (e.g. MHRA's ruling on ambient voice technology ≡ AVT ≡ AI scribes, which share almost no
# tokens). Each entry is (body_regex, topic_regex): only items matching BOTH collapse, so — unlike a
# looser global threshold — this can never over-merge unrelated stories. Extend the list as needed.
_EVENT_CLUSTERS = [
    (re.compile(r"\bmhra\b", re.I), re.compile(r"ambient voice|\bavt\b|ai scribe|voice technolog", re.I)),
    # UK/NHS AI-health regulatory sandbox — reported as "Pioneering… sandbox launched" (GOV.UK) and
    # "London launches AI health regulatory sandbox" (syndicated); 'regulatory sandbox' is distinctive.
    (re.compile(r"mhra|\bnhs\b|london|gov\.uk", re.I), re.compile(r"regulatory sandbox", re.I)),
    # FDA generative-AI regulatory guidance thread — the same regulatory story reported by several
    # outlets (STAT "guidance is coming", RAPS "releases draft guidance on gen AI-enabled devices").
    # Requires FDA + generative-AI + guidance/discussion-paper co-occurrence, so it cannot merge an
    # unrelated FDA story (a device clearance, a pilot, a non-genAI guidance). Keeps the primary link.
    (re.compile(r"\bfda\b", re.I),
     re.compile(r"(generative ai|gen[- ]?ai).*(guidance|discussion paper|draft guidance)"
                r"|(guidance|discussion paper|draft guidance).*(generative ai|gen[- ]?ai)", re.I)),
]


def collapse_event_clusters(items):
    """Collapse known event clusters (body + topic) that the token-overlap collapse misses because the
    outlets use synonyms. Keeps the primary-source representative (publisher/regulator over Google-News),
    then highest rank, then fullest title. Targeted and deterministic — cannot merge unrelated events."""
    def cluster_of(i):
        blob = (i.get("title", "") + " " + i.get("source", "")).lower()
        ti = i.get("title", "").lower()
        for n, (body, topic) in enumerate(_EVENT_CLUSTERS):
            if body.search(blob) and topic.search(ti):
                return n
        return None
    groups, passthru = {}, []
    for i in items:
        c = cluster_of(i)
        if c is None:
            passthru.append(i)
        else:
            groups.setdefault(c, []).append(i)
    keep = list(passthru)
    dropped = 0
    for members in groups.values():
        def _primary(k):
            return 0 if "news.google.com" in k.get("url", "") else 1
        leads = []          # 2026-12-19: two documents with different identifiers are never one story
        for m in sorted(members, key=lambda k: (_primary(k), rank_score(k)[0], len(k.get("title", ""))), reverse=True):
            if not leads or all(different_documents(x, m) for x in leads):
                leads.append(m)
        keep += leads
        dropped += len(members) - len(leads)
    if dropped:
        print(f"  event-cluster duplicates collapsed: {dropped}")
    pos = {id(i): n for n, i in enumerate(items)}
    keep.sort(key=lambda i: pos[id(i)])
    return keep


# 2.72 (P-A18): EVENT CLUSTERS. Several items often report one development (a regulator's announcement and five
# press write-ups of it). Unlike the two collapses above, nothing is dropped: items reporting the same development are
# GROUPED. Same development = the same body named (title, or the body's own channel as the source) + overlapping key
# terms in the titles + dates within EVENT_WINDOW_DAYS. The primary is the body's own item when there is one, else the
# earliest, then the highest-ranked. Every item gets `cluster_id` and `is_primary`; a primary with secondaries also
# gets `also_reported_by` (their publishers). 2026-12-19: each item is compared with the LEAD of a development, never
# with another member (no chaining), and two items with different document identifiers are never one development. Counts show events (items in brackets where they differ); Top updates
# and RSS list events; exports keep every item.
EVENT_WINDOW_DAYS = 3
_EVENT_STOP = {
    "the", "and", "for", "with", "from", "into", "onto", "over", "under", "about", "after", "before", "amid", "its",
    "their", "this", "that", "these", "those", "are", "was", "were", "has", "have", "had", "will", "would", "can",
    "could", "may", "might", "should", "new", "news", "says", "said", "how", "what", "why", "when", "who", "which",
    "more", "most", "make", "makes", "making", "easier", "set", "sets", "out", "up", "via", "amp", "first", "now",
    "part", "plus", "all", "any", "not", "than", "then", "also", "just", "here", "there", "our", "your", "you", "we",
    "they", "his", "her", "one", "two", "three", "year", "years", "week", "today", "report", "reports",
    "announce", "announces", "announced", "help", "helps", "support", "supports", "stat", "exclusive", "opinion",
}
# wording that names the same kind of step in different words ("seeks views on" = "proposes" = "draft guidance")
_EVENT_CONCEPTS = (("~proposal", ("consult", "propos", "draft", "plan", "seek")),
                   ("~change", ("chang", "updat", "improv", "modif", "amend")))
# terms that, alone, say nothing about WHICH development (two different stories share them)
_EVENT_GENERIC = {"ai", "medical", "device", "health", "digital", "software", "technology", "tool", "model", "system",
                  "data", "patient", "clinical", "care", "healthcare", "artificial", "intelligence", "enabled"}


def _event_stem(w):
    for suf in ("ments", "ment", "ings", "ing", "ations", "ation", "ions", "ion", "ies", "es", "ed", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[: -len(suf)]
    return w


# 2026-12-19: the other generic title words of the near-duplicate test ("real", "world", "study", ...) count for nothing:
# only the topic words above can back up a specific term
_EVENT_NOISE = {_event_stem(w) for w in _GENERIC_TITLE_WORDS} - {_event_stem(w) for w in _EVENT_GENERIC}


def _event_terms(title):
    words = re.findall(r"[a-z0-9]+", (title or "").lower().replace("-", " "))
    out = set()
    for w in words:
        if (len(w) < 3 and w != "ai") or w in _EVENT_STOP:
            continue
        st = _event_stem(w)
        out.add(next((c for c, pre in _EVENT_CONCEPTS if st.startswith(pre)), st))
    return out


def _event_bodies(i):
    """Bodies named in the title (case-sensitive acronyms, so 'HAS' is not 'has'), plus the body whose own channel
    the item comes from."""
    t, src = i.get("title", "") or "", i.get("source", "") or ""
    named = {b for b in BODY_ROLE if re.search(rf"(?<![A-Za-z]){re.escape(b)}(?![A-Za-z])", t)}
    if "NICE" in named and not names_nice(t + " " + (i.get("summary", "") or "")):
        named.discard("NICE")                        # 2.82: the software company
    return named | _official_bodies(i)


def _official_bodies(i):
    """The body (or bodies) whose own channel published this item: a regulator / HTA / payer source named after it."""
    st = i.get("stype") or source_type(i)
    if st not in ("Regulator", "HTA / payer"):
        return set()
    src = i.get("source", "") or ""
    return {b for b in BODY_ROLE if re.search(rf"(?<![A-Za-z]){re.escape(b)}(?![A-Za-z])", src)}


def _event_link(a, b):
    """True when items a and b report the same development (see EVENT CLUSTERS above)."""
    shared_body = a["_ev_bodies"] & b["_ev_bodies"]
    if not shared_body:
        return False
    # two items from a body's own channel are two documents (two decisions, two notices), never one story twice
    if (_official_bodies(a) & shared_body and _official_bodies(b) & shared_body) or (
            a.get("native_payer") and b.get("native_payer")) or different_documents(a, b):
        return False
    da, db = _pdate(a.get("date")), _pdate(b.get("date"))
    if not da or not db or abs((da - db).days) > EVENT_WINDOW_DAYS:
        return False
    body_terms = {_event_stem(w) for bd in shared_body for w in re.findall(r"[a-z0-9]+", bd.lower())}
    shared = (a["_ev_terms"] & b["_ev_terms"]) - body_terms - _EVENT_NOISE
    distinctive = shared - _EVENT_GENERIC
    return len(distinctive) >= 2 or (len(shared) >= 3 and len(distinctive) >= 1)


def assign_event_clusters(items):
    """Group items reporting the same development (nothing dropped). Mutates and returns items."""
    for i in items:
        i["_ev_bodies"] = _event_bodies(i)
        i["_ev_terms"] = _event_terms(i.get("title", ""))

    def _rank(i):
        sc = i.get("score")
        return sc if isinstance(sc, (int, float)) else rank_score(i)[0]

    # the lead of a development: a body's own item first, then the earliest, then the highest-ranked. An item joins only
    # a development whose LEAD it reports (2026-12-19: never through another member)
    order = sorted((n for n, i in enumerate(items) if i["_ev_bodies"]), key=lambda n: (
        not _official_bodies(items[n]), _pdate(items[n].get("date")) or datetime.max.date(), -_rank(items[n]), n))
    lead_of = {n: n for n in range(len(items))}
    leads = []
    for n in order:
        hits = [(len((items[l]["_ev_terms"] & items[n]["_ev_terms"]) - _EVENT_NOISE), -k, l) for k, l in enumerate(leads)
                if _event_link(items[l], items[n])]
        if hits:
            lead_of[n] = max(hits)[2]
        else:
            leads.append(n)
    groups = {}
    for n in range(len(items)):
        groups.setdefault(lead_of[n], []).append(items[n])
    for members in groups.values():
        if len(members) == 1:
            m = members[0]
            m["cluster_id"], m["is_primary"] = "ev-" + str(m.get("id", "")), True
            m.pop("also_reported_by", None)
            continue
        shared = set.intersection(*(m["_ev_bodies"] for m in members)) or set().union(*(m["_ev_bodies"] for m in members))
        official = [m for m in members if _official_bodies(m) & shared]
        pool = official or members
        primary = min(pool, key=lambda m: (_pdate(m.get("date")) or datetime.max.date(), -_rank(m)))
        cid = "ev-" + str(primary.get("id", ""))
        for m in members:
            m["cluster_id"], m["is_primary"] = cid, m is primary
            m.pop("also_reported_by", None)
        pubs = []
        for m in members:
            if m is not primary and publisher_name(m) not in pubs:
                pubs.append(publisher_name(m))
        primary["also_reported_by"] = pubs
    for i in items:
        i.pop("_ev_bodies", None)
        i.pop("_ev_terms", None)
    n_ev = len(groups)
    if n_ev < len(items):
        print(f"  event clusters: {len(items)} items report {n_ev} events")
    return items


def event_count(items):
    """Number of distinct events among items (an item without a cluster counts as its own event)."""
    return len({i.get("cluster_id") or ("ev-" + str(i.get("id", ""))) for i in items})


def events_label(items, noun="events"):
    """'12 events (17 items)' when they differ, else '12'."""
    e, n = event_count(items), len(items)
    return f"{e} {noun} ({n} items)" if e != n else f"{n}"


def validate_or_abort(items):
    """Pre-publish QA gate. Drops items that cannot be shown or cited (missing title/
    source/layer, or a non-http(s) URL), blanks impossible future dates, and ABORTS the
    build with a non-zero exit on systemic corruption or an empty result — so CI skips the
    commit and the previous good site stays live. Deterministic; no network, no model."""
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).date()
    clean, dropped, fixed_dates = [], [], 0
    _QA_DROPPED_BY_SRC.clear()
    for i in items:
        title = (i.get("title") or "").strip()
        url = (i.get("url") or "").strip()
        src = (i.get("source") or "").strip()
        if (not title or not src or i.get("layer") not in LAYERS
                or not (url.startswith("http://") or url.startswith("https://"))):
            dropped.append(url or title or "?")
            if src:
                _QA_DROPPED_BY_SRC[src] = _QA_DROPPED_BY_SRC.get(src, 0) + 1
            continue
        d = _pdate(i.get("date", ""))
        if d and d > today:                 # future date = feed anomaly → mark unknown, keep item
            i["date"] = ""
            fixed_dates += 1
        clean.append(i)
    total, ndrop = len(items), len(dropped)
    _QA_STATS.update({"input": total, "published": len(clean), "dropped": ndrop,
                      "future_dates_blanked": fixed_dates})
    print(f"  QA gate: {len(clean)} valid · {ndrop} dropped (unusable) · {fixed_dates} future dates blanked")
    if ndrop:
        print("    dropped:", dropped[:10], "…" if ndrop > 10 else "")
    if not clean:
        ci_annotate("error", "Empty build", "0 valid items after QA — aborting so the previous site stays live")
        sys.exit(1)
    if total and ndrop / total > 0.25:
        ci_annotate("error", "Data corruption", f"{ndrop}/{total} items ({ndrop/total:.0%}) failed QA — aborting")
        sys.exit(1)
    return clean


def config_source_count(cfg_text):
    """The number of configured sources (list entries with a name) in a source configuration."""
    cfg = yaml.safe_load(cfg_text) or {}
    return sum(1 for v in cfg.values() if isinstance(v, list) for e in v if isinstance(e, dict) and e.get("name"))


def check_local_config(local, private_dir):
    """2026-12-19: a local build reads the local source configuration, which can fall behind the private copy without
    notice (and then publishes different counts). Returns the status line; stops the build when the two differ (hash,
    line endings aside) and says how, with the source counts."""
    import hashlib
    ref = Path(private_dir) / Path(local).name if private_dir else None
    if not ref or not ref.is_file():
        return "local configuration not compared (no private copy found)"
    texts = [Path(p).read_text(encoding="utf-8").replace("\r\n", "\n") for p in (local, ref)]
    digests = [hashlib.sha256(t.encode("utf-8")).hexdigest()[:12] for t in texts]
    counts = [config_source_count(t) for t in texts]
    if digests[0] != digests[1] or counts[0] != counts[1]:
        sys.exit(f"STOPPED: the local source configuration differs from the private copy "
                 f"({counts[0]} vs {counts[1]} sources; hash {digests[0]} vs {digests[1]}). "
                 "Copy the private one over it, then build again.")
    return f"local configuration matches the private copy ({counts[0]} sources)"


def load_feeds_config(token):
    """The curated source list: private store first (decoded as UTF-8 by private_get), else the local feeds.yaml,
    read explicitly as UTF-8 (2026-12-08 decision 6: the platform default, cp1252 on Windows, turned "—" into
    mojibake and the coverage name rules missed)."""
    cfg_text, _ = private_get("feeds.yaml", token)      # curated source list = your work
    if cfg_text:
        print("config: private store")
    else:
        print("config: local file; " + check_local_config(ROOT / "feeds.yaml", os.environ.get(PRIVATE_EXT_ENV, "")))
        cfg_text = (ROOT / "feeds.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(cfg_text)


# --------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reports-preview", action="store_true", help="render the monthly reports to a local folder and stop")
    ap.add_argument("--reports-data", help="folder of report data files (with --reports-preview)")
    ap.add_argument("--reports-out", help="output folder, outside this repository (with --reports-preview)")
    args = ap.parse_args()
    if args.reports_preview:
        if not (args.reports_data and args.reports_out):
            ap.error("--reports-preview needs --reports-data and --reports-out")
        import reports
        files = reports.preview(sys.modules[__name__], args.reports_data, args.reports_out,
                                datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M"))
        print(f"reports preview: {len(files)} files")
        return

    token = os.environ.get("PRIVATE_DATA_TOKEN")  # private-repo access (source config + history)

    cfg = load_feeds_config(token)
    set_publishers(cfg)                               # published items name the publisher, never the feed label
    global _PRIVATE_EXT
    _PRIVATE_EXT, _px_status = load_private_extensions()
    print(f"private extensions: {_px_status}")
    set_source_roles(getattr(_PRIVATE_EXT, "SOURCE_ROLES", None))   # optional private extension; else fallback
    _cfg_all = cfg
    cfg = drop_private_groups(cfg, _PRIVATE_EXT)      # without them, their groups are skipped (notice below)
    st = cfg["settings"]
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=st["lookback_days"])   # default window; arXiv uses it directly

    reset_fetch_log()
    print("fetching RSS…")
    items, dead = fetch_rss(cfg["rss"], now, st["lookback_days"])
    print(f"  {len(items)} items")

    print("fetching arXiv…")
    ax, d2, fallback = fetch_arxiv(cfg["arxiv"], cutoff, st["max_arxiv"])
    items += ax; dead += d2
    print(f"  {len(ax)} papers" + (f" (fallback: {fallback[0]})" if fallback else ""))

    print("fetching via Google News…")
    gn, d5 = fetch_gnews(cfg.get("gnews", []), now, st["lookback_days"])
    items += gn; dead += d5
    print(f"  {len(gn)} items")

    print("fetching Federal Register…")
    fr, d6 = fetch_federal_register(cfg.get("federal_register", []), st["lookback_days"])
    items += fr; dead += d6
    print(f"  {len(fr)} documents")

    print("running private extensions…")
    px, d9, px_note = run_private_extensions(_PRIVATE_EXT, _cfg_all, st["lookback_days"], token)
    items += px; dead += d9
    print(f"  {px_note}")

    print("fetching openFDA device authorisations…")
    of, d7 = fetch_openfda(cfg.get("openfda"), st["lookback_days"])
    items += of; dead += d7
    print(f"  {len(of)} authorisations")
    # FDA's own list of AI-enabled devices, for the Analysis panel and the Briefing line only: never feed items
    _fda_rows = fetch_fda_list() if cfg.get("openfda") else None

    print("fetching ClinicalTrials.gov…")
    ct, d8 = fetch_ctgov(cfg.get("ctgov", []), st["lookback_days"])
    items += ct; dead += d8
    print(f"  {len(ct)} trials")

    print("fetching PubMed…")
    pm, d4 = fetch_pubmed(cfg.get("pubmed", []), st["lookback_days"])
    items += pm; dead += d4
    print(f"  {len(pm)} papers")

    print("scraping non-RSS pages…")
    sc, d3 = fetch_scrape(cfg["scrape"])
    items += sc; dead += d3
    print(f"  {len(sc)} links")
    _rc = retrieval_counts()                          # counts only: the Actions log is public
    print(f"  retries: {_rc['retried']} source(s) asked again, {_rc['recovered']} recovered, {_rc['added_seconds']} s added")

    # AI / digital-health relevance gate — drop general non-AI items from broad feeds/queries
    # (regulator news, whole-journal HEOR, general CMS notices, site-scoped press). Sources that
    # are inherently AI (openFDA, arXiv, frontier newsletters, AI trial queries, NEJM AI) pass as-is.
    _pre = len(items)
    items = relevance_gate(items)
    # cap whole-feed sources (rss/gnews) AFTER filtering, so the slots hold relevant items
    _caps = {s["name"]: int(s.get("max_per_feed", st["max_per_feed"]))
             for grp in ("rss", "gnews") for s in cfg.get(grp, [])}
    items = apply_source_caps(items, _caps)
    items = apply_classification_refiners(items, trace=True)   # trace → boundary-review queue
    print(f"  relevance gate: {len(items)}/{_pre} items are AI / digital-health (capped per source)")

    # de-dupe by exact URL, then collapse near-duplicate stories (same event, many outlets)
    uniq = {i["id"]: i for i in items}
    items = list(uniq.values())
    items = collapse_near_duplicates(items)
    items = collapse_event_clusters(items)   # merge synonym-worded duplicates of a known event (e.g. MHRA AVT)
    items = link_native_items(items)         # G4: news reports of a native CMS decision link to it
    items = validate_or_abort(items)   # QA gate: drop unusable items; abort on systemic corruption
    items = tag_topics(items)   # attach Follow-topic slugs to each item
    # 2.80: relevance gate. Adjacent AI (health without AI, AI without health, basic biology) is not published: it is
    # in no page, count, featured slot, RSS feed or export. It stays in the private detection log (all_items below).
    # 2.84: a journal or preprint item held by its title only: look up its abstract (cached by DOI) before the gate
    cache, cache_sha = load_cache(token)
    _ab = attach_abstracts(items, cache)
    print(f"  abstract lookup: {_ab['found']} of {_ab['candidates']} title-only item(s) found an abstract")
    items, adjacent = split_adjacent(items)
    print(f"  relevance: {len(adjacent)} adjacent item(s) not published")
    items = assign_event_clusters(items)   # 2.72: group reports of the same development (nothing dropped)
    assign_event_clusters(adjacent)
    all_items = items + adjacent
    # HEOR lens removed: it was LLM-generated, which conflicts with the site's
    # deterministic, no-model positioning. Cache retained only for the "seen" timestamp.
    now = datetime.now(timezone.utc)
    for i in all_items:
        cache[i["id"]] = {"seen": cache.get(i["id"], {}).get("seen", now.isoformat())}
    fda_panel = fda_list_panel(*_fda_rows, cache) if _fda_rows else None
    print("  FDA list of AI-enabled devices: " + (f"latest update {fda_panel['list_date'] or 'not known'}, {fda_panel['n']} device(s) added"
          if fda_panel and fda_panel["ok"] else "not read"))
    save_cache(cache, token, cache_sha)

    # Optional private-only panel; the public engine ships stubs (returns None) so nothing renders.
    cov_pub = load_coverage_public()
    have_cov = bool(cov_pub)   # disabled panel → always None → False

    # source health counts published items, as the validator recounts them (B01/B04): a source whose new items are
    # all Adjacent AI had no new published items, as with an item the fetch-time relevance gate drops (2.80)
    health = diagnostics(items, cfg, dead, fallback, qa_dropped=dict(_QA_DROPPED_BY_SRC))

    o = overview_stats(items)
    o["fda_list"] = fda_panel
    # Editor's take removed: an LLM-written banner conflicts with the site's
    # deterministic, reproducible, no-model positioning. Home leads with rule-based
    # Key insights and the priority digest instead.
    take = ""

    # K3: backfill (new source's first build / published >14 days before first detection) — read the feed-log
    # once, before this build's rows are added; trend comparisons and the "new" count leave these items out
    _fl = (None, None)
    try:
        _fl = read_feed_log(token)
        mark_backfill(all_items, _fl[0], now.strftime("%Y-%m-%d"))
    except Exception as e:
        print(f"  backfill: not marked ({type(e).__name__})", file=sys.stderr)
        _fl = None
    print(f"  backfill: {sum(1 for i in items if i.get('backfill'))} item(s) "
          f"(new source {sum(1 for i in items if i.get('backfill') == 'new_source')}, "
          f"published >{BACKFILL_DAYS} days before detection "
          f"{sum(1 for i in items if i.get('backfill') == 'published_before_detection')})")
    row, history = log_history(items, cfg.get("trend_terms", []), token, health, o,
                               built_iso=now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    print(f"  history: {row['total']} items logged for {row['date']} ({len(history)} builds on record)")
    _s = {}
    try:                                     # item-level detection log — never blocks the build
        _s = log_detections(all_items, token, preloaded=_fl)   # 2.80: Adjacent AI stays in the private log
        print(f"  detection log: +{_s['new']} new (+{_s['new_backfill']} backfill), {_s['reclassified']} reclassified")
    except Exception as e:
        print(f"  detection log: skipped ({type(e).__name__})", file=sys.stderr)
        # an exception here also loses the day's rows — make it as loud as a failed write (A-25)
        _s = {"write_ok": False if token else None, "write_error": f"exception: {type(e).__name__}",
              "write_attempts": 0}
        if token:
            ci_annotate("error", "Detection log write FAILED", f"log_detections raised {type(e).__name__}")

    _cov_rows, _cov_summary = write_coverage(cfg, health, history, now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                             now.strftime("%d %b %Y %H:%M UTC"))
    global LINK_CHECK
    try:                                     # the weekly link check's counts (private); never blocks the build
        _lc, _ = private_get("link-check.json", token) if token else (None, None)
        LINK_CHECK = json.loads(_lc) if _lc else None
    except Exception as e:
        print(f"  link check: not read ({type(e).__name__})", file=sys.stderr)
    home_html, analysis_extra = overview_html(items, cov_pub, o, history, take, cov_summary=_cov_summary, health=health,
                                              built_at=now)
    render(items, cfg["hubs"], dead, now.strftime("%d %b %Y %H:%M UTC"),
           home_html, coverage_public_html(cov_pub), trends_html(items, history),
           health=health, o=o, history=history, show_coverage=have_cov,
           analysis_extra=analysis_extra, n_jurisdictions=coverage_jurisdiction_count(_cov_summary),
           built_iso=now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    write_rss(items)
    write_fonts()
    write_sitemap(write_reports(now.strftime("%Y-%m-%dT%H:%M:%SZ")))
    write_topic_feeds(items)
    write_manifest(items, health, feed_log=_s, built_iso=now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    write_export(items, built_iso=now.strftime("%Y-%m-%dT%H:%M:%SZ"))   # docs/data/feed-latest.{json,csv} — programmatic access to this build rule is in
    write_fda_list_csv(fda_panel)

    # ---- post-build validation (deterministic, non-blocking) ----------------------------------
    # A second, independent pass over the SAME items + figures the pages show: recompute every Home /
    # Evidence / Analysis number, and re-run every scope/consistency check we have hit in production.
    # It NEVER blocks publication — it writes a report + status the workflow emails on when issues show.
    try:
        import validate_build
        _rendered = read_rendered_pages()          # 2026-12-16: all five pages, in tab order
        _vmeta = {"generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "taxonomy_version": TAXONOMY_VERSION, "n_items": len(items),
                  "build_ts": now, "docs_dir": str(DOCS), "feed_log": _s, "coverage_rows": _cov_rows,
                  "record_urls": record_urls(_fl[0] if _fl else None),
                  "check_links": os.environ.get("VALIDATE_LINKS", "1") == "1",
                  "accuracy_stats": fresh_accuracy_stats()}
        _report = validate_build.run_validation(items, o, health, _vmeta, sys.modules[__name__],
                                                rendered_html=_rendered)
        # Detailed report (may name items) stays uncommitted — it is only the email body.
        (ROOT / "validation_report.md").write_text(_report.to_markdown(), encoding="utf-8")
        (ROOT / "validation_report.html").write_text(_report.to_html(), encoding="utf-8")
        (ROOT / "validation_status.json").write_text(json.dumps(_report.status_dict(), indent=2), encoding="utf-8")
        # Public, item-free summary (counts + codes) — committed so each build's QA result is observable.
        (DOCS / "validation.json").write_text(json.dumps(_report.status_dict(), indent=2), encoding="utf-8")
        print("  " + _report.console_summary())
        for _i in _report.errors[:8]:
            ci_annotate("warning", "Validation", f"[{_i.page}] {_i.title} ({_i.code})")

        # ---- opt-in self-test (VALIDATE_SELFTEST=<code>) --------------------------------------
        # Proves the alarm path end-to-end on demand. It runs validation on a COPY with one synthetic
        # defect injected and asserts EXACTLY the expected code fires. INVARIANT: it never touches the
        # published dataset, rendered feed, or docs/validation.json — only the (uncommitted) EMAIL
        # artifacts are repointed at the self-test report, so you get a demonstrative failing email while
        # the real build publishes clean. If the validator fails to catch the injected defect, that is a
        # genuine regression: we exit non-zero so CI goes red and withholds the publish.
        _st = os.environ.get("VALIDATE_SELFTEST", "").strip()
        if _st:
            _sreport, _detected, _delta, _expected = validate_build.run_selftest(
                items, o, health, dict(_vmeta), sys.modules[__name__], rendered_html=_rendered,
                expected_code=_st)
            _sd = _sreport.status_dict()
            _sd["selftest"] = True
            _sd["selftest_expected"] = _expected
            _sd["selftest_detected"] = _detected
            _sd["selftest_delta"] = sorted(_delta)
            # repoint ONLY the email artifacts; docs/validation.json above stays the REAL clean result
            (ROOT / "validation_report.md").write_text(_sreport.to_markdown(), encoding="utf-8")
            (ROOT / "validation_report.html").write_text(_sreport.to_html(), encoding="utf-8")
            (ROOT / "validation_status.json").write_text(json.dumps(_sd, indent=2), encoding="utf-8")
            print(f"  SELF-TEST: expected={_expected} detected={_detected} delta={sorted(_delta)}")
            if not _detected:
                ci_annotate("error", "Validator self-test FAILED", f"injecting {_expected} did not add exactly "
                      f"that code (delta={sorted(_delta)}) — the validator may be broken; withholding publish")
                sys.exit(1)
    except SystemExit:
        raise
    except Exception as _e:   # a validator bug must never take down a good build
        print(f"! validation harness error: {type(_e).__name__}: {_e}", file=sys.stderr)

    # output guard: the page and feed must be well-formed before this run is allowed to
    # publish. A non-zero exit here makes CI skip the commit, so the previous site stays.
    idx = DOCS / "index.html"
    if not idx.exists() or idx.stat().st_size < 5000:
        ci_annotate("error", "Bad output", "index.html missing or too small — aborting publish")
        sys.exit(1)
    try:
        import xml.dom.minidom as _md
        _md.parseString((DOCS / "feed.xml").read_text(encoding="utf-8"))
    except Exception as e:
        ci_annotate("error", "Bad feed", f"feed.xml is not well-formed XML ({type(e).__name__}) — aborting publish")
        sys.exit(1)

    print(f"\n✓ docs/index.html — {len(items)} items")
    if dead:
        print(f"! {len(dead)} feed(s) failed (detail in the private build history)")


if __name__ == "__main__":
    main()
# build engine — end of file
