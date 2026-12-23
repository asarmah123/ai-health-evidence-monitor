#!/usr/bin/env python3
"""
Golden regression tests — freeze the deterministic engine against silent rule drift.

The whole product rests on one promise: identical inputs always produce identical
output, so history stays comparable over time. These tests run the real ranking,
deduplication, classification and history functions over a fixed fixture set and
assert byte-for-byte on the results. If a rule changes (a ranking weight, a topic
predicate, a taxonomy label), a test here fails — forcing a conscious re-freeze of
the baseline below and a bump of TAXONOMY_VERSION, rather than a quiet reclassification
of the past.

Run:  python tests/test_golden.py          (standalone; exit 1 on failure)
  or: pytest tests/test_golden.py

No network, no packages: external deps are stubbed, and only pure functions are called.
Fixture dates are far in the past so the recency bonus is zero — ranking is therefore
date-independent and these tests give the same result on any day.
"""
import io
import os
import sys
from contextlib import redirect_stdout
import tempfile
import types
import importlib.util
from pathlib import Path

# Tests must never raise GitHub annotations in the CI log: build.ci_annotate prints a plain line with this set
# (pytest and the standalone runner both import this module first; the real build step never sets it).
os.environ.setdefault("HEOR_NO_CI_ANNOTATIONS", "1")

# --- import build.py with external deps stubbed (pure functions only) ---------
for _name in ("feedparser", "requests", "yaml"):
    sys.modules.setdefault(_name, types.ModuleType(_name))
_bs4 = types.ModuleType("bs4")
_bs4.BeautifulSoup = object
sys.modules.setdefault("bs4", _bs4)

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))   # so `import validate_build` (repo-root module) resolves in tests
_spec = importlib.util.spec_from_file_location("build", _ROOT / "build.py")
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)
_REAL_PRIVATE_PUT = build.private_put   # some tests stub build.private_put without restoring it

# --- frozen fixtures ----------------------------------------------------------
# One representative item per lifecycle stage, plus a near-duplicate pair (g6/g7).
# Dates are far past → no recency component → deterministic ranking on any day.
_D = "2020-01-01"
FIXTURES = [
    {"id": "g1", "source": "FDA — AI device authorisations", "layer": "regulation",
     "url": "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpmn/pmn.cfm?ID=K990001",
     "title": "FDA 510(k) cleared: OncoDetect AI for tumour imaging",
     "summary": "Applicant · Acme Health Inc", "tier": "monthly", "date": _D},
    {"id": "g2", "source": "CMS — coverage & payment notices", "layer": "access",
     "url": "https://www.federalregister.gov/documents/2026/01/01/cms-ntap",
     "title": "Medicare NTAP add-on payment for AI cardiology tool",
     "summary": "coverage decision; CPT coding update", "tier": "daily", "date": _D},
    {"id": "g3", "source": "ClinicalTrials.gov", "layer": "clinical",
     "url": "https://clinicaltrials.gov/study/NCT00000001",
     "title": "AI triage tool randomised trial",
     "summary": "Sponsor · Phase 3 · primary endpoint: cost-effectiveness and length of stay",
     "tier": "weekly", "date": _D},
    {"id": "g4", "source": "PubMed — AI health economics", "layer": "heor",
     "url": "https://pubmed.ncbi.nlm.nih.gov/00000001/",
     "title": "Cost-effectiveness of AI screening",
     "summary": "health technology assessment; systematic review", "tier": "weekly", "date": _D},
    {"id": "g5", "source": "arXiv (cs.AI)", "layer": "research",
     "url": "https://arxiv.org/abs/2401.00001",
     "title": "A foundation model for medical imaging",
     "summary": "large language model for radiology", "tier": "daily", "date": _D},
    {"id": "g6", "source": "STAT News", "layer": "industry",
     "url": "https://www.statnews.com/2026/01/01/tempus-raise",
     "title": "Tempus AI raises $200M for oncology diagnostics",
     "summary": "funding round", "tier": "daily", "date": _D},
    {"id": "g7", "source": "Endpoints News", "layer": "industry",
     "url": "https://endpts.com/tempus-raise-platform",
     "title": "Tempus AI raises $200M for oncology diagnostics platform",
     "summary": "series funding round", "tier": "daily", "date": _D},
]


def _clone():
    return [dict(i) for i in FIXTURES]


def _pipeline():
    """Collapse → QA gate → topic-tag, as in the real build. Returns (items, o)."""
    items = build.collapse_near_duplicates(_clone())
    items = build.validate_or_abort(items)
    build.tag_topics(items)
    return items, build.overview_stats(items)


# --- golden baselines (regenerate consciously if a rule intentionally changes) -
GOLDEN_SCORES = {"g1": 10, "g2": 8, "g3": 2, "g4": 1, "g5": 1, "g6": 1, "g7": 1}  # g2: +1 formal payer/coverage decision (2.19); g3: trial registration -1, was +1 (2.80); g3, g4: no registry text or abstract held, title only -1 (2.84)
GOLDEN_COLLAPSE_IDS = ["g1", "g2", "g3", "g4", "g5", "g7"]  # g6 merged into g7
GOLDEN_KEPT_DUP_TITLE = "Tempus AI raises $200M for oncology diagnostics platform"
GOLDEN_RANK_ORDER = ["g1", "g2", "g3", "g4", "g5", "g7"]
GOLDEN_TOP_STORY = ("Device authorisations", "g1")
GOLDEN_TOPICS = {
    "g1": ["fda-ai-authorisations", "regulatory-activity", "oncology-ai", "radiology-imaging-ai"],
    "g2": ["cms-coverage", "ntap-activity", "cpt-coding", "reimbursement-coverage", "cardiology-ai"],
    "g3": ["ai-clinical-studies", "economic-endpoint-trials"],
    "g4": ["hta-value-evidence"],
    "g5": ["ai-research", "radiology-imaging-ai"],
    "g7": ["oncology-ai"],
}
GOLDEN_LAYERS = {"research": 1, "clinical": 1, "regulation": 1, "heor": 1, "access": 1, "industry": 1}
GOLDEN_REGIONS = {"North America": 2}
GOLDEN_CLINICAL = {"Radiology & imaging": 2, "Oncology": 2, "Cardiology": 1}
GOLDEN_BODIES = {"FDA": 1, "CMS": 1}


# --- tests --------------------------------------------------------------------
def test_rank_scores():
    """Ranking weights are frozen — a changed weight shifts a score here."""
    for i in _clone():
        s, _ = build.rank_score(i)
        assert s == GOLDEN_SCORES[i["id"]], f"{i['id']} score {s} != {GOLDEN_SCORES[i['id']]}"


def test_near_duplicate_collapse():
    """The same story from two outlets collapses to one; the fuller title is kept."""
    collapsed = build.collapse_near_duplicates(_clone())
    assert [i["id"] for i in collapsed] == GOLDEN_COLLAPSE_IDS
    kept = [i["title"] for i in collapsed if i["id"] == "g7"]
    assert kept == [GOLDEN_KEPT_DUP_TITLE]


def test_ranking_order():
    """Overall ordering by score is stable and date-independent."""
    items, _ = _pipeline()
    order = [i["id"] for i in sorted(items, key=lambda i: -build.rank_score(i)[0])]
    assert order == GOLDEN_RANK_ORDER, f"{order} != {GOLDEN_RANK_ORDER}"


def test_top_story():
    """The featured story is selected by rule (device authorisation first)."""
    _, o = _pipeline()
    why, item = build._digest(o)[0]
    assert (why, item["id"]) == GOLDEN_TOP_STORY


def test_topic_tagging():
    """Every Follow-topic predicate assigns the same slugs to the same items."""
    items, _ = _pipeline()
    got = {i["id"]: i.get("topics", []) for i in items}
    for iid, slugs in GOLDEN_TOPICS.items():
        assert got[iid] == slugs, f"{iid}: {got[iid]} != {slugs}"


def test_stage_and_breakdown_counts():
    """Stage, region, clinical-area and body counts partition the build as frozen."""
    items, o = _pipeline()
    assert o["layers"] == GOLDEN_LAYERS
    assert dict(o["macro"]) == GOLDEN_REGIONS
    assert dict(o["focus"]) == GOLDEN_CLINICAL
    bodies = build.flat_bodies(o["bodies"])
    assert bodies == GOLDEN_BODIES


def test_export_schema():
    """The CSV/JSON export contract is frozen: fixed columns, self-describing JSON,
    and 'date unknown' preserved as empty (never guessed) — downstream consumers rely on it."""
    import tempfile, json, csv, io
    from pathlib import Path
    cols = ["id", "title", "url", "source", "publisher_url", "via_gnews", "feed", "source_type", "stage",
            "evidence_type", "evidence_strength", "evidence_maturity", "healthcare_relevance", "ai_modality",
            "decision_type", "payer_type", "region", "country", "date", "score", "topics",
            "subclass",   # 2026-12-01 (A-16): additive, appended last — existing columns/positions unchanged
            "materiality",   # 2026-12-08 (taxonomy 2.63): additive, appended last
            "source_ref",    # 2026-12-08 (G4), renamed 2026-12-11: the official item a news report links to
            "cluster_id",   # 2026-12-14 (2.72): event clusters; is_primary was removed 2026-12-23 (cluster_lead)
            "build_id", "generated_at",   # 2026-12-17: the build each row was published in, appended last
            "cluster_lead", "source_role", "link_status",   # 2026-12-17: provenance, appended last
            "parent_doc", "parent_doc_id",                  # 2.76: the official instrument of a provision
            "study_design", "design_source", "design_tags", "heor_subtype",   # 2.77
            "record_status",   # 2.78
            "relevance_basis"]   # 2.81
    items = [
        {"id": "e1", "title": "FDA cleared AI", "url": "https://accessdata.fda.gov/K1",
         "source": "FDA — AI device authorisations", "layer": "regulation", "date": "2026-07-20",
         "topics": ["fda-ai-authorisations", "oncology-ai"], "score": 10,
         "region": "North America", "country": "United States", "stype": "Regulator",
         "etype": "Regulatory guidance", "strength": "Policy signal", "relevance": "Direct clinical",
         "modality": "Imaging AI"},
        {"id": "e2", "title": "NICE recommendation", "url": "https://www.nice.org.uk/n1",
         "source": "NICE — News", "layer": "access", "date": "",  # date unknown
         "topics": ["nice-evaluations"], "score": 6, "region": "Europe",
         "country": "United Kingdom", "stype": "HTA / payer"},
    ]
    tmp = Path(tempfile.mkdtemp())
    orig_docs = build.DOCS
    try:
        build.DOCS = tmp
        build.write_export(items)
        payload = json.loads((tmp / "data" / "feed-latest.json").read_text())
        assert payload["fields"] == cols
        assert payload["count"] == 2 and payload["taxonomy_version"] == build.TAXONOMY_VERSION
        assert payload["items"][1]["date"] == ""          # unknown date preserved, not guessed
        assert payload["items"][0]["topics"] == "fda-ai-authorisations;oncology-ai"
        assert payload["items"][0]["evidence_type"] == "Regulatory guidance"
        assert payload["items"][1]["evidence_strength"] == "Policy signal"   # derived when absent
        rows = list(csv.DictReader(
            (tmp / "data" / "feed-latest.csv").read_text(encoding="utf-8-sig").splitlines()))
        assert list(rows[0].keys()) == cols and len(rows) == 2
    finally:
        build.DOCS = orig_docs


def test_term_counting_word_boundary():
    """Trend terms count with a leading word boundary (taxonomy 1.2): 'agent' counts
    agent/agents/agentic but NOT 'reagent'; embedded substrings don't inflate the count."""
    build.private_put = lambda *a, **k: True
    items = [
        {"id": "t1", "source": "arXiv", "layer": "research", "url": "https://arxiv.org/abs/1",
         "title": "An agentic AI agent coordinates multiple agents", "summary": ""},
        {"id": "t2", "source": "PubMed — AI × HTA/HEOR", "layer": "clinical", "url": "https://pubmed.ncbi.nlm.nih.gov/2/",
         "title": "Diagnostic reagent assay", "summary": "reagents prepared"},
    ]
    build.validate_or_abort(items)
    row, _ = build.log_history(items, ["agent", "bias"], token=None,
                              health={"contributing": 2, "expected": 2, "zero_steady": [], "failed": [], "undated": 0})
    assert row["terms"]["agent"] == 3, f"agent counted {row['terms']['agent']} (want 3: agentic/agent/agents, not reagent)"
    assert row["terms"]["bias"] == 0, f"bias counted {row['terms']['bias']} (no 'bias' word present)"


def test_geo_and_body_classification():
    """Freeze the geo + body rules added with the source expansion (taxonomy 1.1):
    LATAM resolves to Latin America, new European bodies map correctly, and the NoMA
    word-boundary guard doesn't misfire on oncology terms like 'melanoma'."""
    # These are Google-News discovery items (url = news.google.com): the named body (ANVISA, CONITEC,
    # Zorginstituut) is the SUBJECT of the story, not the source, so provenance source_type is 'Other'
    # (a gnews redirect is never a primary body — see test_gnews_never_typed_as_primary_body). The geo
    # rules below (country + macro-region) are what this test freezes and are unaffected.
    cases = [
        # source, layer, title, expected country, expected region, expected source_type (gnews → Other)
        ("LATAM — device authorisation (ANVISA / COFEPRIS)", "regulation",
         "ANVISA approves AI ECG device in Brazil", "Brazil", "Latin America", "Other"),
        ("LATAM — HTA & coverage (CONITEC)", "access",
         "CONITEC recommends coverage of AI screening", "Brazil", "Latin America", "Other"),
        ("LATAM — device authorisation (ANVISA / COFEPRIS)", "regulation",
         "COFEPRIS authorises AI software in Mexico", "Mexico", "Latin America", "Other"),
        ("Netherlands — Zorginstituut", "access",
         "Zorginstituut assesses AI diagnostic", "Netherlands", "Europe", "Other"),
    ]
    for src, layer, title, country, region, stype in cases:
        i = {"source": src, "layer": layer, "title": title, "summary": "", "url": "https://news.google.com/x"}
        assert build.country_of(i) == country, f"{title}: country {build.country_of(i)} != {country}"
        assert build.MACRO.get(country) == region, f"{country} region != {region}"
        assert build.source_type(i) == stype, f"{title}: source_type {build.source_type(i)} != {stype}"
    # NoMA (Norway) must not be tagged from oncology text
    mel = {"source": "AI/ML intervention trials", "layer": "clinical",
           "title": "AI for melanoma detection", "summary": "oncology", "url": "https://clinicaltrials.gov/x"}
    assert build.country_of(mel) is None
    bc = build._body_role_counts([mel])
    assert all(name != "NoMA" for role in bc.values() for name, _ in role)


def test_ai_relevance_filter():
    """Native feeds are gated for AI/digital-health relevance: real AI/digital items pass;
    clearly non-AI items (appointments, drug approvals, epidemiology, generic notices) drop."""
    keep = [
        "MHRA calls for regulation of AI in healthcare",
        "Deep-learning model detects atrial fibrillation on ECG",
        "FDA clears AI-enabled triage software",
        "DiGA listing for a prescription digital therapeutic",
        "Machine learning predicts hospital readmission",
        "Autonomous computer-aided detection cleared for colonoscopy",
        "MHRA clarifies regulatory status of ambient voice technologies in the NHS",
        "CMS proposes payment frameworks for software as a medical service",
        "Digital twins for chronic disease management",
    ]
    drop = [
        "EMA appoints new Deputy Executive Director and Head of Veterinary Medicines",
        "Thousands of patients to benefit from new daily pill for heart condition",
        "Global economic burden of depression in 154 countries",
        "Field Safety Notices: 29 June to 03 July 2026",
        "New leadership team appointments",
        "New lung preservation machine could make donor lungs available",
    ]
    for t in keep:
        assert build.ai_or_digital(t), f"should KEEP: {t}"
    for t in drop:
        assert not build.ai_or_digital(t), f"should DROP: {t}"


from contextlib import contextmanager as _cm


@_cm
def _roles(**roles):
    """Install a stub source-role map (as the optional private extension would) for the duration of a test."""
    saved = dict(build._SOURCE_ROLES)
    build.set_source_roles(roles)
    try:
        yield
    finally:
        build._SOURCE_ROLES.clear()
        build._SOURCE_ROLES.update(saved)


# 2026-12-11 (taxonomy 2.70): relevance misses from the detection log. Fixture: public title, publisher and date; the
# summary is a short synthetic stand-in carrying only the feature the rule reads.
_REL_MISSES = [
    {"title": "Machine-learning-guided carbon quantum dots for next-generation sunscreens: from structure-property "
              "engineering to safe and sustainable photoprotection.", "source": "PubMed", "date": "2026-12-08",
     "url": "https://pubmed.ncbi.nlm.nih.gov/43157490/", "layer": "clinical",
     "summary": "Review of UV filters, skin irritation and clinically effective photoprotection; machine learning "
                "guides nanoparticle design."},
    {"title": "Low-Density Lipoprotein Cholesterol (LDL-C) Goal Achievement in Patients on Lipid-Lowering Therapy in "
              "the Middle East", "source": "ClinicalTrials.gov", "date": "2026-12-09",
     "url": "https://clinicaltrials.gov/study/NCT07981844", "layer": "clinical",
     "sponsor": "Example Research and Artificial Intelligence Group",
     "summary": "Example Research and Artificial Intelligence Group · NOT_YET_RECRUITING — primary endpoint: "
                "Proportion of participants with LDL-C below the risk-based goal"},
    {"title": "Momentic builds software tests that adapt as products change", "source": "OpenAI", "date": "2026-12-02",
     "url": "https://openai.com/business/customer-stories/momentic", "layer": "industry",
     "summary": "AI agents test workflows, bug-bash apps, diagnose failures, and more, freeing engineers to build."},
    {"title": "Generating Impact for SDG3: Proceedings of the Fifth Annual Scientific Conference of St. Francis "
              "University College of Health and Allied Sciences, 2026.", "source": "PubMed", "date": "2026-12-07",
     "url": "https://pubmed.ncbi.nlm.nih.gov/43151764/", "layer": "clinical",
     "summary": "Digital health and AI offer new opportunities; the annual scientific "
                "conference was held in June 2026."},
]
_REL_KEEP = [
    {"title": "Deep learning detection of melanoma on dermoscopy images", "source": "PubMed", "date": "2026-12-08",
     "url": "https://pubmed.ncbi.nlm.nih.gov/1/", "layer": "clinical", "summary": "skin cancer diagnosis"},
    {"title": "AI-guided lipid management after myocardial infarction", "source": "ClinicalTrials.gov",
     "date": "2026-12-09", "url": "https://clinicaltrials.gov/study/NCT0", "layer": "clinical",
     "sponsor": "Example Research and Artificial Intelligence Group",
     "summary": "Example Research and Artificial Intelligence Group · RECRUITING — primary endpoint: LDL-C"},
    {"title": "A machine learning model to diagnose sepsis earlier", "source": "OpenAI", "date": "2026-12-02",
     "url": "https://openai.com/index/sepsis", "layer": "industry", "summary": "hospital patients"},
    {"title": "Cost-effectiveness of an AI triage tool: a conference abstract analysis", "source": "PubMed",
     "date": "2026-12-07", "url": "https://pubmed.ncbi.nlm.nih.gov/2/", "layer": "heor", "summary": "health economics"},
]


def test_relevance_misses_are_dropped_by_narrow_rules():
    kept = {i["title"] for i in build.relevance_gate([dict(i) for i in _REL_MISSES + _REL_KEEP])}
    for i in _REL_MISSES:
        assert i["title"] not in kept, i["title"]
    for i in _REL_KEEP:
        assert i["title"] in kept, i["title"]
    assert build.TAXONOMY_VERSION in ("2.70", "2.71", "2.72", "2.73", "2.74", "2.75", "2.76", "2.77", "2.78", "2.79", "2.80", "2.81", "2.82", "2.83", "2.84", "2.85", "2.86", "2.87")


def test_relevance_gate():
    """The global gate keeps inherently-AI sources even without a keyword (device names,
    journal titles), and drops non-AI items from broad, non-AI-scoped sources. A trial query that is not
    marked inherently AI must carry an AI keyword."""
    items = [
        {"source": "FDA — AI device authorisations", "layer": "regulation", "title": "OmniScan 3000", "summary": ""},
        {"source": "NEJM AI", "layer": "clinical", "title": "Detecting sepsis earlier", "summary": ""},
        {"source": "arXiv", "layer": "research", "title": "Foundation model for sepsis detection", "summary": ""},
        {"source": "Trial query (test)", "layer": "clinical", "title": "AI triage RCT for chest pain", "summary": ""},
        {"source": "PubMed — AI query (test)", "layer": "heor", "title": "Predictors of atrial fibrillation recurrence after ablation", "summary": ""},
        {"source": "CMS — coverage & payment notices", "layer": "access",
         "title": "Medicare Program; Prospective Payment System for Skilled Nursing Facilities", "summary": ""},
        {"source": "Value in Health", "layer": "heor", "title": "Cost-effectiveness of statins", "summary": ""},
        {"source": "Value in Health", "layer": "heor", "title": "Cost-effectiveness of an AI triage tool", "summary": ""},
    ]
    with _roles(ai_native={"arXiv", "NEJM AI", "PubMed — AI query (test)"}):
        kept = {i["title"] for i in build.relevance_gate(items)}
    assert {"OmniScan 3000", "Detecting sepsis earlier", "Foundation model for sepsis detection",
            "AI triage RCT for chest pain", "Predictors of atrial fibrillation recurrence after ablation",
            "Cost-effectiveness of an AI triage tool"} <= kept
    assert "Medicare Program; Prospective Payment System for Skilled Nursing Facilities" not in kept
    assert "Cost-effectiveness of statins" not in kept


def test_admin_notices_dropped():
    """Corrections / retractions / errata / replies are administrative — dropped, never counted as
    evidence. Real studies (even with 'foundation model' etc.) are kept."""
    items = [
        {"source": "npj Digital Medicine", "layer": "clinical", "url": "https://x/1",
         "title": "Author Correction: Digital biomarkers for brain health", "summary": ""},
        {"source": "Value in Health", "layer": "heor", "url": "https://x/2",
         "title": "Retraction notice to Integrating Generative AI Into Evidence Synthesis", "summary": ""},
        {"source": "npj Digital Medicine", "layer": "clinical", "url": "https://x/3",
         "title": "Reply to: Clinician engagement modifies AI-enabled ECG screening", "summary": ""},
        {"source": "Nature Medicine", "layer": "clinical", "url": "https://x/4",
         "title": "End-to-end multimodal pathology foundation model", "summary": ""},
    ]
    kept = {i["title"] for i in build.relevance_gate(items)}
    assert "End-to-end multimodal pathology foundation model" in kept   # real study kept
    assert all(("correction" not in t.lower() and "retraction" not in t.lower()
                and "reply to" not in t.lower()) for t in kept)         # admin notices gone


def test_out_of_scope_dropped():
    """Veterinary / agriculture / plant-science papers from broad PubMed AI queries are dropped;
    human-health clinical papers are kept."""
    items = [
        {"source": "PubMed — AI × HTA/HEOR", "layer": "clinical", "url": "https://x/1",
         "title": "Transcription Factors Regulating Nutrient Uptake in Plants Exposed to Abiotic Stress", "summary": ""},
        {"source": "PubMed — AI × HTA/HEOR", "layer": "clinical", "url": "https://x/2",
         "title": "A decision support framework for early prediction of milk yield in dairy cows", "summary": ""},
        {"source": "PubMed — AI × HTA/HEOR", "layer": "clinical", "url": "https://x/3",
         "title": "Silicon and beneficial microorganisms enhance plant abiotic stress tolerance via rhizosphere", "summary": ""},
        {"source": "NEJM AI", "layer": "clinical", "url": "https://x/4",
         "title": "Machine learning clinical decision support reduces inpatient lab utilization", "summary": ""},
    ]
    kept = {i["title"][:20] for i in build.relevance_gate(items)}
    assert "Machine learning cli" in kept                    # human-health study kept
    assert all("plant" not in t.lower() and "dairy" not in t.lower()
               and "transcription" not in t.lower() for t in kept)   # out-of-scope gone


def test_commentary_scholarship():
    """Bibliometric, education and framework/opinion papers are tagged Commentary, not Journal study."""
    for title in ("A bibliometric analysis of machine learning in ADHD diagnosis",
                  "Advancing Radiology Education with AI: Curriculum Planning and Evaluation",
                  "Virtual simulation in medical education: a review",
                  "Artificial Intelligence and the Financialization of Medical Knowledge",
                  "The iPatient Meets the iDoctor",
                  "Towards a framework for implementing artificial intelligence in clinical medicine"):
        etype, strength = build.classify_evidence(
            {"title": title, "summary": "", "layer": "clinical", "stype": "Journal / evidence"})
        assert (etype, strength) == ("Commentary", "Commentary"), title


def test_inclusion_rule_nonprimary():
    """Opinion/adoption items → Commentary; narrative field-summaries → Review/Secondary — so the
    default Primary-evidence view answers 'does it work in patients?'. Real studies stay Primary."""
    def et(title):
        return build.classify_evidence(
            {"title": title, "summary": "", "layer": "clinical", "stype": "Journal / evidence"})
    # opinion / perspective / adoption → Commentary
    for title in ("Global health suffers when corporate AI sovereigns reign",
                  "Going beyond algorithmic fairness in health care",
                  "Digital Health Adoption, eHealth Literacy, and Trust in AI Among Gen Z Students"):
        assert et(title) == ("Commentary", "Commentary"), title
    # narrative field-summary → Review / Secondary
    for title in ("Advancements in Cardiac Magnetic Resonance Imaging: Innovations, Challenges, and Future Directions",
                  "Toxicity reduction in nasopharyngeal carcinoma: from paradigm shift to integrated decision-making",
                  "Translating AI into clinical practice for GI endoscopy: current applications and future perspectives"):
        assert et(title) == ("Review", "Secondary evidence"), title
    # genuine clinical study stays Primary
    assert et("Diagnostic accuracy of a deep-learning tool for echocardiographic measurement") \
        == ("Journal study", "Primary evidence")


def test_geography_from_source():
    """National regulator/HTA/payer source names place items even when the headline omits the country;
    trade-press source names carry no country token, so those items stay unplaced."""
    assert build.country_of({"source": "Canada — CADTH & Health Canada",
                             "title": "New AI retinal imaging licence granted", "summary": ""}) == "Canada"
    assert build.country_of({"source": "US commercial payer AI coverage policies",
                             "title": "Aetna updates AI prior-authorization policy", "summary": ""}) == "United States"
    assert build.country_of({"source": "AI health funding programmes (ARPA-H / EU4Health / Horizon / NHS)",
                             "title": "Sonus ultrasound AI wins major ARPA-H award", "summary": ""}) == "United States"
    # trade press about a global topic → unplaced (no false geography)
    assert build.country_of({"source": "STAT — Health Tech",
                             "title": "Clinical chatbots are taking medicine by storm", "summary": ""}) is None


def test_errored_source_guard():
    """With FAIL_ON_DEGRADE set, a build where >30% of sources errored aborts (holds the last good
    build); a few flaky sources do not."""
    import os
    saved = os.environ.get("FAIL_ON_DEGRADE")
    os.environ["FAIL_ON_DEGRADE"] = "1"
    try:
        def health(nfail):
            return {"expected": 10, "contributing": 10 - nfail, "zero_steady": [], "quiet": [],
                    "undated": 0, "failed": [f"s{i}" for i in range(nfail)]}
        # 40% errored → abort
        aborted = False
        try:
            build._emit_ci_health(health(4))
        except SystemExit:
            aborted = True
        assert aborted, "should abort when 40% of sources errored"
        # 10% errored → no abort
        ok = True
        try:
            build._emit_ci_health(health(1))
        except SystemExit:
            ok = False
        assert ok, "should not abort on a single flaky source"
    finally:
        if saved is None:
            os.environ.pop("FAIL_ON_DEGRADE", None)
        else:
            os.environ["FAIL_ON_DEGRADE"] = saved


def test_funding_raise_context():
    """'raises' is a Funding round only with money/round context — not 'raise questions'."""
    def et(title):
        return build.classify_evidence({"title": title, "summary": "", "layer": "industry", "stype": "Industry press"})[0]
    assert et("AI misdiagnoses raise new liability questions for health systems") != "Funding round"
    assert et("Hippocratic AI raises $141M Series B to scale clinical agents") == "Funding round"
    assert et("Health startup raises Series A for AI triage") == "Funding round"


def test_adoption_attitude_commentary():
    """Adoption-attitude / AI-aversion studies are tagged Commentary, not primary clinical evidence."""
    et, strg = build.classify_evidence(
        {"title": "AI Aversion: Do People Trust and Accept Artificial Intelligence Risk Calculator Recommendations?",
         "summary": "", "layer": "clinical", "stype": "Journal / evidence"})
    assert (et, strg) == ("Commentary", "Commentary")


def test_csv_formula_injection_safe():
    """CSV export neutralises spreadsheet formula injection from third-party titles."""
    assert build._csv_safe("=HYPERLINK(\"http://evil\")").startswith("'=")
    assert build._csv_safe("+cmd|calc").startswith("'+")
    assert build._csv_safe("-2+3").startswith("'-")
    assert build._csv_safe("@SUM(A1)").startswith("'@")
    assert build._csv_safe("FDA clears AI tool") == "FDA clears AI tool"   # normal text untouched
    assert build._csv_safe(8) == "8"


def test_dedup_prefers_primary_url():
    """When the same story arrives via a Google-News redirect and a direct primary feed, the collapse
    keeps the primary link."""
    items = [
        {"id": "g", "title": "MHRA clarifies regulatory status of ambient voice technologies in the NHS",
         "url": "https://news.google.com/rss/articles/CBMxyz", "source": "MHRA (UK)", "layer": "regulation",
         "date": "2026-07-29", "summary": ""},
        {"id": "p", "title": "MHRA clarifies regulatory status of ambient voice technologies in the NHS",
         "url": "https://www.gov.uk/government/news/mhra-ambient-voice-technologies", "source": "MHRA — GOV.UK",
         "layer": "regulation", "date": "2026-07-29", "summary": ""},
    ]
    out = build.collapse_near_duplicates(items)
    assert len(out) == 1, [i["url"] for i in out]
    assert "news.google.com" not in out[0]["url"] and "gov.uk" in out[0]["url"], out[0]["url"]


def test_litigation_digest_bucket():
    """A coverage/regulatory court case is grouped under 'Legal / litigation', not 'Regulatory actions'."""
    o = {"clears": [], "econ": [],
         "reg": [{"id": "x1", "source": "CMS coverage determinations (NCD/LCD) — AI", "layer": "access",
                  "title": "Court Examines AI Discovery in Medicare Advantage Coverage Decision Case", "summary": ""}]}
    whys = {w for w, _ in build._digest(o)}
    assert "Legal / litigation" in whys
    assert "Regulatory actions" not in whys        # not double-counted / mis-framed
    assert "Legal / litigation" in build.WHY_TEXT and "Legal / litigation" in build.WHY_MATTERS


# --- prospective evidence corpus (feed-log schema 2) --------------------------
# A durable, item-level dataset: each item retained once with its contemporaneous classification
# and provenance; write-once + append-only. Every field is a classification label, not a determination.
import json as _json

_LOG_RECORD_FIELDS = {"schema", "id", "url", "title", "source", "date", "first_detected", "canonical_url",
                      "retrieved_at", "content_hash", "snapshot_ref", "historical_classification_available",
                      "first_classification", "classification_history"}


def _corpus_item(**over):
    """A fully-classified item as it exists when log_detections runs (fields already attached)."""
    base = {"id": "p1", "url": "https://www.cms.gov/ntap-ai-2026", "title": "Medicare NTAP for AI ECG tool",
            "source": "CMS — coverage & payment notices", "date": "2026-08-01",
            "summary": "coverage decision; cardiology", "layer": "access",
            "etype": "Regulatory guidance", "strength": "Policy signal", "relevance": "Direct clinical",
            "modality": "Predictive ML", "maturity": "HTA", "country": "United States",
            "region": "North America", "stype": "HTA / payer", "decision_type": "Coverage",
            "payer_type": "Public", "topics": ["cms-coverage", "ntap-activity"], "score": 8}
    base.update(over)
    return base


def test_persistent_record_schema():
    """A newly published item becomes a full schema-2 record: identity + THREE distinct dates
    (publication `date`, `first_detected`, `retrieved_at`) + provenance + a frozen first_classification
    that carries the monitor's full verdict (stage, modality, reimbursement_pathway, topics, score …)."""
    out, new, recl = build.build_detection_records("", [_corpus_item()], "2026-08-21", "2026-08-21T09:00:00Z")
    assert (new, recl) == (1, 0)
    rec = _json.loads(out.strip())
    assert rec["schema"] == build.SCHEMA_VERSION
    # six original top-level fields preserved (recall/timeliness consumers keep working)
    for k in ("id", "url", "title", "source", "date", "first_detected"):
        assert k in rec
    # three distinct dates
    assert rec["date"] == "2026-08-01" and rec["first_detected"] == "2026-08-21"
    assert rec["retrieved_at"] == "2026-08-21T09:00:00Z"
    assert rec["date"] != rec["first_detected"] != rec["retrieved_at"]
    # provenance
    assert rec["content_hash"] and rec["canonical_url"] == "https://www.cms.gov/ntap-ai-2026"
    assert rec["snapshot_ref"] is None            # the monitor anchors identity only; raw capture is out of scope
    # full contemporaneous classification, frozen and mirrored into history[0]
    assert rec["historical_classification_available"] is True
    fc = rec["first_classification"]
    assert fc["stage"] == "access" and fc["modality"] == "Predictive ML"
    assert fc["reimbursement_pathway"] == ["NTAP", "Reimbursement (general)"]  # per-item, from title+summary
    assert fc["clinical_area"] == ["Cardiology"] and fc["topics"] == ["cms-coverage", "ntap-activity"]
    assert fc["rank_score"] == 8 and fc["taxonomy_version"] == build.TAXONOMY_VERSION
    assert rec["classification_history"] == [fc]
    # without the optional extension the record holds identity, provenance and classification only
    assert set(rec) == _LOG_RECORD_FIELDS, sorted(set(rec) ^ _LOG_RECORD_FIELDS)


def test_legacy_record_preserved_not_fabricated():
    """A pre-schema (flat, 6-field) line is upgraded once to schema 2 but its classification is NOT
    invented: historical_classification_available:false, first_classification:None, history:[] —
    we never rerun today's classifier and mislabel it 'historical'. Original fields are preserved."""
    legacy = _json.dumps({"id": "old1", "url": "https://x/old", "title": "Old item",
                          "source": "STAT News", "date": "2026-08-10", "first_detected": "2026-08-15"})
    out, new, recl = build.build_detection_records(legacy + "\n", [], "2026-08-21")
    assert (new, recl) == (0, 0)
    rec = _json.loads(out.strip())
    assert rec["schema"] == build.SCHEMA_VERSION
    assert rec["historical_classification_available"] is False
    assert rec["first_classification"] is None and rec["classification_history"] == []
    assert rec["id"] == "old1" and rec["date"] == "2026-08-10" and rec["first_detected"] == "2026-08-15"
    # idempotent: upgrading again changes nothing
    out2, _, _ = build.build_detection_records(out, [], "2026-08-22")
    assert _json.loads(out2.strip()) == rec


def test_no_silent_overwrite_append_only():
    """A later build can NEVER overwrite an item's original verdict. A genuine reclassification APPENDS
    a dated snapshot; first_classification and every prior snapshot stay byte-identical; re-seeing an
    unchanged item appends nothing."""
    out1, _, _ = build.build_detection_records("", [_corpus_item()], "2026-08-21", "2026-08-21T09:00:00Z")
    original_fc = _json.loads(out1.strip())["first_classification"]
    # re-seen, UNCHANGED classification → no new snapshot
    out2, new2, recl2 = build.build_detection_records(out1, [_corpus_item()], "2026-08-22", "2026-08-22T09:00:00Z")
    rec2 = _json.loads(out2.strip())
    assert (new2, recl2) == (0, 0) and len(rec2["classification_history"]) == 1
    # re-seen, CHANGED classification (stage/score/topics drift) → append, never overwrite
    changed = _corpus_item(layer="regulation", score=10, topics=["fda-ai-authorisations"])
    out3, new3, recl3 = build.build_detection_records(out2, [changed], "2026-08-23", "2026-08-23T09:00:00Z")
    rec3 = _json.loads(out3.strip())
    assert (new3, recl3) == (0, 1)
    assert rec3["first_classification"] == original_fc              # frozen
    assert len(rec3["classification_history"]) == 2
    assert rec3["classification_history"][0] == original_fc         # prior snapshot untouched
    assert rec3["classification_history"][1]["stage"] == "regulation" and rec3["classification_history"][1]["rank_score"] == 10


def test_persistent_record_carries_identity_and_classification():
    """Integration: source item → the monitor → persistent record with identity, canonical link, publication
    date, detection date, content hash and the classification. Every field is a classification label, not a
    determination."""
    out, _, _ = build.build_detection_records("", [_corpus_item()], "2026-08-21", "2026-08-21T09:00:00Z")
    rec = _json.loads(out.strip())
    for field in ("id", "canonical_url", "date", "first_detected", "content_hash", "first_classification"):
        assert rec.get(field) is not None, f"record missing {field}"
    assert rec["first_classification"]["stage"] and rec["first_classification"]["topics"]
    # detection + classification only
    assert set(rec) == _LOG_RECORD_FIELDS


def test_optional_record_hooks_add_fields_only_when_installed():
    """The optional private extension may add per-record fields to the private log; without it the record is
    identity + classification only. The hooks never touch the frozen classification."""
    import types as _types
    fake = _types.SimpleNamespace(
        record_context=lambda ctx: {"n": 1},
        record_defaults=lambda: {"extra": None},
        record_fields=lambda item, context: {"extra": (item.get("title") or "")[:4] + str(context["n"])},
        record_summary=lambda text, context: {"note": "x"})
    base, _, _ = build.build_detection_records("", [_corpus_item()], "2026-08-21", "2026-08-21T09:00:00Z")
    assert "extra" not in _json.loads(base.strip())
    saved = build._PRIVATE_EXT
    try:
        build._PRIVATE_EXT = fake
        ctx = build._record_context(None)
        out, _, _ = build.build_detection_records("", [_corpus_item()], "2026-08-21", "2026-08-21T09:00:00Z", ctx)
    finally:
        build._PRIVATE_EXT = saved
    rec, b = _json.loads(out.strip()), _json.loads(base.strip())
    assert rec["extra"] == (rec["title"] or "")[:4] + "1"
    assert {k: v for k, v in rec.items() if k != "extra"} == b


def test_first_classification_immutable():
    """LOCKED INVARIANT: first_classification is immutable once written. No sequence of later builds —
    reclassification, taxonomy bump, or plain re-observation — may change it. Only classification_history
    grows. This preserves the prospective-study answer: what did the monitor classify at first sight?"""
    out, _, _ = build.build_detection_records("", [_corpus_item()], "2026-08-21", "2026-08-21T09:00:00Z")
    frozen = _json.loads(out.strip())["first_classification"]
    # apply a chain of divergent reclassifications across successive builds
    for day, over in (("2026-08-22", dict(layer="regulation", score=10)),
                      ("2026-08-23", dict(layer="clinical", score=5, topics=["ai-clinical-studies"])),
                      ("2026-08-24", dict(modality="Imaging AI"))):
        out, _, _ = build.build_detection_records(out, [_corpus_item(**over)], day, day + "T09:00:00Z")
    rec = _json.loads(out.strip())
    assert rec["first_classification"] == frozen                       # never mutated
    assert rec["classification_history"][0] == frozen                  # original snapshot preserved
    assert len(rec["classification_history"]) == 4                     # 1 original + 3 appended
    assert [s["stage"] for s in rec["classification_history"]] == ["access", "regulation", "clinical", "access"]


def test_taxonomy_version_mandatory():
    """LOCKED INVARIANT: every non-legacy classification snapshot carries taxonomy_version, so verdicts
    produced under different rule sets are never mistaken for comparable. Legacy records have no
    classification at all (unavailable), which is the honest alternative — not a version-less snapshot."""
    # new + reclassified record: every snapshot stamped
    out, _, _ = build.build_detection_records("", [_corpus_item()], "2026-08-21")
    out, _, _ = build.build_detection_records(out, [_corpus_item(layer="regulation", score=10)], "2026-08-22")
    rec = _json.loads(out.strip())
    assert rec["first_classification"]["taxonomy_version"] == build.TAXONOMY_VERSION
    for snap in rec["classification_history"]:
        assert snap.get("taxonomy_version"), "every snapshot must carry taxonomy_version"
    # legacy: no fabricated version-less classification
    legacy = _json.dumps({"id": "old", "url": "https://x/old", "title": "Old", "source": "STAT",
                         "date": "2026-08-10", "first_detected": "2026-08-15"})
    lout, _, _ = build.build_detection_records(legacy + "\n", [], "2026-08-21")
    lrec = _json.loads(lout.strip())
    assert lrec["first_classification"] is None and lrec["classification_history"] == []


def test_coverage_litigation_not_a_decision():
    """A court case about a coverage decision is not itself a coverage decision — decision_type Unknown."""
    dt, pt = build.access_facets({"layer": "access", "source": "CMS coverage determinations (NCD/LCD) — AI",
        "title": "Court Examines AI Discovery in Medicare Advantage Coverage Decision Case", "summary": ""})
    assert dt == "Unknown", dt
    # a genuine coverage determination still reads Coverage
    dt2, _ = build.access_facets({"layer": "access", "source": "CMS coverage determinations (NCD/LCD) — AI",
        "title": "CMS finalises National Coverage Determination reimbursing AI stroke triage", "summary": ""})
    assert dt2 == "Coverage", dt2


def test_access_facets():
    """Access items carry structured decision_type + payer_type; unmatched → 'Unknown' (no false
    default); non-access items get empty facets."""
    def f(title, source, layer="access", stype="HTA / payer"):     # 2.76: read at the deciding body's channel
        return build.access_facets({"title": title, "summary": "", "source": source, "layer": layer, "stype": stype})
    assert f("CMS finalises National Coverage Determination for AI stroke triage", "CMS coverage determinations (NCD/LCD) — AI") \
        == ("Coverage", "National payer")
    assert f("UnitedHealthcare updates medical policy on AI risk scoring", "US commercial payer AI coverage policies") \
        == ("Coverage", "Commercial payer")
    assert f("NICE recommends AI imaging via health technology evaluation", "NICE guidance")[0] == "HTA recommendation"
    assert f("NHS England signs national AI imaging framework agreement", "Procurement & tenders") == ("Procurement", "Procurement body")
    assert f("ARPA-H funding programme backs AI diagnostics", "AI health funding programmes")[0] == "Funding programme"
    # unmatched access item → Unknown, never silently 'Coverage'
    assert f("Vendor announces AI platform milestone", "Some access source") == ("Unknown", "Unknown")
    # 2.76: reported by the press or a news search, an item carries no decision type
    for st in ("Industry press", "Other"):
        assert f("UnitedHealthcare updates medical policy on AI risk scoring", "x", stype=st)[0] == ""
    # non-access → empty facets
    assert build.access_facets({"title": "RCT of AI triage", "summary": "", "source": "NEJM AI", "layer": "clinical"}) == ("", "")


def test_ctgov_geography():
    """A trial's dominant location country (ClinicalTrials.gov structured metadata) wins over regex."""
    assert build.country_of({"source": "AI/ML intervention trials", "geo_country": "Germany",
                             "title": "AI decision support in the emergency department", "summary": ""}) == "Germany"
    # normalisation of ClinicalTrials.gov country spelling happens in the fetcher via _CTGOV_GEO
    assert build._CTGOV_GEO["Korea, Republic of"] == "South Korea"


def test_payer_decision_outranks_procurement():
    """Within Market access, a formal payer/coverage decision scores higher than a procurement/tender
    announcement, so reimbursement decisions surface above purchasing news."""
    payer = {"layer": "access", "source": "CMS coverage determinations (NCD/LCD) — AI", "tier": "weekly",
             "url": "https://news.google.com/rss/x1", "date": "",
             "title": "CMS finalises National Coverage Determination reimbursing AI stroke triage", "summary": ""}
    procurement = {"layer": "access", "source": "Hospital & national AI procurement", "tier": "weekly",
                   "url": "https://news.google.com/rss/x2", "date": "",
                   "title": "NHS England signs AI imaging framework agreement with vendors", "summary": ""}
    sp, _ = build.rank_score(payer)
    sq, _ = build.rank_score(procurement)
    assert sp > sq, (sp, sq)


def test_procurement_stays_access():
    """Hospital/national purchasing (tender, framework agreement) is market access via procurement —
    it stays in the access stage rather than being routed to industry."""
    items = [
        {"layer": "access", "source": "AI device reimbursement & coding", "url": "https://news.google.com/rss/x1",
         "gnews": True, "title": "NHS England awards national AI imaging framework agreement to consortium", "summary": ""},
        {"layer": "access", "source": "AI device reimbursement & coding", "url": "https://news.google.com/rss/x2",
         "gnews": True, "title": "VA issues tender for AI triage software across regional hospitals", "summary": ""},
    ]
    build.refine_access_layer(items)
    assert all(i["layer"] == "access" for i in items), [i["layer"] for i in items]


def test_jca_routes_to_heor():
    """EU Joint Clinical Assessment is an HTA mechanism — a JCA item lands in HEOR through the FULL
    pipeline (refine_access routes it in, refine_heor must not evict it)."""
    items = [{"layer": "access", "source": "EU Joint Clinical Assessment (EUnetHTA / HTACG)",
              "url": "https://news.google.com/rss/x", "gnews": True,
              "title": "Strengthening pharma and medtech joint clinical assessment with AI", "summary": ""}]
    build.refine_access_layer(items)
    build.refine_heor_layer(items)          # must survive both refiners
    assert items[0]["layer"] == "heor", items[0]["layer"]


def test_out_of_scope_insect_and_sport():
    """Insect-farming/animal-feed and non-health (sport) items from broad queries are dropped."""
    items = [
        {"source": "PubMed — AI × HTA/HEOR", "layer": "clinical", "url": "https://x/1",
         "title": "Machine learning models for predicting crude protein and fat content in black soldier fly larvae", "summary": ""},
        {"source": "LATAM — HTA & coverage (CONITEC)", "layer": "access", "url": "https://news.google.com/rss/2",
         "gnews": True, "title": "An AI commentor will assist with coverage of the New Mexico Open golf tournament", "summary": ""},
        {"source": "NEJM AI", "layer": "clinical", "url": "https://x/3",
         "title": "Machine learning decision support reduces inpatient lab utilization", "summary": ""},
    ]
    kept = {i["title"] for i in build.relevance_gate(items)}
    assert any("decision support" in t for t in kept)                       # real study kept
    assert not any(("larvae" in t.lower() or "golf" in t.lower()) for t in kept)  # leaks dropped


def test_hta_perspective_tagging():
    """HTA-ecosystem commentary from broad news → 'HTA perspective'/Commentary (non-primary), kept in
    heor; genuine model-based value evaluation stays 'HEOR / value'/Secondary."""
    op = build.classify_evidence({"title": "AI will likely grow the HTA industrial complex, but it can also democratise the institution",
        "summary": "", "layer": "heor", "url": "https://news.google.com/rss/x", "gnews": True, "stype": "Other"})
    assert op == ("HTA perspective", "Commentary"), op
    ev = build.classify_evidence({"title": "Improving laboratory workforce efficiency using AI-assisted digital cytology: a model-based evaluation for the NHS",
        "summary": "", "layer": "heor", "url": "https://pubmed.ncbi.nlm.nih.gov/1", "stype": "Journal / evidence"})
    assert ev == ("HEOR / value", "Secondary evidence"), ev


def test_method_paper_to_research():
    """Pure model-development papers with no patient validation move clinical → research;
    a foundation-model paper with clinical validation stays clinical."""
    items = [
        {"source": "Nature Medicine", "layer": "clinical", "url": "https://x/1",
         "title": "A pathology foundation model pretrained with self-supervised learning", "summary": ""},
        {"source": "Nature Medicine", "layer": "clinical", "url": "https://x/2",
         "title": "End-to-end pathology foundation model validated in a patient cohort", "summary": ""},
    ]
    build.refine_method_papers(items)
    lay = {i["title"][:20]: i["layer"] for i in items}
    assert lay["A pathology foundati"] == "research"   # pure method dev → research
    assert lay["End-to-end pathology"] == "clinical"   # patient-validated stays clinical


def test_research_health_only():
    """Research is health-gated: AI-in-health preprints/newsletters stay, general-AI capability drops."""
    items = [
        {"source": "arXiv", "layer": "research", "url": "https://arxiv.org/abs/1",
         "title": "A report-grounded foundation model for colonoscopy", "summary": ""},
        {"source": "arXiv", "layer": "research", "url": "https://arxiv.org/abs/2",
         "title": "Qwen-UI-Agent: next-generation foundation GUI agents", "summary": ""},
        {"source": "TLDR AI", "layer": "research", "url": "https://tldr.tech/ai/x",
         "title": "GPT-5.6 price cuts, Gemini Robotics 2", "summary": ""},
        {"source": "TLDR AI", "layer": "research", "url": "https://tldr.tech/ai/y",
         "title": "ChatGPT Health launches, new clinical model", "summary": ""},
    ]
    kept = {i["title"][:12] for i in build.relevance_gate(items)}
    assert "A report-gro" in kept        # colonoscopy → health
    assert "ChatGPT Heal" in kept         # health-flagged newsletter issue
    assert "Qwen-UI-Agen" not in kept     # general-AI preprint dropped
    assert "GPT-5.6 pric" not in kept     # general frontier newsletter dropped


def test_health_gate_gnews():
    """Google-News items must be healthcare-relevant; native/journal items are NOT health-gated
    (so condition-only titles aren't lost). AI-native sources always pass."""
    items = [
        {"source": "Additional European HTA", "layer": "access", "gnews": True,
         "title": "Noma Labs Discovers Vulnerability in Open Source AI Agent Platform Ruflo", "summary": ""},
        {"source": "LATAM — HTA & coverage (CONITEC)", "layer": "access", "gnews": True,
         "title": "Avocados From Mexico Debuts Avo.AI Answer Engine", "summary": ""},
        {"source": "MHRA (UK)", "layer": "regulation", "gnews": True,
         "title": "MHRA calls for regulation of AI in healthcare", "summary": ""},
        {"source": "Nature Medicine", "layer": "clinical",   # native RSS, condition-only title, not gnews
         "title": "Deep-learning model detects atrial fibrillation", "summary": ""},
    ]
    kept = {i["title"] for i in build.relevance_gate(items)}
    assert "MHRA calls for regulation of AI in healthcare" in kept        # gnews + health
    assert "Deep-learning model detects atrial fibrillation" in kept      # native, not health-gated
    assert "Noma Labs Discovers Vulnerability in Open Source AI Agent Platform Ruflo" not in kept
    assert "Avocados From Mexico Debuts Avo.AI Answer Engine" not in kept


def test_reimbursement_precision():
    """The reimbursement stream is payment/coverage only: payment stays; HTA/value → HEOR;
    governance → regulation; company news → industry; private-insurer AI → industry."""
    items = [
        {"layer": "access", "title": "CMS proposes payment framework for software as a medical service", "summary": ""},
        {"layer": "access", "title": "NHS procurement framework for AI diagnostics", "summary": ""},
        {"layer": "access", "title": "AI use in health system must be deemed safe - HIQA", "summary": ""},
        {"layer": "access", "title": "G-BA benefit assessment of an AI digital therapeutic", "summary": ""},
        {"layer": "access", "title": "DIAGNOS gets Health Canada licence for AI retinal analysis", "summary": ""},
        {"layer": "access", "title": "Luminopia partners with Spin Master on amblyopia digital therapeutic", "summary": ""},
        {"layer": "access", "title": "Mexico's GNP Seguros to leverage Palantir AI to strengthen insurance coverage", "summary": ""},
    ]
    build.refine_access_layer(items)
    by = {i["title"][:12]: i["layer"] for i in items}
    assert by["CMS proposes"] == "access"        # payment signal → stays
    assert by["NHS procurem"] == "access"         # market-access mechanism → stays
    assert by["AI use in he"] == "regulation"     # HIQA safety/governance, no payment signal → out
    assert by["G-BA benefit"] == "heor"           # value / HTA assessment → HEOR
    assert by["DIAGNOS gets"] == "regulation"     # licence, no payment/value signal
    assert by["Luminopia pa"] == "industry"       # company partnership news
    assert by["Mexico's GNP"] == "industry"       # private insurer, no public-payer signal


def test_regulation_precision():
    """Regulatory keeps regulator sources + genuine regulatory/governance/safety signals; generic
    policy/marketing news is routed to industry."""
    # These arrive via regulator-NAMED Google-News queries (gnews) — the only items this filter demotes.
    items = [
        {"layer": "regulation", "gnews": True, "source": "MHRA (UK)", "url": "", "title": "MHRA guidance on AI scribes", "summary": ""},
        {"layer": "regulation", "gnews": True, "source": "AI policy & guidance", "url": "", "title": "EU AI Act radiology compliance", "summary": ""},
        {"layer": "regulation", "gnews": True, "source": "Additional European HTA", "url": "", "title": "AI use in health system must be deemed safe - HIQA", "summary": ""},
        {"layer": "regulation", "gnews": True, "source": "MEA AI device & digital health regulation", "url": "", "title": "Role of AI Healthcare Solutions in Saudi's Care Domain", "summary": ""},
    ]
    build.refine_regulation_layer(items)
    lay = {i["title"][:10]: i["layer"] for i in items}
    assert lay["MHRA guida"] == "regulation"   # regulator source
    assert lay["EU AI Act "] == "regulation"    # AI Act / compliance signal
    assert lay["AI use in "] == "regulation"    # governance / safety signal
    assert lay["Role of AI"] == "industry"      # marketing / adoption puff → out


def test_heor_precision():
    """HEOR keeps value/economic/HTA/RWE evidence; corrections/retractions → literature (clinical);
    newsletters/digests → industry; non-economic AI reviews → clinical; genuine HTA-body evidence stays."""
    items = [
        {"layer": "heor", "source": "PubMed — AI × HTA/HEOR",
         "title": "AI in determination of the postmortem interval: systematic review and meta-analysis", "summary": ""},
        {"layer": "heor", "source": "AI in HTA & market access",
         "title": "AI will likely grow the HTA industrial complex", "summary": ""},
        {"layer": "heor", "source": "Value in Health",
         "title": "Retraction notice to Integrating Generative AI Into Evidence Synthesis", "summary": ""},
        {"layer": "heor", "source": "OHDSI Blog", "title": "Weekly OHDSI Digest - July 2026", "summary": ""},
        {"layer": "heor", "source": "INAHTA (HTA network)", "title": "HTA appraisal: AI use for skin cancer", "summary": ""},
        {"layer": "heor", "source": "PubMed — AI × HTA/HEOR", "title": "AI workflow efficiency and productivity in radiology", "summary": ""},
    ]
    build.refine_heor_layer(items)
    lay = {i["title"][:10]: i["layer"] for i in items}
    assert lay["AI in dete"] == "clinical"   # no economic signal → reclassified
    assert lay["AI will li"] == "heor"       # HTA signal → stays
    assert lay["Retraction"] == "clinical"   # correction/retraction → out of the value stream
    assert lay["Weekly OHD"] == "industry"   # newsletter/digest → out
    assert lay["HTA apprai"] == "heor"       # genuine HTA-body evidence stays
    assert lay["AI workflo"] == "clinical"   # decision 1: bare workflow/productivity is NOT HEOR → clinical


def test_ctgov_ai_gate_and_pr_junk():
    """A trial query not marked inherently AI is AI-gated (drops non-AI drug trials); one marked inherently AI
    stays exempt; market-research PR is dropped; plain Google-News URLs are health-gated."""
    items = [
        {"source": "Trial query (test)", "layer": "clinical", "url": "https://clinicaltrials.gov/study/N1",
         "title": "Testing the anti-cancer drug Glofitamab in mantle cell lymphoma", "summary": "Phase 2"},
        {"source": "Trial query (test)", "layer": "clinical", "url": "https://clinicaltrials.gov/study/N2",
         "title": "Benchmarking large language models against tumour boards", "summary": "Observational"},
        {"source": "Device trial query (test)", "layer": "clinical", "url": "https://clinicaltrials.gov/study/N3",
         "title": "Providing an Optimized and Empowered Pregnancy (POPPY) randomized trial", "summary": "RCT"},
        {"source": "MEA regulation", "layer": "regulation", "gnews": True, "url": "https://news.google.com/x",
         "title": "Digital Health Market Size to Worth USD 1171 Billion by 2035", "summary": ""},
        {"source": "AI policy & guidance", "layer": "regulation", "url": "https://news.google.com/y",
         "title": "Meta signs EU AI Act transparency code amid deepfake surge", "summary": ""},
    ]
    with _roles(ai_native={"Device trial query (test)"}):
        kept = {i["title"][:12] for i in build.relevance_gate(items)}
    assert "Benchmarking" in kept       # LLM trial passes AI gate
    assert "Providing an" in kept       # DTx source exempt, no keyword needed
    assert "Testing the " not in kept   # non-AI drug trial dropped
    assert "Digital Heal" not in kept   # market-research PR dropped
    assert "Meta signs E" not in kept   # plain Google-News URL, not healthcare


def test_research_layer_precision():
    """Research keeps preprint/journal contributions; frontier newsletters / product launches
    (source_type 'Other') that passed the health gate are routed to industry."""
    items = [
        {"source": "arXiv", "layer": "research", "url": "https://arxiv.org/abs/1", "title": "A model for X", "summary": ""},
        {"source": "medRxiv — Health Informatics", "layer": "research", "url": "https://www.medrxiv.org/x", "title": "Y", "summary": ""},
        {"source": "OpenAI News", "layer": "research", "url": "https://openai.com/index/health-in-chatgpt", "title": "Launching Health in ChatGPT", "summary": ""},
        {"source": "TLDR AI", "layer": "research", "url": "https://tldr.tech/ai/z", "title": "ChatGPT Health, new model", "summary": ""},
    ]
    build.refine_research_layer(items)
    lay = {i["source"]: i["layer"] for i in items}
    assert lay["arXiv"] == "research"                       # preprint kept
    assert lay["medRxiv — Health Informatics"] == "research"
    assert lay["OpenAI News"] == "industry"                 # product launch → industry
    assert lay["TLDR AI"] == "industry"                     # newsletter → industry


def test_evidence_maturity():
    """0–4 lifecycle level for evidence items; None for policy/market."""
    mt = lambda et, layer, title="": build.evidence_maturity({"etype": et, "layer": layer, "title": title, "summary": ""})
    assert mt("Preprint", "research")[0] == 0
    assert mt("Journal study", "clinical", "A retrospective analysis of X")[0] == 1
    assert mt("Trial registry", "clinical")[0] == 2
    assert mt("Journal study", "clinical", "A prospective evaluation")[0] == 2
    assert mt("RCT", "clinical")[0] == 3
    assert mt("Real-world evidence", "clinical")[0] == 4
    assert mt("Regulatory guidance", "regulation")[0] is None    # policy → N/A
    assert mt("Partnership", "industry")[0] is None               # market → N/A
    assert mt("Commentary", "clinical")[0] is None                # not evidence


def test_ai_modality():
    """AI-modality tag; blank when no clear signal."""
    mod = lambda t: build.ai_modality({"title": t, "summary": ""})
    assert mod("Deep-learning echocardiographic measurements") == "Imaging AI"
    assert mod("AI scribes take clinical notes") == "Generative AI / LLM"
    assert mod("A digital therapeutic for PTSD") == "Digital therapeutic"
    assert mod("Surgical robotics platform") == "Robotics"
    assert mod("Wearable temperature monitoring model") == "Remote monitoring"
    assert mod("AI-driven small-molecule drug discovery and target identification") == "Drug discovery AI"
    assert mod("Improving mental health screening and early risk detection") == "Clinical decision support"
    assert mod("CMS proposes a payment framework") == ""     # no modality signal → blank


def test_healthcare_relevance():
    """Direct clinical vs operations vs biomedical vs adjacent."""
    rel = lambda t, layer="clinical": build.healthcare_relevance({"title": t, "layer": layer, "summary": ""})
    assert rel("Deep-learning model detects atrial fibrillation on ECG") == "Direct clinical"
    assert rel("AI scribes cut documentation burden for clinicians") == "Healthcare operations"
    assert rel("Waystar AI-powered revenue cycle management", "industry") == "Healthcare operations"
    assert build.healthcare_relevance({"title": "NUHS saves 850 staff hours weekly from new AI", "layer": "industry",
                                       "summary": "The hospital group's AI tools free clinical staff time."}) \
        == "Healthcare operations"
    assert rel("Two visions for ambient AI and the future of the EHR", "industry") == "Healthcare operations"
    assert rel("Collaboration can advance AI-powered behavioural health", "industry") == "Direct clinical"
    assert rel("Generative AI accelerates drug discovery and protein design", "research") == "Biomedical research"
    assert rel("Launching a general-purpose agentic AI foundation model", "industry") == "Adjacent AI"


def test_evidence_classification():
    """Deterministic evidence-type + strength: study designs, policy, market, commentary."""
    def ev(title, layer, source="", stype=None, summary=""):
        i = {"title": title, "layer": layer, "source": source, "summary": summary}
        if stype:
            i["stype"] = stype
        return build.classify_evidence(i)
    assert ev("A randomized controlled trial of an AI triage tool", "clinical", stype="Journal / evidence") == ("RCT", "Primary evidence")
    assert ev("AI in postmortem interval: systematic review and meta-analysis", "clinical", stype="Journal / evidence") == ("Meta-analysis", "Secondary evidence")
    assert ev("Responsible AI in medical imaging: a systematic review", "clinical", stype="Journal / evidence") == ("Systematic review", "Secondary evidence")
    assert ev("Cost-effectiveness of an AI triage tool", "heor", stype="Journal / evidence") == ("Economic evaluation", "Primary evidence")
    assert ev("AI scribes are not medical devices, MHRA says", "regulation", stype="Regulator") == ("Regulatory guidance", "Policy signal")
    assert ev("FDA classification of the diabetes digital therapeutic device", "regulation", stype="Regulator") == ("Regulatory authorisation", "Policy signal")
    assert ev("EU AI Act radiology: beyond compliance to patient safety", "regulation") == ("AI governance", "Policy signal")
    assert ev("CMS proposes payment framework for software", "access") == ("Coverage or payment (unspecified)", "Policy signal")
    assert ev("NHS procurement framework for AI diagnostics", "access") == ("Market access", "Policy signal")
    assert ev("NICE recommends reimbursement for the AI tool", "access") == ("Coverage or payment (unspecified)", "Policy signal")
    assert ev("Budget impact analysis of an AI triage tool", "heor") == ("Budget impact", "Secondary evidence")
    assert ev("G-BA benefit assessment of the AI device", "heor") == ("HTA report", "Secondary evidence")
    # opinion / policy / education essays are commentary, not empirical evidence
    assert ev("Health professions education in the age of generative AI", "clinical", stype="Journal / evidence") == ("Commentary", "Commentary")
    assert ev("Reimagining regulatory strategy: agentic AI as an enabler of market access", "clinical", stype="Journal / evidence") == ("Commentary", "Commentary")
    assert ev("WellSpan Health, Hippocratic AI ink multi-year partnership", "industry", stype="Industry press") == ("Partnership", "Market signal")
    assert ev("Startup raises $40M Series B for AI imaging", "industry", stype="Industry press") == ("Funding round", "Market signal")
    assert ev("Recursion selects its first AI chief", "industry", stype="Industry press") == ("Executive move", "Market signal")
    assert ev("Nabla explains its clinical AI outlook", "industry", stype="Industry press") == ("Industry analysis", "Market signal")
    assert ev("Retraction notice to Integrating Generative AI", "heor", source="Value in Health", stype="Journal / evidence") == ("Commentary", "Commentary")
    assert ev("AI-Assisted Optical Diagnosis (CADx)", "clinical", stype="Trial registry") == ("Trial registry", "Primary evidence")
    assert ev("A foundation model for colonoscopy", "research", stype="Preprint / research") == ("Preprint", "Primary evidence")


def test_source_lookback():
    """Lookback derives from cadence — monthly journals get a wider window — unless overridden."""
    assert build._source_days({"tier": "daily"}, 10) == 10
    assert build._source_days({"tier": "weekly"}, 10) == 21
    assert build._source_days({"tier": "monthly"}, 10) == 45
    assert build._source_days({"tier": "monthly", "lookback": 60}, 10) == 60   # explicit wins
    assert build._source_days({"tier": "daily"}, 30) == 30                     # default respected


def test_source_caps_after_gate():
    """Per-source cap keeps the newest N for capped (whole-feed) sources; others pass untouched."""
    items = [{"source": "Nature Medicine", "title": f"p{i}", "date": f"2026-07-{10 + i:02d}"} for i in range(9)]
    items += [{"source": "AI/ML intervention trials", "title": f"t{i}", "date": "2026-07-20"} for i in range(9)]
    out = build.apply_source_caps(items, {"Nature Medicine": 6})   # ctgov source not capped
    nm = {i["title"] for i in out if i["source"] == "Nature Medicine"}
    ct = [i for i in out if i["source"] == "AI/ML intervention trials"]
    assert nm == {"p8", "p7", "p6", "p5", "p4", "p3"}   # newest 6 kept
    assert len(ct) == 9                                  # uncapped source untouched


def test_trends_html_renders():
    """Guard: trends_html must be defined in build.py and render without error (regression guard —
    it was once accidentally moved out during a refactor and only CI caught it)."""
    hist = [{"date": f"2026-08-0{d}", "layers": {k: d for k in build.LAYERS},
             "terms": {"large language model": d}, "total": 6 * d} for d in range(1, 9)]
    items = [{"id": str(i), "title": "An AI clinical study", "url": f"https://e/{i}", "source": "NEJM AI",
              "layer": "clinical", "date": "2026-08-10", "summary": "", "score": 1} for i in range(3)]
    out = build.trends_html(items, hist)
    assert isinstance(out, str) and len(out) > 0


def test_coverage_stub_is_inert():
    """The optional panel is disabled: its placeholder functions return nothing, so no extra tab
    renders and the main build is unaffected."""
    assert build.load_coverage_public() is None
    assert build.coverage_public_html({"n": 5}) == ""
    assert build.coverage_mini_html({"n": 5}) == ""


def test_overtime_section():
    """Phase-2 Over-time analytics: guarded below the minimum build count; above it,
    renders both charts (Market activity + Domain mix) with all six stage colours
    and a reconciled decision-related share. Deterministic, no <script>."""
    few = [{"date": f"2026-07-0{i}", "total": 3,
            "layers": {"research": 1, "clinical": 1, "regulation": 1, "heor": 0, "access": 0, "industry": 0}}
           for i in range(1, 3)]
    out_few = build.overtime_html(few)
    assert "Over time" in out_few and "unlock" in out_few.lower()
    assert "<svg" not in out_few          # no chart rendered below the guard

    many = [{"date": f"2026-07-{d:02d}", "total": 6,
             "layers": {"research": 1, "clinical": 1, "regulation": 1, "heor": 1, "access": 1, "industry": 1}}
            for d in range(1, 7)]
    out = build.overtime_html(many)
    assert "Daily evidence volume" in out and "Domain mix" in out
    assert out.count("<svg") == 2
    assert "<script" not in out
    for k in build.LAYERS:                 # 2026-12-16: stage colours come from the theme (light and dark)
        assert f"var(--st-{k})" in out, f"missing stage colour for {k}"
        assert build.CSS.count(f"--st-{k}:") == 2, k
    assert "33%" in out                    # decision-related share = (regulation+access)/total = 2/6
    assert "Formal decisions:" not in out  # rows logged before materiality was recorded: no formal share shown
    many[-1]["materiality"] = {"formal_regulatory_decision": 1, "coverage_or_payment_change": 0, "new_evidence": 2}
    out = build.overtime_html(many)
    assert "Formal decisions: <b>17%</b> of items · decision-related activity: <b>33%</b>" in out    # 1/6, 2/6


def test_formal_decision_tiles_count_materiality_not_stage():
    # the A6 table counts what an item reports (materiality), and zeros are shown as they are
    items, o = _pipeline()
    from collections import Counter
    import html
    want = Counter(build.materiality(i) for i in items)
    assert dict(o["materiality"]) == dict(want)
    for k in build.DECISION_STAGES:
        act, mats = o["decision_activity"][k]
        assert act == o["layers"][k] and sum(mats.values()) == act
    home, analysis = build.overview_html(items, None, o, [], "")
    for _k, lbl in build.A6_COLS:                          # A6 columns; the formal-decision tiles are gone
        assert f'<th scope="col">{html.escape(lbl)}</th>' in analysis
    assert '<div class="tl">' not in analysis and f"<td>{build.ZERO_MARK}</td>" in analysis
    assert "Activity, formal decisions and source coverage" in analysis
    for name, _hint, ks in build.DIMENSIONS:              # stages grouped into the three dimensions + market context
        assert html.escape(name) in analysis
    assert sorted(k for _n, _h, ks in build.DIMENSIONS for k in ks) == sorted(build.LAYERS)


def test_review_template_asks_for_a_materiality_verdict():
    import sample_for_review as sfr
    tmp_path = Path(tempfile.mkdtemp())
    row = sfr.template_row("stratum", {"title": "t", "feed": "F", "stage": "access", "materiality": "proposed_decision"})
    assert row["materiality_verdict"] == "" and row["materiality"] == "proposed_decision"
    assert build.fresh_materiality_line([]).startswith("Not yet measured")
    t = tmp_path / "review_template_x.json"
    import json
    t.write_text(json.dumps({"items": [
        {"reviewed_on": "2026-12-11", "reviewer": "r1", "materiality_verdict": "ok"},
        {"reviewed_on": "2026-12-11", "reviewer": "r1", "materiality_verdict": "wrong"},
        {"reviewed_on": "2026-12-11", "reviewer": "machine-draft", "materiality_verdict": "ok"},
        {"reviewed_on": "", "reviewer": "r1", "materiality_verdict": "ok"}]}), encoding="utf-8")
    line = build.fresh_materiality_line([str(t)])
    assert line.startswith("Checked against human-reviewed samples; latest: 50% (") and "sample of 2026-12-11" in line


def test_history_reset():
    """RESET_HISTORY=1 discards prior rows so the trend series restarts at the current build."""
    import os, json as _json
    orig_get, orig_put = build.private_get, build.private_put
    try:
        build.private_put = lambda *a, **k: True
        prior = _json.dumps([{"date": "2026-07-01"}, {"date": "2026-07-02"}, {"date": "2026-07-03"}])
        build.private_get = lambda name, token=None: (prior, "sha") if name == "history.json" else ("", None)
        items, o = _pipeline()
        os.environ["RESET_HISTORY"] = "1"
        _, hist = build.log_history(items, [], token="x", o=o)
        assert len(hist) == 1                          # 3 prior rows discarded → only this build
        os.environ.pop("RESET_HISTORY", None)
        _, hist2 = build.log_history(items, [], token="x", o=o)
        assert len(hist2) == 4                          # without the flag, prior rows retained
    finally:
        os.environ.pop("RESET_HISTORY", None)
        build.private_get, build.private_put = orig_get, orig_put


def test_history_row_shape():
    """The daily history row carries every Phase-2 dimension, matching the site numbers."""
    build.private_put = lambda *a, **k: True   # no local/remote write during tests
    items, o = _pipeline()
    row, _ = build.log_history(
        items, ["NTAP", "EU AI Act", "foundation model", "cost-effectiveness"],
        token=None,
        health={"contributing": 6, "expected": 8, "zero_steady": [], "failed": [], "undated": 0},
        o=o,
    )
    assert row["taxonomy_version"] == build.TAXONOMY_VERSION   # each row stamps the rules it used
    assert row["layers"] == GOLDEN_LAYERS
    assert row["regions"] == GOLDEN_REGIONS
    assert row["clinical"] == GOLDEN_CLINICAL
    assert row["bodies"] == GOLDEN_BODIES
    # topic column set is the full registry (stable schema, zeros kept)
    assert set(row["topics"]) == {t["slug"] for t in build.TOPICS}
    assert row["topics"]["oncology-ai"] == 2 and row["topics"]["ema-activity"] == 0
    # QA outcome recorded and passing
    assert row["qa"]["published"] == 6 and row["qa"]["dropped"] == 0 and row["qa"]["passed"] is True


# --- P0 remediation (audit v3.1) ---------------------------------------------
def test_source_registry_npj_and_domains():
    """P0-3: npj (name) and journal domains resolve to 'Journal / evidence', not 'Other'."""
    assert build.source_type({"source": "npj Digital Medicine", "url": "https://www.nature.com/articles/s41746-x"}) == "Journal / evidence"
    assert build.source_type({"source": "Cochrane — AI & digital health reviews", "url": "https://pubmed.ncbi.nlm.nih.gov/1/"}) == "Journal / evidence"
    # a journal by domain even when the name has no journal token
    assert build.source_type({"source": "Some Feed", "url": "https://www.thelancet.com/journals/x"}) == "Journal / evidence"
    # Google-News transport is NOT a journal
    assert build.source_type({"source": "AI in HTA & market access", "url": "https://news.google.com/rss/articles/ABC"}) == "Other"


def test_primary_evidence_gate():
    """P0-2: transport (Google News) can't be 'Primary evidence'; real journals/preprints/RWE can."""
    ev = build.classify_evidence
    # gnews clinical item, non-journal publisher → downgraded from primary
    et, strn = ev({"title": "Digital health VC hits $7.4B in H1 2026", "layer": "clinical",
                   "source": "AI in HTA & market access", "url": "https://news.google.com/rss/articles/ABC",
                   "gnews": True, "publisher": "Fierce Healthcare", "summary": ""})
    assert strn != "Primary evidence", (et, strn)
    # gnews item whose underlying publisher IS a journal → eligible
    et, strn = ev({"title": "New AI triage study", "layer": "clinical",
                   "source": "AI in HTA & market access", "url": "https://news.google.com/rss/articles/XYZ",
                   "gnews": True, "publisher": "Nature Medicine", "summary": ""})
    assert strn == "Primary evidence", (et, strn)
    # real journal item stays primary
    assert ev({"title": "An AI model for sepsis detection", "layer": "clinical",
               "source": "npj Digital Medicine", "url": "https://www.nature.com/articles/x", "summary": ""})[1] == "Primary evidence"
    # RWE repository (PCORnet) stays primary despite 'Other' source_type
    assert ev({"title": "Deriving real world insights using EHR and machine learning", "layer": "heor",
               "source": "PCORnet (real-world evidence)", "url": "https://pcornet.org/news/x", "summary": ""})[1] == "Primary evidence"


def test_preprint_precedence():
    """P0-4: a preprint's provenance overrides RWE/RCT title keywords."""
    et, strn = build.classify_evidence({"title": "A real-world evaluation of a video language model",
                                        "layer": "research", "source": "arXiv",
                                        "url": "https://arxiv.org/abs/2608.06361", "summary": ""})
    assert et == "Preprint", (et, strn)


def test_regulatory_subtypes():
    """P0-5: sandbox/programme, enforcement, consultation, rule ≠ generic 'Regulatory guidance'."""
    ev = lambda title: build.classify_evidence({"title": title, "layer": "regulation",
                                                "source": "MHRA — GOV.UK (primary)", "stype": "Regulator", "summary": ""})[0]
    assert ev("Pioneering AI health innovations regulatory sandbox launched") == "Regulatory programme"
    # live regression: a sandbox whose summary mentions 'real-world evidence' must NOT be typed RWE
    assert build.classify_evidence({"title": "Pioneering AI health innovations regulatory sandbox launched",
        "layer": "regulation", "source": "MHRA — GOV.UK (primary)", "stype": "Regulator",
        "summary": "The sandbox lets AI medical devices deploy in live clinical settings to generate real-world evidence."})[0] == "Regulatory programme"
    assert ev("MHRA issues field safety notice and recall for AI device") == "Enforcement / safety"
    assert ev("Agency opens consultation on AI medical device rules") == "Consultation / policy"
    assert ev("Parliament passes AI in healthcare legislation") == "Rule / legislation"
    assert ev("MHRA clarifies regulatory status of ambient voice technologies") == "Regulatory guidance"


def test_geography_no_gnews_query_fallback():
    """P0-6: never infer content-country from a Google-News query's country."""
    # gnews China query, no China token in content → NOT tagged China
    assert build.country_of({"source": "China — reimbursement & payment (NHSA)", "gnews": True,
                             "url": "https://news.google.com/rss/articles/ABC",
                             "title": "Young workers skip cancer screenings as AI replaces the doctor visit",
                             "summary": ""}) is None
    # but explicit in-content geography still wins
    assert build.country_of({"source": "China — reimbursement & payment (NHSA)", "gnews": True,
                             "url": "https://news.google.com/rss/articles/XYZ",
                             "title": "NMPA approves new AI diagnostic in China", "summary": ""}) == "China"


def test_pubmed_pubtype_typing():
    """P0-1: NLM publication type drives evidence typing for PubMed items."""
    ev = lambda pubtype, title="A study": build.classify_evidence(
        {"title": title, "layer": "clinical", "source": "JAMA Network — AI in medicine",
         "stype": "Journal / evidence", "summary": "", "pubtype": pubtype})
    assert ev(["Randomized Controlled Trial", "Journal Article"]) == ("RCT", "Primary evidence")
    assert ev(["Editorial"]) == ("Commentary", "Commentary")
    assert ev(["Systematic Review"]) == ("Systematic review", "Secondary evidence")
    assert ev(["Meta-Analysis"]) == ("Meta-analysis", "Secondary evidence")


def test_pubmed_abstract_out_of_scope():
    """P0-1: with the abstract in summary, an out-of-scope paper is dropped by the relevance gate."""
    battery = {"title": "High-Entropy Engineering of Phosphate Based Polyanion Cathode Materials",
               "summary": "We report a sodium-ion battery cathode with improved cycling using machine learning to optimise composition.",
               "layer": "heor", "source": "PubMed — AI × HTA/HEOR", "url": "https://pubmed.ncbi.nlm.nih.gov/1/"}
    kept = build.relevance_gate([battery])
    assert battery not in kept, "battery/materials paper should be gated out via its abstract"


# --- P1 remediation (audit v3.1) ---------------------------------------------
def test_litigation_type_and_ranking():
    """P1-7: a court case is 'Legal / litigation', not a coverage decision, and gets no access boost."""
    court = {"title": "Court Examines AI Discovery in Medicare Advantage Coverage Decision Case",
             "layer": "access", "source": "CMS coverage determinations (NCD/LCD) — AI",
             "url": "https://news.google.com/rss/articles/ABC", "summary": "", "date": ""}
    assert build.classify_evidence(court)[0] == "Legal / litigation"
    _, reasons = build.rank_score(court)
    assert "Reimbursement / coverage" not in reasons, reasons
    # a genuine coverage decision DOES get the boost
    cov = {"title": "CMS finalises NCD covering the AI diagnostic", "layer": "access",
           "source": "CMS coverage determinations (NCD/LCD) — AI", "url": "https://cms.gov/x", "summary": "", "date": ""}
    assert "Reimbursement / coverage" in build.rank_score(cov)[1]


def test_commentary_excluded():
    """Commentary is EXCLUDED from the feed (not parked in research/industry) — taxonomy hierarchy."""
    comment = {"title": "Artificial intelligence as a new commercial determinant of health",
               "layer": "clinical", "source": "BMJ — AI in medicine", "summary": "", "pubtype": []}
    rct = {"title": "A randomized controlled trial of an AI sepsis alert", "layer": "clinical",
           "source": "npj Digital Medicine", "summary": "", "pubtype": ["Randomized Controlled Trial"]}
    kept = build.refine_commentary_layer([comment, rct])
    assert comment not in kept, "commentary should be excluded"
    assert rct in kept, "a real RCT should stay"


def test_research_precision_reviews_to_clinical():
    """Research = models/methods/benchmarks; evidence-synthesis reviews route to clinical."""
    items = [
        {"title": "MedPixel: a unified pixel-language model for medical imaging", "layer": "research",
         "source": "arXiv", "url": "https://arxiv.org/abs/1", "summary": ""},
        {"title": "Deep learning for diabetic retinopathy screening: a systematic review", "layer": "research",
         "source": "PubMed — AI × HTA/HEOR", "url": "https://pubmed.ncbi.nlm.nih.gov/2/", "summary": "",
         "pubtype": ["Systematic Review"]}]
    build.refine_research_precision(items)
    assert items[0]["layer"] == "research", "a model preprint stays in research"
    assert items[1]["layer"] == "clinical", "an evidence-synthesis review leaves research"


def test_scrape_nav_rejected():
    """P1-9: navigation/topic/index hrefs are rejected by the scrape guard."""
    assert build._SCRAPE_NAV_RE.search("/heor-resources/heor-by-topic-new/digital-health-devices-and-diagnostics")
    assert build._SCRAPE_NAV_RE.search("/strategic-initiatives/topics/artificial-intelligence")
    # a genuine article/report slug is NOT rejected
    assert not build._SCRAPE_NAV_RE.search("/heor-resources/good-practices/article/quantitative-benefit-risk")


def test_filename_title_guard():
    """P1-10: filename-like / non-article titles are dropped by the relevance gate."""
    junk = {"title": "ListS_SFOPH-AI use for skin cancer", "summary": "", "layer": "heor",
            "source": "INAHTA (HTA network)", "url": "https://www.inahta.org/download/lists_sfoph/"}
    assert junk not in build.relevance_gate([junk])
    assert build._FILENAME_TITLE_RE.search("guidance_document.pdf")
    assert not build._FILENAME_TITLE_RE.search("NICE recommends the AI diagnostic for NHS use")


def test_regulation_gnews_query_non_regulatory():
    """E4/E5a: a non-regulatory story from a regulator-NAMED Google-News query is routed to industry,
    while native regulator feeds and genuinely regulatory query items stay in regulation."""
    items = [
        # gnews query whose name carries a regulator token (ANVISA) but the item is a launch
        {"title": "General Hospital of Mexico Launches AI Research Center", "layer": "regulation",
         "source": "LATAM — device authorisation (ANVISA / COFEPRIS)",
         "url": "https://news.google.com/rss/articles/AAA", "gnews": True, "summary": ""},
        # gnews regulator-named query, but genuinely regulatory → stays
        {"title": "CDSCO issues guidance clarifying the regulatory pathway for AI software",
         "layer": "regulation", "source": "India — device authorisation & AI guidance (CDSCO / ICMR)",
         "url": "https://news.google.com/rss/articles/BBB", "gnews": True, "summary": ""},
        # native regulator feed (not gnews) → always kept
        {"title": "MHRA update on health tech", "layer": "regulation",
         "source": "MHRA — GOV.UK (primary)", "url": "https://www.gov.uk/x", "summary": ""},
    ]
    build.refine_regulation_layer(items)
    assert items[0]["layer"] == "industry", "non-reg launch via regulator-named query should leave regulation"
    assert items[1]["layer"] == "regulation", "genuine regulatory guidance should stay"
    assert items[2]["layer"] == "regulation", "native regulator feed should always stay"


def test_pubmed_health_relevance_required():
    """Cat-3 fix: a PubMed item with no health signal is dropped even from an AI-native source."""
    ewaste = {"title": "Donor-acceptor cationic porous organic polymers for photo-enhanced gold recovery from electronic waste",
              "summary": "A machine-learning-optimised polymer for selective gold adsorption from e-waste leachate.",
              "layer": "heor", "source": "PubMed — AI × HTA/HEOR", "url": "https://pubmed.ncbi.nlm.nih.gov/9/"}
    assert ewaste not in build.relevance_gate([ewaste])
    health = {"title": "Cost-effectiveness of an AI triage tool in the emergency department",
              "summary": "We assessed patient outcomes and costs.", "layer": "heor",
              "source": "PubMed — AI × HTA/HEOR", "url": "https://pubmed.ncbi.nlm.nih.gov/10/"}
    assert health in build.relevance_gate([health])


def test_regulation_type_keyed_on_stage():
    """Cat-2/5 fix: an item routed to industry is not typed 'Regulatory guidance' just because its
    source name carries a regulator token."""
    et, _ = build.classify_evidence({"title": "How AI Is Flipping Power Dynamics in Modern Healthcare",
        "layer": "industry", "source": "LATAM — device authorisation (ANVISA / COFEPRIS)",
        "url": "https://news.google.com/rss/articles/ZZZ", "summary": ""})
    assert et != "Regulatory guidance", et
    # a genuine regulation-stage item still types as regulatory
    assert build.classify_evidence({"title": "MHRA issues guidance on AI devices", "layer": "regulation",
        "source": "MHRA — GOV.UK (primary)", "stype": "Regulator", "summary": ""})[0] == "Regulatory guidance"


def test_commentary_industry_excluded():
    """Industry-stage opinion/commentary is excluded (not left in Industry); commercial news stays."""
    op = {"title": "Opinion: AI won't enhance physician autonomy. It will diminish it",
          "layer": "industry", "source": "STAT — Health Tech", "summary": "", "pubtype": []}
    fund = {"title": "HealthSnap raises $25M for AI virtual care", "layer": "industry",
            "source": "MobiHealthNews", "summary": "", "pubtype": []}
    kept = build.refine_commentary_layer([op, fund])
    assert op not in kept, "industry opinion should be excluded"
    assert fund in kept, "a funding story stays in industry"


def test_heor_requires_economic_signal():
    """Decision 1: HEOR needs an explicit economic/value signal; bare workflow/efficiency is not HEOR."""
    items = [
        {"title": "AI in dermatologic pharmacokinetics: quantitative modeling and optimization of therapeutics",
         "layer": "heor", "source": "PubMed — AI × HTA/HEOR", "summary": ""},
        {"title": "An AI tool improves workflow efficiency and productivity in radiology",
         "layer": "heor", "source": "PubMed — AI × HTA/HEOR", "summary": ""},
        {"title": "Cost-effectiveness and budget impact of an AI triage tool",
         "layer": "heor", "source": "PubMed — AI × HTA/HEOR", "summary": ""},
    ]
    build.refine_heor_layer(items)
    assert items[0]["layer"] == "clinical", "PK paper with no economics should leave HEOR"
    assert items[1]["layer"] == "clinical", "bare workflow/efficiency is not HEOR"
    assert items[2]["layer"] == "heor", "genuine cost-effectiveness stays HEOR"


def test_industry_to_access_override():
    """Decision 2: genuine coverage/payment/procurement/funding routes Industry → Access; deployment stays."""
    items = [
        {"title": "NHS Supply Chain awards national procurement framework for AI diagnostics", "layer": "industry", "source": "MedTech Dive", "summary": ""},
        {"title": "CMS finalises reimbursement coding for the AI algorithm", "layer": "industry", "source": "STAT — Health Tech", "summary": ""},
        {"title": "Hospital rolls out AI scribe across its clinics", "layer": "industry", "source": "MobiHealthNews", "summary": ""},
    ]
    build.refine_industry_to_access(items)
    assert items[0]["layer"] == "access"
    assert items[1]["layer"] == "access"
    assert items[2]["layer"] == "industry", "ordinary deployment stays industry"


def test_industry_to_regulation_canonical():
    """Decision 3: regulatory-event stories route Industry → Regulation; commercial-primary stays."""
    items = [
        {"title": "London launches AI health regulatory sandbox for NHS innovation", "layer": "industry", "source": "AI health funding programmes", "summary": ""},
        {"title": "Are AI scribes medical devices? U.K. regulator weighs in", "layer": "industry", "source": "STAT — Health Tech", "summary": ""},
        {"title": "AI imaging startup raises $40M after FDA clearance", "layer": "industry", "source": "MobiHealthNews", "summary": ""},
    ]
    build.refine_industry_to_regulation(items)
    assert items[0]["layer"] == "regulation"
    assert items[1]["layer"] == "regulation"
    assert items[2]["layer"] == "industry", "funding-primary story stays industry despite mentioning clearance"


def test_education_dropped_unless_commercial():
    """Decision 4: pure education/training programmes are dropped unless they carry a commercial signal."""
    edu = {"title": "CEP IIT Delhi Announces the Launch of Batch 2 of its Executive Programme for AI in Healthcare",
           "layer": "industry", "source": "The Batch", "url": "https://x", "summary": ""}
    assert edu not in build.relevance_gate([edu])
    edu_funded = {"title": "AI training programme launches with $10M funding and hospital partnership",
                  "layer": "industry", "source": "MobiHealthNews", "url": "https://y", "summary": ""}
    assert edu_funded in build.relevance_gate([edu_funded])


def test_clinical_economic_to_heor():
    """Cat-2 boundary: a clinical study whose primary contribution is an economic evaluation → HEOR."""
    items = [
        {"title": "Cost-effectiveness of an AI skin-cancer triage tool", "layer": "clinical", "source": "PubMed — AI × HTA/HEOR", "summary": ""},
        {"title": "A prospective diagnostic evaluation of an AI pancreatic-cyst classifier", "layer": "clinical", "source": "AI/ML intervention trials", "summary": ""},
    ]
    build.refine_clinical_to_heor(items)
    assert items[0]["layer"] == "heor", "economic evaluation → HEOR"
    assert items[1]["layer"] == "clinical", "a clinical diagnostic study stays clinical"


def test_methodological_ai_to_research():
    """Cat-1 vs Cat-2: methodological AI (reporting guideline, software, RAG, safety) → research, when
    there is no patient/clinical-validation signal; a patient study stays clinical."""
    def lay(title):
        items = [{"title": title, "layer": "clinical", "source": "medRxiv — Health Informatics",
                  "url": "https://www.medrxiv.org/x", "summary": ""}]
        build.refine_method_papers(items)
        return items[0]["layer"]
    assert lay("CiteSure: a biomedical retrieval-augmented RAG method") == "research"
    assert lay("The CINEX consensus guideline for reporting clinical informatics") == "research"
    assert lay("A software package for rigorous survival analysis") == "research"
    assert lay("A prospective trial of an AI sepsis alert in ICU patients") == "clinical"   # patient signal → stays


def test_acceptance_studies_excluded():
    """Cat-2 boundary: acceptance/attitude studies are commentary (excluded), not clinical evidence."""
    et = build.classify_evidence({"title": "Public Acceptance of Artificial Intelligence in Health Care",
                                  "layer": "clinical", "source": "JAMA Network — AI in medicine",
                                  "stype": "Journal / evidence", "summary": ""})[0]
    assert et == "Commentary", et


def test_arxiv_health_specificity():
    """Cat-1 health-specificity: arXiv research must be MATERIALLY biomedical (title term); generic AI
    benchmarks are excluded even if they mention health in a multi-domain benchmark."""
    def kept(title):
        i = {"title": title, "summary": "spans natural science, healthcare and engineering domains",
             "layer": "research", "source": "arXiv", "url": "https://arxiv.org/abs/1"}
        return i in build.relevance_gate([i])
    # generic AI benchmarks → excluded (health mention only in the abstract/motivation)
    assert not kept("Avalon-ToM-Bench: Evaluating Theory of Mind via Asymmetric Game Mechanics")
    assert not kept("Sci-VBench: Reasoning-Intensive Video Generation in Science Domains")
    assert not kept("Decoding-Level Taboo: A Diagnostic Stress Test for LLM Robustness")
    # materially biomedical arXiv research → kept
    assert kept("MedPixel: A Unified Pixel-Language Model for Medical Reasoning")
    assert kept("Deep Multimodal Wearable Sensor Fusion for Body-Focused Repetitive Behaviors")
    assert kept("Disentangling Co-Occurring Retinal Pathologies")


def test_safety_surveillance_to_regulation():
    """Cat-4 boundary: postmarketing safety surveillance → Regulation, not HEOR; value/RWE stays HEOR."""
    items = [
        {"title": "Integrating Human and AI for Robust Postmarketing Safety Surveillance Systems",
         "layer": "heor", "source": "FDA Sentinel (real-world evidence)", "summary": ""},
        {"title": "Deriving real-world insights to inform trials using EHR and machine learning",
         "layer": "heor", "source": "PCORnet (real-world evidence)", "summary": ""},
        {"title": "Cost-effectiveness of an AI triage tool", "layer": "heor", "source": "PubMed — AI × HTA/HEOR", "summary": ""},
    ]
    build.refine_safety_surveillance_to_regulation(items)
    assert items[0]["layer"] == "regulation", "postmarketing safety surveillance → regulation"
    assert items[1]["layer"] == "heor", "comparative-effectiveness RWE stays HEOR"
    assert items[2]["layer"] == "heor", "economic evaluation stays HEOR"


def test_workforce_advocacy_excluded():
    """Cat-6 boundary: workforce/adoption-advocacy commentary is excluded; a real commercial signal stays."""
    et = build.classify_evidence({"title": "Nurses seek a seat at the table as they fight expanding clinical AI",
                                  "layer": "industry", "source": "STAT — Health Tech", "summary": ""})[0]
    assert et == "Commentary", et
    et2 = build.classify_evidence({"title": "AI won't fix nurse burnout. Nurses will",
                                   "layer": "industry", "source": "Fierce Healthcare", "summary": ""})[0]
    assert et2 == "Commentary", et2
    # a genuine commercial story stays a market signal
    keep = build.classify_evidence({"title": "Nursing-AI vendor Hospital IQ raises $30M Series B",
                                     "layer": "industry", "source": "MobiHealthNews", "summary": ""})[0]
    assert keep == "Funding round", keep


def test_event_cluster_collapse():
    """Synonym-worded duplicates of one MHRA event collapse to the primary source; unrelated stays."""
    items = [
        {"title": "MHRA clarifies how existing medical device law applies to AVT", "source": "MHRA (UK)",
         "url": "https://news.google.com/rss/a", "date": "2026-08-10", "layer": "regulation"},
        {"title": "AI scribes used to take notes are not medical devices, MHRA says", "source": "MHRA (UK)",
         "url": "https://news.google.com/rss/b", "date": "2026-08-10", "layer": "regulation"},
        {"title": "MHRA clarifies regulatory status of ambient voice technologies used in the NHS",
         "source": "MHRA — GOV.UK (primary)", "url": "https://www.gov.uk/x", "date": "2026-08-10", "layer": "regulation"},
        # unrelated MHRA item (different topic) must NOT be merged
        {"title": "MHRA calls for regulation of AI in healthcare", "source": "MHRA (UK)",
         "url": "https://news.google.com/rss/c", "date": "2026-08-10", "layer": "regulation"},
        # AVT topic but different body (NHS CLEAR pilot, not MHRA) must NOT be merged
        {"title": "National CLEAR Programme launches NHS pilot to evaluate AVT", "source": "NIST AI risk",
         "url": "https://news.google.com/rss/d", "date": "2026-08-10", "layer": "regulation"},
    ]
    out = build.collapse_event_clusters(items)
    titles = [i["title"] for i in out]
    assert len(out) == 3, titles   # 3 MHRA-AVT items → 1, plus the 2 unrelated
    # the kept representative is the GOV.UK primary source
    assert any("ambient voice technologies used in the NHS" in t for t in titles)
    assert not any("existing medical device law applies to AVT" in t for t in titles)
    assert any("calls for regulation of AI" in t for t in titles)     # unrelated MHRA kept
    assert any("National CLEAR" in t for t in titles)                 # different body kept


def test_event_cluster_sandbox():
    """The UK/NHS AI-health regulatory sandbox, reported two ways, collapses to the GOV.UK primary."""
    items = [
        {"title": "Pioneering AI health innovations regulatory sandbox launched", "source": "MHRA — GOV.UK (primary)",
         "url": "https://www.gov.uk/government/news/pioneering", "date": "2026-08-10", "layer": "regulation"},
        {"title": "London launches AI health regulatory sandbox for NHS innovation", "source": "AI health funding programmes",
         "url": "https://news.google.com/rss/x", "date": "2026-08-10", "layer": "industry"},
        {"title": "National CLEAR Programme launches NHS pilot to evaluate AVT", "source": "NIST AI risk",
         "url": "https://news.google.com/rss/y", "date": "2026-08-10", "layer": "regulation"},
    ]
    out = build.collapse_event_clusters(items)
    titles = [i["title"] for i in out]
    assert len(out) == 2, titles   # 2 sandbox items → 1 (GOV.UK), plus the unrelated CLEAR pilot
    assert any("Pioneering" in t for t in titles)          # GOV.UK primary kept
    assert not any("London launches" in t for t in titles) # syndicated dropped
    assert any("National CLEAR" in t for t in titles)      # different topic kept


def test_digest_demotes_litigation():
    """Featured-story digest: genuine regulatory/coverage actions rank ABOVE litigation."""
    reg = {"id": "r1", "title": "MHRA clarifies medical device status of AI scribes", "summary": "",
           "layer": "regulation", "source": "MHRA (UK)"}
    lit = {"id": "l1", "title": "Court examines AI discovery in Medicare Advantage coverage case",
           "summary": "", "layer": "access", "source": "CMS coverage determinations (NCD/LCD) — AI"}
    o = {"clears": [], "econ": [], "reg": [lit, reg]}   # litigation listed FIRST in the source data
    picks = build._digest(o)
    ids = [it["id"] for _, it in picks]
    why = {it["id"]: w for w, it in picks}
    assert ids.index("r1") < ids.index("l1"), "regulatory action must be featured before litigation"
    assert why["l1"] == "Legal / litigation"
    assert why["r1"] == "Regulatory actions"


def test_pharma_drug_approval_dropped():
    """2.44 Defect A: pharmaceutical drug authorisations (e.g. a GLP-1 weight-loss pill) are out of
    scope even when a vendor NAME contains 'AI'; a genuine AI-device clearance that mentions a drug stays."""
    drug = {"title": "MedPal AI Highlights UK MHRA Approval of Eli Lilly's Orforglipron as Second Oral "
                     "GLP-1 Weight Loss Pill in Two Months",
            "layer": "regulation", "source": "MHRA (UK)", "url": "https://news.google.com/rss/x", "summary": ""}
    assert drug not in build.relevance_gate([drug]), "GLP-1 drug approval must be dropped"
    # a real AI-device clearance that happens to mention a drug is KEPT (AI-device token rescues it)
    dev = {"title": "FDA clears AI algorithm for insulin dosing in type 2 diabetes",
           "layer": "regulation", "source": "openFDA device clearances", "url": "https://accessdata.fda.gov/x",
           "summary": ""}
    assert dev in build.relevance_gate([dev]), "AI-device clearance stays in scope"
    # a drug-DISCOVERY AI paper that merely mentions a molecule (no approval) is NOT caught by the guard
    disc = {"title": "A machine-learning model for GLP-1 receptor agonist discovery",
            "layer": "research", "source": "arXiv", "url": "https://arxiv.org/abs/2", "summary": ""}
    assert build._DRUG_APPROVAL_RE.search(disc["title"]) is None, "discovery paper is not an approval event"


def test_reference_guide_not_featured():
    """2.44 Defect B: ICLG-style 'Laws and Regulations 2026' reference chapters are not regulator ACTIONS
    and must never headline the featured card; a genuine regulator action is featured instead."""
    ref = {"id": "g1", "title": "Korea - Digital Health Laws and Regulations 2026", "summary": "",
           "layer": "regulation", "source": "APAC AI device regulation & reimbursement",
           "url": "https://news.google.com/rss/x"}
    act = {"id": "a1", "title": "MHRA clarifies regulatory status of ambient voice technologies in the NHS",
           "summary": "", "layer": "regulation", "source": "MHRA — GOV.UK (primary)",
           "url": "https://www.gov.uk/government/news/x"}
    o = {"clears": [], "econ": [], "reg": [ref, act]}
    picks = build._digest(o)
    whys = {it["id"]: w for w, it in picks}
    assert "g1" not in whys, "reference guide must be excluded from the digest"
    assert whys.get("a1") == "Regulatory actions"


def test_featured_prefers_primary_url():
    """2.44 Defect B: the featured pick prefers a primary-source (non-Google-News) link even when the
    freshest digest item is a Google-News redirect."""
    reg = build._REFERENCE_GUIDE_RE
    assert reg.search("Korea - Digital Health Laws and Regulations 2026")
    assert reg.search("USA Digital Health Legal Guide")
    assert not reg.search("MHRA clarifies regulatory status of AI scribes")


def test_authorisation_counts_news_reported_fda():
    """2.45 Analysis #1: a genuine FDA authorisation reported via NEWS counts toward the Authorisation
    gate and the FDA feed (not only openFDA-API items); a rule/requirement change does not."""
    denovo = {"title": "FDA Grants De Novo Authorization for AI-Based Coronary Inflammation Quantification",
              "layer": "regulation", "source": "AI-enabled device clearances", "summary": "", "url": "https://news.google.com/x"}
    diagnos = {"title": "DIAGNOS Receives Health Canada Medical Device Licence for CARA System",
               "layer": "regulation", "source": "Canada — CADTH & Health Canada", "summary": "", "url": "https://x"}
    rule = {"title": "CDSCO's New Rules: AI Diagnostic Software Now Needs Medical Device Licence",
            "layer": "regulation", "source": "India — device authorisations", "summary": "", "url": "https://y"}
    guidance = {"title": "MHRA calls for regulation of AI in healthcare",
                "layer": "regulation", "source": "MHRA (UK)", "summary": "", "url": "https://z"}
    assert build._is_device_authorisation(denovo)
    assert build._is_device_authorisation(diagnos)
    assert not build._is_device_authorisation(rule), "a 'now needs a licence' rule is not a product authorisation"
    assert not build._is_device_authorisation(guidance), "a call for regulation is not an authorisation"
    # FDA-specific: only the FDA De Novo, not the Health Canada licence
    assert build._is_fda_authorisation(denovo)
    assert not build._is_fda_authorisation(diagnos)


def test_econ_trial_denominator_clinical_only():
    """2.45 Analysis #2: the 'N AI trials' denominator counts CLINICAL-stage trials only, so a trial
    reclassified to HEOR (a cost-effectiveness study) is not counted as a trial-with-no-economic-endpoint."""
    items = [
        {"title": "A prospective AI sepsis-alert trial", "layer": "clinical", "source": "ClinicalTrials.gov",
         "url": "https://clinicaltrials.gov/ct2/show/NCT1", "summary": ""},
        {"title": "SloMo2: Implementation, Effectiveness, and Cost-effectiveness Study", "layer": "heor",
         "source": "ClinicalTrials.gov", "url": "https://clinicaltrials.gov/ct2/show/NCT2",
         "summary": "cost-effectiveness of a digital tool"},
    ]
    o = build.overview_stats(items)
    assert len(o["trials"]) == 1, "the HEOR-reclassified cost-effectiveness study is excluded from the trial denominator"


def test_cardiology_topic_matches_specialty_scan():
    """2.45 Analysis #3: the cardiology-ai follow-topic recognises the same terms as the specialty
    tally (coronary/ECG/echo), so the two do not disagree on the same 'Cardiology' label."""
    pred = build.TOPIC_BY_SLUG["cardiology-ai"]["pred"]
    coronary = {"title": "FDA De Novo for AI coronary inflammation quantification", "summary": "",
                "layer": "regulation", "source": "x", "url": "https://x"}
    assert pred(coronary), "a coronary-artery AI item is a cardiology item in both tallies"


import validate_build   # noqa: E402  (repo-root module; sys.path patched above)


def _vmk(n, **k):
    d = {"id": f"id{n}", "title": "A prospective RCT of an AI sepsis alert in ICU patients",
         "url": f"https://example.org/{n}", "source": "NEJM AI", "summary": "",
         "layer": "clinical", "date": "2026-08-10", "score": 100 - n}
    d.update(k)
    d["etype"], d["strength"] = build.classify_evidence(d)
    d["relevance"] = build.healthcare_relevance(d)
    d["modality"] = build.ai_modality(d)
    d["maturity"], d["maturity_lab"] = build.evidence_maturity(d)
    d["topics"] = [t["slug"] for t in build.TOPICS if t["pred"](d)]
    return d


def _clean_items():
    return [
        _vmk(1, url="https://clinicaltrials.gov/ct2/show/NCT1", source="ClinicalTrials.gov"),
        _vmk(2, title="Cost-effectiveness of an AI triage tool", layer="heor", source="Value in Health"),
        _vmk(3, title="MHRA clarifies regulatory status of AI scribes", layer="regulation",
             url="https://www.gov.uk/government/news/x", source="MHRA — GOV.UK (primary)", date="2026-08-09"),
        _vmk(4, title="Novo Nordisk, AWS launch AI drug discovery hub", layer="industry",
             source="Fierce Healthcare"),
    ]


def _render_html(items, o):
    """Minimal stand-in for docs/index.html carrying the exact anchors the R/Z layers parse."""
    import json as _j
    n = len(items)
    # 2026-12-16: mirror the Briefing's Figure 1 bars and Key points (the mock shows ITEMS per domain, so a test
    # that groups reports into one event sees the mismatch R05 must catch)
    e = o.get("events_total", n)
    tiles = ('<section class="kp"><ul>'
             f'<li>{e} developments were detected across monitored sources.</li>'
             f'<li>{o["layers"].get("clinical", 0)} were clinical studies.</li></ul></section>'
             + "".join(f'<button class="hb" data-goto="feed" data-layer="{k}"><span class="hb-v" '
                       f'data-events="{o["layers"].get(k, 0)}">{o["layers"].get(k, 0)}</span></button>'
                       for k in build.LAYERS))
    feat = build.select_featured(o)
    topstory = (f'<div class="topstory" data-open="{feat[1]["url"]}">{feat[1]["title"]}</div>'
                if feat else '<div class="topstory quiet">A quiet day</div>')
    hrefs = "".join(f'<a class="tbrow" href="{i["url"]}">{i["title"]}</a>' for i in items)
    return (f'<div class="sub">Updated x · {e} developments ({n} items)</div>{topstory}'
            f'<div class="brief">{tiles}</div>{hrefs}'
            f'<div id="view-feed"><button class="tab">Evidence <span class="tabcount">({n})</span></button>'
            f'<p class="dl-line">{n} rule-classified items; every row links to its source.</p></div>'
            f'<script>const ITEMS={_j.dumps(items)};const TOPIC_LABELS={{}};</script>')


def _vbuild(items, rendered=True):
    o = build.overview_stats(items)
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items),
            "check_links": False}   # no network in tests
    html = _render_html(items, o) if rendered else None
    return validate_build.run_validation(
        items, o, {"contributing": 3, "expected": 5, "failed": []}, meta, build, rendered_html=html)


def test_validator_clean_build_passes():
    """2.46: a well-formed build (data + rendered page) raises no validation ERRORs."""
    r = _vbuild(_clean_items())
    assert not r.errors, "clean build should have no errors: " + str([(i.code, i.detail) for i in r.errors])
    assert r.checks_run == 12, "all layers should run on a clean build"


# --------- MUTATION TESTS: prove each check is SENSITIVE to the defect it targets ---------
def _codes_after(mutate, rendered=True):
    items = _clean_items()
    o_html = mutate(items)   # mutate may return a replacement rendered-html string
    o = build.overview_stats(items)
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items),
            "check_links": False}
    html = o_html if isinstance(o_html, str) else (_render_html(items, o) if rendered else None)
    r = validate_build.run_validation(items, o, {"contributing": 3, "expected": 5, "failed": []},
                                      meta, build, rendered_html=html)
    return {i.code for i in r.issues}


def test_mut_missing_id():
    assert "E01_missing_field" in _codes_after(lambda it: it[0].__setitem__("id", ""))


def test_mut_duplicate_url():
    assert "E04_duplicate_url" in _codes_after(lambda it: it[1].__setitem__("url", it[0]["url"]))


def test_mut_future_date():
    assert "E05_future_date" in _codes_after(lambda it: it[0].__setitem__("date", "2099-01-01"))


def test_mut_bad_stage():
    assert "E06_bad_stage" in _codes_after(lambda it: it[0].__setitem__("layer", "nonsense"))


def test_mut_inject_drug_approval():
    def m(it):
        it[2]["title"] = "MedPal AI Highlights MHRA Approval of Orforglipron GLP-1 Weight Loss Pill"
    assert "S01_drug_approval_leak" in _codes_after(m)


def test_mut_bad_facet_value():
    assert "F01_strength_vocab" in _codes_after(lambda it: it[0].__setitem__("strength", "Totally Made Up"))


def test_mut_homepage_count_altered():
    """H05 fires when the derived regulatory tile disagrees with the recomputed feed count."""
    items = _clean_items()
    o = build.overview_stats(items)
    o["layers"]["regulation"] = 999          # corrupt the derived Home metric
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items),
            "check_links": False}
    codes = {i.code for i in validate_build.run_validation(
        items, o, {"contributing": 3, "expected": 5, "failed": []}, meta, build,
        rendered_html=_render_html(items, o)).issues}
    assert "H05_regulatory_metric" in codes or "A01_stage_sum" in codes


def test_mut_render_count_mismatch():
    # the page shows a stale/incorrect item count
    def m(it):
        o = build.overview_stats(it)
        html = _render_html(it, o).replace(f"({len(it)} items)", "(999 items)")
        return html
    assert "R01_item_count" in _codes_after(m)


def test_mut_embedded_foreign_id():
    # the embedded ITEMS payload contains an id absent from the dataset
    def m(it):
        o = build.overview_stats(it)
        html = _render_html(it, o).replace('"id": "id1"', '"id": "GHOST"')
        return html
    codes = _codes_after(m)
    assert "R02_embedded_ids" in codes


def test_mut_featured_not_rendered():
    # a build where the featured story's id is missing from the rendered payload
    import datetime as _dt

    def m(it):
        for x in it:                                                             # two slots filled, so they show
            x["date"] = _dt.datetime.now(_dt.timezone.utc).date().isoformat()
            x["_text"] = "An AI tool."                                           # read by the relevance gate
        o = build.overview_stats(it)
        feat = build.shown_slots(o)[0]["item"]
        html = _render_html(it, o).replace(f'"id": "{feat["id"]}"', '"id": "MOVED"')
        return html
    assert "R03_featured_rendered" in _codes_after(m)


def test_mut_metric_tile_wrong():
    # the rendered regulatory tile shows the wrong number
    def m(it):
        import re as _re
        o = build.overview_stats(it)
        html = _render_html(it, o)
        return _re.sub(r'(data-layer="regulation"><span class="hb-v" data-events=")\d+',
                       r'\g<1>77', html)
    assert "R05_figure_bar" in _codes_after(m)


def test_metric_tile_counts_events_when_reports_are_grouped():
    # 2.72: two reports of one regulatory development are one event; the tile shows 1 and R05 recomputes 1
    import re as _re

    def grouped(it):
        it.append(dict(it[2], id="v3b", url="https://example.org/report", source="Industry press",
                       title="Press report: MHRA clarifies regulatory status of AI scribes"))
        it[2]["cluster_id"] = it[-1]["cluster_id"] = "ev-" + it[2]["id"]
        o = build.overview_stats(it)
        return _render_html(it, o)                                     # mock bar shows items (2)
    assert "R05_figure_bar" in _codes_after(grouped)

    def grouped_events(it):
        html = grouped(it)
        return _re.sub(r'(data-layer="regulation"><span class="hb-v" data-events=")\d+', r'\g<1>1', html)
    assert "R05_figure_bar" not in _codes_after(grouped_events)

def test_mut_featured_slot_filler():
    # no item qualifies for a featured slot, but the page renders one (filler)
    def m(it):
        o = build.overview_stats(it)
        return _render_html(it, o) + '<span class="art-flag">Featured \u00b7 Regulatory</span>'
    assert "Z01_featured_slots" in _codes_after(m)
    assert "Z01_featured_slots" not in _codes_after(lambda it: None)


def test_mut_embedded_shape_not_count():
    """R02 shape guard: a parseable-but-malformed ITEMS (list of non-objects) is flagged as a SHAPE
    error, not misreported as a count mismatch."""
    def m(it):
        import re as _re
        o = build.overview_stats(it)
        html = _render_html(it, o)
        return _re.sub(r"const ITEMS=\[.*?\];const TOPIC_LABELS=",
                       "const ITEMS=[1,2,3];const TOPIC_LABELS=", html, flags=_re.S)
    codes = _codes_after(m)
    assert "R02_embedded_shape" in codes
    assert "R02_embedded_count" not in codes, "shape failure must not masquerade as a count mismatch"


def test_mut_integrity_shortcircuits_downstream():
    """An item-integrity error (E04) skips H/A/R/Z/X — skipped ≠ passed — and records canonical codes."""
    items = _clean_items()
    items[1]["url"] = items[0]["url"]          # duplicate URL → E04
    o = build.overview_stats(items)
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items),
            "check_links": False}
    r = validate_build.run_validation(items, o, {"contributing": 3, "expected": 5, "failed": []},
                                      meta, build, rendered_html=_render_html(items, o))
    codes = {i.code for i in r.issues}
    assert "E04_duplicate_url" in codes
    assert r.layers_skipped == ["H", "A", "R", "Z", "X"]
    assert not any(c[0] in "HARZX" and c[1].isdigit() for c in codes), "no downstream codes should fire"


def test_selftest_detects_exact_code_and_isolates_production():
    """The opt-in self-test injects a defect into a COPY, asserts EXACTLY the expected code is added,
    and never mutates the caller's items (production isolation invariant)."""
    items = _clean_items()
    o = build.overview_stats(items)
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items)}
    urls_before = [i["url"] for i in items]
    for code in ("E04_duplicate_url", "E05_future_date", "E06_bad_stage"):
        rep, detected, delta, expected = validate_build.run_selftest(
            items, o, {"contributing": 3, "expected": 5, "failed": []}, meta, build,
            rendered_html=_render_html(items, o), expected_code=code)
        assert detected, f"{code}: expected exactly that code, got delta {sorted(delta)}"
        assert delta == {code}
        assert rep.status_dict()["email_trigger"] is True
    # production isolation: the caller's items are byte-for-byte unchanged
    assert [i["url"] for i in items] == urls_before, "self-test must not mutate the real items"


def test_selftest_flags_broken_validator():
    """detected is False when the expected code does NOT actually appear — proving the self-test isn't
    rigged to always pass. If a check were blinded so the injected defect produced nothing, run_selftest
    returns detected=False, which is the signal build.py uses to fail the run and withhold publish."""
    items = _clean_items()
    o = build.overview_stats(items)
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items)}
    orig = validate_build._inject
    try:
        validate_build._inject = lambda copy_items, code: None   # simulate the defect not being caught
        _, detected, delta, _ = validate_build.run_selftest(
            items, o, {"contributing": 3, "expected": 5, "failed": []}, meta, build,
            rendered_html=_render_html(items, o), expected_code="E04_duplicate_url")
        assert detected is False and "E04_duplicate_url" not in delta
    finally:
        validate_build._inject = orig


def test_news_routed_out_of_clinical():
    """2.47 (b): a News/VC/policy item that landed in an evidence stage is routed to industry; a real
    trial and a real journal study are left in clinical."""
    news = {"title": "Digital health VC hits $7.4B in H1 2026 as AI agents capture funding",
            "layer": "clinical", "source": "AI in HTA & market access",
            "url": "https://news.google.com/rss/x", "summary": ""}
    trial = {"title": "AI-assisted MRI trial for stroke triage", "layer": "clinical",
             "source": "AI/ML intervention trials", "url": "https://clinicaltrials.gov/ct2/show/NCT9", "summary": ""}
    build.refine_news_out_of_evidence([news, trial])
    assert news["layer"] == "industry", "a VC/news item must leave the clinical stage"
    assert trial["layer"] == "clinical", "a real trial stays clinical"


def test_coherence_check_flags_news_in_evidence():
    """2.47 (a): the validator's coherence check WARNs on a News item sitting in an evidence stage,
    and is silent once it's in industry."""
    bad = _vmk(9, title="Digital health VC hits $7.4B", layer="clinical", source="AI in HTA & market access",
               url="https://news.google.com/rss/9")
    bad["etype"] = "News"
    codes = {i.code for i in _vbuild([bad] + _clean_items()).issues}
    assert "C01_news_in_evidence" in codes
    good = dict(bad); good["layer"] = "industry"
    codes2 = {i.code for i in _vbuild([good] + _clean_items()).issues}
    assert "C01_news_in_evidence" not in codes2


def test_article_date_backfill():
    """2.52 (A14 fix): an undated scraped/RSS item's date is backfilled from the article page's own
    metadata (article:published_time / JSON-LD datePublished / <time datetime>), read from source."""
    class _Resp:
        def __init__(self, t): self.text = t
    samples = {
        "https://a/1": '<head><meta property="article:published_time" content="2026-08-09T10:00:00Z"></head>',
        "https://a/2": '<script type="application/ld+json">{"datePublished":"2026-08-07"}</script>',
        "https://a/3": '<time datetime="2026-08-05T08:00:00-04:00">Aug 5</time>',
        "https://a/4": '<html>no date here</html>',
        "https://news.google.com/x": '<meta property="article:published_time" content="2026-08-09">',
    }
    orig = build.get
    try:
        build.get = lambda url, **k: _Resp(samples[url])
        assert build._article_date("https://a/1") == "2026-08-09"
        assert build._article_date("https://a/2") == "2026-08-07"
        assert build._article_date("https://a/3") == "2026-08-05"
        assert build._article_date("https://a/4") == ""              # honest: no date found
        assert build._article_date("https://news.google.com/x") == ""  # gnews redirect, skipped
    finally:
        build.get = orig


def test_gnews_title_strips_pipe_source_tag():
    """2.49 audit: a trailing ' | Journal' or ' - Publisher' tag is stripped from Google-News titles."""
    import re
    def strip(t):
        t = re.sub(r"\s+-\s+[^-|]{1,60}$", "", t)
        return re.sub(r"\s+\|\s+[^-|]{1,60}$", "", t)
    # BOTH tags stripped, in either order (the real Google-News case)
    assert strip("Digital health in the WHO African Region: a review | JHL - Dove Medical Press") \
        == "Digital health in the WHO African Region: a review"
    assert strip("Some AI story - MobiHealthNews") == "Some AI story"
    assert strip("AI study | Nature Medicine") == "AI study"
    assert strip("AI in imaging: advances and challenges") == "AI in imaging: advances and challenges"  # no tag


def test_validator_flags_title_tag_and_all_undated_source():
    """2.49 audit: E11 flags a residual ' | source' tag; A14 flags a source that is entirely undated."""
    tag = _vmk(7, title="Digital health in Africa: a review | JHL", url="https://ex.org/7")
    codes = {i.code for i in _vbuild([tag] + _clean_items()).issues}
    assert "E11_title_source_tag" in codes
    # A14: 3 items from one source, all undated (distinct source not present in _clean_items)
    und = [_vmk(20 + k, source="Undated Trade Feed", url=f"https://ex.org/f{k}", date="") for k in range(3)]
    for u in und:
        u["date"] = ""
    codes2 = {i.code for i in _vbuild(und + _clean_items()).issues}
    assert "A14_source_all_undated" in codes2


def test_geography_country_maps_to_region():
    """2.49 audit: Egypt/Turkey now map to a region (no country silently drops from 'By region');
    and the A13 guard WARNs if any country lacks a region mapping."""
    assert build.MACRO.get("Egypt") == "Middle East & Africa"
    assert build.MACRO.get("Turkey") == "Europe"
    assert build._CTGOV_GEO.get("Turkey (Türkiye)") == "Turkey"   # malformed label normalised
    # A13 fires when an item has a country but no region
    bad = _vmk(7, layer="clinical", source="AI/ML intervention trials",
               url="https://clinicaltrials.gov/ct2/show/NCTX")
    bad["country"] = "Atlantis"; bad["region"] = ""
    codes = {i.code for i in _vbuild([bad] + _clean_items()).issues}
    assert "A13_country_no_region" in codes


def test_hta_governance_plan_to_regulation():
    """2.49 (#3): an HTA/regulator body's plan/framework for SAFE AI adoption routes from industry to
    regulation; an ordinary company adoption story stays in industry."""
    nice = {"title": "NICE Sets Out Evidence-led Plan to Support Safe and Scalable AI Adoption in the NHS",
            "layer": "industry", "source": "AI in HTA & market access", "url": "https://x", "summary": ""}
    plain = {"title": "Hospital rolls out an AI scheduling tool", "layer": "industry",
             "source": "MedTech Dive", "url": "https://y", "summary": ""}
    build.refine_industry_to_regulation([nice, plain])
    assert nice["layer"] == "regulation"
    assert plain["layer"] == "industry"


def test_opinion_review_to_commentary():
    """2.49 (#5): a policy/opinion piece indexed as a generic 'review' is Commentary (dropped), while a
    genuine clinical review is kept."""
    def et(title, pubtype):
        return build.classify_evidence({"title": title, "layer": "clinical", "source": "PubMed — AI × HTA/HEOR",
                                        "url": "u", "summary": "", "stype": "Journal / evidence", "pubtype": pubtype})[0]
    assert et("Physician burnout in rheumatology: are medical scribes part of the solution?", ["Review"]) == "Commentary"
    assert et("The state of digital health adoption in Nevada: a narrative review", ["Review"]) == "Commentary"
    assert et("Deep learning for diabetic retinopathy: a review of validation studies", ["Review"]) == "Review"


def test_export_uses_publisher_as_source():
    """2.49 (#1): the export/display 'source' is the resolved publisher (accurate attribution). Since
    2026-12-09 the curated query it came from is no longer published ('feed' is always empty)."""
    import tempfile, json
    from pathlib import Path
    it = {"id": "g1", "title": "Some AI story", "url": "https://news.google.com/x", "layer": "industry",
          "source": "LATAM — device authorisation (ANVISA)", "publisher": "El Universal", "date": "2026-08-10",
          "topics": [], "score": 1}
    tmp = Path(tempfile.mkdtemp()); orig = build.DOCS
    try:
        build.DOCS = tmp
        build.write_export([it])
        row = json.loads((tmp / "data" / "feed-latest.json").read_text(encoding="utf-8"))["items"][0]
        assert row["source"] == "El Universal"                       # publisher shown
        assert row["feed"] == ""            # 2026-12-09: the internal feed label is never published (column retired)
    finally:
        build.DOCS = orig


def test_exec_move_requires_action():
    """2.48 (#2): 'Executive move' requires a real appointment/departure — a Q&A with a CMO or an
    'AI retirement' opinion piece is NOT an exec move; a genuine appointment still is."""
    def et(title):
        return build.classify_evidence({"title": title, "layer": "industry", "source": "MobiHealthNews",
                                        "url": "https://x", "summary": "", "stype": "Industry press"})[0]
    assert et("Q&A: Cigna Healthcare's CMO on how AI transforms lives") != "Executive move"
    assert et("Health systems must plan for AI's retirement") != "Executive move"
    assert et("Omada Health appoints new CEO and more digital health hires") == "Executive move"


def test_journal_research_not_preprint():
    """2.48 (#4): a research/clinical paper from a JOURNAL is a 'Journal study'; only preprint-server
    papers (arXiv/medRxiv) are typed 'Preprint'."""
    lancet = {"title": "MerMED-FM: Multimodal Medical Imaging Foundation Model", "layer": "research",
              "source": "Lancet Digital Health", "url": "https://www.thelancet.com/x", "summary": "",
              "stype": "Journal / evidence"}
    arxiv = {"title": "CARE: Confidence-Aware Reasoning for Medical VQA", "layer": "research",
             "source": "arXiv", "url": "https://arxiv.org/abs/1", "summary": "", "stype": "Preprint / research"}
    assert build.classify_evidence(lancet)[0] == "Journal study"
    assert build.classify_evidence(arxiv)[0] == "Preprint"


def test_coherence_guards_exec_and_preprint():
    """2.48 (a): validator WARNs on a mislabelled 'Executive move' (no action) and a 'Preprint' from a
    journal source — the safety net for #2/#4."""
    bad_exec = _vmk(7, title="Cigna CMO on the future of AI", layer="industry", source="MobiHealthNews",
                    url="https://ex.org/7")
    bad_exec["etype"] = "Executive move"
    bad_pre = _vmk(8, title="A journal-published imaging model", layer="research", source="Lancet Digital Health",
                   url="https://ex.org/8")
    bad_pre["etype"] = "Preprint"; bad_pre["stype"] = "Journal / evidence"
    codes = {i.code for i in _vbuild([bad_exec, bad_pre] + _clean_items()).issues}
    assert "C06_exec_move_no_action" in codes
    assert "C07_preprint_wrong_source" in codes


def test_mut_topic_tag_drift():
    # a tag is present that the topic rule does not actually justify
    def m(it):
        it[3]["topics"] = list(it[3].get("topics", [])) + ["oncology-ai"]  # industry item, not oncology
    assert "X01_topic_tag_drift" in _codes_after(m)


def test_mut_trial_denominator_and_auth_undercount():
    """A06/A04 fire when o is corrupted (a non-clinical trial in the denominator; an authorisation
    dropped from the gate)."""
    items = _clean_items() + [_vmk(9, title="FDA Grants De Novo Authorization for an AI ECG algorithm",
                                   layer="regulation", source="AI-enabled device clearances",
                                   url="https://news.google.com/rss/z")]
    o = build.overview_stats(items)
    o["trials"].append(items[1])          # inject a HEOR item into the trial denominator
    o["authorisations"] = []              # drop the genuine authorisation from the gate
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items),
            "check_links": False}
    codes = {i.code for i in validate_build.run_validation(
        items, o, {"contributing": 3, "expected": 5, "failed": []}, meta, build,
        rendered_html=_render_html(items, o)).issues}
    assert "A06_trial_denominator" in codes
    assert "A04_authorisation_undercount" in codes


# --- standalone runner --------------------------------------------------------
def _neutralise(text):
    """A captured line is shown indented behind '| ', so a stray `::error` can never become a CI annotation."""
    return "".join(f"        | {ln}\n" for ln in text.splitlines())


def _captured(t, buf):
    import contextlib
    with contextlib.redirect_stdout(buf):
        t()


class _Skipped(Exception):
    """Raised by _skip() outside pytest: the standalone runner reports SKIP (never PASS) and does not fail on it."""


def _skip(reason):
    """Skip a test whose optional, non-build dependency is absent (2026-12-14). The reason is printed, so a skipped
    check is visible in CI; under pytest this is an ordinary pytest.skip."""
    if "pytest" in sys.modules:
        import pytest
        pytest.skip(reason)
    raise _Skipped(reason)


def _run(tests=None):
    """Each test's stdout is captured; it is shown (neutralised) only when the test fails (2026-12-07)."""
    import io
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)] if tests is None else tests
    failed = skipped = 0
    for t in tests:
        buf = io.StringIO()
        try:
            _captured(t, buf)
            print(f"  PASS  {t.__name__}")
        except _Skipped as e:
            skipped += 1
            print(f"  SKIP  {t.__name__}: {_neutralise(str(e))}")
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {t.__name__}: " + _neutralise(str(e)).lstrip(" |"), end="")
            print(_neutralise(buf.getvalue()), end="")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  ERROR {t.__name__}: {type(e).__name__}: " + _neutralise(str(e)).lstrip(" |"), end="")
            print(_neutralise(buf.getvalue()), end="")
    print(f"\n{len(tests) - failed - skipped}/{len(tests)} golden tests passed"
          + (f", {skipped} skipped" if skipped else "")
          + f" (taxonomy v{build.TAXONOMY_VERSION})")
    return 1 if failed else 0


# --- Google-News URL resolution (provenance: publish primary links, not google redirects) ------
def test_link_url_three_states_and_publisher_guard():
    """The href decision (build.link_url, mirrored by JS hrefOf) for all three states, plus the guard that
    the publisher HOMEPAGE is never used as the article href."""
    G = "https://news.google.com/rss/articles/CBMiABC"
    # 1) resolved gnews → href = resolved article URL
    assert build.link_url({"url": G, "resolved_url": "https://reuters.com/a", "gnews": True}) == "https://reuters.com/a"
    # 2) unresolved gnews → href = the google redirect (article-specific), NOT the homepage
    unresolved = {"url": G, "resolved_url": None, "gnews": True, "publisher_url": "https://www.reuters.com"}
    assert build.link_url(unresolved) == G
    assert build.link_url(unresolved) != unresolved["publisher_url"]      # never the homepage
    # 3) native item → href = the native article URL
    assert build.link_url({"url": "https://www.fda.gov/x"}) == "https://www.fda.gov/x"


def test_export_preserves_gnews_provenance():
    """The export preserves the distinction the Google-News redirect otherwise hides: publisher name +
    publisher homepage + an explicit via_gnews marker — so provenance survives even when the article URL
    can't be recovered. Native items carry no gnews marker."""
    import tempfile, json as J, csv as C
    from pathlib import Path
    items = [
        {"id": "g1", "title": "AI device news", "url": "https://news.google.com/rss/articles/CBMiABC",
         "source": "APAC AI device regulation", "gnews": True, "publisher": "Reuters",
         "publisher_url": "https://www.reuters.com", "layer": "regulation", "date": "2026-08-20",
         "topics": [], "score": 5, "region": "Asia-Pacific", "country": "", "stype": "Industry press",
         "etype": "Industry news", "strength": "Market signal", "relevance": "Direct clinical", "modality": "Predictive ML"},
        {"id": "n1", "title": "FDA clears device", "url": "https://www.fda.gov/x", "source": "FDA — AI",
         "layer": "regulation", "date": "2026-08-20", "topics": [], "score": 8, "region": "North America",
         "country": "United States", "stype": "Regulator", "etype": "Regulatory guidance",
         "strength": "Policy signal", "relevance": "Direct clinical", "modality": "Predictive ML"},
    ]
    tmp = Path(tempfile.mkdtemp()); orig = build.DOCS
    try:
        build.DOCS = tmp
        build.write_export(items)
        rows = {r["id"]: r for r in J.loads((tmp / "data" / "feed-latest.json").read_text())["items"]}
        assert rows["g1"]["via_gnews"] == "yes" and rows["g1"]["publisher_url"] == "https://www.reuters.com"
        assert rows["g1"]["source"] == "Reuters"                 # outlet name preserved
        assert rows["g1"]["url"].startswith("https://news.google.com")
        assert rows["n1"]["via_gnews"] == "" and rows["n1"]["publisher_url"] == ""
    finally:
        build.DOCS = orig


def test_js_uses_href_decision():
    """The client feed template uses the explicit hrefOf(resolved_url||url) decision and marks unresolved
    gnews cards — so nobody quietly reverts the card link to a bare i.url or substitutes publisher_url."""
    assert "hrefOf" in build.JS and "i.resolved_url||i.url" in build.JS
    assert "safeUrl(hrefOf(i))" in build.JS and "via Google News" in build.JS
    assert "i.publisher_url" not in build.JS   # homepage must never become the href


def test_server_cards_use_link_url_not_raw():
    """Guard: the server-rendered cards (featured/digest/table) route through link_url(), not the raw
    i['url'] — so a gnews card's href is the resolved article or the redirect, never a reverted bare url."""
    import pathlib
    src = pathlib.Path(build.__file__).read_text(encoding="utf-8")
    # K1: the featured card renders featured_entry(...)["url"], which is link_url() of the item (or the rule URL
    # of a grouped Federal Register document, never a Google-News redirect)
    assert 'safe_url(link_url(i))' in src and '"url": link_url(best)' in src
    assert 'safe_url(i["url"])' not in src and 'safe_url(hi["url"])' not in src


def test_via_gnews_badge_states():
    """The server-card 'via Google News' badge shows ONLY for unresolved gnews items (not resolved, not
    native) — so the featured/digest/top-updates cards are labeled consistently with the JS feed."""
    assert "via Google News" in build._via_gnews_html({"gnews": True, "resolved_url": None})
    assert build._via_gnews_html({"gnews": True, "resolved_url": "https://real.com/a"}) == ""  # resolved → none
    assert build._via_gnews_html({"url": "https://www.fda.gov/x"}) == ""                        # native → none


def test_server_cards_show_via_gnews_badge():
    """Release baseline: all three server-rendered card templates (featured/topstory, digest, top-updates)
    call the badge helper — so no surface silently drops the 'via Google News' label on unresolved gnews."""
    import pathlib
    src = pathlib.Path(build.__file__).read_text(encoding="utf-8")
    assert src.count("_via_gnews_html(i)") >= 2      # featured and top-update entries + digest rows


def test_roundup_excluded_from_featured():
    """Multi-topic roundups (RAPS 'Recon', weekly rundowns) never lead the featured/priority pick; a
    focused regulator story does."""
    o = {"clears": [], "econ": [], "reg": [
        {"id": "round", "layer": "regulation", "summary": "",
         "title": "Recon: FDA releases draft guidance on gen AI-enabled devices; Industry warns Germany must reform drug pricing"},
        {"id": "focus", "layer": "regulation", "summary": "",
         "title": "FDA finalises guidance on AI-enabled device software functions"},
    ]}
    ids = [i["id"] for _, i in build._digest(o)]
    assert "focus" in ids and "round" not in ids
    # the pattern also catches weekly rundowns but not ordinary titles
    assert build._ROUNDUP_RE.search("Fierce weekly rundown: digital health") and not build._ROUNDUP_RE.search("FDA clears AI stroke triage device")


def test_hta_policy_items_stay_regulatory():
    """An HTA/regulator BODY's position, guidance or engagement on AI (NICE Listens, CDA-AMC methods
    guidance, an FDA discussion paper) stays staged regulatory — not demoted to industry — even via a
    gnews query with a soft title. A pure marketing/launch story from a regulator-named query is still
    demoted."""
    def relayer(title):
        it = {"layer": "regulation", "title": title, "summary": "", "url": "https://news.google.com/x", "gnews": True}
        return build.refine_regulation_layer([it])[0]["layer"]
    assert relayer("NICE Listens: hearing the public's views on AI in health and care") == "regulation"
    assert relayer("New Guidance Issued for Reporting AI Methods Used to Generate Real-World Evidence") == "regulation"
    assert relayer("Considerations for the Regulation of Generative AI-Enabled Medical Devices: Discussion Paper") == "regulation"
    assert relayer("HealthAI startup launches new imaging assistant, raises Series B funding") == "industry"


def test_gnews_title_strips_hyphenated_source():
    """Google-News source tags are stripped even when the publisher name contains hyphens (CDA-AMC,
    Wired-Gov) — the earlier [^-|] class broke on those and left ' - Publisher | Source' in the title.
    A legitimate mid-title dash is not over-stripped."""
    s = build._strip_gnews_source_tag
    assert s("New Guidance Issued for Reporting AI Methods Used to Generate Real-World Evidence - Canada's Drug Agency | CDA-AMC") \
        == "New Guidance Issued for Reporting AI Methods Used to Generate Real-World Evidence"
    assert s("NICE Listens: hearing the public's views on AI in health and care - Wired-Gov") \
        == "NICE Listens: hearing the public's views on AI in health and care"
    # only the trailing publisher tag is removed, not an internal " - "
    assert s("AI in Health - A New Era - MedTech Dive") == "AI in Health - A New Era"
    # hyphenated words with no spaced separator are untouched
    assert s("Real-World Evidence for AI") == "Real-World Evidence for AI"


def test_process_chemistry_out_of_scope():
    """Drug-manufacturing / process-chemistry papers are out of scope; drug-DISCOVERY AI stays in scope.
    (_OUT_OF_SCOPE_RE is applied to lowercased text in the gate, so match on .lower() as the pipeline does.)"""
    hit = lambda t: bool(build._OUT_OF_SCOPE_RE.search(t.lower()))
    assert hit("Bayesian Optimization of a Suzuki Coupling for the Industrial Synthesis of a Sartan Drug Intermediate")
    assert not hit("Agentic AI for Drug Discovery through human alignment")
    assert not hit("Patient Drug Response Prediction with latent transitions")


def test_minor_audit_fixes():
    """Four minor audit fixes: (1) lab-blog consumer posts need health relevance; (2) Saudi SFDA is not a
    US-FDA authorisation; (3) 'The Week in…' roundups are caught; (4) paywalled headlines don't lead featured."""
    # 1) frontier-lab blog: consumer post dropped, health-AI capability kept
    kept = {i["title"] for i in build.relevance_gate([
        {"source": "OpenAI News", "layer": "industry", "url": "https://openai.com/x",
         "title": "Introducing ChatGPT for Teens: Built for learning", "summary": ""},
        {"source": "OpenAI News", "layer": "industry", "url": "https://openai.com/y",
         "title": "New AI model improves clinical diagnosis and patient triage", "summary": ""},
    ])}
    assert "New AI model improves clinical diagnosis and patient triage" in kept
    assert "Introducing ChatGPT for Teens: Built for learning" not in kept
    # 2) Saudi SFDA licence is NOT tagged as a US-FDA authorisation
    saudi = {"layer": "regulation", "source": "MEA AI device", "summary": "",
             "title": "DIAGNOS Receives Saudi FDA Medical Device License for CARA System"}
    assert build._is_fda_authorisation(saudi) is False
    us = {"layer": "regulation", "source": "News", "summary": "",
          "title": "FDA grants De Novo clearance to AI stroke-triage device"}
    assert build._is_fda_authorisation(us) is True
    # 3) roundup pattern
    assert build._ROUNDUP_RE.search("The Week in Health: AI, Regulation, and Infrastructure")
    # 4) paywalled headline is not featured when an open item exists
    o = {"clears": [], "econ": [], "reg": [
        {"id": "pay", "layer": "regulation", "summary": "", "date": "2026-08-24", "stype": "Regulator",
         "title": "STAT+: FDA digital health leader promises generative AI guidance"},
        {"id": "open", "layer": "regulation", "summary": "", "date": "2026-08-24", "stype": "Regulator",
         "title": "MHRA finalises AI medical-device guidance"}]}     # Regulatory slot: a regulator's items
    import datetime as _dt
    feat = build.select_featured(o, today=_dt.date(2026, 8, 25))
    assert feat is not None and feat[1]["id"] == "open"


def test_gnews_never_typed_as_primary_body():
    """A Google-News redirect item must never be typed as a primary body (Regulator/HTA/Journal)
    from its publisher NAME — its source is the outlet, not the primary source (audit: #51/#62
    'Mexico Business News' from an ANVISA/COFEPRIS query was mistyped 'Regulator')."""
    gnu = "https://news.google.com/rss/articles/CBMiABCD"
    # publisher name carries a regulator token, but item is a gnews redirect → NOT 'Regulator'
    anvisa = {"source": "ANVISA regulatory bulletin", "url": gnu, "gnews": True}
    assert build.source_type(anvisa) == "Other"
    # trade-press publisher over gnews → Industry press
    fierce = {"source": "Fierce Healthcare", "url": gnu, "gnews": True}
    assert build.source_type(fierce) == "Industry press"
    # plain trade outlet over gnews → Other
    mbn = {"source": "Mexico Business News", "url": gnu, "gnews": True}
    assert build.source_type(mbn) == "Other"
    # native primary sources are UNAFFECTED
    assert build.source_type({"source": "U.S. FDA", "url": "https://www.fda.gov/x"}) == "Regulator"
    assert build.source_type({"source": "PubMed — regulatory science",
                              "url": "https://pubmed.ncbi.nlm.nih.gov/1/"}) == "Journal / evidence"


def test_governance_methods_papers_to_research():
    """Governance / regulatory-science / methods journal papers with NO clinical-validation signal are
    scholarly contributions, not clinical evidence → clinical becomes research. Genuine clinical
    studies (patient/trial/cohort/real-world) stay clinical."""
    move = [
        {"layer": "clinical", "source": "PubMed — regulatory science & AI policy", "summary": "",
         "url": "https://pubmed.ncbi.nlm.nih.gov/1/",
         "title": "Reframing risk management for AI-enabled medical devices: A dual-layer risk governance framework"},
        {"layer": "clinical", "source": "npj Digital Medicine", "summary": "",
         "url": "https://www.nature.com/articles/x",
         "title": "Delays between CE mark and FDA regulatory approval of AI-enabled software for radiology"},
        {"layer": "clinical", "source": "PubMed — digital health value & reimbursement", "summary": "",
         "url": "https://pubmed.ncbi.nlm.nih.gov/2/",
         "title": "Clinical Laboratory Terminology Standardization for Semantic Interoperability: Methodological Study"},
    ]
    build.refine_governance_methods_to_research(move)
    assert [i["layer"] for i in move] == ["research", "research", "research"]
    # genuine clinical studies are NOT moved
    stay = [
        {"layer": "clinical", "source": "npj Digital Medicine", "summary": "",
         "url": "https://www.nature.com/articles/y",
         "title": "A governance framework validated in a prospective multi-centre patient cohort"},  # has patient/cohort
        {"layer": "clinical", "source": "JAMA Network — AI in medicine", "summary": "",
         "url": "https://pubmed.ncbi.nlm.nih.gov/3/",
         "title": "Deep-learning triage improves diagnostic accuracy in a randomised trial"},
    ]
    build.refine_governance_methods_to_research(stay)
    assert all(i["layer"] == "clinical" for i in stay)
    # non-journal news with 'governance' in the title is untouched (source_type guard)
    news = [{"layer": "clinical", "source": "Fierce Healthcare", "summary": "",
             "url": "https://www.fiercehealthcare.com/x",
             "title": "Hospital AI governance committees are asking the wrong questions"}]
    build.refine_governance_methods_to_research(news)
    assert news[0]["layer"] == "clinical"


def test_fda_genai_event_cluster_collapse():
    """The FDA generative-AI guidance thread reported by several outlets collapses to one primary
    representative; an unrelated FDA story (device pilot) is never merged in."""
    items = [
        {"id": "stat", "layer": "regulation", "date": "2026-08-24", "summary": "",
         "source": "STAT — Health Tech", "url": "https://www.statnews.com/x",
         "title": "FDA digital health leader promises generative AI regulatory guidance is coming"},
        {"id": "raps", "layer": "regulation", "date": "2026-08-18", "summary": "",
         "source": "RAPS", "url": "https://news.google.com/rss/articles/CBMiRAPS",
         "title": "Recon: FDA releases draft guidance on gen AI-enabled devices"},
        {"id": "pilot", "layer": "industry", "date": "2026-08-24", "summary": "",
         "source": "MedTech Dive", "url": "https://www.medtechdive.com/x",
         "title": "FDA adds two behavioral health firms to TEMPO pilot"},
    ]
    out = build.collapse_event_clusters(items)
    ids = {i["id"] for i in out}
    assert "pilot" in ids                       # unrelated FDA story kept
    assert len(out) == 2                         # the two gen-AI items collapsed to one
    assert "stat" in ids and "raps" not in ids   # primary (native) kept over gnews roundup


def test_viewpoint_benchmark_framework_to_research():
    """Viewpoint / position / benchmark / framework journal papers (no clinical-validation signal)
    are Category-1 scholarship, not clinical evidence → clinical becomes research."""
    move = [
        {"layer": "clinical", "source": "JAMA Network — AI in medicine", "summary": "",
         "url": "https://pubmed.ncbi.nlm.nih.gov/10/",
         "title": "From Breakthrough to Follow-Through: A Public Health Agenda for AI"},
        {"layer": "clinical", "source": "npj Digital Medicine", "summary": "",
         "url": "https://www.nature.com/articles/a",
         "title": "Building safer clinical agents: the case for residency-level benchmarks"},
        {"layer": "clinical", "source": "NEJM AI", "summary": "",
         "url": "https://pubmed.ncbi.nlm.nih.gov/11/",
         "title": "The TopCoW Challenge - Topology-Aware Circle of Willis Segmentation"},
        {"layer": "clinical", "source": "npj Digital Medicine", "summary": "",
         "url": "https://www.nature.com/articles/b",
         "title": "When machines misread science: creating guardrails for AI interpretation"},
    ]
    build.refine_governance_methods_to_research(move)
    assert all(i["layer"] == "research" for i in move), [i["layer"] for i in move]
    # a narrative review with 'current challenges' (plural) is NOT a named challenge → stays clinical;
    # a behavioural/coaching study stays clinical; a real trial stays clinical
    stay = [
        {"layer": "clinical", "source": "PubMed — AI × HTA/HEOR", "summary": "",
         "url": "https://pubmed.ncbi.nlm.nih.gov/12/",
         "title": "Addressing antimicrobial resistance: current challenges and emerging strategies"},
        {"layer": "clinical", "source": "npj Digital Medicine", "summary": "",
         "url": "https://www.nature.com/articles/c",
         "title": "A benchmark framework validated in a prospective patient cohort"},  # has patient/cohort
    ]
    build.refine_governance_methods_to_research(stay)
    assert all(i["layer"] == "clinical" for i in stay), [i["layer"] for i in stay]


def test_roundups_leave_evidence_stages():
    """Roundups/digests are compilations, not discrete evidence — a roundup in a non-industry stage
    is routed to industry; a real study and a ClinicalTrials record are never touched."""
    items = [
        {"layer": "regulation", "url": "https://news.google.com/x",
         "title": "The Week in Health: AI, Regulation, and Infrastructure"},
        {"layer": "industry", "url": "https://www.fiercehealthcare.com/x",
         "title": "Weekly Rundown: several digital-health deals"},          # already industry
        {"layer": "clinical", "url": "https://clinicaltrials.gov/study/NCT1",
         "title": "Weekly monitoring trial of an AI wearable"},             # ctgov guard: not a roundup
        {"layer": "clinical", "url": "https://pubmed.ncbi.nlm.nih.gov/9/",
         "title": "Deep-learning triage improves diagnostic accuracy"},     # real study
    ]
    build.refine_roundups_out_of_evidence(items)
    assert items[0]["layer"] == "industry"    # roundup demoted out of regulation
    assert items[1]["layer"] == "industry"    # unchanged
    assert items[2]["layer"] == "clinical"    # ctgov never a roundup
    assert items[3]["layer"] == "clinical"    # real study untouched


def test_country_name_beats_regulator_comparison():
    """A story ABOUT a country (named in the headline) is placed there even when the body compares it
    to another market's regulator (audit: 'Bulgaria lags on digital therapeutics' mentioning DiGA)."""
    i = {"title": "Bulgaria lags on digital therapeutics as reimbursement rules stall",
         "summary": "compared with Germany's DiGA scheme run by BfArM", "source": "euractiv.com",
         "url": "https://news.google.com/x", "gnews": True}
    assert build.country_of(i) == "Bulgaria"
    assert build.MACRO.get("Bulgaria") == "Europe"


def test_classification_precision_gold_set():
    """The human-reviewed gold set (classification_gold.yaml) must grade 100% against the current
    classifier — this is the precision regression anchor that integrity checks cannot provide. If a
    rule change moves any labelled item off its reviewed stage/source_type/region, this fails loudly
    (and the build's P01 check warns). Also proves apply_classification_refiners stays in sync."""
    import os, json
    sys.path.insert(0, str(_ROOT))
    import run_precision
    # build.__file__ is repo-root/build.py, so the gold file sits beside it
    gold_path = os.path.join(os.path.dirname(os.path.abspath(build.__file__)), "classification_gold.json")
    gold = json.load(open(gold_path, encoding="utf-8"))["items"]
    assert len(gold) >= 50, "gold set should be a representative sample"
    # (dimension, gold-key, sparse?) — sparse dims graded only where an expected value is present
    dims = (("stage", "expect_stage", False), ("source_type", "expect_source_type", False),
            ("evidence_type", "expect_evidence_type", False), ("strength", "expect_strength", False),
            ("region", "expect_region", True), ("decision_type", "expect_decision_type", True),
            ("payer_type", "expect_payer_type", True), ("design", "expect_design", True),
            ("heor_subtype", "expect_heor_subtype", True))
    bad = {d[0]: [] for d in dims}
    for g in gold:
        raw = {"title": g["title"], "source": g["source"], "url": g["url"],
               "declared_layer": g["declared_layer"], "gnews": bool(g.get("gnews")), "pubtype": g.get("pubtype") or []}
        got = build.classify_for_eval(raw)
        # 2.73: the relevance gate applies first (as run_precision grades it); a row it drops is "(excluded)"
        text, _how = run_precision._row_summary(g, None)
        if not build.relevance_gate([dict(raw, layer=g["declared_layer"], summary=text)]):
            got = dict(got, stage="(excluded)")
        elif build.graded_adjacent_reason(raw, got["stage"], text, title_only=(_how == "title only")):   # 2.80
            got = dict(got, stage="(excluded)")
        for dim, key, sparse in dims:
            exp = g.get(key, "")
            if sparse and not exp:
                continue
            if got.get(dim) != exp:
                bad[dim].append((g["title"][:38], got.get(dim), exp))
    for dim, _k, _s in dims:
        assert not bad[dim], f"{dim} regressions: {bad[dim]}"


def test_apply_classification_refiners_matches_inline_chain():
    """apply_classification_refiners is the single source of truth for the refiner order; a governance
    paper and a roundup routed through it must land where the build puts them."""
    items = [
        {"layer": "heor", "source": "PubMed — regulatory science & AI policy", "summary": "",
         "url": "https://pubmed.ncbi.nlm.nih.gov/1/",
         "title": "Reframing risk management for AI devices: a dual-layer governance framework"},
        {"layer": "regulation", "gnews": True, "url": "https://news.google.com/x", "summary": "",
         "source": "Mexico Business News", "title": "The Week in Health: AI, Regulation, and Infrastructure"},
    ]
    build.apply_classification_refiners(items)
    assert items[0]["layer"] == "research"    # governance paper (heor→clinical→research)
    assert items[1]["layer"] == "industry"    # roundup out of regulation


# --------- MUTATION TESTS for Tier-2 credibility checks (provenance / dates / dedup) ---------
def test_mut_gnews_no_publisher():
    def m(it):
        it[0].update(gnews=True, url="https://news.google.com/rss/articles/CBMiABC", source="")
    assert "E13_gnews_no_publisher" in _codes_after(m)


def test_mut_publisher_not_homepage():
    def m(it):
        it[0].update(gnews=True, url="https://news.google.com/rss/articles/CBMiABC",
                     source="Some Outlet", publisher_url="https://outlet.com/2026/08/24/an-article-slug")
    assert "E14_publisher_not_homepage" in _codes_after(m)


def test_mut_resolved_publisher_mismatch():
    def m(it):
        it[0].update(resolved_url="https://other-domain.example/a", publisher_url="https://realpublisher.com")
    assert "E15_resolved_publisher_mismatch" in _codes_after(m)


def test_mut_implausible_date():
    assert "E17_implausible_date" in _codes_after(lambda it: it[0].__setitem__("date", "2001-05-01"))


def test_mut_stale_items():
    def m(it):
        for k in range(7):
            it.append(_vmk(100 + k, url=f"https://example.org/old{k}", date="2026-01-01"))
    assert "E16_stale_items" in _codes_after(m)


def test_mut_residual_duplicate():
    # same normalised headline surviving under two different links
    assert "E18_residual_duplicate" in _codes_after(lambda it: it[1].__setitem__("title", it[0]["title"]))


def test_clean_build_has_no_tier2_warnings():
    """The Tier-2 checks must be quiet on a well-formed build (no false positives)."""
    r = _vbuild(_clean_items())
    noisy = {"E13_gnews_no_publisher", "E14_publisher_not_homepage", "E15_resolved_publisher_mismatch",
             "E16_stale_items", "E17_implausible_date", "E18_residual_duplicate"}
    fired = {i.code for i in r.issues} & noisy
    assert not fired, f"Tier-2 checks false-fired on a clean build: {fired}"


def test_superlative_guard_needs_clear_leader():
    """'led / most active / top' is only asserted on a credible base: leader >= floor AND strictly
    beats the runner-up. Thin (n<3) or tied leaders return None so no superlative is rendered."""
    assert build._clear_leader([("Asia-Pacific", 7), ("Europe", 6)]) == ("Asia-Pacific", 7)
    assert build._clear_leader([("Oncology", 7), ("Radiology", 5)]) == ("Oncology", 7)
    assert build._clear_leader([("ANVISA", 2), ("TGA", 1)]) is None      # below floor
    assert build._clear_leader([("A", 4), ("B", 4)]) is None             # tied
    assert build._clear_leader([("X", 1)]) is None                        # single, thin
    assert build._clear_leader([]) is None


def test_verify_deploy_is_fresh():
    """The post-deploy freshness comparison: live matches local only when generated_at AND
    taxonomy_version both match; a missing/renamed field fails closed (treated as stale)."""
    import verify_deploy
    loc = {"generated_at": "2026-08-24T18:25:09Z", "taxonomy_version": "2.55"}
    assert verify_deploy.is_fresh(loc, dict(loc)) is True
    assert verify_deploy.is_fresh(loc, {"generated_at": "2026-08-24T12:14:00Z", "taxonomy_version": "2.55"}) is False
    assert verify_deploy.is_fresh(loc, {"taxonomy_version": "2.55"}) is False   # missing field → fail closed
    assert verify_deploy.is_fresh(loc, {}) is False


def test_opinion_columns_excluded_not_featured_as_regulator_move():
    """A named opinion-column format ('[Reporter's Notebook]', op-ed, guest column) is analysis
    journalism, not a discrete event: it must be typed Commentary (→ excluded), never typed a
    'Regulatory authorisation' or left eligible to headline the featured slot as a regulator move."""
    korea = {"layer": "regulation", "gnews": True, "summary": "",
             "url": "https://news.google.com/rss/articles/CBMabc", "source": "Korea Biomedical Review",
             "title": "[Reporter's Notebook] In Korea, medical AI approval outpaces reimbursement"}
    assert build.classify_evidence(korea)[0] == "Commentary"     # not 'Regulatory authorisation'
    assert build.refine_commentary_layer([dict(korea)]) == []     # excluded from evidence stages
    # a genuine regulator action with 'approval' in the title is NOT swept up
    real = {"layer": "regulation", "summary": "", "url": "https://www.gov.uk/x", "source": "MHRA — GOV.UK",
            "title": "MHRA grants approval to AI-enabled stroke triage device"}
    assert build.classify_evidence(real)[0] != "Commentary"
    assert build.refine_commentary_layer([dict(real)]) != []


def test_boundary_reasons_flags_low_confidence_only():
    """boundary_reasons surfaces genuine classifier uncertainty (stage reclassified, ambiguous geo,
    competing signals, news-type-in-evidence-stage) — NOT ordinary items, and NOT the routine
    gnews→Other provenance (that is expected, tracked elsewhere)."""
    # stage reclassified during refinement (captured via the trace)
    reclass = [{"layer": "heor", "gnews": True, "url": "https://news.google.com/x", "summary": "",
                "source": "Mexico Business News", "title": "The Week in Health: AI, Regulation, and Infrastructure"}]
    build.apply_classification_refiners(reclass, trace=True)
    assert any("reclassified" in r for r in build.boundary_reasons(reclass[0]))
    # ambiguous geography
    geo = {"layer": "industry", "title": "Ghana, China push AI innovation in healthcare", "summary": "",
           "url": "https://news.google.com/x", "stype": "Other", "etype": "Industry news"}
    assert any("ambiguous geography" in r for r in build.boundary_reasons(geo))
    # an ordinary gnews item with a confident classification and single geography is NOT flagged
    ordinary = {"layer": "regulation", "gnews": True, "url": "https://news.google.com/y", "summary": "",
                "source": "Wired-Gov", "stype": "Other", "etype": "Regulatory guidance",
                "title": "NICE publishes AI evaluation guidance"}
    assert build.boundary_reasons(ordinary) == []          # gnews→Other alone is not a boundary reason
    # a clean native clinical study is not flagged
    clean = {"layer": "clinical", "url": "https://pubmed.ncbi.nlm.nih.gov/1/", "summary": "",
             "source": "NEJM AI", "stype": "Journal / evidence", "etype": "RCT",
             "title": "A randomised trial of an AI sepsis alert in ICU patients"}
    assert build.boundary_reasons(clean) == []


def test_review_queue_rendered_in_report():
    """An item carrying refinement trace populates the report's review_queue and renders in the email."""
    items = _clean_items()
    items[0]["_refine_trail"] = [("refine_heor_layer", "heor", "clinical")]
    items[0]["_declared_layer"] = "heor"
    r = _vbuild(items)
    assert r.review_queue, "reclassified item should appear in the review queue"
    md = r.to_markdown()
    assert "Human review queue" in md
    assert "reclassified" in md
    # the queue is surveillance, not a defect — it must not create errors
    assert not r.errors


def test_rolling_gold_and_grader():
    """The rolling gold set grades 100% under the current classifier, and run_precision.grade returns
    per-facet accuracy + per-class precision/recall (the live-accuracy measurement layer)."""
    import os, json, run_precision
    path = os.path.join(os.path.dirname(os.path.abspath(build.__file__)), "classification_gold_rolling.json")
    gold = json.load(open(path, encoding="utf-8"))["items"]
    assert len(gold) >= 8 and all("reviewer" in g and "stratum_stage" in g for g in gold)
    res = run_precision.grade(gold, gate=False)   # the classifier alone; the gate needs each row's summary (below)
    for f in ("stage", "source_type", "evidence_type", "strength"):
        assert res["accuracy"][f] == 1.0, (f, res["mismatches"])
    # per-class breakdown is present for stage
    assert res["per_class"]["stage"], "expected per-class stage precision/recall"
    assert all("precision" in s and "recall" in s for s in res["per_class"]["stage"].values())


def test_gold_scoring_counts_a_gate_drop_as_a_miss():
    # 2.73: an item the relevance gate would drop never reaches the site, so gold scoring counts it as a miss on
    # every graded facet (it is not silently 100%); a row whose gold label is "(excluded)" is a hit when dropped
    import run_precision
    row = {"title": "Comparative outcomes of two surgical approaches for knee repair", "source": "A trade journal",
           "url": "https://example.org/knee", "declared_layer": "clinical", "gnews": False,
           "expect_stage": "clinical", "expect_source_type": "Journal / evidence", "expect_region": "",
           "expect_evidence_type": "Journal study", "expect_strength": "Primary evidence",
           "expect_decision_type": "", "expect_payer_type": ""}
    res = run_precision.grade([row])                                      # no AI signal anywhere: dropped
    assert res["accuracy"]["stage"] == 0.0 and res["accuracy"]["source_type"] == 0.0
    assert res["gate_dropped"] == [("Comparative outcomes of two surgical approaches for knee repair", "title only")]
    assert run_precision.grade([row], gate=False)["gate_dropped"] == []
    # the summary the build read carries the AI signal: kept, graded as before
    summ = {"https://example.org/knee": {"summary": "A deep learning model predicted outcomes after knee repair."}}
    res = run_precision.grade([row], summaries=summ)
    assert res["gate_dropped"] == [] and res["accuracy"]["stage"] == run_precision.grade([row], gate=False)["accuracy"]["stage"]
    assert run_precision.grade([dict(row, summary=summ["https://example.org/knee"]["summary"])])["gate_dropped"] == []
    # gold says the item should be excluded: a gate drop is the right outcome
    excl = dict(row, expect_stage="(excluded)")
    res = run_precision.grade([excl])
    assert res["accuracy"]["stage"] == 1.0

def test_promote_reviews_builds_valid_gold_row():
    """A reviewed template row promoted by promote_reviews yields a well-formed gold entry that the
    grader can score — closing the boundary→corrected→rolling→frozen loop without hand-maintenance."""
    import promote_reviews, run_precision
    reviewed = {"title": "Reframing risk management for AI-enabled medical devices: a governance framework",
                "source": "PubMed — regulatory science & AI policy",
                "url": "https://pubmed.ncbi.nlm.nih.gov/999/", "declared_layer": "heor", "gnews": False,
                "verdict": "wrong", "reviewer": "A", "reviewed_on": "2026-08-25",
                "expect_stage": "research", "expect_source_type": "Journal / evidence", "expect_region": "",
                "expect_evidence_type": "Methodology", "expect_strength": "Secondary evidence",
                "expect_decision_type": "", "expect_payer_type": ""}
    row = promote_reviews._gold_row(reviewed, "weekly-review", "2026-08-25")
    assert row["stratum_stage"] == "research" and row["reviewer"] == "A"
    # the promoted row is gradeable, and the classifier agrees with the reviewed label
    res = run_precision.grade([row])
    assert res["accuracy"]["stage"] == 1.0 and res["accuracy"]["strength"] == 1.0


# --- harness integrity ----------------------------------------------------------
def test_daily_run_never_publishes_pages_built_by_older_code():
    # 2026-12-11: a run that started before a code push rebased its pages onto the newer code. The publish step
    # now compares the engine and taxonomy at its checkout with origin/main and skips the push if they differ
    wf = (_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
    step = wf.split("- name: Commit the rebuilt page", 1)[1].split("- name:", 1)[0]
    assert "id: pub" in step and 'base=$(git rev-parse HEAD)' in step
    guard = step.index('git diff --quiet "$base" origin/main -- build.py TAXONOMY.md')
    assert step.index("git fetch origin main") < guard < step.index("git rebase -X theirs origin/main")
    assert 'echo "skipped=1" >> "$GITHUB_OUTPUT"' in step[guard:step.index("git rebase -X theirs origin/main")]
    assert "if: always() && steps.pub.outputs.skipped != '1'" in wf.split("- name: Verify live deploy is fresh", 1)[1][:80]


def test_standalone_runner_sees_every_test():
    """CI runs `python tests/test_golden.py` (the standalone runner), not pytest. The `__main__` guard
    must be the LAST statement, or every test defined after it is silently skipped by the CI gate
    (44 of 165 were, until 2026-12-01)."""
    import re as _re
    src = Path(__file__).read_text(encoding="utf-8")
    guard = _re.search(r'^if __name__ == "__main__":', src, _re.M).start()   # line-anchored: not this literal
    assert not _re.search(r"^def test_", src[guard:], _re.M), "test defined after the __main__ guard"
    # the runner calls each test with no arguments, so pytest fixtures (tmp_path, monkeypatch, ...) are
    # never supplied there: a test that needs one passes under pytest and fails the CI gate (2026-12-11)
    import inspect as _inspect
    needs_args = [n for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)
                  and any(p.default is p.empty and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
                          for p in _inspect.signature(f).parameters.values())]
    assert not needs_args, ("tests the standalone runner cannot call", needs_args)


# --- private store: files over 1 MB (feed-log truncation, 2026-11-14) --------------------------------
# The GitHub Contents API returns an EMPTY `content` (encoding "none") for files > 1 MiB. private_get decoded
# that as "", so log_detections rebuilt the append-only corpus from scratch and overwrote 587 records with
# 115 (2026-11-14). These pin the fix: fetch the raw body for large files, and never hand back ("", sha) —
# an empty text WITH a sha is exactly what lets the caller overwrite the remote file.
class _Resp:
    def __init__(self, status=200, js=None, text=""):
        self.status_code, self._js, self.text = status, js, text
        self.content = text.encode("utf-8")
    def json(self):
        return self._js
    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def _with_fake_get(fake, fn):
    old_get = getattr(build.requests, "get", None); old_sleep = build.time.sleep
    old_repo = build.PRIVATE_REPO
    build.requests.get = fake; build.time.sleep = lambda s: None; build.PRIVATE_REPO = "o/r"
    try:
        return fn()
    finally:
        build.time.sleep = old_sleep; build.PRIVATE_REPO = old_repo
        if old_get is None:
            del build.requests.get
        else:
            build.requests.get = old_get


def test_private_get_large_file_reads_raw_body():
    body = '{"id": "a"}\n' * 3
    def fake(url, headers=None, timeout=None):
        if "raw" in headers.get("Accept", ""):
            return _Resp(200, text=body)
        return _Resp(200, js={"content": "", "encoding": "none", "size": 1_090_355, "sha": "abc"})
    text, sha = _with_fake_get(fake, lambda: build.private_get("feed-log.jsonl", "tok"))
    assert (text, sha) == (body, "abc")


def test_mut_private_get_large_file_raw_failure_never_returns_empty_with_sha():
    """If the raw body can't be fetched, return (None, None): a sha-less PUT is then rejected by GitHub
    instead of silently replacing the remote corpus."""
    def fake(url, headers=None, timeout=None):
        if "raw" in headers.get("Accept", ""):
            raise ConnectionError("boom")
        return _Resp(200, js={"content": "", "encoding": "none", "size": 1_090_355, "sha": "abc"})
    assert _with_fake_get(fake, lambda: build.private_get("feed-log.jsonl", "tok")) == (None, None)


# --- public scope note (A-18) ---------------------------------------------------------------------
def test_classification_scope_note_on_every_count_view():
    """Wherever stage / evidence-type / HEOR counts are shown (Home journey strip, Analysis landscape +
    commercial-pathway tiles, Browse by stage) the page states the counts are a topic classification
    from titles/metadata, not an evidence-quality assessment."""
    import tempfile
    items = build.tag_topics([dict(i) for i in FIXTURES])
    o = build.overview_stats(items)
    home, analysis = build.overview_html(items, None, o, [], "")
    # the caveat is in the footer of every page, not at the page top (stored once: CAVEAT_LINE)
    assert build.html.escape(build.CAVEAT_LINE) not in home
    tmp = Path(tempfile.mkdtemp()); orig = build.DOCS
    try:
        build.DOCS = tmp
        build.render(items, [], [], "x", home, "", "", health={"contributing": 1, "expected": 1, "failed": []},
                     o=o, history=[], show_coverage=False, analysis_extra=analysis)
        page = build.read_rendered_pages(tmp)
    finally:
        build.DOCS = orig
    for pg in [x for x in page.split("<!DOCTYPE html>") if x.strip()]:
        assert pg.count(build.html.escape(build.CAVEAT_LINE)) == 1
        assert build.html.escape(build.CAVEAT_LINE) in pg.split('<footer class="pagefoot">', 1)[1]
    an = page.split('id="view-analysis"', 1)[1].split('id="view-feed"', 1)[0]
    assert build.CLASSIFICATION_NOTE not in an


# --- eval-loop freshness (A-08 prevention / A-21) ----------------------------------------------------
def _eval_root(report_date, template_generated=None, promote_dates=()):
    import tempfile, json as _j
    root = Path(tempfile.mkdtemp())
    (root / "precision_report.md").write_text(f"# Classification precision — {report_date}\n", encoding="utf-8")
    (root / "recall_report.md").write_text(f"# Monitor recall / timeliness — {report_date}\n", encoding="utf-8")
    (root / "review_template.json").write_text(_j.dumps({"items": []}), encoding="utf-8")   # legacy: undated
    if template_generated:
        (root / f"review_template_{template_generated}.json").write_text(
            _j.dumps({"generated": template_generated, "items": []}), encoding="utf-8")
    (root / "review_metrics.jsonl").write_text(
        "".join(_j.dumps({"date": d}) + "\n" for d in promote_dates), encoding="utf-8")
    return str(root)


def test_eval_freshness_quiet_when_current():
    import validate_build, datetime as _dt
    today = _dt.date(2026, 12, 1)
    root = _eval_root("2026-11-30", template_generated="2026-11-25", promote_dates=("2026-11-26",))
    assert validate_build.eval_freshness_issues(root, today) == []


def test_mut_eval_freshness_fires_on_stale_report():
    import validate_build, datetime as _dt
    today = _dt.date(2026, 12, 1)
    root = _eval_root("2026-09-29", template_generated="2026-11-25", promote_dates=("2026-11-26",))
    codes = [c for c, _t, _d in validate_build.eval_freshness_issues(root, today)]
    assert codes == ["Q01_eval_report_stale", "Q01_eval_report_stale"]      # precision + recall
    # boundary: exactly 14 days is still fresh, 15 is stale
    assert validate_build.eval_freshness_issues(_eval_root("2026-11-17", "2026-11-25", ("2026-11-26",)), today) == []
    assert len(validate_build.eval_freshness_issues(_eval_root("2026-11-16", "2026-11-25", ("2026-11-26",)), today)) == 2


def test_mut_eval_freshness_fires_on_unpromoted_template():
    import validate_build, datetime as _dt
    today = _dt.date(2026, 12, 1)
    stale = _eval_root("2026-11-30", template_generated="2026-11-10", promote_dates=("2026-09-29",))
    assert [c for c, *_ in validate_build.eval_freshness_issues(stale, today)] == ["Q02_review_unpromoted"]
    promoted = _eval_root("2026-11-30", template_generated="2026-11-10", promote_dates=("2026-11-12",))
    assert validate_build.eval_freshness_issues(promoted, today) == []
    # legacy (no dated template): the last promote itself must be recent — today's real repo state
    legacy = _eval_root("2026-11-30", template_generated=None, promote_dates=("2026-09-29",))
    assert [c for c, *_ in validate_build.eval_freshness_issues(legacy, today)] == ["Q02_review_unpromoted"]


def test_eval_freshness_wired_into_run_validation():
    import validate_build, datetime as _dt
    items = [dict(i) for i in FIXTURES]
    o = build.overview_stats(items)
    meta = {"build_ts": _dt.datetime(2026, 12, 1, tzinfo=_dt.timezone.utc), "check_links": False,
            "eval_root": _eval_root("2026-09-29", promote_dates=("2026-09-29",))}
    codes = {i.code for i in validate_build.run_validation(
        items, o, {"contributing": 3, "expected": 5, "failed": []}, meta, build).issues}
    assert {"Q01_eval_report_stale", "Q02_review_unpromoted"} <= codes


# --- scheduled-run robustness (A-21) ------------------------------------------------------------------
def test_daily_workflow_offhour_cron_with_idempotent_fallback():
    """Top-of-the-hour crons are GitHub's most delayed/dropped slot. Require: >=2 schedules, none at minute 0,
    a concurrency group, and a gate job the build depends on (fallback no-ops if today's build exists)."""
    import re as _re
    wf = (_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
    crons = _re.findall(r'cron:\s*"([^"]+)"', wf)
    assert len(crons) >= 2, crons
    assert all(c.split()[0] not in ("0", "00") for c in crons), crons
    assert _re.search(r"^concurrency:\s*\n\s+group:", wf, _re.M)
    assert "needs: gate" in wf and "needs.gate.outputs.run == 'true'" in wf
    assert "origin/main:docs/build.json" in wf          # the gate reads today's published build, not the stale checkout


# --- weekly review sampler (A-08 / C3) ----------------------------------------------------------------
def test_sampler_carries_declared_layer_and_gnews():
    """The public export names the curated feed (`feed`), the final `stage` and `via_gnews` — not `layer` /
    `gnews`. The sampler read the latter, so EVERY template row had declared_layer "" and gnews False and the
    promoted gold re-classified from an empty starting stage. Fixed: declared layer from the feed's configured
    layer (private feeds.yaml) when available, else the final stage, recorded in `declared_layer_source`."""
    import importlib
    sfr = importlib.import_module("sample_for_review")
    lm = sfr.declared_layer_map({"rss": [{"name": "STAT", "layer": "industry"}],
                                 "gnews": [{"name": "Q-access", "layer": "access"}], "hubs": [{"slug": "x"}]})
    row = sfr.template_row("stratum", {"title": "t", "feed": "Q-access", "stage": "regulation", "via_gnews": "yes"}, lm)
    assert (row["declared_layer"], row["declared_layer_source"], row["gnews"]) == ("access", "feeds", True)
    row = sfr.template_row("stratum", {"title": "t", "feed": "Unknown", "stage": "regulation", "via_gnews": ""}, lm)
    assert (row["declared_layer"], row["declared_layer_source"], row["gnews"]) == ("regulation", "final-stage", False)
    assert row["verdict"] == "" and row["reviewer"] == ""          # never pre-filled: a human fills these


# --- fresh-sample headline (A-09) ------------------------------------------------------------------------
def test_wilson_interval_arithmetic():
    import importlib
    rp = importlib.import_module("run_precision")
    lo, hi = rp.wilson(18, 25)                       # the 2026-10-06 fresh sample: 18/25 = 72%
    assert round(lo, 3) == 0.524 and round(hi, 3) == 0.857
    lo, hi = rp.wilson(25, 25)
    assert hi == 1.0 and round(lo, 3) == 0.867       # perfect score still has a lower bound < 100%
    assert rp.wilson(0, 0) is None


def test_fresh_sample_pools_human_verdicts_only():
    import importlib, tempfile, json as _j
    rp = importlib.import_module("run_precision")
    d = Path(tempfile.mkdtemp())
    human = {"items": [{"url": "u1", "verdict": "ok"}, {"url": "u2", "verdict": "wrong"},
                       {"url": "u3", "verdict": "ambiguous"}, {"url": "u4", "verdict": ""}]}
    draft = {"_draft": "assistant", "items": [{"url": "u9", "verdict": "ok"}]}
    sugg = {"_suggestions_by": "x", "items": [{"url": "u8", "verdict": "ok"}]}
    rowbot = {"items": [{"url": "u7", "verdict": "ok", "reviewer": "machine-draft"}]}
    for n, t in (("h", human), ("d", draft), ("s", sugg), ("r", rowbot)):
        (d / f"review_template_{n}.json").write_text(_j.dumps(t), encoding="utf-8")
    rolling = [{"url": "u1", "verdict": "ok"}, {"url": "u5", "verdict": "ok"}, {"url": "u6"}]   # u1 promoted once
    rows, src = rp.human_verdicts([str(p) for p in d.glob("review_template_*.json")], rolling)
    assert sorted(rows) == [("u1", "ok"), ("u2", "wrong"), ("u3", "ambiguous"), ("u5", "ok")]
    block = "\n".join(rp.render_fresh(rows, src))
    assert block.startswith("## Current accuracy (fresh sample)") and "**50%**" in block and "(2/4;" in block
    # the sample's review date is always shown, so an old sample can't pass as current accuracy
    rows, src = rp.human_verdicts([], [{"url": "a", "verdict": "ok", "reviewed_on": "2026-09-14"}])
    assert "Most recent reviewed sample: **2026-09-14**" in "\n".join(rp.render_fresh(rows, src))


def test_promote_refuses_machine_drafted_templates():
    import importlib, tempfile, json as _j, sys as _s
    pr = importlib.import_module("promote_reviews")
    d = Path(tempfile.mkdtemp())
    for name, t in (("draft.json", {"_draft": "x", "items": [{"url": "a", "verdict": "ok"}]}),
                    ("bot.json", {"items": [{"url": "a", "verdict": "ok", "reviewer": "machine-draft"}]})):
        (d / name).write_text(_j.dumps(t), encoding="utf-8")
        argv = _s.argv
        _s.argv = ["promote_reviews.py", "--template", str(d / name), "--rolling", str(d / "roll.json"),
                   "--frozen", str(d / "frozen.json"), "--metrics", str(d / "m.jsonl")]
        try:
            assert pr.main() == 2
        finally:
            _s.argv = argv
        assert not (d / "roll.json").exists() and not (d / "m.jsonl").exists()   # nothing written


# --- classification error families (A-10 / A-11; fresh-sample misses 2026-09-14) -------------------------
# The 7 misses were fixed item-by-item on 2026-09-29 (rolling gold, 100%), but paraphrases of each family
# still misclassified. These pin the PATTERN, with counter-cases that must NOT move.
def _cls(title, source, declared, gnews=False):
    return build.classify_for_eval({"title": title, "source": source, "url": "https://t/" + title[:40],
                                    "declared_layer": declared, "gnews": gnews})


def test_family_fda_clearance_is_never_access():
    for t, s in (("HeartFlow receives FDA De Novo authorization for plaque analysis; Medicare payment expected",
                  "Healthcare IT News"),
                 ("Viz.ai secures FDA 510(k) clearance for AI stroke software; reimbursement push next", "Fierce Healthcare"),
                 ("FDA clears Aidoc AI triage algorithm, company eyes reimbursement", "MedTech Dive")):
        for declared in ("access", "industry"):
            got = _cls(t, s, declared, gnews=True)["stage"]
            assert got != "access", (t, declared, got)
    # counter-cases: the EVENT is a payment/coverage decision about an FDA-cleared device → stays access
    assert _cls("CMS grants NTAP to FDA-cleared AI stroke software", "Healthcare IT News", "access", True)["stage"] == "access"
    assert _cls("Bayesian Health's FDA-Cleared Continuous AI Sepsis Monitor Approved for Medicare New Technology "
                "Add-on Payment", "Healthcare IT News", "access", True)["stage"] == "access"


def test_family_lightweight_review_formats_excluded():
    for t in ("Artificial intelligence in pediatric radiology: a brief review.",
              "Telemedicine for chronic disease: a mini-review.", "AI scribes: a short review",
              "Machine learning for clinicians: a primer."):
        assert _cls(t, "PubMed — AI × HTA/HEOR", "clinical")["stage"] == "(excluded)", t
    # systematic reviews / meta-analyses are NOT excluded (narrative + scoping reviews are, since D4:
    # see test_d4_narrative_and_scoping_reviews_excluded)
    for t in ("Deep learning for diabetic retinopathy screening: a systematic review and meta-analysis.",):
        assert _cls(t, "PubMed — AI × HTA/HEOR", "clinical")["stage"] == "clinical", t


def test_family_llm_meta_evaluation_is_research():
    for t in ("Evaluating the accuracy of GPT-5 on USMLE-style questions",
              "Hallucinated references in LLM-generated medical literature reviews",
              "Reference accuracy of AI chatbots in citing medical literature",
              "Large language models as coding agents for clinical data pipelines"):
        assert _cls(t, "medRxiv — Health Informatics", "clinical")["stage"] == "research", t
    # an LLM evaluated ON a clinical task / with clinical validation stays clinical
    for t in ("Accuracy of ChatGPT-4o and Gemini-1.5-Pro in AI-assisted videolaryngological assessment.",
              "Benchmarking Clinical Safety and Diagnostic Accuracy of Large Language Models in Otorhinolaryngology",
              "LLM-drafted replies to patient portal messages: a randomized trial",
              # word-bounded: 'elicitation' must not read as 'citation' (log replay found this one)
              "Generative AI as a bounded elicitation and evidence-synthesis layer for pain assessment in older "
              "adults with cognitive impairment."):
        assert _cls(t, "medRxiv — Health Informatics", "clinical")["stage"] == "clinical", t


def test_family_sentinel_phenotype_algorithms_excluded():
    for t in ("Heart Failure Algorithm Validated in the Sentinel Distributed Database",
              "Atrial Fibrillation Phenotype Algorithm Development Using Claims Data",
              "Validation of a Myocarditis Case Definition in Sentinel"):
        assert _cls(t, "FDA Sentinel (real-world evidence)", "heor")["stage"] == "(excluded)", t


def test_family_region_wiring_every_named_country():
    R = lambda t, g=True: build.region_of({"title": t, "source": "Some Outlet", "url": "https://n/x", "gnews": g})
    assert R("Pakistan and China Advance AI Hospital Partnership") == "Asia-Pacific"
    assert build.country_of({"title": "Pakistan and China Advance AI Hospital Partnership"}, find_all=True) == ["Pakistan", "China"]
    assert R("Kenya and India sign AI diagnostics pact") == "Middle East & Africa; Asia-Pacific"
    assert R("Nigeria and the United Kingdom partner on AI triage") == "Middle East & Africa; Europe"
    assert R("Indonesia boosts telemedicine funding") == "Asia-Pacific"
    assert R("Hong Kong hospitals deploy AI radiology") == "Asia-Pacific"
    assert R("Oman launches national AI health strategy") == "Middle East & Africa"
    assert R("Woman-led AI startup raises seed round") == ""          # word-bounded: 'oman' ⊄ 'woman'
    assert R("New England Journal study of AI sepsis alerts") == ""    # no false UK from 'New England'


def test_every_detectable_country_has_a_region():
    """The audit invariant: any country label country_of can emit maps to a macro-region (A13 never fires
    for a country we can name)."""
    labels = set(build.MACRO)
    for name in list(build._COUNTRY_NAME_ALIASES) + [k for k in build.MACRO]:
        assert name in labels, name
    for t in ("Cambodia", "Ethiopia", "Kazakhstan", "Nepal", "Uganda", "Oman", "Sri Lanka", "Taiwan"):
        assert build.MACRO.get(t), t


# --- featured link + specialty reconcile (A-13 / A-17) -----------------------------------------------------
def _feat_item(i, days, **kw):
    import datetime as _dt
    d = (_dt.datetime.now(_dt.timezone.utc).date() - _dt.timedelta(days=days)).isoformat()
    base = {"id": i, "layer": "regulation", "summary": "", "date": d, "source": "Trade outlet",
            "url": f"https://trade.example/{i}", "title": f"AI update {i}", "is_primary": True}
    base.update(kw)
    return base


def _slots(pool):
    return build.featured_slots({"clears": [], "econ": [], "reg": [], "featured_pool": pool})


def test_featured_slots_never_take_an_unresolved_google_news_link():
    """2026-12-17 case: a Market access secondary report reached through an unresolved Google News redirect (6 days
    old; the official items are older than 7 days) is never featured. The slot takes the next secondary report that
    links to the article itself, or is omitted."""
    gn = _feat_item("gn", 6, layer="access", url="https://news.google.com/rss/articles/CBMx", gnews=True,
                    resolved_url=None, source="Example association", title="From market entry to payment: AI in health")
    old_official = _feat_item("off", 40, layer="access", stype="HTA / payer", url="https://payer.example/rule",
                              title="Payer final rule: payment for an AI tool")
    direct = _feat_item("dir", 3, layer="access", title="Payers weigh AI tool reimbursement")
    acc = lambda pool: [s for s in _slots(pool) if s["label"] == "Market access"]
    assert build.link_status(gn) == "via Google News" and build.is_primary_source(old_official)
    assert acc([gn, old_official]) == []                                   # nothing else qualifies: omitted
    got = acc([gn, old_official, direct])
    assert len(got) == 1 and got[0]["item"]["id"] == "dir" and not got[0]["primary"]
    assert "direct link to the article" in got[0]["why"]
    # even ranked first, the unresolved redirect never leads; other slots are unaffected
    hi = dict(gn, materiality="coverage_or_payment_change")
    assert all(s["item"]["id"] != "gn" for s in _slots([hi, direct]))
    reg = _feat_item("reg", 1, stype="Regulator", url="https://regulator.example/x", title="Regulator authorises AI tool")
    assert [s["label"] for s in _slots([gn, reg])] == ["Regulatory"]
    # the published rule says so (Briefing info and Methods -> Ranking share the line)
    assert ("a secondary report only when no primary or official-source item of that domain is dated in the last 7 "
            "days, and only with a direct link to the article.") in build.FEATURED_RULE_LINE


def test_featured_slots_one_per_domain_primary_first_72h_then_7_days_none_omitted():
    """Up to three featured slots (Regulatory, Market access, Clinical evidence): each the highest-ranked primary or
    official-source item of its domain dated in the last 72 h, else the last 7 days; a secondary report only when no
    primary item is dated in the last 7 days; an empty slot is omitted (no filler)."""
    assert [l for _k, l in build.FEATURED_SLOTS] == ["Regulatory", "Market access", "Clinical evidence"]
    prim = _feat_item("prim", 1, source="MHRA", url="https://www.gov.uk/government/news/x",
                      title="MHRA clarifies regulatory status of AI scribes")
    prim5 = _feat_item("prim5", 5, source="FDA", url="https://www.fda.gov/p5", title="FDA authorises AI ECG software")
    # secondary reports of a regulatory decision (the Regulatory slot takes a regulator or a regulatory decision)
    sec = _feat_item("sec", 0, title="Hospitals expand AI scribes", materiality="formal_regulatory_decision")
    gn = _feat_item("gn", 0, gnews=True, url="https://news.google.com/rss/articles/CBM1", source="Some outlet",
                    materiality="formal_regulatory_decision")
    old = _feat_item("old", 20, source="FDA", url="https://www.fda.gov/old", title="FDA authorises AI sepsis tool")
    assert build.is_primary_source(prim) and not build.is_primary_source(sec) and not build.is_primary_source(gn)
    one = lambda pool: [(x["label"], x["item"]["id"]) for x in _slots(pool)]
    assert one([sec, gn, prim]) == [("Regulatory", "prim")]                  # primary in 72 h
    assert one([sec, prim5]) == [("Regulatory", "prim5")]                    # a primary in 7 days beats a fresh report
    assert one([gn, sec]) == [("Regulatory", "sec")]                         # secondary only: an open link first
    # 2026-12-20: an official-channel item has a 30-day window in this slot; past it, the slot is omitted
    assert one([old]) == [("Regulatory", "old")] and one([sec, old]) == [("Regulatory", "old")]
    assert one([dict(old, date=_feat_item("z", 31)["date"])]) == [] and _slots([]) == []
    paid = _feat_item("p", 0, title="STAT+: FDA digital health leader promises generative AI guidance")
    assert one([paid]) == []                                                 # never paywalled
    acc = _feat_item("acc", 2, layer="access", source="CMS", url="https://www.cms.gov/a",
                     title="CMS finalises payment for AI-enabled imaging analysis")
    cli = _feat_item("cli", 1, layer="clinical", source="ClinicalTrials.gov",
                     url="https://clinicaltrials.gov/study/NCT1", title="AI sepsis alert randomised trial",
                     _text="An AI sepsis alert.")
    ind = _feat_item("ind", 0, layer="industry", title="Vendor raises funds for AI scribe")
    sl = _slots([ind, cli, acc, prim])
    assert [(x["label"], x["item"]["id"]) for x in sl] == [("Regulatory", "prim"), ("Market access", "acc"),
                                                          ("Clinical evidence", "cli")]
    assert all(x["item"]["layer"] == k for x, (k, _l) in zip(sl, build.FEATURED_SLOTS))
    assert sl[0]["why"] == ("The highest-ranked official-source Regulatory item dated in the last 30 days, by the "
                            "published ranking rules.")
    assert sl[2]["why"] == ("The highest-ranked primary or official-source Clinical evidence item dated in the last 72 "
                            "hours, by the published ranking rules.")
    cli5 = _slots([dict(cli, date=prim5["date"])])
    assert cli5[0]["why"].endswith("dated in the last 7 days, by the published ranking rules.")
    assert "no primary or official-source Regulatory item is dated in the last 7 days" in _slots([sec])[0]["why"]


def test_featured_slots_render_with_their_rule_and_no_filler():
    import datetime as _dt
    import re as _re
    today = _dt.datetime.now(_dt.timezone.utc).date()
    items, o = _pipeline()
    for it in items:
        it["date"] = (today - _dt.timedelta(days=31)).isoformat()           # nothing in any window: no section
    o = build.overview_stats(items)
    home, _a = build.overview_html(items, None, o, [], "")
    assert "art-flag" not in home and "A quiet day" not in home and "Why featured" not in home
    assert 'id="b-featured"' not in home and ">Featured<" not in home
    # one slot only: still no section, and its item stays in Latest
    reg = [it for it in items if it["layer"] == "regulation"][0]
    reg["date"] = today.isoformat()
    o = build.overview_stats(items)
    home, _a = build.overview_html(items, None, o, [], "")
    assert len(build.featured_slots(o)) == 1 and build.shown_slots(o) == [] and 'id="b-featured"' not in home
    assert build.FEATURED_RULE_LINE not in _html_unescape(home)
    assert _html_escape(reg["title"]) in home.split('id="b-latest"', 1)[1]
    for it in items:
        it["date"] = today.isoformat()
    o = build.overview_stats(items)
    home, _a = build.overview_html(items, None, o, [], "")
    flags = _re.findall(r'<span class="art-flag">([^<]+)</span>', home)
    assert flags == [_html_escape("Featured \u00b7 " + x["label"]) for x in build.featured_slots(o)]
    assert len(flags) >= 2 and "Why featured" not in home
    assert home.count(_html_escape(build.FEATURED_RULE_LINE)) == 1
    assert (f'How featured items are chosen</summary><div class="howto-b"><p>{_html_escape(build.FEATURED_RULE_LINE)}'
            '</p></div></details>') in home


def test_mut_h04_judges_the_featured_slots():
    """H04: a secondary report in a slot while a primary item of that domain is dated in the last 7 days is an
    ERROR; an unresolved Google-News link is never featured (the slot is omitted; H04 stays as a guard, an ERROR);
    a paywalled or stale feature is an ERROR."""
    import validate_build, datetime as _dt
    today = _dt.datetime.now(_dt.timezone.utc).date().isoformat()
    gn = _vmk(10, title="Bracco and Avicenna.AI announce FDA clearance for UPTUNITY", layer="regulation",
              url="https://news.google.com/rss/articles/CBMb", source="PR Newswire", date=today)
    gn["gnews"] = True
    gn["materiality"] = "formal_regulatory_decision"      # reports the clearance: eligible for the Regulatory slot
    prim = _vmk(11, title="MHRA clarifies regulatory status of AI scribes", layer="regulation",
                url="https://www.gov.uk/x", source="MHRA", date="2026-01-02")   # stale primary
    items = [gn, prim]

    def issues(pool=None):
        pool = pool or items
        o = build.overview_stats(pool)
        return {(i.code, i.level) for i in validate_build.run_validation(
            pool, o, {"contributing": 1, "expected": 1, "failed": []}, {"check_links": False}, build).issues
            if i.code.startswith("H0")}
    # stale primary, the only secondary an unresolved redirect: no slot (2026-12-17), so no H04
    assert build.featured_slots(build.overview_stats(items)) == [] and issues() == set()
    gn["resolved_url"] = "https://www.prnewswire.com/news-releases/uptunity.html"
    assert issues([gn]) == set()
    gn["resolved_url"] = None
    prim["date"] = today                                          # a fresh primary leads
    assert build.featured_slots(build.overview_stats(items))[0]["item"] is prim and issues() == set()
    saved = build.featured_slots
    slot = lambda it: [{"layer": "regulation", "label": "Regulatory", "item": it, "days": 2, "primary": False,
                        "why": "x"}]
    try:                                                          # the rule broken
        build.featured_slots = lambda o, today=None: slot(gn)
        assert issues() == {("H04_featured_secondary_over_primary", "ERROR"), ("H04_featured_gnews", "ERROR")}
        prim["date"] = "2026-01-02"
        assert issues() == {("H04_featured_gnews", "ERROR")}      # the guard alone
        prim["date"] = today
        build.featured_slots = lambda o, today=None: slot(dict(prim, title="STAT+: MHRA clarifies AI scribes"))
        assert ("H04_featured_paywalled", "ERROR") in issues()
        build.featured_slots = lambda o, today=None: slot(dict(prim, date="2025-01-01"))
        assert ("H04_featured_stale", "ERROR") in issues()
        build.featured_slots = lambda o, today=None: [dict(slot(prim)[0], layer="access", label="Market access")]
        assert ("H01_featured_slot_domain", "ERROR") in issues()
    finally:
        build.featured_slots = saved


def _kp_o(items):
    o = build.overview_stats(items)
    return o


def test_key_points_templates_each_shown_only_when_its_condition_holds():
    """2026-12-16: 3-4 Key points from fixed templates stored once; plain counts, no interpretation."""
    T = build.KEY_POINT_TEMPLATES
    src = (_ROOT / "build.py").read_text(encoding="utf-8")
    for k in ("developments", "clinical", "clinical_design", "payment", "regulatory", "hta"):
        for line in T[k]:
            assert src.count('"' + line + '"') == 1, ("stored once", line)
    words = " ".join(" ".join(v) if isinstance(v, tuple) else v for v in T.values()).lower()
    for w in ("because", "due to", "led to", "driven", "significant", "important", "surge", "likely", "may "):
        assert w not in words, w
    mk = lambda i, layer, **kw: dict({"id": i, "layer": layer, "summary": "", "date": "2026-12-15", "tier": "daily",
                                      "topics": [], "source": "X", "url": f"https://x.org/{i}", "title": f"t {i}"}, **kw)
    # no clinical items: no clinical point; a zero is a count detected in monitored sources, never an absence
    items = [mk("a", "research"), mk("b", "industry")]
    kp = build.key_points(items, _kp_o(items))
    assert kp[0] == "2 developments were detected in monitored sources."
    assert not any("clinical stud" in x for x in kp)
    assert kp[1] == ("Coverage or payment changes, formal regulatory decisions and formal HTA recommendations: none "
                     "identified in monitored records.")                       # 2026-12-17: a zero reads as none identified
    assert not any(x.lower().startswith("no ") or " no " in x.lower() for x in kp)
    # clinical with and without "design not stated"
    stated = [mk("c", "clinical", title="A randomised controlled trial of AI triage", etype="RCT")]
    kp = build.key_points(stated, _kp_o(stated))
    assert "1 was a clinical evidence development." in kp
    plain = [mk("d", "clinical", title="AI model for sepsis alerts", etype="Journal study")]
    kp = build.key_points(plain, _kp_o(plain))
    assert ("1 was a clinical evidence development, with no study design stated in the title or summary.") in kp
    # formal counts: developments by materiality, as the key-figure strip
    o = _kp_o(items)
    o["materiality_events"] = {"coverage_or_payment_change": 2, "formal_regulatory_decision": 1,
                               "formal_hta_recommendation": 3}
    kp = build.key_points(items, o)
    assert ("Detected in monitored sources: 2 coverage or payment changes, 1 formal regulatory decision and "
            "3 formal HTA recommendations.") in kp
    o["materiality_events"] = {"formal_regulatory_decision": 4}
    assert ("Detected in monitored sources: 4 formal regulatory decisions. Coverage or payment changes and formal "
            "HTA recommendations: none identified in monitored records.") in build.key_points(items, o)
    # the cluster point only when the largest regulatory cluster has 3+ reports
    reg = [mk(f"m{n}", "regulation", source="MHRA", url=f"https://www.gov.uk/m{n}", cluster_id="ev-m0",
              is_primary=(n == 0), materiality="proposed_decision", title="MHRA seeks views on AI devices")
           for n in range(3)]
    kp = build.key_points(reg, _kp_o(reg))
    assert kp[-1] == "One MHRA consultation accounted for 3 of this build\u2019s regulatory reports." and len(kp) <= 4
    kp2 = build.key_points(reg[:2], _kp_o(reg[:2]))
    assert not any("accounted for" in x for x in kp2)


def test_key_points_typical_needs_seven_builds_of_event_history_and_history_logs_events():
    items = [dict(id=f"e{n}", layer="research", summary="", date="2026-12-15", tier="daily", topics=[], source="X",
                  url=f"https://x.org/{n}", title="t") for n in range(5)]
    o = build.overview_stats(items)
    rows = lambda k: [{"date": f"2026-12-{d:02d}", "total": 9, "events_total": 10} for d in range(1, k + 1)] + [{}]
    assert "typical" not in build.key_points(items, o, rows(6))[0]
    assert "typical" not in build.key_points(items, o, [{"total": 9}] * 20 + [{}])[0]          # items only: never
    assert build.key_points(items, o, rows(7))[0] == "5 developments were detected in monitored sources (typical: about 10)."
    build.private_put = lambda *a, **k: True
    row, _ = build.log_history(items, [], token=None)
    assert row["events_total"] == build.event_count(items) == 5 and row["total"] == 5


def test_theme_text_contrast_meets_aa_in_light_and_dark():
    """2026-12-16: every text colour token is >= 4.5:1 on both page backgrounds, in light and dark mode; the CSS
    carries the same tokens; one burgundy accent; amber only for warnings."""
    for mode, th in build.THEME.items():
        for fg in ("ink", "ink-2", "mute", "faint", "accent"):
            for bg in ("bg", "bg-soft"):
                assert _contrast(th[fg], th[bg]) >= 4.5, (mode, fg, bg, _contrast(th[fg], th[bg]))
        assert _contrast(th["warn-ink"], th["warn-bg"]) >= 4.5, mode
    light, dark = build.CSS.split("@media(prefers-color-scheme:dark)", 1)
    for k, v in build.THEME["light"].items():
        assert f"--{k}:{v}" in light, k
    for k, v in build.THEME["dark"].items():
        assert f"--{k}:{v}" in dark.split("}}", 1)[0], k
    assert build.THEME["light"]["accent"] == "#8E2A2A"
    assert "fonts.googleapis" not in build.CSS and "http" not in build.CSS.split("CSS")[0]
    for f in build.FONT_FILES:
        assert f"url(fonts/{f})" in build.CSS and (_ROOT / "assets" / "fonts" / f).exists()
    for f in build.FONT_LICENCES:
        assert "SIL OPEN FONT LICENSE" in (_ROOT / "assets" / "fonts" / f).read_text(encoding="utf-8").upper()


def test_figures_are_numbered_in_order_per_view_with_a_data_note():
    import re as _re
    items, o = _pipeline()
    home, analysis = build.overview_html(items, None, o, [], "")
    page = _render_page(overview=home, analysis_extra=analysis)
    hm = page.split('id="view-overview"', 1)[1].split('id="view-analysis"', 1)[0]
    assert _re.findall(r'<span class="fig-n">Figure (B\d+)\.</span>', hm) == []          # the domain stack replaces B1
    assert '<div class="dsbar" role="img"' in home
    an = page.split('id="view-analysis"', 1)[1].split('id="view-feed"', 1)[0]
    nums = [int(n) for n in _re.findall(r'<span class="fig-n">Figure A(\d+)\.</span>', an)]
    assert nums == list(range(1, 10)), nums                          # nine Analysis figures, A1-A9
    assert build.FIG_NUM not in page
    # 2026-12-20: a data note only where it says something specific to the figure; never an empty one
    for f in an.split("<figure")[1:]:
        nt = _re.search(r'<p class="fig-note">(.*?)</p>', f.split("</figure>", 1)[0], _re.S)
        assert nt is None or nt.group(1) == build.COUNTS_LINK or _re.match(r"<b>Data note\.</b> \S", nt.group(1)), f[:90]
    # Figure A1 counts events, decision domains in burgundy, the others grey
    for k in build.LAYERS:
        cls = "hb-f dec" if k in build.DECISION_LAYERS else 'hb-f"'
        assert _re.search(r'data-layer="' + k + r'"[^>]*>.*?' + _re.escape(cls), analysis, _re.S), k
    two = build.figure_html("a", "") + build.figure_html("b", "", fid="own")
    assert build.number_figures(two, "M", start=3) == two.replace(
        '<figure class="fig">', '<figure class="fig" id="fig-m3">', 1).replace(
        "Figure \u00a7.", "Figure M3.", 1).replace("Figure \u00a7.", "Figure M4.", 1)


def test_cite_as_line_masthead_tabs_and_footer():
    import re as _re
    page = _render_page()
    want = build.CITE_AS.format(date=_re.search(r'data-built="(\d{4}-\d{2}-\d{2})', page).group(1)
                                if _re.search(r'data-built="(\d{4}-\d{2}-\d{2})', page) else "", version=build.TAXONOMY_VERSION)
    foot = page.split('<footer class="pagefoot">', 1)[1]
    assert "Cite as: Sarmah A. AI in Health Evidence Monitor. Daily build " in foot
    assert f"taxonomy {build.TAXONOMY_VERSION}." in foot
    for w in ("Methods", "Coverage", "RSS", "CSV", "JSON", "GitHub", "Code: ", "MIT", "CC BY 4.0", "No tracking", "Disclaimer"):
        assert w in foot, w
    about = page.split('id="view-about"', 1)[1].split("</main>", 1)[0]
    assert '<h2 class="sec-l">Maintained by</h2>' in about and '<span class="abname">Archita Sarmah, PhD</span>' in about
    assert "Cite as: Sarmah A." not in about and 'href="#cite"' in about                    # footer only
    assert page.count("Cite as: Sarmah A.") == len(build.SITE_PAGES)                             # once per page
    tabs = _re.findall(r'<a class="tab[^"]*" href="([a-z]+\.html)" data-tab="(\w+)"[^>]*>([A-Za-z]+)', page)
    assert [(t, l) for _f, t, l in tabs[:5]] == [("overview", "Briefing"), ("analysis", "Analysis"), ("feed", "Evidence"),
                                                 ("sources", "Methods"), ("about", "About")]
    assert [f for f, _t, _l in tabs[:5]] == [fn for _t, fn, _l in build.SITE_PAGES]
    assert "AI in Health" in page.split('<header class="mh">', 1)[1] and "Evidence Monitor" in page
    assert want.startswith("Cite as:")


def test_specialty_follow_topics_share_the_specialty_matcher():
    """A-17: the specialty follow-topics and the Analysis specialty scan are ONE matcher (clinical_area_of:
    title + summary, SPECIALTIES vocabulary). Before, the topics also read the SOURCE name (so every item
    from a 'Radiology & Imaging' feed or specialty-named query was tagged) and had a narrower vocabulary
    (no 'carcinoma'/'malignan'/'cbt'), so A08 warned on most builds."""
    import validate_build
    cases = [("Deep learning detects hepatocellular carcinoma on contrast CT", "PubMed — AI clinical validation"),
             ("AI triage for sepsis in the emergency department", "medRxiv — Radiology & Imaging"),
             ("Chatbot-delivered CBT for adolescents: pilot study", "medRxiv — Health Informatics"),
             ("Echocardiography AI for heart failure screening", "NEJM AI"),
             ("CB-COMIL: interpretable prediction of melanoma immunotherapy response", "medRxiv — Oncology"),
             ("Big tech bets on AI assistants", "Oncology AI — news query")]
    # a preprint server's SUBJECT CATEGORY is content classification (counts); a search-query name is not
    onc = {"id": "y", "title": "CB-COMIL: interpretable prediction of melanoma immunotherapy response",
           "source": "medRxiv — Oncology", "summary": "", "layer": "clinical", "url": "https://u/y"}
    assert "Oncology" in build.clinical_area_of(onc)
    q = {"id": "z", "title": "Big tech bets on AI assistants", "source": "Oncology AI — news query",
         "summary": "", "layer": "industry", "url": "https://news.google.com/rss/articles/z", "gnews": True}
    assert build.clinical_area_of(q) == []
    for title, src in cases:
        it = {"id": "x", "title": title, "source": src, "summary": "", "layer": "clinical", "url": "https://u/x"}
        tags = build.tag_topics([it])[0]["topics"]
        areas = build.clinical_area_of(it)
        for label, slug in validate_build._SPECIALTY_TOPIC.items():
            assert (label in areas) == (slug in tags), (title, label, slug)


# --- AI-vendor / horizon subclass (A-16; decision 2026-12-01: keep, subclass, exclude from market access) ---
def _vendor_items():
    import datetime as _dt
    today = _dt.datetime.now(_dt.timezone.utc).date().isoformat()
    v1 = _vmk(30, title="More ways to move care forward with ChatGPT for Healthcare: coverage and reimbursement",
              layer="industry", source="OpenAI", url="https://openai.com/index/x", date=today)
    v2 = _vmk(31, title="FDA authorization pathway for AI agents explained", layer="regulation",
              source="AI newsletter (test)", url="https://newsletter.example/ai/x", date=today)
    trade = _vmk(32, title="'Prof Oak' is now lending his expertise to Anthropic", layer="industry",
                 source="Endpoints News", url="https://endpoints.news/x", date=today)
    reg = _vmk(33, title="MHRA clarifies regulatory status of AI scribes", layer="regulation",
               url="https://www.gov.uk/government/news/x", source="MHRA — GOV.UK (primary)", date=today)
    return v1, v2, trade, reg


def test_ai_vendor_items_subclassed_listed_and_filterable():
    with _roles(ai_vendor={"OpenAI", "AI newsletter (test)"}):
        _ai_vendor_items_subclassed_listed_and_filterable()
    # without the optional private extension, the domain fallback still marks the lab's own blog
    v1, v2, trade, reg = _vendor_items()
    assert build.is_ai_vendor(v1) and not build.is_ai_vendor(trade) and not build.is_ai_vendor(reg)


def _ai_vendor_items_subclassed_listed_and_filterable():
    v1, v2, trade, reg = _vendor_items()
    assert build.is_ai_vendor(v1) and build.is_ai_vendor(v2)
    assert not build.is_ai_vendor(trade) and not build.is_ai_vendor(reg)   # trade press ABOUT a vendor is not
    tagged = build.tag_topics([dict(v1), dict(trade)])
    assert "ai-vendor-horizon" in tagged[0]["topics"] and "ai-vendor-horizon" not in tagged[1]["topics"]
    assert "Horizon" in build.TOPIC_PILLARS
    # still listed: the subclass is exported, the item is not dropped
    import tempfile, json as _j
    tmp = Path(tempfile.mkdtemp()); orig = build.DOCS
    try:
        build.DOCS = tmp
        build.write_export([dict(v1), dict(reg)])
        rows = _j.loads((tmp / "data" / "feed-latest.json").read_text(encoding="utf-8"))["items"]
    finally:
        build.DOCS = orig
    assert [r["subclass"] for r in rows] == [build.AI_VENDOR_SUBCLASS, ""]


def test_mut_ai_vendor_excluded_from_market_access_and_featured():
    with _roles(ai_vendor={"OpenAI", "AI newsletter (test)"}):
        _mut_ai_vendor_excluded()


def _mut_ai_vendor_excluded():
    v1, v2, trade, reg = _vendor_items()
    items = [v1, v2, trade, reg]
    o = build.overview_stats(items)
    assert v2 not in o["reg"] and v1 not in o["reg"]
    assert all(not build.is_ai_vendor(i) for i in o["authorisations"] + o["coverage_actions"])
    assert dict(o["pathways"]).get("Reimbursement (general)", 0) == 0   # v1's 'reimbursement' doesn't count
    assert o["layers"]["regulation"] == 2 and sum(o["layers"].values()) == 4   # stage partition unchanged
    assert all(not build.is_ai_vendor(it) for _w, it in build._digest(o))
    feat = build.select_featured(o)
    assert feat is not None and feat[1]["id"] == reg["id"]
    # mutation: if the vendor item were NOT subclassed it would compete for the featured slot
    v2b = dict(v2, source="Some regulator feed")
    o2 = build.overview_stats([v2b, trade])
    assert any(it["id"] == v2b["id"] for _w, it in build._digest(o2))


# --- refinement-cascade stability (A-15) --------------------------------------------------------------------
def _double_hop_item():
    # A chain that survives cascade P1 (D5 removed the old dominant access → regulation → industry chain): the
    # benign P4 two-step heor → clinical (no economic signal) → research (a governance/methods paper). Real log
    # item, 2026-12-02.
    return {"id": "dh", "title": "Reframing risk management for AI-enabled medical devices: A dual-layer risk "
                                 "governance framework.",
            "source": "PubMed — regulatory science & AI policy", "url": "https://pubmed.ncbi.nlm.nih.gov/dh/",
            "summary": "", "layer": "heor"}


def test_refine_hops_recorded_and_multi_hop_flagged():
    it = build.apply_classification_refiners([_double_hop_item()], trace=True)[0]
    assert it["layer"] == "research" and it["_refine_hops"] == 2
    assert [t[0] for t in it["_refine_trail"]] == ["refine_heor_layer", "refine_governance_methods_to_research"]
    reasons = build.boundary_reasons(it)
    assert any(r.startswith("multi-hop reclassification (2 hops") for r in reasons), reasons
    one = build.apply_classification_refiners([dict(_double_hop_item(), title="Hospital deploys AI triage",
                                                    layer="industry")], trace=True)[0]
    assert one.get("_refine_hops", 0) < 2 and not any(r.startswith("multi-hop") for r in build.boundary_reasons(one))


def test_mut_multi_hop_items_always_reach_the_review_queue():
    """The queue is capped (_REVIEW_QUEUE_MAX); a ≥2-hop item must never be cut by the cap even when many
    single-hop items carry more reasons."""
    import validate_build
    many = []
    for n in range(validate_build._REVIEW_QUEUE_MAX + 5):
        it = _vmk(100 + n, title=f"Ghana and China partner on AI hospital deal {n}", layer="industry")
        it["_refine_trail"] = [("refine_x", "access", "industry")]
        many.append(it)
    dh = build.apply_classification_refiners([_double_hop_item()], trace=True)[0]
    dh.update({"id": "dh", "etype": "Industry news", "strength": "Market signal", "stype": "Other"})
    items = many + [dh]
    r = validate_build.run_validation(items, build.overview_stats(items),
                                      {"contributing": 1, "expected": 1, "failed": []}, {"check_links": False}, build)
    assert len(r.review_queue) == validate_build._REVIEW_QUEUE_MAX
    assert any(q["title"].startswith("Reframing risk management") for q in r.review_queue)


# --- A-24: safety-alert / recall sources must carry an AI / software / digital-health signal ----------------
def test_safety_alert_source_needs_ai_signal():
    """The MHRA drug & device alert feed publishes every medicines defect and recall. 'Toradol 30 mg/mL' passed
    the AI gate on the bare token 'ml' (millilitres) and ranked #2 on 2026-12-02. An item from a safety-alert or
    recall source is admitted only with an AI / software / digital-health signal; a genuine AI or software
    device alert from the same feed still passes, and the same 'mL' title from another source is unaffected."""
    src = "MHRA — device & drug safety alerts"
    toradol = {"title": "Class 4 Medicines Defect Notification: Atnahs Pharma UK Limited, Toradol 30 mg/mL "
                        "Solution for Injection, EL(26)A/50", "summary": "", "source": src, "layer": "regulation",
               "url": "https://www.gov.uk/drug-device-alerts/class-4-medicines-defect-notification-toradol"}
    ai_alert = {"title": "Field Safety Notice: AI-based chest X-ray triage software may miss pneumothorax",
                "summary": "", "source": src, "layer": "regulation",
                "url": "https://www.gov.uk/drug-device-alerts/fsn-ai-cxr"}
    sw_alert = {"title": "Medical Device Alert: insulin pump app software update causes dosing error",
                "summary": "", "source": src, "layer": "regulation",
                "url": "https://www.gov.uk/drug-device-alerts/mda-pump-app"}
    plain_device = {"title": "Medical Device Alert: infusion set 10 mL syringes recalled", "summary": "",
                    "source": src, "layer": "regulation", "url": "https://www.gov.uk/drug-device-alerts/mda-syr"}
    kept = {i["url"] for i in build.relevance_gate([toradol, ai_alert, sw_alert, plain_device])}
    assert kept == {ai_alert["url"], sw_alert["url"]}
    # keyed on the SOURCE being a safety-alert / recall feed: an 'mL' title from a non-alert AI source is untouched
    other = dict(toradol, source="NEJM AI", url="https://ai.nejm.org/x")
    assert build.relevance_gate([other]) == [other]
    assert build.is_safety_alert_source({"source": "FDA — medical device recalls", "url": ""})
    assert not build.is_safety_alert_source({"source": "MHRA — GOV.UK (primary)", "url": "https://www.gov.uk/x"})


# --- A-25: the feed-log write must retry, fit a multi-MB body, and fail LOUDLY -------------------------------
class _FakeRequests:
    """Stands in for `requests` inside build.private_put: fails the first `fail` PUTs, then succeeds."""
    def __init__(self, fail):
        self.fail, self.calls = fail, []

    def put(self, url, headers=None, json=None, timeout=None):
        self.calls.append(timeout)
        if len(self.calls) <= self.fail:
            raise ConnectionError("simulated timeout")
        return types.SimpleNamespace(raise_for_status=lambda: None, status_code=200)


def _with_fake_requests(fake, fn):
    saved = (getattr(build, "requests"), build.time.sleep, build.PRIVATE_REPO)
    try:
        build.requests, build.PRIVATE_REPO = fake, "o/r"
        build.time.sleep = lambda s: None
        return fn()
    finally:
        build.requests, build.time.sleep, build.PRIVATE_REPO = saved


def test_private_put_retries_with_a_size_aware_timeout():
    """The log is ~5.6 MB (~7.5 MB base64). One 30 s attempt with no retry lost a day's rows on a timeout. Now:
    3 attempts with backoff, and a read timeout that grows with the body."""
    body = "x" * 6_000_000
    fake = _FakeRequests(fail=2)
    rep = {}
    assert _with_fake_requests(fake, lambda: _REAL_PRIVATE_PUT("feed-log.jsonl", body, "tok", "sha1", report=rep))
    assert len(fake.calls) == 3 and rep["attempts"] == 3 and rep["ok"] is True
    read_timeouts = [t[1] if isinstance(t, tuple) else t for t in fake.calls]
    assert min(read_timeouts) >= 120                      # fits a ~6 MB body on a slow link
    small = _FakeRequests(fail=0)
    _with_fake_requests(small, lambda: _REAL_PRIVATE_PUT("cache.json", "{}", "tok"))
    assert len(small.calls) == 1                          # a healthy write is a single PUT


def test_private_put_gives_up_after_three_attempts():
    fake = _FakeRequests(fail=99)
    rep = {}
    assert _with_fake_requests(fake, lambda: _REAL_PRIVATE_PUT("feed-log.jsonl", "x", "tok", "s", report=rep)) is False
    assert len(fake.calls) == 3 and rep["ok"] is False and "ConnectionError" in rep["error"]


def test_mut_feed_log_write_failure_is_loud():
    """Mutation test: a failed feed-log PUT (with a token, i.e. in CI) must surface as a WARN in the validation
    output and in build.json — never as a silent local-file fallback that CI then discards."""
    import validate_build, datetime as _dt, tempfile, json as _j
    saved = (build.private_get, build.private_put, build.ROOT)
    tmp = Path(tempfile.mkdtemp())
    try:
        build.ROOT = tmp
        build.private_get = lambda *a, **k: ("", "sha0")

        def _fail(*a, **k):
            if k.get("report") is not None:
                k["report"].update({"ok": False, "attempts": 3, "error": "ReadTimeout"})
            return False
        build.private_put = _fail
        stats = build.log_detections([_corpus_item()], token="tok")
    finally:
        build.private_get, build.private_put, build.ROOT = saved
    assert stats["write_ok"] is False and stats["write_error"] == "ReadTimeout"
    assert not (tmp / "data" / "feed-log.jsonl").exists()          # no silent local fallback in CI
    items = [dict(i) for i in FIXTURES]
    o = build.overview_stats(items)
    meta = {"build_ts": _dt.datetime(2026, 12, 2, tzinfo=_dt.timezone.utc), "check_links": False,
            "feed_log": stats}
    h = {"contributing": 3, "expected": 5, "failed": []}
    codes = {i.code for i in validate_build.run_validation(items, o, h, meta, build).issues}
    assert "L01_feed_log_write_failed" in codes
    ok = dict(stats, write_ok=True, write_error=None)
    codes = {i.code for i in validate_build.run_validation(items, o, h, dict(meta, feed_log=ok), build).issues}
    assert "L01_feed_log_write_failed" not in codes
    # build.json carries the write result
    docs = Path(tempfile.mkdtemp())
    saved_docs = build.DOCS
    try:
        build.DOCS = docs
        build.write_manifest(items, {"contributing": 3, "expected": 5}, feed_log=stats)
    finally:
        build.DOCS = saved_docs
    man = _j.loads((docs / "build.json").read_text(encoding="utf-8"))
    assert man["feed_log"]["write_ok"] is False and man["feed_log"]["write_error"] == "ReadTimeout"


# --- A-26 / A-27: the log is keyed on id; legacy rows with a history round-trip unchanged ---------------------
def test_feed_log_keys_on_id_not_url():
    """`id` is the log's unique key. The reader used to index rows on url-or-id, so two rows sharing a URL
    collapsed into one index slot and today's item updated whichever came last. Both must survive a refresh,
    and today's item must update the row with ITS id."""
    a = _corpus_item(id="id-a", url="https://x/same", title="First story")
    b = _corpus_item(id="id-b", url="https://x/same", title="Second story")
    rows = []
    for it in (a, b):
        out, _, _ = build.build_detection_records("", [it], "2026-11-01")
        rows.append(out.strip())
    text = "\n".join(rows) + "\n"
    out, new, _ = build.build_detection_records(text, [], "2026-11-02")
    got = [_json.loads(l) for l in out.splitlines() if l.strip()]
    assert [r["id"] for r in got] == ["id-a", "id-b"] and new == 0
    changed = _corpus_item(id="id-a", url="https://x/same", title="First story", layer="regulation")
    out2, new2, recl = build.build_detection_records(out, [changed], "2026-11-03")
    got2 = {r["id"]: r for r in (_json.loads(l) for l in out2.splitlines() if l.strip())}
    assert new2 == 0 and recl == 1 and set(got2) == {"id-a", "id-b"}
    assert len(got2["id-a"]["classification_history"]) == 2       # the change landed on id-a ...
    assert len(got2["id-b"]["classification_history"]) == 1       # ... not on the other row with that URL
    # an item with a NEW id is a new record, even if its URL is already logged
    c = _corpus_item(id="id-c", url="https://x/same", title="Third story")
    out3, new3, _ = build.build_detection_records(out2, [c], "2026-11-04")
    assert new3 == 1 and len([l for l in out3.splitlines() if l.strip()]) == 3


def test_legacy_row_with_history_round_trips():
    """A legacy row (first_classification null, historical_classification_available false) that later gained real
    snapshots (the 9 rows corrected on 2026-12-02) must round-trip: classification fields unchanged by a refresh,
    nothing appended on an unchanged re-observation, and the refresh idempotent."""
    snap = build.item_classification(_corpus_item(), classified_at="2026-09-01", build_id="2026-09-01")
    row = {"schema": build.SCHEMA_VERSION, "id": "p1", "url": "https://www.cms.gov/ntap-ai-2026",
           "title": "Medicare NTAP for AI ECG tool", "source": "CMS — coverage & payment notices",
           "date": "2026-08-01", "first_detected": "2026-08-15", "canonical_url": None, "retrieved_at": None,
           "content_hash": None, "snapshot_ref": None, "historical_classification_available": False,
           "first_classification": None, "classification_history": [snap]}
    text = _json.dumps(row, ensure_ascii=False) + "\n"
    out1, n1, r1 = build.build_detection_records(text, [], "2026-12-02")
    rec = _json.loads(out1.strip())
    for k in ("id", "url", "title", "source", "date", "first_detected", "historical_classification_available",
              "first_classification", "classification_history"):
        assert rec[k] == row[k], k
    assert (n1, r1) == (0, 0) and set(rec) == set(row)              # no extension: no extra fields
    out2, _, _ = build.build_detection_records(out1, [], "2026-12-03")
    assert out2 == out1                                            # idempotent
    item = _corpus_item()                                          # same item re-observed, same classification
    out3, n3, r3 = build.build_detection_records(out1, [item], "2026-12-04")
    rec3 = _json.loads(out3.strip())
    assert (n3, r3) == (0, 0) and rec3["classification_history"] == [snap]
    assert rec3["first_classification"] is None and rec3["historical_classification_available"] is False


# --- D4: narrative and scoping reviews are excluded like quick / mini reviews (systematic + meta-analyses stay) ---
def test_d4_narrative_and_scoping_reviews_excluded():
    """Decision D4 (2026-12-02): narrative and scoping reviews join the lightweight review formats excluded from
    the evidence stages. Systematic reviews and meta-analyses stay, including when the title also says
    'narrative' or 'scoping' alongside them."""
    for t in ("AI-Assisted Interpretation of Prostate MRI: A Narrative Review.",
              "Large language models in nursing education: a scoping review",
              "Digital twins in cardiology - a narrative-review", "Machine learning for sepsis: scoping review protocol"):
        assert _cls(t, "PubMed — AI × HTA/HEOR", "clinical")["stage"] == "(excluded)", t
    for t in ("Deep learning for diabetic retinopathy screening: a systematic review and meta-analysis.",
              "AI triage in emergency care: a systematic review",
              "Wearable ECG accuracy: a meta-analysis",
              "Scoping review and meta-analysis of AI sepsis alerts",
              "Narrative synthesis within a systematic review of AI scribes"):
        assert _cls(t, "PubMed — AI × HTA/HEOR", "clinical")["stage"] != "(excluded)", t


# --- D5 / cascade P1: access → regulation → industry resolved in one hop -------------------------------------------
def test_p1_access_fallback_needs_a_regulatory_signal():
    """Cascade P1 (fix_run_2026-12-01 §4, decision D5): refine_access_layer's fallback sent every non-coverage,
    non-company access item to `regulation`; refine_regulation_layer then demoted the Google-News ones with no
    regulatory signal to `industry` (126 of 158 double hops on the 2026-12-02 log). The fallback now routes to
    regulation only with a regulatory signal in title + summary or, for a native feed, in the source name;
    otherwise straight to industry. Same end state, one hop."""
    summit = {"title": "Times Network India Health Summit 2026 Key Takeaways", "summary": "",
              "source": "India — digital health & ABDM", "url": "https://news.google.com/x1", "gnews": True,
              "layer": "access"}
    items = build.apply_classification_refiners([dict(summit)], trace=True)
    assert items[0]["layer"] == "industry" and items[0]["_refine_hops"] == 1, items[0].get("_refine_trail")
    reg = dict(summit, title="Singapore opens consultation on AI medical device guidance", url="https://news.google.com/x2")
    assert build.apply_classification_refiners([reg])[0]["layer"] == "regulation"
    # a native feed whose SOURCE carries the signal (a regulator) keeps a regulator-news item in regulation
    mhra = {"title": "New AI tools could help spot prostate cancer more accurately", "summary": "",
            "source": "MHRA — News", "url": "https://www.gov.uk/government/news/x", "layer": "access"}
    assert build.apply_classification_refiners([dict(mhra)])[0]["layer"] == "regulation"
    # 2.75: an HTA or dual-role body's NAME (NICE) is no longer that signal: its general news goes to HEOR & HTA
    nice = dict(mhra, source="NICE news", url="https://www.nice.org.uk/x")
    assert build.apply_classification_refiners([dict(nice)])[0]["layer"] == "heor"
    # ... but a Google-News item is never rescued by its query/source NAME (query, not content)
    gn = dict(nice, source="NICE (UK) — news query", url="https://news.google.com/x3", gnews=True)
    assert build.apply_classification_refiners([gn])[0]["layer"] == "industry"


# --- E1: HEOR / HTA carve-out from the D4 narrative / scoping review exclusion ---------------------------------------
def test_e1_heor_hta_scoping_reviews_are_kept():
    """Decision E1 (2026-12-02b): a narrative or scoping review whose title carries an HEOR / HTA signal (economic
    evaluation, cost-effectiveness / -utility, budget impact, value for money, health technology assessment / HTA,
    reimbursement) is kept and classified normally. Clinical scoping reviews, a 'systematic scoping review' with no
    HEOR / HTA signal, and news stories ABOUT a review stay excluded. The four items are the D4 edge cases from
    fix_run_2026-12-02 §4."""
    news = "https://news.google.com/rss/articles/CBMiogFBVV95cUxORDlPTmlady03UFBP?oc=5"
    excluded = (
        ("Digital technologies in inpatient foodservice and nutrition care: a systematic scoping review of intake, "
         "plate waste, measurement, and implementation.", "PubMed — AI × HTA/HEOR", "clinical", False),
        ("Scoping Review Suggests AI in Cancer Screening Shows Potential Cost Savings",
         "LATAM — HTA & coverage (CONITEC)", "industry", True),
        ("AI for Poststroke Epilepsy: Scoping Review of Imaging-Based Prediction Models and Implications for "
         "African Settings.", "PubMed — AI clinical validation (cross-journal, product discovery)", "clinical", False),
    )
    for t, s, d, g in excluded:
        it = {"title": t, "source": s, "url": news if g else "https://pubmed.ncbi.nlm.nih.gov/1/",
              "declared_layer": d, "gnews": g}
        assert build.classify_for_eval(it)["stage"] == "(excluded)", t
    kept = (
        ("Patient-related aspects for health technology assessment of digital health technologies: a scoping review "
         "to inform the EDiHTA framework.", "PubMed — HTA & health-economics journals (AI)"),
        ("Assessing the Value for Money of AI-Assisted Technologies for Older Adults: Scoping Review of Economic "
         "Evaluations.", "PubMed — AI × HTA/HEOR"),
        ("Budget impact of AI triage tools: a narrative review", "PubMed — AI × HTA/HEOR"),
        ("Reimbursement pathways for digital therapeutics in Europe: a scoping review", "PubMed — AI × HTA/HEOR"),
    )
    for t, s in kept:
        got = _cls(t, s, "heor")["stage"]
        assert got == "heor", (t, got)
    # the carve-out reads the title, not the query name: an HEOR-named source does not rescue a clinical review
    assert _cls("Radiomics in spinal research: a narrative review.", "PubMed — AI × HTA/HEOR",
                "clinical")["stage"] == "(excluded)"


# --- CI annotations: only the real build may annotate (2026-12-07) ------------------------------------------
# GitHub turns any stdout line starting with `::error` / `::warning` / `::notice` into a run annotation. The CI test
# step used to print them (the A-25 "Feed-log write FAILED" test, the s0-s3 / "Pipeline degraded" health tests), so
# every green run showed a red annotation for a failure that never happened. build.ci_annotate is the one emitter:
# the real build prints the workflow command; with the test flag set it prints a plain, non-annotating line. The
# standalone runner also captures each test's stdout and shows it (neutralised) only when the test fails.
def _stdout_of(fn):
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ret = fn()
    return buf.getvalue(), ret


def _annotation_lines(text):
    return [ln for ln in text.splitlines() if ln.lstrip().startswith("::")]


def test_ci_annotations_emitted_by_build_path_not_test_path():
    import os
    flag, saved = build.ANNOTATIONS_OFF_ENV, os.environ.get(build.ANNOTATIONS_OFF_ENV)
    saved_deg = os.environ.pop("FAIL_ON_DEGRADE", None)
    health = {"zero_steady": [], "failed": ["s0"], "expected": 10, "contributing": 9, "quiet": [], "undated": 0}
    try:
        os.environ.pop(flag, None)                                   # the real build: no flag
        out, _ = _stdout_of(lambda: build.ci_annotate("error", "Feed-log write FAILED", "not written"))
        assert out == "::error title=Feed-log write FAILED::not written\n", out
        out, _ = _stdout_of(lambda: build._emit_ci_health(health))
        assert _annotation_lines(out) == ["::warning title=Feed error::1 source(s) returned an error this run"], out
        os.environ[flag] = "1"                                       # the test path
        out, _ = _stdout_of(lambda: build.ci_annotate("error", "Feed-log write FAILED", "not written"))
        assert _annotation_lines(out) == [] and "Feed-log write FAILED" in out, out
        out, _ = _stdout_of(lambda: build._emit_ci_health(health))
        assert _annotation_lines(out) == [] and "1 source(s) returned an error" in out and "s0" not in out, out
    finally:
        if saved is None:
            os.environ.pop(flag, None)
        else:
            os.environ[flag] = saved
        if saved_deg is not None:
            os.environ["FAIL_ON_DEGRADE"] = saved_deg


def test_ci_annotation_sites_all_go_through_ci_annotate():
    import re as _re
    src = (_ROOT / "build.py").read_text(encoding="utf-8")
    raw = [ln.strip() for ln in src.splitlines() if _re.search(r"""print\(\s*f?["']::(error|warning|notice)""", ln)]
    assert raw == [], raw


def test_standalone_runner_prints_no_annotation_lines():
    def test_noisy_pass():
        print("::error title=Feed-log write FAILED::from a passing test")

    def test_noisy_fail():
        print("::warning title=Feed error::from a failing test")
        assert False, "boom"

    out, rc = _stdout_of(lambda: _run([test_noisy_pass, test_noisy_fail]))
    assert rc == 1 and _annotation_lines(out) == [], out
    assert "from a passing test" not in out                         # a passing test's output is not shown
    assert "boom" in out and "from a failing test" in out           # a failing test's output is, neutralised


# --- arXiv: RSS fallback when the API fails (2026-12-07) -----------------------------------------------------
# export.arxiv.org/api has returned 403 to every CI build since 2026-12-02 while rss.arxiv.org answers. When the API
# fails (HTTP error, 5xx, timeout), fetch_arxiv reads the RSS feed for the SAME categories (one combined feed,
# rss.arxiv.org/rss/cs.AI+cs.LG+cs.CL), keeps new submissions and cross-lists (replacements are old papers the API's
# submittedDate query would not return), builds the API's own URL form (https://arxiv.org/abs/<id>v<n>, so the item
# id is the same either way), and reports the source as "fallback", not errored. Fixture: a trimmed copy of the real
# feed of 2026-12-07 (2 new, 1 cross, 1 replace, 1 replace-cross). No network.
_ARXIV_RSS_FIXTURE = _ROOT / "tests" / "fixtures" / "arxiv_rss_cs.AI+cs.LG+cs.CL_2026-12-07.xml"
_ARXIV_CFG = {"categories": ["cs.AI", "cs.LG", "cs.CL"], "boost_terms": ["clinical", "therapy", "medical"]}


class _HTTPError(Exception):
    def __init__(self, code):
        super().__init__(f"{code} Client Error")
        self.response = types.SimpleNamespace(status_code=code)


class _Timeout(Exception):
    pass


def _arxiv_requests(api, rss, calls):
    """A stand-in `requests` module: `api` / `rss` are an int status, bytes, or an exception instance."""
    import urllib.parse

    def get(url, headers=None, timeout=None):
        calls.append(url)
        what = api if "export.arxiv.org" in url else rss if "rss.arxiv.org" in url else 404
        if isinstance(what, Exception):
            raise what
        if isinstance(what, int):
            r = types.SimpleNamespace(status_code=what, content=b"")
            def _raise(code=what):
                raise _HTTPError(code)
            r.raise_for_status = _raise
            return r
        return types.SimpleNamespace(status_code=200, content=what, raise_for_status=lambda: None)
    return types.SimpleNamespace(get=get, HTTPError=_HTTPError, utils=types.SimpleNamespace(quote=urllib.parse.quote))


class _TagStripSoup:
    """Stand-in for bs4.BeautifulSoup (stubbed in this module): enough for build.clean()."""
    def __init__(self, text, parser=None):
        import re as _re
        self._t = _re.sub(r"<[^>]+>", " ", text)

    def get_text(self, sep=" "):
        return self._t


def _fetch_arxiv_with(api, rss, cutoff=None):
    calls = []
    old_req, old_sleep, old_bs = build.requests, build.time.sleep, build.BeautifulSoup
    build.requests, build.time.sleep = _arxiv_requests(api, rss, calls), (lambda s: None)
    build.BeautifulSoup = _TagStripSoup
    try:
        cutoff = cutoff or build.datetime(2026, 12, 1, tzinfo=build.timezone.utc)
        return build.fetch_arxiv(_ARXIV_CFG, cutoff, 18), calls
    finally:
        build.requests, build.time.sleep, build.BeautifulSoup = old_req, old_sleep, old_bs


def test_arxiv_rss_url_maps_the_configured_categories():
    assert build.arxiv_rss_url(["cs.AI", "cs.LG", "cs.CL"]) == "https://rss.arxiv.org/rss/cs.AI+cs.LG+cs.CL"


def test_arxiv_falls_back_to_rss_when_the_api_fails():
    rss = _ARXIV_RSS_FIXTURE.read_bytes()
    for api, why in ((403, "HTTP 403"), (503, "HTTP 503"), (_Timeout("read timed out"), "_Timeout")):
        (items, dead, fallback), calls = _fetch_arxiv_with(api, rss)
        assert dead == [], (why, dead)                                        # not errored
        assert len(fallback) == 1 and fallback[0].startswith(f"arXiv: {why}"), fallback
        assert "RSS fallback" in fallback[0]
        assert calls[-1] == "https://rss.arxiv.org/rss/cs.AI+cs.LG+cs.CL"
        assert sum("export.arxiv.org" in c for c in calls) == 2               # the API's own quick retry ran first
        # new + cross only, in the API's URL form, so the id is the one the API path would give
        assert [i["url"] for i in items] == ["https://arxiv.org/abs/2612.06494v1",   # boosted (therapy, clinical)
                                             "https://arxiv.org/abs/2612.06323v1",
                                             "https://arxiv.org/abs/2612.06324v1"], [i["url"] for i in items]
        for i in items:                                                       # the API path's item shape
            assert set(i) == {"id", "title", "url", "source", "tier", "layer", "date", "summary"}, i
            assert i["id"] == build.uid(i["url"]) and i["source"] == "arXiv" and i["layer"] == "research"
            assert i["tier"] == "daily" and i["date"] == "2026-12-07"
            assert i["summary"] and not i["summary"].startswith("arXiv:") and "Announce Type" not in i["summary"]
        assert items[1]["title"] == "Why Personalized LLM Agents Fail at Implicit Preference Updates"


def test_arxiv_fallback_respects_cutoff_and_cap():
    rss = _ARXIV_RSS_FIXTURE.read_bytes()
    (items, dead, fallback), _ = _fetch_arxiv_with(403, rss, cutoff=build.datetime(2026, 12, 8, tzinfo=build.timezone.utc))
    assert items == [] and dead == [] and len(fallback) == 1                  # reachable, nothing in the window


def test_arxiv_errored_when_api_and_rss_both_fail():
    for rss in (503, _Timeout("connect timeout"), b"<html>not a feed"):
        (items, dead, fallback), _ = _fetch_arxiv_with(403, rss)
        assert items == [] and fallback == [], (rss, fallback)
        assert len(dead) == 1 and dead[0].startswith("arXiv: HTTP 403") and "RSS fallback failed" in dead[0], dead


def test_arxiv_api_success_never_calls_rss():
    entry = {"title": "A clinical model", "summary": "medical text", "link": "https://arxiv.org/abs/2612.00001v1",
             "published": "Thu, 03 Dec 2026 10:00:00 +0000"}
    class _E(dict):
        link = entry["link"]
    old_fp = getattr(build.feedparser, "parse", None)
    build.feedparser.parse = lambda content: types.SimpleNamespace(entries=[_E(entry)])
    try:
        (items, dead, fallback), calls = _fetch_arxiv_with(b"<feed/>", 404)
    finally:
        if old_fp is None:
            del build.feedparser.parse
        else:
            build.feedparser.parse = old_fp
    assert dead == [] and fallback == [] and calls == [c for c in calls if "export.arxiv.org" in c] and len(calls) == 1
    assert [i["url"] for i in items] == ["https://arxiv.org/abs/2612.00001v1"] and items[0]["date"] == "2026-12-03"


def test_fallback_source_status_in_health_and_history():
    import json as _j
    cfg = {"settings": {"lookback_days": 10}, "rss": []}
    fb = ["arXiv: HTTP 403 [export.arxiv.org]; served from RSS fallback [rss.arxiv.org/rss/cs.AI+cs.LG+cs.CL]"]
    health = build.diagnostics([], cfg, [], fb)
    assert health["fallback"] == ["arXiv"] and "arXiv" not in health["failed"]
    assert "arXiv" not in health["zero_steady"]          # an empty RSS day is not "silent / possible breakage"
    health_err = build.diagnostics([], cfg, ["arXiv: HTTP 403 [export.arxiv.org]; RSS fallback failed: HTTP 503"], [])
    assert health_err["failed"] == ["arXiv"] and health_err["fallback"] == []
    orig_get, orig_put = build.private_get, build.private_put
    try:
        build.private_put = lambda *a, **k: True
        build.private_get = lambda name, token=None: ("[]", "sha") if name == "history.json" else ("", None)
        items, o = _pipeline()
        row, _ = build.log_history(items, [], token="x", health=health, o=o)
    finally:
        build.private_get, build.private_put = orig_get, orig_put
    assert row["health"]["fallback"] == ["arXiv"] and row["health"]["failed"] == []
    _j.dumps(row)


# --- per-source error detail in history (2026-12-07) ---------------------------------------------------------
# The error TYPE of a failed source used to reach only the Actions log (which needs an authenticated download).
# Each failed or fallback source now carries {status, error_type, message} in the history row's health.detail,
# so a failure can be diagnosed from history.json (PRIVATE storage). The message is short (<= 120 chars) and
# scrubbed: no URLs, no query strings, no key/token values. Public outputs (build.json) carry counts only.
def test_source_error_detail_type_and_scrubbed_message():
    d = build.source_error_detail
    assert d("Fierce Healthcare: HTTP 503 [https://www.fiercehealthcare.com/rss/xml]", "errored") == (
        "Fierce Healthcare", {"status": "errored", "error_type": "HTTP 503", "message": "HTTP 503"})
    name, det = d("Digital therapeutics & DiGA (via Google News): ReadTimeout: HTTPSConnectionPool(host='news."
                  "google.com', port=443): Read timed out. (read timeout=20)", "errored")
    assert name == "Digital therapeutics & DiGA (via Google News)" and det["error_type"] == "ReadTimeout"
    assert det["message"].startswith("ReadTimeout: ") and "Read timed out" in det["message"]
    name, det = d("openFDA 510(k): ConnectionError: Max retries exceeded with url: /device/510k.json?api_key="
                  "abcd1234secretvalue&search=x (Caused by NewConnectionError) [api.fda.gov/device/510k]", "errored")
    assert name == "openFDA 510(k)" and det["error_type"] == "ConnectionError"
    for leak in ("abcd1234secretvalue", "api_key", "?", "search=x", "api.fda.gov", "/device/510k.json"):
        assert leak not in det["message"], (leak, det["message"])
    _, det = d("S: HTTPError: 401 for https://user:pw@example.org/feed?token=Zz9 access_token=Qq8 [x]", "errored")
    for leak in ("pw@", "example.org", "Zz9", "Qq8", "token="):
        assert leak not in det["message"], (leak, det["message"])
    assert d("arXiv: HTTP 403 [export.arxiv.org]; served from RSS fallback [rss.arxiv.org/rss/cs.AI+cs.LG+cs.CL]",
             "fallback") == ("arXiv", {"status": "fallback", "error_type": "HTTP 403",
                                       "message": "HTTP 403; served from RSS fallback"})
    assert d("arXiv: HTTP 403 [export.arxiv.org]; RSS fallback failed: HTTP 503", "errored")[1] == {
        "status": "errored", "error_type": "HTTP 403", "message": "HTTP 403; RSS fallback failed: HTTP 503"}
    assert d("arXiv: no entries returned [export.arxiv.org]", "errored")[1]["error_type"] == "no entries returned"
    long = d("S: ValueError: " + "x" * 500, "errored")[1]
    assert long["error_type"] == "ValueError" and len(long["message"]) <= 120


def test_source_error_detail_in_health_history_and_not_in_build_json():
    import json as _j
    import tempfile
    cfg = {"settings": {"lookback_days": 10}, "rss": [{"name": "Fierce Healthcare", "layer": "industry"}]}
    dead = ["Fierce Healthcare: HTTP 503 [https://www.fiercehealthcare.com/rss/xml?key=s3cr3t]"]
    fb = ["arXiv: HTTP 403 [export.arxiv.org]; served from RSS fallback [rss.arxiv.org/rss/cs.AI+cs.LG+cs.CL]"]
    health = build.diagnostics([], cfg, dead, fb)
    assert health["detail"] == {
        "Fierce Healthcare": {"status": "errored", "error_type": "HTTP 503", "message": "HTTP 503"},
        "arXiv": {"status": "fallback", "error_type": "HTTP 403", "message": "HTTP 403; served from RSS fallback"}}
    orig_get, orig_put = build.private_get, build.private_put
    try:
        build.private_put = lambda *a, **k: True
        build.private_get = lambda name, token=None: ("[]", "sha") if name == "history.json" else ("", None)
        items, o = _pipeline()
        row, hist = build.log_history(items, [], token="x", health=health, o=o)
    finally:
        build.private_get, build.private_put = orig_get, orig_put
    assert row["health"]["detail"] == health["detail"]
    wide = build._history_wide_csv(hist)
    assert "health.detail" in wide.splitlines()[0] and "served from RSS fallback" in wide
    assert "s3cr3t" not in _j.dumps(row) and "fiercehealthcare.com" not in _j.dumps(row)
    docs = Path(tempfile.mkdtemp())
    saved_docs = build.DOCS
    try:
        build.DOCS = docs
        build.write_manifest(items, health)
    finally:
        build.DOCS = saved_docs
    man = (docs / "build.json").read_text(encoding="utf-8")
    assert "served from RSS fallback" not in man and "HTTP 503" not in man and '"detail"' not in man
    m = _j.loads(man)
    assert m["errored_sources"] == 1 and m["fallback_sources"] == 1


# --- Public job summary: counts only; annotations carry no URL or query string (2026-12-07, decision 5) -------------
# This repo is public, so its Actions job summary and annotations are public too. history.json (private) holds the
# per-source detail since 31bdc97; the job summary now gives counts only (no source or query names, no raw failure
# lines), and every annotation message is scrubbed of URLs and query strings.
_PUB_NAMES = ["Fierce Healthcare", "Google News: AI radiology reimbursement", "arXiv", "OpenAI News", "medRxiv — HI"]
_PUB_HEALTH = {"zero_steady": ["Fierce Healthcare"], "failed": ["OpenAI News", "Google News: AI radiology reimbursement"],
               "fallback": ["arXiv"], "expected": 40, "contributing": 36, "quiet": ["medRxiv — HI"],
               "undated": 3, "undated_by_src": {"Fierce Healthcare": 2, "medRxiv — HI": 1}}
_PUB_DEAD = ["OpenAI News: HTTP 403 [https://openai.com/news/rss.xml?utm=1]",
             "Google News: AI radiology reimbursement: ReadTimeout: HTTPSConnectionPool(host='news.google.com') "
             "with url: /rss/search?q=AI+radiology&token=s3cr3t"]


def _job_summary(health, dead=()):
    import os
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".md")
    os.close(fd)
    saved = {k: os.environ.get(k) for k in ("GITHUB_STEP_SUMMARY", "FAIL_ON_DEGRADE")}
    try:
        os.environ["GITHUB_STEP_SUMMARY"] = path
        os.environ.pop("FAIL_ON_DEGRADE", None)
        out, _ = _stdout_of(lambda: build._emit_ci_health(health))
        return Path(path).read_text(encoding="utf-8"), out
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        os.unlink(path)


def test_public_job_summary_is_counts_only():
    text, _ = _job_summary(_PUB_HEALTH, _PUB_DEAD)
    assert "http" not in text.lower(), text
    assert "Failure detail" not in text and "?" not in text.replace("(possible breakage)", ""), text
    for n in _PUB_NAMES + ["news.google.com", "openai.com", "s3cr3t", "radiology"]:
        assert n not in text, (n, text)
    for want in ("**36 / 40**", "**1**", "**2**", "**3**"):         # the counts are still there
        assert want in text, (want, text)


def test_ci_annotation_messages_carry_no_urls_or_query_strings():
    import os
    flag, saved = build.ANNOTATIONS_OFF_ENV, os.environ.get(build.ANNOTATIONS_OFF_ENV)
    try:
        for state in (None, "1"):                                    # the real build, then the test path
            if state is None:
                os.environ.pop(flag, None)
            else:
                os.environ[flag] = state
            out, _ = _stdout_of(lambda: build.ci_annotate(
                "warning", "Validation", "[news] bad link https://example.org/a/b?id=7&token=s3cr3t (L02); "
                "fetch www.example.org/feed?x=1 failed; see /rss/search?q=AI+radiology"))
            assert "http" not in out and "?" not in out and "s3cr3t" not in out, out
            assert "www.example.org" not in out and "q=AI" not in out, out
            assert "[news] bad link" in out and "(L02)" in out, out          # the rest of the message survives
            _, out = _job_summary(_PUB_HEALTH, _PUB_DEAD)
            assert "http" not in out.lower() and "?" not in out, out
            assert "OpenAI News" not in out and "2 source(s) returned an error this run" in out   # counts only
            assert "1 source(s) served from a fallback endpoint this run" in out                     # (2026-12-09)
    finally:
        if saved is None:
            os.environ.pop(flag, None)
        else:
            os.environ[flag] = saved


# --- Source health: daily sources vs weekly/monthly (2026-12-08 review, stage 1) -------------------------------------
# "44/103 source feeds updated" read as failure: weekly/monthly feeds and searches are quiet by design. The page,
# build.json and validate_build report daily sources updated / expected, the weekly, monthly & news-search count
# (quiet is normal), failed and fallback, from one definition.
# 2026-12-08 decision 1: a "daily source" is a NATIVE feed or API with a daily cadence (the set the silent-feed check
# already calls steady). A Google-News search counts with weekly/monthly, whatever its configured tier.
_SH_CFG = {"settings": {"lookback_days": 10},
           "rss": [{"name": "D1", "layer": "industry", "tier": "daily"},
                   {"name": "D2", "layer": "industry", "tier": "daily"},
                   {"name": "W1", "layer": "heor", "tier": "weekly"},
                   {"name": "M1", "layer": "heor", "tier": "monthly"}],
           "gnews": [{"name": "Q1", "layer": "access", "tier": "weekly"},
                     {"name": "QD", "layer": "access", "tier": "daily"}]}
# expected = 6 configured + arXiv (daily) + FDA — AI device authorisations (weekly) = 8:
# daily D1 D2 arXiv (3); weekly, monthly & news searches W1 M1 Q1 QD FDA (5)


def _sh_items():
    mk = lambda n, s, layer: {"id": n, "source": s, "layer": layer, "title": n, "url": f"https://example.org/{n}",
                              "date": "2026-12-07"}
    return [mk("a", "D1", "industry"), mk("b", "D1", "industry"), mk("c", "W1", "heor"), mk("d", "arXiv", "research"),
            mk("e", "QD", "access")]


def _sh_health():
    dead = ["D2: HTTP 500 [example.org]"]
    fb = ["arXiv: HTTP 403 [export.arxiv.org]; served from RSS fallback [rss.arxiv.org/rss/cs.AI]"]
    out, h = _stdout_of(lambda: build.diagnostics(_sh_items(), _SH_CFG, dead, fb))
    return h


def test_source_health_counts_daily_against_daily():
    h = _sh_health()
    assert h["source_health"] == {"daily_updated": 2, "daily_expected": 3, "weekly_monthly_search": 5,
                                  "weekly_monthly_search_updated": 2, "failed": 1, "fallback": 1}, h["source_health"]
    assert h["source_tiers"]["QD"] == "news search" and h["source_tiers"]["Q1"] == "news search"
    assert h["source_tiers"]["D1"] == "daily" and h["source_tiers"]["W1"] == "weekly"
    assert h["news_searches"] == ["Q1", "QD"]
    assert h["contributing"] == 4 and h["expected"] == 8                       # old numbers kept


def test_daily_sources_are_exactly_the_silent_feed_checks_steady_set():
    """Decision 1: the headline "daily sources" are the native daily feeds/APIs the silent-feed check watches."""
    h = _sh_health()
    daily = {n for n, t in h["source_tiers"].items() if t == "daily"}
    assert daily == {"D1", "D2", "arXiv"}, daily
    out, h2 = _stdout_of(lambda: build.diagnostics([], _SH_CFG, [], []))
    assert set(h2["zero_steady"]) == daily                     # nothing produced: exactly the daily set is "silent"


def test_page_shows_daily_health_line_not_the_all_source_ratio():
    import os
    items, o = _pipeline()
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.render(items, [], ["D2: HTTP 500 [example.org]"], "08 Dec 2026 07:13 UTC", health=_sh_health(), o=o)
        page = build.read_rendered_pages()
    finally:
        build.DOCS = saved
    assert "source feeds updated" not in page, "the all-source ratio reads as failure"
    for want in (">2/3<", "daily sources had new items", "weekly, monthly &amp; news-search sources", "quiet is normal",
                 ">5<", "2 had new items", ">1<", "failed", "served from fallback",
                 "Daily sources are native feeds and APIs"):
        assert want in page, want
    assert "weekly &amp; monthly sources (quiet" not in page
    assert "</summary>Publication checks: passed" in page and " · 2 of 3 daily sources had new items · " in page
    assert "Built 08 Dec 2026" not in page


def test_build_json_carries_new_health_keys_and_keeps_old():
    import json as _j
    docs = Path(tempfile.mkdtemp())
    saved = build.DOCS
    try:
        build.DOCS = docs
        build.write_manifest(_sh_items(), _sh_health())
    finally:
        build.DOCS = saved
    m = _j.loads((docs / "build.json").read_text(encoding="utf-8"))
    assert m["daily_sources_updated"] == 2 and m["daily_sources_expected"] == 3
    assert m["weekly_monthly_search_sources"] == 5 and m["weekly_monthly_search_sources_updated"] == 2
    # G1 (2026-12-08): the pre-rename key stays as an alias with the SAME value, for a deprecation period
    assert m["weekly_monthly_sources"] == m["weekly_monthly_search_sources"] == 5
    assert m["weekly_monthly_sources_updated"] == m["weekly_monthly_search_sources_updated"] == 2
    assert m["failed_sources"] == 1 and m["fallback_sources"] == 1
    assert m["sources_contributing"] == 4 and m["sources_expected"] == 8 and m["errored_sources"] == 1


def test_validator_recomputes_source_health():
    import copy
    items = _sh_items()
    o = build.overview_stats(items)
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items),
            "check_links": False}
    good = _sh_health()
    codes = lambda h, html=None: {i.code for i in validate_build.run_validation(items, o, h, meta, build,
                                                                              rendered_html=html).issues}
    assert "B01_source_health_mismatch" not in codes(good)
    bad = copy.deepcopy(good)
    bad["source_health"]["daily_updated"] = 3
    assert "B01_source_health_mismatch" in codes(bad)
    bad = copy.deepcopy(good)
    bad["source_health"]["fallback"] = 0
    assert "B01_source_health_mismatch" in codes(bad)
    bad = copy.deepcopy(good)                                                 # a news search counted as daily
    bad["source_tiers"]["QD"] = "daily"
    bad["source_health"].update(daily_updated=3, daily_expected=4, weekly_monthly_search=4,
                                weekly_monthly_search_updated=1)
    assert "B01_source_health_mismatch" in codes(bad)
    page = ('<div class="bh-m"><div class="bh-v">3/3</div><div class="bh-l">daily sources had new items</div></div>')
    assert "B01_source_health_mismatch" in codes(good, page)                  # the page disagrees
    page = page.replace("3/3", "2/3")
    assert "B01_source_health_mismatch" not in codes(good, page)
    assert "B01_source_health_mismatch" not in codes({"contributing": 3, "expected": 5, "failed": []})  # old shape
    import json as _j
    docs = Path(tempfile.mkdtemp())
    (docs / "build.json").write_text(_j.dumps({"daily_sources_updated": 2, "daily_sources_expected": 3,
                                               "weekly_monthly_search_sources": 5,
                                               "fallback_sources": 1}), encoding="utf-8")
    meta["docs_dir"] = str(docs)
    r = validate_build.run_validation(items, o, good, meta, build)
    assert "B01_source_health_mismatch" not in {i.code for i in r.issues}, [(i.code, i.detail) for i in r.issues]
    assert not [i for i in r.issues if i.code == "V00_check_error"]
    (docs / "build.json").write_text(_j.dumps({"daily_sources_updated": 2, "daily_sources_expected": 3,
                                               "weekly_monthly_search_sources": 4}), encoding="utf-8")
    assert "B01_source_health_mismatch" in {i.code for i in validate_build.run_validation(items, o, good, meta,
                                                                                         build).issues}
    (docs / "build.json").write_text(_j.dumps({"daily_sources_updated": 2, "daily_sources_expected": 3,  # alias drifts
                                               "weekly_monthly_search_sources": 5, "weekly_monthly_sources": 4}),
                                     encoding="utf-8")
    assert "B01_source_health_mismatch" in {i.code for i in validate_build.run_validation(items, o, good, meta,
                                                                                         build).issues}


# --- Source coverage page (2026-12-08 review, stage 2; private source list 2026-12-09) ---------------------------
# docs/coverage.html is generated from the configuration at build time and shows ONLY the per-jurisdiction summary
# (depth per category + number of sources). Source names, feed names, official URLs and query strings are private;
# no per-source table and no source CSV are published.
_COV_CFG = {
    "settings": {"lookback_days": 10},
    # 2026-12-09: jurisdiction + body come from each source's own entry in the (private) configuration
    "rss": [{"name": "MHRA — GOV.UK (primary)", "layer": "regulation", "tier": "weekly",
             "url": "https://www.gov.uk/search/news-and-communications.atom?organisations%5B%5D=mhra&api_key=s3cr3t",
             "jurisdiction": {"uk-mhra": ["guidance"]}, "body": "regulator"},
            {"name": "EU CTR (EudraCT) — AI trials", "layer": "clinical", "tier": "weekly",
             "url": "https://www.clinicaltrialsregister.eu/ctr-search/rest/feed/bydates?query=artificial+intelligence",
             "jurisdiction": {"eu": []}, "body": "registry"},
            {"name": "OpenAI News", "layer": "research", "tier": "daily", "url": "https://openai.com/news/rss.xml",
             "jurisdiction": {"global": []}, "body": "AI lab blog"}],
    "scrape": [{"name": "NICE — News", "layer": "access", "tier": "monthly", "url": "https://www.nice.org.uk/news?x=1",
                "match": "ai", "jurisdiction": {"uk-nice": ["hta", "guidance"]}, "body": "HTA"}],
    "federal_register": [{"name": "FDA — AI guidance & notices", "layer": "regulation", "tier": "weekly",
                          "agency": "food-and-drug-administration", "term": "artificial intelligence",
                          "jurisdiction": {"us-fda": ["guidance"]}, "body": "regulator"}],
    "pubmed": [{"name": "NEJM AI", "layer": "clinical", "tier": "monthly", "query": '"NEJM AI"[Journal] AND secretterm',
                "jurisdiction": {"global": []}, "body": "journal"}],
    "ctgov": [{"name": "AI/ML intervention trials", "layer": "clinical", "tier": "weekly", "query": "deep learning xyz",
               "jurisdiction": {"global": []}, "body": "registry"}],
    "gnews": [{"name": "Germany — G-BA & IQWiG", "layer": "access", "tier": "weekly",
               "query": '("G-BA" OR "IQWiG") AND privatequeryterm site:example.org',
               "jurisdiction": {"de": ["hta", "payer"]}, "body": "HTA"},
              {"name": "APAC reimbursement — HIRA / PBAC / MSAC / Japan", "layer": "access", "tier": "weekly",
               "query": "HIRA OR Chuikyo hiddenterm",
               "jurisdiction": {"kr": ["payer", "hta"], "au": ["payer", "hta"], "jp": ["payer"]}, "body": "payer"},
              {"name": "A brand-new search", "layer": "access", "tier": "weekly", "query": "unmapped secret query"}],
    "arxiv": {"categories": ["cs.AI"], "jurisdiction": {"global": []}, "body": "preprint server"},
    "openfda": {"terms": ["algorithm"], "max": 5, "jurisdiction": {"us-fda": ["authorisations"]}, "body": "regulator"},
}


def test_coverage_jurisdiction_comes_from_the_source_entry_not_its_name():
    # 2026-12-09: the name -> jurisdiction patterns left the public code; each source carries `jurisdiction`
    # ({key: [categories]}, or a bare key) and `body` in the private configuration. No field: Unclassified (B02).
    assert not hasattr(build, "_COV_RULES")
    src = (_ROOT / "build.py").read_text(encoding="utf-8")
    for name in ("MHRA — device & drug safety", "Digital therapeutics & DiGA", "AI-enabled device clearances",
                 "Additional European HTA", "LATAM — HTA", "US commercial payer AI", "APAC AI device",
                 "Digital-health reimbursement programmes", "AI health funding", "Regulatory science & AI policy"):
        assert name not in src, name
    cfg = {"settings": {"lookback_days": 10},
           "rss": [{"name": "Totally renamed feed", "url": "https://x.example/f", "layer": "regulation",
                    "jurisdiction": {"uk-mhra": ["guidance", "authorisations"]}, "body": "regulator"},
                   {"name": "MHRA — GOV.UK (primary)", "url": "https://x.example/g", "layer": "regulation"},
                   {"name": "Bare key", "url": "https://x.example/h", "layer": "clinical", "jurisdiction": "eu",
                    "body": "journal"},
                   {"name": "Unknown key", "url": "https://x.example/i", "layer": "clinical",
                    "jurisdiction": {"atlantis": ["hta"]}}]}
    rows, summary = build.source_coverage(cfg)
    by = {r["source"]: r for r in rows}
    assert by["Totally renamed feed"]["jurisdiction"] == "United Kingdom — MHRA" and by["Totally renamed feed"]["body"] == "regulator"
    assert by["MHRA — GOV.UK (primary)"]["jurisdiction"] == "Unclassified"           # a name alone classifies nothing
    assert by["Bare key"]["jurisdiction"].startswith("European Union") and by["Bare key"]["_jur"] == {"eu": []}
    assert by["Unknown key"]["jurisdiction"] == "Unclassified"
    s = {r["key"]: r for r in summary}
    assert s["uk-mhra"]["authorisations"] == "official feed" and s["uk-mhra"]["sources"] == 1   # 2.73 label
_COV_PRIVATE = ("privatequeryterm", "site:example.org", "hiddenterm", "Chuikyo hiddenterm", "secretterm",
                "deep learning xyz", "unmapped secret query", "s3cr3t", "api_key", "organisations", "query=",
                "artificial+intelligence", "ctr-search", "news-and-communications", "?x=1")
_COV_OFFICIAL = {"https://www.gov.uk", "https://www.clinicaltrialsregister.eu", "https://openai.com",
                 "https://www.nice.org.uk", "https://www.federalregister.gov", "https://pubmed.ncbi.nlm.nih.gov",
                 "https://clinicaltrials.gov", "https://arxiv.org", "https://open.fda.gov"}


def _cov_write(history=None, health=None, docs=None):
    docs = docs or Path(tempfile.mkdtemp())
    saved = build.DOCS
    try:
        build.DOCS = docs
        rows, summary = build.write_coverage(_COV_CFG, health or {"failed": []}, history or [],
                                             "2026-12-08T07:13:00Z", "08 Dec 2026 07:13 UTC")
    finally:
        build.DOCS = saved
    return (docs / "coverage.html").read_text(encoding="utf-8"), docs, rows, summary


def test_coverage_rows_one_per_source_with_jurisdiction_and_depth_kept_in_memory_only():
    # 2026-12-09 (private source list): rows are computed for the per-jurisdiction counts and the B02 check only
    _, docs, rows, _ = _cov_write()
    by = {r["source"]: r for r in rows}
    assert len(rows) == 12 and set(by) >= {"arXiv", "FDA — AI device authorisations"}
    assert by["Germany — G-BA & IQWiG"]["jurisdiction"].startswith("Germany")
    assert by["Germany — G-BA & IQWiG"]["_depth"] == "news search only"
    assert by["MHRA — GOV.UK (primary)"]["body"] == "regulator" and by["MHRA — GOV.UK (primary)"]["_depth"] == "official feed"
    assert by["FDA — AI device authorisations"]["_depth"] == "database"
    assert by["A brand-new search"]["jurisdiction"] == "Unclassified"
    for gone in ("official_url", "monitored_via", "known_limits", "last_successful_retrieval", "cadence"):
        assert all(gone not in r for r in rows), gone
    assert not (docs / "data" / "source-coverage.csv").exists()
    for gone in ("COVERAGE_CSV_COLS", "_COV_LIMITS", "_COV_KIND", "_COV_API_SITES", "_cov_origin", "_cov_last_success"):
        assert not hasattr(build, gone), gone


def test_coverage_page_is_the_jurisdiction_summary_only():
    # 2026-12-09: per jurisdiction only (depth per category + number of sources); no per-source table, no source or
    # feed names, no URL but the monitor's own (relative) links, no source CSV (a stale one is removed)
    import re as _re
    import html as _h
    docs = Path(tempfile.mkdtemp())
    (docs / "data").mkdir()
    (docs / "data" / "source-coverage.csv").write_text("source\nOld\n", encoding="utf-8")
    page, docs, rows, summary = _cov_write(docs=docs)
    assert not (docs / "data" / "source-coverage.csv").exists()
    for _, label in build.COV_JURISDICTIONS:
        assert f'<th scope="row">{_h.escape(label)}</th>' in page, label
    assert page.count('<th scope="row">') == len(build.COV_JURISDICTIONS)
    assert "<th>Sources</th>" in page and '<td class="na">n/a</td>' in page and "<b>n/a</b>" in page
    for r in rows:
        assert r["source"] not in page, r["source"]
    for bad in _COV_PRIVATE:
        assert bad not in page, bad
    # no outside address but the project's own repository (footer, 2026-12-21)
    own = "https://github.com/asarmah123/ai-health-evidence-monitor"
    site_tags = _re.sub(r'<meta [^>]*content="' + _re.escape(build.LIVE_SITE) + r'(?:coverage\.html|preview-v2\.png)">', "", page)
    assert _re.findall(r"https?://[^\s\"'<>]+", site_tags) == [own, own + "/blob/main/LICENSE", own + "/blob/main/LICENSE-DATA"]
    assert 'href="index.html"' in page
    for gone in ("source-coverage.csv", "Every source", "Official site", "Monitored via", "Known limits",
                 "Last successful retrieval", "news search (query private)"):
        assert gone not in page, gone
    # limits: generic; the private extraction rules (AI threshold, FDA-list gating, matching rules) are not described
    assert "official payer rule documents, AI-relevant sections only; proposals are not decisions" in page
    low = page.lower()
    for detail in ("machine learning", "neural network", "cade", "algorithm", "ai-enabled device list",
                   "device-name terms", "device name", "matched on their title", "matched on their text", "fda ai list"):
        assert detail not in low, detail


def test_coverage_jurisdiction_summary_labels_depth_honestly():
    _, _, _, summary = _cov_write()
    s = {r["key"]: r for r in summary}
    assert s["us-fda"]["authorisations"] == "database" and s["us-fda"]["guidance"] == "database"
    assert s["us-fda"]["payer"] == "n/a" and s["us-fda"]["hta"] == "n/a"       # decision 3: FDA makes no such decision
    assert s["uk-mhra"]["guidance"] == "official feed" and s["uk-mhra"]["authorisations"] == "not monitored"
    assert s["uk-nice"]["hta"] == "official feed"
    assert s["de"]["hta"] == "news search only" and s["de"]["authorisations"] == "not monitored"
    assert s["jp"]["payer"] == "news search only" and s["jp"]["hta"] == "not monitored"
    assert s["fr"]["sources"] == 0 and all(s["fr"][c] == "not monitored" for c, _ in build.COV_CATS)
    assert "InEK" in s["de"]["not_monitored"]
    # US sub-rows count once; global is not a jurisdiction: uk (mhra + nice), us (fda), eu, de, kr, au, jp = 7
    assert build.coverage_jurisdiction_count(summary) == 7, [r["key"] for r in summary if r["sources"]]


def test_coverage_table_says_n_a_where_a_body_makes_no_such_decision_and_not_monitored_for_real_gaps():
    """Decision 3 (2026-12-08): a cell that does not apply (CMS does not authorise devices; FDA makes no HTA or payer
    decisions; MHRA no HTA or coverage decisions) reads "n/a"; "not monitored" stays for real gaps only."""
    page, _, _, summary = _cov_write()
    s = {r["key"]: r for r in summary}
    assert s["us-cms"]["authorisations"] == "n/a"
    assert (s["uk-mhra"]["hta"], s["uk-mhra"]["payer"]) == ("n/a", "n/a")
    assert s["uk-mhra"]["authorisations"] == "not monitored"                  # PARD is a real gap, not n/a
    assert s["uk-nice"]["authorisations"] == "n/a"
    assert s["global"]["payer"] == "n/a"
    assert all(s["fr"][c] == "not monitored" for c, _ in build.COV_CATS)     # every category applies to France
    assert all(s["jp"][c] != "n/a" for c, _ in build.COV_CATS)
    for key, cat in build.COV_NOT_APPLICABLE:                                 # only known keys and categories
        assert key in dict(build.COV_JURISDICTIONS) and cat in dict(build.COV_CATS), (key, cat)
    assert '<td class="na">n/a</td>' in page and "<b>n/a</b>" in page
    cfg = dict(_COV_CFG, gnews=_COV_CFG["gnews"] + [{"name": "CMS coverage determinations (NCD/LCD) — AI",
                                                     "layer": "access", "tier": "weekly", "query": "q",
                                                     "jurisdiction": {"us-cms": ["payer"]}, "body": "payer"}])
    docs = Path(tempfile.mkdtemp())
    saved = build.DOCS
    try:
        build.DOCS = docs
        _, summ = build.write_coverage(cfg, {"failed": []}, [], "2026-12-08T07:13:00Z", "x")
    finally:
        build.DOCS = saved
    cms = {r["key"]: r for r in summ}["us-cms"]
    assert cms["payer"] == "news search only" and cms["authorisations"] == "n/a"   # a covered cell is never n/a


def test_validator_warns_when_a_source_is_unclassified_in_the_coverage_table():
    """Decision 5 (2026-12-08): a source without a jurisdiction field in the configuration shows as
    "Unclassified"; validate_build WARNs (never an error) so the field gets added."""
    items = _clean_items()
    o = build.overview_stats(items)
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items),
            "check_links": False}
    health = {"contributing": 3, "expected": 5, "failed": []}
    issues = lambda m: [i for i in validate_build.run_validation(items, o, health, m, build).issues
                        if i.code == "B02_source_unclassified"]
    _, _, rows, _ = _cov_write()                            # _COV_CFG has one unmapped search: "A brand-new search"
    got = issues(dict(meta, coverage_rows=rows))
    assert len(got) == 1 and got[0].level == "WARN", [(i.level, i.detail) for i in got]
    assert "1 source" in got[0].detail and "A brand-new search" in got[0].detail
    clean = [r for r in rows if r["jurisdiction"] != "Unclassified"]
    assert issues(dict(meta, coverage_rows=clean)) == []
    assert issues(meta) == []                                # no rows (no source CSV is published): nothing to check
    assert not [i for i in validate_build.run_validation(items, o, health, meta, build).issues
                if i.code == "V00_check_error"]


def test_validator_checks_every_jurisdiction_appears_on_the_coverage_page():
    # 2026-12-09: B03 (ERROR) — the published coverage page must carry a row for every jurisdiction
    items = _clean_items()
    o = build.overview_stats(items)
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items),
            "check_links": False}
    health = {"contributing": 3, "expected": 5, "failed": []}
    b03 = lambda m: [i for i in validate_build.run_validation(items, o, health, m, build).issues
                     if i.code == "B03_coverage_jurisdiction_missing"]
    page, docs, _, _ = _cov_write()
    assert b03(dict(meta, docs_dir=str(docs))) == []
    (docs / "coverage.html").write_text(page.replace('<th scope="row">Netherlands</th>', "<th>gone</th>"),
                                        encoding="utf-8")
    got = b03(dict(meta, docs_dir=str(docs)))
    assert len(got) == 1 and got[0].level == "ERROR" and "Netherlands" in got[0].detail, got
    assert b03(dict(meta, docs_dir=str(Path(tempfile.mkdtemp())))) == []      # no page written: nothing to check


def test_workflow_publishes_the_coverage_page_and_no_source_csv():
    wf = (_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
    add = [ln for ln in wf.splitlines() if ln.strip().startswith("git add docs/")]
    assert add and "docs/coverage.html" in add[0] and "docs/data/" in add[0], add
    assert "source-coverage" not in wf
    gi = (_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "docs/data/source-coverage.csv" in gi                     # can never be published again by `git add docs/data/`
    assert not (_ROOT / "docs" / "data" / "source-coverage.csv").exists()


def test_publisher_name_comes_from_the_configuration_group_or_label_never_the_feed_label():
    # 2026-12-09: published items name the publisher (e.g. "PubMed", "GOV.UK", "MHRA", "CMS"), never the internal
    # feed label. Order: the item's own outlet (news search) > the entry's `publisher` field > the group default >
    # the label's leading name.
    saved = dict(build._PUBLISHER_BY_SOURCE)
    try:
        build.set_publishers({"rss": [{"name": "Feed label one (internal)", "publisher": "GOV.UK"},
                                      {"name": "MHRA — GOV.UK (primary)"}],
                              "pubmed": [{"name": "Some journal query — internal words"}],
                              "ctgov": [{"name": "Trials query label"}],
                              "gnews": [{"name": "Region — internal search label"}]})
        pn = lambda **kw: build.publisher_name(dict({"title": "t", "url": "https://x"}, **kw))
        assert pn(source="Feed label one (internal)") == "GOV.UK"
        assert pn(source="MHRA — GOV.UK (primary)") == "MHRA"
        assert pn(source="Some journal query — internal words") == "PubMed"
        assert pn(source="Trials query label") == "ClinicalTrials.gov"
        assert pn(source="Region — internal search label", publisher="Reuters") == "Reuters"
        assert pn(source="Region — internal search label") == "Google News"
        assert pn(source="medRxiv — Oncology") == "medRxiv"               # not configured: the label's leading name
        assert pn(source="CMS — payer rules (test)") == "CMS"
        assert pn(source="NEJM AI") == "NEJM AI"
    finally:
        build._PUBLISHER_BY_SOURCE.clear()
        build._PUBLISHER_BY_SOURCE.update(saved)


def test_published_pages_feeds_and_exports_carry_no_internal_feed_labels_or_private_fields():
    # 2026-12-09: the page, its embedded items, the RSS feeds and the CSV / JSON exports show the publisher only;
    # the export's `feed` column is retired (kept, always empty, so column positions do not move); the page's
    # embedded items carry only the fields the page script uses (an extension's own fields never ship).
    import html, json
    items, o = _pipeline()
    labels = {"g1": "Internal device search — label A", "g2": "Internal payer query — label B"}
    for i in items:
        if i["id"] in labels:
            i["source"] = labels[i["id"]]
            i["x_private_note"] = "private basis text"
    saved, saved_pub = build.DOCS, dict(build._PUBLISHER_BY_SOURCE)
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.set_publishers({"rss": [{"name": labels["g1"], "publisher": "FDA"}],
                              "gnews": [{"name": labels["g2"]}]})
        build.render(items, [], [], "08 Dec 2026 07:13 UTC", health={"contributing": 1, "expected": 1, "failed": []},
                     o=o)
        build.write_export(items)
        build.write_rss(items)
        build.write_topic_feeds(items)
        out = {p.name: p.read_text(encoding="utf-8-sig") for p in build.DOCS.rglob("*") if p.is_file()
               and p.suffix in (".html", ".xml", ".json", ".csv")}
        for name, text in out.items():
            for lab in labels.values():
                assert lab not in text and html.escape(lab) not in text, (name, lab)
            assert "private basis text" not in text and "x_private_note" not in text, name
        assert "const ITEMS=" not in out["index.html"]                    # only the Evidence page embeds items
        page = out["evidence.html"]
        st = page.index("const ITEMS=") + len("const ITEMS=")
        client, _ = json.JSONDecoder().raw_decode(page[st:])
        assert set().union(*client) <= set(build.CLIENT_FIELDS), set().union(*client) - set(build.CLIENT_FIELDS)
        assert {c["source"] for c in client if c["id"] in labels} <= {"FDA", "Google News"} | {
            i.get("publisher") for i in items if i["id"] in labels}
        exp = json.loads(out["feed-latest.json"])
        assert "feed" in exp["fields"] and all(r["feed"] == "" for r in exp["items"])
        assert {r["source"] for r in exp["items"] if r["id"] == "g1"} == {"FDA"}
    finally:
        build.DOCS = saved
        build._PUBLISHER_BY_SOURCE.clear()
        build._PUBLISHER_BY_SOURCE.update(saved_pub)


def test_build_status_names_no_source_counts_only():
    # 2026-12-09: the site footer / build status and the public Actions log give failed, fallback and silent
    # sources as COUNTS only; per-source detail stays in the private build history.
    items, o = _pipeline()
    dead = ["Secret Feed Alpha: HTTP 500 [https://secret.example/q?x=private]",
            "Secret Feed Beta: ConnectionError: boom [https://secret.example/b]"]
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.render(items, [], dead, "08 Dec 2026 07:13 UTC",
                     health={"contributing": 1, "expected": 3, "failed": ["Secret Feed Alpha", "Secret Feed Beta"],
                             "fallback": ["Secret Feed Gamma"]}, o=o)
        page = build.read_rendered_pages()
    finally:
        build.DOCS = saved
    for secret in ("Secret Feed", "secret.example"):
        assert secret not in page, secret
    assert "2 sources failed retrieval" in page and "1 served from fallback" in page
    # the Actions log: annotations, the diagnostics block and the end-of-build line
    cfg = {"settings": {"lookback_days": 10},
           "rss": [{"name": "Secret Feed Alpha", "tier": "daily", "layer": "research", "url": "https://secret.example/a"},
                   {"name": "Secret Feed Delta", "tier": "daily", "layer": "research", "url": "https://secret.example/d"},
                   {"name": "Secret Feed Eps", "tier": "weekly", "layer": "heor", "url": "https://secret.example/e"}]}
    its = [dict(items[0], source="Secret Feed Eps", layer="clinical", date=""),
           dict(items[1], id="zz", source="Secret Feed Unlisted")]
    buf = io.StringIO()
    with redirect_stdout(buf):
        h = build.diagnostics(its, cfg, dead[:1], fallback=["Secret Feed Gamma: fallback used"])
        build._emit_ci_health(h)
    log = buf.getvalue()
    assert "Secret Feed" not in log and "secret.example" not in log, log
    assert "Feed error" in log and "1 source(s) returned an error" in log, log
    src = (_ROOT / "build.py").read_text(encoding="utf-8")
    assert "feed(s) failed: {'; '.join(dead)}" not in src and "feed returned no entries\", file" not in src


def test_public_docs_describe_payer_document_handling_generically():
    # 2026-12-09: public docs describe official payer rule documents generically (final decisions vs proposals; news
    # reports link to the official item) without naming the rule families, the APIs or the fields used.
    import re as _re
    docs = ["TAXONOMY.md", "README.md", "SOURCES.md", "EVALUATION.md", "ROADMAP.md", "CONTRIBUTING.md",
            "docs/ARCHITECTURE.md"]
    specific = ("IPPS", "OPPS", "PFS", "Medicare Coverage Database", "NCD", "Federal Register API", "native_ref",
                "rule section")
    for name in docs:
        text = (_ROOT / name).read_text(encoding="utf-8")
        found = [w for w in specific if _re.search(r"\b" + _re.escape(w) + r"\b", text)]
        assert not found, (name, found)
    tax = (_ROOT / "TAXONOMY.md").read_text(encoding="utf-8").lower()
    assert "official payer rule documents" in tax and "proposals" in tax
    assert "news report" in tax and "links to the official item" in tax
    code = (_ROOT / "build.py").read_text(encoding="utf-8")
    assert not [w for w in ("IPPS", "OPPS", "Medicare Coverage Database", "NCD") if _re.search(r"\b" + w + r"\b", code)]


def test_methodology_links_the_coverage_page():
    items, o = _pipeline()
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.render(items, [], [], "08 Dec 2026 07:13 UTC", health={"contributing": 1, "expected": 1, "failed": []}, o=o)
        page = build.read_rendered_pages()
    finally:
        build.DOCS = saved
    assert 'href="coverage.html"' in page
    assert "full list and exact queries are maintained privately" not in page
    # 2026-12-09: the source list is private; representative bodies are shown
    low = page.lower()
    assert "representative examples are shown; the full source list and query strings are kept private" in low
    assert "source list</a> is published" not in low and "lists every source" not in low
    assert "full source list is on" not in low
    for body in ("FDA (openFDA)", "EMA", "NICE", "CMS", "ClinicalTrials.gov"):        # the representative short list
        assert body in page, body


def test_feeds_yaml_is_read_as_utf8_on_every_path():
    """Decision 6 (2026-12-08): a local build without a token read feeds.yaml with the platform default encoding
    (cp1252 on Windows), turning "—" into mojibake so the coverage name rules missed. Every path reads UTF-8."""
    import re as _re
    root = Path(tempfile.mkdtemp())
    (root / "feeds.yaml").write_bytes("settings: {lookback_days: 10}\nrss:\n  - {name: \"MHRA — GOV.UK (primary)\", "
                                      "layer: regulation, tier: weekly, url: \"https://www.gov.uk/x\"}\n"
                                      .encode("utf-8"))
    real_read_text = Path.read_text

    def cp1252_default(self, encoding=None, errors=None):       # what Windows does when no encoding is given
        return real_read_text(self, encoding=encoding or "cp1252", errors=errors)
    saved = (build.ROOT, build.private_get, Path.read_text, build.yaml)
    env = os.environ.pop(build.PRIVATE_EXT_ENV, None)          # a made-up configuration: nothing to compare it with
    try:                                       # yaml may be a stub here: hand back the decoded text to inspect
        build.ROOT, build.private_get = root, (lambda path, token=None: (None, None))
        build.yaml = types.SimpleNamespace(safe_load=lambda text: text)
        Path.read_text = cp1252_default
        text = build.load_feeds_config(None)
    finally:
        build.ROOT, build.private_get, Path.read_text, build.yaml = saved
        if env is not None:
            os.environ[build.PRIVATE_EXT_ENV] = env
    assert '"MHRA — GOV.UK (primary)"' in text, text
    for name in ("build.py", "sample_for_review.py", "run_precision.py", "validate_build.py", "promote_reviews.py"):
        src = (_ROOT / name).read_text(encoding="utf-8")
        for ln in src.splitlines():                              # any line that reads feeds.yaml names UTF-8
            if ("feeds" in ln and ("read_text(" in ln or "open(" in ln) and not ln.lstrip().startswith("#")):
                assert 'encoding="utf-8"' in ln, (name, ln.strip())


# --- Wording: N jurisdictions with depth caveat, not "25+ markets"; limits of title-based monitoring (stage 3) -----
def _render_page(**kw):
    items, o = _pipeline()
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.render(items, [], [], "08 Dec 2026 07:13 UTC", health={"contributing": 1, "expected": 1, "failed": []},
                     o=o, **kw)
        return build.read_rendered_pages()
    finally:
        build.DOCS = saved


def test_site_claims_n_jurisdictions_with_depth_caveat_not_25_markets():
    import re as _re
    page = _render_page(n_jurisdictions=18)
    assert "25+" not in page and "25 markets" not in page
    for prop in ('name="description"', 'property="og:description"'):
        m = _re.search(r'<meta ' + prop + r' content="([^"]*)"', page)
        assert m and m.group(1) == build.W5_SHORT, prop        # meta / og: the canonical short description (W5)
    assert "regulators, HTA and payer bodies across 18 jurisdictions or groups; depth varies by jurisdiction" in page
    assert page.count('href="coverage.html"') >= 3
    assert "maintained separately" not in page


def test_readme_and_sources_point_to_coverage_not_25_markets():
    for name in ("README.md", "SOURCES.md"):
        text = (_ROOT / name).read_text(encoding="utf-8")
        assert "25+" not in text, name
        assert "coverage.html" in text, name
        assert "full source and query set is maintained privately" not in text, name
        assert "complete set of sources, exact queries" not in text and "complete set of sources, the exact" not in text, name
        # 2026-12-09: the source list is private
        assert "representative examples are shown; the full source list and query strings are kept private" in text.lower(), name
        assert "every source" not in text.lower() and "source list); only" not in text, name
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    assert "depth varies by jurisdiction" in readme


def test_readme_states_no_fixed_jurisdiction_count_and_points_to_coverage():
    """Decision 4 (2026-12-08): the site computes N each build; a fixed number in the README drifts."""
    import re as _re
    for name in ("README.md", "SOURCES.md"):
        text = (_ROOT / name).read_text(encoding="utf-8")
        bad = _re.findall(r"[^.\n]*\b\d+\+?\s+(?:jurisdictions|markets|countries)\b", text)
        assert not bad, (name, bad)
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    for ln in readme.splitlines():
        if "jurisdictions" in ln:
            assert "coverage" in ln, ln                                  # every jurisdiction claim links coverage


def test_trust_and_limitations_name_what_can_be_missed_and_signal_not_proof():
    page = _render_page(n_jurisdictions=18)
    trust = page.split('id="limitations"', 1)[1].split("</details>", 1)[0]
    for want in ("titles and metadata", "don’t mention AI", "other terminology", "local languages",
                 "databases, payer bulletins or procurement notices"):
        assert want in trust, want
    assert ("a code, an HTA recommendation, an authorisation or a trial registration is a signal, not proof of "
            "reimbursement, implementation, superiority or efficacy").lower() in trust.lower()


# --- Materiality facet (2026-12-08 review, stage 4; taxonomy 2.63) --------------------------------------------------
# A deterministic label for how material an item is, derived ONLY from fields the build already sets (stage,
# evidence_type, decision_type): news_commentary | new_evidence | formal_regulatory_decision |
# formal_hta_recommendation | coverage_or_payment_change | adoption_procurement | other.
def test_taxonomy_bumped_to_2_65():
    # 2.64: coverage/payment and adoption need a non-news source; 2.65: NHS England typed as a payer/commissioner;
    # 2.66: native CMS rule items (G4)
    assert build.TAXONOMY_VERSION in ("2.65", "2.66", "2.67", "2.68", "2.69", "2.70", "2.71", "2.72", "2.73", "2.74", "2.75",
                                      "2.76", "2.77", "2.78", "2.79", "2.80", "2.81", "2.82", "2.83", "2.84", "2.85", "2.86", "2.87")


def test_nhs_england_is_a_payer_commissioner_and_dhsc_stays_government_policy():
    """G2 (2026-12-08): NHS England's own channel is a payer / commissioner body, so its own items can be formal
    coverage or adoption under the materiality rules. DHSC is government policy and never formal. A Google-News
    item is still typed by its publisher only."""
    nhse = {"source": "NHS England — GOV.UK (primary)", "url": "https://www.gov.uk/government/news/x", "layer": "access"}
    dhsc = {"source": "DHSC — GOV.UK (primary)", "url": "https://www.gov.uk/government/news/y", "layer": "regulation"}
    gn = {"source": "NHS England", "url": "https://news.google.com/rss/articles/CBMz", "gnews": True, "layer": "access"}
    assert build.source_type(nhse) == "HTA / payer"
    assert build.source_type(dhsc) == "Other"
    assert build.source_type(gn) == "Other"
    m = build.materiality_from
    assert m("access", build.source_type(nhse), "Market access", "Procurement") == "adoption_procurement"
    assert m("access", build.source_type(nhse), "Payment / coverage", "Coverage") == "coverage_or_payment_change"
    assert m("regulation", build.source_type(dhsc), "Regulatory guidance", "") == "news_commentary"   # never formal
    assert m("access", build.source_type(dhsc), "Market access", "Procurement") == "news_commentary"
    assert dict(build._body_role_counts([dict(nhse, title="NHS England AI procurement", summary="")]))["payer"] \
        == [("NHS England", 1)]


def test_materiality_rules():
    m = build.materiality_from
    cases = [
        (("industry", "Industry press", "Industry news", ""), "news_commentary"),
        (("clinical", "Journal / evidence", "Commentary", ""), "news_commentary"),
        (("access", "HTA / payer", "HTA perspective", "HTA recommendation"), "news_commentary"),  # opinion stays opinion
        (("industry", "Industry press", "Funding round", ""), "news_commentary"),
        (("clinical", "Journal / evidence", "RCT", ""), "new_evidence"),
        (("research", "Preprint / research", "Preprint", ""), "new_evidence"),
        (("heor", "Journal / evidence", "Economic evaluation", ""), "new_evidence"),
        (("clinical", "Trial registry", "Trial registry", ""), "new_evidence"),
        (("heor", "Journal / evidence", "HTA report", ""), "new_evidence"),          # a paper ABOUT HTA
        (("heor", "HTA / payer", "HTA report", ""), "formal_hta_recommendation"),     # the HTA body's own report
        (("regulation", "Regulator", "Regulatory authorisation", ""), "formal_regulatory_decision"),
        (("regulation", "Other", "Regulatory guidance", ""), "news_commentary"),   # a workshop/webinar/op-ed via news
        (("regulation", "Industry press", "Regulatory authorisation", ""), "news_commentary"),  # press report
        (("regulation", "Regulator", "Regulatory guidance", ""), "formal_regulatory_decision"),
        (("regulation", "Regulator", "Rule / legislation", ""), "formal_regulatory_decision"),
        (("access", "HTA / payer", "Market access", "HTA recommendation"), "formal_hta_recommendation"),
        (("access", "Other", "Market access", "HTA recommendation"), "other"),          # reported, not read at source
        # 2.64 (decision 2): coverage/payment and adoption need a non-news source, as "formal" does; commentary
        # about payment or deployment (trade press, a news search, a podcast) is news_commentary
        (("access", "Industry press", "Coverage or payment (unspecified)", "Unknown"), "news_commentary"),
        (("access", "Industry press", "Industry news", "Coverage"), "news_commentary"),
        (("access", "Other", "Payment policy", "Payment / coding"), "news_commentary"),     # CMS via news search
        (("access", "HTA / payer", "Market access", "Payment / coding"), "coverage_or_payment_change"),
        (("access", "HTA / payer", "Coverage determination", "Coverage"), "coverage_or_payment_change"),
        (("access", "Regulator", "Coding", "Payment / coding"), "coverage_or_payment_change"),
        (("access", "HTA / payer", "Payment policy", ""), "coverage_or_payment_change"),            # 2.76
        (("regulation", "Industry press", "Reported authorisation (unconfirmed)", ""), "news_commentary"),
        (("regulation", "Regulator", "Professional-body guidance", ""), "other"),
        (("regulation", "Industry press", "Professional-body guidance", ""), "news_commentary"),
        (("access", "Industry press", "Industry news", "Procurement"), "news_commentary"),
        (("access", "Other", "Market access", "Funding programme"), "news_commentary"),
        (("industry", "Industry press", "Deployment", ""), "news_commentary"),
        (("industry", "Other", "Deployment", ""), "news_commentary"),
        (("access", "HTA / payer", "Market access", "Procurement"), "adoption_procurement"),
        (("access", "Regulator", "Market access", "Funding programme"), "adoption_procurement"),
        (("regulation", "Regulator", "Consultation / policy", ""), "proposed_decision"),     # 2.67
        (("regulation", "Industry press", "Consultation / policy", ""), "news_commentary"),   # 2.68
        (("regulation", "Other", "AI governance", ""), "other"),
        (("access", "Other", "Market access", "Unknown"), "other"),
        (("(excluded)", "Journal / evidence", "Commentary", ""), ""),
    ]
    for args, want in cases:
        assert m(*args) == want, (args, m(*args), want)
    assert set(build.MATERIALITY_VALUES) == {"news_commentary", "new_evidence", "formal_regulatory_decision",
                                             "formal_hta_recommendation", "coverage_or_payment_change",
                                             "adoption_procurement", "proposed_decision", "other"}


def test_materiality_on_items_filter_and_export_last_column():
    import json as _j, csv as _c, io as _io
    items, o = _pipeline()
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.render(items, [], [], "08 Dec 2026 07:13 UTC", health={"contributing": 1, "expected": 1, "failed": []}, o=o)
        build.write_export(items)
        page = build.read_rendered_pages()
        js = _j.loads((build.DOCS / "data" / "feed-latest.json").read_text(encoding="utf-8"))
        rows = list(_c.reader(_io.StringIO((build.DOCS / "data" / "feed-latest.csv").read_text(encoding="utf-8-sig"))))
    finally:
        build.DOCS = saved
    for i in items:
        assert i["materiality"] == build.materiality_from(i["layer"], i["stype"], i["etype"], i["decision_type"]), i["title"]
        assert i["materiality"] in build.MATERIALITY_VALUES
    assert 'id="fmateriality"' in page and "i.materiality" in page
    _f = js["fields"]
    assert _f[-16] == "materiality" and rows[0][-16] == "materiality"   # G4: source_ref appended after
    assert _f[-15] == "source_ref" and "native_ref" not in _f and rows[0][-15] == "source_ref"
    assert _f[-14] == rows[0][-14] == "cluster_id"
    assert _f[-13:-11] == ["build_id", "generated_at"] and rows[0][-13:-11] == ["build_id", "generated_at"]
    assert _f[-8:-6] == ["parent_doc", "parent_doc_id"] and rows[0][-8:-6] == ["parent_doc", "parent_doc_id"]   # 2.76
    assert _f[-11:-8] == ["cluster_lead", "source_role", "link_status"] == rows[0][-11:-8]
    assert _f[-2:] == ["record_status", "relevance_basis"] == rows[0][-2:]                                                       # 2.78
    assert "Export column renamed to source_ref." in (_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert [r["materiality"] for r in js["items"]] == [r[-16] for r in rows[1:] if r]
    assert {r["materiality"] for r in js["items"]} <= set(build.MATERIALITY_VALUES)


def test_materiality_gold_only_where_derivable_and_graded_sparse():
    import json as _j
    sys.path.insert(0, str(_ROOT))
    import run_precision
    assert "materiality" in run_precision.FACETS and "materiality" in run_precision.SPARSE
    for name in ("classification_gold.json", "classification_gold_rolling.json"):
        gold = _j.loads((_ROOT / name).read_text(encoding="utf-8"))["items"]
        graded = 0
        for g in gold:
            # 2.76: off the deciding body's own channel an access item has no decision type by rule, so its
            # materiality follows from the other fields
            derivable = (g["expect_stage"] != "(excluded)"
                         and (g["expect_stage"] != "access" or g.get("expect_decision_type")
                              or g["expect_source_type"] not in ("Regulator", "HTA / payer")
                              or g["expect_evidence_type"] in build.PAYMENT_ETYPES))
            if not derivable:
                assert not g.get("expect_materiality"), (name, g["title"])
                continue
            graded += 1
            # 2.75: an HTA body's news is news / commentary whatever its other fields
            want = ("news_commentary" if g.get("expect_heor_subtype") == "HTA-body news" else build.materiality_from(
                g["expect_stage"], g["expect_source_type"], g["expect_evidence_type"],
                g.get("expect_decision_type", "")))
            assert g.get("expect_materiality") == want, (name, g["title"])
        # 2.80: an excluded row has no materiality; nearly every in-scope row is graded
        in_scope = sum(g["expect_stage"] != "(excluded)" for g in gold)
        assert graded >= in_scope - 5, (name, graded, in_scope)
        got = {g["title"]: build.classify_for_eval({"title": g["title"], "source": g["source"], "url": g["url"],
                                                    "declared_layer": g["declared_layer"], "gnews": g.get("gnews")})
               for g in gold if g.get("expect_materiality")}
        assert all("materiality" in v for v in got.values())


def test_validator_flags_unknown_materiality():
    items = _clean_items()
    o = build.overview_stats(items)
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items), "check_links": False}
    items[0]["materiality"] = "very_material"
    r = validate_build.run_validation(items, o, {"contributing": 3, "expected": 5, "failed": []}, meta, build)
    assert "F05_materiality_vocab" in {i.code for i in r.issues}


# --- Freshness: staggered schedule slots + "Updated … (n h ago)" and a >36 h stale notice (stage 5) ----------------
def test_daily_workflow_staggered_slots_keep_the_idempotency_gate():
    import re as _re
    wf = (_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
    crons = _re.findall(r'cron:\s*"([^"]+)"', wf)
    assert crons == ["13 7 * * *", "23 11 * * *", "41 15 * * *", "7 19 * * *"], crons
    assert 'if [ "$built" = "$today" ]; then' in wf and "decide false" in wf          # every slot no-ops once built
    assert "group: build-feed" in wf and "cancel-in-progress: false" in wf


def test_page_shows_updated_time_and_no_static_stale_notice():
    # 2026-12-14: the stale notice is never in the page source; the script creates it only for a stale build, so a
    # text-only reader of a fresh page sees no warning
    page = _render_page(built_iso="2026-12-08T07:13:00Z")
    assert 'id="fresh" data-built="2026-12-08T07:13:00Z" data-shown="08 Dec 2026 07:13 UTC"' in page
    assert "Updated 08 Dec 2026 07:13 UTC" in page and 'id="fresh-ago"' in page
    assert 'id="stale"' not in page and "older than 36 hours" not in page.lower()
    assert build.FRESHNESS_FN in page and "a.textContent=agoText(f)" in page


def _freshness_js(cases):
    import json as _j, shutil, subprocess
    node = shutil.which("node")
    if not node:
        return None
    script = (build.FRESHNESS_FN + "\nconst C=" + _j.dumps(cases) + ";console.log(JSON.stringify(C.map(c=>{"
              "const f=freshness(c[0],Date.parse(c[1]));return f&&Object.assign(f,{notice:staleNotice(f),ago:agoText(f)});})));")
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return _j.loads(out.stdout)


def test_freshness_notice_logic():
    b = "2026-12-08T07:13:00Z"
    cases = [(b, "2026-12-08T07:40:00Z"), (b, "2026-12-08T12:13:00Z"), (b, "2026-12-09T19:12:00Z"),
             (b, "2026-12-09T19:13:00Z"), (b, "2026-12-09T19:14:00Z"), (b, "2026-12-11T07:13:00Z"),
             (b, "2026-12-08T06:00:00Z"), ("not a date", "2026-12-08T07:13:00Z")]
    got = _freshness_js(cases)
    if got is None:                       # no node on this machine: the JS itself cannot be run here
        print("node not found: freshness JS not executed")
        return
    assert got[0] == {"hours": 0, "stale": False, "label": "less than 1 h ago", "notice": None, "day": False,
                      "ago": "(less than 1 h ago)"}, got[0]
    assert got[1] == {"hours": 5, "stale": False, "label": "5 h ago", "notice": None, "day": False, "ago": "(5 h ago)"}, got[1]
    assert got[2]["hours"] == 35 and got[2]["stale"] is False and got[2]["notice"] is None
    assert got[3]["hours"] == 36 and got[3]["stale"] is False and got[3]["notice"] is None   # exactly 36 h
    assert got[4]["hours"] == 36 and got[4]["stale"] is True
    # a stale build: the script produces the notice (it is the only place the wording is assembled)
    assert got[4]["notice"] == {"head": "This page is older than 36 hours",
                                "rest": ". The daily build may be delayed or failing, "
                                        "so recent items may be missing."}, got[4]
    assert got[5]["hours"] == 72 and got[5]["stale"] is True and got[5]["label"] == "72 h ago"
    assert got[5]["notice"]["head"] == "This page is older than 36 hours"
    assert got[5]["ago"] == "(72 h ago) (over a day old)"
    # 2026-12-20: over a day old only when the build is more than 26 h old
    edge = _freshness_js([(b, "2026-12-09T09:13:00Z"), (b, "2026-12-09T09:13:01Z")])
    assert [e["ago"] for e in edge] == ["(26 h ago)", "(26 h ago) (over a day old)"], edge
    assert got[6] == {"hours": 0, "stale": False, "label": "less than 1 h ago", "notice": None, "day": False,
                      "ago": "(less than 1 h ago)"}, got[6]                                           # skew
    assert got[7] is None


# --- G4 (2026-12-08): native payer sources — since 2026-12-09 a PRIVATE extension; its tests live with it --------

# configuration entries of the private groups (test names; the real source list is private)
_CMS_RULES_SRC = {"name": "CMS — payer rules (test)", "tier": "weekly", "layer": "access",
                  "jurisdiction": {"us-cms": ["payer"]}, "body": "payer"}
_CMS_MCD_SRC = {"name": "CMS — coverage database (test)", "tier": "weekly", "layer": "access",
                "jurisdiction": {"us-cms": ["payer"]}, "body": "payer"}


def _stub_ext_dir(fetch_body="return list(ITEMS), [], {'secret': 'not printed'}", api=1, link=True):
    """A stub private extension (contract v1) in a temp folder: extractors/__init__.py returning plain items."""
    root = Path(tempfile.mkdtemp())
    (root / "extractors").mkdir()
    src = (f"API_VERSION = {api}\n"
           "SOURCE_GROUPS = ('cms_payment_rules', 'cms_coverage_database')\n"
           "ITEMS = [\n"
           "  {'id': 's1', 'title': 'Payer X 2027 final rule: payment for Scan AI', 'url': 'https://payer.example/r1#a',\n"
           "   'date': '2026-11-06', 'source': 'CMS — payer rules (test)', 'tier': 'weekly', 'layer': 'access',\n"
           "   'summary': 'Final: payment $10.00', 'native_payer': True, 'decision_status': 'decision',\n"
           "   'doc_id': 'R1', 'doc_label': 'Payer X 2027 final rule', 'doc_group_noun': 'payment decisions'},\n"
           "  {'id': 's2', 'title': 'Payer X 2027 proposed rule: payment for Echo AI', 'url': 'https://payer.example/r2#b',\n"
           "   'date': '2026-07-07', 'source': 'CMS — payer rules (test)', 'tier': 'weekly', 'layer': 'access',\n"
           "   'summary': 'Proposed: payment $9.00', 'native_payer': True, 'decision_status': 'proposal',\n"
           "   'doc_id': 'R2', 'doc_label': 'Payer X 2027 proposed rule', 'doc_group_noun': 'payment proposals'}]\n"
           "CALLS = []\n"
           "def fetch(cfg, ctx):\n"
           "    CALLS.append(sorted(ctx))\n"
           f"    {fetch_body}\n")
    if link:
        src += ("def link_news(items, is_news=None):\n"
                "    for i in items:\n"
                "        if is_news(i): i['native_ref'] = 's1'\n"
                "    return items\n")
    (root / "extractors" / "__init__.py").write_text(src, encoding="utf-8")
    return root


def test_private_extension_hook_loads_a_stub_and_receives_plain_items():
    # 2026-12-09 (Part B): payer-document extraction is a private extension; the public engine only loads it
    saved = os.environ.pop(build.PRIVATE_EXT_ENV, None)
    try:
        assert build.load_private_extensions() == (None, "not configured")
        assert build.load_private_extensions(str(Path(tempfile.mkdtemp())))[1] == "not found"
        ext, status = build.load_private_extensions(str(_stub_ext_dir()))
        assert ext is not None and status == "loaded (contract v1)"
        cfg = {"cms_payment_rules": [_CMS_RULES_SRC], "cms_coverage_database": [_CMS_MCD_SRC], "rss": []}
        out = io.StringIO()
        with redirect_stdout(out):
            items, dead, note = build.run_private_extensions(ext, cfg, 10, token=None)
        assert [i["id"] for i in items] == ["s1", "s2"] and dead == [] and note == "private extensions: 2 items"
        assert "not printed" not in out.getvalue() and "secret" not in note
        assert ext.CALLS == [["data_dir", "lookback_days", "private_get", "private_put", "token", "ua"]]
        assert build.drop_private_groups(cfg, ext) is cfg
        # proposal vs decision comes from decision_status, never from wording
        cls = {i["id"]: build.classify_evidence(dict(i, stype="HTA / payer"))[0] for i in items}
        assert cls == {"s1": "Coverage or payment (unspecified)", "s2": "Consultation / policy"}   # 2.76 split
        # news-to-native linking goes through the extension's link_news; without it nothing is linked
        news = {"id": "n1", "title": "Payer X pays for Scan AI", "url": "https://news.google.com/rss/articles/n1",
                "source": "Some news search", "gnews": True, "layer": "access", "date": "2026-11-07", "summary": ""}
        assert build.link_native_items(items + [dict(news)], ext=ext)[-1]["native_ref"] == "s1"
        assert "native_ref" not in build.link_native_items(items + [dict(news)], ext=None)[-1]
        # grouping reads doc_id / doc_label / doc_group_noun
        assert build.doc_group_title(items[:1] * 3) == "Payer X 2027 final rule: payment decisions for 3 AI technologies"
        # incompatible or broken extensions are not used, and never stop the build
        assert build.load_private_extensions(str(_stub_ext_dir(api=2))) == (None, "incompatible")
        assert build.load_private_extensions(str(_stub_ext_dir(fetch_body="return (")))[1].startswith("failed to load")
        boom, _ = build.load_private_extensions(str(_stub_ext_dir(fetch_body="raise RuntimeError('x')")))
        saved_ann = build.ci_annotate
        build.ci_annotate = lambda *a, **k: None
        try:
            assert build.run_private_extensions(boom, cfg, 10)[0] == []
        finally:
            build.ci_annotate = saved_ann
    finally:
        if saved is not None:
            os.environ[build.PRIVATE_EXT_ENV] = saved


def test_without_the_private_extension_its_groups_are_skipped_with_a_neutral_notice():
    cfg = {"cms_payment_rules": [_CMS_RULES_SRC], "cms_coverage_database": [_CMS_MCD_SRC],
           "rss": [{"name": "MHRA — GOV.UK (primary)", "url": "https://www.gov.uk/x", "layer": "regulation"}],
           "settings": {"lookback_days": 10}}
    items, dead, note = build.run_private_extensions(None, cfg, 10)
    assert items == [] and dead == []
    assert note == "private extensions not available: 2 configured source(s) skipped"
    for word in ("CMS", "Medicare", "Federal Register", "NTAP", "FDA"):
        assert word not in note
    left = build.drop_private_groups(cfg, None)
    assert set(left) == {"rss", "settings"} and cfg["cms_payment_rules"]          # the caller's cfg is untouched


def test_public_repo_carries_no_payer_extraction_rules():
    # the payer-document parsing, the AI threshold and the device-list gating live behind the optional private
    # extension; the public engine keeps the hook, generic item fields and configuration group names only
    import re as _re
    import subprocess
    tracked = subprocess.run(["git", "ls-files"], cwd=_ROOT, capture_output=True, text=True).stdout.split()
    assert {f for f in tracked if "/" not in f and f.endswith(".py")} == {
        "audit_register.py", "build.py", "link_check.py", "promote_reviews.py", "reports.py",
        "run_precision.py", "sample_for_review.py", "validate_build.py", "verify_deploy.py"}
    assert not [f for f in tracked if f.startswith("tests/fixtures/") and _re.search(r"_final_synthetic|fda_ai_devices", f)]
    # the full rule-term check lives in the private repository's tests (listing the terms here would publish them)
    for name in ("build.py", "validate_build.py", "run_precision.py", "sample_for_review.py", "promote_reviews.py",
                 "audit_register.py", "link_check.py", "reports.py"):
        text = (_ROOT / name).read_text(encoding="utf-8")
        assert not _re.search(r"(?m)^\s*(?:import|from)\s+(?:extractors|cms_\w+)\b", text), name


def test_workflow_checks_out_private_extensions_outside_docs_for_the_build_step_only():
    import re as _re
    wf = (_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
    m = _re.search(r"- name: Check out private extensions\n(.*?)\n\n", wf, _re.S)
    assert m, "no private-extensions checkout step"
    step = m.group(1)
    assert "uses: actions/checkout@" in step
    assert "repository: ${{ secrets.PRIVATE_REPO }}" in step and "token: ${{ secrets.COVERAGE_TOKEN }}" in step
    path = _re.search(r"path: (\S+)", step).group(1)
    assert not path.startswith("docs") and path.startswith(".")
    assert "persist-credentials: false" in step
    # only the extension folder: cone mode would also check out every file at the private repository's root
    assert _re.search(r"sparse-checkout: \|\n\s+extractors/\n", step) and "sparse-checkout-cone-mode: false" in step
    build_step = wf.split("- name: Build the feed", 1)[1].split("- name:", 1)[0]
    assert f"PRIVATE_EXTENSIONS_DIR: ${{{{ github.workspace }}}}/{path}" in build_step
    assert wf.count("PRIVATE_EXTENSIONS_DIR") == 1                              # the build step only
    add = [ln for ln in wf.splitlines() if ln.strip().startswith("git add ")]
    assert add and all(path not in ln and "extractors" not in ln for ln in add)
    assert path in (_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    tests_step = wf.split("- name: Golden regression tests", 1)[1].split("- name:", 1)[0]
    assert "PRIVATE" not in tests_step                                          # public tests run without it


def test_private_source_groups_in_the_coverage_table_as_databases():
    cfg = dict(_COV_CFG, cms_payment_rules=[_CMS_RULES_SRC], cms_coverage_database=[_CMS_MCD_SRC])
    docs = Path(tempfile.mkdtemp())
    saved = build.DOCS
    try:
        build.DOCS = docs
        rows, summary = build.write_coverage(cfg, {"failed": []}, [], "2026-12-08T07:13:00Z", "x")
        page = (docs / "coverage.html").read_text(encoding="utf-8")
    finally:
        build.DOCS = saved
    by = {r["source"]: r for r in rows}
    for name in (_CMS_RULES_SRC["name"], _CMS_MCD_SRC["name"]):
        assert by[name]["jurisdiction"].startswith("United States — CMS") and by[name]["body"] == "payer"
        assert by[name]["_depth"] == "database" and name not in page
    assert {r["key"]: r for r in summary}["us-cms"]["payer"] == "database"
    out, h = _stdout_of(lambda: build.diagnostics([], cfg, [], []))
    assert _CMS_RULES_SRC["name"] in h["source_tiers"] and _CMS_MCD_SRC["name"] in h["source_tiers"]


def test_e04_keeps_a_federal_register_section_anchor_but_not_other_fragments():
    fr = "https://www.federalregister.gov/documents/2026/11/06/2026-00002/medicare-program-opps"
    assert validate_build._canon_url(fr + "#h-43") != validate_build._canon_url(fr + "#h-44")   # distinct sections
    assert validate_build._canon_url(fr + "#h-43") == validate_build._canon_url(fr + "/#h-43")
    assert validate_build._canon_url("https://example.org/a#top") == "https://example.org/a"      # others: dropped
    assert validate_build._canon_url("https://example.org/a#h-3") == "https://example.org/a"      # FR only


class _FdaHTTPError(Exception):
    def __init__(self, response):
        super().__init__(f"HTTP {response.status_code}")
        self.response = response


class _FdaResp:
    def __init__(self, payload, status=200):
        self._p, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise _FdaHTTPError(self)

    def json(self):
        return self._p


def test_openfda_adds_de_novo_decisions_as_regulator_items_with_the_same_name_terms():
    # J1 (2026-12-09): De Novo decisions (DEN numbers, served by openFDA's 510(k) endpoint) are queried with the same
    # device-name terms; a DEN record is never labelled 510(k)
    calls = []
    k510 = {"results": [
        {"k_number": "K261111", "device_name": "LungFind Deep Learning CT", "applicant": "LungCo",
         "decision_date": "2026-11-20"},
        {"k_number": "DEN260001", "device_name": "SepsisWatch Machine Learning Monitor", "applicant": "WatchCo",
         "decision_date": "2026-11-18"}]}
    den = {"results": [{"k_number": "DEN260001", "device_name": "SepsisWatch Machine Learning Monitor",
                        "applicant": "WatchCo", "decision_date": "2026-11-18"}]}

    def get(url, params=None, **kw):
        calls.append((url, params["search"]))
        if url.endswith("/device/pma.json"):
            return _FdaResp({"error": {"code": "NOT_FOUND"}}, 404)
        return _FdaResp(den if "k_number:DEN*" in params["search"] else k510)
    import types as _types
    saved = build.requests, build.clean
    build.requests = _types.SimpleNamespace(get=get, HTTPError=_FdaHTTPError)
    build.clean = lambda t, limit=320: (t or "")[:limit]           # bs4 is stubbed in the offline test run
    try:
        items, dead = build.fetch_openfda({"terms": ["machine learning", "deep learning"], "max": 15}, 30)
    finally:
        build.requests, build.clean = saved
    assert dead == [] and [u.rsplit("/", 1)[1] for u, _ in calls] == ["510k.json", "pma.json", "510k.json"]
    assert all('device_name:"machine learning"' in q for u, q in calls if "510k" in u)     # the same name terms
    assert "k_number:DEN*" in calls[2][1] and "k_number:DEN*" not in calls[0][1]
    by = {i["title"]: i for i in items}
    assert set(by) == {"FDA 510(k) cleared: LungFind Deep Learning CT",
                       "FDA De Novo granted: SepsisWatch Machine Learning Monitor"}, sorted(by)
    dn = by["FDA De Novo granted: SepsisWatch Machine Learning Monitor"]
    assert dn["url"] == "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpmn/denovo.cfm?id=DEN260001"
    assert dn["date"] == "2026-11-18" and dn["source"] == "FDA — AI device authorisations" and dn["layer"] == "regulation"
    got = build.classify_for_eval(dict(dn, declared_layer="regulation"))
    assert got["source_type"] == "Regulator" and got["evidence_type"] == "Regulatory authorisation", got
    assert got["materiality"] == "formal_regulatory_decision", got
    assert not hasattr(build, "_COV_LIMITS")                       # per-source limits are no longer published
    assert "openFDA query covers 510(k) and PMA" not in build.COV_NOT_MONITORED["us-fda"]


def test_feed_date_written_as_month_day_year_time_is_read_from_the_feed():
    # J2 (2026-12-09, A14): Fierce Healthcare's RSS prints <pubDate>Dec 8, 2026 3:40pm</pubDate>, which is neither
    # RFC 822 nor ISO 8601: the date IS in the source, so it is read as printed (calendar date unchanged); a string
    # that is not a date still gives None (never inferred)
    w = lambda raw: build.when_from({"published": raw})
    assert w("Dec 8, 2026 3:40pm").strftime("%Y-%m-%d %H:%M") == "2026-12-08 15:40"
    assert w("Dec 18, 2026 11:05am").strftime("%Y-%m-%d %H:%M") == "2026-12-18 11:05"
    assert w("December 8, 2026").strftime("%Y-%m-%d") == "2026-12-08"
    assert w("Sep 30, 2026 12:00 PM").strftime("%Y-%m-%d") == "2026-09-30"
    assert w("Tue, 08 Dec 2026 15:40:00 GMT").strftime("%Y-%m-%d") == "2026-12-08"       # RFC 822 unchanged
    assert w("2026-12-08T15:40:00Z").strftime("%Y-%m-%d") == "2026-12-08"                 # ISO unchanged
    assert w("sometime last week") is None and w("") is None and build.when_from({}) is None


def test_workflows_send_mail_to_a_secret_never_a_hard_coded_address():
    # J4 (2026-12-09, privacy): the report recipient comes from the REPORT_EMAIL_TO repository secret; the public repo
    # carries no personal address (the bot's noreply commit identity is not a recipient)
    import re as _re
    wf = _ROOT / ".github" / "workflows"
    for name in ("daily.yml", "weekly-review.yml"):
        text = (wf / name).read_text(encoding="utf-8")
        tos = _re.findall(r"^\s*to:\s*(.+)$", text, _re.M)
        assert tos == ["${{ secrets.REPORT_EMAIL_TO }}"], (name, tos)
    for p in sorted(wf.glob("*.yml")):
        found = [a for a in _re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", p.read_text(encoding="utf-8"))
                 if not a.endswith("@users.noreply.github.com")]
        assert found == [], (p.name, found)


_K_DOC = "https://www.federalregister.gov/documents/2026/11/06/2026-22739/medicare-program-opps"


def _k_items(today, fda=True):
    """K1 fixture: four AI items from ONE Federal Register rule, four FDA authorisations (one source), and two
    single items from other sources. Dates are relative to `today` so the fixture never ages."""
    import datetime as _dt
    d = lambda n: (today - _dt.timedelta(days=n)).isoformat()
    cms = [{"id": f"k-c{n}", "source": "CMS — Federal Register payment rules", "layer": "access", "tier": "weekly",
            "url": f"{_K_DOC}#h-{340 + n}", "title": f"CMS CY2027 OPPS final rule: payment for Tech{n} AI System",
            "summary": f"Final: New Technology APC 150{n}, payment $250.50", "date": d(1),
            "doc_id": "2026-22739", "doc_label": "CMS CY2027 OPPS final rule", "doc_group_noun": "payment decisions",
            "decision_status": "decision", "native_payer": True, "technology": f"Tech{n} AI System"} for n in range(4)]
    dev = [{"id": f"k-f{n}", "source": "FDA — AI device authorisations", "layer": "regulation", "tier": "daily",
            "url": f"https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpmn/pmn.cfm?ID=K26{n:04d}",
            "title": f"FDA 510(k) cleared: Device{n} AI triage software", "summary": "", "date": d(1)} for n in range(4)]
    one = [{"id": "k-n1", "source": "NICE — news", "layer": "access", "tier": "weekly",
            "url": "https://www.nice.org.uk/news/k-n1", "title": "NICE recommends AI software for fracture detection",
            "summary": "early value assessment; reimbursement", "date": d(2)},
           {"id": "k-p1", "source": "PubMed — AI health economics", "layer": "heor", "tier": "weekly",
            "url": "https://pubmed.ncbi.nlm.nih.gov/k-p1/", "title": "Cost-effectiveness of AI screening",
            "summary": "health technology assessment", "date": d(3)}]
    return cms + (dev if fda else []) + one


def test_top_updates_one_entry_per_source_document_and_at_most_two_per_source():
    # K1 (2026-12-09): Top updates holds at most ONE entry per source document (the AI items of one Federal
    # Register rule become one entry, "<rule>: payment decisions for N AI technologies", linking to the group),
    # and at most 2 of the top 5 come from the same source
    import datetime as _dt
    from collections import Counter as _C
    today = _dt.datetime.now(_dt.timezone.utc).date()
    items = _k_items(today)
    ents = build.select_top_updates(items, today=today)
    assert len(ents) == 5, ents
    assert max(_C(e["source"] for e in ents).values()) <= 2, [e["source"] for e in ents]
    grp = [e for e in ents if e["group"]]
    assert len(grp) == 1 and grp[0]["title"] == "CMS CY2027 OPPS final rule: payment decisions for 4 AI technologies"
    assert grp[0]["url"] == _K_DOC and grp[0]["term"] == "CMS CY2027 OPPS final rule:"
    assert sorted(m["id"] for m in grp[0]["items"]) == ["k-c0", "k-c1", "k-c2", "k-c3"]
    member_ids = [m["id"] for e in ents for m in e["items"]]
    assert len(member_ids) == len(set(member_ids))                     # no item in two entries
    assert sum(1 for e in ents for m in e["items"] if m.get("doc_id") == "2026-22739") == 4
    assert [e["source"] for e in ents].count("FDA — AI device authorisations") == 2
    # wording for a proposed IPPS rule (NTAP items) and a document with a single AI item (no group)
    ntap = [dict(i, doc_label="CMS FY2027 IPPS proposed rule", doc_group_noun="NTAP proposals",
                 title=i["title"].replace("CY2027 OPPS final rule: payment for", "FY2027 IPPS proposed rule: NTAP proposal for"))
            for i in items[:2]]
    mixed = [dict(items[0], doc_group_noun="NTAP decisions", doc_group_noun_mixed="payment decisions"), items[1]]
    assert build.doc_group_title(mixed) == "CMS CY2027 OPPS final rule: payment decisions for 2 AI technologies"
    assert build.doc_group_title(ntap) == "CMS FY2027 IPPS proposed rule: NTAP proposals for 2 AI technologies"
    # 2026-12-19: an extension may name what is counted; the title is then "<rule>: N <counted noun>"
    counted = [dict(i, doc_group_counted="payment provisions") for i in items[:4]]
    assert build.doc_group_title(counted) == "CMS CY2027 OPPS final rule: 4 payment provisions"
    assert build.doc_group_title([ntap[0], counted[0]]).endswith(": 2 payment provisions")      # any member names it
    solo = build.select_top_updates([items[0]] + items[-2:], today=today)
    assert [e["group"] for e in solo] == [False, False, False] and solo[0]["title"] == items[0]["title"]
    # rendered: one grouped row that opens the group in Evidence (data-term) and links to the rule itself
    o = build.overview_stats(items)
    home, _ = build.overview_html(items, None, o, [], "")
    # "Latest developments": the top updates without the featured documents (those sit under Featured)
    top = home.split('id="b-latest"', 1)[1]
    feat = home.split('id="b-featured"', 1)[1].split('id="b-latest"', 1)[0]
    _feat_docs = {build.doc_key(x["item"]) for x in build.shown_slots(o)}
    _n_top = len(build.latest_updates(items, build.BRIEFING_LATEST_N, skip=_feat_docs))
    assert _n_top
    assert top.count('<article class="fc">') == 0 and top.count('<article class="lr">') == _n_top
    assert feat.count('<article class="fc">') == len(_feat_docs)
    top = feat + top
    assert "payment decisions for 4 AI technologies" in top and "Tech0 AI System" not in top
    assert 'class="tbgroup" data-term="CMS CY2027 OPPS final rule:"' in top and f'href="{_K_DOC}"' in top
    assert 'href="evidence.html?q=CMS%20CY2027%20OPPS%20final%20rule%3A" class="tbgroup"' in top   # opens the group
    assert "p.get('q')" in _render_page()                                # the Evidence page reads ?q=
    # featured story: a member of a multi-item document is shown as the group, never as one of its items
    items2 = _k_items(today, fda=False) + [_feat_item("k-cli", 1, layer="clinical", source="ClinicalTrials.gov",
                                                      url="https://clinicaltrials.gov/study/NCT1", title="AI sepsis trial",
                                                      _text="An AI sepsis alert.")]
    o2 = build.overview_stats(items2)
    why, hi = build.select_featured(o2)
    assert hi.get("doc_id") == "2026-22739", hi
    home2, _ = build.overview_html(items2, None, o2, [], "")
    ts = home2.split('<article class="fc">', 1)[1].split('</article>', 1)[0]
    assert "payment decisions for 4 AI technologies" in ts and f'href="{_K_DOC}"' in ts and "Tech" not in ts


def test_front_page_penalises_items_published_more_than_14_days_ago_only_on_the_front_page():
    # K2 (2026-12-09): an item published more than 14 days before the build loses RECENCY_PENALTY points in the
    # front-page ranking (Top updates); its Evidence score (rank_score, exported `score`) is unchanged
    import datetime as _dt
    today = _dt.datetime.now(_dt.timezone.utc).date()
    d = lambda n: (today - _dt.timedelta(days=n)).isoformat()
    fda = {"id": "k2-f", "source": "FDA — AI device authorisations", "layer": "regulation", "tier": "daily",
           "url": "https://www.accessdata.fda.gov/x?ID=K1", "title": "FDA 510(k) cleared: OldScan AI", "summary": ""}
    for age, pen in ((0, 0), (14, 0), (15, build.RECENCY_PENALTY), (40, build.RECENCY_PENALTY)):
        it = dict(fda, date=d(age))
        s, why = build.rank_score(it)
        f, fwhy = build.front_score(it, today)
        assert f == s - pen, (age, s, f)
        assert any("more than 14 days ago" in w for w in fwhy) == bool(pen)
        assert not any("more than 14 days ago" in w for w in why)            # Evidence "Why ranked" unchanged
    undated = dict(fda, date="")
    assert build.front_score(undated, today)[0] == build.rank_score(undated)[0]   # no date → never inferred
    assert build.RECENCY_PENALTY >= 3
    # an old authorisation no longer outranks a fresh coverage decision on the front page
    old = dict(fda, date=d(30))
    new = {"id": "k2-n", "source": "NICE — news", "layer": "access", "tier": "weekly", "date": d(1),
           "url": "https://www.nice.org.uk/news/k2", "title": "NICE recommends AI software for fracture detection",
           "summary": "early value assessment; reimbursement"}
    assert build.rank_score(old)[0] > build.rank_score(new)[0]
    assert [e["lead"]["id"] for e in build.select_top_updates([old, new], today=today)] == ["k2-n", "k2-f"]
    # Evidence order and exports keep the plain score
    assert [i["id"] for i in sorted([old, new], key=lambda i: -build.rank_score(i)[0])] == ["k2-f", "k2-n"]
    # the rule is stated under "How ranking works" (Sources), and the Top-updates link goes there
    page = _render_page()
    sec = page.split('id="ranking"', 1)[1].split('id="validation"', 1)[0]
    assert '<h2 class="acc-h">Ranking</h2>' in page.split('id="ranking"', 1)[1][:80]
    assert "<summary>Full ranking rules</summary>" in sec and build.RANKING_SUMMARY in _html_unescape(sec)
    assert f"more than 14 days ago: −{build.RECENCY_PENALTY}" in sec and "front page only" in sec
    assert "one entry per source document" in sec and "at most 2" in sec
    assert "Evidence" in sec and "unchanged" in sec
    items = _k_items(today)
    home, _ = build.overview_html(items, None, build.overview_stats(items), [], "")
    assert '<a href="methods.html#ranking">How ranking works</a></p>' in home.split('class="browse"', 1)[1]


def test_rss_feeds_apply_the_front_page_rules():
    # 2026-12-10: feed.xml and the topic feeds rank like Top updates: one entry per source document (grouped entry,
    # linking to the document), at most 2 of the first 5 from one source, and the >14-day front-page penalty.
    import datetime as _dt
    import re as _re
    from collections import Counter as _C
    today = _dt.datetime.now(_dt.timezone.utc).date()
    d = lambda n: (today - _dt.timedelta(days=n)).isoformat()
    items = _k_items(today)
    old = {"id": "k-old", "source": "FDA — AI device authorisations", "layer": "regulation", "tier": "daily",
           "url": "https://www.accessdata.fda.gov/x?ID=KOLD", "title": "FDA 510(k) cleared: OldScan AI", "summary": "",
           "date": d(30)}
    new = {"id": "k-new", "source": "NICE — news", "layer": "access", "tier": "weekly", "date": d(1),
           "url": "https://www.nice.org.uk/news/k-new", "title": "NICE recommends AI software for stroke triage",
           "summary": "early value assessment; reimbursement"}
    items += [old, new]
    for i in items:
        i.setdefault("topics", []).append("ntap-activity" if i.get("doc_id") else "fda-ai-authorisations")
        i["topics"].append("regulatory-activity")
    assert build.rank_score(old)[0] > build.rank_score(new)[0]
    ents = build.rss_entries(items, today=today)
    assert len(ents) == len(items) - 3                                  # 4 rule items -> 1 entry
    first5 = ents[:5]
    assert max(_C(e["source"] for e in first5).values()) <= 2, [e["source"] for e in first5]
    assert [e["lead"]["id"] for e in ents].index("k-new") < [e["lead"]["id"] for e in ents].index("k-old")
    ids = [m["id"] for e in ents for m in e["items"]]
    assert sorted(ids) == sorted(i["id"] for i in items)                # nothing dropped, nothing twice
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.write_rss(items)
        build.write_topic_feeds(items)
        for name in ("feed.xml", "feed-regulatory-activity.xml"):
            xml = (build.DOCS / name).read_text(encoding="utf-8")
            titles = _re.findall(r"<item><title>(.*?)</title>", xml)
            assert titles.count("CMS CY2027 OPPS final rule: payment decisions for 4 AI technologies") == 1, name
            assert not [t for t in titles if "Tech0 AI System" in t], name
            assert f"<link>{_K_DOC}</link>" in xml, name
            assert titles.index("NICE recommends AI software for stroke triage") < titles.index(
                "FDA 510(k) cleared: OldScan AI"), name
    finally:
        build.DOCS = saved


def test_positioning_is_research_framed_without_commercial_wording():
    # 2026-12-10: header, meta / og descriptions, RSS channel description and "Who it's for" use the research framing
    import re as _re
    lead = "A public, rule-based monitor of AI in healthcare"
    who = ("Designed for clinical AI researchers, healthcare practitioners, developers and professionals in HTA, HEOR, "
           "regulatory science and market access")
    page = _render_page()
    # 2026-12-16: the masthead carries the wordmark only; the lead sentence is the Briefing's "About this briefing"
    assert build.ABOUT_LEAD.startswith(lead)
    assert "AI in Health" in page.split('<header class="mh">', 1)[1].split("</header>", 1)[0]
    for prop in ('name="description"', 'property="og:description"'):
        m = _re.search(r"<meta " + prop + r' content="([^"]*)"', page)
        assert m and m.group(1).startswith(lead), (prop, m and m.group(1))
    assert who.lower() in build.ABOUT_LEAD.lower() and f'<p class="lead">{_html_escape(build.ABOUT_LEAD)}</p>' in page
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.write_rss([])
        xml = (build.DOCS / "feed.xml").read_text(encoding="utf-8")
    finally:
        build.DOCS = saved
    assert f"<description>{build.W5_SHORT}</description>" in xml and build.W5_SHORT.startswith(lead)
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    for text, name in ((page, "page"), (xml, "feed.xml"), (readme, "README.md")):
        low = text.lower()
        for w in ("market intelligence", "investment teams", "daily intelligence", "investors"):
            assert w not in low, (name, w)
    assert lead in readme


def _render_full_page():
    """The page with its home and Analysis panels (overview_html), as the build renders it."""
    items, o = _pipeline()
    home, analysis = build.overview_html(items, None, o, [], "")
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.render(items, [], [], "08 Dec 2026 07:13 UTC", overview=home, analysis_extra=analysis,
                     health={"contributing": 1, "expected": 1, "failed": []}, o=o)
        return build.read_rendered_pages()
    finally:
        build.DOCS = saved


def test_canonical_wording_is_used_everywhere_and_old_framing_is_gone():
    # site, README, SOURCES, TAXONOMY and RSS share one wording (W1-W5, stored once in build.py)
    import html as _h
    import re as _re
    w = {"W3": build.W3_JOURNEY,
         "W3n": build.W3_NOTE, "W4": build.W4_COVERAGE, "roles": build.ROLES_NOTE,
         "performance": build.PERFORMANCE_NOTE, "heor-placement": build.HEOR_PLACEMENT_NOTE,
         "regulatory": build.LAYER_NAV["regulation"][1], "heor": build.LAYER_NAV["heor"][1]}
    assert len(build.W5_SHORT) <= 300
    page = _render_full_page()
    for k, v in w.items():
        assert _h.escape(v, quote=False) in page or v in page, k
    assert page.count(build.W3_JOURNEY) == 1                          # 2026-12-16: once, as the Analysis intro
    assert page.count(build.ROLES_NOTE) >= 2                          # About and Methodology
    assert build.LAYER_NAV["regulation"][1].startswith("Regulatory, safety and governance developments — what "
                                                       "requirements, expectations and authorisations apply")
    assert "Guidance and consultations are not authorisations" in build.LAYER_NAV["regulation"][1]
    assert build.LAYER_NAV["heor"][1].startswith("How is the clinical, economic and broader healthcare value of AI "
                                                 "technologies assessed, and how can this evidence inform adoption")
    assert build.ABOUT_LEAD == build.W1_WHAT                                 # 2.79: About's lead is W1
    for perf in ("About the accuracy figure", "Decision identification (materiality).", "recall measurement is exploratory"):
        assert perf in page, perf
    assert not hasattr(build, "W2_TITLE") and not hasattr(build, "coverage_context")   # the tiles are gone
    for name, _hint, ks in build.DIMENSIONS:                           # Browse by stage uses the same dimensions
        assert (name, list(ks)) in build.LAYER_GROUPS
    assert [g for g, _k in build.LAYER_GROUPS] == [n for n, _h, _k in build.DIMENSIONS]
    assert build.WHY_TEXT["Regulatory actions"] == build.WHY_MATTERS["Regulatory actions"]   # featured + digest
    assert build.WHY_MATTERS["Regulatory actions"] == ("Developments from a major regulator or HTA body can shape "
                                                       "whether, and how, an AI product reaches patients.")
    assert "<summary>HTA bodies</summary>" in page and "<summary>Payers</summary>" in page
    assert "source, terminology and evidence signals" in page
    assert "older than 36 hours" not in page.lower()
    assert build.ACCESS_MECHANISMS in build.LAYER_NAV["access"][1]   # market access category definition
    for prop in ('name="description"', 'property="og:description"'):
        m = _re.search(r"<meta " + prop + r' content="([^"]*)"', page)
        assert m and _h.unescape(m.group(1)) == build.W5_SHORT, prop
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.write_rss([])
        build.write_topic_feeds([])
        rss = "".join(p.read_text(encoding="utf-8") for p in build.DOCS.glob("*.xml"))
    finally:
        build.DOCS = saved
    assert rss.count(f"{build.W5_SHORT}</description>") == 1 + len(build.TOPICS)
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    assert build.W1_WHAT in readme
    assert readme.startswith("# AI in Health — Clinical, Regulatory & Market Access Evidence Monitor\n")
    assert "<title>AI in Health · Evidence Monitor</title>" in page
    assert "- **Analysis** — decision-related activity, formal decisions, trends and baseline comparisons." in readme
    docs = {"site": page, "rss": rss, "README.md": readme}
    for name in ("SOURCES.md", "TAXONOMY.md", "EVALUATION.md"):
        docs[name] = (_ROOT / name).read_text(encoding="utf-8")
    assert build.W3_JOURNEY in docs["TAXONOMY.md"] and build.PERFORMANCE_NOTE in docs["EVALUATION.md"]
    assert "source, terminology and evidence signals" in docs["TAXONOMY.md"]
    # old wording, checked on what a reader sees: the page's visible text (markup, styles and scripts removed,
    # so class names and identifiers do not count) and the full text of the feeds and documents
    visible = _re.sub(r"<[^>]+>", " ", _re.sub(r"(?s)<script.*?</script>|<style.*?</style>", " ", page))
    for name, text in dict(docs, site=visible).items():
        low = _h.unescape(text).lower()
        for phrase in ("lifecycle", "journey", "commercial gate", "commercial-pathway", "payment decision",
                       "a move by a major regulator", "hta & payer bodies", "lifecycle signals",
                       "clinical & market access evidence monitor", "older than 36 hours"):
            assert phrase not in low, (name, phrase)
    for name, text in docs.items():
        low = _h.unescape(text).lower()
        for phrase in ("can it be sold", "will it be paid", "two gates", "commercial gates", "two adoption questions",
                       "commercial pathway", "rather than payment", "bought directly", "instead of reimbursement",
                       "alternative to reimbursement", "gates reimbursement", "gate reimbursement",
                       "lifecycle an ai technology moves through", "assessed and paid for",
                       "safely deployed and authorised", "payment decisions"):
            assert phrase not in low, (name, phrase)


def test_home_snapshot_line_shows_the_relevance_mix_from_the_facet():
    items, o = _pipeline()
    rels = ["Direct clinical", "Direct clinical", "Healthcare operations", "Biomedical research"]
    for n, i in enumerate(items):
        i["relevance"] = rels[n % len(rels)]
    mix = build.relevance_mix(items)
    want = []
    from collections import Counter as _C
    c = _C(i["relevance"] for i in items)
    for full, short in build.RELEVANCE_SHORT.items():
        if c.get(full):
            want.append(f"{c[full]} {short}")
    assert mix == " · ".join(want) and mix.startswith(f"{c['Direct clinical']} direct clinical")
    assert 'class="activestrip"' not in _render_full_page()


def test_methodology_states_fresh_sample_accuracy_from_the_precision_data():
    # 2026-12-10: one Methodology line + link, from the same data as precision_report.md (run_precision's
    # human-reviewed fresh samples: pooled accuracy, Wilson 95% range, latest review date)
    import glob as _g
    import run_precision as rp
    rows, per = rp.human_verdicts(_g.glob(str(_ROOT / "review_template*.json")),
                                  rp._load(str(_ROOT / "classification_gold_rolling.json")) or [])
    k, n = sum(1 for _u, v in rows if v == "ok"), len(rows)
    lo, hi = rp.wilson(k, n)
    date = max(d for s in per.values() for d in s["reviewed"])
    want = (f"Classification accuracy is checked against human-reviewed samples; latest: {100*k/n:.0f}% "
            f"({100*lo:.0f}–{100*hi:.0f}%), sample of {date}.")
    assert build.fresh_accuracy_line() == want
    page = _render_page()
    meth = page.split('id="validation"', 1)[1].split('id="limitations"', 1)[0]
    # the summary box and the Validation facts give the 95% CI, n and the sample month
    tst = build.fresh_accuracy_stats(templates=_g.glob(str(_ROOT / "review_template*.json")),
                                     rolling=rp._load(str(_ROOT / "classification_gold_rolling.json")) or [])
    assert tst == {"pct": round(100 * k / n), "lo": round(100 * lo), "hi": round(100 * hi), "n": n, "date": date,
                   "taxonomy": "2.59"}                    # 2.77: the taxonomy the sample was classified under
    # 2026-12-21: the pages state the published audit, not the template sample
    box = page.split('class="msum"', 1)[1].split("</section>", 1)[0]
    assert f"Classification accuracy: {build.accuracy_ci_text()}." in _html_unescape(box)
    assert "72 of 79 items correct on all three." in _html_unescape(meth)
    assert "precision_report.md" in meth
    # the report states the same figures
    rep = (_ROOT / "precision_report.md").read_text(encoding="utf-8")
    assert f"**{100*k/n:.0f}%**" in rep and f"{100*lo:.0f}–{100*hi:.0f}%" in rep and date in rep
    # no human-reviewed sample: no line
    assert build.fresh_accuracy_line(templates=[], rolling=[]) == ""


def _k3_log(rows):
    import json as _j
    return "\n".join(_j.dumps({"schema": 3, "id": i, "source": s, "first_detected": fd, "title": i, "url": i})
                     for i, s, fd in rows) + "\n"


def test_backfill_marks_new_source_first_build_and_items_published_long_before_detection():
    # K3 (2026-12-09): an item is backfill when its source is new (the item was first detected in its source's
    # first build) or it was published more than 14 days before it was first detected
    log = _k3_log([("old-a", "Old src", "2026-11-01"), ("old-b", "Old src", "2026-12-05"),
                   ("nw-a", "Newish src", "2026-12-01")])
    it = lambda id_, src, date: {"id": id_, "source": src, "date": date, "title": id_, "layer": "research"}
    items = [it("old-b", "Old src", "2026-12-04"),        # known item, published 1 day before detection
             it("old-c", "Old src", "2026-11-20"),        # new today, published 19 days earlier → backfill
             it("brand-a", "Brand new src", "2026-12-08"),  # source never seen → its first build → backfill
             it("nw-a", "Newish src", "2026-11-30"),      # detected in its source's first build (12-01) → stays backfill
             it("nw-b", "Newish src", "2026-12-08"),      # source's second build, fresh → not backfill
             it("old-d", "Old src", ""),                  # undated → the date rule cannot apply (never inferred)
             it("old-e", "Old src", "2026-11-25")]        # new today, published exactly 14 days earlier → not backfill
    build.mark_backfill(items, log, "2026-12-09")
    got = {i["id"]: i["backfill"] for i in items}
    assert got == {"old-b": "", "old-c": "published_before_detection", "brand-a": "new_source",
                   "nw-a": "new_source", "nw-b": "", "old-d": "", "old-e": ""}, got
    # an empty feed-log (very first build) marks no source as new; the date rule still applies
    fresh = [it("x", "S", "2026-12-08"), it("y", "S", "2026-11-01")]
    build.mark_backfill(fresh, "", "2026-12-09")
    assert [i["backfill"] for i in fresh] == ["", "published_before_detection"]
    # "new this build": backfill items are logged (flagged) but not counted as new
    stats = {}
    out, new, _ = build.build_detection_records(log, items, "2026-12-09", "2026-12-09T08:00:00Z", stats=stats)
    assert new == 3 and stats["new_backfill"] == 2, (new, stats)           # nw-b, old-d, old-e new; old-c, brand-a backfill
    import json as _j
    recs = {r["id"]: r for r in map(_j.loads, out.splitlines())}
    assert recs["old-c"]["backfill"] is True and recs["old-e"]["backfill"] is False and "backfill" not in recs["old-a"]


def _k3_history(today_layers, today_trend_layers, today_terms, today_trend_terms):
    prior = [{"date": f"2026-12-0{d}", "total": 2, "layers": {k: (2 if k == "research" else 0) for k in build.LAYERS},
              "terms": {"agent": 1}, "bodies": {}} for d in range(1, 9)]   # 2.72: a baseline >= 1 so the term can rank
    row = {"date": "2026-12-09", "total": sum(today_layers.values()), "layers": today_layers,
           "terms": today_terms, "bodies": {},
           "trend": {"layers": today_trend_layers, "terms": today_trend_terms, "bodies": {}}}
    return prior + [row]


def test_backfill_items_are_left_out_of_trend_comparisons():
    import re as _re
    # K3: ▲/▼ deltas, "highest in N builds", the Key-insights mover, trending terms and the Evidence category
    # deltas compare the build WITHOUT its backfill items; the displayed counts still include them
    build.private_put = lambda *a, **k: True
    items = [{"id": f"k3-{n}", "source": "arXiv", "layer": "research", "tier": "daily", "date": "2026-12-08",
              "url": f"https://arxiv.org/abs/k3{n}", "title": "An AI agent for triage", "summary": "",
              "backfill": "new_source" if n >= 2 else ""} for n in range(10)]
    row, _ = build.log_history(items, ["agent"], token=None)
    assert row["layers"]["research"] == 10 and row["trend"]["layers"]["research"] == 2 and row["backfill"] == 8
    assert row["terms"]["agent"] == 10 and row["trend"]["terms"]["agent"] == 2
    o = build.overview_stats(items)
    zero = {k: 0 for k in build.LAYERS}
    full, fresh = dict(zero, research=10), dict(zero, research=2)

    def views(trend_layers, trend_terms):
        hist = _k3_history(full, trend_layers, {"agent": 10}, trend_terms)
        home, analysis = build.overview_html(items, None, o, hist, "")
        return home, analysis, build.trends_html(items, hist), _render_page(history=hist)

    # control: with nothing marked backfill the comparisons fire
    home, analysis, trends, page = views(full, {"agent": 10})
    assert "▲8" in analysis and "highest in 9 builds" in analysis
    assert "per build over the previous" not in analysis                # no "compared with recent builds" lines
    assert 'data-term="agent"' not in home and "AI agent" in trends     # 2026-12-16: trend chips live on Analysis
    # with 8 backfill items the build compares as 2 research items and 2 'agent' mentions: no change
    home, analysis, trends, page = views(fresh, {"agent": 0})
    assert not _re.search(r"▲\d", analysis) and "highest in" not in analysis and "activity increased" not in analysis
    assert 'data-term="agent"' not in home and "AI agent" not in trends
    assert 'data-events="10">10' in analysis                                  # the count shown is unchanged


def test_reported_consultation_is_news_commentary_not_other():
    # decision 4 (2026-12-08, taxonomy 2.68): a proposal / consultation reported by the press, a news search, a law
    # firm or any other non-official publisher is news_commentary; read at the body's own source it is proposed_decision
    m = build.materiality_from
    for st in ("Industry press", "Google News", "Other", "Journal / evidence"):
        assert m("regulation", st, "Consultation / policy", "") == "news_commentary", st
        assert m("access", st, "Consultation / policy", "Payment / coding") == "news_commentary", st
    for st in ("Regulator", "HTA / payer"):
        assert m("regulation", st, "Consultation / policy", "") == "proposed_decision", st
    assert m("regulation", "Other", "AI governance", "") == "other"                    # unrelated "other" unchanged
    assert m("(excluded)", "Google News", "Consultation / policy", "") == ""


def test_taxonomy_bumped_to_2_68_for_reported_consultations():
    assert build.TAXONOMY_VERSION >= "2.68"


# 2026-12-10 (taxonomy 2.69): examples from the feed-log, read at a regulator's own channel and typed as a regulator act
_FRD_NOT = [
    # regulator strategy documents -> other
    ("MHRA 2030 Strategy to modernise patient-centred regulation for the era of AI and personalised medicines",
     "Regulatory guidance", "other"),
    # commission / advisory reports -> other
    ("Independent Commission led by NHS doctors sets out blueprint to accelerate safe AI adoption in healthcare",
     "Regulatory guidance", "other"),
    ("Government backs recommendations of NHS doctors-led AI Commission", "Regulatory guidance", "other"),
    # conference / agenda news -> news_commentary
    ("UK regulator brings new AI and MedTech agenda to AdvaMed", "Regulatory guidance", "news_commentary"),
    # medicines notices with no AI / software signal -> other
    ("Class 4 Medicines Defect Notification: Sandoz Limited, Co-Amoxiclav powder for oral suspension 250/62.5 mg/5mL, "
     "EL(26)A/49", "Regulatory guidance", "other"),
    ("Class 2 Medicines Recall: Norgine Pharmaceuticals Limited, Pedmarqsi 80 mg/mL solution for infusion, EL(26)A/42",
     "Enforcement / safety", "other"),
]
_FRD_KEEP = [
    ("FDA 510(k) cleared: Artificial Intelligence Renal Assessment (AIRA) Version 1", "Regulatory authorisation"),
    ("Medical Devices; Exemption From Premarket Notification: Radiology Computer-Aided Detection and/or Diagnosis "
     "Devices", "Regulatory authorisation"),
    ("Medical Devices; Hematology and Pathology Devices; Classification of the Digital Cervical Cytology Slide "
     "Imaging System", "Regulatory authorisation"),
    ("FDA 510(k) cleared: twiist Loop Algorithm", "Regulatory authorisation"),
    ("Field Safety Notice: infusion pump software update may cause dosing error", "Enforcement / safety"),
    ("MHRA issues guidance on software and AI as a medical device", "Regulatory guidance"),
]


def test_formal_regulatory_decision_excludes_strategies_reports_conferences_and_non_ai_medicines_notices():
    m = build.materiality_from
    for title, et, want in _FRD_NOT:
        assert m("regulation", "Regulator", et, "", title) == want, title
        assert m("regulation", "Regulator", et, "") == "formal_regulatory_decision"     # no text: rule unchanged
    for title, et in _FRD_KEEP:
        assert m("regulation", "Regulator", et, "", title) == "formal_regulatory_decision", title
    # the item path reads the title (and summary)
    it = {"title": _FRD_NOT[0][0], "source": "MHRA — GOV.UK (primary)", "url": "https://www.gov.uk/x",
          "layer": "regulation", "summary": "", "stype": "Regulator", "etype": "Regulatory guidance"}
    assert build.materiality(it) == "other"
    assert build.TAXONOMY_VERSION >= "2.69"
    tax = (_ROOT / "TAXONOMY.md").read_text(encoding="utf-8")
    assert "strategy documents" in tax


def test_body_roles_split_hta_from_payer_with_a_per_item_rule():
    # 2.71: main function per body; per item, a coverage / payment / procurement change counts a regulator or a body
    # with both functions as payer / health system, and an HTA recommendation counts a dual body as an HTA body
    R = build.BODY_ROLE
    assert {b for b, r in R.items() if r == "hta"} == {
        "NICE", "IQWiG", "HAS", "CADTH", "PBAC", "MSAC", "NECA", "HITAP", "ACE", "ICER", "KCE", "NCPE", "HIQA",
        "AOTMiT", "RedETS", "CONITEC", "Zorginstituut", "TLV", "NoMA"}
    assert {b for b, r in R.items() if r == "payer"} == {
        "CMS", "NHS England", "Chuikyo", "NHSA", "Amgros", "G-BA", "HIRA", "AIFA"}
    assert R["BfArM"] == "regulator" and "BfArM" in build.DUAL_ROLE_BODIES
    f = build.body_role_for
    assert f("BfArM", "coverage_or_payment_change") == "payer"           # e.g. a DiGA directory listing
    assert f("BfArM", "formal_regulatory_decision") == "regulator"
    assert f("FDA", "adoption_procurement") == "payer"                    # regulator-main: same rule
    assert f("NICE", "formal_hta_recommendation") == "hta" and f("NICE", "coverage_or_payment_change") == "payer"
    assert f("G-BA", "formal_hta_recommendation") == "hta" and f("G-BA", "new_evidence") == "payer"
    assert f("IQWiG", "coverage_or_payment_change") == "hta"              # single function: always its main role
    assert f("CMS", "formal_hta_recommendation") == "payer"
    assert build.source_type({"source": "BfArM", "url": "https://example.org/x"}) == "Regulator"
    # ranking is unchanged: the same nine bodies earn the major-body points
    assert build.MAJOR_BODIES == ("FDA", "CMS", "EMA", "NICE", "MHRA", "G-BA", "HAS", "CADTH", "PMDA")
    bc = {"regulator": [("FDA", 2)], "hta": [("NICE", 1)], "payer": [("NICE", 2), ("CMS", 1)]}
    assert build.flat_bodies(bc) == {"FDA": 2, "NICE": 3, "CMS": 1}
    assert build.body_display_role(bc, "NICE") == "payer or health system"
    items, o = _pipeline()
    home, analysis = build.overview_html(items, None, o, [], "")
    assert "</span> HTA bodies</figcaption>" in analysis and "HTA &amp; payers" not in analysis
    assert "</span> Payers, health systems and pathways</figcaption>" in analysis
    assert '<div class="subh">Payers and health systems</div>' in analysis
    page = _render_full_page()
    assert ">HTA body or payer</option>" in page or 'value="HTA / payer"' not in page
    for old in ("HTA / payer body", "HTA/payer body"):
        assert old not in page


def test_review_queue_items_join_the_next_sample():
    import json
    import sample_for_review as sfr
    tmp_path = Path(tempfile.mkdtemp())
    q = json.loads((_ROOT / "review_queue.json").read_text(encoding="utf-8"))
    assert [i["title"] for i in q["items"]] == ["UK commission proposes new healthcare AI regulations"]
    feed = tmp_path / "feed.json"
    feed.write_text(json.dumps({"items": [{"id": "a1", "title": "t", "stage": "clinical", "source_type": "Other",
                                           "url": "https://example.org/a"}]}), encoding="utf-8")
    out = tmp_path / "rt.json"
    saved_argv = sys.argv
    sys.argv = ["sample_for_review.py", "--in", str(feed), "--out", str(out),
                "--queue", str(_ROOT / "review_queue.json"), "--feeds", str(tmp_path / "none")]
    try:
        sfr.main()
    finally:
        sys.argv = saved_argv
    rows = json.loads(out.read_text(encoding="utf-8"))["items"]
    queued = [r for r in rows if r["why_sampled"].startswith("queued:")]
    assert [r["title"] for r in queued] == ["UK commission proposes new healthcare AI regulations"]
    assert queued[0]["expect_stage"] == "industry" and queued[0]["materiality_verdict"] == ""


# ---- 2026-12-14 (taxonomy 2.72): full-build audit, error class B, event clusters, analysis display ----

def _audit_rows(n=4):
    import audit_register as ar
    return [dict({c: "" for c in ar.COLUMNS_BUILD + ar.COLUMNS_HUMAN}, id=f"a{k}", title=f"Item {k}",
                 link=f"https://example.org/{k}", current_stage="clinical", evidence_type="Journal study",
                 relevance="Direct clinical", materiality="new_evidence") for k in range(n)]


def test_audit_scoring_counts_only_human_rows():
    import audit_register as ar
    label = "full-build audit, 2026-12-14"
    rows = _audit_rows()
    assert ar.score(rows, label)["n_reviewed"] == 0                         # nothing filled: nothing scored
    # a reviewer fills 3 rows: 2 AI-relevant (one with a corrected stage), 1 not
    rows[0].update(ai_relevant="y")
    rows[1].update(ai_relevant="y", correct_stage="heor", correct_materiality="new_evidence")
    rows[2].update(ai_relevant="n")
    res = ar.score(rows, label)
    m = res["measures"]
    assert res["n_reviewed"] == 3
    assert (m["ai_relevance"]["k"], m["ai_relevance"]["n"]) == (2, 3)
    assert (m["stage"]["k"], m["stage"]["n"]) == (1, 2)
    assert (m["evidence_type"]["k"], m["materiality"]["k"]) == (2, 2)
    lo, hi = m["stage"]["ci95"]
    assert 0 < lo < 0.5 < hi < 1
    line = ar.methodology_line(res)
    assert line.startswith("Full-build audit, 2026-12-14 (3 items)") and "classification accuracy (stage) 50%" in line


def test_audit_methodology_line_changes_only_after_promotion():
    import json
    import promote_reviews as pr
    import audit_register as ar
    tmp = Path(tempfile.mkdtemp())
    assert build.audit_line(str(tmp / "absent.json")) == ""                 # nothing promoted: no audit line
    rows = _audit_rows(1)
    saved_read = ar.read_register
    ar.read_register = lambda path: ("full-build audit, 2026-12-14", rows)  # the workbook reader is tested below
    try:
        out = tmp / "audit_metrics.json"
        assert pr.promote_audit("register.xlsx", str(out), "2026-12-15") == 2 and not out.exists()   # unfilled: refused
        rows[0]["ai_relevant"] = "y"
        assert pr.promote_audit("register.xlsx", str(out), "2026-12-15") == 0
    finally:
        ar.read_register = saved_read
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["n_reviewed"] == 1 and "items" not in saved and "rows" not in saved          # aggregates only
    assert build.audit_line(str(out)).startswith("Full-build audit, 2026-12-14 (1 items)")


def test_audit_register_workbook_round_trip():
    # freeze -> workbook -> read back: reviewer columns blank, label kept, a filled cell is read and scored
    try:
        import openpyxl
    except ImportError:
        _skip("openpyxl not installed (the audit register is a local review tool; the build does not need it)")
    import json
    import audit_register as ar
    tmp = Path(tempfile.mkdtemp())
    export = tmp / "feed.json"
    export.write_text(json.dumps({"generated_at": "2026-12-14T10:28:24Z", "taxonomy_version": "2.72", "items": [
        {"id": f"a{n}", "title": f"Item {n}", "url": f"https://example.org/{n}", "resolved_url": "",
         "stage": "clinical", "evidence_type": "Journal study", "healthcare_relevance": "Direct clinical",
         "materiality": "new_evidence"} for n in range(4)]}), encoding="utf-8")
    reg = tmp / "register.xlsx"
    assert ar.freeze(str(export), "", str(reg)) == 4
    label, rows = ar.read_register(str(reg))
    assert label == "full-build audit, 2026-12-14" and len(rows) == 4
    assert all(r[c] in (None, "") for r in rows for c in ar.COLUMNS_HUMAN)      # nothing pre-filled
    wb = openpyxl.load_workbook(reg)
    wb["register"]["I2"] = "y"
    wb.save(reg)
    label, rows = ar.read_register(str(reg))
    assert rows[0]["ai_relevant"] == "y" and ar.score(rows, label)["n_reviewed"] == 1


def _eval(title, source="PubMed", layer="clinical", url="https://pubmed.ncbi.nlm.nih.gov/1/", summary=""):
    return build.classify_for_eval({"title": title, "source": source, "url": url, "declared_layer": layer,
                                    "summary": summary})


def test_economic_evaluations_go_to_heor_even_with_clinical_terms():
    got = _eval("The Clinical and Economic Impact of Coronary CT Angiography, FFR(CT), and AI-Enabled Plaque "
                "Analysis in the US")
    assert got["stage"] == "heor"
    for t in ("Cost-effectiveness of AI-assisted colonoscopy", "Budget impact of an AI triage tool",
              "A cost-utility analysis of deep-learning retinal screening"):
        assert _eval(t)["stage"] == "heor", t
    assert _eval("Deep learning for polyp detection: a randomised trial")["stage"] == "clinical"


def test_only_a_granted_authorisation_is_typed_regulatory_authorisation():
    news = dict(source="Securities.io", layer="regulation", url="https://www.securities.io/x")
    for t in ("MHRA Proposes Advance Approval Path for AI Medical Device Updates",
              "GEHC's icometrix Seeks FDA Clearance for Expanded AI Brain MRI Tools",
              "Startup applies for FDA clearance of AI ECG tool",
              "Regulator plans new approval route for AI software"):
        got = _eval(t, **news)
        assert got["evidence_type"] == "Consultation / policy", t
        assert got["materiality"] == "news_commentary", t                  # news reports stay news
    for t in ("Vara receives CE mark for first autonomous breast cancer screening",
              "DIAGNOS Receives Saudi FDA Medical Device License for CARA System"):
        # 2.76: granted, but reported by a news site: unconfirmed (a regulator's own channel would confirm it)
        assert _eval(t, **news)["evidence_type"] == "Reported authorisation (unconfirmed)", t
        reg = {"title": t, "summary": "", "layer": "regulation", "source": "x", "url": "https://x.org/1",
               "stype": "Regulator"}
        assert build.classify_evidence(reg)[0] == "Regulatory authorisation", t


def test_stage_and_area_fixes_from_the_audit():
    s = "Leadership development matters as artificial intelligence reshapes radiology practice."
    lead = {"title": "Training the next generation of leaders in radiology: lessons from the inaugural ESOR "
                     "leadership course.", "summary": s, "source": "PubMed", "url": "https://pubmed.ncbi.nlm.nih.gov/2/",
            "layer": "clinical"}
    plant = {"title": "Synthetic biology-enabled plant molecular farming for vaccines and monoclonal antibodies.",
             "summary": "Plants as AI-optimised bioreactors.", "source": "PubMed",
             "url": "https://pubmed.ncbi.nlm.nih.gov/3/", "layer": "heor"}
    assert build.relevance_gate([lead]) == [] and build.relevance_gate([plant]) == []
    dci = {"title": "Dynamic Curling Index: a machine learning-based approach for the echocardiographic diagnosis of "
                    "posterior systolic curling.",
           "summary": "PSC is a risk factor for malignant ventricular arrhythmias and sudden cardiac death."}
    areas = build.clinical_area_of(dci)
    assert "Cardiology" in areas and "Oncology" not in areas
    assert "Oncology" in build.clinical_area_of({"title": "Deep learning for malignant melanoma detection"})
    assert "Oncology" in build.clinical_area_of({"title": "AI triage of malignant pleural effusion"})


_MHRA_EVENT = [
    ("MHRA seeks views on software and AI medical devices improvements", "MHRA", "https://www.gov.uk/government/news/x",
     "2026-12-11", "Regulator"),
    ("MHRA sets out plans to streamline AI medical device updates", "Digital Health", "https://example.org/a",
     "2026-12-14", "Industry press"),
    ("MHRA debuts draft guidance to streamline AI-enabled medical device regulation", "Medical Device Network",
     "https://example.org/b", "2026-12-11", "Industry press"),
    ("MHRA Proposes Bounded Change Plans for AI Medical Devices", "Unite.AI", "https://example.org/c", "2026-12-11",
     "Other"),
    ("MHRA opens consultation on draft guidance for planned changes to AI medical devices", "CASRAI",
     "https://example.org/d", "2026-12-11", "Other"),
    ("New MHRA proposals to make it easier to change and improve AI devices", "The Pharmacist",
     "https://example.org/e", "2026-12-11", "Other"),
]


def _ev_items(rows):
    return [{"id": f"m{n}", "title": t, "source": src, "url": u, "date": d, "stype": st, "layer": "regulation",
             "score": 5} for n, (t, src, u, d, st) in enumerate(rows)]


def test_mhra_pccp_reports_form_one_event_led_by_the_official_item():
    items = build.assign_event_clusters(_ev_items(_MHRA_EVENT))
    assert len(items) == 6                                              # nothing dropped
    assert build.event_count(items) == 1 and build.events_label(items) == "1 events (6 items)"
    prim = [i for i in items if i["is_primary"]]
    assert [p["id"] for p in prim] == ["m0"] and all(i["cluster_id"] == "ev-m0" for i in items)
    assert len(prim[0]["also_reported_by"]) == 5
    assert build.also_reported_text(prim[0]["also_reported_by"]).startswith("also reported by 5: ")
    ents = build.select_top_updates(items)
    assert [e["lead"]["id"] for e in ents] == ["m0"] and len(ents[0]["also"]) == 5
    assert [e["lead"]["id"] for e in build.rss_entries(items)] == ["m0"]


def test_event_clusters_do_not_merge_different_developments():
    rows = [
        # two official items of one body are two documents, never one story
        ("CMS CY2027 OPPS final rule: payment for DeepView AI System", "CMS", "https://www.cms.gov/1",
         "2026-11-06", "HTA / payer"),
        ("CMS CY2027 OPPS final rule: payment for NeuroMatch", "CMS", "https://www.cms.gov/2", "2026-11-06",
         "HTA / payer"),
        # same body, same week, different developments
        ("STAT+: White House, FDA, and state officials wrestle with 'puzzle' of health AI oversight", "STAT",
         "https://example.org/s1", "2026-12-09", "Industry press"),
        ("FDA tech chief eyes more postmarket oversight for gen AI-powered medical devices", "Endpoints News",
         "https://example.org/s2", "2026-12-10", "Industry press"),
        # same wording, outside the +-3-day window
        ("MHRA opens consultation on draft guidance for planned changes to AI medical devices", "CASRAI",
         "https://example.org/d", "2026-12-01", "Other"),
        ("MHRA Proposes Bounded Change Plans for AI Medical Devices", "Unite.AI", "https://example.org/c",
         "2026-12-11", "Other"),
    ]
    items = build.assign_event_clusters(_ev_items(rows))
    assert build.event_count(items) == 6 and all(i["is_primary"] for i in items)
    assert build.events_label(items) == "6"


def test_counts_show_events_with_items_in_brackets():
    items = build.assign_event_clusters(_ev_items(_MHRA_EVENT))
    for i in items:
        i.update(tier="daily", topics=[], summary="")
    o = build.overview_stats(items)
    assert o["layers"]["regulation"] == 6 and o["layer_events"]["regulation"] == 1 and o["events_total"] == 1
    home, analysis = build.overview_html(items, None, o, [], "")
    assert ('data-events="1">1<span class="vh"> development</span><small><span class="vh"> \u00b7 </span>6 items'
            '</small>') in analysis                                          # Figure: events, items in small text
    assert '1<span class="vh"> development</span><span class="tpi"> \u00b7 6 items</span>' in analysis   # A6 column
    assert 'data-kf="developments" data-v="1"><span class="kf-v">1</span>' in home   # the strip counts events


def test_trending_ranks_only_terms_with_enough_mentions():
    prior = [{"date": f"2026-12-0{d}", "terms": {"scribe": 2, "agent": 0, "sandbox": 1, "llm": 4}} for d in range(1, 9)]
    today = {"date": "2026-12-09", "terms": {"scribe": 6, "agent": 4, "sandbox": 2, "llm": 5}}
    ranked, low = build.trend_movers(prior + [today])
    assert [r[1] for r in ranked] == ["scribe"] and ranked[0][2:] == (6, 2.0) and round(ranked[0][0]) == 200
    # baseline 0, fewer than 3 now, or under +50% vs the baseline (llm: 5 vs 4 is +25%) (2026-12-19)
    assert sorted(t for t, _n, _a in low) == ["agent", "llm", "sandbox"]
    assert build.TREND_MIN_PCT == 50 and build.TREND_MIN_NOW == 3
    at50 = build.trend_movers([{"terms": {"x": 2}}] * 8 + [{"terms": {"x": 3}}])[0]      # exactly +50%: ranked
    assert [r[1] for r in at50] == ["x"]
    assert "Below the ranking floor, not ranked:" in build._low_counts_html(low)
    assert "+50% or more vs the baseline" in build.TREND_FLOOR
    assert build._trend_counts_txt(6, 2.0, 200.0) == "6 this build · baseline 2.0 · +200%"


def test_analysis_wording_for_endpoints_geography_and_scope():
    items, o = _pipeline()
    home, analysis = build.overview_html(items, None, o, [], "")
    both = home + analysis
    a2 = analysis.split("Clinical evidence by study design", 1)[1].split("</figure>", 1)[0]
    assert (f'<p class="econ"><b>Economic-endpoint trials:</b> {build.share_text(len(o["econ"]), len(o["trials"]))} among '
            "registered AI trials in this build. A registered endpoint is not a published economic evaluation.</p>") in a2
    assert "HTA &amp; value evidence" not in both and '<div class="tl">' not in both
    # geography: its own caveat is the subtitle; the units are explained once, in "How to read the counts"
    assert "detected activity, not the level of AI development or adoption</div>" in both
    assert "in small text where they differ" not in both
    assert "Registered AI trials with an economic endpoint: " not in both
    page = _render_page()
    assert "The monitor supports automated evidence discovery; it does not appraise evidence quality." in page



def test_key_insight_term_needs_the_trending_floor():
    # 2.72: Key insights names an "elevated" term only above the Trending floor (3+ mentions, baseline 1+)
    items, o = _pipeline()

    def home(prior_n, now_n):
        prior = [{"date": f"2026-12-0{d}", "total": 2, "layers": {}, "terms": {"scribe": prior_n}, "bodies": {}}
                 for d in range(1, 9)]
        hist = prior + [{"date": "2026-12-09", "total": 2, "layers": {}, "terms": {"scribe": now_n}, "bodies": {}}]
        return build.overview_html(items, None, o, hist, "")[1]          # 2026-12-16: on Analysis
    assert "<b>scribe</b>:" not in home(0, 5)            # no baseline: below the floor, no insight
    assert "<b>scribe</b>:" not in home(1, 2)            # fewer than 3 mentions
    h = home(1, 6)
    assert build.trend_line("scribe", 6, 1.0) in h.split("Trending terms", 1)[1]


def test_generic_conference_supplement_headers_are_dropped():
    # 2.72: a title that is only a conference-supplement header names no study (one build carried ten identical
    # "Abstract Supplement: Biomarkers." records under different links); a study about supplements is kept
    def item(t, n):
        return {"title": t, "source": "PubMed", "url": f"https://pubmed.ncbi.nlm.nih.gov/9{n}/", "layer": "clinical",
                "summary": "Deep learning model for early diagnosis of Alzheimer disease from plasma biomarkers."}
    headers = [item("Abstract Supplement: Biomarkers.", n) for n in range(10)]
    headers += [item("Abstract Supplement: Basic Science and Pathogenesis.", 10), item("Poster supplement", 11)]
    assert build.relevance_gate(headers) == []
    kept = [item("Explainable machine learning for classifying iron-folic acid supplementation adherence among "
                 "pregnant women: a cross-sectional study.", 20),
            item("Deep learning on plasma biomarkers: abstract supplement analysis of the ADNI cohort", 21)]
    assert [i["title"] for i in build.relevance_gate(kept)] == [i["title"] for i in kept]


def _mhra_body_items():
    # the MHRA cluster (1 official item + 5 reports = 1 event) plus two other MHRA developments
    rows = _MHRA_EVENT + [
        ("MHRA names first AI Airlock cohort for 2027", "MHRA", "https://regulator.example/uk/y", "2026-12-04",
         "Regulator"),
        ("MHRA issues safety notice on insulin pump software", "MHRA", "https://regulator.example/uk/z",
         "2026-11-20", "Regulator")]
    items = build.assign_event_clusters(_ev_items(rows))
    for i in items:
        i.update(tier="daily", topics=[], summary="", region="Europe", country="United Kingdom")
    return items


def test_body_counts_are_events_with_items_in_brackets():
    # 2.73: the body panels and the most-active line count EVENTS, with items in brackets where they differ
    items = _mhra_body_items()
    o = build.overview_stats(items)
    assert dict(o["bodies"]["regulator"])["MHRA"] == 8
    assert dict(o["body_events"]["regulator"])["MHRA"] == 3
    home, analysis = build.overview_html(items, None, o, [], "")
    assert 'MHRA</abbr></div>' in analysis and \
        '>3<span class="vh"> developments</span><span class="tpi"> \u00b7 8 items</span></div>' in analysis
    assert build.body_count_text(o, "MHRA") == "3 events, 8 items"
    # the MHRA cluster alone is one event
    one = build.assign_event_clusters(_ev_items(_MHRA_EVENT))
    assert dict(build._body_role_counts(one, events=True)["regulator"])["MHRA"] == 1


def test_validator_checks_body_event_counts():
    import re as _re

    def wrong_events(it):
        for i in it[:2]:
            i["cluster_id"] = "ev-shared"          # two different developments forced into one event
        return None
    codes = _codes_after(wrong_events)
    assert "A13_body_events" not in codes          # consistent data: the recount agrees with the build
    items = _clean_items()
    o = build.overview_stats(items)
    o["body_events"] = {"regulator": [("MHRA", 5)], "hta": [], "payer": [], "professional": []}
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items),
            "check_links": False}
    r = validate_build.run_validation(items, o, {"contributing": 3, "expected": 5, "failed": []}, meta, build,
                                      rendered_html=_render_html(items, o))
    assert "A13_body_events" in {i.code for i in r.issues}


def test_ai_or_digital_vocabulary():
    # 2.73: AI / ML methods and digital-health terms, in title, summary or MeSH / keywords; over-broad words count
    # only when paired, except that a bare "algorithm" in the TITLE counts (decision 2026-12-15)
    f = build.ai_or_digital
    for t in ("An application of random forest regression for predicting healthcare costs using administrative databases.",
              "Automated fetal magnetic resonance imaging lung segmentation for rapid lung volume estimation",
              "Digital Monitoring and Chronic Pain Trajectories in Patients Receiving Tertiary Pain Care.",
              "Gradient boosting and XGBoost models for sepsis onset", "A convolutional network for polyp detection",
              "Telehealth follow-up after cardiac surgery", "Wearable sensors in Parkinson disease",
              "A smartphone app for asthma self-management", "Remote patient monitoring in heart failure",
              "A transformer-based model for radiology report generation", "Support vector machines for EEG",
              "Brain-computer interface technology for chronic pain management",
              "When an Algorithm Renews a Prescription.", "Implementing telemedicine under polycrisis"):
        assert f(t), t
    for t in ("Comparative Effectiveness of Phenobarbital vs Diazepam for Alcohol Withdrawal Syndrome.",
              "A risk prediction model for stroke", "Market segmentation of hospital services"):
        assert not f(t), t
    # a bare "algorithm" in the summary only does not qualify
    assert not f("Process and flow of molecular profiling in metastatic colorectal cancer",
                 "We describe the testing workflow and the treatment algorithm used in a community setting.")
    assert f("A study of alcohol withdrawal", "", ["Telemedicine", "Humans"])          # MeSH heading
    assert f("Outcomes after hip surgery", "We trained a machine-learning algorithm on registry data.")


def test_ai_scoped_searches_need_an_ai_or_digital_signal():
    # an AI-scoped literature search (a private source role) no longer bypasses the AI check: each item needs an AI
    # or digital-health signal in its title, summary or MeSH / keywords
    saved = {k: set(v) for k, v in build._SOURCE_ROLES.items()}
    build.set_source_roles({"ai_native": {"Lit search X"}, "ai_scoped_search": {"Lit search X"}})
    try:
        def item(title, summary="", mesh=()):
            return {"title": title, "summary": summary, "mesh": list(mesh), "source": "Lit search X",
                    "url": "https://pubmed.ncbi.nlm.nih.gov/1/", "layer": "clinical"}
        dropped = [item("Comparative Effectiveness of Phenobarbital vs Diazepam for Alcohol Withdrawal Syndrome.",
                        "In this cohort study of hospitalized adults, phenobarbital was associated with shorter stays."),
                   item("Process and flow of molecular profiling in metastatic colorectal cancer in a community hospital",
                        "We describe the testing workflow and the treatment algorithm used in a community setting.")]
        kept = [item("An application of random forest regression for predicting healthcare costs using administrative databases."),
                item("Automated fetal magnetic resonance imaging lung segmentation for rapid lung volume estimation"),
                item("Digital Monitoring and Chronic Pain Trajectories in Patients Receiving Tertiary Pain Care."),
                item("Outcomes of a pain service", "Patients were followed with a mobile app.", ["Pain"]),
                item("Outcomes of a pain service", "", ["Telemedicine"])]
        assert build.relevance_gate(dropped) == []
        assert len(build.relevance_gate(kept)) == len(kept)
        # without the role the source is AI-native as before (no change for other sources)
        build.set_source_roles({"ai_native": {"Lit search X"}})
        assert len(build.relevance_gate(dropped)) == 2
    finally:
        build._SOURCE_ROLES.clear()
        build._SOURCE_ROLES.update({k: frozenset(v) for k, v in saved.items()})


def test_coverage_names_official_feeds_and_switzerland():
    # 2.73: a body's own feed (or listing) reads "official feed"; any other feed stays "feed only". Switzerland has
    # its own row; an extension listing group counts like a feed, by the body in its entry
    cfg = {"settings": {"lookback_days": 10},
           "rss": [{"name": "Reg feed", "url": "https://x.example/a", "layer": "regulation",
                    "jurisdiction": {"eu": ["guidance"]}, "body": "regulator"},
                   {"name": "Trade feed", "url": "https://x.example/b", "layer": "industry",
                    "jurisdiction": {"nl": ["guidance"]}, "body": "trade press"}],
           "official_listing": [{"name": "Listing", "url": "https://x.example/c", "layer": "regulation",
                                 "jurisdiction": {"ch": ["guidance"]}, "body": "regulator"}]}
    rows, summary = build.source_coverage(cfg)
    s = {r["key"]: r for r in summary}
    assert s["eu"]["guidance"] == "official feed" and s["nl"]["guidance"] == "feed only"
    assert s["ch"]["jurisdiction"] == "Switzerland — Swissmedic" and s["ch"]["guidance"] == "official feed"
    assert s["ch"]["hta"] == "n/a" and s["ch"]["payer"] == "n/a" and s["ch"]["sources"] == 1
    assert "CH" not in s["eu-other"]["jurisdiction"]
    assert "official_listing" in build.private_groups(None)
    left = build.drop_private_groups(cfg, None)
    assert "official_listing" not in left and "rss" in left


def test_a_bodys_own_item_leads_the_news_reports_about_it():
    rows = [("Swissmedic publishes guidance on AI-enabled medical device software", "Swissmedic",
             "https://regulator.example/ch/a", "2026-12-10", "Regulator"),
            ("Swissmedic sets out guidance for AI medical device software makers", "MedTech Dive",
             "https://example.org/r1", "2026-12-11", "Industry press"),
            ("Swiss regulator Swissmedic issues AI medical device software guidance", "RAPS",
             "https://example.org/r2", "2026-12-09", "Other")]
    items = build.assign_event_clusters(_ev_items(rows))
    prim = [i for i in items if i["is_primary"]]
    assert [p["id"] for p in prim] == ["m0"] and all(i["cluster_id"] == "ev-m0" for i in items)
    assert build.source_type({"source": "Swissmedic", "url": rows[0][2]}) == "Regulator"


def test_official_notices_that_decide_nothing_are_not_formal_decisions():
    # 2.73: at a regulator's own channel, formal-decision materiality is for granted authorisations and decisions;
    # a call for applications or a service / tool notice decides nothing
    def mat(title, src="MHRA", url="https://regulator.example/x"):
        return build.classify_for_eval({"title": title, "source": src, "url": url,
                                        "declared_layer": "regulation"})["materiality"]
    for t in ("Apply for the AI in Mental Health Airlock", "Applications open for the AI Airlock sandbox"):
        assert mat(t) == "other", t
    assert mat("Call for evidence: software and AI as a medical device") == "proposed_decision"   # a consultation
    assert mat("New in swissdamed: Chatbot for logged-in users", "Swissmedic",
               "https://regulator.example/ch/a") == "other"
    assert mat("Clinical trials for medicines: Clinical Trial Protocol Checker") == "other"
    # decisions stay formal
    assert mat("Software and artificial intelligence (AI) as a medical device: guidance") == "formal_regulatory_decision"
    assert mat("Swissmedic grants marketing authorisation for AI-based diagnostic software", "Swissmedic",
               "https://regulator.example/ch/b") == "formal_regulatory_decision"


def test_every_gate_uses_the_ai_or_digital_vocabulary():
    # decision 2026-12-15: AI OR digital health, one curated vocabulary for journals, literature searches and news;
    # non-technology items stay out, and a summary-only bare "algorithm" does not qualify anywhere
    def item(title, summary="", source="Some Journal", url="https://example.org/a", **kw):
        return dict({"title": title, "summary": summary, "source": source, "url": url, "layer": "clinical"}, **kw)
    kept = [item("Implementing telemedicine under polycrisis: a mixed-methods case study"),
            item("Outcomes of a rehabilitation programme", "Delivered through a mobile app with remote monitoring."),
            item("When an Algorithm Renews a Prescription."),
            item("Hospitals expand telehealth for rural patients", source="Trade outlet",
                 url="https://news.google.com/rss/articles/x", gnews=True),
            item("India's ABHA card: Digital Health ID for every patient", source="Trade outlet",
                 url="https://news.google.com/rss/articles/y", gnews=True)]
    dropped = [item("Process and flow of molecular profiling in metastatic colorectal cancer in a community hospital",
                    "We describe the testing workflow and the treatment algorithm used in a community setting."),
               item("A new statin regimen for hyperlipidaemia", "A randomised trial of dosing in adults."),
               item("Smartphone makers bet on AI assistants for shoppers", source="Trade outlet",
                    url="https://news.google.com/rss/articles/z", gnews=True)]          # not health: news gate
    assert len(build.relevance_gate(kept)) == len(kept), [i["title"] for i in kept if i not in build.relevance_gate(kept)]
    assert build.relevance_gate(dropped) == []


def test_gold_summary_terms_reproduce_the_gate_without_copied_text():
    # decision 2026-12-15: gold rows carry only the matched signal terms of their abstract (summary_terms), never the
    # abstract itself, so public CI reproduces the gate decision
    import json, run_precision
    row = {"title": "MORA Cure for Knee Osteoarthritis", "source": "Trial registry query", "declared_layer": "clinical",
           "url": "https://clinicaltrials.gov/study/NCT00000000", "gnews": False, "expect_stage": "clinical",
           "expect_source_type": "Trial registry", "expect_region": "", "expect_evidence_type": "Trial registry",
           "expect_strength": "Primary evidence", "expect_decision_type": "", "expect_payer_type": "",
           "expect_materiality": "new_evidence"}
    assert run_precision.grade([row])["gate_dropped"]
    assert run_precision.grade([dict(row, summary_terms=["mobile application", "AI"])])["gate_dropped"] == []
    assert run_precision._row_summary(dict(row, summary_terms=["mobile application"]), None)[1] == "terms"
    vocab = (build._AI_METHOD_RE, build._DIGITAL_HEALTH_RE, build._PAIRED_ALGORITHM_RE, build._DIGITAL_PRODUCT_RE, build._HEALTH_RE,
             build._REL_AI_TERMS_RE)                                                  # 2.81: the relevance gate's terms
    for path in ("classification_gold.json", "classification_gold_rolling.json"):
        for g in json.loads((_ROOT / path).read_text(encoding="utf-8"))["items"]:
            assert "summary" not in g, g["title"]                                    # no abstract text in gold
            for term in g.get("summary_terms", []):
                assert len(term) <= 40 and any(rx.fullmatch(t) or rx.search(t) and len(t.split()) <= 4
                                               for rx in vocab for t in (term, term.lower())), (g["title"], term)


def test_coverage_authorisations_only_where_the_source_publishes_them():
    # 2026-12-15 correction: EU device authorisation is by notified bodies (EUDAMED) and Swiss device conformity by
    # notified bodies (swissdamed registration not monitored). Regulator guidance feeds there do not publish
    # authorisation decisions, so a source tagged "authorisations" cannot fill those cells; guidance is unaffected
    cfg = {"settings": {"lookback_days": 10},
           "rss": [{"name": "EU reg", "url": "https://x.example/a", "layer": "regulation", "body": "regulator",
                    "jurisdiction": {"eu": ["authorisations", "guidance"]}}],
           "gnews": [{"name": "EU news", "query": "q", "layer": "regulation", "body": "regulator",
                      "jurisdiction": {"eu": ["authorisations"]}}],
           "official_listing": [{"name": "CH listing", "url": "https://x.example/c", "layer": "regulation",
                                 "body": "regulator", "jurisdiction": {"ch": ["authorisations", "guidance"]}}]}
    _rows, summary = build.source_coverage(cfg)
    s = {r["key"]: r for r in summary}
    # the guard blocks only official-feed / database depth: a news search tagged for the cell still shows
    assert s["eu"]["authorisations"] == "news search only" and s["eu"]["guidance"] == "official feed"
    assert s["ch"]["authorisations"] == "not monitored" and s["ch"]["guidance"] == "official feed"
    no_news = build.source_coverage(dict(cfg, gnews=[]))[1]
    assert {r["key"]: r for r in no_news}["eu"]["authorisations"] == "not monitored"
    assert "Notified-body" in s["eu"]["not_monitored"] and "EUDAMED" in s["eu"]["not_monitored"]   # note kept
    assert "notified bodies" in s["ch"]["not_monitored"] and "swissdamed" in s["ch"]["not_monitored"]
    # elsewhere an authorising body's own feed still fills the cell
    uk = build.source_coverage({"rss": [{"name": "UK reg", "url": "https://x.example/u", "layer": "regulation",
                                         "body": "regulator", "jurisdiction": {"uk-mhra": ["authorisations"]}}]})[1]
    assert {r["key"]: r for r in uk}["uk-mhra"]["authorisations"] == "official feed"


# --- 2026-12-16: item badges, "what this is" lines, study-design breakdown, source status counts (display only) -----------
def _contrast(fg, bg):
    def lum(h):
        h = h.lstrip("#")
        c = [int(h[k:k + 2], 16) / 255 for k in (0, 2, 4)]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    a, b = sorted((lum(fg), lum(bg)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def test_every_materiality_has_one_of_seven_badges_with_accessible_colours():
    assert [build.BADGE_LABEL[k] for k in build.BADGE_ORDER] == [
        "Formal decision", "Consultation / proposal", "Coverage or payment change", "Adoption / procurement",
        "New evidence", "News / commentary", "Other"]
    assert build.BADGE_OF_MATERIALITY["adoption_procurement"] == "adoption"
    assert build.badge_of({"materiality": "adoption_procurement"}) == "adoption"
    assert build.what_this_is({"materiality": "adoption_procurement"}) == build.WHAT_THIS_IS["adoption_procurement"]
    assert set(build.BADGE_OF_MATERIALITY) == set(build.MATERIALITY_VALUES)
    assert set(build.BADGE_OF_MATERIALITY.values()) <= set(build.BADGE_ORDER)
    assert build.BADGE_OF_MATERIALITY["formal_regulatory_decision"] == "formal"
    assert build.BADGE_OF_MATERIALITY["formal_hta_recommendation"] == "formal"
    assert build.BADGE_OF_MATERIALITY["proposed_decision"] == "proposal"
    assert build.badge_of({"materiality": ""}) == "other"             # every item shows a badge
    # 2026-12-16: one neutral outline for every badge (the label carries the meaning; no colour fills)
    import re as _re
    # light outline, muted text, from the shared tokens so dark mode follows; one rule, no per-page override
    rule = build.CSS.split(".bdg{", 1)[1].split("}", 1)[0]
    assert "color:var(--faint);background:transparent" in rule and "border:1px solid var(--line);" in rule
    assert "font:400 " in rule
    src = (_ROOT / "build.py").read_text(encoding="utf-8")
    assert len(_re.findall(r"\.bdg[\w-]*\s*[,{]", src)) == 1
    for mode in ("light", "dark"):
        th = build.THEME[mode]
        assert _contrast(th["faint"], th["bg"]) >= 4.5 and _contrast(th["faint"], th["bg-soft"]) >= 4.5, mode


def test_what_this_is_lines_are_fixed_short_and_stored_once():
    src = (_ROOT / "build.py").read_text(encoding="utf-8")
    assert set(build.WHAT_THIS_IS) == set(build.MATERIALITY_VALUES) | {"other_official"}
    for k, line in build.WHAT_THIS_IS.items():
        assert len(line.split()) <= 20, (k, line)
        if k == "news_commentary":                 # the badge says "Secondary report"
            assert line == ""
            continue
        assert src.count(" ".join(line.split()[:3])) == 1, ("stored once", k)
        low = line.lower()
        assert not any(w in low.split() for w in ("will", "likely", "expected", "may", "could")), (k, line)
    assert build.WHAT_THIS_IS["formal_regulatory_decision"] == ("Formal determination published by the regulator. "
                                                                "Check scope and intended use at the source.")
    assert build.WHAT_THIS_IS["new_evidence"] == ("Study or review detected from title and metadata; not an "
                                                  "appraisal of its quality.")
    # body role where relevant: an official body's "other" item reads differently from anyone else's
    off = build.what_this_is({"materiality": "other", "stype": "Regulator"})
    oth = build.what_this_is({"materiality": "other", "stype": "Industry press"})
    assert off == build.WHAT_THIS_IS["other_official"] and oth == build.WHAT_THIS_IS["other"] and off != oth
    # the same item always gets the same line, whatever its title says
    a = {"materiality": "new_evidence", "stype": "Journal / evidence", "title": "X"}
    assert build.what_this_is(a) == build.what_this_is(dict(a, title="Y will change everything"))


def test_badges_and_lines_on_home_evidence_and_rss():
    import html as _h
    items, o = _pipeline()
    for i in items:
        i["materiality"] = build.materiality(i)
    _now_d = build.datetime.now(build.timezone.utc).date().isoformat()
    for i in items:
        i["date"] = _now_d
    o = build.overview_stats(items)
    home, _analysis = build.overview_html(items, None, o, [], "")
    # the Briefing shows its featured slots and the latest rows
    skip = {build.doc_key(x["item"]) for x in build.shown_slots(o)}
    top = build.latest_updates(items, build.BRIEFING_LATEST_N, skip=skip)
    assert top
    for e in top:
        lead = e["lead"]
        assert f'class="bdg bdg-{build.badge_of(lead)}">{_h.escape(build.badge_text(lead))}</span>' in home
        # the Briefing's compact cards and rows carry no "what this is" line (Evidence and RSS keep it)
        assert not build.what_this_is(lead) or _h.escape(build.what_this_is(lead)) not in home
    assert 'class="art-w"' not in home
    xml = build._rss_xml("t", "d", build.rss_entries(items))
    for e in build.rss_entries(items):
        lead = e["lead"]
        assert _h.escape(build.badge_text(lead)
                         + (": " + build.what_this_is(lead) if build.what_this_is(lead) else "") + " · ") in xml
    page = _render_page()
    assert "const BADGE=" in page and "const WHAT=" in page and 'class="bdg bdg-${' in page
    assert 'class="what"' in page


def test_clinical_evidence_breakdown_by_study_design():
    items, o = _pipeline()
    rows = build.clinical_design_breakdown(items)
    clinical = [i for i in items if i["layer"] == "clinical"]
    assert sum(n for _l, n in rows) == build.event_count(clinical) == o["layer_events"]["clinical"]
    labels = [l for l, _n in rows]
    assert all(l in build._design_display_order() + ["Unknown"] for l in labels)
    assert "Discovery" not in labels
    # an event counts once, by its primary report
    twin = [dict(clinical[0], id="twin", cluster_id="ev-" + str(clinical[0]["id"]), is_primary=False,
                 etype="RCT")]
    c0 = dict(clinical[0], cluster_id="ev-" + str(clinical[0]["id"]), is_primary=True)
    assert sum(n for _l, n in build.clinical_design_breakdown([c0] + twin)) == 1
    assert build.clinical_design_breakdown([{"layer": "clinical", "id": "u", "etype": "Commentary",
                                             "title": "t"}]) == [("Unknown", 1)]
    # 2.74: a journal study naming no design is stored not_stated ("Not stated"), shown "Design not stated"; a study
    # that says retrospective keeps Retrospective
    plain = {"layer": "clinical", "id": "p", "etype": "Journal study", "title": "AI model for sepsis alerts"}
    retro = {"layer": "clinical", "id": "r", "etype": "Journal study", "title": "A retrospective cohort of AI alerts"}
    assert build.evidence_maturity(plain) == ("not_stated", "Not stated")
    assert build.evidence_maturity(retro) == (1, "Retrospective")
    assert build.clinical_design_breakdown([plain, retro]) == [("Retrospective", 1),
                                                               ("Design not stated in title or summary", 1)]
    assert build.design_display(dict(plain, maturity_lab="Not stated")) == "Design not stated in title or summary"
    home, analysis = build.overview_html(items, None, o, [], "")
    assert "Clinical evidence by study design" in analysis and "From titles and metadata" not in analysis
    assert build.DESIGN_CAPTION == "From titles and metadata; not an appraisal of evidence quality."
    for lbl, n in rows:
        assert f'<span class="dsg-l">{lbl}</span><span class="vh">: </span><span class="dsg-n">{n}</span>' in analysis
    _ns = dict(rows).get("Design not stated in title or summary", 0)
    assert (f" with design not stated in title or summary</span>" in home) == bool(_ns or rows)


def _ss_cfg():
    cfg = {k: [dict(e) for e in v] if isinstance(v, list) else v for k, v in _SH_CFG.items()}
    cfg["rss"][0].update(body="regulator", jurisdiction={"us-fda": ["guidance"]})
    cfg["rss"][1].update(body="regulator", jurisdiction={"uk-mhra": ["guidance"]})
    cfg["rss"][2].update(body="journal", jurisdiction={"global": []})
    cfg["rss"][3].update(body="multilateral body", jurisdiction={"global": ["guidance"]})
    cfg["gnews"][0].update(jurisdiction={"de": ["hta"], "jp": ["hta"]})
    return cfg


def _ss_health():
    dead = ["D2: HTTP 500 [example.org]"]
    fb = ["arXiv: HTTP 403 [export.arxiv.org]; served from RSS fallback [rss.arxiv.org/rss/cs.AI]"]
    return _stdout_of(lambda: build.diagnostics(_sh_items(), _ss_cfg(), dead, fb, qa_dropped={"M1": 2}))[1]


def test_source_status_counts_by_type_and_jurisdiction_group():
    h = _ss_health()
    ss = h["source_status"]
    assert list(ss["totals"]) == list(build.SOURCE_STATUSES)
    # D1 W1 QD updated; D2 failed; arXiv fallback; M1 validation failure (all its items dropped); Q1 FDA quiet
    assert ss["totals"] == {"updated": 3, "no new items": 2, "failed": 1, "fallback": 1, "validation failure": 1}
    assert sum(ss["totals"].values()) == h["expected"]
    for dim in ("by_type", "by_jurisdiction_group"):
        for st in build.SOURCE_STATUSES:
            assert sum(row[st] for row in ss[dim].values()) == ss["totals"][st], (dim, st)
    assert ss["by_type"]["Official feed or page"]["updated"] == 1 and ss["by_type"]["Official feed or page"]["failed"] == 1
    assert ss["by_type"]["News search"] == {"updated": 1, "no new items": 1, "failed": 0, "fallback": 0,
                                            "validation failure": 0}
    assert ss["by_jurisdiction_group"]["United States"]["updated"] == 1
    assert ss["by_jurisdiction_group"]["United Kingdom"]["failed"] == 1
    assert ss["by_jurisdiction_group"]["Several regions"]["no new items"] == 1          # Q1: Germany + Japan
    # "global" splits by source type: a global body's own feed vs a journal / research / news source
    g = ss["by_jurisdiction_group"]
    assert g["Global bodies (WHO, OECD, IMDRF, HTA networks)"]["validation failure"] == 1                # M1
    assert g["Not jurisdiction-specific (journals, preprints, research, news)"]["updated"] == 2            # W1, QD
    assert "Global / multilateral" not in g
    # counts only: no source name anywhere in the published block
    import json as _j
    blob = _j.dumps(ss)
    for n in ("D1", "D2", "W1", "M1", "Q1", "QD", "arXiv"):
        assert f'"{n}"' not in blob


def test_source_status_on_page_and_build_json_and_validated():
    import json as _j
    items, o = _pipeline()
    h = _ss_health()
    docs = Path(tempfile.mkdtemp())
    saved = build.DOCS
    try:
        build.DOCS = docs
        build.render(items, [], ["D2: HTTP 500 [example.org]"], "08 Dec 2026 07:13 UTC", health=h, o=o)
        build.write_manifest(_sh_items(), h)
    finally:
        build.DOCS = saved
    page = build.read_rendered_pages(docs)
    m = _j.loads((docs / "build.json").read_text(encoding="utf-8"))
    assert m["source_status"]["totals"] == h["source_status"]["totals"]
    assert sum(m["source_status"]["totals"].values()) == m["sources_expected"]
    assert m["source_status"]["totals"]["failed"] == m["failed_sources"]
    assert m["source_status"]["totals"]["fallback"] == m["fallback_sources"]
    assert "Source status by type" in page and "Source status by jurisdiction group" in page
    assert ('<tr class="sst-tot"><th scope="row">All sources</th><td>3</td><td>2</td><td>1</td><td>1</td><td>1</td>'
            '<td>8</td></tr>') in page
    for n in ("D1", "W1", "M1", "QD"):
        assert f">{n}<" not in page
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items),
            "check_links": False, "docs_dir": str(docs)}
    codes = lambda hh, its=_sh_items(), html=page: {
        i.code for i in validate_build.run_validation(its, build.overview_stats(its), hh, meta, build,
                                                      rendered_html=html).issues}
    assert "B04_source_status_mismatch" not in codes(h)
    bad = _j.loads(_j.dumps(h))
    bad["source_status"]["totals"]["updated"] += 1
    assert "B04_source_status_mismatch" in codes(bad)
    assert "B04_source_status_mismatch" in codes(h, html=page.replace(
        '<th scope="row">All sources</th><td>3</td>', '<th scope="row">All sources</th><td>4</td>'))



# --- maturity display labels (2026-12-16): one display label shared by the filter, the item facet and the breakdown --
def _design_items():
    items, _o = _pipeline()
    base = next(i for i in items if i["layer"] == "clinical")
    extra = [("p1", "Preprint", "Deep learning triage of chest radiographs", None),
             ("p2", "Preprint", "Language model screening for sepsis", None),
             ("j1", "Journal study", "Machine learning prediction of readmission", None),
             ("j2", "Journal study", "A retrospective cohort study of AI alerts", None),
             ("j3", "Journal study", "AI model for stroke detection", "ev-j3"),
             ("j4", "Journal study", "Report: AI model for stroke detection", "ev-j3")]
    out = list(items)
    for n, et, title, cl in extra:
        d = dict(base, id=n, url=f"https://example.org/{n}", title=title, summary="", etype=et)
        if et == "Preprint":
            d.update(source="medRxiv", url=f"https://www.medrxiv.org/content/{n}")
        d.pop("maturity_lab", None)
        d.pop("maturity", None)
        for k in ("study_design", "design_tags", "design_source", "heor_subtype", "pubtype", "record_status"):
            d.pop(k, None)
        if cl:
            d["cluster_id"], d["is_primary"] = cl, (n == "j3")
        out.append(d)
    return out


def _render_items(items):
    import json as _j, re as _re
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        o = build.overview_stats(items)
        home, analysis = build.overview_html(items, None, o, [], "")
        build.render(items, [], [], "08 Dec 2026 07:13 UTC", home, health={"contributing": 1, "expected": 1,
                                                                             "failed": []}, o=o, analysis_extra=analysis)
        page = build.read_rendered_pages()
    finally:
        build.DOCS = saved
    sel = _re.search(r'<select id="fmat"[^>]*>(.*?)</select>', page, _re.S).group(1)
    opts = [o for o in _re.findall(r'<option value="([^"]*)">', sel) if o != "all"]
    page_items = _j.loads(_re.search(r"const ITEMS=(\[.*?\]);const TOPIC_LABELS", page, _re.S).group(1))
    return page, home, analysis, opts, page_items


def test_maturity_filter_options_and_counts_match_the_breakdown():
    import html as _h
    items = _design_items()
    page, home, analysis, opts, page_items = _render_items(items)
    rows = dict(build.clinical_design_breakdown(items))
    # 2.78: the preprints p1, p2 name no design; that they are preprints is their record status
    assert "Preprint, not peer-reviewed" not in rows and rows["Design not stated in title or summary"] == 4
    assert dict(build.clinical_record_status_breakdown(items))["Preprint (not peer-reviewed)"] == 2
    assert rows["Retrospective"] == 1                                                     # j2 names its design
    # every breakdown label (but Unknown) is a filter option, and every option is a display label
    assert {l for l in rows if l != "Unknown"} <= set(opts) <= set(build._design_display_order()), (rows, opts)
    assert opts == [l for l in build._design_display_order() if l in opts]                   # same order
    # the filter (i.design === option) on the Clinical stage selects exactly the events counted under that label
    for opt in opts:
        sel = [i for i in page_items if i["layer"] == "clinical" and i.get("design") == opt]
        assert build.event_count(sel) == rows.get(opt, 0), (opt, build.event_count(sel), rows.get(opt))
    # both reports of one event carry its label, so the filter keeps them together
    assert {i["design"] for i in page_items if i["id"] in ("j3", "j4")} == {"Design not stated in title or summary"}
    # stored values: "Discovery" stays; a study naming no design is stored not_stated / "Not stated" (2.74)
    p1 = next(i for i in items if i["id"] == "p1")
    assert p1["maturity_lab"] == "Discovery" and p1["design"] == "Design not stated in title or summary"
    assert p1["record_status"] == "preprint"
    j1 = next(i for i in items if i["id"] == "j1")
    assert (j1["maturity"], j1["maturity_lab"]) == ("not_stated", "Not stated")
    # the display label appears on Home and Analysis; "Discovery" appears in no rendered page
    assert '<span class="dsg-l">Preprint (not peer-reviewed)</span><span class="vh">: </span><span class="dsg-n">2</span>' \
        in analysis
    assert "4 of " in home and " with design not stated in title or summary" in home       # the strip (count only, 2026-12-19)
    for text in (page, home, analysis):
        assert "Discovery" not in text
    assert "maturity_lab" not in page                                   # the page ships the display label only


def test_figure5_highlights_only_nonzero_formal_cells_body_bars_grey_and_header_counts():
    import re as _re
    items, o = _pipeline()
    home, analysis = build.overview_html(items, None, o, [], "")
    tab = analysis.split("Activity, formal decisions and source coverage", 1)[1].split("</table>", 1)[0]
    assert 'class="dtab dtab-fit a6"' in tab
    for v in _re.findall(r'<td class="fd">(\d+)</td>', tab):
        assert int(v) > 0
    formal = [k for k, _l in build.A6_COLS if k in build.FORMAL_DECISIONS]
    n_formal_nonzero = sum(1 for k in build.DECISION_STAGES if k in o["decision_activity"]
                           for m in formal if o["decision_activity"][k][1].get(m, 0))
    assert tab.count('class="fd"') == n_formal_nonzero
    for name in ("Regulators", "HTA bodies", "Payers &amp; health systems"):
        if name in analysis:
            fig = analysis.split(f"</span> {name}", 1)[1].split("</figure>", 1)[0]
            assert "tf dec" not in fig, name                         # body panels in neutral grey
    page = _render_page()
    e, n = o["events_total"], len(items)
    assert f"· {e} <span class=\"dterm\"" in page and f">developments</span> ({n} items)</div>" in page
    assert f'data-kf="developments" data-v="{e}"><span class="kf-v">{e}</span>' in home   # same counts as the strip


# ---- 2026-12-16: separate pages, not_stated, coverage context, key figures, filters --------------------
import json
_SITE_HEALTH = {"contributing": 3, "expected": 9, "failed": {"a": "x"}, "fallback": ["b", "c"]}
_SITE_COV = [{"key": "us-fda", "sources": 2, "authorisations": "database", "guidance": "official feed", "hta": "n/a",
              "payer": "n/a"},
             {"key": "us-cms", "sources": 1, "authorisations": "n/a", "guidance": "not monitored", "hta": "not monitored",
              "payer": "database"},
             {"key": "uk-nice", "sources": 1, "authorisations": "n/a", "guidance": "official feed", "hta": "official feed",
              "payer": "news search only"},
             {"key": "de", "sources": 1, "authorisations": "news search only", "guidance": "not monitored",
              "hta": "feed only", "payer": "database"},
             {"key": "jp", "sources": 1, "authorisations": "not monitored", "guidance": "news search only",
              "hta": "not monitored", "payer": "not monitored"},
             {"key": "kr", "sources": 0, "authorisations": "not monitored", "guidance": "not monitored",
              "hta": "not monitored", "payer": "not monitored"},
             {"key": "global", "sources": 1, "authorisations": "not monitored", "guidance": "official feed",
              "hta": "official feed", "payer": "n/a"}]


def _render_site(health=_SITE_HEALTH, cov=_SITE_COV, fresh=False):
    items, o = _pipeline()
    if fresh:                          # every item dated today, so the Featured slots and Latest fill
        for i in items:
            i["date"] = build.datetime.now(build.timezone.utc).date().isoformat()
        o = build.overview_stats(items)
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        home, analysis = build.overview_html(items, None, o, [], "", cov_summary=cov, health=health)
        build.render(items, [], [], "16 Dec 2026 07:13 UTC", home, "", "", health=health, o=o, analysis_extra=analysis,
                     built_iso="2026-12-16T07:13:00Z",
                     n_jurisdictions=build.coverage_jurisdiction_count(cov) if cov else None)
        pages = {fn: (build.DOCS / fn).read_text(encoding="utf-8") for _t, fn, _l in build.SITE_PAGES}
        return items, o, pages, build.read_rendered_pages()
    finally:
        build.DOCS = saved


def test_five_separate_pages_each_with_only_its_own_view_shared_header_and_footer():
    import re as _re
    items, o, pages, joined = _render_site(fresh=True)
    assert [fn for _t, fn, _l in build.SITE_PAGES] == ["index.html", "analysis.html", "evidence.html", "methods.html",
                                                       "about.html"]
    own = {"index.html": "How featured items are chosen", "evidence.html": "Topic streams",
           "analysis.html": "Study design and clinical areas", "methods.html": "Methodological summary",
           "about.html": "Different decisions, different bodies"}
    for tab, fn, lbl in build.SITE_PAGES:
        pg = pages[fn]
        assert _re.findall(r'id="view-(\w+)" class="view', pg) == [tab], fn          # only its own view
        for other, text in own.items():                                                # no other page's content
            assert (text in pg) == (other == fn), (fn, text)
        assert pg.count('aria-current="page"') == 1 and f'href="{fn}" data-tab="{tab}" aria-current="page"' in pg
        assert pg.count("Cite as: Sarmah A.") == 1 and "Cite as:" in pg.split('<footer class="pagefoot">', 1)[1]
        assert '<header class="mh">' in pg and '<footer class="pagefoot">' in pg and "data-goto=" not in pg
        assert ("const ITEMS=" in pg) == (fn == "evidence.html")
        pre = build.FIG_PREFIX[tab]
        nums = [int(n) for n in _re.findall(r'<span class="fig-n">Figure ' + pre + r'(\d+)\.</span>', pg)]
        assert nums == list(range(1, len(nums) + 1)), (fn, nums)                       # numbering restarts per page
        assert len(_re.findall(r'<span class="fig-n">Figure ', pg)) == len(nums), fn   # every figure prefixed
        assert build.FIG_NUM not in pg
    assert f'<span class="fig-n">Figure A1.</span>' in pages["analysis.html"]          # numbering starts at 1
    assert '<span class="fig-n">Figure' not in pages["index.html"]                     # the Briefing has no figure
    # old single-page anchors and ?topic= links move to the page that now holds them
    m = _re.search(r"var M=(\{.*?\});", pages["index.html"])
    amap = json.loads(m.group(1))
    assert amap["trust"] == "methods.html#validation" and amap["ranking"] == "methods.html#ranking"
    assert amap["view-feed"] == amap["feed"] == "evidence.html" and amap["about"] == "about.html"
    assert amap["analysis"] == "analysis.html" and amap["sources"] == "methods.html"
    assert "location.replace('evidence.html'+s)" in pages["index.html"]
    assert not any(v.startswith("index.html") for v in amap.values())
    # the Briefing links into the other pages; RSS, CSV / JSON and the coverage page are linked as before
    assert 'href="evidence.html?layer=clinical" data-layer="clinical"' in pages["index.html"]
    assert 'href="methods.html#validation"' in pages["index.html"]
    for pg in pages.values():
        for href in ("feed.xml", "data/feed-latest.csv", "data/feed-latest.json", "coverage.html"):
            assert f'href="{href}"' in pg
    # the daily workflow publishes all five pages
    wf = (_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
    add = next(l for l in wf.splitlines() if "git add docs/index.html" in l)
    for _t, fn, _l in build.SITE_PAGES:
        assert f"docs/{fn}" in add, fn


def test_study_design_not_stated_is_a_stored_value_in_items_exports_and_history():
    import csv as _csv, io as _io
    assert build.TAXONOMY_VERSION in ("2.74", "2.75", "2.76", "2.77", "2.78", "2.79", "2.80", "2.81", "2.82", "2.83", "2.84", "2.85", "2.86", "2.87")
    plain = {"layer": "clinical", "id": "p", "etype": "Journal study", "title": "AI model for sepsis alerts",
             "summary": "", "url": "https://x.org/p", "source": "X", "date": "2026-12-15", "tier": "daily", "topics": []}
    assert build.evidence_maturity(plain) == ("not_stated", "Not stated")
    assert build.evidence_maturity(dict(plain, title="A prospective study of AI alerts")) == (2, "Prospective")
    assert "Not stated" in validate_build._MATURITY_VOCAB and "Not stated" in build.DESIGN_ORDER
    it = dict(plain)
    it["maturity"], it["maturity_lab"] = build.evidence_maturity(it)
    assert build.item_classification(it)["maturity"] == "not_stated"                  # detection-log snapshot
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.write_export([it])
        exp = json.loads((build.DOCS / "data" / "feed-latest.json").read_text(encoding="utf-8"))
        assert exp["items"][0]["evidence_maturity"] == "not_stated" and exp["taxonomy_version"] == build.TAXONOMY_VERSION
        rows = list(_csv.DictReader(_io.StringIO((build.DOCS / "data" / "feed-latest.csv").read_text(encoding="utf-8-sig"))))
        assert rows[0]["evidence_maturity"] == "not_stated"
    finally:
        build.DOCS = saved
    build.private_put = lambda *a, **k: True
    row, _ = build.log_history([it], [], token=None)
    assert row["clinical_designs"] == {"Not stated": 1}
    assert "not_stated" in (_ROOT / "TAXONOMY.md").read_text(encoding="utf-8")
    assert "not_stated" in (_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def test_a6_source_coverage_row_counts_official_feeds_per_formal_decision_column():
    # one denominator: the jurisdictions coverage_jurisdiction_count counts (US / UK sub-rows once, no global row,
    # at least one source): us, uk, de, jp = 4
    import re as _re
    assert build.coverage_jurisdiction_count(_SITE_COV) == 4
    assert build.coverage_official_count(_SITE_COV, "hta") == 1          # global and feed only left out
    assert build.coverage_official_count(_SITE_COV, "payer") == 2        # us once, de
    assert build.coverage_official_count(_SITE_COV, "authorisations") == 1
    items, o = _pipeline()
    _home, analysis = build.overview_html(items, None, o, [], "", cov_summary=_SITE_COV)
    fig = analysis.split("Activity, formal decisions and source coverage", 1)[1].split("</figure>", 1)[0]
    row = fig.split('<tr class="covrow">', 1)[1].split("</tr>", 1)[0]
    assert "Source coverage (official feed or database, of 4 jurisdictions or groups)" in row
    cells = _re.findall(r"<td(?: data-cov=\"(\w+)\")?>([^<]*)</td>", row)
    assert [k for k, _v in cells] == [""] + [k if k in build.A6_COVERAGE else "" for k, _l in build.A6_COLS]
    for k, v in cells:
        assert v == (str(build.coverage_official_count(_SITE_COV, build.A6_COVERAGE[k])) if k else "\u2014"), (k, v)
    assert fig.count(build.ZERO_FOOTNOTE) == 1 and fig.index("</table>") < fig.index(build.ZERO_FOOTNOTE)
    for want in ("Activity: developments by domain", "Formal decisions:", "Source coverage:"):   # the three concepts
        assert want in fig.split("</figcaption>", 1)[1].split("<table", 1)[0], want
    # without a coverage summary there is no coverage row
    _home, bare = build.overview_html(items, None, o, [], "")
    assert 'class="covrow"' not in bare
    for absent in ("No regulator activity", "No HTA body activity", "none today", "No HTA or value evidence"):
        assert absent not in analysis


def test_briefing_key_figure_strip_and_build_status_line():
    import re as _re
    items, o, pages, joined = _render_site()
    home = pages["index.html"]
    kf = home.split('<ul class="kf"', 1)[1].split("</ul>", 1)[0]
    got = dict(_re.findall(r'data-kf="(\w+)" data-v="(\d+)"', kf))
    want = {k: v for k, _l, v, _s in build.key_figures(items, o)}
    assert {k: int(v) for k, v in got.items()} == want
    assert list(got) == [k for k, _l in build.KEY_FIGURES]
    assert want["developments"] == o["events_total"] and f'{len(items)} items' in kf
    assert want["formal_hta_recommendation"] == o["materiality"].get("formal_hta_recommendation", 0)
    for k_, lbl_ in (("formal_regulatory_decision", "regulatory decisions detected"),
                     ("formal_hta_recommendation", "HTA recommendations detected")):
        # 2026-12-17: a zero cell reads "<name>: none identified in monitored records", a non-zero one the count and label
        assert (f'<span class="kf-l">{lbl_}</span>' in kf if want[k_] else
                f'<span class="kf-l">{build.KEY_FIGURE_NAME[k_]}:</span> <span class="kf-z">'
                f'{build.NONE_IDENTIFIED}</span>' in kf), k_
    assert home.index('<ul class="kf"') < home.index('<div class="dsbar"')                  # above the domain stack
    assert '<span class="dterm" tabindex="0" aria-describedby="def-dev"' in kf and 'id="kf-def"' not in home
    assert build.DEVELOPMENTS_DEF in _html_unescape(home)
    assert ".kf-v{display:block;font:600 30px/1.1 var(--serif)" in build.CSS                  # serif numbers
    # the status line reads the counts build.json records
    c = build.build_status_counts(_SITE_HEALTH)
    assert c == {"failed": 1, "fallback": 2, "sources": 9}
    _items2, _o2, pages, _j2 = _render_site()
    for fn, pg in pages.items():
        foot = _html_unescape(pg.split('<footer class="pagefoot">', 1)[1])
        assert "Publication checks: passed · Source retrieval: partial (1 of 9 failed)" in foot, fn     # 2026-12-17
        assert "build validated" not in foot.lower(), fn
        assert "· 1 source failed retrieval · 2 served from fallback · " in foot, fn
        assert foot.split("</details>")[0].endswith(" · 9 sources. 1 source failed retrieval."), fn   # count only
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.write_manifest(items, dict(_SITE_HEALTH))
        m = json.loads((build.DOCS / "build.json").read_text(encoding="utf-8"))
    finally:
        build.DOCS = saved
    assert (m["errored_sources"], m["fallback_sources"], m["sources_expected"]) == (1, 2, 9)


def _html_unescape(t):
    import html as _h
    return _h.unescape(t)


def test_evidence_filters_show_removable_chips_live_count_reset_and_a_named_empty_state():
    items, o, pages, joined = _render_site()
    ev = pages["evidence.html"]
    assert 'id="activef"' in ev and 'id="freset"' in ev and ">Reset</button>" in ev
    assert 'id="freset"' in ev and 'id="freset" style' not in ev                           # visible
    # one count line (2026-12-19): the live region repeats the results heading for screen readers, no "x of y items"
    e_all = o.get("events_total", len(items))
    iw = f" ({len(items)} items)" if len(items) != e_all else ""
    assert (f'role="status" aria-live="polite"><span class="vh">{e_all} '
            f'{"development" if e_all == 1 else "developments"}{iw} match</span></span>') in ev
    assert f"of {len(items)} items" not in ev.split('id="ev-search"', 1)[1].split("</section>", 1)[0]
    # the validator reads the new count line (R01) and finds nothing to report
    import validate_build as _vb
    _codes = lambda h: {(i.code, i.title) for i in _vb.run_validation(items, o, _SITE_HEALTH, {"check_links": False},
                                                                      build, rendered_html=h).issues}
    assert not {c for c in _codes(joined) if c[0] in ("R00_parse", "R01_item_count")}
    _bad = joined.replace(f'<span class="vh">{e_all} ', f'<span class="vh">{e_all + 5} ', 1) if iw == "" else \
        joined.replace(iw + " match</span>", f" ({len(items) + 5} items) match</span>", 1)
    assert ("R01_item_count", "Rendered result count count ≠ feed size") in _codes(_bad)
    assert '<details class="moref"><summary>More filters</summary>' in ev
    js = build.JS
    assert "data-clear=" in js and "aria-label=\"Remove filter" in js                       # removable chips
    assert "<b>${list.length}</b> of ${ITEMS.length} items" not in js and "${nev} ${dw}${iw} match" in js  # live count
    assert "items match ${named.join(' · ')}" in js and "data-reset>Reset all filters" in js  # named empty state
    for k in ("region", "stype", "mat", "matl", "dwin", "strength", "relevance", "modality", "layer", "topic", "q"):
        assert k + ":" in js.split("const FNAME=", 1)[1].split("};", 1)[0], k
    assert "p.get('layer')" in js and "p.get('q')" in js and "p.get('topic')" in js         # links from other pages
    assert "Nothing matches" not in js and "infrequent" not in js


def test_validator_checks_pages_key_figures_and_status_line():
    items, o, pages, joined = _render_site()
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items),
            "check_links": False}
    run = lambda h, health=_SITE_HEALTH: {i.code for i in validate_build.run_validation(
        items, o, health, dict(meta), build, rendered_html=h).issues}
    base = run(joined)
    assert not {c for c in base if c.startswith(("P01", "R05", "R06"))}, base
    # a page that carries another page's view
    assert "P01_page_views" in run(joined.replace('<div id="view-about" class="view on">',
                                                  '<div id="view-about" class="view on"><div id="view-feed" class="view">'))
    # the cite-as line twice on one page
    assert "P01_cite_once" in run(joined.replace('<h2 class="sec-h">What it is, and is not</h2>',
                                                 '<p>Cite as: x</p><h2 class="sec-h">What it is, and is not</h2>'))
    # a key figure that disagrees with the data
    k = build.key_figures(items, o)[1]
    assert "R05_key_figure" in run(joined.replace(f'data-kf="clinical" data-v="{k[2]}"',
                                                  f'data-kf="clinical" data-v="{k[2] + 7}"'))
    # 2026-12-17: a cell that states one count and shows another
    assert "R05_key_figure" in run(joined.replace(f'data-kf="clinical" data-v="{k[2]}"><span class="kf-v">{k[2]}<',
                                                  f'data-kf="clinical" data-v="{k[2]}"><span class="kf-v">{k[2] + 1}<'))
    # the status line against other source counts
    assert "R06_status_line" in run(joined, health=dict(_SITE_HEALTH, expected=10))



def test_jurisdiction_denominator_is_the_same_on_every_page():
    """The formal-decision coverage lines, the Methods reach line and the coverage page all use
    coverage_jurisdiction_count."""
    import re as _re
    items, o, pages, joined = _render_site()
    n = build.coverage_jurisdiction_count(_SITE_COV)
    an = _html_unescape(pages["analysis.html"])
    dens = {int(x) for x in _re.findall(r"in \d+ of (\d+) jurisdictions or groups|official feed or database, of (\d+) "
                                        r"jurisdictions or groups", an) for x in x if x}
    assert dens == {n}, dens
    assert f"across {n} jurisdictions or groups" in _html_unescape(pages["methods.html"])
    page, _docs, _rows, summary = _cov_write()
    assert f"· {build.coverage_jurisdiction_count(summary)} jurisdictions or groups with at least one source" \
        in _html_unescape(page)
    for cat in ("authorisations", "guidance", "hta", "payer"):
        assert 0 <= build.coverage_official_count(summary, cat) <= build.coverage_jurisdiction_count(summary)


def test_coverage_table_scrolls_inside_its_container_on_narrow_screens():
    page, *_ = _cov_write()
    assert '<div class="covscroll" role="region"' in page and 'tabindex="0"><table class="cov">' in page
    assert "</table></div>" in page
    assert ".covscroll{overflow-x:auto;max-width:100%" in page and "min-width:640px" in page


def _html_escape(x):
    import html as _h
    return _h.escape(x)


def _parse_units(txt):
    """'14 · 19 items' or '14' -> (14, 19) / (14, 14)."""
    import re as _re
    m = _re.match(r"\s*(\d+)(?: developments?)?(?:\s*\u00b7\s*(\d+) items)?\s*$", txt)   # the text layer adds the unit
    assert m, txt
    return int(m.group(1)), int(m.group(2) or m.group(1))


def _text(fragment):
    import re as _re
    return _html_unescape(_re.sub(r"<[^>]+>", "", fragment))


def _render_units_site(items):
    o = build.overview_stats(items)
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        home, analysis = build.overview_html(items, None, o, [], "", health=_SITE_HEALTH)
        build.render(items, [], [], "16 Dec 2026 07:13 UTC", home, "", "", health=_SITE_HEALTH, o=o,
                     analysis_extra=analysis, built_iso="2026-12-16T07:13:00Z")
        return o, {fn: (build.DOCS / fn).read_text(encoding="utf-8") for _t, fn, _l in build.SITE_PAGES}
    finally:
        build.DOCS = saved


def test_counting_units_agree_on_every_page_for_every_domain():
    """Every domain count shows developments first and items in small text where they differ, and every place agrees:
    the Evidence chips, the Briefing and Analysis domain figures, the tab label, the key figures and topic library."""
    import re as _re
    items = build.assign_event_clusters(_ev_items(_MHRA_EVENT))
    items += [it for it in _pipeline()[0] if it["layer"] != "regulation"]
    for i in items:
        i.setdefault("tier", "daily"); i.setdefault("topics", []); i.setdefault("summary", "")
    o, pages = _render_units_site(items)
    assert o["layer_events"]["regulation"] < o["layers"]["regulation"]          # the fixture groups reports
    for k in build.LAYERS:
        want = (o["layer_events"][k], o["layers"][k])
        chip = _re.search(r'class="dchip cat" data-layer="' + k + r'"[^>]*>.*?<span class="n">(.*?)</span></button>',
                          pages["evidence.html"], _re.S)
        assert _parse_units(_text(chip.group(1))) == want, (k, "chip")
        leg = _re.search(r'<a class="dsl" aria-label="[^"]*" href="evidence.html\?layer=' + k + r'" data-layer="' + k
                         + r'" data-items="(\d+)">.*?<b data-events="(\d+)">(\d+)</b>', pages["index.html"], _re.S)
        assert (int(leg.group(2)), int(leg.group(1))) == want and int(leg.group(3)) == want[0], (k, "legend")
        for fn in ("analysis.html",):
            bar = _re.search(r'data-layer="' + k + r'" data-items="(\d+)">.*?data-events="(\d+)">(.*?)</span></a>',
                             pages[fn], _re.S)
            assert (int(bar.group(2)), int(bar.group(1))) == want, (k, fn)
            shown = _re.sub(r'<span class="vh">.*?</span>', "", bar.group(3))        # the text-layer words
            shown = _re.sub(r"<small>(\d+) items</small>.*", lambda m_: " \u00b7 " + m_.group(1) + " items", shown,
                            flags=_re.S)
            assert _parse_units(_text(shown)) == want, (k, fn, "label")
    tab = _re.search(r'Evidence <span class="tabcount">(.*?)</span></a>', pages["index.html"]).group(1)
    assert tab == f'({o["events_total"]})'                    # the tab shows developments only: "Evidence (N)"
    for fn in ("evidence.html", "analysis.html", "methods.html", "about.html"):
        assert f'Evidence <span class="tabcount">{tab}</span></a>' in pages[fn], fn
    allc = _re.search(r'data-layer="all"[^>]*>All <span class="n">(.*?)</span></button>', pages["evidence.html"],
                      _re.S)
    assert _parse_units(_text(allc.group(1))) == (o["events_total"], len(items))
    kf = {k: (v, s) for k, _l, v, s in build.key_figures(items, o)}
    assert kf["developments"] == (o["events_total"], f"{len(items)} items")
    assert kf["clinical"][0] == o["layer_events"]["clinical"]
    ev, n = build._topic_events(items), build._topic_counts(items)
    lib = build.topic_library_html(items)
    for t in build.TOPICS:
        e_, n_ = ev[t["slug"]], n[t["slug"]]
        exp = build.units_html(e_, n_, "ni") if n_ else build.NONE_SHORT    # 2026-12-17: a zero reads as none identified
        assert f'<span class="tpc-n">{exp}</span>' in lib.split(f'data-topic="{t["slug"]}"', 1)[1][:400], t["slug"]
    import validate_build
    _ok = lambda h: [i.code for i in validate_build.run_validation(
        items, o, {"contributing": 1, "expected": 1, "failed": []}, {"check_links": False, "html": h}, build).issues
        if i.code.startswith("R07")]
    assert _ok("\n".join(pages.values())) == []


def test_validator_catches_a_domain_chip_that_disagrees():
    def m(it):
        o = build.overview_stats(it)
        return _render_html(it, o) + ('<button type="button" class="dchip cat" data-layer="regulation" data-label="R">'
                                      'Regulatory <span class="n">9<span class="ni"> \u00b7 9 items</span></span>'
                                      '</button>')
    assert "R07_domain_units" in _codes_after(m)
    assert "R07_domain_units" not in _codes_after(lambda it: None)


def test_counts_toggle_beside_the_title_on_briefing_analysis_and_evidence_only():
    import re as _re
    _items, _o, pages, _j = _render_site()
    line = ("Developments: distinct developments after grouping reports of the same event \u00b7 Items: individual "
            "source documents \u00b7 Mentions: term matches in titles and metadata \u00b7 Sources: monitored feeds, "
            "databases and searches.")
    assert build.UNITS_LEGEND == line
    want = [build.DEVELOPMENTS_DEF, "Items: individual source documents.", "Mentions: term matches in titles and metadata.",
            "Sources: monitored feeds, databases and searches.",
            "Detected: found in monitored sources; a zero is not proof that none exist."]
    for fn in ("index.html", "analysis.html", "evidence.html"):
        main = pages[fn].split('<main id="main"', 1)[1].split("</main>", 1)[0]
        tg = _re.findall(r'<details class="howto" id="how-counts"><summary><span class="howto-i" aria-hidden="true">\u24d8</span> '
                         r'How to read the counts</summary><div class="howto-b"><ul>(.*?)</ul></div></details>', main)
        assert len(tg) == 1, fn
        lines = [_html_unescape(x) for x in _re.findall(r"<li>([^<]*)</li>", tg[0])]
        assert lines == want + ([build.BODY_PANEL_NOTE, build.ANALYSIS_SCOPE_NOTE] if fn == "analysis.html" else []), fn
        top = main.split('<div class="ptop">', 1)[1]
        assert top.index("How to read the counts") < top.index("</div>") + 400, fn       # beside the title / dateline
        assert 'class="units"' not in pages[fn] and 'class="caveat"' not in main, fn
    assert "Shows where attention is moving, not the whole market." == build.ANALYSIS_SCOPE_NOTE
    for fn in ("methods.html", "about.html"):
        assert "How to read the counts" not in pages[fn], fn
    css = build.CSS
    assert ".howto>summary:focus-visible{outline:2px solid var(--focus)" in css


def test_developments_has_a_definition_on_hover_and_focus_where_it_labels_a_number():
    import re as _re
    items, o, pages, _j = _render_site()
    term = r'<span class="dterm" tabindex="0" aria-describedby="def-dev" data-def="([^"]+)">developments?</span>'
    for fn, pg in pages.items():
        hdr = pg.split('<header class="mh">', 1)[1].split("</header>", 1)[0]
        assert _re.search(r"\d+ " + term + r" \(\d+ items\)", hdr), fn                       # the header count
        assert pg.count('id="def-dev"') == 1, fn                                             # one description
        for d in _re.findall(term, pg):
            assert _html_unescape(d) == build.DEVELOPMENTS_DEF
    assert _re.search(r'<span class="kf-l">' + term, pages["index.html"])                 # the strip
    assert _re.search(r'<span id="res-n">\d+</span> ' + term + r'<span id="res-i">(?: \(\d+ items\))?</span> match',
                      pages["evidence.html"])
    _a1 = pages["analysis.html"].split("Figure A1.", 1)[1].split("</figure>", 1)[0]
    assert _re.search(r'<div class="fig-s">' + term + ";",
                      _a1)                                                                    # A1
    css = build.CSS
    assert ".dterm:hover::after,.dterm:focus::after{content:attr(data-def)" in css
    assert ".dterm:focus-visible{outline:2px solid var(--focus)" in css


def test_figure_ids_are_page_prefixed_and_unique_site_wide():
    import re as _re
    _items, _o, pages, joined = _render_site()
    ids = _re.findall(r'<figure class="fig" id="([^"]+)"', joined)
    assert len(ids) == len(set(ids)) == joined.count('<figure class="fig"')
    caps = _re.findall(r'<span class="fig-n">Figure ([A-Z]+\d+)\.</span>', joined)
    assert len(caps) == len(set(caps)) == len(ids)
    for tab, fn, _l in build.SITE_PAGES:
        for c in _re.findall(r'<span class="fig-n">Figure ([A-Z]+)\d+\.</span>', pages[fn]):
            assert c == build.FIG_PREFIX[tab], (fn, c)
    assert 'id="fig-a1"' in pages["analysis.html"] and '<figure' not in pages["index.html"]
    assert not _re.search(r"Figure \d", _text(joined))                                # no bare numbers left


def test_trend_lines_lead_with_absolute_counts():
    line = build.trend_line("scribe", 6, 1.0)
    sep = ' <span class="tsep">|</span> '
    assert line == f'<b>scribe</b>: 6 mentions{sep}baseline 1.0{sep}<span class="tpct">+500%</span>'
    assert build.trend_line("scribe", 1, 2.0).endswith(f': 1 mention{sep}baseline 2.0{sep}<span class="tpct">\u221250%</span>')
    assert _text(line) == "scribe: 6 mentions | baseline 1.0 | +500%"
    assert ".tpct{font-size:.85em;color:var(--mute)}" in build.CSS                     # visually secondary
    src = (_ROOT / "build.py").read_text(encoding="utf-8")
    assert "mentions elevated" not in src and 'class="tmcard"' not in src


def _toc(page, cls="toc antabs", label="Analysis sections"):
    import re as _re
    nav = _re.search(r'<nav class="' + cls + r'" aria-label="' + label + r'"><p class="toc-h">On this page</p><ul>(.*?)</ul></nav>',
                     page, _re.S).group(1)
    out = []
    for a, attrs, inner in _re.findall(r'<a (?:class="hs" )?href="#([\w-]+)"([^>]*)>(.*?)</a>', nav):
        # the short label is CSS-generated from data-s; the text layer holds the full label once
        m = _re.match(r'<span class="toc-f">([^<]+)</span>$', inner)
        s = _re.search(r'data-s="([^"]+)"', attrs)
        out.append((a, m.group(1), s.group(1)) if (m and s) else (a, inner, inner))
    return out


def test_analysis_section_tabs_point_to_panels_on_the_page():
    _items, _o, pages, _j = _render_site()
    an = pages["analysis.html"]
    assert _toc(an) == [(a, l, sh) for a, l, _t, _q, sh in build.ANALYSIS_SECTIONS]
    assert [a for a, _l, _s in _toc(an)] == ["overview", "evidence-generation", "institutional-assessment",
                                             "routes-to-adoption", "over-time"]
    assert [l for _a, l, _s in _toc(an)] == ["Overview", "Evidence generation", "Institutional assessment",
                                             "Routes to adoption", "Over time"]
    assert [sh for _a, _l, sh in _toc(an)] == ["Overview", "Evidence generation", "Assessment", "Adoption", "Over time"]
    for a, _l, _s in _toc(an):
        assert an.count(f'id="{a}"') == 1, a
    assert an.index("<h1") < an.index('class="toc antabs"') < an.index('id="overview"')
    for fn in ("index.html", "evidence.html", "methods.html", "about.html"):
        assert 'class="toc' not in pages[fn], fn
    # sticky at 900 px and wider; a horizontal tab row below
    css = build.CSS
    assert ".toc{position:sticky;" in css and "@media(max-width:899px)" in css
    mob = css.split("@media(max-width:899px){", 1)[1]
    assert ".toc{position:static;" in mob and ".toc a.hs::after{content:attr(data-s)}" in mob
    assert ".antabs.js ul{flex-wrap:nowrap;overflow-x:auto;" in mob and ".antabs.js a.on{border-bottom-color:var(--accent)" in mob


def test_analysis_panels_are_a_tablist_with_a_hash_per_section_and_render_in_order_without_js():
    import re as _re
    _items, _o, pages, _j = _render_site()
    an = pages["analysis.html"]
    # without JavaScript: every section is in the page, in order, none hidden; no tab roles in the static HTML
    ids = [a for a, *_r in build.ANALYSIS_SECTIONS]
    pos = [an.index(f'<section class="psec" id="{a}">') for a in ids]
    assert pos == sorted(pos)
    assert " hidden" not in an.split('<div class="tocmain">', 1)[1].split("</main>", 1)[0].split("<script", 1)[0]
    assert 'role="tab' not in an.split("</head>", 1)[1].split("<script", 1)[0]
    # each panel but the last ends with "Next: {section} →"
    for i, a in enumerate(ids):
        sec = an.split(f'id="{a}"', 1)[1].split("</section>", 1)[0]
        nxt = _re.findall(r'<p class="nextsec"><a class="nextsec-a" href="#([\w-]+)">Next: ([^<]+) →</a></p>$', sec)
        if i + 1 < len(ids):
            assert nxt == [(ids[i + 1], build.ANALYSIS_SECTIONS[i + 1][1])], a
        else:
            assert nxt == [], a
    # the script: tablist roles, aria-selected, arrow keys, one panel visible, a hash per panel, back button
    for want in ("ul.setAttribute('role','tablist')", "a.setAttribute('role','tab')", "setAttribute('role','tabpanel')",
                 "a.setAttribute('aria-selected',on?'true':'false')", "panels[i].hidden=!on",
                 "ArrowRight:i+1", "ArrowLeft:i-1", "Home:0", "history.pushState(null,'','#'+id)",
                 "window.addEventListener('popstate',arrive)", "a.tabIndex=on?0:-1", "let k=ids.indexOf(id);if(k<0)k=0;"):
        assert want in an, want
    assert ".psec[hidden]{display:none}" in build.CSS


def test_methods_is_a_one_open_accordion_with_six_sections_expanded_without_js():
    import re as _re
    _items, _o, pages, _j = _render_site()
    me = pages["methods.html"]
    acc = _re.findall(r'<details class="acc" id="([\w-]+)" open><summary><h2 class="acc-h">([^<]+)</h2>'
                      r'<span class="acc-d">([^<]+)</span><span class="acc-i" aria-hidden="true"></span></summary>', me)
    assert acc == list(build.METHODS_SECTIONS)
    assert [(i, t, d) for i, t, d in acc] == [
        ("sources", "Sources", "Coverage, collection frequency and data handling"),
        ("classification", "Classification", "Taxonomy, grouping and item types"),
        ("ranking", "Ranking", "Prioritisation rules"),
        ("validation", "Validation", "Accuracy, quality checks and build health"),
        ("limitations", "Limitations", "Coverage gaps, uncertainty and known biases"),
        ("questions", "Questions", "Frequently asked methodology questions")]
    # without JavaScript every section is open (the static HTML); the script collapses all, opens the hash's one
    for want in ("acc.forEach(d=>{d.open=false;", "const only=d=>acc.forEach(x=>{if(x!==d)x.open=false;});",
                 "d.open=true;only(d);el.scrollIntoView();", "window.addEventListener('hashchange',arrive)"):
        assert want in me, want
    # one reading column, no side contents, open state styling: light grey, burgundy +/-, hairline, no shadow
    assert '<div class="pg mcol">' in me and 'class="toc' not in me
    css = build.CSS
    assert ".mcol{max-width:700px}" in css
    assert ".acc[open]>summary,.acc[open]>.acc-b{background:var(--bg-soft)}" in css
    assert ".acc[open]>summary{border-bottom:1px solid var(--line)}" in css
    assert "color:var(--accent-ink)" in css.split(".acc-i{", 1)[1].split("}", 1)[0]
    assert '.acc-i::before{content:"+"}' in css and '.acc[open] .acc-i::before{content:"\\2212"}' in css
    assert "shadow" not in css.split("/* Methods: summary box", 1)[1].split("/* About */", 1)[0]
    assert ".acc>summary:focus-visible{outline:2px solid var(--accent)" in css
    # old Methods anchors open the section that holds that content
    a = json.loads(_re.search(r"var A=(\{.*?\});", me).group(1))
    assert a == build.METHODS_ALIASES
    for old in ("trust-how", "trust", "build-health", "an-reliability"):
        assert a[old] == "validation", old
    for new in set(a.values()):
        assert f'<details class="acc" id="{new}"' in me, new
    # sections hold the regrouped wording
    src = me.split('id="sources"', 1)[1].split('id="classification"', 1)[0]
    for want in (">What we monitor</h3>", ">Coverage and cadence</h3>", ">Privacy and technical details</h3>",
                 'href="coverage.html"'):
        assert want in src, want
    assert _re.findall(r"<li><b>(\w+)\.</b>", src.split('<ol class="steps5">', 1)[1].split("</ol>", 1)[0]) == [
        "Collect", "Group", "Classify", "Rank", "Validate"]
    cl = me.split('id="classification"', 1)[1].split('id="ranking"', 1)[0]
    for want in (">Grouping</h3>", ">Domains</h3>", ">Item type</h3>", "Design not stated in title or summary"):
        assert want in cl, want
    rk = me.split('id="ranking"', 1)[1].split('id="validation"', 1)[0]
    assert "<summary>Full ranking rules</summary>" in rk
    va = me.split('id="validation"', 1)[1].split('id="limitations"', 1)[0]
    assert (va.index("Publication checks.") < va.index("About the accuracy figure")
            < va.index("A small sample: treat the figure as indicative, not precise.") < va.index("Figure M1."))
    li = me.split('id="limitations"', 1)[1].split('id="questions"', 1)[0]
    for want in ("English-language bias.", "Reliance on news search.", "Titles, metadata and abstracts only.",
                 "Uneven depth by jurisdiction."):
        assert want in li, want
    assert 'href="coverage.html"' in li.split("Uneven depth by jurisdiction.", 1)[1].split("</li>", 1)[0]
    qu = me.split('id="questions"', 1)[1]
    assert qu.split("</details></div></div>", 1)[0].count('<details class="faqi">') == 6


def test_methods_summary_box_has_four_lines_and_accuracy_is_shown_with_its_ci_everywhere():
    import re as _re
    _items, _o, pages, _j = _render_site()
    me = pages["methods.html"]
    box = me.split('<section class="msum"', 1)[1].split("</section>", 1)[0]
    assert '<p class="sec-l" id="msum-h">Methodological summary</p>' in box     # shown in capitals by .sec-l
    lines = [_html_unescape(x) for x in _re.findall(r"<li>([^<]+)</li>", box)]
    st = build.fresh_accuracy_stats()
    assert lines[0] == (f"Classification accuracy: {build.accuracy_ci_text(st)}." if st
                        else "Classification accuracy: not yet measured.")
    if build.fresh_materiality_line().startswith("Not yet"):
        assert lines[1] == "Decision-identification accuracy: not yet measured."
    assert lines[2:] == ["Classification: rule-based; no language model.", "Evidence appraisal: not performed."]
    assert me.index('class="msum"') < me.index('class="accs"')                   # above the sections, always open
    assert build.month_year("2026-09-14") == "September 2026"
    assert build.accuracy_ci_text({"pct": 72, "lo": 52, "hi": 86, "n": 25, "date": "2026-09-14", "taxonomy": "2.59"}) == \
        ("72% (95% CI 52\u201386%; n = 25; September 2026; measured on taxonomy 2.59 (current "
         f"{build.TAXONOMY_VERSION}; later changes in Corrections))")
    # every page that quotes the accuracy percentage gives the interval with it
    if st:
        for fn, pg in pages.items():
            body = _text(pg.split("<body", 1)[1].split("<script", 1)[0])
            for m in _re.finditer(rf"\b{st['pct']}%", body):
                assert "95% CI" in body[m.start():m.start() + 30] or "95%" in body[max(0, m.start() - 40):m.start()], \
                    (fn, body[m.start() - 40:m.start() + 40])


def test_validation_states_only_the_recorded_facts_about_the_accuracy_figure():
    import re as _re
    import glob as _g
    import run_precision as rp
    _t, _r = _g.glob(str(_ROOT / "review_template*.json")), rp._load(str(_ROOT / "classification_gold_rolling.json")) or []
    f = build.accuracy_facts(_t, _r)
    st = build.fresh_accuracy_stats(_t, _r)
    assert (f is None) == (st is None)
    if f:
        assert (f["n"], f["lo"], f["hi"], f["date"]) == (st["n"], st["lo"], st["hi"], st["date"])
        assert round(100 * f["k"] / f["n"]) == st["pct"]
    fake = {"n": 25, "k": 18, "lo": 52, "hi": 86, "date": "2026-09-14", "of_total": 122, "stratified": True,
            "boundary": 1}
    h = build.accuracy_facts_html(fake)
    dl = _re.findall(r"<dt>([^<]+)</dt><dd>([^<]+)</dd>", h)
    assert [k for k, _v in dl] == ["What was classified", "Sample", "Reviewer", "Measure", "Interval", "Taxonomy"]
    v = {k: _html_unescape(x) for k, x in dl}
    assert "classification as a whole" in v["What was classified"] and "every label" in v["What was classified"]
    assert v["Sample"] == ("25 items of the 122 in the build, drawn by stratum (domain \u00d7 source type), plus 1 "
                           "boundary case; reviewed 14 September 2026.")
    assert "inter-rater agreement is not measured" in v["Reviewer"] and "maintainer" not in v["Reviewer"]
    assert v["Measure"] == ("Overall classification accuracy: 18 of 25 items correct. Per-domain figures are not "
                            "reported at this sample size.")
    assert v["Interval"] == "95% Wilson score interval: 52\u201386%."
    assert h.endswith("<b>A small sample: treat the figure as indicative, not precise.</b></p>")
    # without the template details the sample line says less, never more
    bare = dict(fake, of_total=None, stratified=False, boundary=0)
    assert _re.search(r"<dt>Sample</dt><dd>([^<]+)</dd>", build.accuracy_facts_html(bare)).group(1) == \
        "25 items; reviewed 14 September 2026."
    assert "Not yet measured" in build.accuracy_facts_html({}) or build.accuracy_facts_html({}) == \
        '<p class="abt">Not yet measured: no human-reviewed sample.</p>'


def test_accuracy_and_build_status_links_point_to_validation():
    import re as _re
    _items, _o, pages, _j = _render_site()
    hrefs = {h for pg in pages.values() for h in _re.findall(r'href="(methods\.html#[\w-]+)"', pg)}
    assert hrefs <= {"methods.html#validation", "methods.html#ranking", "methods.html#limitations"}, hrefs
    for fn, pg in pages.items():
        rel = _re.search(r'<p class="frel">(.*?)</p>', pg).group(1)
        assert rel.endswith('<a href="methods.html#validation">Methods → Validation</a>'), fn
        assert '<a href="methods.html#limitations">Disclaimer</a>' in pg.split('<footer class="pagefoot">', 1)[1], fn
    assert '<a href="methods.html#validation">see Methods</a></p>' in pages["analysis.html"]


def test_about_is_condensed_lead_three_blocks_key_distinction_and_one_row():
    import re as _re
    _items, _o, pages, _j = _render_site()
    ab = pages["about.html"]
    assert build.ABOUT_LEAD == ("A public, rule-based monitor of AI in healthcare, covering research and clinical "
                                "evidence, regulatory developments, health technology assessment and market access. "
                                "Designed for clinical AI researchers, healthcare practitioners, developers and "
                                "professionals in HTA, HEOR, regulatory science and market access.")
    assert ab.index('<h1 class="ptitle">About</h1>') < ab.index('<p class="lead">') < ab.index('id="purpose"')
    assert [(i, l, t) for i, l, t, _q in _sections(ab)] == list(build.ABOUT_SECTIONS)
    assert [l for _i, l, _t in build.ABOUT_SECTIONS] == ["Purpose", "Key distinction", "For", "Maintained by", "Licence"]
    card = lambda sid: _re.findall(r'<div class="card3"><h3>([^<]+)</h3>',
                                   ab.split(f'id="{sid}"', 1)[1].split("</section>", 1)[0])
    assert card("purpose") == ["What it covers", "What it is not", "How it is built"]
    built = ab.split("<h3>How it is built</h3><p>", 1)[1].split("</p>", 1)[0]
    assert built == _html_escape(build.ABOUT_BUILT) + ' <a class="lnk" href="methods.html">Methods →</a>'
    for w in ("Reproducible rules, no language model", "dates from the source", "no causal claims",
              "open source, no tracking"):
        assert w in build.ABOUT_BUILT, w
    dist = ab.split('id="distinction"', 1)[1].split("</section>", 1)[0]
    assert (f'<div class="kbox"><p>{build.ROLES_NOTE}</p><p>These can apply alone or together, and not every '
            'technology needs all of them.</p></div>') in dist
    row = ab.split('<div class="grid g2 abrow">', 1)[1]
    assert row.index('id="audience"') < row.index('id="maintained"')
    aud = row.split('id="audience"', 1)[1].split("</section>", 1)[0]
    assert '<h2 class="sec-l">For</h2>' in aud and _html_escape(build.ABOUT_AUDIENCE) in aud
    # the "For" line names the lead's audience, in its order (2026-12-19)
    assert build.ABOUT_AUDIENCE == ("Clinical AI researchers · healthcare practitioners · developers · HTA, HEOR, "
                                    "regulatory science and market access")
    lead = build.W1_WHAT.lower()
    groups = [g.strip().lower() for g in build.ABOUT_AUDIENCE.split("·")]
    pos = [lead.index(g.split(",")[0]) for g in groups]
    assert pos == sorted(pos)
    mnt = row.split('id="maintained"', 1)[1].split("</section>", 1)[0]
    txt = _text(mnt)
    for w in ("Maintained by", "Archita Sarmah, PhD", "@asarmah123", "corrections and source suggestions via GitHub",
              "Source coverage", "How to cite"):
        assert w in txt, w
    for href in ("https://github.com/asarmah123", "https://github.com/asarmah123/ai-health-evidence-monitor",
                 "coverage.html", "#cite"):
        assert f'href="{href}"' in mnt, href
    assert "Cite as:" not in ab.split("<footer", 1)[0]                     # the citation stays in the footer only
    for gone in ("Who it is for", "How it stays credible", "Regulatory science</h3>", "Open and private by design",
                 "Representative examples are shown"):
        assert gone not in ab.split("<footer", 1)[0], gone
    css = build.CSS
    assert ".kbox{border-left:3px solid var(--accent);" in css and ".lead{font:400 22px/1.45 var(--serif)" in css


def test_footer_reliability_line_on_every_page():
    import re as _re
    _items, _o, pages, _j = _render_site()
    st = build.fresh_accuracy_stats()
    acc = (build.accuracy_sentence(st) if st and st.get("measure") else
           f"classification accuracy {st['pct']}% (95% CI {st['lo']}\u2013{st['hi']}%; n = {st['n']}; "
           f"{build.accuracy_taxonomy_note(st)})" if st
           else "classification accuracy: not yet measured")
    for fn, pg in pages.items():
        foot = pg.split('<footer class="pagefoot">', 1)[1]
        rel = _html_unescape(_re.search(r'<p class="frel">(.*?)</p>', foot).group(1))
        want = ("Reliability: " + acc + " · decision identification: "
                + (build.materiality_ci_text() or "not yet measured") + " · coverage: exploratory · Last update: "
                "partial (1 source failed)"
                + ' · <a href="methods.html#validation">Methods → Validation</a>')
        assert rel == want, (fn, rel)
        assert foot.index('class="fcav"') < foot.index('class="frel"') < foot.index('id="cite"'), fn
    assert build.footer_reliability(None)[-1] == "coverage: exploratory"             # no health: no build status
    assert build.fresh_accuracy(templates=[], rolling=[]) is None


def test_each_page_has_one_h1_its_own_title_and_the_wordmark_is_not_a_heading():
    import re as _re
    _items, _o, pages, _j = _render_site()
    want = {"index.html": build.BRIEFING_TITLE, "evidence.html": "Evidence", "analysis.html": "Analysis",
            "methods.html": "Methods", "about.html": "About"}
    for fn, title in want.items():
        h1 = _re.findall(r"<h1[^>]*>(.*?)</h1>", pages[fn], _re.S)
        assert [_text(x) for x in h1] == [title], (fn, h1)
        assert '<p class="mh-word"><a href="index.html">' in pages[fn] and '<h1 class="mh-word"' not in pages[fn]
    # the Evidence list cards (h3, rendered in the browser) sit under the results h2
    ev = pages["evidence.html"]
    assert ev.index('<h2 class="sec-h" id="res-h">') < ev.index('id="feed-list"')


# ---- five-page restructure: tab order, labelled sections, nine Analysis figures, two-column grid --------------------
def _sections(page):
    """[(id, label, title, question)] of every labelled section; a label-only section has title "" (its label is
    the heading); an element beside the label (an info toggle) is skipped."""
    import re as _re
    page = page.replace("</p>" + chr(10) + "  <h2", "</p><h2")
    page = _re.sub(r'<div class="sec-lrow">(.*?)<details class="howto">.*?</details></div>', r"\1", page, flags=_re.S)
    page = _re.sub(r'<div class="sec-lrow">(<h2 class="sec-l">[^<]+</h2>)<p class="browse">.*?</p></div>', r"\1", page,
                   flags=_re.S)
    out = []
    for m in _re.finditer(r'<section class="psec" id="([\w-]+)">(?:<p class="sec-l">([^<]+)</p><h2 class="sec-h"[^>]*>'
                          r'(.*?)</h2>|<h2 class="sec-l">([^<]+)</h2>)(?:<p class="sec-q">([^<]+)</p>)?', page, _re.S):
        if m.group(4):
            out.append((m.group(1), m.group(4), "", ""))
        else:
            out.append((m.group(1), m.group(2), _text(m.group(3)) if "<" not in m.group(3)[:1] else _text(m.group(3)),
                        m.group(5) or ""))
    return out


def test_tab_order_is_the_same_in_the_tabs_and_the_footer_on_every_page():
    import re as _re
    _items, _o, pages, _j = _render_site()
    want = [(fn, lbl) for _t, fn, lbl in build.SITE_PAGES]
    assert [l for _f, l in want] == ["Briefing", "Analysis", "Evidence", "Methods", "About"]
    for fn, pg in pages.items():
        tabs = _re.findall(r'<a class="tab[^"]*" href="([a-z]+\.html)" data-tab="\w+"[^>]*>([A-Za-z]+)', pg)
        assert tabs == want, (fn, tabs)
        foot = _re.search(r'<nav class="footnav" aria-label="Pages">(.*?)</nav>', pg).group(1)
        assert _re.findall(r'<a href="([a-z]+\.html)">([A-Za-z]+)</a>', foot) == want, fn


def test_every_page_uses_labelled_sections_and_questions_only_on_briefing_and_analysis():
    import re as _re
    _items, _o, pages, _j = _render_site(fresh=True)
    secs = {fn: _sections(pg) for fn, pg in pages.items()}
    assert [(i, l, t, q) for i, l, t, q in secs["index.html"]] == list(build.BRIEFING_SECTIONS)
    assert [i for i, *_r in build.BRIEFING_SECTIONS] == ["b-glance", "b-featured", "b-latest"]
    assert all(t == q == "" for _i, _l, t, q in build.BRIEFING_SECTIONS)        # label-only headings
    assert [(i, l, t, q) for i, l, t, q in secs["analysis.html"]] == [x[:4] for x in build.ANALYSIS_SECTIONS]
    assert secs["methods.html"] == []                                    # an accordion (see its own test)
    assert [(i, l, t) for i, l, t, _q in secs["about.html"]] == list(build.ABOUT_SECTIONS)
    assert [(i, l) for i, l, _t, _q in secs["evidence.html"]] == [(i, l) for i, l, _t in build.EVIDENCE_SECTIONS]
    for fn, pg in pages.items():
        assert pg.count('<section class="psec"') == len(secs[fn]), fn          # every section has a labelled heading
        has_q = any(q for _i, _l, _t, q in secs[fn])
        assert has_q == (fn == "analysis.html"), fn
        assert not _re.search(r'<p class="sec-l">\s*\d', pg) and not _re.search(r"<h2[^>]*>\s*\d+[.)]\s", pg), fn
    css = build.CSS
    assert ".sec-l{font:600 12px/1.4 var(--sans);letter-spacing:.12em;text-transform:uppercase;color:var(--accent-ink)" in css
    assert ".sec-q{font:italic" in css and ".sec-h{font:600 24px/1.3 var(--serif)" in css


def test_layout_grid_two_columns_stacking_below_900px_in_reading_order():
    css = build.CSS
    assert ".wrap{max-width:1100px;" in css
    assert ".grid{display:grid;gap:var(--sp-gut);align-items:start}" in css and "--sp-gut:24px;" in css
    assert ".grid.g2{grid-template-columns:repeat(2,minmax(0,1fr))}" in css
    assert ".grid.g3{grid-template-columns:repeat(3,minmax(0,1fr))}" in css
    mob = css.split("@media(max-width:899px){", 1)[1].split("\n}", 1)[0]
    assert ".grid.g2,.grid.g3,.grid.g2.bhg,.grid.g2x2,.hbars,.tpc-lib,.steps5{grid-template-columns:minmax(0,1fr)}" in mob
    import re as _re
    for bad in (r"(?<![\w-])order:", r"grid-area", r"row-reverse", r"column-reverse"):     # source order = visual order
        assert not _re.search(bad, css), bad


def test_each_page_has_one_h1_and_the_units_legend_on_analysis_and_evidence():
    import re as _re
    _items, _o, pages, _j = _render_site()
    for fn, pg in pages.items():
        assert len(_re.findall(r"<h1[\s>]", pg)) == 1, fn
        assert 'class="units"' not in pg, fn
        assert pg.count('id="cite"') == 1 and pg.count("Cite as: Sarmah A.") == 1, fn
    assert 'href="#cite">How to cite</a>' in pages["about.html"]


def test_panels_focused_by_script_or_a_hash_jump_show_no_focus_ring_but_tabs_and_links_keep_theirs():
    css = build.CSS
    # the keyboard ring: :focus-visible on everything (tabs, links, buttons, summaries)
    assert ":focus-visible{outline:2px solid var(--focus);outline-offset:2px;border-radius:2px}" in css
    # panels are reached by script or a #link only (tabindex=-1, never by Tab), so they draw no ring
    page = _render_page()
    assert "panels[i].tabIndex=-1;" in page and "panels[i].tabIndex=0" not in page
    rule = css.split("}")
    off = [r for r in rule if r.strip().endswith("{outline:none") and '[role=tabpanel][tabindex="-1"]:focus' in r]
    assert len(off) == 1
    sels = [x.strip() for x in off[0].split("*/")[-1].split("{")[0].split(",")]
    assert set(sels) >= {'[role=tabpanel][tabindex="-1"]:focus', '[role=tabpanel][tabindex="-1"]:focus-visible',
                         '.psec[tabindex="-1"]:focus', '.psec[tabindex="-1"]:focus-visible'}
    # only panels and sections: no tab, link, button or summary loses its ring
    for x in sels:
        assert x.split("[")[0] in ("", ".psec", ".acc") and "role=tab]" not in x and not x.startswith(("a", "button")), x
    assert "a.tab:focus{outline:none" not in css and "summary:focus{outline:none" not in css


def test_one_spacing_scale_on_every_page_and_no_hard_coded_section_gaps():
    import re as _re
    css = build.CSS
    root = _re.search(r"/\* spacing scale[^*]*\*/\n:root\{([^}]*)\}", css)
    assert root, "the spacing scale is defined once, as custom properties"
    tokens = dict(_re.findall(r"--([\w-]+):([^;]+)", root.group(1)))
    assert {k: tokens[k] for k in ("sp-sec", "sp-lab", "sp-head", "sp-mh", "sp-foot", "h1")} == {
        "sp-sec": "28px", "sp-lab": "4px", "sp-head": "12px", "sp-mh": "16px", "sp-foot": "28px", "h1": "28px"}
    assert css.count("/* spacing scale") == 1
    mob = css.split("@media(max-width:640px){", 1)[1].split("\n}", 1)[0]
    assert ":root{--h1:24px}" in mob
    used = set(_re.findall(r"var\(--((?:sp-[\w-]+)|h1)\)", css))
    assert used == set(tokens), (used ^ set(tokens))                  # every token is used; none is undefined
    rules = _re.findall(r"([^{}]+)\{([^{}]*)\}", _re.sub(r"/\*.*?\*/", "", css, flags=_re.S))

    def decl(sel):
        hits = [b for s_, b in rules if s_.strip() == sel]
        assert hits, sel
        return hits[0]                                                 # the desktop rule (mobile ones come later)
    # the structural gaps of every page use the tokens
    for sel, want in ((".mh", "margin:0 0 var(--sp-mh)"), (".pagefoot", "margin-top:var(--sp-foot)"),
                      (".psec", "margin:0 0 var(--sp-sec)"), (".ptitle", "font:600 var(--h1)/1.2"),
                      (".ptitle", "margin:0 0 var(--sp-head)"), (".btitle", "margin:0 0 var(--sp-head)"),
                      (".sec-l", "margin:0 0 var(--sp-lab)"), (".sec-h", "margin:0 0 var(--sp-lab)"),
                      (".sec-q", "margin:0 0 var(--sp-head)"), (".fig", "margin:0 0 var(--sp-sec)"),
                      (".fig-s", "margin:0 0 var(--sp-cap)"), (".fig-note", "margin:var(--sp-note) 0 0"),
                      (".nextsec", "margin:var(--sp-sec) 0 0"), (".msum", "margin:0 0 var(--sp-sec)"),
                      (".acc-b", "padding:var(--sp-pad)"), (".card", "padding:var(--sp-card) 0"),
                      (".lr", "padding:var(--sp-row) 0"), (".fc", "padding:var(--sp-card) 0 0"),
                      (".kbox", "padding:var(--sp-head) var(--sp-pad)"), ("p.lead", "margin:0 0 var(--sp-sec)"),
                      (".abrow", "margin:0 0 var(--sp-sec)"), (".dl-line", "margin:var(--sp-sec) 0 0")):
        assert want in decl(sel), (sel, want)
    assert "line-height:1.6" in decl(".acc-b")                       # comfortable reading inside Methods sections
    # no hard-coded vertical gap of 20 px or more outside the scale (page padding and list indents aside)
    for sel, body in rules:
        sel = sel.strip()
        if sel in ("body",) or sel.startswith("@"):
            continue
        for prop, val in _re.findall(r"(?:^|;)\s*((?:margin|padding)(?:-top|-bottom)?|row-gap|gap)\s*:\s*([^;]+)", body):
            parts = val.split()
            if prop in ("margin", "padding"):
                vert = [parts[0], parts[2] if len(parts) > 2 else parts[0]]
            elif prop == "gap":
                vert = [parts[0]]
            else:
                vert = [val]
            for v in vert:
                m = _re.fullmatch(r"(-?\d+(?:\.\d+)?)px", v.strip())
                assert not (m and abs(float(m.group(1))) >= 20), (sel, prop, val)
    # no page-scoped spacing overrides; the About lead rule is scoped to its paragraph, the "All updates" line has its own
    assert "body:has(" not in css and ".bpg .psec" not in css and ".bpg .kf" not in css and ".bpg .ofnote" not in css
    assert "p.cat-head" not in css and ".cat-head{font:600 17px/1.35 var(--serif);" in css
    assert _re.search(r"(^|[}\n])\.lead\{", css) is None


def test_briefing_is_condensed_glance_featured_latest_and_no_band():
    import re as _re
    items, o, pages, _j = _render_site(fresh=True)
    home = pages["index.html"]
    main = home.split('<main id="main"', 1)[1].split("</main>", 1)[0]
    assert _re.search(r'<div class="bpg"><div class="ptop"><p class="dateline">Daily briefing · (Mon|Tues|Wednes|Thurs|Fri|'
                      r'Satur|Sun)day \d{1,2} [A-Z][a-z]+ \d{4}</p><details class="howto" id="how-counts">.*?'
                      r'</details></div><h1 class="btitle">' + _re.escape(build.BRIEFING_TITLE) + "</h1>", main, _re.S)
    assert build.BRIEFING_TITLE == "AI in healthcare today: evidence, regulation, HTA and coverage"
    assert build.DATELINE == "Daily briefing · {weekday} {date}"
    # at a glance: label only; the strip, the domain stack (one-line legend with links and "Analysis →"), Of note
    gl = main.split('id="b-glance"', 1)[1].split("</section>", 1)[0]
    assert gl.startswith('><h2 class="sec-l">At a glance</h2><ul class="kf"')
    assert gl.index('<ul class="kf"') < gl.index('<div class="dsbar"') < gl.index('<p class="dsleg">') \
        < gl.index('<a class="dsmore" href="analysis.html">Analysis →</a></p>')
    bar = gl.split('<div class="dsbar"', 1)[1].split("</div>", 1)[0]
    for k in build.LAYERS:
        if (o.get("layer_events") or {}).get(k, o["layers"].get(k, 0)):
            assert f"background:var(--st-{k})" in bar, k
        assert f'href="evidence.html?layer={k}" data-layer="{k}"' in gl and '<a class="dsl" aria-label="' in gl, k
    _leg = gl.split('<p class="dsleg">', 1)[1].split("</p>", 1)[0]
    assert " items" not in _re.sub(r'<span class="vh">.*?</span>|aria-label="[^"]*"', "", _leg)  # shown: developments
    if build.of_note(items, o, []):
        assert '<p class="ofnote"><b>Of note:</b> ' in gl
    for gone in ('<section class="kp"', "Key points", 'id="b-domains"', '<section class="band"', "About this briefing",
                 "Today’s figures", "What happened today?", 'class="caveat"', "Browse all", "One item per audience",
                 "What to look at first?", "Latest developments", "Ranked by transparent rule", 'class="sec-h"',
                 'class="sec-q"', 'class="art-w"', '<article class="art'):
        assert gone not in main, gone
    # featured: compact cards (domain label, title, outlined label, source · date), equal height, no grid margin
    feat = main.split('id="b-featured"', 1)[1].split("</section>", 1)[0]
    n = len(build.shown_slots(o))
    assert n >= 2
    assert (f'<div class="grid g{n} slots">' in feat) == bool(n) and feat.count('<div class="slot"><article class="fc">') == n
    assert feat.startswith('><div class="sec-lrow"><h2 class="sec-l">Featured</h2><details class="howto">')
    for card in _re.findall(r'<article class="fc">(.*?)</article>', feat, _re.S):
        assert _re.match(r'<p class="fc-k"><span class="art-flag">Featured · [^<]+</span></p><h3 class="fc-t"><a [^>]+>[^<]+'
                         r'</a></h3><div class="fc-m"><span class="bdg bdg-[\w-]+">[^<]+</span>' + _re.escape(build.VH_SEP) + r'<span class="fc-s">', card), card
    css = build.CSS
    assert ".bpg .slots{align-items:stretch;margin:0}" in css and ".bpg .slot{display:flex}" in css
    assert ".fc{display:flex;flex-direction:column;width:100%;" in css and "margin-top:auto" in css
    assert ".fc-t{font:600 16px/1.28 var(--serif);" in css and "-webkit-line-clamp:3" in css
    # latest: compact rows (title, then label · source · date), two columns, hairlines; the links beside LATEST
    lat = main.split('id="b-latest"', 1)[1].split("</section>", 1)[0]
    assert lat.startswith('><div class="sec-lrow"><h2 class="sec-l">Latest</h2><p class="browse">'
                          f'<a href="evidence.html">All {o["events_total"]} developments in Evidence →</a> · '
                          '<a href="methods.html#ranking">How ranking works</a></p></div>')
    lc = lat.split('<div class="lcol">')[1:]
    assert '<div class="grid g2 lcols">' in lat and len(lc) == 2
    nl, nr = lc[0].count('<article class="lr">'), lc[1].count('<article class="lr">')
    assert nl - nr in (0, 1) and nl + nr <= build.BRIEFING_LATEST_N == 8
    for row in _re.findall(r'<article class="lr">(.*?)</article>', lat, _re.S):
        assert _re.match(r'<h3 class="lr-t"><a [^>]+>[^<]+</a></h3><div class="lr-m"><span class="bdg bdg-[\w-]+">[^<]+</span>'
                         r'<span class="vh"> · </span><span class="lr-s">[^<]+( <span class="viagn-q">\(via Google News\)</span>)?</span></div>$', row), row
    assert ".lr-t{font:600 15px/1.3 var(--serif);" in css and "-webkit-line-clamp:2" in css
    assert ".lr{border-top:1px solid var(--line);" in css
    # spacing: the shared scale (28 px between sections, a 28 px title on desktop), no Briefing-only overrides
    assert ".psec{margin:0 0 var(--sp-sec);" in css and "--sp-sec:28px;" in css and "--h1:28px}" in css
    assert ".btitle{font:600 var(--h1)/1.2 var(--serif);" in css
    assert ".bpg .psec" not in css and ".bpg .btitle" not in css and "body:has(.bpg)" not in css
    # headings: one h1, then the section labels as h2 (a valid outline: no h3 before the first h2)
    heads = _re.findall(r"<h([1-6])[^>]*>", main)
    assert heads[0] == "1" and heads.count("1") == 1 and heads[1] == "2"
    assert all(int(b) - int(a) <= 1 for a, b in zip(heads, heads[1:]))
    assert '<aside class="side"' not in home
    # the "what this is" lines stay on Evidence (rendered in the browser) and in RSS
    assert "const WHAT=" in pages["evidence.html"]


def test_of_note_shows_only_points_the_strip_does_not_and_four_latest_entries():
    import copy
    items, o = _pipeline()
    assert build.of_note(items, o, []) == [x for x in build.key_points(items, o, [])
                                           if x.startswith("One ")]
    hist = [{"events_total": 10}] * 8 + [{"events_total": o["events_total"]}]
    on = build.of_note(items, o, hist)
    assert on[0] == build.key_points(items, o, hist)[0] and "(typical: about 10)" in on[0]
    for x in on:                                   # never a count the strip shows on its own
        assert not x.startswith(("Detected in monitored sources", f'{o.get("layer_events", {}).get("clinical", 0)} were'))
    home, _a = build.overview_html(items, None, o, [], "")
    if not build.of_note(items, o, []):
        assert 'class="ofnote"' not in home
    # eight Latest entries when eight are available besides the featured ones (2026-12-19; was four)
    many, _now_d = [], build.datetime.now(build.timezone.utc).date().isoformat()
    for k in range(12):
        it = copy.deepcopy(items[k % len(items)])
        it.update(id=f"lt{k}", url=f"https://example.org/lt{k}", link=f"https://example.org/lt{k}", source=f"S{k}",
                  cluster_id=None, title=f"Latest test item {k}", date=_now_d)
        many.append(it)
    o2 = build.overview_stats(many)
    home2, _a2 = build.overview_html(many, None, o2, [], "")
    lat = home2.split('id="b-latest"', 1)[1].split("</section>", 1)[0]
    assert lat.count('<article class="lr">') == 8


def test_key_statements_each_appear_on_at_least_one_page():
    """Content-presence check: every key statement survives the condensed pages somewhere on the site."""
    import re as _re
    items, o, pages, joined = _render_site()
    txt = {fn: _html_unescape(pg) for fn, pg in pages.items()}
    allt = "".join(txt.values())
    must = {
        "disclaimer": "Nothing here is medical, regulatory, reimbursement, legal or investment advice, and inclusion of an "
                      "item implies no endorsement.",
        "verify": "Verify against the source.",
        "private source list": "Representative examples are shown; the full source list and query strings are "
                               "kept private.",
        "headlines only": "We surface titles, links and short factual metadata with attribution — never full articles. "
                          "All content remains © its original publisher",
        "detected": build.COUNTS_DETECTED,
        "featured rule": build.FEATURED_RULE_LINE,
        "decision identification": "decision identification: not yet measured"
        if build.fresh_materiality_line().startswith("Not yet") else "decision identification: ",
        "developments definition": build.DEVELOPMENTS_DEF,
        "no causal claims": "No causal claims.",
        "no invented dates": "No invented dates.",
        "reproducible": "Classification, ranking and dating are rule-based and reproducible.",
        "caveat": build.CAVEAT_LINE,
        "key distinction": build.ROLES_NOTE,
        "not a substitute": build.ABOUT_NOT_SUBSTITUTE,
        "design not stated": build.DESIGN_NOT_STATED_DEF,
        "preprint": "Preprint (not peer-reviewed)",
        # 2.78 / 2026-12-17
        "record status": "Record status",
        "maturity zero": "it records publication status (not yet peer-reviewed), not the research value of the work",
        "publication checks": "Publication checks: passed",
        "plain accuracy": "This does not measure how completely decisions are detected.",
        "failed sources": "Failed sources.",
        # 2.77
        "design precedence": "Precedence: the publication type indexed with a journal article",
        "methods not value": "about methods, not evidence that any product offers value",
        "grouping validation": "Grouping of reports into developments: ",
        "accuracy taxonomy": "measured on taxonomy ",
        "corrections link": "Corrections",
        # 2.79
        "description": build.W5_SHORT,
        "about lead": build.ABOUT_LEAD,
        "journal-indexed article": "indexed as a journal article in a bibliographic database; peer-review status is "
                                   "not independently verified.",
        "source count definitions": "Had new items: retrieved successfully and contributed at least one item. No new "
                                    "items: retrieved successfully, nothing new. Failed retrieval: returned an error.",
        "daily had new items": " daily sources had new items",
    }
    for k, v in must.items():
        assert v in allt, k
    assert "HEOR &amp; HTA developments by subtype" in pages["analysis.html"]
    # homes: Sources holds the private-list and headlines notes, Ranking the featured rule, Limitations the disclaimer
    me = txt["methods.html"]
    sec = lambda a, b: me.split(f'id="{a}"', 1)[1].split(f'id="{b}"', 1)[0]
    assert must["private source list"] in sec("sources", "classification")
    assert must["headlines only"] in sec("sources", "classification")
    assert must["headlines only"] not in sec("limitations", "questions")
    assert must["featured rule"] in sec("ranking", "validation")
    for k in ("disclaimer", "verify", "no causal claims", "no invented dates", "reproducible"):
        assert must[k] in sec("limitations", "questions"), k
    assert must["not a substitute"] in txt["about.html"]                  # About: what it is not
    assert must["failed sources"] in sec("validation", "limitations")     # Validation: failures by category
    # "detected" wording on every zero formal-decision figure of the Briefing strip
    for k, lbl, v, _s in build.key_figures(items, o):
        if k not in ("developments", "clinical"):
            assert lbl.endswith("detected"), k
    # the accuracy percentage always comes with its interval; cite-as once per page
    st = build.fresh_accuracy_stats()
    for fn, t in txt.items():
        assert t.count("Cite as: Sarmah A.") == 1, fn
        body = _text(pages[fn].split("<body", 1)[1].split("<script", 1)[0])
        if st:
            for m in _re.finditer(rf"\b{st['pct']}%", body):
                assert "95% CI" in body[m.start():m.start() + 30] or "95%" in body[max(0, m.start() - 40):m.start()], fn


def test_analysis_has_nine_figures_in_five_sections_and_the_status_line():
    import re as _re
    _items, _o, pages, _j = _render_site()
    an = pages["analysis.html"]
    figs = _re.findall(r'<span class="fig-n">Figure A(\d)\.</span> ([^<]+)</figcaption>', an)
    assert [int(n) for n, _t in figs] == list(range(1, 10))
    t = [x for _n, x in figs]
    assert t[0] == "Developments by domain" and t[1] == "Clinical evidence by study design and record status"
    assert t[2].startswith("Clinical areas") and t[3] == "Regulators" and t[4] == "HTA bodies"
    assert t[5:] == ["Activity, formal decisions and source coverage", "Payers, health systems and pathways",
                     "Regions and top countries", "Trending terms and items per build"]
    where = {"overview": [1], "evidence-generation": [2, 3], "institutional-assessment": [4, 5, 6],
             "routes-to-adoption": [7, 8], "over-time": [9]}
    for sid, nums in where.items():
        sec = an.split(f'id="{sid}"', 1)[1].split("</section>", 1)[0]
        assert [int(x) for x in _re.findall(r'Figure A(\d)\.', sec)] == nums, sid
    a8 = an.split("Regions and top countries</figcaption>", 1)[1].split("</figure>", 1)[0]
    assert '<div class="fig-s">detected activity, not the level of AI development or adoption</div>' in a8
    for gone in ("Compared with recent builds", "HTA &amp; value evidence", '<div class="tl">',
                 "Figure M", "Source status"):
        assert gone not in an, gone
    assert ('<p class="bline">Last update: partial (1 source failed) — '
            '<a href="methods.html#validation">see Methods</a></p>') in an
    # the A1 legend says what the data note says (2026-12-19)
    a1 = an.split("Figure A1.", 1)[1].split("</figure>", 1)[0]
    assert "▲▼ vs the average of the previous 7 builds" in a1 and "vs last week" not in a1
    assert a1.count("the average of the previous 7 builds") == 1                         # said once


def test_a2_reconciliation_footnote_both_branches_and_the_validator():
    assert build.design_reconciliation(46, 46) == "Covers all 46 clinical evidence developments."
    # one sentence when record status covers all of them too; the record-status footnote is then empty (2026-12-19)
    assert build.design_reconciliation(46, 46, 46) == ("Study design and record status cover all 46 clinical evidence "
                                                       "developments.")
    assert build.record_status_reconciliation(46, 46, 46) == ""
    assert build.record_status_reconciliation(46, 46, 40) == "Record status covers all 46 clinical evidence developments."
    assert build.design_reconciliation(40, 46) == (
        "Study-design distribution covers 40 of 46 clinical evidence developments; the remaining 6 have no "
        "applicable study-design classification.")
    items, o, pages, joined = _render_site()
    an = pages["analysis.html"]
    import re as _re
    m = _re.search(r'<span class="recon" data-covered="(\d+)" data-total="(\d+)">([^<]*)</span>', an)
    cov, tot = int(m.group(1)), int(m.group(2))
    assert cov == sum(n for _l, n in build.clinical_design_breakdown(items))
    assert tot == (o.get("layer_events") or {}).get("clinical", o["layers"]["clinical"])
    rs = sum(n for _l, n in build.clinical_record_status_breakdown(items))
    assert m.group(3) == _html_escape(build.design_reconciliation(cov, tot, rs))
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items),
            "check_links": False}
    run = lambda h: {i.code for i in validate_build.run_validation(
        items, o, _SITE_HEALTH, dict(meta), build, rendered_html=h).issues}
    assert "R08_design_reconciliation" not in run(joined)
    bad = joined.replace(f'data-covered="{cov}" data-total="{tot}"', f'data-covered="{cov}" data-total="{tot + 3}"')
    assert "R08_design_reconciliation" in run(bad)
    bad = joined.replace(m.group(3), "Covers all clinical evidence developments.")
    assert "R08_design_reconciliation" in run(bad)


def test_a9_chart_has_a_minimum_height_a_labelled_legend_and_count_first_trend_lines():
    rows = [{"date": f"2026-12-{d:02d}", "total": 6, "layers": {"research": 2, "regulation": 3, "access": 1},
             "terms": {"scribe": 1}, "bodies": {}} for d in range(1, 9)]
    rows[-1] = dict(rows[-1], terms={"scribe": 6})
    a9 = build.a9_html(rows)
    assert '<svg class="a9c"' in a9 and 'preserveAspectRatio="none"' in a9
    svg = a9.split("<svg", 1)[1].split("</svg>", 1)[0]
    assert "<text" not in svg                                                # labels are HTML, never stretched
    assert ('<div class="a9x"><span>2026-12-01</span><span>2026-12-08: <span class="a9last">6 items</span></span></div>'
            in a9)
    assert "Burgundy: decision-related domains" in a9 and "Grey: other domains" in a9
    for k in build.LAYERS:
        assert build.html.escape(build.FIG_LAYER_LABEL[k]) in a9.split('class="lgd a9l"', 1)[1], k
    assert build.trend_line("scribe", 6, 1.0) in a9
    css = build.CSS
    assert "min-height:180px" in css.split(".a9c{", 1)[1].split("}", 1)[0]
    assert ".a9c{min-height:140px}" in css.split("@media(max-width:899px){", 1)[1]
    few = build.a9_html(rows[:2])
    assert '<svg class="a9c"' not in few


def _a9_rows(n, events=False, start=1):
    import datetime as _dt
    d0 = _dt.date(2026, 11, 1)
    out = []
    for k in range(n):
        r = {"date": (d0 + _dt.timedelta(days=start - 1 + k)).isoformat(), "total": 10,
             "layers": {"research": 4, "regulation": 6}, "terms": {}, "bodies": {}}
        if events:
            r.update(layer_events={"research": 3, "regulation": 5}, events_total=8)
        out.append(r)
    return out


def test_history_keeps_one_row_per_day_the_latest_build_wins_and_a_rerun_replaces_its_own_row():
    early = {"date": "2026-12-17", "build_id": "100", "generated_at": "2026-12-17T00:59:16Z", "total": 108}
    late = {"date": "2026-12-17", "build_id": "200", "generated_at": "2026-12-17T21:00:00Z", "total": 111}
    prev = {"date": "2026-12-16", "build_id": "90", "generated_at": "2026-12-16T21:18:11Z", "total": 120}
    h = build.history_with_row([prev, early], late)                  # a same-day rebuild
    assert [(r["date"], r["build_id"], r["total"]) for r in h] == [("2026-12-16", "90", 120), ("2026-12-17", "200", 111)]
    rerun = dict(late, total=112)                                     # the same build re-run
    assert [r["total"] for r in build.history_with_row(h, rerun)] == [120, 112]
    # the row records developments per domain and the build that wrote it
    import inspect
    src = inspect.getsource(build.log_history)
    assert '"layer_events": {l: event_count([i for i in items if i["layer"] == l]) for l in LAYERS}' in src
    assert '"build_id": _bid,' in src and '"generated_at": _gen,' in src and "history_with_row(hist, row)" in src


def test_a9_last_bar_is_this_build_even_when_history_holds_an_earlier_build_of_the_same_day():
    import datetime as _dt
    items, o = _pipeline()
    rows = _a9_rows(6)
    today = _dt.datetime(2026, 11, 6, 21, 0, tzinfo=_dt.timezone.utc)
    rows[-1] = dict(rows[-1], date="2026-11-06", total=999, layers={"research": 999})   # an earlier build that day
    a9 = build.a9_html(rows, o, today)
    n, e = sum(o["layers"].values()), o["events_total"]
    assert f'2026-11-06: <span class="a9last">{n} items ({e} developments)</span>' in a9 and "999" not in a9
    for k in build.LAYERS:
        if o["layers"].get(k):
            assert f'2026-11-06 \u00b7 {build.FIG_LAYER_LABEL[k]}: {o["layers"][k]} items</title>' in \
                build.html.unescape(a9), k
    # labels: items, explicitly, with the switch-over note
    assert "Items per build, last 30 builds</div>" in a9 and "Figure" in a9
    assert ("Items, because developments per domain are recorded only from 17 Dec 2026; the figure switches to "
            "developments once 30 builds have them.") in a9


def test_a9_switches_to_developments_once_30_builds_have_them_per_domain():
    few = build.a9_html(_a9_rows(1) + _a9_rows(29, events=True, start=2))       # 29 of 30 rows have them: items
    assert "Items per build, last 30 builds" in few and '<div class="a9y">10 items</div>' in few
    assert not build.a9_uses_developments(_a9_rows(1) + _a9_rows(29, events=True, start=2))
    full = build.a9_html(_a9_rows(30, events=True))
    assert build.a9_uses_developments(_a9_rows(30, events=True))
    assert "Developments per build, last 30 builds</div>" in full and "Trending terms and developments per build" in full
    assert '<div class="a9y">8 developments</div>' in full
    assert '<span class="a9last">8 developments (10 items)</span>' in full
    t = build.html.unescape(full)
    assert "Research: 3 developments (4 items)</title>" in t and "Regulatory: 5 developments (6 items)</title>" in t
    assert "The chart counts developments per build; items are in the tooltips." in full and "Items, because" not in full


def _identity_site(tmp, built_iso="2026-12-17T00:59:16Z"):
    items, o = _pipeline()
    saved = build.DOCS
    build.DOCS = tmp
    try:
        home, analysis = build.overview_html(items, None, o, [], "", cov_summary=_SITE_COV, health=_SITE_HEALTH)
        build.render(items, [], [], "17 Dec 2026 00:59 UTC", home, "", "", health=_SITE_HEALTH, o=o,
                     analysis_extra=analysis, built_iso=built_iso, n_jurisdictions=build.coverage_jurisdiction_count(_SITE_COV))
        build.write_coverage(_COV_CFG, {"failed": []}, [], built_iso, "17 Dec 2026 00:59 UTC")
        build.write_export(items, built_iso=built_iso)
        build.write_manifest(items, _SITE_HEALTH, built_iso=built_iso)
    finally:
        build.DOCS = saved
    return items, o


def test_every_page_and_export_carries_one_build_identity_and_the_validator_catches_a_tampered_value():
    import re as _re, shutil as _sh, os as _os
    tmp = Path(tempfile.mkdtemp())
    saved_env = _os.environ.pop("GITHUB_RUN_ID", None)
    try:
        items, o = _identity_site(tmp)
    finally:
        if saved_env is not None:
            _os.environ["GITHUB_RUN_ID"] = saved_env
    man = json.loads((tmp / "build.json").read_text(encoding="utf-8"))
    assert (man["build_id"], man["generated_at"]) == ("20261217005916", "2026-12-17T00:59:16Z")
    for fn in ("index.html", "analysis.html", "evidence.html", "methods.html", "about.html", "coverage.html"):
        assert ('<meta name="build-id" content="20261217005916"><meta name="generated-at" '
                'content="2026-12-17T00:59:16Z">') in (tmp / fn).read_text(encoding="utf-8"), fn
    js = json.loads((tmp / "data" / "feed-latest.json").read_text(encoding="utf-8"))
    assert (js["build_id"], js["generated_at"]) == (man["build_id"], man["generated_at"])
    assert {(r["build_id"], r["generated_at"]) for r in js["items"]} == {(man["build_id"], man["generated_at"])}

    def codes(d):
        rep = validate_build.run_validation(items, o, _SITE_HEALTH, {"docs_dir": str(d), "check_links": False}, build)
        return {i.code: i.detail for i in rep.issues if i.code.startswith("I0")}
    assert codes(tmp) == {}

    def tampered(fn, f):
        d = Path(tempfile.mkdtemp()) / "docs"
        _sh.copytree(tmp, d)
        enc = "utf-8-sig" if fn.endswith(".csv") else "utf-8"
        a = (d / fn).read_text(encoding=enc)
        b = f(a)
        assert a != b, fn
        (d / fn).write_text(b, encoding=enc)
        return codes(d)
    bump = lambda m: m.group(1) + str(int(m.group(2)) + 1)
    # identity: one page, the JSON header, one CSV row
    c = tampered("about.html", lambda t: t.replace('content="20261217005916"', 'content="20261217005917"', 1))
    assert "I01_build_identity" in c and "about.html" in c["I01_build_identity"]
    c = tampered("coverage.html", lambda t: t.replace('content="2026-12-17T00:59:16Z"', 'content="2026-12-16T21:18:11Z"', 1))
    assert "I01_build_identity" in c and "coverage.html" in c["I01_build_identity"]
    c = tampered("data/feed-latest.json", lambda t: t.replace('"generated_at": "2026-12-17T00:59:16Z"',
                                                              '"generated_at": "2026-12-17T01:00:00Z"', 1))
    assert "I01_build_identity" in c
    c = tampered("data/feed-latest.csv", lambda t: t.replace(",20261217005916,", ",20261216211811,", 1))
    assert "I01_build_identity" in c and "feed-latest.csv rows" in c["I01_build_identity"]
    # totals: a page's header, a domain count, a formal-decision count
    c = tampered("methods.html", lambda t: _re.sub(r'(·\s*)(\d+)(\s*<span class="dterm")',
                                                   lambda m: m.group(1) + str(int(m.group(2)) + 1) + m.group(3), t, count=1))
    assert "I02_totals_mismatch" in c and "methods.html header" in c["I02_totals_mismatch"]
    k = next(k for k in build.LAYERS if o["layers"].get(k))
    c = tampered("analysis.html", lambda t: _re.sub(r'(<a class="hb"[^>]*data-layer="' + k + r'" data-items=")(\d+)',
                                                    bump, t, count=1))
    assert "I02_totals_mismatch" in c and f"analysis.html {k}" in c["I02_totals_mismatch"]
    c = tampered("index.html", lambda t: _re.sub(r'(data-kf="formal_regulatory_decision" data-v=")(\d+)',
                                                 bump, t, count=1))
    assert "I02_totals_mismatch" in c and "Briefing formal_regulatory_decision" in c["I02_totals_mismatch"]
    c = tampered("build.json", lambda t: t.replace(f'"items_published": {len(items)}', f'"items_published": {len(items) + 1}'))
    assert "I02_totals_mismatch" in c


def _slot_item(id_, title, stype, mat, days, url):
    import datetime as _dt
    d = (_dt.date(2026, 12, 17) - _dt.timedelta(days=days)).isoformat()
    return {"id": id_, "title": title, "summary": "", "source": "x", "url": url, "layer": "regulation", "tier": "daily",
            "stype": stype, "materiality": mat, "date": d, "is_primary": True, "topics": []}


def test_regulatory_slot_takes_only_a_regulator_or_a_regulatory_decision_or_proposal():
    import datetime as _dt
    today = _dt.date(2026, 12, 17)
    hta_news = _slot_item("n1", "AI could help NHS pathologists detect more prostate cancers", "HTA / payer",
                          "news_commentary", 0, "https://www.nice.org.uk/a")
    mhra = _slot_item("m1", "MHRA seeks views on software and AI medical devices improvements", "Regulator",
                      "proposed_decision", 6, "https://www.gov.uk/government/consultations/b")
    # today's case: the HTA body's news item is not eligible; the regulator's proposal is (7-day window)
    sl = {x["layer"]: x for x in build.featured_slots({"featured_pool": [hta_news, mhra]}, today)}
    assert sl["regulation"]["item"]["id"] == "m1" and sl["regulation"]["days"] == build.FEATURED_OFFICIAL_DAYS == 30
    assert build.regulatory_slot_eligible(mhra) and not build.regulatory_slot_eligible(hta_news)
    # a formal regulatory decision qualifies whatever the source type; a secondary one only as the fallback
    press = _slot_item("p1", "Regulator clears AI triage software", "Industry press", "formal_regulatory_decision", 1,
                       "https://example.com/c")
    assert build.regulatory_slot_eligible(press)
    sl = {x["layer"]: x for x in build.featured_slots({"featured_pool": [hta_news, press]}, today)}
    assert sl["regulation"]["item"]["id"] == "p1" and sl["regulation"]["primary"] is False
    # nothing eligible: no Regulatory slot (no filler)
    sl = {x["layer"]: x for x in build.featured_slots({"featured_pool": [hta_news]}, today)}
    assert "regulation" not in sl
    # other domains are unchanged: a news item still fills its own domain's slot
    acc = dict(hta_news, id="a1", layer="access")
    assert {x["layer"]: x for x in build.featured_slots({"featured_pool": [acc]}, today)}["access"]["item"]["id"] == "a1"
    # the published rule says so
    assert ("The Regulatory slot takes only an item from a regulator, or one that reports a formal regulatory decision "
            "or a proposed decision.") in build.FEATURED_RULE_LINE


def test_access_fallback_does_not_read_an_hta_or_dual_role_body_name_as_a_regulatory_signal():
    def fallback(source, title, url="https://www.nice.org.uk/a"):
        it = {"id": "f", "title": title, "summary": "", "source": source, "url": url, "layer": "access"}
        return build.refine_access_layer([it])[0]["layer"]
    neutral = "AI could help NHS pathologists detect more prostate cancers"
    # an HTA or dual-role body's own feed, nothing regulatory in the text: HEOR & HTA, not regulation
    for body in ("NICE", "CADTH", "CDA-AMC", "G-BA", "IQWiG", "PBAC", "MSAC", "Zorginstituut", "Haute Autorite de Sante"):
        assert fallback(f"{body} news", neutral) == "heor", body
    assert fallback("x", "NICE says AI could help NHS pathologists") == "heor"           # the name in the title
    assert fallback("NICE news", "NICE expands funding for AI tools") == "access"         # a payment / coverage title
    assert fallback("x", "Hospitals pilot AI pathology tools") == "industry"             # no body name: unchanged
    # a real regulatory signal still counts, from such a body too; a regulator's own feed still counts
    assert fallback("NICE news", "NICE consultation on AI pathology tools") == "regulation"
    assert fallback("MHRA news", neutral, "https://www.gov.uk/x") == "regulation"
    # elsewhere the body names keep their meaning (the regulatory stream keeps an HTA body's position)
    assert build._REG_SIGNAL_RE.search("nice listens") and not build._REG_SIGNAL_FALLBACK_RE.search("nice news")
    assert build.TAXONOMY_VERSION in ("2.75", "2.76", "2.77", "2.78", "2.79", "2.80", "2.81", "2.82", "2.83", "2.84", "2.85", "2.86", "2.87")


def test_an_hta_body_news_item_is_heor_and_hta_news_never_regulatory_industry_or_a_decision():
    import datetime as _dt
    nice = {"id": "nn", "title": "AI could help NHS pathologists detect more prostate cancers", "summary": "",
            "source": "NICE news", "url": "https://www.nice.org.uk/a", "layer": "access", "tier": "daily",
            "date": "2026-12-17"}
    # the classifier as graded: HEOR & HTA, news / commentary, no decision type
    got = build.classify_for_eval(dict(nice, declared_layer="access"))
    assert (got["stage"], got["materiality"], got["decision_type"]) == ("heor", "news_commentary", "")
    # the build's chain: every later refiner run, it ends in HEOR & HTA (not Clinical, Industry or Regulatory)
    it = build.apply_classification_refiners([dict(nice)])[0]
    assert it["layer"] == "heor" and it["layer"] not in ("industry", "regulation", "clinical")
    it["stype"] = build.source_type(it)
    assert build.access_facets(dict(it, layer="access"))[0] == "" and build.materiality(it) == "news_commentary"
    # a payment or coverage title: Market access, still news with no decision type (never a coverage change)
    pay = build.apply_classification_refiners([dict(nice, id="np", title="NICE expands funding for AI tools")])[0]
    assert pay["layer"] == "access" and build.access_facets(pay)[0] == "" and build.materiality(pay) == "news_commentary"
    # counts: never a formal HTA recommendation or any decision (A6, the Briefing strip); never the Regulatory slot
    for x in (it, pay):
        x["materiality"] = build.materiality(x)
        assert x["materiality"] not in build.FORMAL_DECISIONS and x["materiality"] != "proposed_decision"

    def formal_counts(pool):
        """What A6 and the key-figure strip read, indexed directly so a renamed counter fails here: A6 items
        (decision_activity[domain][1]) and developments (decision_events[domain]); the strip (materiality,
        materiality_events)."""
        o = build.overview_stats([dict(x) for x in pool])
        a6 = [o["decision_activity"][k][1][m] + o["decision_events"][k].get(m, 0)
              for k in ("heor", "access") for m in build.FORMAL_DECISIONS]
        strip = [o["materiality"][m] + o["materiality_events"].get(m, 0) for m in build.FORMAL_DECISIONS]
        return sum(a6), sum(strip)
    assert formal_counts([it, pay]) == (0, 0)
    # control: the same items forced to a formal decision are counted, so the zero above is a real zero
    assert formal_counts([dict(it, materiality="formal_hta_recommendation"),
                          dict(pay, materiality="coverage_or_payment_change")]) == (4, 4)
    slots = build.featured_slots({"featured_pool": [dict(it, is_primary=True)]}, _dt.date(2026, 12, 17))
    assert all(x["layer"] != "regulation" for x in slots)


# --- text layer: what a screen reader or a style-free copy reads ---------------------------------------------------
_BLOCK_TAGS = set("p div li ul ol tr td th table thead tbody caption h1 h2 h3 h4 h5 h6 section article header footer "
                  "nav main aside figure figcaption details summary br hr dl dt dd form label button option select"
                  .split())
_VOID_TAGS = {"br", "hr", "img", "input", "meta", "link", "source", "wbr"}


def _css_free_text(page, marks=False):
    """The page's text with no CSS: text nodes in source order, a line break at each block element, inline elements
    joined with nothing between them (what assistive technology and a style-free copy read). The <head>, scripts,
    styles and aria-hidden subtrees are skipped; SVG <title> text is kept unless the SVG is aria-hidden. With
    marks=True each inline element boundary is marked U+2060, so _text_layer_defects can find words joined there."""
    import html.parser as _hp
    import re as _re

    class _P(_hp.HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.out, self.stack, self.skip, self.in_head = [], [], 0, False

        def handle_starttag(self, t, a):
            if t == "head":
                self.in_head = True
            if t in _VOID_TAGS:
                if t in _BLOCK_TAGS:
                    self.out.append("\n")
                return
            hid = t in ("script", "style", "template") or dict(a).get("aria-hidden") == "true"
            self.stack.append(hid)
            self.skip += hid
            if t in _BLOCK_TAGS:
                self.out.append("\n")
            elif marks and not self.in_head:
                self.out.append("\u2060")

        def handle_endtag(self, t):
            if t == "head":
                self.in_head = False
            if t in _VOID_TAGS:
                return
            if self.stack:
                self.skip -= self.stack.pop()
            if t in _BLOCK_TAGS:
                self.out.append("\n")
            elif marks and not self.in_head:
                self.out.append("\u2060")

        def handle_data(self, d):
            if not self.skip and not self.in_head:
                self.out.append(d)
    p = _P()
    p.feed(page)
    return "\n".join(_re.sub(r"\s+", " ", ln).strip() for ln in "".join(p.out).split("\n") if ln.strip())


def _text_layer_defects(text, item_texts=()):
    """Label doubling ("Institutional assessmentAssessment") and digit runs joined to words or to other figures
    ("Regulatory1419 items", "46RSS", "8▲4"). Text that comes from the items themselves (titles, sources) and figure
    numbers ("Figure A9.") are not page wording and are left out. Text marked at inline element boundaries
    (_css_free_text(marks=True)) is also checked for words joined there ("commentaryExample Daily"); this runs first,
    on item text too: a title or source joined to the next label is a defect as well."""
    import re as _re
    out = []
    for ln in text.split("\n"):
        for m in _re.finditer("[A-Za-z]\u2060+[A-Za-z]", ln):
            out.append(("joined words", ln[max(0, m.start() - 30):m.end() + 20].replace("\u2060", "|")))
    text = text.replace("\u2060", "")
    for t in sorted({x for x in item_texts if x}, key=len, reverse=True):
        text = text.replace(t, "\n")
    text = _re.sub(r"\bFigure [A-Z]\d+\.", "", text)
    text = _re.sub(r"@\w+", "", text)
    for ln in text.split("\n"):
        for m in _re.finditer(r"([a-z]+)([A-Z][a-z]+)", ln):
            if m.group(2).lower() in ln[:m.start(2)].lower():
                out.append(("doubled label", ln[max(0, m.start() - 30):m.end() + 10]))
        for m in _re.finditer(r"[A-Za-z][0-9]|[0-9][A-Za-z]|[0-9][▲▼±]", ln):
            out.append(("joined number", ln[max(0, m.start() - 30):m.end() + 20]))
    return out


def _report_item_texts(versions):
    """The item texts a report shows as published (titles, payment instruments, FDA devices, companies and numbers), left
    out of the text-layer check as the feed's own titles are. Everything else on a report page is page wording."""
    return [x for r in versions for x in
            [i.get(k) for i in r["regulatory"] + r["economic"] + r["trials"] for k in ("title", "source")]
            + [i.get(k) for i in r["fda_list"]["rows"] for k in ("device", "company", "number")]
            + [p["instrument"] for p in r["payment"]] + [v["name"] for p in r["payment"] for v in p["provisions"]] if x]


def test_text_layer_check_exempts_report_item_titles_only():
    own = _report_item_texts([_report(regulatory=[dict(_report()["regulatory"][0], title="FDA 510(k) cleared: Example, K261677")])])
    assert "CY2027 example final rule" in own and "K260001" in own and "Example AI" in own
    flags = lambda t: [k for k, _c in _text_layer_defects(t, own)]
    assert flags("CY2027 example final rule, CMS") == flags("FDA 510(k) cleared: Example, K261677 Decision") == []
    assert flags("Regulatory1419 items") == flags("CY2027 rule") == ["joined number"]          # page wording is still checked
    # the published report pages
    versions = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((_ROOT / "reports").glob("20*-v*.json"))]
    pages = sorted((_ROOT / "docs" / "reports").rglob("*.html"))
    assert versions and len(pages) >= 6
    for p in pages:
        assert _text_layer_defects(_css_free_text(p.read_text(encoding="utf-8"), marks=True), _report_item_texts(versions)) == [], p


def test_text_layer_check_flags_doubled_labels_and_joined_numbers():
    flags = lambda t: [k for k, _c in _text_layer_defects(t)]
    assert flags("Institutional assessmentAssessment") == ["doubled label"]
    assert flags("Routes to adoptionAdoption") == ["doubled label"]
    assert flags("Regulatory1419 items") == ["joined number"]
    assert flags("AI clinical studies 46RSS") == ["joined number"]
    assert flags("Research 8▲4") == ["joined number"]
    assert flags("Regulatory: 14 developments · 19 items · ▲2") == []
    assert flags("Figure A9. Trending terms") == [] and flags("Institutional assessment") == []


def _site_with_history():
    """The five pages as _render_site renders them, with 30 builds of history (A9 drawn) and two failed sources."""
    items, o = _pipeline()
    hist = [{"date": f"2026-11-{d:02d}", "total": 6, "layers": {"research": 2, "regulation": 3, "access": 1},
             "terms": {"scribe": 1}, "bodies": {}} for d in range(1, 31)]
    health = dict(_SITE_HEALTH, failed_kinds=[["News search", "access"], ["Official feed or page", "regulation"]])
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        home, analysis = build.overview_html(items, None, o, hist, "", cov_summary=_SITE_COV, health=health)
        build.render(items, [], [], "16 Dec 2026 07:13 UTC", home, "", "", health=health, o=o, analysis_extra=analysis,
                     built_iso="2026-12-16T07:13:00Z", history=hist,
                     n_jurisdictions=build.coverage_jurisdiction_count(_SITE_COV))
        return items, o, {fn: (build.DOCS / fn).read_text(encoding="utf-8") for _t, fn, _l in build.SITE_PAGES}
    finally:
        build.DOCS = saved


def test_page_text_has_no_doubled_labels_or_joined_numbers():
    items, o, pages = _site_with_history()
    own = [x for i in items for x in (i.get("title"), i.get("source"), i.get("publisher"), build.publisher_name(i))]
    for fn, page in pages.items():
        bad = _text_layer_defects(_css_free_text(page, marks=True), own)
        assert not bad, (fn, bad[:6])
    an = _css_free_text(pages["analysis.html"])
    # the short tab labels are visual only: the full label is read once
    assert "Institutional assessment" in an and "Institutional assessmentAssessment" not in an
    # dual counts read as "N developments · M items"
    e, n = o["layer_events"]["regulation"], o["layers"]["regulation"]
    if e != n:
        assert f"{e} developments · {n} items" in an


def test_dual_counts_have_a_separator_and_a_label():
    import re as _re
    assert _css_free_text(f"<p>{build.units_html(15, 19)}</p>") == "15 developments · 19 items"
    assert _css_free_text(f"<p>{build.units_html(7, 7)}</p>") == "7"
    o = {"layers": {k: 19 if k == "regulation" else 4 for k in build.LAYERS},
         "layer_events": {k: 15 if k == "regulation" else 4 for k in build.LAYERS}}
    bars = build.domain_bars_html(o, show_items=True, extra={"regulation": '<span class="pd up">▲2</span>'})
    reg = _re.search(r'<a class="hb"[^>]*data-layer="regulation"[^>]*>', bars).group(0)
    assert 'aria-label="Regulatory: 15 developments · 19 items · ▲2"' in reg
    txt = _css_free_text(bars)
    assert "Regulatory: 15 developments · 19 items · ▲2" in txt
    assert "Research: 4 developments" in txt
    assert _css_free_text(f"<p>{build.units_html(1, 6)}</p>") == "1 development \u00b7 6 items"
    # consecutive bars of one group are separated in the text layer
    assert "Regulatory: 15 developments \u00b7 19 items \u00b7 \u25b22 \u00b7 HEOR & HTA: 4 developments" in txt
    strip = build.domain_stack_html(o)
    assert "Regulatory 15 developments · 19 items" in _css_free_text(strip)
    assert 'aria-label="Regulatory: 15 developments · 19 items"' in strip


def test_a9_chart_is_hidden_from_assistive_technology_and_has_a_data_table():
    import re as _re
    rows = [{"date": f"2026-11-{d:02d}", "total": 6, "layers": {"research": 2, "regulation": 3, "access": 1},
             "terms": {}, "bodies": {}} for d in range(1, 31)]
    a9 = build.a9_html(rows)
    vis = a9.split('<div class="a9vis" aria-hidden="true">', 1)[1]
    assert "<svg" in vis.split("</figure>", 1)[0]                         # the chart and its legend: hidden
    assert 'role="img"' not in a9.split("<svg", 1)[1].split(">", 1)[0]
    tab = a9.split('<details class="a9d">', 1)[1].split("</details>", 1)[0]
    assert "<summary>Data table: items per build, last 30 builds</summary>" in tab
    body = tab.split("<tbody>", 1)[1]
    trs = _re.findall(r"<tr>(.*?)</tr>", body)
    assert len(trs) == 30
    cells = _re.findall(r"<td>(\d+\u2020?)</td>", trs[-1])
    head = _re.findall(r'<th scope="col">([^<]+)</th>', tab)
    assert head[0] == "Build" and head[-1] == "Total"
    want = [str(rows[-1]["layers"].get(k, 0) or build.ZERO_MARK) for k in build.LAYERS] + ["6"]
    assert cells == want and build.ZERO_MARK in cells and tab.count(build.ZERO_FOOTNOTE) == 1
    txt = _css_free_text(a9)
    assert not _text_layer_defects(txt), _text_layer_defects(txt)[:4]


# --- provenance columns ----------------------------------------------------------------------------------------------
def test_export_provenance_columns_cluster_lead_source_role_document_ref_link_status_and_geography():
    import json as _j, tempfile as _tf
    base = {"layer": "clinical", "date": "2026-12-16", "topics": [], "score": 1, "summary": ""}
    items = [
        dict(base, id="pm", title="t", url="https://pubmed.ncbi.nlm.nih.gov/12345678/", source="PubMed",
             stype="Journal / evidence", country="China", region="Asia-Pacific"),
        dict(base, id="mx", title="t", url="https://www.medrxiv.org/content/10.1101/2026.01.02.12345678v1?rss=1",
             source="medRxiv", stype="Preprint / research", is_primary=False, cluster_id="ev-pm"),
        dict(base, id="ct", title="t", url="https://clinicaltrials.gov/study/NCT01234567", source="ClinicalTrials.gov",
             stype="Trial registry"),
        dict(base, id="fr", title="t", layer="access", source="Federal Register", stype="Regulator",
             url="https://www.federalregister.gov/documents/2026/01/02/2026-12345/a-rule"),
        dict(base, id="ax", title="t", layer="research", url="https://arxiv.org/abs/2601.01234v1", source="arXiv",
             stype="Preprint / research"),
        dict(base, id="jd", title="t", url="https://journal.example/articles/a1", source="A journal",
             stype="Journal / evidence", summary="J Example. doi: 10.1000/example.0001."),
        dict(base, id="gu", title="t", layer="industry", url="https://news.google.com/rss/articles/CBMa", gnews=True,
             resolved_url=None, publisher_url="https://outlet.example", source="Q", stype="Industry press"),
        dict(base, id="gr", title="t", layer="industry", url="https://news.google.com/rss/articles/CBMb", gnews=True,
             resolved_url=None, source="Q", stype="Other"),
    ]
    saved = build.DOCS
    build.DOCS = Path(_tf.mkdtemp())
    try:
        build.write_export(items, "2026-12-16T07:13:00Z")
        js = _j.loads((build.DOCS / "data" / "feed-latest.json").read_text(encoding="utf-8"))
        head = (build.DOCS / "data" / "feed-latest.csv").read_text(encoding="utf-8-sig").splitlines()[0].split(",")
    finally:
        build.DOCS = saved
    assert js["fields"][-13:-8] == ["build_id", "generated_at", "cluster_lead", "source_role", "link_status"]
    assert head[-11:-8] == ["cluster_lead", "source_role", "link_status"]
    r = {x["id"]: x for x in js["items"]}
    assert [r[k]["source_ref"] for k in ("pm", "mx", "ct", "fr", "ax", "jd", "gu")] == [
        "PMID:12345678", "DOI:10.1101/2026.01.02.12345678", "NCT01234567", "FR:2026-12345", "arXiv:2601.01234",
        "DOI:10.1000/example.0001", ""]
    assert (r["pm"]["cluster_lead"], r["mx"]["cluster_lead"]) == ("yes", "no")
    assert [r[k]["source_role"] for k in ("pm", "mx", "ct", "fr", "gu", "gr")] == [
        "journal", "preprint", "trial registry", "official", "industry press", "other news/commentary"]
    assert [r[k]["link_status"] for k in ("pm", "gu", "gr")] == ["direct", "via Google News", "via Google News"]
    assert r["gu"]["url"].startswith("https://news.google.com/")
    assert (r["pm"]["country"], r["pm"]["region"]) == ("China", "Asia-Pacific")
    assert (r["mx"]["country"], r["mx"]["region"]) == ("not specified", "not specified")
    # 2026-12-23: the always-blank resolved_url and the deprecated is_primary are gone from both exports and the note
    for gone in ("resolved_url", "is_primary"):
        assert gone not in js["fields"] and gone not in head and gone not in js["notice"] and all(gone not in x for x in js["items"])
        assert gone in (_ROOT / "CHANGELOG.md").read_text(encoding="utf-8").split("removed columns", 1)[1][:600]
        assert gone not in (_ROOT / "TAXONOMY.md").read_text(encoding="utf-8")
    assert "cluster_lead" in js["notice"] and len(js["fields"]) == len(head) == len(js["items"][0])
    log = (_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "cluster_lead" in log and "source_role" in log and "link_status" in log


def test_document_identifier_only_from_the_item_own_metadata():
    ref = build.document_ref
    assert ref({"url": "https://pubmed.ncbi.nlm.nih.gov/123/"}) == "PMID:123"
    assert ref({"url": "https://www.medrxiv.org/content/10.1101/2026.01.02.123456v2.full"}) == "DOI:10.1101/2026.01.02.123456"
    assert ref({"url": "https://example.org/x", "summary": "see doi:10.1000/xyz123."}) == "DOI:10.1000/xyz123"
    assert ref({"url": "https://example.org/x", "title": "Trial NCT01234567 reports"}) == "NCT01234567"
    assert ref({"url": "https://news.google.com/rss/articles/CBMa", "gnews": True, "title": "A news report"}) == ""
    assert ref({"url": "https://example.org/x", "doc_id": "D-7"}) == "D-7"


def test_unresolved_google_news_links_carry_a_note_and_never_the_publisher_homepage():
    it = {"gnews": True, "resolved_url": None, "url": "https://news.google.com/rss/articles/CBMa",
          "publisher_url": "https://outlet.example"}
    assert build._via_gnews_html(it) == ' <span class="viagn-q">(via Google News)</span>'
    assert build.link_url(it) == it["url"] and build.link_url(it) != it["publisher_url"]
    assert build.link_status(it) == "via Google News"
    assert "(via Google News)</span>" in build.JS and "link via Google News" not in build.JS and "publisher_url" not in build.CLIENT_FIELDS


def test_a8_counts_not_specified_and_never_reads_a_publisher_location():
    items, o = _pipeline()
    gn = {"id": "gx", "title": "Hospital group expands AI scribe pilot", "summary": "", "layer": "industry",
          "url": "https://news.google.com/rss/articles/CBMx", "gnews": True, "source": "Q",
          "publisher": "Example India Daily", "publisher_url": "https://india-daily.example",
          "date": "2026-12-16", "tier": "daily"}
    assert build.country_of(gn) is None and build.region_of(gn) == ""
    o2 = build.overview_stats(items + [gn])
    ns = o2["macro_not_specified"]
    assert ns == sum(1 for i in items + [gn] if not build.MACRO.get(build.country_of(i) or "")) and ns >= 1
    _home, analysis = build.overview_html(items + [gn], None, o2, [], "")
    a8 = analysis.split("Regions and top countries", 1)[1].split("</figure>", 1)[0]
    assert '<p class="geo-ns">Not specified: ' in a8          # 2.76: a line under the regions, not a ranked bar


# --- build health: failures by category, never names -----------------------------------------------------------------
def test_failed_sources_are_described_by_category_without_names():
    line = build.failure_breakdown_line
    assert line([]) == "No source failed retrieval this build."
    assert line([["Official feed or page", "regulation"], ["News search", "access"], ["News search", "access"]]) == (
        "3 sources failed retrieval: 1 regulatory feed, 2 market-access news searches; regulation and market access "
        "may be under-counted.")
    assert line([["Database or API", ""]]) == "1 source failed retrieval: 1 database or API."
    assert line(None, 2) == "2 sources failed retrieval."
    cfg = {"rss": [{"name": "Reg A", "layer": "regulation"}], "gnews": [{"name": "Q1", "layer": "access"}]}
    kinds = {"Reg A": ["Official feed or page", "United Kingdom"], "Q1": ["News search", "Europe"]}
    assert build.failed_kinds(cfg, ["Q1", "Reg A"], kinds) == [["News search", "access"],
                                                                ["Official feed or page", "regulation"]]
    _items, _o, pages = _site_with_history()
    me = pages["methods.html"]
    want = "2 sources failed retrieval: 1 market-access news search, 1 regulatory feed; market access and " \
           "regulation may be under-counted."
    val = me.split('id="validation"', 1)[1]
    assert want in val.split("</section>", 1)[0]
    for fn, pg in pages.items():
        assert want in pg.split('<details class="discmore">', 1)[1].split("</details>", 1)[0], fn


# --- wording ---------------------------------------------------------------------------------------------------------
def test_design_preprint_and_about_wording():
    assert build.DESIGN_DISPLAY == {"Discovery": "Preprint, not peer-reviewed",
                                    "Not stated": "Design not stated in title or summary",
                                    "Trial registration": "Trial registration, no results"}
    pre = {"id": "p", "title": "A model", "summary": "", "layer": "research", "url": "https://arxiv.org/abs/1",
           "source": "arXiv", "etype": "Preprint"}
    # 2.78: a preprint naming no design reads "Design not identified"; that it is a preprint is its record status
    assert build.evidence_maturity(pre) == (0, "Discovery") and build.design_display(dict(pre, maturity_lab="Discovery")) \
        == build.DESIGN_NOT_STATED
    assert build.record_status(pre) == "preprint" and build.RECORD_STATUS_LABEL["preprint"] == "Preprint (not peer-reviewed)"
    assert build.ABOUT_NOT_SUBSTITUTE == ("It is not a substitute for regulatory assessment, critical appraisal of "
                                          "evidence, HTA or reimbursement analysis.")
    _i, _o, pages = _site_with_history()
    assert build.ABOUT_NOT_SUBSTITUTE in pages["about.html"]
    joined = "".join(pages.values())
    assert "not identified (title/metadata)" not in joined
    assert "Preprint / early research" not in joined


def test_methods_validation_holds_build_health_m1_and_m2():
    import re as _re
    _items, _o, pages, _j = _render_site()
    va = pages["methods.html"].split('id="validation"', 1)[1].split('id="limitations"', 1)[0]
    assert _re.findall(r'<span class="fig-n">Figure (M\d)\.</span>', va)[:1] == ["M1"]   # M2 needs source rows
    assert "Good classification accuracy does not imply complete decision coverage." in va
    assert ">Build health</h3>" in va and va.index(">Build health</h3>") < va.index("Figure M1.")


def test_evidence_sections_results_heading_topic_columns_and_download_line():
    import re as _re
    items, o, pages, _j = _render_site()
    ev = pages["evidence.html"]
    srch = ev.split('id="ev-search"', 1)[1].split("</section>", 1)[0]
    for want in ('id="q"', 'id="sort"', 'class="dchip cat', "More filters", 'id="activef"', 'id="count"', 'id="freset"'):
        assert want in srch, want
    _iw = f' ({len(items)} items)' if len(items) != o["events_total"] else ""
    assert (f'<h2 class="sec-h" id="res-h"><span id="res-n">{o["events_total"]}</span> '
            f'{build.dterm("developments")}<span id="res-i">{_iw}</span> match</h2>') in ev
    assert "if(rn) rn.textContent=nev; if(rw) rw.textContent=dw; if(ri) ri.textContent=iw;" in ev
    assert "class=\"card crow" in ev and '<div class="c-l">' in ev and '<div class="c-r">' in ev
    fol = ev.split('id="ev-follow"', 1)[1].split("</section>", 1)[0]
    assert fol.count('<div class="tpc-col">') == len(build.TOPIC_COLUMNS) == 3
    heads = _re.findall(r'<h3 class="tpc-h">([^<]+)</h3>', fol)
    assert heads[0] == "Evidence" and "Authorisation and coverage" in heads and "Clinical areas" in heads
    assert ('<p class="dl-line">Download this build — <a href="data/feed-latest.csv" download>CSV</a> · '
            in ev)
    assert 'class="activestrip"' not in ev


def test_old_analysis_anchors_redirect_to_the_new_sections():
    import re as _re
    _items, _o, pages, _j = _render_site()
    amap = json.loads(_re.search(r"var M=(\{.*?\});", pages["index.html"]).group(1))
    for old, new in build.ANCHOR_ALIASES.items():
        assert amap[old] == (new if ".html" in new else f"analysis.html#{new}"), old
        if ".html" not in new:
            assert f'id="{new}"' in pages["analysis.html"], new
    assert amap["an-reliability"] == "methods.html#validation" and 'id="validation"' in pages["methods.html"]
    for old in ("an-landscape", "an-overview", "an-decisions", "an-assessment", "an-geography", "an-adoption"):
        assert amap[old].startswith("analysis.html#") and not amap[old].startswith("analysis.html#an-"), old
    # the Briefing's own tab name is not sent to the Analysis panel of the same name
    assert "overview" not in amap
    for old, new in build.METHODS_ALIASES.items():
        if old not in build.ANCHOR_ALIASES:
            assert amap[old] == f"methods.html#{new}", old
    # on the Analysis page an old anchor is renamed in place (the back button keeps working)
    assert "history.replaceState(null,'','#'+A[h])" in pages["analysis.html"]
    assert "f();window.addEventListener('hashchange',f);" in pages["analysis.html"]          # in-page links too
    a = json.loads(_re.search(r"var A=(\{.*?\});", pages["analysis.html"]).group(1))
    assert a == build.ANCHOR_ALIASES


def test_validator_checks_tab_order_one_h1_and_no_section_numbers():
    items, o, pages, joined = _render_site()
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items),
            "check_links": False}
    run = lambda h: {i.code for i in validate_build.run_validation(
        items, o, _SITE_HEALTH, dict(meta), build, rendered_html=h).issues}
    assert not {c for c in run(joined) if c.startswith("P01")}
    swapped = joined.replace('href="analysis.html" data-tab="analysis"', 'href="@@" data-tab="analysis"').replace(
        'href="evidence.html" data-tab="feed"', 'href="analysis.html" data-tab="feed"').replace(
        'href="@@" data-tab="analysis"', 'href="evidence.html" data-tab="analysis"')
    assert "P01_tab_order" in run(swapped)
    assert "P01_h1" in run(joined.replace('<h1 class="ptitle">About</h1>', '<h1 class="ptitle">About</h1><h1>x</h1>'))
    assert "P01_section_numbers" in run(joined.replace('<p class="sec-l">Purpose</p>', '<p class="sec-l">1 Purpose</p>'))


def test_a6_adoption_procurement_column_shows_developments_and_zeros():
    import re as _re
    assert build.A6_COLS[-1] == ("adoption_procurement", "Adoption / procurement")
    assert "adoption_procurement" not in build.A6_COVERAGE
    items, o = _pipeline()
    _home, analysis = build.overview_html(items, None, o, [], "", cov_summary=_SITE_COV)
    tab = analysis.split("Activity, formal decisions and source coverage", 1)[1].split("</table>", 1)[0]
    assert '<th scope="col">Adoption / procurement</th></tr></thead>' in tab
    rows = _re.findall(r'<tr><th scope="row">([^<]+)</th>(.*?)</tr>', tab)
    assert len(rows) == len([k for k in build.DECISION_STAGES if k in o["decision_activity"]])
    de = o.get("decision_events") or {}
    for (label, cells), k in zip(rows, [k for k in build.DECISION_STAGES if k in o["decision_activity"]]):
        last = _re.findall(r"<td[^>]*>(.*?)</td>", cells)[-1]
        n = o["decision_activity"][k][1].get("adoption_procurement", 0)
        v = (de.get(k) or {}).get("adoption_procurement", n) if de else n
        assert (last == build.ZERO_MARK) if not v else (_parse_units(_text(last)) == (v, n)), (label, last)
        assert 'class="fd"' not in cells.split("<td")[-1]                  # not a formal decision: never highlighted
    cov = tab.split('<tr class="covrow">', 1)[1].split("</tr>", 1)[0]
    assert cov.endswith("<td>—</td>")                                   # not applicable in the coverage row


def test_briefing_dateline_header_and_build_json_share_the_build_time():
    import datetime as _dt
    import re as _re
    built = _dt.datetime(2026, 12, 16, 7, 13, tzinfo=_dt.timezone.utc)
    iso = built.strftime("%Y-%m-%dT%H:%M:%SZ")
    items, o = _pipeline()
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        home, analysis = build.overview_html(items, None, o, [], "", health=_SITE_HEALTH, built_at=built)
        build.render(items, [], [], built.strftime("%d %b %Y %H:%M UTC"), home, "", "", health=_SITE_HEALTH, o=o,
                     analysis_extra=analysis, built_iso=iso)
        build.write_manifest(items, dict(_SITE_HEALTH), built_iso=iso)
        page = (build.DOCS / "index.html").read_text(encoding="utf-8")
        man = json.loads((build.DOCS / "build.json").read_text(encoding="utf-8"))
        joined = build.read_rendered_pages()
    finally:
        build.DOCS = saved
    assert man["generated_at"] == iso
    assert f'data-built="{iso}"' in page and "<b>Updated 16 Dec 2026 07:13 UTC</b>" in page
    assert "Daily briefing · Wednesday 16 December 2026</p>" in _html_unescape(page)
    meta = {"generated_at": iso, "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items), "check_links": False}
    run = lambda h: {i.code for i in validate_build.run_validation(
        items, o, _SITE_HEALTH, dict(meta), build, rendered_html=h).issues}
    assert "R09_build_time" not in run(joined)
    assert "R09_build_time" in run(joined.replace("<b>Updated 16 Dec 2026 07:13 UTC", "<b>Updated 16 Dec 2026 07:58 UTC"))
    assert "R09_build_time" in run(joined.replace("16 December 2026</p>", "15 December 2026</p>"))
    assert "R01_event_count" not in run(joined)
    e = o["events_total"]
    assert "R01_event_count" in run(joined.replace(f'<span class="tabcount">({e})</span>',
                                                   f'<span class="tabcount">({e + 5})</span>', 1))


def test_failed_news_search_and_openfda_endpoint_count_as_failed_sources_in_source_status():
    # 2026-12-16 live build: a failure line whose prefix is not the configured source name ("<name> (via Google
    # News): ...", "openFDA <endpoint>: ...") counted in the failed total but not in the source status tables, so
    # build.json said 1 failed source and the status tables 0 failed, and B04 fired. Every failure line now resolves
    # to its configured source.
    import json as _j
    fda = "FDA — AI device authorisations"
    dead = ["Q1 (via Google News): ConnectionError: HTTPSConnectionPool read timed out",
            "openFDA 510(k): HTTP 500 [api.fda.gov/device/510k]",
            "openFDA De Novo: HTTP 500 [api.fda.gov/device/classification]"]          # one source, two endpoints
    exp = [e["name"] for grp in build.SOURCE_GROUPS_ALL for e in _ss_cfg().get(grp, [])] + ["arXiv", fda]
    assert build.failed_source_name(dead[0], exp) == "Q1" and build.failed_source_name(dead[0]) == "Q1"
    assert build.failed_source_name(dead[1], exp) == fda == build.failed_source_name(dead[2])
    assert build.failed_source_name("D2: HTTP 500 [example.org]", exp) == "D2"
    h = _stdout_of(lambda: build.diagnostics(_sh_items(), _ss_cfg(), dead, [], qa_dropped={}))[1]
    assert set(h["failed"]) == {"Q1", fda}
    ss = h["source_status"]
    assert ss["totals"]["failed"] == len(h["failed"]) == 2
    assert ss["by_type"]["News search"]["failed"] == 1
    assert sum(r["failed"] for r in ss["by_jurisdiction_group"].values()) == 2
    assert set(h["detail"]) == {"Q1", fda}                                  # the private error detail: same names
    # rendered tables, build.json and the validator agree
    items, o = _pipeline()
    docs = Path(tempfile.mkdtemp())
    saved = build.DOCS
    try:
        build.DOCS = docs
        build.render(items, [], dead, "16 Dec 2026 18:33 UTC", health=h, o=o)
        build.write_manifest(_sh_items(), h)
    finally:
        build.DOCS = saved
    page = build.read_rendered_pages(docs)
    m = _j.loads((docs / "build.json").read_text(encoding="utf-8"))
    assert m["source_status"]["totals"]["failed"] == m["failed_sources"] == 2
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": 5, "check_links": False,
            "docs_dir": str(docs)}
    run = lambda hh: [i for i in validate_build.run_validation(_sh_items(), build.overview_stats(_sh_items()), hh, meta,
                                                                build, rendered_html=page).issues
                      if i.code == "B04_source_status_mismatch"]
    assert run(h) == []
    # today's shape (the failed name as the old parser read it) is still caught, and the detail says why
    old = _j.loads(_j.dumps(h))
    old["failed"] = ["Q1 (via Google News)"]
    old["source_status"]["totals"]["failed"] = 0
    b04 = run(old)
    assert b04 and "match no configured source" in b04[0].detail


# --- classification rules (2.76) ---------------------------------------------------------------------------------------
def _it(title, layer, stype, **kw):
    """A synthetic item with an explicit source type (no real source names)."""
    base = {"id": kw.pop("id", "x" + str(abs(hash(title)) % 10 ** 8)), "title": title, "summary": "", "layer": layer,
            "url": "https://example.org/" + str(abs(hash(title)) % 10 ** 8), "source": "Example source",
            "stype": stype, "date": "2026-12-16", "tier": "daily"}
    base.update(kw)
    return base


def test_failure_line_names_one_category_once_and_lists_a_mix():
    line = build.failure_breakdown_line
    other = ["Other feed or page", "clinical"]
    assert line([other, other, other]) == ("3 sources failed retrieval, all clinical-evidence feeds or pages; "
                                           "clinical evidence may be under-counted.")
    assert line([["Official feed or page", "regulation"], ["News search", "access"], ["News search", "access"]]) == (
        "3 sources failed retrieval: 1 regulatory feed, 2 market-access news searches; regulation and market access "
        "may be under-counted.")
    assert line([["Database or API", ""]]) == "1 source failed retrieval: 1 database or API."
    assert line([other]) == ("1 source failed retrieval: 1 clinical-evidence feed or page; clinical evidence may be "
                             "under-counted.")
    assert line(None, 2) == "2 sources failed retrieval." and line([]) == "No source failed retrieval this build."


def test_text_layer_flags_letters_joined_at_element_boundaries():
    flags = lambda h: [k for k, _c in _text_layer_defects(_css_free_text(h, marks=True))]
    assert flags('<p><span class="b">News / commentary</span><span class="s">Example Daily</span></p>') == ["joined words"]
    assert flags('<p>AI in Health<span aria-hidden="true">·</span>Evidence Monitor</p>') == ["joined words"]
    assert flags('<p><span class="b">News / commentary</span> <span class="s">Example Daily</span></p>') == []
    assert flags('<p><b>Failed sources.</b> Three failed.</p>') == []
    # the boundary marks never reach the plain text
    assert "⁠" not in _css_free_text('<p><span>a</span><span>b</span></p>')


def test_site_name_and_badge_source_read_with_a_separator():
    _items, _o, pages = _site_with_history()
    for fn, page in pages.items():
        txt = _css_free_text(page)
        assert "AI in Health · Evidence Monitor" in txt, fn
        assert "AI in HealthEvidence" not in txt, fn
    e = {"lead": _it("A development", "industry", "Industry press", materiality="news_commentary"), "group": False,
         "title": "A development", "publisher": "Example Daily", "date": "2026-12-16", "items": [], "also": []}
    row = _css_free_text(build.latest_row_html(e))
    assert "News / commentary · Secondary report · Example Daily" in row, row


def test_a8_not_specified_is_a_line_not_a_ranked_bar():
    items, o = _pipeline()
    gn = {"id": "gx", "title": "Hospital group expands AI scribe pilot", "summary": "", "layer": "industry",
          "url": "https://news.google.com/rss/articles/CBMx", "gnews": True, "source": "Q",
          "publisher": "Example Daily", "date": "2026-12-16", "tier": "daily"}
    o2 = build.overview_stats(items + [gn])
    _home, analysis = build.overview_html(items + [gn], None, o2, [], "")
    a8 = analysis.split("Regions and top countries", 1)[1].split("</figure>", 1)[0]
    assert '<div class="tn">Not specified</div>' not in a8
    assert f'<p class="geo-ns">Not specified: {o2["macro_not_specified"]} items' in a8
    assert a8.index('class="geo-ns"') < a8.index("By country")


# rule 1: reported is not confirmed
def test_an_authorisation_reported_elsewhere_is_unconfirmed():
    t = "ExampleCo receives NMPA approval for its AI imaging software"
    news = _it(t, "regulation", "Other", gnews=True, url="https://news.google.com/rss/articles/CBMa")
    press = _it(t, "regulation", "Industry press")
    own = _it(t, "regulation", "Regulator")
    assert build.classify_evidence(news)[0] == "Reported authorisation (unconfirmed)"
    assert build.classify_evidence(press)[0] == "Reported authorisation (unconfirmed)"
    assert build.classify_evidence(own)[0] == "Regulatory authorisation"
    assert build.materiality(dict(news, etype=None)) == "news_commentary"
    assert build.materiality(own) == "formal_regulatory_decision"


def test_a_decision_type_needs_the_deciding_body_channel():
    t = "CMS expands its prior authorization model for AI review of claims"
    press = _it(t, "access", "Industry press")
    news = _it(t, "access", "Other", gnews=True)
    payer = _it(t, "access", "HTA / payer")
    assert build.access_facets(payer)[0] == "Coverage"
    assert build.access_facets(press)[0] == "" and build.access_facets(news)[0] == ""
    assert build.materiality(press) == "news_commentary"


# rule 2: payment is not coverage
def test_payment_coverage_and_coding_are_separate_evidence_types():
    ev = lambda t, st="HTA / payer", **kw: build.classify_evidence(_it(t, "access", st, **kw))[0]
    assert ev("CY2027 OPPS final rule: payment for ExampleAI", native_payer=True,
              decision_status="decision") == "Payment policy"
    assert ev("Physician fee schedule sets a payment rate for AI analysis") == "Payment policy"
    assert ev("New technology add-on payment approved for an AI triage tool") == "Payment policy"
    assert ev("Medicare finalizes national coverage determination for AI-assisted screening") == "Coverage determination"
    assert ev("Contractor issues local coverage determination (LCD) for AI imaging") == "Coverage determination"
    assert ev("New CPT code assigned for AI-assisted analysis") == "Coding"
    assert ev("Insurer expands reimbursement for remote monitoring") == "Coverage or payment (unspecified)"
    for et in build.PAYMENT_ETYPES:
        assert build.materiality_from("access", "HTA / payer", et, "") == "coverage_or_payment_change", et
        assert build.materiality_from("access", "Industry press", et, "") == "news_commentary", et


def test_a6_shows_the_coverage_or_payment_split():
    items, o = _pipeline()
    docs = [_it(f"CY2027 OPPS final rule: payment for Example tool {k}", "access", "HTA / payer", id=f"op{k}",
                native_payer=True, decision_status="decision", doc_id="2026-00001", doc_label="CY2027 OPPS final rule",
                url=f"https://www.federalregister.gov/documents/2026/11/01/2026-00001/x#p-{k}") for k in range(4)]
    docs.append(_it("CY2027 PFS final rule: payment for Example tool 9", "access", "HTA / payer", id="pf9",
                    native_payer=True, decision_status="decision", doc_id="2026-00002",
                    doc_label="CY2027 PFS final rule",
                    url="https://www.federalregister.gov/documents/2026/11/01/2026-00002/y#p-9"))
    base = sum(1 for i in items if build.materiality(i) == "coverage_or_payment_change"
               and build.classify_evidence(i)[0] == "Payment policy")
    allit = items + docs
    for i in allit:
        i.setdefault("source", "Example source")
    o2 = build.overview_stats(allit)
    _home, analysis = build.overview_html(allit, None, o2, [], "")
    a6 = analysis.split("Activity, formal decisions and source coverage", 1)[1].split("</figure>", 1)[0]
    split = a6.split('<p class="a6-split">', 1)[1].split("</p>", 1)[0]
    for lbl in build.PAYMENT_ETYPES:
        assert lbl in split, lbl
    assert f"Payment policy: {base + 5}" in _css_free_text(f"<p>{split}</p>")
    nd = sum(1 for i in items if build.materiality(i) == "coverage_or_payment_change")
    assert f"Coverage or payment: {nd + 5} developments from {nd + 2} documents" in _css_free_text(a6)
    a7 = analysis.split("Payers, health systems and pathways", 1)[1].split("</figure>", 1)[0]
    assert "5 developments from 2 documents" in _css_free_text(a7)


# rule 3: provisions carry their parent document
def test_provisions_carry_their_parent_document():
    docs = [_it(f"CY2027 OPPS final rule: payment for Example tool {k}", "access", "HTA / payer", id=f"op{k}",
                native_payer=True, decision_status="decision", doc_id="2026-00001", doc_label="CY2027 OPPS final rule",
                url=f"https://www.federalregister.gov/documents/2026/11/01/2026-00001/x#p-{k}") for k in range(4)]
    lone = _it("A single news item", "industry", "Industry press", id="n1")
    build.assign_parent_docs(docs + [lone])
    assert docs[0]["parent_doc"] == "CY2027 OPPS final rule" and docs[0]["parent_doc_id"] == "FR:2026-00001"
    assert build.parent_doc_line(docs[2]) == "1 of 4 provisions in CY2027 OPPS final rule"
    assert "parent_doc" not in lone and build.parent_doc_line(lone) == ""
    assert "pdoc" in build.CLIENT_FIELDS and docs[1]["pdoc"] == "1 of 4 provisions in CY2027 OPPS final rule"
    e = build.front_entry([docs[1]])
    assert "1 of 4 provisions in CY2027 OPPS final rule" in _css_free_text(build.latest_row_html(e))
    assert "1 of 4 provisions in CY2027 OPPS final rule" in _css_free_text(build.featured_card_html(e, "Market access"))
    assert "${i.pdoc?" in build.JS


def test_export_carries_the_parent_document():
    import json as _j
    docs = [_it(f"CY2027 OPPS final rule: payment for Example tool {k}", "access", "HTA / payer", id=f"op{k}",
                native_payer=True, decision_status="decision", doc_id="2026-00001", doc_label="CY2027 OPPS final rule",
                url=f"https://www.federalregister.gov/documents/2026/11/01/2026-00001/x#p-{k}") for k in range(2)]
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.assign_parent_docs(docs)
        build.write_export(docs, built_iso="2026-12-17T07:00:00Z")
        d = _j.loads((build.DOCS / "data" / "feed-latest.json").read_text(encoding="utf-8"))
    finally:
        build.DOCS = saved
    assert d["fields"][-8:-6] == ["parent_doc", "parent_doc_id"]
    assert {(r["parent_doc"], r["parent_doc_id"]) for r in d["items"]} == {("CY2027 OPPS final rule", "FR:2026-00001")}


# rule 4: professional bodies
def test_professional_body_guidance_is_never_a_regulator_or_a_decision():
    t = "AMA issues guidance on AI regulatory sandboxes, with six core elements"
    for st in ("Industry press", "Regulator", "Other"):
        it = _it(t, "regulation", st)
        assert build.classify_evidence(it)[0] == "Professional-body guidance", st
        assert build.materiality(it) != "formal_regulatory_decision", st
    soc = _it("Royal College of Radiologists publishes principles for AI in imaging", "regulation", "Industry press")
    assert build.classify_evidence(soc)[0] == "Professional-body guidance"
    rep = _it("American Medical Association guidance responds to the MHRA AI Airlock", "regulation", "Industry press")
    c = build._body_role_counts([rep])
    assert c["regulator"] == [] and ("AMA", 1) in c["professional"]
    plain = _it("MHRA opens the AI Airlock to a second cohort", "regulation", "Regulator")
    assert ("MHRA", 1) in build._body_role_counts([plain])["regulator"]


# rule 5: economic content is HEOR & HTA
def test_economic_titles_go_to_heor_not_clinical_evidence():
    ev = lambda t, layer="clinical": build.classify_for_eval(
        {"title": t, "source": "PubMed", "url": "https://pubmed.ncbi.nlm.nih.gov/1/", "declared_layer": layer})
    a = ev("AI-driven cost modelling with neural distribution estimation for hospital stays")
    assert (a["stage"], a["evidence_type"]) == ("heor", "Methodology"), a
    for t in ("Resource use after AI triage in emergency departments",
              "Cost-utility of AI-assisted diabetic retinopathy screening",
              "Cost-effectiveness of an AI sepsis alert"):
        g = ev(t)
        assert (g["stage"], g["evidence_type"]) == ("heor", "Economic evaluation"), (t, g)
    g = ev("Budget impact of AI mammography reading in a national programme")
    assert g["stage"] == "heor" and g["evidence_type"] in ("Budget impact", "Economic evaluation"), g
    r = ev("Cost modelling with transformers for hospital billing", "research")
    assert r["stage"] == "heor", r
    assert ev("AI triage in emergency departments: a cohort study")["stage"] == "clinical"


# rule 6 (2.78): a trial registration is a record status, not a study design
def test_trial_registrations_are_not_a_study_design():
    reg = _it("AI-assisted mobilisation after surgery", "clinical", "Trial registry",
              url="https://clinicaltrials.gov/study/NCT00000001", etype="Trial registry")
    assert build.evidence_maturity(reg) == (2, "Trial registration")
    assert build.design_display(dict(reg, maturity_lab="Trial registration")) == build.DESIGN_NOT_STATED
    pro = _it("A prospective study of AI alerts", "clinical", "Journal / evidence", etype="Journal study")
    rnd = dict(reg, id="r3", title="AI and safety in surgery: a randomized controlled trial")
    items = [dict(reg, id="r1"), dict(reg, id="r2", title="Another registered AI trial"), dict(pro, id="p1"), rnd]
    for i in items:
        i["maturity"], i["maturity_lab"] = build.evidence_maturity(i)
    got = dict(build.clinical_design_breakdown(items))
    assert got == {build.DESIGN_NOT_STATED: 2, "Prospective": 1, "RCT": 1}, got        # a registration keeps its design
    assert dict(build.clinical_record_status_breakdown(items)) == {"Trial registry record": 3,
                                                                   "Journal-indexed article": 1}


def test_taxonomy_276():
    assert build.TAXONOMY_VERSION in ("2.76", "2.77", "2.78", "2.79", "2.80", "2.81", "2.82", "2.83", "2.84", "2.85", "2.86", "2.87")
    import validate_build as vb
    for et in ("Reported authorisation (unconfirmed)", "Professional-body guidance") + tuple(build.PAYMENT_ETYPES):
        assert et in vb._KNOWN_ETYPES, et
    assert "Payment / coverage" not in vb._KNOWN_ETYPES
    assert "Trial registration" in vb._MATURITY_VOCAB


# --- evidence depth and validation (2.77) -----------------------------------------------------------------------------
def _it7(title, layer, stype, **kw):
    """A synthetic item with an explicit source type (no real source names)."""
    h = str(abs(hash((title, layer, stype))) % 10 ** 8)
    base = {"id": kw.pop("id", "y" + h), "title": title, "summary": "", "layer": layer,
            "url": "https://example.org/" + h, "source": "Example source", "stype": stype, "date": "2026-12-16",
            "tier": "daily"}
    base.update(kw)
    return base


# 0a: decision types at the deciding body's own channel
def test_official_channels_carry_a_real_decision_type():
    f = lambda t, layer, st, **kw: build.access_facets(_it7(t, layer, st, **kw))[0]
    assert f("CY2027 payment rule: payment for Example tool", "access", "HTA / payer", native_payer=True,
             decision_status="decision", doc_label="CY2027 OPPS final rule") == "Payment policy"
    assert f("Payer finalizes national coverage determination for AI screening", "access", "HTA / payer") == "Coverage"
    assert f("New CPT code assigned for AI-assisted analysis", "access", "HTA / payer") == "Payment / coding"
    assert f("FDA 510(k) cleared: Example AI triage software", "regulation", "Regulator") == "Authorisation"
    assert f("Example AI imaging tool: health technology assessment report", "heor", "HTA / payer",
             etype="HTA report") == "HTA recommendation"
    # reported elsewhere: still blank (2.76)
    assert f("FDA 510(k) cleared: Example AI triage software", "regulation", "Industry press") == ""
    assert f("New CPT code assigned for AI-assisted analysis", "access", "Industry press") == ""
    assert f("Regulator publishes AI guidance", "regulation", "Regulator") == ""
    assert "Payment policy" in build._MAT_COVERAGE_DT


def test_decision_type_is_graded_again_in_gold():
    import json as _j
    rows = [g for n in ("classification_gold.json", "classification_gold_rolling.json")
            for g in _j.loads((_ROOT / n).read_text(encoding="utf-8"))["items"] if g.get("expect_decision_type")]
    kinds = {g["expect_decision_type"] for g in rows}
    assert sum(1 for g in rows if g["expect_decision_type"] == "Payment policy") >= 2, kinds
    assert "Authorisation" in kinds, kinds


# 0b: the A6 split counts official formal items only
def test_a6_payment_split_counts_only_official_formal_items():
    items, o = _pipeline()
    off = _it7("CY2027 payment rule: payment for Example tool 1", "access", "HTA / payer", id="pp1",
               native_payer=True, decision_status="decision", doc_label="CY2027 OPPS final rule")
    news = _it7("Trade press: CY2027 OPPS final rule sets separate payment for Example tool", "access",
                "Industry press", id="pp2")
    assert build.classify_evidence(news)[0] == "Payment policy" and build.materiality(news) == "news_commentary"
    base = sum(1 for i in items if build.materiality(i) == "coverage_or_payment_change"
               and build.classify_evidence(i)[0] == "Payment policy")
    allit = items + [off, news]
    _home, analysis = build.overview_html(allit, None, build.overview_stats(allit), [], "")
    split = analysis.split('<p class="a6-split">', 1)[1].split("</p>", 1)[0]
    assert f"Payment policy: {base + 1}" in _css_free_text(f"<p>{split}</p>")


# A: study design from structured metadata
def test_publication_type_decides_the_design_before_title_rules():
    sd = lambda t, pt=None, layer="clinical", st="Journal / evidence", **kw: build.study_design(
        _it7(t, layer, st, pubtype=pt or [], **kw))
    assert sd("An AI tool for sepsis", ["Journal Article", "Randomized Controlled Trial"]) == ("rct", [], "pubtype")
    assert sd("A retrospective study of AI triage", ["Journal Article", "Randomized Controlled Trial"]) == \
        ("rct", ["retrospective"], "pubtype")
    assert sd("AI in radiology", ["Meta-Analysis", "Systematic Review"]) == ("meta_analysis", ["systematic_review"],
                                                                            "pubtype")
    assert sd("AI in radiology", ["Systematic Review"])[0] == "systematic_review"
    assert sd("Deep learning for fractures", ["Validation Study"])[:3:2] == ("external_validation", "pubtype")
    assert sd("A prospective cohort of AI alerts", ["Observational Study"]) == ("prospective", [], "pubtype")
    assert sd("AI alerts in practice", ["Observational Study"]) == ("real_world", [], "pubtype")
    # title rules when the publication type names no design
    assert sd("Diagnostic accuracy of an AI reader for mammography", ["Journal Article"]) == \
        ("diagnostic_accuracy", [], "title rule")
    assert sd("External validation of a sepsis model: a retrospective study") == \
        ("external_validation", ["retrospective"], "title rule")
    assert sd("A model for ward rounds") == ("not_stated", [], "none")
    # a protocol names its own design; prospective only when it names none
    assert sd("Protocol for a retrospective cohort study of AI triage", etype="Study protocol") == \
        ("retrospective", [], "title rule")
    assert sd("Protocol for an AI triage study", etype="Study protocol") == ("prospective", [], "title rule")
    # 2.78: a preprint or a registration is read like any other study; its record status is separate
    assert sd("A model", st="Preprint / research", layer="research", etype="Preprint") == ("not_stated", [], "none")
    assert sd("A retrospective study of a model", st="Preprint / research", layer="research", etype="Preprint") == \
        ("retrospective", [], "title rule")
    assert sd("AI-assisted mobilisation", st="Trial registry", etype="Trial registry",
              url="https://clinicaltrials.gov/study/NCT00000001") == ("not_stated", [], "none")
    assert sd("Cost-effectiveness of AI screening", etype="Economic evaluation")[0] == "economic_evaluation"
    # study design applies to Clinical evidence and Research only
    assert sd("Cost-effectiveness of AI screening", layer="heor", etype="Economic evaluation") == \
        ("not applicable", [], "none")
    assert sd("Industry raises funds", layer="industry", st="Industry press") == ("not applicable", [], "none")
    assert set(build.STUDY_DESIGNS) == {"rct", "prospective", "retrospective", "diagnostic_accuracy",
                                        "external_validation", "real_world", "systematic_review", "meta_analysis",
                                        "economic_evaluation"}


def test_design_is_exported_with_its_source_and_tags_and_defined_in_methods():
    import json as _j
    it = _it7("A retrospective study of AI triage", "clinical", "Journal / evidence",
              pubtype=["Randomized Controlled Trial"], etype="Journal study")
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.write_export([it], built_iso="2026-12-17T07:00:00Z")
        d = _j.loads((build.DOCS / "data" / "feed-latest.json").read_text(encoding="utf-8"))
    finally:
        build.DOCS = saved
    assert d["fields"][-6:] == ["study_design", "design_source", "design_tags", "heor_subtype", "record_status",
                                "relevance_basis"]
    r = d["items"][0]
    assert r["record_status"] == "journal-indexed article"                                            # 2.78
    assert (r["study_design"], r["design_source"], r["design_tags"]) == ("rct", "pubtype", "retrospective")
    _i, _o, pages = _site_with_history()
    cls = pages["methods.html"].split('id="classification"', 1)[1].split("</section>", 1)[0]
    for v in build.STUDY_DESIGNS:
        assert f"<b>{build.STUDY_DESIGN_LABEL[v]}.</b>" in cls, v


def _render_with_extra(extra):
    """Render the site with extra synthetic items; (rendered items as embedded in Evidence, pages, export rows)."""
    import json as _j
    items, o = _pipeline()
    allit = items + extra
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        home, analysis = build.overview_html(allit, None, o, [], "")
        build.render(allit, [], [], "17 Dec 2026 07:13 UTC", home, "", "", o=o, analysis_extra=analysis,
                     built_iso="2026-12-17T07:13:00Z")
        pages = {fn: (build.DOCS / fn).read_text(encoding="utf-8") for _t, fn, _l in build.SITE_PAGES}
        build.write_export(allit, built_iso="2026-12-17T07:13:00Z")
        exp = _j.loads((build.DOCS / "data" / "feed-latest.json").read_text(encoding="utf-8"))["items"]
    finally:
        build.DOCS = saved
    ev = pages["evidence.html"]
    shown = _j.loads(ev.split("const ITEMS=", 1)[1].split(";const TOPIC_LABELS=", 1)[0])
    return shown, pages, exp


def test_design_not_identified_appears_only_on_clinical_and_research_items():
    extra = [_it7("A model for ward rounds", "clinical", "Journal / evidence", id="dn1", etype="Journal study"),
             _it7("AI and the hospital budget", "heor", "Journal / evidence", id="dn2"),
             _it7("A value framework for digital tools", "heor", "Journal / evidence", id="dn3"),
             _it7("Agency updates its guidance on AI tools", "regulation", "Regulator", id="dn4"),
             _it7("Example health system adopts an AI scribe", "industry", "Industry press", id="dn5")]
    shown, pages, exp = _render_with_extra(extra)
    by = {i["id"]: i for i in shown}
    assert by["dn1"]["design"] == build.DESIGN_NOT_STATED                      # control: a clinical study
    for i in shown:
        if i.get("layer") not in ("clinical", "research"):
            assert i.get("design", "") == "", (i["id"], i.get("design"))       # no design label outside them
            assert build.DESIGN_NOT_STATED not in (i.get("design") or "")
    assert by["dn2"]["heor_subtype"] == "Other / not identified"              # HEOR shows its subtype instead
    ev = pages["evidence.html"]
    assert "${i.heor_subtype?`<span class=\"mat hsub\"" in ev
    rows = {r["id"]: r for r in exp}
    for k in ("dn2", "dn3", "dn4", "dn5"):
        assert (rows[k]["study_design"], rows[k]["design_source"], rows[k]["design_tags"]) == \
            ("not applicable", "", ""), k
    assert rows["dn1"]["study_design"] == "not_stated" and rows["dn2"]["heor_subtype"] == "Other / not identified"
    for r in exp:
        if r.get("stage", r.get("layer")) not in ("clinical", "research"):
            assert r["study_design"] in ("not applicable", ""), r["id"]
    assert "Other HEOR & HTA" not in build.HEOR_SUBTYPES and build.HEOR_SUBTYPES[-1] == "Other / not identified"


def _written_docs():
    """Every file the build writes under docs/: the site, feeds, export, manifest and fonts rendered into a temporary
    folder, plus each literal docs/ name build.py writes (files only main() writes, such as validation.json)."""
    import re as _re
    items, o = _pipeline()
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        home, analysis = build.overview_html(items, None, o, [], "")
        build.render(items, [], [], "17 Dec 2026 07:13 UTC", home, "", "", o=o, analysis_extra=analysis,
                     built_iso="2026-12-17T07:13:00Z")
        build.write_rss(items)
        build.write_export(items, built_iso="2026-12-17T07:13:00Z")
        build.write_manifest(items, _SITE_HEALTH, built_iso="2026-12-17T07:13:00Z")
        build.write_fonts()
        build.write_coverage(_COV_CFG, {"failed": []}, [], "2026-12-17T07:13:00Z", "17 Dec 2026 07:13 UTC")
        build.write_sitemap(build.write_reports())
        docs = build.DOCS
        written = {"docs/" + p.relative_to(docs).as_posix() for p in docs.rglob("*") if p.is_file()}
        pages = {p.name: p.read_text(encoding="utf-8") for p in docs.glob("*.html")}
    finally:
        build.DOCS = saved
    src = (_ROOT / "build.py").read_text(encoding="utf-8")
    static = {"docs/" + m.group(1) for m in _re.finditer(r'\(DOCS / "([^"]+)"\)\.write_text', src)}
    return written, static, pages, docs


def test_every_file_the_build_writes_under_docs_is_published():
    import validate_build as vb
    pats = vb.publish_patterns((_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8"))
    written, static, _pages, _d = _written_docs()
    assert {"docs/corrections.html", "docs/corrections.json", "docs/index.html", "docs/data/feed-latest.csv"} <= written
    assert {"docs/validation.json", "docs/coverage.html", "docs/corrections.html"} <= static
    unpublished = sorted(f for f in written | static if not vb.is_published(f, pats))
    assert not unpublished, f"written under docs/ but not in daily.yml's git add: {unpublished}"
    # the matcher: a folder, a glob (one level) and an exact name
    assert vb.is_published("docs/data/x.csv", ["docs/data/"]) and vb.is_published("docs/feed-a.xml", ["docs/feed-*.xml"])
    assert not vb.is_published("docs/feed-a/b.xml", ["docs/feed-*.xml"]) and not vb.is_published("docs/a.html", [])


def test_every_footer_link_resolves_to_a_written_and_published_file():
    import validate_build as vb
    pats = vb.publish_patterns((_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8"))
    _w, _s, pages, docs = _written_docs()
    assert 'href="corrections.html"' in pages["index.html"].split("<footer", 1)[1]
    assert vb.footer_link_issues(pages, docs, pats) == []
    # an unpublished target and a missing target are both reported
    no_corr = [p for p in pats if p != "docs/corrections.html"]
    assert ("index.html", "corrections.html", "not in the publish list") in vb.footer_link_issues(pages, docs, no_corr)
    # R10 in the validator: an error when the workflow does not publish a footer target, none when it does
    items = _clean_items()
    o = build.overview_stats(items)

    def _codes(root):
        meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items),
                "check_links": False, "docs_dir": str(docs), "eval_root": str(root)}
        return {i.code for i in vb.run_validation(items, o, {"contributing": 3, "expected": 5, "failed": []}, meta,
                                                  build).errors}
    bad_root = Path(tempfile.mkdtemp())
    (bad_root / ".github" / "workflows").mkdir(parents=True)
    wf = (_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
    (bad_root / ".github" / "workflows" / "daily.yml").write_text(
        wf.replace(" docs/corrections.html docs/corrections.json", ""), encoding="utf-8")
    assert "R10_footer_link" in _codes(bad_root)
    assert "R10_footer_link" not in _codes(_ROOT)
    (docs / "coverage.html").exists() and (docs / "coverage.html").unlink()
    assert ("index.html", "coverage.html", "not written") in vb.footer_link_issues(pages, docs, pats)


# B: HEOR & HTA subtype
def test_heor_subtype_rules():
    sub = lambda t, st="Journal / evidence", **kw: build.heor_subtype(_it7(t, "heor", st, **kw))
    assert sub("Cost-utility of AI-assisted retinal screening") == "Cost-effectiveness / cost-utility"
    assert sub("Budget impact of AI mammography reading") == "Cost-consequence / budget impact"
    assert sub("Resource use after AI triage in emergency departments") == "Resource use / RWE"
    assert sub("A framework for cost-effectiveness modelling of AI") == "Methodology"
    assert sub("Large language models for screening in systematic reviews") == "Methodology"
    assert sub("Example AI tool: technology appraisal guidance", st="HTA / payer", etype="HTA report") == "HTA output"
    assert sub("Example AI tool: technology appraisal guidance", etype="HTA report") != "HTA output"   # not the body's
    assert sub("HTA body opens a consultation on its strategy", body_news_only=True) == "HTA-body news"
    assert sub("HTA body announces new chair", st="HTA / payer") == "HTA-body news"
    assert build.heor_subtype(_it7("Cost-utility of AI", "clinical", "Journal / evidence")) == ""
    assert set(build.HEOR_SUBTYPES) >= {"Cost-effectiveness / cost-utility", "Cost-consequence / budget impact",
                                        "Resource use / RWE", "Methodology", "HTA output", "HTA-body news"}


def test_heor_subtype_split_on_analysis_and_evidence_filter():
    items, o = _pipeline()
    extra = [_it7("Cost-utility of AI-assisted retinal screening", "heor", "Journal / evidence", id="h1"),
             _it7("A framework for cost-effectiveness modelling of AI", "heor", "Journal / evidence", id="h2")]
    allit = items + extra
    _home, analysis = build.overview_html(allit, None, build.overview_stats(allit), [], "")
    tab = analysis.split('<table class="dtab dtab-fit hst">', 1)[1].split("</table>", 1)[0]
    assert "<caption>HEOR &amp; HTA developments by subtype</caption>" in tab
    assert '<th scope="row">Methodology</th><td>1</td>' in tab
    _i, _o, pages = _site_with_history()
    ev = pages["evidence.html"]
    assert 'id="fsub"' in ev and "i.heor_subtype===F.hsub" in ev and "heor_subtype" in build.CLIENT_FIELDS


def test_economic_methods_are_never_described_as_evidence_of_cost_effectiveness():
    it = _it7("A framework for cost-effectiveness modelling of AI", "heor", "Journal / evidence", id="m1",
              etype="Methodology")
    it["materiality"] = build.materiality(it)
    texts = [build.what_this_is(it), build.heor_subtype(it), build.HEOR_SUBTYPE_NOTE.get(build.heor_subtype(it), "")]
    import re as _re
    claim = _re.compile(r"\bis cost.?effective|\bproves?\b|\bshows? (?:value|cost)|evidence (?:that|of) [^.]*"
                        r"cost.?effective|\bvalue for money\b", _re.I)
    for t in texts:
        assert not claim.search(t), t
    assert build.HEOR_SUBTYPE_NOTE["Methodology"].lower().startswith("about methods")
    assert build.econ_claim_free("Methods for economic evaluation of AI: not evidence that a tool is cost-effective")


# C: cluster validation
def test_cluster_audit_samples_and_scores_with_wilson_intervals():
    sys.path.insert(0, str(_ROOT / "tests"))
    import cluster_audit as ca
    rows = []
    for k in range(6):
        for j in range(2):
            rows.append({"id": f"c{k}{j}", "title": f"Agency clears Example tool {k} for triage", "date": "2026-12-1"
                         f"{k}", "source": "Example A" if j else "Example B", "stage": "regulation",
                         "cluster_id": f"cl{k}", "topics": "regulatory-activity"})
    rows.append({"id": "lone", "title": "Agency clears Example tool 1 for triage in children", "date": "2026-12-12",
                 "source": "Example C", "stage": "regulation", "cluster_id": "ev-lone", "topics": "regulatory-activity"})
    clusters, pairs = ca.sample(rows, n_clusters=40, n_pairs=40, seed=1)
    assert len(clusters) == 6 and pairs and all(a["cluster_id"] != b["cluster_id"] for a, b in pairs)
    out = Path(tempfile.mkdtemp()) / "a.csv"
    ca.write_csv(out, clusters, pairs)
    head = out.read_text(encoding="utf-8-sig").splitlines()[0]
    assert head == "kind,cluster_id,titles,dates,sources,same development? (yes/no)"
    filled = [{"kind": "cluster", "same development? (yes/no)": v} for v in ["yes"] * 9 + ["no"]] + \
             [{"kind": "pair", "same development? (yes/no)": v} for v in ["no"] * 8 + ["yes"] * 2] + \
             [{"kind": "pair", "same development? (yes/no)": ""}]
    s = ca.score_rows(filled)
    assert s["false_merge"]["n"] == 10 and s["false_merge"]["k"] == 1
    assert s["false_split"]["n"] == 10 and s["false_split"]["k"] == 2
    assert 0 < s["false_merge"]["lo"] < 10 < s["false_merge"]["hi"] < 50


def test_methods_publishes_cluster_rates_or_pending_review():
    assert build.cluster_validation_line(None) == "Grouping of reports into developments: pending review."
    line = build.cluster_validation_line({"false_merge": {"k": 1, "n": 10, "lo": 2, "hi": 40},
                                          "false_split": {"k": 2, "n": 10, "lo": 6, "hi": 51},
                                          "reviewed_on": "2026-12-20"})
    assert line == ("Grouping of reports into developments: false-merge rate 10% (95% CI 2–40%; n = 10 "
                    "clusters); false-split rate 20% (95% CI 6–51%; n = 10 near-miss pairs).")
    _i, _o, pages = _site_with_history()
    val = pages["methods.html"].split('id="validation"', 1)[1].split("</section>", 1)[0]
    assert 'id="cluster-validation"' in val


# D: robustness
def test_link_check_summary_is_counts_only_in_build_details():
    assert build.link_check_line(None) == ""
    s = {"checked_at": "2026-12-14", "checked": 120, "broken": 2, "unverified": 5,
         "detail": [{"url": "https://x.org/a", "status": 404}]}
    line = build.link_check_line(s)
    assert line == "Outbound links (weekly check, 14 Dec 2026): 120 checked, 2 broken."
    assert "x.org" not in line
    import link_check as lc
    assert lc.classify_status(404) == "broken" and lc.classify_status(410) == "broken"
    assert lc.classify_status(200) == "ok" and lc.classify_status(403) == "unverified"
    assert lc.classify_status(None) == "broken" and lc.classify_status(429) == "unverified"
    assert lc.summary([{"status": "ok"}, {"status": "broken"}, {"status": "unverified"}], "2026-12-14") == \
        {"checked_at": "2026-12-14", "checked": 3, "broken": 1, "unverified": 1}
    wf = (_ROOT / ".github" / "workflows" / "weekly-links.yml").read_text(encoding="utf-8")
    assert "python link_check.py" in wf and "cron" in wf and "git push" not in wf and "build.py" not in wf


def test_corrections_log_page_json_footer_and_validator():
    import json as _j
    import validate_build as vb
    log = _j.loads((_ROOT / "corrections.json").read_text(encoding="utf-8"))
    assert {"2.76", "2.77"} <= {e["taxonomy"] for e in log["entries"]}
    for e in log["entries"]:
        assert set(e) == {"date", "taxonomy", "page", "facet", "what", "why"}, e
    assert log["entries"][0]["taxonomy"] == "2.75"
    _i, _o, pages = _site_with_history()
    for fn, pg in pages.items():
        assert '<a href="corrections.html">Corrections</a>' in pg, fn
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.write_corrections()
        page = (build.DOCS / "corrections.html").read_text(encoding="utf-8")
        js = _j.loads((build.DOCS / "corrections.json").read_text(encoding="utf-8"))
    finally:
        build.DOCS = saved
    assert js["entries"] == log["entries"] and '<h1 class="ptitle">Corrections</h1>' in page
    assert vb.corrections_issues({"entries": log["entries"]}, "## x (taxonomy 2.77: y)", "2.77") == []
    assert vb.corrections_issues({"entries": [e for e in log["entries"] if e["taxonomy"] != "2.77"]},
                                 "## x (taxonomy 2.77: y)", "2.77")
    assert vb.corrections_issues({"entries": log["entries"]}, "## x (taxonomy 2.76: y)", "2.77")


def test_accuracy_states_the_taxonomy_it_was_measured_on():
    st = build.fresh_accuracy_stats()
    assert st and st["taxonomy"] == "2.82"
    assert build.accuracy_taxonomy_note(st) == \
        f"measured on taxonomy 2.82 (current {build.TAXONOMY_VERSION}; later changes in Corrections)"
    assert build.accuracy_taxonomy_note(dict(st, taxonomy=build.TAXONOMY_VERSION)) == \
        f"measured on taxonomy {build.TAXONOMY_VERSION}"
    assert "measured on taxonomy 2.82" in build.accuracy_ci_text()
    _i, _o, pages = _site_with_history()
    for fn, pg in pages.items():
        assert "measured on taxonomy 2.82" in _css_free_text(pg), fn
    import validate_build as vb
    assert vb.accuracy_taxonomy_issues(dict(st, taxonomy=None))
    assert vb.accuracy_taxonomy_issues(st) == []


def test_taxonomy_277():
    assert build.TAXONOMY_VERSION in ("2.77", "2.78", "2.79", "2.80", "2.81", "2.82", "2.83", "2.84", "2.85", "2.86", "2.87")



# --- 2.78 / 2026-12-17: design vs record status, build status, wording ----------------------------------------------------
def test_record_status_is_separate_from_study_design():
    rs, sd = build.record_status, build.study_design
    j = _it7("AI triage in emergency departments", "clinical", "Journal / evidence", etype="Journal study")
    assert rs(j) == "journal-indexed article"
    for pt in (["Editorial"], ["Comment"], ["Letter"], ["News"], ["Published Erratum"], ["Retraction of Publication"]):
        assert rs(dict(j, pubtype=pt)) == "other", pt                          # notices, not articles
    assert rs(dict(j, pubtype=["Journal Article", "English Abstract"])) == "journal-indexed article"
    assert rs(dict(j, pubtype=["Congress"])) == "conference abstract"
    assert rs(dict(j, title="Abstract supplement: AI in imaging")) == "conference abstract"
    assert rs(dict(j, title="Proceedings of the annual meeting on AI in health")) == "conference abstract"
    assert rs(dict(j, title="Erratum: AI triage in emergency departments")) == "other"
    assert rs(dict(j, etype="Commentary")) == "other"
    assert rs(dict(j, pubtype=["Preprint"])) == "preprint"
    # a preprint or a registration keeps its own design; its record status is separate
    pre = _it7("A retrospective study of AI triage", "clinical", "Preprint / research",
               url="https://www.medrxiv.org/content/10.1101/x", etype="Preprint")
    assert rs(pre) == "preprint" and sd(pre) == ("retrospective", [], "title rule")
    assert sd(dict(pre, title="AI triage notes"))[0] == "not_stated"
    reg = _it7("AI and safety in surgery: a randomized controlled trial", "clinical", "Trial registry",
               url="https://clinicaltrials.gov/study/NCT00000002", etype="Trial registry")
    assert rs(reg) == "trial registry record" and sd(reg)[0] == "rct"
    # outside a journal an abstract-like title is not a conference abstract; news is "other"
    assert rs(_it7("Abstracts: what investors heard at the AI summit", "industry", "Industry press")) == "other"
    assert rs(_it7("Agency issues AI guidance", "regulation", "Regulator")) == "other"
    assert build.RECORD_STATUSES == ("journal-indexed article", "preprint", "trial registry record",
                                     "conference abstract", "other")
    assert set(build.RECORD_STATUS_LABEL) == set(build.RECORD_STATUS_DEF) == set(build.RECORD_STATUSES)
    assert not {"preprint", "trial_registration"} & (set(build.STUDY_DESIGNS) | set(build.STUDY_DESIGN_LABEL))
    # the gold grader grades record status where a row sets it
    import run_precision as rp
    assert "record_status" in rp.FACETS and "record_status" in rp.SPARSE
    got = build.classify_for_eval({"title": "A retrospective study of AI triage of chest radiographs",
                                   "source": "medRxiv", "url": "https://www.medrxiv.org/content/10.1101/x",
                                   "declared_layer": "clinical"})
    assert (got["design"], got["record_status"]) == ("retrospective", "preprint")


def test_a2_has_a_design_part_and_a_record_status_part_and_the_validator_checks_it():
    import re as _re
    items, o, pages, joined = _render_site()
    an = pages["analysis.html"]
    a2 = an.split("Clinical evidence by study design and record status</figcaption>", 1)[1].split("</figure>", 1)[0]
    assert a2.index('<div class="subh">Study design (where stated)</div>') < a2.index(
        '<div class="subh">Record status</div>')
    assert 'aria-label="Clinical evidence events by record status"' in a2
    rows = build.clinical_record_status_breakdown(items)
    for lbl, n in rows:
        assert (f'<span class="dsg-l">{lbl}</span><span class="vh">: </span><span class="dsg-n">{n}</span>') in a2, lbl
    total = o["layer_events"]["clinical"]
    assert sum(n for _l, n in rows) == total
    _dcov = sum(n for _l, n in build.clinical_design_breakdown(items))
    assert (f'<span class="rrecon" data-covered="{total}" data-total="{total}">'
            f'{build.record_status_reconciliation(total, total, _dcov)}</span>') in a2
    # never both "Covers all ..." and "Record status covers all ..." (the duplicated sentence, 2026-12-19)
    assert not ("Covers all" in a2 and "Record status covers all" in a2)
    assert build.RECORD_STATUS_NOTE in _html_unescape(a2)
    run = lambda h: {i.code for i in validate_build.run_validation(
        items, o, _SITE_HEALTH, {"check_links": False}, build, rendered_html=h).issues}
    assert "R08_record_status" not in run(joined)
    assert "R08_record_status" in run(joined.replace(f'class="rrecon" data-covered="{total}"',
                                                     f'class="rrecon" data-covered="{total - 1}"'))
    assert "R08_record_status" in run(_re.sub(r'<span class="rrecon".*?</span>', "", joined))
    # the card shows the record status of a preprint, a registration or an abstract next to its design
    ev = pages["evidence.html"]
    assert 'const RS_CARD={"preprint":"Preprint (not peer-reviewed)","trial registry record":"Trial registry record",' \
           '"conference abstract":"Conference abstract"};' in ev
    assert '${RS_CARD[i.record_status]?`<span class="mat rst"' in ev
    assert "record_status" in build.CLIENT_FIELDS
    # Methods: both facets defined, maturity 0 explained as publication status
    me = pages["methods.html"].split('id="classification"', 1)[1].split('id="ranking"', 1)[0]
    for r in build.RECORD_STATUSES:
        assert f"<b>{_h_esc(build.RECORD_STATUS_LABEL[r])}:</b>" in me, r
    assert 'id="record-status"' in me and _h_esc(build.MATURITY_ZERO_NOTE) in me
    assert "not the research value of the work" in build.MATURITY_ZERO_NOTE


def _h_esc(t):
    import html as _h
    return _h.escape(t)


def test_build_status_is_publication_checks_and_source_retrieval():
    assert build.build_status_line({"failed": [], "expected": 109}) == \
        "Publication checks: passed · Source retrieval: complete"
    assert build.build_status_line({"failed": ["a"] * 8, "expected": 109}) == \
        "Publication checks: passed · Source retrieval: partial (8 of 109 failed)"
    assert build.failed_retrieval_text(1) == "1 source failed retrieval"
    assert build.failed_retrieval_text(8) == "8 sources failed retrieval"
    items, o, pages, joined = _render_site()
    for fn, pg in pages.items():
        assert "build validated" not in pg.lower() and "Build status: validated" not in pg, fn
    src = (_ROOT / "build.py").read_text(encoding="utf-8")
    assert "build validated" not in src.lower().replace("previous validated", "")
    # Methods -> Validation names what withholds a build, each clause tied to a guard in the code or the workflow
    va = _html_unescape(pages["methods.html"].split('id="validation"', 1)[1].split('id="limitations"', 1)[0])
    txt = _html_unescape(build.PUBLICATION_CHECKS_HTML)
    assert "Publication checks." in va
    for clause, code in (("more than 25% of items", "ndrop / total > 0.25"), ("more than 20% of daily sources", "frac > 0.20"),
                         ("more than 30% of all sources failing retrieval", "efrac > 0.30"),
                         ("well-formed", "feed.xml is not well-formed XML")):
        assert clause in txt and code in src, clause
    wf = (_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
    assert wf.index("run: python tests/test_golden.py") < wf.index("name: Build the feed")   # regression tests first
    assert "validation is alert-only" in wf                                       # the validator never withholds
    assert "a validator error alerts the maintainer and does not withhold the build" in txt
    assert "A source that fails retrieval does not withhold the build unless more than 30% of sources fail" in txt
    assert "Publication checks: passed" in va and "Source retrieval: partial (N of M failed)" in va
    # the validator reads the two statuses and the build details
    run = lambda h, health=_SITE_HEALTH: {i.code for i in validate_build.run_validation(
        items, o, health, {"check_links": False}, build, rendered_html=h).issues}
    assert "R06_status_line" not in run(joined)
    assert "R06_status_line" in run(joined.replace("partial (1 of 9 failed)", "partial (2 of 9 failed)"))
    assert "R06_status_line" in run(joined.replace("partial (1 of 9 failed)", "complete"))
    assert "R06_status_line" in run(joined, health=dict(_SITE_HEALTH, failed={}))
    assert "R06_status_line" in run(joined + "<p>Build validated</p>")


def test_zero_counts_read_none_identified_in_monitored_records():
    assert build.NONE_IDENTIFIED == "none identified in monitored records"
    items, o, pages, joined = _render_site()
    home = pages["index.html"]
    kf = home.split('<ul class="kf"', 1)[1].split("</ul>", 1)[0]
    zeros = [k for k, _l, v, _s in build.key_figures(items, o) if not v and k in build.KEY_FIGURE_NAME]
    assert zeros                                                               # the fixture has zero formal decisions
    for k in zeros:
        assert (f'<li class="kf-c" data-kf="{k}" data-v="0"><span class="kf-l">{build.KEY_FIGURE_NAME[k]}:</span> '
                f'<span class="kf-z">none identified in monitored records</span></li>') in kf, k
    assert '<span class="kf-v">0</span>' not in kf
    run = lambda h: {i.code for i in validate_build.run_validation(
        items, o, _SITE_HEALTH, {"check_links": False}, build, rendered_html=h).issues}
    k = zeros[0]
    bad = joined.replace(f'data-kf="{k}" data-v="0"><span class="kf-l">{build.KEY_FIGURE_NAME[k]}:</span> '
                         f'<span class="kf-z">none identified in monitored records</span>',
                         f'data-kf="{k}" data-v="0"><span class="kf-v">3</span> <span class="kf-l">x</span>')
    assert bad != joined and "R05_key_figure" in run(bad)
    # topic streams with no item; the coverage-or-payment split; the economic-endpoint line; empty panels
    lib = build.topic_library_html(items)
    n = build._topic_counts(items)
    t0 = next(t for t in build.TOPICS if not n[t["slug"]])
    assert (f'{_h_esc(t0["label"])}: <span class="tpc-n">none identified</span>'
            in lib.split(f'data-topic="{t0["slug"]}"', 1)[1][:300])
    an = pages["analysis.html"]
    split = _html_unescape(an.split('<p class="a6-split">', 1)[1].split("</p>", 1)[0])
    assert build.ZERO_MARK in split and not __import__("re").search(r": 0(?!\u2020)", split)
    assert an.count("<p class=\"zfoot\">\u2020 None identified in monitored records, not none made.</p>") == 1
    o0 = dict(o, econ=[])
    _h0, an0 = build.overview_html(items, None, o0, [], "")
    assert (f'<b>Economic-endpoint trials:</b> none identified in monitored records ({len(o["trials"])} registered AI '
            'trials in this build).') in an0
    _h1, an1 = build.overview_html([i for i in items if i["layer"] != "regulation"], None,
                                   dict(o, bodies={}, body_events={}), [], "")
    assert "Regulator events: none identified in monitored records." in an1
    # "clinical evidence developments", never "clinical studies", wherever a count is given
    for fn, pg in pages.items():
        assert not __import__("re").search(r"\d+ clinical stud", _css_free_text(pg)), fn
    assert "clinical evidence developments" in _css_free_text(home)


def test_regulatory_items_by_source_role_in_the_a4_data_note():
    reg = [_it7("Agency issues AI guidance", "regulation", "Regulator", etype="Regulatory guidance"),
           _it7("Trade press covers AI guidance", "regulation", "Industry press", etype="Regulatory guidance"),
           _it7("A journal article on AI regulation", "regulation", "Journal / evidence", etype="Regulatory guidance"),
           _it7("Company says its AI tool won approval", "regulation", "Other", etype=build.REPORTED_AUTH),
           _it7("An AI study", "clinical", "Journal / evidence", etype="Journal study")]
    assert build.regulatory_role_counts(reg) == {"official": 1, "secondary": 2, "unconfirmed": 1}
    assert build.REG_ROLE_LINE.format(official=1, secondary=2, unconfirmed=1) == \
        "By source role: official 1 · secondary 2 · unconfirmed reports 1 (regulatory items)."
    items, o, pages, joined = _render_site()
    a4 = pages["analysis.html"].split("Regulators</figcaption>", 1)[1].split("</figure>", 1)[0]
    c = build.regulatory_role_counts(items)
    assert (f'<span class="roles" data-official="{c["official"]}" data-secondary="{c["secondary"]}" '
            f'data-unconfirmed="{c["unconfirmed"]}">') in a4 and "Data note." in a4
    run = lambda h: {i.code for i in validate_build.run_validation(
        items, o, _SITE_HEALTH, {"check_links": False}, build, rendered_html=h).issues}
    assert "R11_regulatory_roles" not in run(joined)
    assert "R11_regulatory_roles" in run(joined.replace(f'data-official="{c["official"]}"',
                                                        f'data-official="{c["official"] + 1}"'))
    # a line consistent with itself but not with the items
    line0, line1 = (_h_esc(build.REG_ROLE_LINE.format(**c)),
                    _h_esc(build.REG_ROLE_LINE.format(**dict(c, official=c["official"] + 1))))
    both = joined.replace(f'data-official="{c["official"]}"', f'data-official="{c["official"] + 1}"').replace(line0, line1)
    assert line0 in joined and "R11_regulatory_roles" in run(both)
    import re as _re
    assert "R11_regulatory_roles" in run(_re.sub(r'<span class="roles".*?</span>', "", joined))


def test_coverage_page_separates_groups_and_explains_row_totals():
    assert build.coverage_group({"key": "us-fda", "jurisdiction": "United States — FDA"}) == "institutional"
    assert build.coverage_group({"key": "jp", "jurisdiction": "Japan"}) == "jurisdiction"
    assert build.coverage_group({"key": "latam", "jurisdiction": "Latin America (Brazil, Mexico, Argentina)"}) == \
        "jurisdiction"
    assert build.coverage_group({"key": "global", "jurisdiction": "Global / multilateral (WHO)"}) == "global"
    for key, label in build.COV_JURISDICTIONS:
        g = build.coverage_group({"key": key, "jurisdiction": label})
        assert g == ("global" if key == "global" else "institutional" if " — " in label else "jurisdiction")
    page, _d, rows, summary = _cov_write()
    present = [g for g, _l in build.COV_GROUPS if any(build.coverage_group(s) == g for s in summary)]
    heads = __import__("re").findall(r'<tr class="covg"><th scope="colgroup" colspan="\d+">([^<]+)</th></tr>', page)
    assert heads == [_h_esc(l) for g, l in build.COV_GROUPS if g in present] and len(heads) >= 2
    # every row sits under its own group heading
    for g, lbl in build.COV_GROUPS:
        if g in present:
            body = page.split(f">{_h_esc(lbl)}</th></tr>", 1)[1].split("</tbody>", 1)[0]
            for s in summary:
                assert ((f'<th scope="row">{_h_esc(s["jurisdiction"])}</th>' in body) == (build.coverage_group(s) == g))
    tot = sum(s["sources"] for s in summary)
    note = build.COV_ROW_TOTAL_NOTE.format(total=tot, unique=len(rows))
    assert (_h_esc(note) in page) == (tot > len(rows))
    assert "<th>Jurisdiction or group</th>" in page


def test_methods_validation_states_accuracy_in_plain_terms():
    st = {"pct": 72, "lo": 52, "hi": 86, "n": 25, "date": "2026-09-14", "taxonomy": "2.59"}
    assert build.accuracy_plain_line(st) == (
        "Classification accuracy 72% (95% CI 52–86%; measured on taxonomy 2.59) in a human-reviewed sample of 25 "
        f"items; the current taxonomy ({build.TAXONOMY_VERSION}) has not yet been re-measured. This does not measure "
        "how completely decisions are detected.")
    import validate_build as vb
    assert vb.accuracy_taxonomy_issues(st, build.accuracy_plain_line(st)) == []
    assert "not yet re-measured" not in build.accuracy_plain_line(dict(st, taxonomy=build.TAXONOMY_VERSION))
    assert build.accuracy_plain_line(None if build.fresh_accuracy_stats() else {}) is not None
    _items, _o, pages, _j = _render_site()
    va = pages["methods.html"].split('id="validation"', 1)[1].split('id="limitations"', 1)[0]
    assert '<p class="abt" id="accuracy-plain">' in va
    assert va.index('id="accuracy-plain"') < va.index('id="publication-checks"') < va.index("About the accuracy figure")


def test_methods_source_examples_are_grouped_by_type_with_the_same_names():
    before = {"FDA (openFDA)", "EMA", "MHRA", "US Federal Register", "PMDA", "NMPA", "Health Canada", "Swissmedic",
              "TGA", "MFDS", "SFDA", "ANVISA", "COFEPRIS", "NICE", "CMS", "IQWiG", "G-BA", "HAS", "CADTH", "PBAC",
              "MSAC", "HIRA", "AIFA", "TLV", "Zorginstituut", "HITAP", "ACE", "CONITEC", "ClinicalTrials.gov",
              "EU CTR (EudraCT)", "PubMed (E-utilities)", "NEJM AI", "Lancet Digital Health", "Nature Medicine",
              "JAMIA", "medRxiv", "Value in Health", "PharmacoEconomics", "arXiv (cs.AI / cs.LG / cs.CL)",
              "AI lab blogs; standards news", "STAT", "Fierce", "MedTech Dive", "MassDevice"}
    names = [n for _g, ns in build.METHODS_SOURCE_GROUPS for n in ns]
    assert set(names) == before and len(names) == len(before)                  # no new name; each once
    assert [g for g, _n in build.METHODS_SOURCE_GROUPS] == ["Regulators", "HTA bodies", "Payers", "Registries",
                                                            "Journals and databases", "News"]
    role = {"Regulators": "regulator", "HTA bodies": "hta", "Payers": "payer"}
    for g, ns in build.METHODS_SOURCE_GROUPS:
        for n in ns:
            body = n.split(" (")[0]
            if body in build.BODY_ROLE:
                assert role.get(g) == build.BODY_ROLE[body], (g, n)          # a body sits under its main function
    _items, _o, pages, _j = _render_site()
    src = pages["methods.html"].split('id="sources"', 1)[1].split('id="classification"', 1)[0]
    for g, ns in build.METHODS_SOURCE_GROUPS:
        assert f'<summary>{_h_esc(g)}</summary>{_h_esc(", ".join(ns))}</details>' in src, g
    # one sentence under each hand-written list (Methods, README, SOURCES.md), in place of labels on single names
    note = ("Many bodies outside the US and UK, and US commercial payers, are followed through news searches rather than "
            "their own feeds; the Coverage page shows which.")
    import re as _re
    assert note in _re.sub(r"<[^>]+>", "", src) and 'href="coverage.html">Coverage page</a>' in src
    for fn in ("README.md", "SOURCES.md"):
        md = _re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", (_ROOT / fn).read_text(encoding="utf-8"))
        assert md.count(note) == 1 and "(via news search)" not in md, fn
    assert "(via news search)" not in src
    # the Coverage page keeps that promise for bodies its cells alone do not show
    for key, want in (("apac-other", "ACE evaluations (Singapore) found by news search only"),
                      ("cn", "NHSA decisions found by news search only"),
                      ("in", "ABDM and other payer programmes found by news search only"),
                      ("fr", "PECAN found by news search only")):
        assert want in build.COV_NOT_MONITORED[key], key


def test_taxonomy_278():
    assert build.TAXONOMY_VERSION in ("2.78", "2.79", "2.80", "2.81", "2.82", "2.83", "2.84", "2.85", "2.86", "2.87")


def test_taxonomy_279():
    assert build.TAXONOMY_VERSION in ("2.79", "2.80", "2.81", "2.82", "2.83", "2.84", "2.85", "2.86", "2.87")


def test_design_not_identified_is_broken_down_by_record_status_and_the_parts_sum_to_the_total():
    import re as _re
    items = _design_items()
    parts = build.design_not_identified_by_status(items)
    d = dict(build.clinical_design_breakdown(items))[build.DESIGN_NOT_STATED]
    assert sum(n for _r, n in parts) == d == 4 and dict(parts)["preprint"] == 2        # p1, p2 + j1, j3/j4
    total = len(build._clinical_event_reps(items))
    txt = build.design_not_identified_text(items, total)
    assert txt.startswith(f"{d} of {total} with design not stated in title or summary: ")
    shown = _re.findall(r"(\d+) (journal-indexed articles?|preprints?|trial registry records?|conference abstracts?"
                        r"|other records?)\b", txt.split(": ", 1)[1])
    assert sum(int(n) for n, _w in shown) == d and len(shown) == len(parts)            # the parts sum to the total
    page, home, analysis, opts, page_items = _render_items(items)
    # the key figure shows the count only; the record-status breakdown stays in A2 (2026-12-19)
    short = build.design_not_identified_short(items, total)
    assert short == f"{d} of {total} with design not stated in title or summary"
    assert f'<span class="kf-s">{_h_esc(short)}</span>' in home or _h_esc(short) + "<" in home
    assert _h_esc(txt) not in home and "or summary:" not in home.split('class="kf"', 1)[1].split("</div></div>", 1)[0]
    m = _re.search(r'<p class="dni" data-total="(\d+)"([^>]*)>([^<]*)</p>', analysis)  # A2
    assert m and int(m.group(1)) == d == sum(int(x) for x in _re.findall(r'="(\d+)"', m.group(2)))
    assert m.group(3) == _h_esc(build._cap1(txt))
    # singular and plural; no breakdown when every design is identified
    one = [_it7("A model for ward rounds", "clinical", "Trial registry", id="r1", etype="Trial registry",
                url="https://clinicaltrials.gov/study/NCT00000003")]
    assert build.design_not_identified_text(one) == \
        "1 of 1 with design not stated in title or summary: 1 trial registry record"
    # every record status counts: a journal article, a preprint, a registration and a news report, none naming a design
    mix = [_it7("AI model for ward rounds", "clinical", "Journal / evidence", id="m1", etype="Journal study"),
           _it7("AI model for night shifts", "clinical", "Preprint / research", id="m2", etype="Preprint",
                url="https://www.medrxiv.org/content/10.1101/m2"),
           _it7("AI model for handovers", "clinical", "Trial registry", id="m3", etype="Trial registry",
                url="https://clinicaltrials.gov/study/NCT00000004"),
           _it7("Hospital trials an AI model for discharge", "clinical", "Industry press", id="m4", etype="Journal study"),
           _it7("A retrospective study of AI alerts", "clinical", "Journal / evidence", id="m5", etype="Journal study")]
    got = build.design_not_identified_by_status(mix)
    assert sum(n for _r, n in got) == dict(build.clinical_design_breakdown(mix))[build.DESIGN_NOT_STATED] == 4
    assert got == [("journal-indexed article", 1), ("preprint", 1), ("trial registry record", 1), ("other", 1)], got
    assert build.design_not_identified_text(mix) == ("4 of 5 with design not stated in title or summary: 1 "
                                                     "journal-indexed article, 1 preprint, 1 trial registry record, 1 "
                                                     "other record")
    rct = [_it7("A randomised controlled trial of AI triage", "clinical", "Journal / evidence", etype="RCT")]
    assert build.design_not_identified_by_status(rct) == [] and \
        build.design_not_identified_text(rct) == "0 of 1 with design not stated in title or summary"


def test_record_status_journal_indexed_article_is_not_called_peer_reviewed():
    # 2.79: the rules do not verify peer review, so the record status says where the article is indexed
    assert build.RECORD_STATUSES[0] == "journal-indexed article"
    assert build.RECORD_STATUS_LABEL["journal-indexed article"] == "Journal-indexed article"
    assert build.RECORD_STATUS_DEF["journal-indexed article"] == ("indexed as a journal article in a bibliographic database; "
                                                          "peer-review status is not independently verified.")
    assert build.RECORD_STATUS_NOUN["journal-indexed article"] == ("journal-indexed article", "journal-indexed articles")
    j = _it7("A cohort study of AI triage", "clinical", "Journal / evidence", etype="Journal study")
    assert build.record_status(j) == "journal-indexed article"
    assert build.record_status(dict(j, pubtype=["Editorial"])) == "other"          # the rule itself is unchanged
    items, _o, pages, _j = _render_site()
    me = _html_unescape(pages["methods.html"])
    assert ("<b>Journal-indexed article:</b> indexed as a journal article in a bibliographic database; peer-review "
            "status is not independently verified.") in me
    assert "journal-indexed article" in build.RECORD_STATUS_NOTE
    for fn, pg in pages.items():
        assert "peer-reviewed article" not in pg.lower(), fn
    # the export value, the card labels and the gold sets
    import json as _js
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.write_export([j], built_iso="2026-12-17T07:00:00Z")
        d = _js.loads((build.DOCS / "data" / "feed-latest.json").read_text(encoding="utf-8"))
    finally:
        build.DOCS = saved
    assert d["items"][0]["record_status"] == "journal-indexed article"
    assert "journal-indexed article" not in build.RECORD_STATUS_CARD
    for g in ("classification_gold.json", "classification_gold_rolling.json"):
        assert "peer-reviewed article" not in (_ROOT / g).read_text(encoding="utf-8"), g


def test_source_counts_read_had_new_items_with_failed_and_fallback_counted_separately():
    import re as _re
    items, o = _pipeline()
    docs = Path(tempfile.mkdtemp())
    saved = build.DOCS
    try:
        build.DOCS = docs
        home, analysis = build.overview_html(items, None, o, [], "")
        build.render(items, [], ["D2: HTTP 500 [example.org]"], "08 Dec 2026 07:13 UTC", home, health=_ss_health(),
                     o=o, analysis_extra=analysis)
    finally:
        build.DOCS = saved
    pages = {f.name: f.read_text(encoding="utf-8") for f in docs.glob("*.html")}
    sh = _ss_health()["source_health"]
    assert {"index.html", "analysis.html", "evidence.html", "methods.html", "about.html"} <= set(pages)
    for fn, pg in pages.items():
        if "Build details" not in pg:                                  # corrections / coverage carry no footer status
            continue
        t = _html_unescape(pg)
        assert f"{sh['daily_updated']} of {sh['daily_expected']} daily sources had new items" in t, fn   # Build details
        assert "sources updated" not in t and " updated</div>" not in pg, fn
        bd = t.split("Build details", 1)[1]
        assert "1 source failed retrieval" in bd and f"{sh['fallback']} served from fallback" in bd, fn
    me = _html_unescape(pages["methods.html"])
    assert f'{sh["daily_updated"]}/{sh["daily_expected"]}</div><div class="bh-l">daily sources had new items' in me
    assert f'{sh["weekly_monthly_search_updated"]} had new items</div>' in me
    assert build.SOURCE_COUNT_DEFS in me and "Served from fallback: read from its backup endpoint" in me
    m = _re.search(r'<caption>Source status by type</caption><thead><tr>(.*?)</tr>', me)
    assert _re.findall(r'<th scope="col">([^<]*)</th>', m.group(1)) == [
        "Source type", "Had new items", "No new items", "Failed retrieval", "Served from fallback",
        "Validation failure", "Total"]
    # the validator reads the new label
    import validate_build as vb
    good = '<div class="bh-m"><div class="bh-v">0/0</div><div class="bh-l">daily sources had new items</div></div>'
    assert _re.search(r'bh-v">(\d+)/(\d+)</div>\s*<div class="bh-l">daily sources had new items', good)
    assert "daily sources had new items" in Path(vb.__file__).read_text(encoding="utf-8")


def test_body_counts_are_across_all_domains_and_the_notes_say_so():
    # the 16 December build: CMS 5, NHSA 2, NHS England 1, with NHSA and NHS England reports outside Market access;
    # a synthetic build with the same spread
    mk = lambda n, src, layer, title: _it7(title, layer, "Payer", id=n, source=src, cluster_id="c-" + n)
    items = ([mk(f"c{k}", "CMS (example)", "access", f"Payment rule item {k} for AI services") for k in range(5)]
             + [mk("n1", "NHSA (example)", "industry", "Hospitals adopt AI under a national plan"),
                mk("n2", "NHSA (example)", "regulation", "Agency notice on AI device pricing review"),
                mk("e1", "NHS England (example)", "industry", "Trusts pilot an AI scheduling tool")])
    payer = dict(build._body_role_counts(items, events=True)["payer"])
    assert payer == {"CMS": 5, "NHSA": 2, "NHS England": 1}
    in_access = dict(build._body_role_counts([i for i in items if i["layer"] == "access"], events=True)["payer"])
    assert in_access == {"CMS": 5}                                   # the panel is not the Market access subset
    by_layer = {}
    for L in {i["layer"] for i in items}:
        for b, n in build._body_role_counts([i for i in items if i["layer"] == L], events=True)["payer"]:
            by_layer[b] = by_layer.get(b, 0) + n
    assert by_layer == payer                                         # the sum over domains
    assert build.BODY_COUNTS_NOT_EXCLUSIVE == ("Body counts are across all domains, and a development is counted under "
                                               "each body its reports name, so body counts need not sum to a domain "
                                               "total.")
    reg = [_it7("Regulator clears an AI device", "regulation", "Regulator", id="r1", source="FDA (example)"),
           _it7("HTA body appraises an AI test", "heor", "HTA body", id="h1", source="IQWiG (example)")]
    page, home, analysis, opts, page_items = _render_items(items + reg)
    a = _html_unescape(analysis)
    for fig in ("Regulators", "HTA bodies", "Payers, health systems and pathways"):
        part = a.split(f"</span> {fig}</figcaption>", 1)[1].split("</figure>", 1)[0]
        assert "How counts work" in part and build.BODY_COUNTS_NOT_EXCLUSIVE not in part, fig


def test_site_description_is_one_text_everywhere_and_the_old_framing_is_gone():
    import re as _re
    items, _o, pages, _j = _render_site()
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.write_corrections("2026-12-17T07:00:00Z")
        build.write_rss([])
        build.write_topic_feeds([])
        extra = {f.name: f.read_text(encoding="utf-8") for f in build.DOCS.glob("*") if f.suffix in (".html", ".xml")}
    finally:
        build.DOCS = saved
    assert build.W5_SHORT == ("A public, rule-based monitor of AI in healthcare, covering research and clinical "
                              "evidence, regulatory developments, HTA and market access.")
    allp = dict(pages, **{k: v for k, v in extra.items() if k.endswith(".html")})
    assert "corrections.html" in allp and "methods.html" in allp
    for fn, pg in allp.items():
        for prop in ('name="description"', 'property="og:description"'):
            m = _re.search(r"<meta " + prop + r' content="([^"]*)"', pg)
            assert m and _html_unescape(m.group(1)) == build.W5_SHORT, (fn, prop)
    assert f'<p class="lead">{_h_esc(build.ABOUT_LEAD)}</p>' in pages["about.html"]
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    assert readme.split("\n\n")[2] == build.W1_WHAT == build.ABOUT_LEAD     # README's first paragraph
    public = list(allp.values()) + [v for k, v in extra.items() if k.endswith(".xml")]
    public += [(_ROOT / f).read_text(encoding="utf-8") for f in ("README.md", "TAXONOMY.md", "SOURCES.md",
                                                                  "EVALUATION.md", "CONTRIBUTING.md")
               if (_ROOT / f).exists()]
    for t in public:
        assert "evidence to decisions" not in t.lower()
    import inspect
    assert "evidence to decisions" not in inspect.getsource(build).lower()



# --------- 2.80: relevance gate, vendor press, ranking for the audience ---------
def test_taxonomy_280():
    assert build.TAXONOMY_VERSION in ("2.80", "2.81", "2.82", "2.83", "2.84", "2.85", "2.86", "2.87")


def test_280_geography_keys_are_whole_tokens():
    """A geography key never matches inside a longer word: the EMA is not the end of a drug name."""
    cagri = {"title": "Updated: Novo wins approval for CagriSema, gets aggressive on pricing", "source": "Endpoints News",
             "url": "https://endpoints.news/x/", "summary": "Novo's new obesity drug CagriSema secured FDA approval on Thursday"}
    assert build.country_of(cagri) != "European Union"
    co = lambda t: build.country_of({"title": t, "source": "x", "url": "https://example.org/a"})
    assert co("Machine learning-based prediction of sepsis") is None                       # not g-ba (Germany)
    assert co("Cerebral edema detection in post-cardiac arrest patients") is None          # not ema
    assert co("AstraZeneca does an AI deal") is None                                         # not neca
    assert co("Precision dosing: relevance to Indian clinical practice") == "India"          # not elevance
    # unchanged: the keys themselves, and demonyms
    assert co("EMA publishes reflection paper on AI") == "European Union"
    assert co("G-BA decides on a digital health application") == "Germany"
    assert co("Korean AI model spots new liver cancer biomarker") == "South Korea"
    assert co("Japanese regulator clears AI endoscopy tool") == "Japan"
    assert co("Pilot of an AI tool in Indiana") != "India"


_ADJ_CASES = [   # (title, layer, summary, reason) — the four cases of 18 Dec 2026
    ("Updated: Novo wins approval for CagriSema, gets aggressive on pricing", "industry",
     "Novo's new obesity drug CagriSema secured FDA approval, banking on competitive pricing and telehealth providers.",
     "health without AI"),
    ("AI lab launches Conjectures, AI-made catalog of research ideas", "industry",
     "The AI lab released several hundred research ideas generated by AI agents.", "AI without health"),
    ("STAT+: Experiments show AI agents currently lack the ability to reason about science", "industry",
     "At an international machine learning conference, researchers underscore that AI agents struggle at understanding "
     "science.", "AI without health"),
    ("MisLocus: A single-cell imaging benchmark for protein mislocalization", "research",
     "Genetic variants that alter the location of proteins can contribute to disease; benchmarking image representations "
     "for automated detection.", "basic biology"),
]


def test_280_adjacent_ai_cases():
    for t, layer, summ, why in _ADJ_CASES:
        it = {"title": t, "layer": layer, "summary": summ, "source": "x", "url": "https://example.org/a"}
        assert build.adjacent_reason(it) == why, t
        assert build.healthcare_relevance(it) == "Adjacent AI", t


def test_280_health_ai_items_are_not_adjacent():
    kept = [
        ("Coalition for Health AI shares AI cybersecurity playbooks for healthcare orgs", "industry", ""),
        ("Workforce trust determines healthcare AI success", "industry", ""),
        ("Labcorp partners with OpenAI to integrate test results into ChatGPT", "industry",
         "Users can connect their lab results to ChatGPT."),
        ("Enhanced prediction of genetic and electrophysiological factors of heart failure using an AI-ECG model",
         "research", "Artificial-intelligence enabled electrocardiogram models predict heart failure."),
        ("Gilead Sciences Partners with Chai Discovery for AI-Enabled Drug Design", "industry", ""),
    ]
    for t, layer, summ in kept:
        it = {"title": t, "layer": layer, "summary": summ, "source": "x", "url": "https://example.org/a"}
        assert build.adjacent_reason(it) == "", t
        assert build.healthcare_relevance(it) != "Adjacent AI", t
    # a health-system domain is health by its domain, whatever its text
    for layer in ("regulation", "access"):                       # 2.81: Clinical evidence and HEOR & HTA are gated too
        assert not build.is_adjacent({"title": "Novo wins approval for CagriSema", "layer": layer, "summary": ""})
    # a care channel alone is not a technology signal
    assert not build.has_tech_signal({"title": "Glimmer Health expands chronic pain care via telehealth", "summary": ""})
    # digital health without an AI term is not a technology signal; 2.83: nor is a named digital-health pathway
    assert build.adjacent_reason({"title": "Global Digital Health Forum 2026", "layer": "industry", "summary": ""}) \
        == "health without AI"
    for t in ("FDA adds two behavioral health firms to TEMPO pilot", "Sleep app listed in the DiGA directory",
              "Payer covers prescription digital therapeutics", "PECAN listing for a remote monitoring app"):
        assert not build.has_tech_signal({"title": t, "summary": ""}), t
    assert build.has_tech_signal({"title": "Predictive analytics enable preventive care", "summary": ""})
    assert build.has_health_signal("Hippocratic AI raises funds", "")
    assert build.has_health_signal("CHAI publishes AI playbooks", "")
    # health-operations terms are health signals, so a health-AI item cannot drop on a thin summary
    for t in ("AI agent for care coordination", "AI copilot for clinicians", "Startup sells AI to providers",
              "Payers adopt AI", "AI assistant answers patient messages"):
        assert build.has_health_signal(t, ""), t
    assert not build.has_health_signal("AI agents write research ideas", "")


def test_280_title_only_grading_runs_the_title_decidable_test_only():
    raw = {"title": "Siemens Healthineers, Philips awarded ARPA-H funds for stroke robots", "source": "MedTech Dive",
           "url": "https://example.org/a", "declared_layer": "industry", "gnews": False}
    assert build.graded_adjacent_reason(raw, "industry", "", title_only=True) == ""
    mis = dict(raw, title=_ADJ_CASES[3][0], source="arXiv", declared_layer="research")
    assert build.graded_adjacent_reason(mis, "research", "", title_only=True) == "basic biology"
    assert build.graded_adjacent_reason(raw, "(excluded)", "", title_only=False) == ""


def test_280_split_adjacent_and_pipeline_routing():
    """Adjacent AI is in no published list; it is logged. main() routes the full set to the detection log, the cache,
    backfill and source health, and only the published set to counts, history, pages, RSS and exports."""
    import inspect
    pub = {"title": "AI triage tool cuts ED waits for patients", "layer": "industry", "summary": "", "id": "p"}
    adj = {"title": _ADJ_CASES[1][0], "layer": "industry", "summary": _ADJ_CASES[1][2], "id": "a"}
    p, a = build.split_adjacent([pub, adj])
    assert [i["id"] for i in p] == ["p"] and [i["id"] for i in a] == ["a"]
    src = inspect.getsource(build.main)
    assert "items, adjacent = split_adjacent(items)" in src and "all_items = items + adjacent" in src
    assert "log_detections(all_items" in src
    # source health counts the published items, as the validator recounts them (checks B01, B04)
    assert "health = diagnostics(items," in src and "diagnostics(all_items" not in src
    for call in ("overview_stats(items)", "log_history(items", "overview_html(items", "render(items", "write_rss(items)",
                 "write_topic_feeds(items)", "write_manifest(items", "write_export(items"):
        assert call in src, call
    assert src.index("split_adjacent(items)") < src.index("overview_stats(items)")


def test_280_vendor_release_is_excluded_in_every_domain():
    wire = {"title": "Subtle Medical Expands AI Imaging Portfolio in Brazil with ANVISA Approval of SubtleHD",
            "source": "A news search", "publisher": "PR Newswire", "gnews": True,
            "url": "https://news.google.com/rss/articles/CBMiABC", "summary": ""}
    for layer in ("regulation", "industry", "clinical", "access"):
        assert build.apply_classification_refiners([dict(wire, layer=layer)]) == [], layer
    by_host = dict(wire, publisher="", source="x", gnews=False, url="https://www.businesswire.com/news/home/1/en/")
    assert build.is_vendor_release(by_host)
    # a release whose title names a public or academic issuer is not a vendor release
    assert not build.is_vendor_release(dict(wire, title="University of Leeds launches AI pathology programme"))
    # the same approval reported by a news outlet stays, as an unconfirmed report
    news = dict(wire, publisher="Kalkine", source="A news search", layer="regulation")
    kept = build.apply_classification_refiners([dict(news)])
    assert kept and build.classify_evidence(kept[0])[0] == build.REPORTED_AUTH


def test_280_stock_tips_and_stock_lists_are_excluded_in_every_domain():
    tips = ("3 Medical Device Stocks for 2027 as AI Moves Into More Clinical Uses",
            "Best AI healthcare stocks to buy now", "Top health AI stocks for the next decade",
            "Vaccine stocks to buy as AI speeds up discovery", "3 hospital stocks for 2027",
            "Five medical AI stocks analysts like", "Medical AI shares to watch this week",
            "Imaging AI maker's stock gets a buy rating", "Analyst lifts price target on health AI stock",
            "AI diagnostics movers: Alpha (NASDAQ: AAA), Beta (NYSE: BBB)")
    item = {"source": "A news search", "publisher": "A news site", "gnews": True, "summary": "",
            "url": "https://news.google.com/rss/articles/CBMiABC"}
    for t in tips:
        assert build.is_stock_tip(t), t
        for layer in ("regulation", "industry", "clinical", "access", "heor", "research"):
            assert build.apply_classification_refiners([dict(item, title=t, layer=layer)]) == [], (t, layer)
    # supplies, a report that mentions a share price, one ticker, and a plan to stock something stay
    for t in ("AI model forecasts vaccine stocks for 2027", "Top 10 countries by blood stocks: an AI forecast",
              "What Does NMPA Approval Mean for CurveBeam AI's Orthopaedic Imaging Expansion (ASX:CVB)?",
              "AI firm's shares rise after Medicaid coverage", "Hospitals shares AI playbook to buy time",
              "Coalition for Health AI shares AI cybersecurity playbooks for healthcare orgs",
              "Medicare sets price targets for AI devices"):
        assert not build.is_stock_tip(t), t
    assert "Investor content (stock tips" in build.SCOPE_NOTE


def test_280_a_journal_article_is_never_a_news_round_up():
    art = {"title": "R WE ready for reimbursement? A round-up of developments in real-world evidence relating to health "
                    "technology assessment: part 29.", "source": "PubMed", "summary": "", "layer": "heor",
           "url": "https://pubmed.ncbi.nlm.nih.gov/43204476/", "pubtype": ["Journal Article"]}
    assert [i["layer"] for i in build.apply_classification_refiners([dict(art)])] == ["heor"]
    # a news round-up still leaves the evidence domains, also when found through a news search
    for over in ({"source": "Fierce Healthcare", "url": "https://www.fiercehealthcare.com/a", "pubtype": []},
                 {"url": "https://news.google.com/rss/articles/CBMiABC", "gnews": True}):
        news = dict(art, **over)
        assert build.refine_roundups_out_of_evidence([news])[0]["layer"] == "industry", over


def test_280_clinical_areas_anatomy_and_diseases_are_health_terms_in_every_relevance_test():
    for t in ("CPU-benchmarked deep learning for expert-defined myocardial perfusion classification",
              "Machine learning for cardiac amyloidosis", "Neural network segments tumours", "AI for stroke triage",
              "Deep learning flags septic shock", "Language models in hepatocellular carcinoma", "AI reads chest x-rays",
              "Polyp detection with deep learning", "Transformer model of renal function"):
        assert build.has_clinical_term(t) and build._health_relevant(t) and build.has_health_signal(t), t
        for layer in ("research", "industry"):
            assert build.adjacent_reason({"title": t, "summary": "", "layer": layer, "source": "x", "url": ""}) == "", t
    # every clinical area of the clinical-focus figure counts (one vocabulary)
    for label, keys in build.SPECIALTIES:
        for k in keys:
            assert build.has_health_signal(f"AI and {k}"), (label, k)
    # figurative uses are not clinical
    for t in ("AI brain drain hits a search company", "Trust is at the heart of agentic AI", "AI anxiety grips workers",
              "AI funding surges again", "AI bio startup Polyphron raises $82M"):
        assert not build.has_clinical_term(t) and not build.has_health_signal(t), t
    # the validator's scope check reads the same vocabulary
    item = {"id": "s6", "title": "Deep learning for myocardial perfusion", "summary": "", "layer": "research",
            "source": "x", "url": "https://example.org/s6"}
    assert build._health_relevant(item["title"], item["summary"])
    # 2026-12-19: emergency, operative and genetic-variant papers, on the title alone
    for t in ("Artificial intelligence in emergency trauma perioperative management: applications, performance "
              "benchmarks, and translation barriers.",
              "Risk Stratification of Non-Missense KCNH2 Variants Using Deep Generative Models Pretrained on Public Data",
              "Machine learning for postoperative complications"):
        assert build._health_relevant(t) and build.has_health_signal(t), t
    assert not build.has_health_signal("WiFo-2: a generalist foundation model unifies heterogeneous wireless system design.")


def test_280_rank_trial_registration_and_training():
    base = {"title": "AI triage tool randomised trial", "source": "ClinicalTrials.gov", "layer": "clinical",
            "url": "https://clinicaltrials.gov/study/NCT00000000", "summary": "", "_text": "registry record"}   # 2.84: held
    s, why = build.rank_score(base)
    assert any(w.startswith("Trial registration") for w in why) and not any(w == "Registered trial" for w in why)
    assert s == build.rank_score(dict(base, url="https://example.org/a", source="x"))[0] - 1
    news = {"title": "This hospital started AI training with the CEO", "source": "MobiHealthNews", "layer": "industry",
            "url": "https://example.org/a", "summary": ""}
    assert build.is_training_only(news)
    s2, why2 = build.rank_score(news)
    assert any(w.startswith("Education or training only") for w in why2)
    assert s2 == build.rank_score(dict(news, title="This hospital started AI scheduling with the CEO"))[0] - 1
    for t in ("STAT+: Why health AI pilots in Utah may be on a collision course with the FDA",
              "GPs should receive mandatory training on AI tools, MHRA recommends",
              "FDA robotic medical device workshop focuses on safety"):
        assert not build.is_training_only(dict(news, title=t)), t
    # a study of an education intervention is evidence, not training-only
    assert not build.is_training_only({"title": "AI-Integrated Mobile Education in Hemodialysis", "layer": "clinical",
                                       "source": "ClinicalTrials.gov", "url": "https://clinicaltrials.gov/study/NCT1"})
    assert "Trial registration" in build.RANKING_RULES_HTML and "Education or training only" in build.RANKING_RULES_HTML


def test_280_tie_break_and_clinical_slot():
    off = {"title": "CMS final rule: payment for an AI system", "source": "CMS", "layer": "access",
           "url": "https://www.federalregister.gov/d/1", "summary": "", "materiality": "coverage_or_payment_change",
           "record_status": "other"}
    reg = {"title": "AI tool trial", "source": "ClinicalTrials.gov", "layer": "clinical",
           "url": "https://clinicaltrials.gov/study/NCT1", "summary": "", "record_status": "trial registry record"}
    pre = {"title": "AI tool preprint", "source": "medRxiv", "layer": "clinical", "url": "https://www.medrxiv.org/x",
           "summary": "", "record_status": "preprint"}
    news = {"title": "AI tool news", "source": "STAT", "layer": "industry", "url": "https://example.org/n", "summary": "",
            "record_status": "other", "materiality": "news_commentary"}
    assert build.source_role(off) == "official"
    assert build.tie_rank(off) == 0 and build.tie_rank(news) == 1 and build.tie_rank(reg) == build.tie_rank(pre) == 2
    # equal score: the official decision first, the registration last, whatever the feed order
    items = [dict(reg, id="r", is_primary=True), dict(news, id="n", is_primary=True), dict(off, id="o", is_primary=True)]
    order = [e["lead"]["id"] for e in build.select_top_updates(items, score=lambda i: 3, per_source=5)]
    assert order == ["o", "n", "r"]
    # the Clinical evidence slot prefers a journal-indexed article, then a preprint, then a registration
    today = build.datetime.now(build.timezone.utc).date()
    d = today.isoformat()
    art = {"title": "AI tool cohort study", "source": "PubMed", "layer": "clinical", "url": "https://pubmed.ncbi.nlm.nih.gov/1/",
           "summary": "", "record_status": "journal-indexed article", "date": d, "id": "a", "is_primary": True}
    reg, pre, art = (dict(x, _text="An AI tool.") for x in (reg, pre, art))      # read by the relevance gate
    # the registration (economic endpoint) and the preprint outrank the article, so only the preference picks it
    pool = [dict(reg, date=d, id="r", is_primary=True, tier="daily", summary="Primary outcome: cost per patient."),
            dict(pre, date=d, id="p", is_primary=True, tier="daily"), art]
    assert build.rank_score(pool[0])[0] > build.rank_score(pool[1])[0] > build.rank_score(art)[0]
    slot = [s for s in build.featured_slots({"featured_pool": pool}, today=today) if s["layer"] == "clinical"]
    assert slot and slot[0]["item"]["id"] == "a"
    slot = [s for s in build.featured_slots({"featured_pool": pool[:2]}, today=today) if s["layer"] == "clinical"]
    assert slot and slot[0]["item"]["id"] == "p"
    # the Evidence importance sort breaks ties the same way
    assert "((b.score||0)-(a.score||0))||((a.tb??1)-(b.tb??1))" in (_ROOT / "build.py").read_text(encoding="utf-8")
    assert "tb" in build.CLIENT_FIELDS


# --- Pre-launch polish (2026-12-19) ---------------------------------------------------------------------------------
def test_every_published_jurisdiction_count_agrees_and_the_validator_checks_it():
    import re as _re
    items, o, pages, _j = _render_site()
    n = build.coverage_jurisdiction_count(_SITE_COV)
    want = build.jurisdictions_text(n)
    assert want == f"{n} jurisdictions or groups"
    site = {k: pages[k] for k in ("index.html", "analysis.html", "evidence.html", "methods.html", "about.html")}
    site["coverage.html"] = f'<div class="sub">6 sources · {want} with at least one source</div>'
    check = validate_build.jurisdiction_count_issues
    assert check(site) == []
    an = _html_unescape(_re.sub(r"<[^>]+>", " ", pages["analysis.html"]))
    assert an.count(want) == 2                                                    # the note above A6 and its table row
    assert want in _html_unescape(_re.sub(r"<[^>]+>", " ", pages["methods.html"]))
    # one page with another number, another noun, or no count
    assert any("counts differ" in x for x in check(dict(site, **{"coverage.html": site["coverage.html"].replace(
        want, build.jurisdictions_text(n + 1))})))
    for fn in ("analysis.html", "methods.html"):
        assert any("counts differ" in x for x in check(dict(site, **{fn: site[fn].replace(
            want, build.jurisdictions_text(n + 1), 1)}))), fn
    assert any("is not" in x for x in check(dict(site, **{"methods.html": site["methods.html"].replace(
        want, f"{n} jurisdictions")})))
    assert "coverage.html: no jurisdiction count" in check(dict(site, **{"coverage.html": "<p>none</p>"}))
    # the validator runs it on the written pages
    d = Path(tempfile.mkdtemp())
    page, _docs, _rows, _s = _cov_write()
    for fn, pg in dict(site, **{"coverage.html": page}).items():
        (d / fn).write_text(pg, encoding="utf-8")
    run = lambda: {i.code for i in validate_build.run_validation(
        items, o, _SITE_HEALTH, {"check_links": False, "docs_dir": str(d)}, build, rendered_html=None).issues}
    m = build.coverage_jurisdiction_count(_s)
    for fn, pg in site.items():
        if fn != "coverage.html":
            (d / fn).write_text(pg.replace(want, build.jurisdictions_text(m)), encoding="utf-8")
    assert "B05_jurisdiction_counts" not in run()
    (d / "coverage.html").write_text(page.replace(build.jurisdictions_text(m), build.jurisdictions_text(m + 1)),
                                     encoding="utf-8")
    assert "B05_jurisdiction_counts" in run()


def test_analysis_institutional_assessment_holds_heor_table_fda_list_and_the_direct_monitoring_note():
    import re as _re
    items, o = _pipeline()
    o = dict(o, fda_list=_fda_panel50([("K260001", "Example AI triage", "Example Co", "2026-09-30")]))
    _home, an = build.overview_html(items, None, o, [], "", cov_summary=_SITE_COV, health=_SITE_HEALTH)
    ev = an.split('id="evidence-generation"', 1)[1].split('id="institutional-assessment"', 1)[0]
    ia = an.split('id="institutional-assessment"', 1)[1].split('id="routes-to-adoption"', 1)[0]
    assert "HEOR &amp; HTA developments by subtype" in ia and "HEOR &amp; HTA developments by subtype" not in ev
    # the note above A6, with its numbers from the coverage table (US counted once; Korea has no source; global out)
    note = ('Of 4 jurisdictions or groups, formal decisions are monitored directly in 1 of 4 for regulatory decisions, '
            '1 of 4 for HTA and 2 of 4 for payers; elsewhere through news searches.')
    assert note in ia and ia.index(note) < ia.index("Activity, formal decisions and source coverage")
    assert build.coverage_jurisdiction_count(_SITE_COV) == 4
    assert [build.coverage_official_count(_SITE_COV, c) for c in ("authorisations", "hta", "payer")] == [1, 1, 2]
    # the FDA list: the latest update, the lag stated
    assert "Recent FDA AI-enabled device authorisations" in ia and build.FDA_RECENT_LAG in ia
    assert ">Example AI triage</a>" in ia
    assert an.count('<figure class="fig"') == 9                                   # the list and note are not figures


def test_registry_status_and_phase_are_plain_text():
    assert build.ctgov_status_text("ACTIVE_NOT_RECRUITING") == "Active, not recruiting"
    assert build.ctgov_status_text("NOT_YET_RECRUITING") == "Not yet recruiting"
    assert build.ctgov_status_text("RECRUITING") == "Recruiting"
    assert build.ctgov_status_text("COMPLETED") == "Completed"
    assert build.ctgov_status_text("SOME_NEW_CODE") == "Some new code"
    assert build.CTGOV_PHASE["NA"] == "" and build.CTGOV_PHASE["PHASE2"] == "Phase 2"

    class _R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return {"studies": [{"protocolSection": {
                "identificationModule": {"nctId": "NCT00000001", "briefTitle": "AI triage study"},
                "sponsorCollaboratorsModule": {"leadSponsor": {"name": "Example University"}},
                "designModule": {"phases": ["NA"]}, "statusModule": {"overallStatus": "ACTIVE_NOT_RECRUITING",
                                                                     "lastUpdatePostDateStruct": {"date": "2026-12-10"}},
                "outcomesModule": {"primaryOutcomes": [{"measure": "Accuracy"}]}}}]}
    saved, saved_clean = getattr(build.requests, "get", None), build.clean
    build.requests.get = lambda *a, **k: _R()
    build.clean = lambda t, limit=320: t                        # this file stubs the HTML parser clean() uses
    try:
        items, _dead = build.fetch_ctgov([{"name": "x", "tier": "daily", "layer": "clinical", "query": "q"}], 7)
    finally:
        build.clean = saved_clean
        if saved is None:
            del build.requests.get
        else:
            build.requests.get = saved
    assert items and items[0]["summary"] == "Example University · Active, not recruiting — primary endpoint: Accuracy"


def test_summary_text_has_a_space_at_element_boundaries_and_the_text_layer_reads_summaries():
    # the real parser (this file stubs bs4 for speed): element boundaries become spaces
    stub = sys.modules.pop("bs4", None)
    try:
        import importlib
        real = importlib.import_module("bs4")
    except ImportError:
        real = None
    finally:
        sys.modules.pop("bs4", None)
        if stub is not None:
            sys.modules["bs4"] = stub
    if real is not None:
        saved = build.BeautifulSoup
        build.BeautifulSoup = real.BeautifulSoup
        try:
            assert build.clean("<p>Final</p><p>first-choice accuracy</p>") == "Final first-choice accuracy"
            assert build.clean("Cost<br>effectiveness <b>model</b>") == "Cost effectiveness model"
            # a link text built from inline elements (a scraped list) keeps its word boundaries
            a = real.BeautifulSoup('<a href="/x"><span>Final</span><span>report</span></a>', "html.parser").a
            assert build.clean(a.get_text(" "), 200) == "Final report"
            assert build.clean(a.get_text(), 200) == "Finalreport"                   # what the old code produced
        finally:
            build.BeautifulSoup = saved
    import inspect
    assert 'clean(a.get_text(" "), 200)' in inspect.getsource(build) and "clean(a.get_text(), 200)" not in \
        inspect.getsource(build)
    # every summary the Evidence page ships passes the text-layer check
    items, o, pages, _j = _render_site()
    own = [x for i in items for x in (i.get("title"), i.get("source"), i.get("publisher"), build.publisher_name(i))]
    summaries = [i.get("summary") for i in items if i.get("summary")]
    assert summaries
    for t in summaries:
        assert not _text_layer_defects(t, own), t
    assert _text_layer_defects("primary endpoint: 12of 40 patients", [])               # the check catches a join


def test_evidence_cadence_tag_is_explained_and_why_ranked_sits_beside_mark_read():
    items, o, pages, _j = _render_site()
    ev = pages["evidence.html"]
    assert '<p class="tierleg">Daily, Weekly, Monthly: how often the source is checked.</p>' in ev
    assert 'aria-label="How often the source is checked"><span class="tierl">Source checked:</span>' in ev
    assert "title=\"How often the source is checked: ${esc(LABEL[i.tier]||'')}\"" in build.JS
    css = build.CSS
    assert ".acts{margin-top:var(--sp-lab);display:flex;flex-wrap:wrap;gap:4px 16px;align-items:flex-start}" in css
    assert ".whyrank{flex:1 1 220px;min-width:0}" in css and "flex:none}" in css.split(".acts button{", 1)[1][:260]


def test_methods_overview_three_lines_and_public_rules_private_sources_wording():
    import re as _re
    items, o, pages, _j = _render_site()
    me = pages["methods.html"]
    box = me.split('<section class="msum"', 1)[1].split("</section>", 1)[0]
    ov = _re.findall(r"<p>([^<]+)</p>", box.split('<div class="msum-o">', 1)[1].split("</div>", 1)[0])
    assert [_html_unescape(x) for x in ov] == list(build.METHODS_OVERVIEW) and len(ov) == 3
    assert box.index('class="msum-o"') < box.index("<ul>")
    allp = "".join(pages.values())
    assert "transparent rule" not in allp.lower() and "transparent, deterministic" not in allp.lower()
    assert "The classification rules are public; the source list and search queries are kept private." in me


def test_about_rebuilt_line_states_the_schedule():
    items, o, pages, _j = _render_site()
    ab = pages["about.html"]
    assert build.REBUILT_LINE == "Rebuilt daily (scheduled from 07:13 UTC, with retries later in the day)."
    assert build.REBUILT_LINE in _html_unescape(ab) and "every morning" not in ab
    wf = (_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
    assert 'cron: "13 7 * * *"' in wf                                                  # the line matches the schedule
    assert "every morning" not in (_ROOT / "README.md").read_text(encoding="utf-8")


def test_coverage_and_corrections_share_the_header_navigation_and_title_format():
    import re as _re
    items, o, pages, _j = _render_site()
    cov, _docs, _rows, _s = _cov_write()
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.write_corrections("2026-12-16T07:13:00Z")
        corr = (build.DOCS / "corrections.html").read_text(encoding="utf-8")
    finally:
        build.DOCS = saved
    for name, pg, h1 in (("Coverage", cov, "Source coverage"), ("Corrections", corr, "Corrections")):
        assert f"<title>{build.page_title(name)}</title>" in pg
        assert '<a class="skip" href="#main">Skip to content</a>' in pg and '<main id="main">' in pg
        hdr = pg.split('<header class="mh">', 1)[1].split("</header>", 1)[0]
        assert [l for _t, _f, l in build.site_tabs()] == _re.findall(r'<a class="tab" href="[^"]+" data-tab="\w+">(\w+)',
                                                                     hdr)
        assert 'aria-current="page"' not in hdr and "Updated " in hdr and 'id="fresh"' in hdr
        assert f'<h1 class="ptitle">{h1}</h1>' in pg and "back to the monitor" not in pg
        assert build.FAVICON_LINKS in pg and "script-src 'self' 'unsafe-inline'" in pg
    for fn, pg in pages.items():
        assert pg.split("<title>", 1)[1].split("</title>", 1)[0].endswith(build.SITE_NAME) or fn == "index.html"
    # corrections: the latest taxonomy open, older ones collapsed
    groups = _re.findall(r'<details class="corrg"( open)?><summary><span class="sec">Taxonomy ([\d.]+)</span>', corr)
    assert groups[0] == (" open", build.TAXONOMY_VERSION) and all(not o_ for o_, _t in groups[1:]) and len(groups) > 1


def test_favicon_beta_badge_and_mobile_tabs():
    items, o, pages, _j = _render_site()
    for fn, pg in pages.items():
        assert build.FAVICON_LINKS in pg, fn
        assert '<span class="beta">Beta</span>' in pg.split('<p class="mh-word">', 1)[1].split("</p>", 1)[0], fn
    svg = (_ROOT / "docs" / "favicon.svg").read_text(encoding="utf-8")
    assert svg.startswith('<svg xmlns="http://www.w3.org/2000/svg"') and "#8E2A2A" in svg and "href" not in svg
    ico = (_ROOT / "docs" / "favicon.ico").read_bytes()
    assert ico[:4] == b"\x00\x00\x01\x00" and ico[4] >= 2 and b"\x89PNG" in ico                # self-contained ICO
    css = build.CSS
    mob = css.split("@media(max-width:640px){", 1)[1]
    assert ".tabs{margin:0 -16px;padding:0 6px;flex-wrap:nowrap;gap:0;overflow-x:auto;scrollbar-width:none}" in mob
    assert "mask-image" not in mob.split(".tabs{", 1)[1].split("}", 1)[0]
    assert ".beta{display:inline-block;" in css
    # the badge reads as a word after the site name in the text layer
    assert "Evidence Monitor Beta" in _css_free_text(pages["index.html"])


# --- Near-duplicate merge: the lead only, specific words, document identifiers (2026-12-19) --------------------------
def _nd(n, title, url, **kw):
    return dict({"id": f"n{n}", "title": title, "url": url, "source": "x", "layer": "clinical", "date": "2026-12-17",
                 "summary": ""}, **kw)


_ND_STUDIES = [
    ("FDA-Authorized AI/ML Tool for Sepsis Prediction: Development and Validation.", "43100001"),
    ("Machine Learning-Based Prediction of Sepsis and Associated In-Hospital Mortality in Trauma Patients: A Nationwide "
     "Retrospective Cohort Study for Model Development and Validation.", "43100002"),
    ("Artificial intelligence-assisted multiparametric ultrasound versus MRI to detect prostate cancer (PCAVISION): a "
     "prospective, multicentre, paired, non-inferiority, diagnostic study in the Netherlands.", "43100003"),
    ("Diagnostic accuracy of computer-aided detection-assisted reading versus clinician reading for polyp detection in "
     "colon capsule endoscopy: a paired, non-inferiority study.", "43100004"),
    ("Generative Artificial Intelligence for Health Technology Assessment: Opportunities, Challenges, and Policy "
     "Considerations", ""),
    ("Generative Artificial Intelligence for Systematic Literature Reviews: A Good Practices Report of an ISPOR Special "
     "Task Force", ""),
    ("R WE ready for reimbursement? A round-up of developments in real-world evidence relating to health technology "
     "assessment: part 29.", "43100007"),
    ("Evaluating public AI-ECG foundation models across diverse real-world clinical cohorts", ""),
    ("Scaling ECG foundation models and identifying a threshold for effective representation learning.", "43100009"),
    ("Reproducible Multidomain Harmonization Framework for AI/ML-Ready Real-World Oncology Data", ""),
    ("Remote Patient Monitoring for Chronic Heart Failure in a Safety Net Hospital System: A Propensity Matched Cohort "
     "Study Using Real World Data", ""),
]


def test_near_duplicate_merge_keeps_different_studies_separate():
    # with their identifiers, and on the titles alone (the words, not only the identifiers, keep them apart)
    for with_ids in (True, False):
        items = [_nd(n, t, f"https://pubmed.ncbi.nlm.nih.gov/{p}/" if p and with_ids else f"https://example.org/{n}")
                 for n, (t, p) in enumerate(_ND_STUDIES)]
        assert len(build.collapse_near_duplicates(items)) == len(items), with_ids


def test_near_duplicate_merge_compares_with_the_lead_only():
    lead = _nd(1, "Ellipsis Corvus Nimbus raises Series B to expand dermatology triage platform abroad",
               "https://example.org/1")
    mid = _nd(2, "Ellipsis Corvus Nimbus Quillon", "https://example.org/2")
    far = _nd(3, "Corvus Nimbus Quillon", "https://example.org/3")
    sim = build.duplicate_similarity
    assert sim(lead, mid) and sim(mid, far) and not sim(lead, far)                  # a chain: lead - mid - far
    for order in ([lead, mid, far], [far, mid, lead], [mid, far, lead]):
        assert [[order[n]["id"] for n in c] for c in build.near_duplicate_clusters(order)] == [["n1", "n2"], ["n3"]]
        assert {i["id"] for i in build.collapse_near_duplicates(order)} == {"n1", "n3"}


def test_near_duplicate_merge_ignores_generic_words_and_still_merges_one_story():
    a = _nd(1, "Real-world clinical evaluation of an AI care model: ready for patients?", "https://example.org/1")
    b = _nd(2, "Is the world ready? Real clinical study of AI model care for patients", "https://example.org/2")
    assert not build.duplicate_similarity(a, b) and not build._dup_specific("Real world AI health study model care")
    pairs = (("Ellipsis Health raises $70M series B, backed by CVS, Salesforce, to expand AI care manager",
              "Ellipsis Health raises $70M to expand AI care manager"),
             ("Subtle Medical Receives ANVISA Approval for Two AI Imaging Tools",
              "Subtle Medical Wins ANVISA Approval for Two AI Imaging Tools"),
             ("MHRA consults on fast-track for AI medical device updates",
              "MHRA consults on fast-track for AI medical device updates"))
    for x, y in pairs:
        out = build.collapse_near_duplicates([_nd(1, x, "https://example.org/1"),
                                              _nd(2, y, "https://news.google.com/rss/articles/CBMiA")])
        assert [i["id"] for i in out] == ["n1"], x
    # different stories that share a programme or an event series stay apart
    for x, y in (("Oura Ring to Support ARPA-H Research Into AI-Enabled Heart Failure Care",
                  "ARPA-H Awards up to $5.4 Million To Ensure Safety of Clinical AI Agent for Heart Failure"),
                 ("Nordic and Poland LNG Virtual Event: Leveraging AI for regulatory assessment of medical devices",
                  "India LNG Virtual Event: Digital Transformation & AI in Pharmaceutical and Medical Device Regulation")):
        assert not build.duplicate_similarity(_nd(1, x, "https://example.org/1"), _nd(2, y, "https://example.org/2")), x


def test_fda_device_records_are_matched_by_fda_number_only():
    base = "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/"

    def rec(n, name, num, page="cfpmn/pmn.cfm?ID="):
        return dict(_nd(n, f"FDA 510(k) cleared: {name}", base + page + num), layer="regulation",
                    source="FDA \u2014 AI device authorisations")
    # different numbers are different decisions, however alike the titles (pairs the title test used to merge)
    recs = [rec(1, "ECG Analysis Software (AiTiALVSD)", "K254302"), rec(2, "Tempus ECG-MR", "K254297"),
            rec(3, "SCENARIA View Phase 6.0", "K261229"), rec(4, "FCT iStream Phase 2", "K253836"),
            rec(5, "Corvus Nimbus Triage", "K260001"), rec(6, "Corvus Nimbus Triage", "K260002")]
    assert len(build.collapse_near_duplicates(recs)) == len(recs)
    out = [dict(i, date="2026-09-18") for i in recs]
    build.assign_event_clusters(out)
    assert len({i["cluster_id"] for i in out}) == len(recs) and all(i["is_primary"] for i in out)
    # one number is one decision, whatever the title or the FDA page
    same = [rec(1, "Corvus Nimbus Triage", "DEN250001"), rec(2, "Another name", "den250001", "cfpmn/denovo.cfm?id=")]
    assert len(build.collapse_near_duplicates(same)) == 1
    # PMA supplements are separate decisions
    pma = [rec(n, "Corvus Nimbus Implant", f"P250001{s}", "cfpma/pma.cfm?num=") for n, s in enumerate(("", "S001", "S002"))]
    assert len(build.collapse_near_duplicates(pma)) == 3
    # a news story never removes the FDA record, and news stories still merge with each other
    news = [_nd(n, "FDA 510(k) cleared: Corvus Nimbus Triage, the company announced today", f"https://example.org/{n}")
            for n in (8, 9)]
    kept = {i["id"] for i in build.collapse_near_duplicates([recs[4]] + news)}
    assert "n5" in kept and len(kept) == 2


def test_fda_device_record_is_always_a_decision():
    # the device's name never makes FDA's own 510(k), De Novo or PMA record a proposal, a notice or a report
    base = "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/"
    recs = [("FDA 510(k) cleared: Spine Planning (3.0); Spine & Trauma Navigation; Alignment System Spine",
             "cfpmn/pmn.cfm?ID=K262257"),
            ("FDA 510(k) cleared: Draft Plan Consult AI", "cfpmn/pmn.cfm?ID=K260001"),
            ("FDA 510(k) cleared: Symptom checker strategy report", "cfpmn/pmn.cfm?ID=K260002"),
            ("FDA De Novo granted: Perspective Planning Software", "cfpmn/denovo.cfm?id=DEN250001"),
            ("FDA PMA approved: Seek Planning AI", "cfpma/pma.cfm?num=P250001S001")]
    for title, page in recs:
        it = {"title": title, "url": base + page, "source": "FDA \u2014 AI device authorisations", "summary": "",
              "layer": "regulation", "declared_layer": "regulation"}
        assert build.classify_evidence(it)[0] == "Regulatory authorisation", title
        assert build.materiality(it) == "formal_regulatory_decision", title
        assert build.access_facets(it)[0] == "Authorisation", title
        g = build.classify_for_eval(it)
        assert (g["evidence_type"], g["materiality"]) == ("Regulatory authorisation", "formal_regulatory_decision"), title
    # the same words elsewhere keep their rule: a plan to seek clearance is not a decision, and a news report of a
    # clearance is not the FDA's record even when it links to it
    plan = {"title": "Corvus plans to seek FDA clearance for spine planning software", "url": "https://www.gov.uk/x",
            "source": "MHRA \u2014 GOV.UK (primary)", "summary": "", "layer": "regulation"}
    assert build.classify_evidence(plan)[0] == "Consultation / policy"
    news = {"title": recs[0][0], "url": base + recs[0][1], "source": "Example Daily", "summary": "", "layer": "regulation"}
    assert build.materiality(news) != "formal_regulatory_decision"


def test_different_document_identifiers_never_merge():
    t = "Corvus triage algorithm for diabetic retinopathy screening in Norway"
    urls = ["https://pubmed.ncbi.nlm.nih.gov/43100011/", "https://pubmed.ncbi.nlm.nih.gov/43100012/",
            "https://clinicaltrials.gov/study/NCT01234567", "https://doi.org/10.1000/abc.1",
            "https://www.federalregister.gov/documents/2026/11/06/2026-22739/x", "https://arxiv.org/abs/2612.00001"]
    items = [_nd(n, t, u) for n, u in enumerate(urls)]
    assert len(build.collapse_near_duplicates(items)) == len(urls)
    # a news report of the paper carries no identifier and merges; a trial cited in an abstract is not the paper's own id
    assert len(build.collapse_near_duplicates([items[0], _nd(9, t, "https://example.org/news")])) == 1
    cites = dict(items[0], summary="Registered as NCT01234567.")
    assert build.different_documents(cites, items[2]) and build.document_ids(cites) == {"pmid:43100011"}
    # the same paper, read from PubMed and from the publisher's feed: the DOI PubMed lists joins them
    pm, pub = dict(items[0], _doi="10.1000/ABC.1"), dict(items[3], title="Another wording of the headline")
    assert not build.different_documents(pm, pub) and len(build.collapse_near_duplicates([pm, pub])) == 1
    xml = (b"<r><PubmedArticle><MedlineCitation><PMID>1</PMID></MedlineCitation><PubmedData><ArticleIdList>"
           b"<ArticleId IdType='pubmed'>1</ArticleId><ArticleId IdType='doi'>10.1000/abc.1</ArticleId></ArticleIdList>"
           b"</PubmedData></PubmedArticle></r>")
    assert build._parse_pubmed_xml(xml)["1"]["doi"] == "10.1000/abc.1"
    # two provisions of one Federal Register document are two items
    fr = [_nd(n, f"CMS CY2027 OPPS final rule: payment for {p}", urls[4] + f"#h-{n}") for n, p in
          enumerate(("DeepView AI System", "NeuroMatch"))]
    assert len(build.collapse_near_duplicates(fr)) == 2
    # nor in the curated event list or the grouping into developments
    ev = [dict(_nd(n, "FDA draft guidance on generative AI devices: a commentary", u), layer="regulation")
          for n, u in enumerate(urls[:2])]
    assert len(build.collapse_event_clusters(ev)) == 2
    assert build.event_count(build.assign_event_clusters(ev)) == 2


def test_developments_group_on_the_lead_only_and_mhra_reports_still_group():
    items = build.assign_event_clusters(_ev_items(_MHRA_EVENT))
    assert build.event_count(items) == 1
    kept = build.collapse_near_duplicates([dict(i, summary="") for i in _ev_items(_MHRA_EVENT)])
    assert build.event_count(build.assign_event_clusters(kept)) == 1
    # a - b and b - c report one development each; c does not match a, the lead
    rows = [("FDA opens Corvus sandbox for triage", "STAT", "https://example.org/1", "2026-12-09", "Industry press"),
            ("FDA Corvus sandbox adds Nimbus vendor", "STAT", "https://example.org/2", "2026-12-10", "Industry press"),
            ("FDA warns Nimbus vendor", "STAT", "https://example.org/3", "2026-12-11", "Industry press")]
    out = build.assign_event_clusters(_ev_items(rows))
    assert [i["cluster_id"] for i in out] == ["ev-m0", "ev-m0", "ev-m2"]
    # generic words never link two reports that name the same body
    rows = [("FDA real-world study of clinical AI models", "STAT", "https://example.org/1", "2026-12-09", "Industry press"),
            ("FDA says the world is ready for real clinical AI study data", "STAT", "https://example.org/2", "2026-12-09",
             "Industry press")]
    assert build.event_count(build.assign_event_clusters(_ev_items(rows))) == 2


def test_a_local_build_stops_when_its_configuration_differs_from_the_private_copy():
    import contextlib
    import io
    root, priv = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
    load = lambda text: {"rss": [{"name": x[2:]} for x in text.splitlines() if x.startswith("- ")]}   # yaml is a stub here
    local, ref = root / "feeds.yaml", priv / "feeds.yaml"
    local.write_bytes(b"- a\r\n- b\r\n")
    saved = (build.yaml, build.ROOT, build.private_get, os.environ.get(build.PRIVATE_EXT_ENV))
    build.yaml = types.SimpleNamespace(safe_load=load)

    def stop():
        try:
            build.check_local_config(local, str(priv))
        except SystemExit as e:
            return str(e)
        return ""
    try:
        assert "not compared" in build.check_local_config(local, "")                  # a clone without a private copy
        assert "not compared" in build.check_local_config(local, str(priv))
        ref.write_bytes(b"- a\n- b\n")
        assert "matches the private copy (2 sources)" in build.check_local_config(local, str(priv))  # line endings aside
        ref.write_bytes(b"- a\n- b\n- c\n")
        assert stop().startswith("STOPPED") and "2 vs 3 sources" in stop()
        ref.write_bytes(b"- a\n- B\n")                                                # same count, other content
        assert "2 vs 2 sources" in stop()
        # the build calls it before it reads a local configuration, and not when the private store supplied one
        build.ROOT, os.environ[build.PRIVATE_EXT_ENV] = root, str(priv)
        with contextlib.redirect_stdout(io.StringIO()):
            build.private_get = lambda *a, **k: (None, None)
            try:
                build.load_feeds_config(None)
                raise AssertionError("a stale configuration was used")
            except SystemExit:
                pass
            build.private_get = lambda *a, **k: ("- x\n", None)
            assert build.load_feeds_config("t") == {"rss": [{"name": "x"}]}
    finally:
        build.yaml, build.ROOT, build.private_get = saved[:3]
        if saved[3] is None:
            os.environ.pop(build.PRIVATE_EXT_ENV, None)
        else:
            os.environ[build.PRIVATE_EXT_ENV] = saved[3]


# --- Schedule gate fails open (2026-12-19): a network error builds; only a confirmed build of today skips ----------
def _gate_bash():
    import shutil as _sh
    for c in ("C:/Program Files/Git/bin/bash.exe", _sh.which("bash")):
        if c and Path(c).exists() and "system32" not in str(c).lower():
            return c
    return None


def _gate_step_text():
    """The gate job's steps block and the script of its step `g`, read as text (yaml may be a stub in this file)."""
    wf = (_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    job = wf.split("\n  gate:\n", 1)[1].split("\n  build:\n", 1)[0]
    steps = job.split("    steps:\n", 1)[1]
    body = steps.split("      - id: g\n", 1)[1].split("        run: |\n", 1)[1]
    lines = []
    for ln in body.split("\n"):
        if ln.strip() and not ln.startswith(" " * 10):
            break
        lines.append(ln[10:] if ln.startswith(" " * 10) else "")
    return steps, "\n".join(lines).strip("\n") + "\n"


def _run_gate(tmp, fetch_fails=0, build_json=None, event="schedule"):
    """Run the workflow's own gate script under bash with git and sleep stubbed: the first `fetch_fails` fetches fail;
    `git show` prints build_json, or fails when it is None. Returns (exit code, run= lines, fetch count, log)."""
    import subprocess as _sp
    script = _gate_step_text()[1]
    tmp.mkdir(parents=True, exist_ok=True)
    out, cnt, bj = tmp / "out", tmp / "fetches", tmp / "build.json"
    for f in (out, cnt, bj):
        if f.exists():
            f.unlink()
    if build_json is not None:
        bj.write_text(build_json, encoding="utf-8")
    stub = ('git() { case "$1" in\n'
            '  fetch) n=$(( $(cat "$STUB/fetches" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$STUB/fetches";'
            ' [ "$n" -gt "$FAILS" ] ;;\n'
            '  show) [ -f "$STUB/build.json" ] && cat "$STUB/build.json" ;;\n'
            '  *) return 1 ;; esac; }\n'
            'sleep() { :; }\n')
    env = dict(os.environ, GITHUB_OUTPUT=str(out).replace("\\", "/"), STUB=str(tmp).replace("\\", "/"),
               FAILS=str(fetch_fails), EVENT=event)
    # as GitHub runs a bash step: -e -o pipefail
    r = _sp.run([_gate_bash(), "--noprofile", "--norc", "-eo", "pipefail", "-c", stub + script], env=env,
                capture_output=True, text=True, timeout=60)
    lines = [l for l in (out.read_text(encoding="utf-8").splitlines() if out.exists() else []) if l.startswith("run=")]
    n = int(cnt.read_text().strip()) if cnt.exists() else 0
    return r.returncode, lines, n, r.stdout + r.stderr


def test_schedule_gate_fails_open_on_network_errors_and_skips_only_a_confirmed_build(tmp_path=None):
    import tempfile, datetime as _dt
    if _gate_bash() is None:
        import pytest
        pytest.skip("bash not available")
    tmp = Path(tmp_path or tempfile.mkdtemp())
    today = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")
    old = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=1)).strftime("%Y-%m-%d")
    bj = lambda d: '{\n  "generated_at": "%sT07:20:11Z",\n  "n_items": 120\n}\n' % d
    # a fetch that keeps failing: 3 attempts, then build (never a failed job)
    rc, lines, n, log = _run_gate(tmp, fetch_fails=99, build_json=bj(today))
    assert (rc, lines, n) == (0, ["run=true"], 3), log
    assert "could not fetch main after 3 attempts" in log and "fail open" in log
    # a fetch that recovers on the third attempt reads build.json as usual
    rc, lines, n, log = _run_gate(tmp, fetch_fails=2, build_json=bj(today))
    assert (rc, lines, n) == (0, ["run=false"], 3), log
    # today's build confirmed on main: skip
    rc, lines, n, log = _run_gate(tmp, build_json=bj(today))
    assert (rc, lines, n) == (0, ["run=false"], 1), log
    # an older build, a missing build.json, or one without a date: build
    for case in (bj(old), None, '{"n_items": 3}', "not json"):
        rc, lines, n, log = _run_gate(tmp, build_json=case)
        assert (rc, lines) == (0, ["run=true"]), (case, log)
    assert "could not read docs/build.json" in _run_gate(tmp, build_json=None)[3]
    # not a scheduled run: always build, no fetch
    rc, lines, n, log = _run_gate(tmp, build_json=bj(today), event="workflow_dispatch")
    assert (rc, lines, n) == (0, ["run=true"], 0), log
    # checkout cannot fail the gate job either
    steps, script = _gate_step_text()
    assert "${{" not in script                                  # the event arrives through env, testable as is
    assert "      - uses: actions/checkout@v5\n        continue-on-error: true\n      - id: g\n" in steps


# --- 2.81: event and webinar listings are excluded in every domain (2026-12-20) ---------------------------------------
def test_281_event_and_webinar_listings_are_excluded_in_every_domain():
    listings = (
        "Nordic and Poland LNG Virtual Event: Leveraging AI for regulatory assessment of medical devices",
        "India LNG Virtual Event: Digital Transformation & AI in Pharmaceutical and Medical Device Regulation",
        "RAPS Workshop: Software as a Medical Device", "Webinar: AI in health technology assessment",
        "Register now: AI for market access", "Registration is open for the AI in Medicine course day",
        "Join us to discuss AI and reimbursement", "Save the date: digital health week",
        "Global WHO Conference: Shaping AI in Health", "Global Digital Health Forum 2026",
        "Society announces 2027 AI in healthcare summit", "Hospital group to host AI conference in May")
    for t in listings:
        assert build.is_event_listing({"title": t, "source": "x", "url": "https://example.org/a"}), t
        for layer in ("research", "clinical", "regulation", "heor", "access", "industry"):
            got = build.classify_for_eval({"title": t, "source": "x", "url": "https://example.org/a", "declared_layer": layer})
            assert got["stage"] == "(excluded)", (t, layer, got["stage"])
    # reports of what was said, decided or shown at an event, and stories that only mention one, are not listings
    for t in ("At IHI Forum, AI's promise takes center stage alongside the human side of healthcare",
              "Times Network India Health Summit 2026 Key Takeaways: AI, Fertility, AYUSH, Cancer Care & More",
              "FDA robotic medical device workshop focuses on safety and promise of autonomous, teleoperative capabilities",
              "Medical device leaders share AI hot takes at The MedTech Conference",
              "STAT+: CMS plans launch event for ACCESS, the Medicare chronic care pilot",
              "Lunit's Summit deal lifts Korean medical AI stocks", "Deep Time-to-Event Models for Intrapartum Fetal Monitoring.",
              "Progress on AI in health should be determined by strength of governance, WHO forum urges",
              "HIMSS conference: five takeaways on AI scribes", "AI detects cardiac events from wearables",
              "Digital health: Nearly 9 lakh Nagaland citizens register under Ayushman Bharat ecosystem"):
        assert not build.is_event_listing({"title": t, "source": "x", "url": "https://example.org/a"}), t
    # a study or a trial about a webinar is a study
    t = "Webinar: effect of an AI education webinar on clinicians, a randomised trial"
    assert not build.is_event_listing({"title": t, "source": "PubMed", "url": "https://pubmed.ncbi.nlm.nih.gov/43100001/"})
    assert not build.is_event_listing({"title": t, "source": "ClinicalTrials.gov", "url": "https://clinicaltrials.gov/study/NCT01234567"})


# --- 2.81: the relevance gate in Clinical evidence and HEOR & HTA, read on the full text the build holds --------------
_AB = "We followed 400 adults for one year and report uptake, adherence and quality of life in routine care. " * 4


def _gate_item(title, layer, text="", url="https://pubmed.ncbi.nlm.nih.gov/43100001/", **kw):
    return dict({"title": title, "layer": layer, "source": "PubMed", "url": url, "summary": text[:380], "_text": text}, **kw)


def test_281_clinical_and_heor_items_need_an_ai_term_or_a_digital_health_pathway():
    r = build.adjacent_reason
    for layer in ("clinical", "heor"):
        assert r(_gate_item("Digital health literacy as a public health capability", layer, _AB)) == "health without AI"
        # 2.83: a named pathway is no longer a signal
        assert r(_gate_item("Uptake of a care programme", layer, _AB + "The app is listed as a DiGA.")) == "health without AI"
        for hit in ("A deep learning model was used.", "Two classifiers were trained.",
                    "We propose a semi-supervised approach.", "Automated sleep staging was run.", "A semi\u2011supervised method.",
                    "A binary classifier flagged events."):
            # the term sits after the display cut: the gate reads the whole abstract
            it = _gate_item("Uptake of a care programme", layer, _AB + hit)
            assert hit not in it["summary"] and r(it) == "", (layer, hit)
        assert r(_gate_item("Uptake of a care programme", layer, _AB, keywords=["Machine learning"])) == ""
        assert r(_gate_item("Uptake of a care programme", layer, _AB, mesh=["Artificial Intelligence"])) == ""
    for layer in ("regulation", "access"):
        assert r(_gate_item("Uptake of a care programme", layer, _AB)) == ""
    # a sponsor's name is not an AI signal
    assert r(dict(_gate_item("Walking programme", "clinical", _AB), sponsor="Artificial Intelligence Group",
                  summary="Artificial Intelligence Group \u00b7 Recruiting")) == "health without AI"


def test_283_the_methods_paper_exception_is_removed():
    # 2.81 kept these methods papers on valuing digital health technologies without an AI term; 2.83 does not
    keep = ("Evaluating information security in reimbursement decisions for digital health technologies in Germany and "
            "Switzerland - stretching the fourth hurdle too far?",
            "Assessing the Value of Digital Health Interventions: A Systematic Review of Evaluation Frameworks and "
            "Approaches, Key Dimensions and Criteria.",
            "Recommendations for the Economic Evaluation of Digital Health Technologies: A Modified Nominal Group Technique.")
    drop = ("Cost-utility analysis of adding a digital intervention to health behavior counseling to prevent childhood obesity.",
            "Experiential cost in virtual hospital care: a qualitative analysis of domains, facilitators and barriers in "
            "patient and carer reported experience measures.",
            "[Clinical practice guideline for digital smoking cessation technologies (2026 edition)].",
            "Enabling QALY Estimation in Mental Health Interventions: Mapping the Health of the Nation Outcome Scales onto the EQ-5D-5L.",
            "Cost-effectiveness analysis of a digital health app for asthma",
            "Nivolumab dose stewardship in routine oncology practice: a real-world health-economic simulation.")
    for t in keep:
        for layer in ("heor", "clinical", "industry"):
            assert build.adjacent_reason(_gate_item(t, layer, _AB)) == "health without AI", (layer, t)
    for t in drop:
        assert build.adjacent_reason(_gate_item(t, "heor", _AB)) == "health without AI", t


def test_281_an_item_without_its_abstract_is_not_judged_on_the_title():
    title = "BRIEF: brain-inspired network connection search enhances disease classification"
    npj = ("npj Digital Medicine, Published online: 19 December 2026; doi:10.1038/s41746-026-03521-5 " + title)
    saved = build.clean
    build.clean = lambda t, limit=320: " ".join((t or "").split())[:limit]          # the test stubs have no HTML parser
    try:
        assert build.feed_abstract(npj, title) == "" and len(build.feed_abstract(_AB, title)) > 380
        assert build.feed_abstract("A one-line standfirst about a trial.", title) == ""
    finally:
        build.clean = saved
    nature, reg = "https://www.nature.com/articles/s41746-026-03521-5", "https://clinicaltrials.gov/study/NCT01234567"
    for layer in ("clinical", "heor"):
        for url, src in ((nature, "npj Digital Medicine"), (reg, "ClinicalTrials.gov"),
                         ("https://www.medrxiv.org/content/10.1101/1v1", "medRxiv"), (None, "PubMed")):
            it = _gate_item(title, layer, "", source=src, **({"url": url} if url else {}))
            assert build.adjacent_reason(it) == "" and build.relevance_basis(it) == "title only \u2014 not gated", (layer, src)
            assert build.adjacent_reason(dict(it, _text=_AB)) == "health without AI", (layer, src)
    # a news item has no abstract to wait for: it is judged on its title and short summary
    news = _gate_item("Hospital opens a new wing", "clinical", "", url="https://example.org/a", source="Some News")
    assert build.adjacent_reason(news) == "health without AI" and build.relevance_basis(news) == "title and short summary"
    assert build.relevance_basis(_gate_item("x", "clinical", _AB)) == "title, full abstract and keywords"
    assert build.relevance_basis(_gate_item("x", "clinical", _AB, url=reg, source="ClinicalTrials.gov")) == "title and registry record"
    assert build.relevance_basis(_gate_item("x", "access", _AB)) == "not applied in this domain"


def test_281_the_registry_text_is_the_whole_record_without_the_sponsor():
    p = {"identificationModule": {"officialTitle": "OFFICIAL"}, "descriptionModule": {"briefSummary": "BRIEF", "detailedDescription": "DETAIL"},
         "conditionsModule": {"conditions": ["COND"], "keywords": ["KEY"]},
         "armsInterventionsModule": {"interventions": [{"type": "DEVICE", "name": "INAME", "description": "IDESC"}],
                                     "armGroups": [{"label": "ALABEL", "description": "ADESC"}]},
         "sponsorCollaboratorsModule": {"leadSponsor": {"name": "AI Sponsor"}}}
    t = build.ctgov_gate_text(p)
    for want in ("OFFICIAL", "BRIEF", "DETAIL", "COND", "KEY", "DEVICE", "INAME", "IDESC", "ALABEL", "ADESC"):
        assert want in t, want
    assert "Sponsor" not in t and build.ctgov_gate_text({"conditionsModule": {"conditions": ["COND"]}}) == ""


def test_281_uncut_text_is_internal_and_methods_says_which_text_each_rule_reads():
    it = _gate_item("Deep learning for stroke triage", "clinical", _AB + "UNCUTMARK", id="u1", date="2026-12-19", score=1)
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.write_export([it])
        files = [f.read_text(encoding="utf-8-sig") for f in (build.DOCS / "data").iterdir()]
    finally:
        build.DOCS = saved
    assert len(files) == 2 and not any("UNCUTMARK" in f or "_text" in f for f in files)
    assert all("title, full abstract and keywords" in f for f in files)
    page = _html_unescape(_render_page())
    assert build.RULE_TEXT_NOTE in page and 'id="text-read"' in page
    for want in ("Relevance: title, full abstract and keywords where available", "Other facets: title and metadata",
                 "is not judged on its title alone: it stays", "title only \u2014 not gated"):
        assert want in build.RULE_TEXT_NOTE, want
    assert build.SCOPE_NOTE in page and "Event and webinar listings are not published in any domain" in build.SCOPE_NOTE


def test_281_history_rows_carry_the_counting_rules_version():
    assert build.COUNTING_RULES[2] == ("2026-12-20", "2.82") and build.COUNTING_RULES_VERSION == build.COUNTING_RULES[-1][1]
    assert [d for d, _v in build.COUNTING_RULES] == sorted(d for d, _v in build.COUNTING_RULES)
    assert '"counting_rules": COUNTING_RULES_VERSION' in (_ROOT / "build.py").read_text(encoding="utf-8")


# --- 2026-12-20: front-page selection ---------------------------------------------------------------------------------
def test_featured_official_items_have_30_days_and_everything_else_keeps_its_windows():
    ids = lambda pool: {x["layer"]: (x["item"]["id"], x["days"]) for x in _slots(pool)}
    mk = lambda i, d, layer, st, **k: _feat_item(i, d, layer=layer, stype=st, url=f"https://x.example/{i}", **k)
    for layer, st in (("regulation", "Regulator"), ("access", "HTA / payer")):
        off = mk("off", 29, layer, st)
        fresh = _feat_item("sec", 0, layer=layer, materiality="formal_regulatory_decision")
        assert ids([off, fresh]) == {layer: ("off", 30)}, layer
        assert ids([mk("off", 30, layer, st)]) == {layer: ("off", 30)} and ids([mk("off", 31, layer, st)]) == {}
        assert ids([mk("off", 31, layer, st), fresh]) == {layer: ("sec", 2)}
        # a journal article is a primary source but not an official channel: 7 days at most
        art = mk("art", 8, layer, "Journal / evidence", materiality="proposed_decision")
        assert ids([art]) == {} and ids([dict(art, date=_feat_item("z", 6)["date"])]) == {layer: ("art", 7)}
    # within the window the highest-ranked official item leads, not the newest
    hi = mk("hi", 20, "access", "HTA / payer", title="Payer final coverage decision: reimbursement for an AI tool")
    lo = mk("lo", 12, "access", "HTA / payer", title="Payer newsletter on AI")
    assert build.rank_score(hi)[0] > build.rank_score(lo)[0] and ids([lo, hi])["access"][0] == "hi"
    # the clinical slot has no 30-day window, whatever the source
    assert ids([mk("c", 8, "clinical", "Regulator")]) == {}


def test_featured_clinical_slot_prefers_an_identified_design():
    base = dict(layer="clinical", stype="Journal / evidence", record_status="journal-indexed article")
    design = _feat_item("design", 1, study_design="retrospective", url="https://pubmed.ncbi.nlm.nih.gov/1/", **base)
    nodesign = _feat_item("nodesign", 0, study_design="not_stated", url="https://pubmed.ncbi.nlm.nih.gov/2/", tier="daily", **base)
    pre = _feat_item("pre", 0, layer="clinical", stype="Preprint / research", record_status="preprint", study_design="rct",
                     url="https://www.medrxiv.org/content/1", tier="daily")
    reg = _feat_item("reg", 0, layer="clinical", stype="Trial registry", record_status="trial registry record",
                     url="https://clinicaltrials.gov/study/NCT1", tier="daily")
    reg, pre, nodesign, design = (dict(x, _text="An AI tool.") for x in (reg, pre, nodesign, design))
    lead = lambda pool: _slots(pool)[0]["item"]["id"]
    assert build.rank_score(nodesign)[0] > build.rank_score(design)[0]             # only the preference picks it
    assert lead([reg, pre, nodesign, design]) == "design" and lead([reg, pre, nodesign]) == "nodesign"
    assert lead([reg, pre]) == "pre" and lead([reg]) == "reg"
    # the design is computed when the item does not carry it yet
    t = dict(nodesign, id="t", title="A randomised controlled trial of an AI triage tool", pubtype=["Randomized Controlled Trial"])
    t.pop("study_design")
    assert build.clinical_slot_pref(t) == 0 and build.clinical_slot_pref(nodesign) == 1
    # the preference works inside a window: an article with a design 5 days old does not displace today's
    assert lead([nodesign, dict(design, date=_feat_item("z", 5)["date"])]) == "nodesign"


def test_featured_rule_text_states_the_windows_the_preference_and_the_minimum():
    for want in ("from an official channel (a regulator, HTA body or payer) dated in the last 30 days",
                 "dated in the last 72 hours, else the last 7 days",
                 "with fewer than two slots filled the section is not shown",
                 "Clinical evidence prefers a journal-indexed article with an identified study design, then one whose design "
                 "is not stated, then a preprint, then a trial registration",
                 "An item the relevance check could read only by its title (no abstract or registry description available) "
                 "is not featured"):
        assert want in build.FEATURED_RULE_LINE, want
    _i, _o, pages, _j = _render_site(fresh=True)
    assert build.FEATURED_RULE_LINE in _html_unescape(pages["index.html"])
    assert build.FEATURED_RULE_LINE in _html_unescape(pages["methods.html"])
    assert "Briefing, Latest</b>: newest first by date, items dated in the last 7 days only" in pages["methods.html"]


def test_latest_is_newest_first_within_seven_days_and_rank_breaks_ties():
    import datetime as _dt
    today = _dt.date(2026, 12, 20)
    def it(i, days, src=None, **k):
        d = "" if days is None else (today - _dt.timedelta(days=days)).isoformat()
        return dict({"id": i, "title": f"AI item {i}", "summary": "", "source": src or f"S{i}", "url": f"https://x.example/{i}",
                     "layer": "industry", "date": d, "is_primary": True, "topics": []}, **k)
    top = it("top", 7, layer="access", title="Payer final coverage decision: reimbursement for an AI tool")
    pool = [it("old", 8), it("undated", None), it("future", -1), top, it("b", 1), it("a", 0),
            it("a2", 0, layer="access", title="Coverage decision for an AI tool"), it("dup", 3, is_primary=False)]
    got = [e["lead"]["id"] for e in build.latest_updates(pool, 8, today=today)]
    assert got == ["a2", "a", "b", "top"]                       # date first, whatever the score; rank within the day
    assert [e["lead"]["id"] for e in build.latest_updates(pool, 2, today=today)] == ["a2", "a"]
    assert "a2" not in [e["lead"]["id"] for e in build.latest_updates(pool, 8, skip={build.doc_key(pool[6])}, today=today)]
    same = [it(f"s{k}", 0, src="One source") for k in range(5)] + [it("other", 6)]
    assert [e["lead"]["source"] for e in build.latest_updates(same, 8, today=today)].count("One source") == 2
    many = [it(f"m{k}", k % 7) for k in range(20)]
    dates = [e["lead"]["date"] for e in build.latest_updates(many, build.BRIEFING_LATEST_N, today=today)]
    assert len(dates) == 8 and dates == sorted(dates, reverse=True)
    # Evidence keeps the importance order
    assert build.select_top_updates(pool, today=today)[0]["lead"]["id"] in ("top", "a2")


def _hist_row(day, n=10, v=None, tax=None, **k):
    r = {"date": day, "layers": {l: n for l in build.LAYERS}, "total": n * 6, "events_total": n * 6,
         "terms": {"llm": n}}
    if v:
        r["counting_rules"] = v
    if tax:
        r["taxonomy_version"] = tax
    return dict(r, **k)


def test_trend_comparisons_restart_after_a_change_of_counting_rules():
    import datetime as _dt
    old = [_hist_row(f"2026-12-{d:02d}", 4) for d in range(5, 19)]
    r280 = _hist_row("2026-12-19", 4, tax="2.80")
    new = lambda k: [_hist_row(f"2026-12-{20 + j}", 10, v="2.81") for j in range(k)]
    assert [build.counting_rules_of(r) for r in (old[0], r280, new(1)[0])] == ["", "2.80", "2.81"]
    items, o = _pipeline()
    def page(hist):
        h, an = build.overview_html(items, None, dict(o), hist, "", cov_summary=_SITE_COV, health=_SITE_HEALTH,
                                     built_at=_dt.datetime.fromisoformat(hist[-1]["date"] + "T07:13:00+00:00"))
        return h, _html_unescape(an)
    note = "Comparison restarts after the methods change of 20 Dec 2026"
    for k in (1, 4, 7):                                        # this build plus k-1 earlier ones under its rules
        hist = old + [r280] + new(k)
        assert build.comparison_note(hist).startswith(note) and f"({k - 1} of 7 comparable" in build.comparison_note(hist)
        h, an = page(hist)
        assert note in an and "highest in" not in an and 'class="pd' not in an and "typical" not in h, k
        assert "\u25b2\u25bc" not in an, k
        assert note in _html_unescape(build.trends_html(items, hist))
    hist = old + [r280] + new(8)                                # 7 comparable earlier builds: comparisons are back
    assert build.comparison_note(hist) == "" and len(build.comparable_history(hist)[0]) == 8
    _h, an = page(hist)
    assert note not in an and "\u25b2\u25bc" in an and 'class="pd' in an
    # the baseline holds comparable builds only: the older, lower counts are never read
    hist[-1] = dict(hist[-1], terms={"llm": 30})
    ranked, _low = build.trend_movers(hist)
    assert ranked[0][1:] == ("llm", 30, 10.0)
    # a history without any change of rules is compared as before
    assert build.comparison_note(old) == "" and len(build.comparable_history(old)[0]) == len(old)
    assert build.comparison_note([]) == "" and build.comparison_note(new(1)) == ""
    # the 30-build chart names the changes inside its window
    _h, an = page(old + [r280] + new(1))
    assert "Counting rules changed within this window (19 Dec 2026 and 20 Dec 2026)" in an


_FDA_PAGE = ('<h2>List</h2><a href="/media/1/download?attachment"><span>Download a CSV File</span></a>'
             '<div>Content current as of:</div> <time>12/09/2026</time>')
_FDA_CSV = ("Date of Final Decision,Submission Number,Device,Company,Panel (Lead),Primary Product Code\r\n"
            '09/22/2026,K262390,BoneXpert,Visiana,Radiology,QIH\r\n'
            '09/30/2026,DEN260001,"Example, Viewer",Example Co,Radiology,QIH\r\n'
            "09/21/2026,P260002,Tool P,Example Co,Pathology,QIH\r\n"
            "09/19/2026,K260003,Too Old,Example Co,Pathology,QIH\r\n")


def _fda_get(url, **k):
    class R:
        def __init__(s, t): s.content = t.encode("utf-8")
        def raise_for_status(s): pass
    return R(_FDA_PAGE if url == build.FDA_AI_LIST_PAGE else _FDA_CSV)


def test_fda_panel_reads_the_fda_list_not_a_device_name_search():
    """The device names on the list rarely contain an AI term, so a name search cannot reproduce it."""
    asked = []
    rows, updated, err = build.fetch_fda_list(lambda u, **k: (asked.append(u), _fda_get(u))[1])
    assert asked == [build.FDA_AI_LIST_PAGE, "https://www.fda.gov/media/1/download?attachment"] and err == ""
    assert updated == "2026-12-09" and len(rows) == 4
    assert rows[1]["device"] == "Example, Viewer" and (rows[1]["company"], rows[1]["pathway"]) == ("Example Co", "De Novo")
    h = _html_unescape(build.fda_list_html(build.fda_list_panel(rows, updated, err, {}))).replace("\xa0", " ")
    for x in ("BoneXpert</a> · Visiana · 510(k) · K262390 · 22 Sep 2026", "Example, Viewer</a> · Example Co · De Novo · DEN260001",
              "pmn.cfm?ID=K262390", "denovo.cfm?id=DEN260001", "pma.cfm?id=P260002"):
        assert x in _re50.sub(r"</?span[^>]*>", "", h), x
    # a page without a CSV link, an empty file or an error: the panel says the list could not be read, no Briefing line
    class R:
        def __init__(s, t): s.content = t.encode("utf-8")
        def raise_for_status(s): pass
    for bad in (lambda u, **k: R("<p>no link</p>"), lambda u, **k: R(_FDA_PAGE if u == build.FDA_AI_LIST_PAGE else "x\r\n")):
        r, u, e = build.fetch_fda_list(bad)
        cache = {}
        p = build.fda_list_panel(r, u, e, cache)
        assert r == [] and e and "could not be read in this build" in build.fda_list_html(p) and cache == {}
        assert build.fda_update_line_html(p, _dt50.date(2026, 12, 20)) == ""
    def boom(u, **k): raise OSError("x")
    assert build.fetch_fda_list(boom) == ([], "", "OSError")


def test_featured_never_takes_an_item_the_relevance_gate_read_only_by_its_title():
    """16 December 2026 case: a wound-care VR study whose feed carries no abstract led the Clinical evidence slot; the
    next article the gate could read takes it."""
    import datetime as _dt
    day = _dt.date(2026, 12, 16)
    mk = lambda i, title, url, source, **k: dict(
        {"id": i, "title": title, "url": url, "source": source, "layer": "clinical", "summary": "", "date": "2026-12-15",
         "tier": "weekly", "is_primary": True, "stype": "Journal / evidence", "record_status": "journal-indexed article",
         "topics": []}, **k)
    vr = mk("vr", "Patient intention to use and experiences with VR distraction in wound care: an observational study",
            "https://www.nature.com/articles/s41746-026-03554-w", "npj Digital Medicine", study_design="real_world")
    liver = mk("liver", "Deep Learning-Assisted Ultrasonography for Grading Liver Steatosis and Fibrosis in Chronic Liver "
               "Disease: A Systematic Review", "https://pubmed.ncbi.nlm.nih.gov/43193223/", "PubMed",
               study_design="systematic_review", _text="We reviewed deep learning models for ultrasonography.")
    slot = lambda pool: [x["item"]["id"] for x in build.featured_slots({"featured_pool": pool}, day) if x["layer"] == "clinical"]
    assert build.relevance_basis(vr) == build.BASIS_TITLE_ONLY and build.adjacent_reason(vr) == ""     # it stays in the feed
    assert slot([vr, liver]) == ["liver"] and slot([liver, vr]) == ["liver"]
    assert slot([vr]) == []                                                       # nothing else qualifies: omitted
    assert slot([dict(vr, _text="Patients used virtual reality.")]) == []         # 2026-12-21: no AI term in the title
    assert slot([dict(vr, _text="Patients used virtual reality.", title="AI-guided VR distraction in wound care")]) == ["vr"]
    assert slot([dict(liver, relevance_basis=build.BASIS_TITLE_ONLY)]) == []      # the recorded basis is read too
    # the fallback order is unchanged: an older readable article before any secondary report
    old = dict(liver, id="old", date="2026-12-10")
    news = mk("news", "AI tool helps clinicians", "https://outlet.example/a", "Outlet", stype="Industry press", record_status="other")
    assert slot([vr, old, news]) == ["old"] and slot([vr, news]) == ["news"]
    # Regulatory and Market access are not gated, so an official item there is unaffected
    mhra = _slot_item("m1", "MHRA seeks views on software and AI medical devices improvements", "Regulator", "proposed_decision", 6,
                      "https://www.gov.uk/government/consultations/b")
    assert [x["item"]["id"] for x in build.featured_slots({"featured_pool": [mhra]}, day)] == ["m1"]

# 2026-12-20: caveats once, item type, secondary tag, one timestamp, rounded shares in prose ---------------------------

def test_share_text_rounds_in_prose_and_always_gives_the_exact_figure():
    for (n, d), want in {
        (50, 79): "about 65% (50 of 79)", (26, 79): "about a third (26 of 79)", (36, 79): "about 45% (36 of 79)",
        (4, 5): "4 of 5", (0, 79): "none", (79, 79): "all",
        # the edges: 47% and 53% are within 3 points of a half, 46% and 54% are not
        (47, 100): "about half (47 of 100)", (53, 100): "about half (53 of 100)",
        (46, 100): "about 45% (46 of 100)", (54, 100): "about 55% (54 of 100)",
        (2, 3): "2 of 3", (0, 5): "0 of 5", (9, 9): "9 of 9", (10, 10): "all",
        # a count under 5 stays exact
        (1, 19): "1 of 19", (3, 19): "3 of 19", (4, 79): "4 of 79", (5, 19): "about a quarter (5 of 19)",
        (5, 79): "about 5% (5 of 79)", (10, 19): "about half (10 of 19)", (5, 10): "about half (5 of 10)",
        (10, 20): "about half (10 of 20)",
        (67, 100): "about two-thirds (67 of 100)", (28, 100): "about a quarter (28 of 100)",
        (72, 100): "about three-quarters (72 of 100)",
        # never "none"/"all" (or 0% / 100%) unless exactly true
        (5, 300): "under 5% (5 of 300)", (99, 100): "over 95% (99 of 100)", (3, 100): "3 of 100",
    }.items():
        assert build.share_text(n, d) == want, (n, d, build.share_text(n, d))
    for d in range(1, 130):
        for n in range(d + 1):
            t = build.share_text(n, d)
            assert (t == "none") == (n == 0 and d >= 10) and (t == "all") == (n == d and d >= 10)
            assert t in ("none", "all") or f"{n} of {d}" in t


def _main_of(page):
    return page.split('<main id="main"', 1)[1].split("</main>", 1)[0]


def test_each_caveat_appears_on_every_page_that_needs_it_and_is_not_repeated():
    import re as _re
    items, o, pages = _site_with_history()
    txt = {fn: _html_unescape(_main_of(pg)) for fn, pg in pages.items()}
    # each page that shows counts explains them once: grouping, items, detected
    for fn in ("index.html", "analysis.html", "evidence.html"):
        assert txt[fn].count("<li>" + build.DEVELOPMENTS_DEF) == 1, fn
        assert txt[fn].count(build.COUNTS_DETECTED) == 1, fn
        assert pages[fn].count('id="how-counts"') == 1, fn
    # body attribution, body sums, design, record status, geography and zero: once each on Analysis
    an = txt["analysis.html"]
    for once in (build.BODY_PANEL_NOTE, build.BODY_COUNTS_NOT_EXCLUSIVE, build.RECORD_STATUS_NOTE,
                 build.HEOR_PLACEMENT_NOTE, build.ANALYSIS_SCOPE_NOTE):
        assert an.count(_html_unescape(once)) == 1, once
    assert an.count("not the level of AI development or adoption") >= 1
    assert "Events: reports of the same development" not in an
    if build.DESIGN_NOT_STATED in an:
        assert an.count(build.DESIGN_NOT_STATED_DEF) == 1
        assert build.DESIGN_NOT_STATED_DEF in txt["methods.html"]
    # a marked zero always has its one footnote, under the same table; no footnote without a marked zero
    tabs = _re.findall(r'<div class="dtabw"><table.*?</table></div>(.*?)(?=<div class="dtabw">|</figure>)',
                       _main_of(pages["analysis.html"]), _re.S)
    blocks = _re.findall(r'<div class="dtabw"><table.*?(?=<div class="dtabw">|</figure>|</section>)',
                         _main_of(pages["analysis.html"]), _re.S)
    assert tabs and any(build.ZERO_MARK in b for b in blocks)
    for b in blocks:
        assert b.count(build.ZERO_FOOTNOTE) == (1 if build.ZERO_MARK in b else 0), b[:120]
    assert build.zero_footnote_html("<td>3</td><td>10</td>") == ""
    assert build.zero_footnote_html(f"<td>{build.ZERO_MARK}</td>").count(build.ZERO_FOOTNOTE) == 1
    # the Briefing's single zeros say it beside the figure
    for k, _l, v, _s in build.key_figures(items, o):
        if not v and k in build.KEY_FIGURE_NAME:
            assert f'data-kf="{k}" data-v="0"' in pages["index.html"]
            assert _main_of(pages["index.html"]).count(build.NONE_IDENTIFIED) >= 1
    assert "not none made" not in _main_of(pages["index.html"])                  # the A6 and A9 footnotes only
    # the footer disclaimer is unchanged, on every page
    for fn, pg in pages.items():
        assert build.CAVEAT_LINE in _html_unescape(pg.split('<footer class="pagefoot">', 1)[1]), fn


def test_how_counts_work_links_reach_the_explanation_on_the_same_page():
    import re as _re
    _i, _o, pages = _site_with_history()
    for fn, pg in pages.items():
        n = pg.count(build.COUNTS_LINK)
        assert (n > 0) == (fn == "analysis.html"), fn
        if n:
            assert '<details class="howto" id="how-counts">' in pg and "closest('a.cntlink')" in pg
    an = _html_unescape(pages["analysis.html"])
    for fig in ("Regulators", "HTA bodies", "Payers, health systems and pathways", "Developments by domain"):
        assert "How counts work" in an.split(f"</span> {fig}</figcaption>", 1)[1].split("</figure>", 1)[0], fig


def test_item_type_replaces_materiality_in_the_interface_and_the_export_column_stays():
    import re as _re
    _i, _o, pages, _j = _render_site()
    ev = pages["evidence.html"]
    labels = [x.strip() for x in _re.findall(r'<label class="sortl">([^<]+)<select', ev)]
    assert len(labels) == len(set(labels))                                       # no two filters share a name
    assert "Item type" in labels and "Source type" in labels and "HEOR &amp; HTA subtype" in labels
    assert '<option value="all">All item types</option>' in ev and "matl:'Item type'" in ev
    for fn, pg in pages.items():
        vis = _css_free_text(_re.sub(r"<script.*?</script>", "", pg, flags=_re.S))
        left = _re.sub(r"\(export column materiality\)|Decision identification \(materiality\)|materiality verdict", "", vis)
        assert "materiality" not in left.lower(), (fn, left[max(0, left.lower().find("materiality") - 60):][:140])


def test_every_secondary_item_carries_the_secondary_report_tag_and_no_primary_item_does():
    items, o, pages, _j = _render_site(fresh=True)
    assert not any("see the primary source where linked" in pg for pg in pages.values())
    ev = pages["evidence.html"]
    shipped, _ = json.JSONDecoder().raw_decode(ev[ev.index("const ITEMS=") + 12:])
    by = {i["id"]: i for i in items}
    assert {bool(i.get("sec")) for i in shipped} == {True, False}
    for i in shipped:
        assert bool(i.get("sec")) == build.is_secondary(by[i["id"]]), i["title"]
        assert not (i.get("sec") and build.is_primary_source(by[i["id"]])), i["title"]
    # one combined badge, the same words on every page and in RSS; the browser assembles it from the same constants
    assert 'const SECONDARY="Secondary report";' in ev and "esc(BADGE[b]+(i.sec?' · '+SECONDARY:''))" in ev
    assert not any("sectag" in pg or "secondary report<" in pg for pg in pages.values())
    for i in items:
        e = {"lead": i, "group": False, "title": i["title"], "publisher": "P", "date": "2026-12-16", "items": [i],
             "also": [], "url": i["url"]}
        want = int(build.is_secondary(i))
        for h in (build.latest_row_html(e), build.featured_card_html(e, "X")):           # the Briefing: one badge per item
            lab = _h_esc(build.BADGE_LABEL[build.badge_of(i)] + (" · Secondary report" if want else ""))
            assert h.count('class="bdg ') == 1 and f">{lab}</span>" in h
        xml = build._rss_xml("t", "d", [e])
        assert f"<description>{lab}" in xml and xml.count("Secondary report") == want
        assert ": " + build.BADGE_LABEL["news"] not in build._rss_xml("t", "d", [e])


def test_one_build_timestamp_per_page_and_the_status_line_has_no_time():
    import re as _re
    _i, _o, pages, joined = _render_site()
    for fn, pg in pages.items():
        vis = _css_free_text(_re.sub(r"<script.*?</script>", "", pg, flags=_re.S))
        n = len(_re.findall(r"\d{4} \d{2}:\d{2} UTC", vis))             # a build time (the daily schedule is not one)
        assert n == (3 if fn == "methods.html" else 1), (fn, n)          # Methods -> Validation (Build health) unchanged
        assert _re.search(r"Updated \d{2} \w{3} \d{4} \d{2}:\d{2} UTC", vis), fn
        assert "over a day old" not in vis, fn                             # only the script adds it
        assert "Last update: partial (1 source failed)" in vis, fn
    ok, two = dict(_SITE_HEALTH, failed={}), {"failed": ["a", "b"], "expected": 9}
    assert build.last_update_status(two) == "Last update: partial (2 sources failed)"
    assert build.last_update_status(dict(ok, failed=[])) == "Last update: all sources retrieved"


def test_validator_checks_the_status_line_and_the_marked_zeros():
    items, o, _pages, joined = _render_site()
    run = lambda h: {i.code for i in validate_build.run_validation(
        items, o, _SITE_HEALTH, {"check_links": False}, build, rendered_html=h).issues}
    assert "R06_status_line" not in run(joined)
    line = "Last update: partial (1 source failed)"
    assert line in joined
    assert "R06_status_line" in run(joined.replace(line, "Last update: all sources retrieved"))
    assert "R06_status_line" in run(joined.replace(line, "Last update: partial (3 sources failed)"))


def test_secondary_report_is_told_from_a_publishers_own_document():
    mk = lambda st, mat, url: {"id": "x", "title": "T", "stype": st, "materiality": mat, "url": url, "layer": "heor",
                               "source": "X", "summary": ""}
    own, gn = "https://www.example.org/report", "https://news.google.com/rss/articles/abc"
    for it, want in ((mk("Regulator", "other", own), False), (mk("Journal / evidence", "new_evidence", own), False),
                     (mk("HTA / payer", "news_commentary", own), False),              # the body's own channel
                     (mk("Other", "new_evidence", own), False),                       # a society's own document
                     (mk("Other", "new_evidence", gn), True), (mk("Industry press", "new_evidence", own), True),
                     (mk("Other", "news_commentary", own), True), (mk("Other", "other", gn), True)):
        assert build.is_secondary(it) is want, (it["stype"], it["materiality"], it["url"])


def test_badge_stays_on_one_line_and_the_streams_use_the_short_zero():
    css = build.CSS
    rule = css.split(".bdg{", 1)[1].split("}", 1)[0]
    assert "white-space:nowrap" in rule and ".c-l .bdg" not in css
    assert "flex-wrap:wrap" in css.split(".art-k{", 1)[1].split("}", 1)[0]              # the row wraps between badges
    assert ".crow{display:grid;grid-template-columns:232px minmax(0,1fr)" in css        # wide enough for the longest
    assert "ellipsis" not in css.split(".tpc-l{", 1)[1].split("}", 1)[0]                 # a long stream name wraps
    items, o, pages, _j = _render_site()
    lib = build.topic_library_html(items)
    assert ': <span class="tpc-n">none identified</span>' in lib and build.NONE_IDENTIFIED not in lib
    assert build.NONE_IDENTIFIED in pages["index.html"]                                 # the key figures keep the full wording
    assert build.ZERO_FOOTNOTE in pages["analysis.html"]


# --- polite retry and honest headers (2026-12-20): a local mock server, waits recorded and not slept ------------------

class _MockSource:
    """A local HTTP server that answers each path from a script [(status, headers), ...]; the last answer repeats. It
    keeps every request's headers. status "hang": no answer (the client times out)."""
    def __init__(self, script):
        import http.server, threading
        self.seen, self._n, outer = [], {}, self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
                k = outer._n[self.path] = outer._n.get(self.path, 0) + 1
                answers = script[self.path]
                status, hdrs = answers[min(k, len(answers)) - 1]
                if status == "hang":
                    outer._gate.wait(5)
                    return
                body = b"<rss/>"
                self.send_response(status)
                for a, b in hdrs.items():
                    self.send_header(a, b)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        self._gate = threading.Event()
        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self._srv.daemon_threads = True
        self.base = f"http://127.0.0.1:{self._srv.server_port}"
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()

    def hits(self, path):
        return sum(1 for p, _h in self.seen if p == path)

    def close(self):
        self._gate.set()
        self._srv.shutdown()
        self._srv.server_close()


class _HTTPErr(Exception):
    def __init__(self, response):
        super().__init__(f"HTTP {response.status_code}")
        self.response = response


def _http_requests():
    """A stand-in for the requests module (stubbed here): get() over plain HTTP, the same response and error shapes."""
    import http.client
    from urllib.parse import urlparse

    class R:
        def __init__(self, status, headers, content):
            self.status_code, self.headers, self.content, self.text = status, headers, content, content.decode()

        def raise_for_status(self):
            if self.status_code >= 400:
                raise _HTTPErr(self)

    def get(url, headers=None, timeout=None, **kw):
        u = urlparse(url)
        c = http.client.HTTPConnection(u.hostname, u.port, timeout=timeout)
        try:
            c.request("GET", u.path, headers=headers or {})
            r = c.getresponse()
            return R(r.status, r.headers, r.read())
        finally:
            c.close()
    return types.SimpleNamespace(get=get, HTTPError=_HTTPErr)


def _with_mock(script, fn):
    """Run fn(server, waits) with the fetcher pointed at real local HTTP; waits: the seconds it would have slept."""
    srv, waits = _MockSource(script), []
    saved = build.requests, build.time, build._MIN_GAP
    real = build.time
    build.requests, build._MIN_GAP = _http_requests(), 0
    build.time = types.SimpleNamespace(time=real.time, monotonic=real.monotonic, sleep=waits.append)
    build.reset_fetch_log()
    try:
        return fn(srv, waits)
    finally:
        build.requests, build.time, build._MIN_GAP = saved
        build.reset_fetch_log()
        srv.close()


def _fails(url, **kw):
    try:
        build.get(url, **kw)
    except Exception as e:
        return getattr(getattr(e, "response", None), "status_code", None) or type(e).__name__
    raise AssertionError("expected a failure")


def test_a_refused_source_is_asked_again_and_counts_as_updated():
    def run(srv, waits):
        src = {"name": "Example feed", "url": srv.base + "/feed", "tier": "weekly", "layer": "heor"}
        saved = getattr(build.feedparser, "parse", None), build.clean
        build.feedparser.parse = lambda content: types.SimpleNamespace(
            entries=[{"link": "https://example.org/a", "title": "An AI study"}] if content == b"<rss/>" else [])
        build.clean = lambda t, limit=320: (t or "")[:limit]
        art, build._article_date = build._article_date, lambda u: "2026-12-19"
        try:
            items, dead = build.fetch_rss([src], build.datetime.now(build.timezone.utc), 10)
        finally:
            build._article_date, build.clean = art, saved[1]
            if saved[0] is None:
                del build.feedparser.parse
            else:
                build.feedparser.parse = saved[0]
        assert len(items) == 1 and dead == [] and waits == [30] and srv.hits("/feed") == 2
        assert build.FETCH_LOG == {"Example feed": {"attempts": 2, "status": "ok", "recovered": True}}
        health = build.diagnostics(items, {"settings": {"lookback_days": 10}, "rss": [src]}, dead)
        assert health["failed"] == [] and health["source_status"]["totals"]["updated"] == 1
    _with_mock({"/feed": [(415, {}), (200, {})]}, run)


def test_three_refusals_fail_after_two_waits_for_every_retried_status():
    for code in (403, 415, 429, 502, 503, 504):
        def run(srv, waits):
            assert _fails(srv.base + "/x", source="S") == code
            assert waits == [30, 60] and srv.hits("/x") == 3, (code, waits)
            assert build.FETCH_LOG["S"] == {"attempts": 3, "status": f"HTTP {code}", "recovered": False}
        _with_mock({"/x": [(code, {})]}, run)


def test_retry_after_is_honoured_and_capped():
    def run(srv, waits):
        build.get(srv.base + "/a", source="A")
        build.get(srv.base + "/b", source="B")
        assert waits == [7, 120]
        assert build.FETCH_LOG["A"]["recovered"] and build.FETCH_LOG["B"]["recovered"]
    _with_mock({"/a": [(429, {"Retry-After": "7"}), (200, {})], "/b": [(429, {"Retry-After": "3600"}), (200, {})]}, run)
    now = build.datetime(2026, 12, 20, 12, 0, 0, tzinfo=build.timezone.utc)
    for v, want in (("45", 45), ("0", 0), ("", None), (None, None), ("soon", None), ("-5", None),
                    ("Sun, 20 Dec 2026 12:00:50 GMT", 50), ("Sun, 20 Dec 2026 13:00:00 GMT", 120),
                    ("Sun, 20 Dec 2026 11:00:00 GMT", 0)):
        assert build.retry_after_seconds(v, now) == want, v


def test_answers_are_not_retried_and_a_timeout_is():
    def run(srv, waits):
        for p, code in (("/404", 404), ("/410", 410), ("/401", 401), ("/406", 406)):
            assert _fails(srv.base + p, source=p) == code and srv.hits(p) == 1, p
            assert build.FETCH_LOG[p] == {"attempts": 1, "status": f"HTTP {code}", "recovered": False}
        assert waits == []
        assert build.fetch(srv.base + "/404", ok_status=(404,)).status_code == 404       # an answer, where it means "none"
        assert "imeout" in _fails(srv.base + "/slow", timeout=0.2, source="slow")
        assert waits == [30, 60] and srv.hits("/slow") == 3 and "imeout" in build.FETCH_LOG["slow"]["status"]
        del waits[:]
        assert _fails(srv.base + "/500", source="e") == 500 and waits == [2] and srv.hits("/500") == 2
        del waits[:]
        assert _fails(srv.base + "/403", retry=False) == 403 and waits == [] and srv.hits("/403") == 1
    _with_mock({"/404": [(404, {})], "/410": [(410, {})], "/401": [(401, {})], "/406": [(406, {})], "/500": [(500, {})],
                "/403": [(403, {})], "/slow": [("hang", {})]}, run)


def test_a_dropped_connection_is_asked_again_once():
    class ConnectionError(Exception):
        pass
    calls, waits, saved = [], [], (build.requests, build.time)

    def get(url, **kw):
        calls.append(url)
        raise ConnectionError("reset")
    build.requests = types.SimpleNamespace(get=get)
    build.time = types.SimpleNamespace(time=saved[1].time, monotonic=saved[1].monotonic, sleep=waits.append)
    build.reset_fetch_log()
    try:
        assert _fails("http://127.0.0.1/x") == "ConnectionError" and len(calls) == 2 and 2 in waits and 30 not in waits
    finally:
        build.requests, build.time = saved
        build.reset_fetch_log()


def test_the_retry_budget_is_shared_and_then_sources_fail_at_the_first_refusal():
    def run(srv, waits):
        got = {}
        for n in range(8):
            _fails(srv.base + f"/{n}", source=str(n))
            got[n] = srv.hits(f"/{n}")
        assert build.RETRY_BUDGET == 360 and sum(waits) <= 360 and build._retry_spent[0] <= 361
        assert got[0] == got[1] == got[2] == 3 and got[6] == got[7] == 1, got
        assert build.FETCH_LOG["7"] == {"attempts": 1, "status": "HTTP 403", "recovered": False}
        assert build.get(srv.base + "/ok").status_code == 200                             # a healthy source still reads
        build.reset_fetch_log()
        assert build._retry_spent == [0.0] and build.FETCH_LOG == {}                      # a new build starts afresh
    _with_mock({**{f"/{n}": [(403, {})] for n in range(8)}, "/ok": [(200, {})]}, run)


def test_requests_carry_the_monitors_own_name_and_the_accept_header():
    import re as _re
    def run(srv, waits):
        build.get(srv.base + "/feed")
        build.get(srv.base + "/page", headers=build.PAGE_HEADERS)
        feed, page = srv.seen[0][1], srv.seen[1][1]
        assert feed["accept"] == ("application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.9, "
                                  "*/*;q=0.8")
        assert page["accept"].startswith("text/html")
        for h in (feed, page):
            assert h["user-agent"] == ("AI-in-Health-Evidence-Monitor/1.0 "
                                       "(+https://asarmah123.github.io/ai-health-evidence-monitor/)")
        _fails(srv.base + "/no")
        assert len({h["user-agent"] for _p, h in srv.seen}) == 1                          # the same name on every attempt
    _with_mock({"/feed": [(200, {})], "/page": [(200, {})], "/no": [(403, {})]}, run)
    # no browser identity anywhere, and every direct request names the monitor
    for fn in ("build.py", "link_check.py", "validate_build.py"):
        src = (_ROOT / fn).read_text(encoding="utf-8")
        for bad in ("Mozilla", "AppleWebKit", "Chrome/", "Safari/", "proxies="):
            assert bad not in src, (fn, bad)
    assert build.UA["User-Agent"] == build.PAGE_HEADERS["User-Agent"] == build.USER_AGENT
    import link_check
    assert link_check.UA.startswith("AI-in-Health-Evidence-Monitor")


def test_retrieval_is_recorded_per_source_without_names_in_public():
    items, o = _pipeline()
    saved, build.DOCS = build.DOCS, Path(tempfile.mkdtemp())
    build.reset_fetch_log()
    try:
        build._log_fetch("Secret source A", 1, "ok")
        build._log_fetch("Secret source B", 2, "ok")
        build._log_fetch("Secret source C", 3, "HTTP 403")
        build._log_fetch("Secret source D", 2, "ok")                    # one request recovered, the next failed
        build._log_fetch("Secret source D", 1, "HTTP 404")
        build._log_fetch("Secret source D", 1, "ok")                    # a later success does not hide the failure
        health = dict(_SITE_HEALTH, source_kinds={"Secret source B": ["News search", "x"]})
        build.write_manifest(items, health)
        txt = (build.DOCS / "build.json").read_text(encoding="utf-8")
        m = json.loads(txt)["retrieval"]
        assert "Secret" not in txt
        assert (m["sources"], m["retried"], m["recovered"], m["failed"]) == (4, 3, 1, 2), m
        assert {"type": "News search", "attempts": 2, "status": "ok", "recovered": True} in m["per_source"]
        assert {"type": "Other feed or page", "attempts": 3, "status": "HTTP 403", "recovered": False} in m["per_source"]
        assert len(m["per_source"]) == 4 and all(set(r) == {"type", "attempts", "status", "recovered"} for r in m["per_source"])
        # the private history row names the sources retried or failed, and only those
        g, p = build.private_get, build.private_put
        build.private_put = lambda *a, **k: True
        build.private_get = lambda name, token=None: ("[]", "sha") if name == "history.json" else ("", None)
        try:
            row, _h = build.log_history(items, [], token="x", health=health, o=o)
        finally:
            build.private_get, build.private_put = g, p
        assert set(row["health"]["retrieval"]) == {"Secret source B", "Secret source C", "Secret source D"}
        assert row["health"]["retrieval"]["Secret source D"] == {"attempts": 2, "status": "HTTP 404", "recovered": False}
    finally:
        build.DOCS = saved
        build.reset_fetch_log()
    _i, _o, pages, _j = _render_site()
    va = pages["methods.html"].split('id="validation"', 1)[1].split('id="limitations"', 1)[0]
    assert ("Sources that refuse a request are retried up to twice with a delay; the monitor identifies itself and does "
            "not disguise automated access.") in va


def test_private_extension_sources_are_recorded_too():
    grp = build.PRIVATE_SOURCE_GROUPS[0]
    ext = types.SimpleNamespace(SOURCE_GROUPS=(grp,), fetch=lambda cfg, ctx: ([], ["Example B: HTTP 503 [x]"], {}))
    build.reset_fetch_log()
    try:
        build.run_private_extensions(ext, {grp: [{"name": "Example A"}, {"name": "Example B"}]}, 10)
        assert build.FETCH_LOG == {"Example A": {"attempts": 1, "status": "ok", "recovered": False},
                                   "Example B": {"attempts": 1, "status": "HTTP 503", "recovered": False}}
    finally:
        build.reset_fetch_log()

# --- monthly reports (reports.py): switched off ------------------------------------------------------------------------
def _report(month="2026-11", version="1", **kw):
    """A made-up report version whose counts match its rows."""
    d = lambda n: f"{month}-{n:02d}"
    fr = "https://www.federalregister.gov/documents/2026/01/01/2026-00001/example#h-"
    import calendar as _c
    r = {"month": month, "version": version, "published": "2026-12-20", "published_at": "2026-12-20T07:31", "retrospective": True,
         "period": {"from": d(1), "to": d(_c.monthrange(int(month[:4]), int(month[5:]))[1])}, "replayed": "2026-12-20",
         "basis": "titles and recovered metadata", "taxonomy": "2.81",
         "counts": {"developments": 40, "items": 42, "sources": 9, "sources_configured": 20, "formal_decisions": 3,
                    "regulatory_items": 12, "consultations_guidance": 7, "fda_list": 2, "fda_overlap": 1},
         "metadata": {"full": 50, "summary": 30, "title": 20},
         "fda_list": {"url": "https://www.fda.gov/example", "updated": "2026-12-09", "latest": d(28), "rows": [
             {"number": f"K26000{n}", "device": f"Example device {n}", "company": "Example Co", "date": d(n),
              "url": f"https://www.accessdata.fda.gov/pmn.cfm?ID=K26000{n}"} for n in (1, 2)]},
         "payment": [{"instrument": "CY2027 example final rule", "body": "CMS", "date": d(6), "url": fr[:-3],
                      "provisions": [{"name": "Example AI", "url": fr + "1"}, {"name": "Sample AI", "url": fr + "2"}]}],
         "regulatory": [
             {"title": "Cleared: example device", "url": "https://www.accessdata.fda.gov/pmn.cfm?ID=K260001", "body": "FDA",
              "date": d(1), "kind": "decision", "official_page": True},
             {"title": "Draft guidance on examples", "url": "https://www.gov.uk/example", "body": "MHRA", "date": d(9),
              "kind": "consultation_guidance", "official_page": True}],
         "economic": [], "trials": [], "notes": [], "changes": []}
    r.update(kw)
    return r


def _study_rows(n, month, confirmed=True):
    return [{"title": f"Cost study {k}", "url": f"https://pubmed.ncbi.nlm.nih.gov/{k}/", "source": "Example Journal",
             "date": f"{month}-02", "confirmed": confirmed} for k in range(1, n + 1)]


def _reports_site(versions, upcoming=(), errata=None):
    """Write the versions as data files, render them as a switched-on build would, and return {path: text}."""
    import reports
    data, out = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
    if errata is not None:
        (data / "errata.json").write_text(json.dumps(errata), encoding="utf-8")
    for r in versions:
        (data / f"{reports.file_stem(r)}.json").write_text(json.dumps(r), encoding="utf-8")
        (data / f"{reports.file_stem(r)}.pdf").write_bytes(b"%PDF-1.4 example")
    (data / "panel.json").write_text(json.dumps({"upcoming": list(upcoming)}), encoding="utf-8")
    files = reports.write(build, reports.load(data), out, "2026-12-21T07:31")
    return {f: (out / f).read_text(encoding="utf-8-sig") for f in files if not f.endswith(".pdf")}, files, out


def test_reports_are_off_and_a_build_writes_and_links_nothing():
    import validate_build as vb
    saved = build.DOCS, build.REPORTS_ENABLED
    build.REPORTS_ENABLED = False
    try:
        written, static, pages, docs = _written_docs()
        build.DOCS = docs
        assert build.write_reports() == []
        assert "reports/" not in (docs / "sitemap.xml").read_text(encoding="utf-8")
    finally:
        build.DOCS, build.REPORTS_ENABLED = saved
    assert not (docs / "reports").exists() and not [f for f in written | static if f.startswith("docs/reports")]
    joined = "\n".join(pages.values())
    assert "reports/" not in joined and ">Reports<" not in joined and 'data-tab="reports"' not in joined
    assert vb.reports_switch_issues(False, docs, joined) == []
    # the validator reports a stray folder or link while the switch is off
    (docs / "reports").mkdir()
    assert len(vb.reports_switch_issues(False, docs, joined + '<a href="reports/index.html">')) == 2


def test_the_publish_list_follows_the_reports_switch():
    import validate_build as vb
    pats = vb.publish_patterns((_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8"))
    assert vb.is_published("docs/reports/index.html", pats) is build.REPORTS_ENABLED


def test_switched_on_the_tab_and_the_report_pages_exist():
    import validate_build as vb, reports
    data = Path(tempfile.mkdtemp())
    r = _report()
    (data / "2026-11-v1.json").write_text(json.dumps(r), encoding="utf-8")
    (data / "2026-11-v1.pdf").write_bytes(b"%PDF-1.4 example")
    saved = (build.DOCS, build.REPORTS_ENABLED, build.REPORTS_DATA)
    build.REPORTS_ENABLED, build.REPORTS_DATA = True, data
    try:
        _i, _o, pages, joined = _render_site()
        build.DOCS = Path(tempfile.mkdtemp())
        files = build.write_reports()
        assert {"reports/index.html", "reports/2026-11/index.html", "reports/how/index.html", "reports/2026-11/2026-11-v1.pdf",
                "reports/2026-11/2026-11-v1.csv", "reports/2026-11/2026-11-v1.json", "reports/feed.xml"} == set(files)
        assert vb.reports_switch_issues(True, build.DOCS, joined) == []
        for pg in pages.values():
            tabs = [l for _t, _f, l in build.site_tabs()]
            assert tabs == ["Briefing", "Analysis", "Evidence", "Reports", "Methods", "About"]
            assert pg.count('href="reports/index.html"') == 2                             # the tab and the footer
        # a published download is never rewritten
        old = build.DOCS / "reports/2026-11/2026-11-v1.csv"
        old.write_text("as published", encoding="utf-8")
        build.write_reports()
        assert old.read_text(encoding="utf-8") == "as published"
        # a page whose figures differ from its data is an error
        pg = build.DOCS / "reports/2026-11/index.html"
        pg.write_text(pg.read_text(encoding="utf-8").replace("<dd>3</dd>", "<dd>4</dd>"), encoding="utf-8")
        assert vb.reports_switch_issues(True, build.DOCS, joined) == ["2026-11: the page's figures differ from its data file"]
    finally:
        build.DOCS, build.REPORTS_ENABLED, build.REPORTS_DATA = saved
    assert [l for _t, _f, l in build.site_tabs(False)] == ["Briefing", "Analysis", "Evidence", "Methods", "About"]


def test_report_page_layout_and_wording():
    import re as _re
    pages, _f, out = _reports_site([_report(), _report("2026-10"),
                                    _report("2026-08", period={"from": "2026-08-01", "to": "2026-08-31"})],
                                   [{"month": "2026-12", "publishes": "2027-01-10"}])
    pg = pages["reports/2026-11/index.html"]
    side = pg.split('<nav class="rp-side"', 1)[1].split("</nav>", 1)[0]
    txt = _re.sub(r"\s+", " ", _re.sub(r"<[^>]+>", "|", side))
    assert [m for m in _re.findall(r"(\w+ 2026|Publishes 10 January 2027|Method change|Retrospective)", txt)] == [
        "December 2026", "Publishes 10 January 2027", "Method change", "November 2026", "Retrospective", "October 2026",
        "Retrospective", "August 2026", "Retrospective"]
    assert side.count("aria-current") == 1 and 'href="../2026-11/index.html" aria-current="page"' in side
    assert '<details class="rp-dd"><summary>November 2026</summary>' in pg                 # the phone dropdown: plain links
    assert "Updated <time" in pg and "21 Dec 2026 07:31 UTC" in pg and 'id="fresh"' not in pg      # 2.84: the site's format
    assert (
        "40 developments \u00b7 9 of 20 sources contributed \u00b7 replayed 20 December 2026 from titles and recovered metadata; "
        "not comparable with live reports") in pg
    assert "(1 also counted under formal decisions)" in pg and "Main regulatory items (2 of 12)" in pg
    assert "<dd>7 of 12</dd>" in pg                            # over every regulatory development, not only the listed ones
    how = pages["reports/how/index.html"]
    line = "replayed 20 December 2026 from titles and recovered metadata; not comparable with live reports"
    assert line in how and "9 of 20" in how
    import reports
    assert f"Retrospective report:</b> {line}." in reports.body([_report()], "how/", pdf=True)      # page 1 of the PDF
    assert "Codes and payment amounts are in each linked rule." in pg and "2 provisions: " in pg
    assert pg.count("<dt>") == 2 and "Economic evaluations" not in pg and "RCTs" not in pg  # nothing confirmed: no section, no figure
    assert not _re.search("[\u25b2\u25bc]|accuracy|<script", pg.replace(html_mod.escape(reports.NO_ACCURACY), ""))
    assert "version 1 (20 December 2026)" in pg
    css = __import__("reports").CSS
    assert "align-items:stretch" in css and "border-left-color:var(--accent)" in css
    # the tab opens on the latest report; every relative link on every page resolves
    assert '<h1 class="ptitle">November 2026</h1>' in pages["reports/index.html"]
    for name, t in pages.items():
        if not name.endswith(".html"):
            continue
        assert len(_re.findall(r"<h1[ >]", t)) == 1 and _text_layer_defects(
            _css_free_text(t, marks=True), _report_item_texts([_report()])) == [], name
        for h in _re.findall(r'href="(?!https?:|#)([^"#]+)', t):
            p = ((out / name).parent / h).resolve()
            if "reports" in p.relative_to(out.resolve()).parts:
                assert p.exists(), (name, h)


def test_reviewed_lists_show_confirmed_rows_only():
    econ = _study_rows(7, "2026-11") + [dict(_study_rows(1, "2026-11", False)[0], title="Unconfirmed study")]
    pages, _f, _o = _reports_site([_report(economic=econ, trials=_study_rows(2, "2026-11"))])
    for name, t in pages.items():
        assert "Unconfirmed" not in t and "confirmed\"" not in t, name
    pg = pages["reports/2026-11/index.html"]
    assert "Economic evaluations (7)" in pg and "Show 2 more" in pg and "Listed after review by the maintainer." in pg
    assert pg.count("<dt>") == 3 and "RCTs and prospective studies" not in pg               # trials start in December
    pages, _f, _o = _reports_site([_report("2026-12", trials=_study_rows(2, "2026-12"))])
    assert "RCTs and prospective studies (2)" in pages["reports/2026-12/index.html"]


def test_report_counts_links_and_versions_are_checked():
    import copy as _copy, reports
    assert reports.issues(_report()) == []

    def why(**kw):
        return " ".join(reports.issues(_report(**kw)))
    r = _report()
    for k, v in (("consultations_guidance", 0), ("consultations_guidance", 13), ("regulatory_items", 1), ("sources", 21)):
        assert reports.issues(_report(counts=dict(r["counts"], **{k: v}))), (k, v)
    for k in ("formal_decisions", "fda_list", "fda_overlap"):
        c = dict(r["counts"])
        c[k] += 1
        assert reports.issues(_report(counts=c)), k
    reg = _copy.deepcopy(r["regulatory"])
    reg[1]["official_page"] = False
    assert "official page not confirmed" in why(regulatory=reg)
    pay = _copy.deepcopy(r["payment"])
    pay[0]["provisions"][0].update(name="Example AI (G0123), $950", url="https://www.federalregister.gov/d/1")
    assert "passage link" in why(payment=pay) and "code or amount" in why(payment=pay)
    # versions: a reason is needed, only the listed reasons count, and additions close 120 days after month end
    assert str(reports.additions_close("2026-11")) == "2027-03-30" and str(reports.additions_close("2026-12")) == "2027-04-30"
    ch = lambda t: [{"type": t, "what": "Example"}]
    assert "must say what changed" in why(version="1.1")
    assert "not a reason" in why(version="1.1", changes=ch("new_article"))
    assert why(version="1.1", changes=ch("fda_list"), published="2027-03-30") == ""
    assert "additions closed" in why(version="1.2", changes=ch("formal_decision"), published="2027-03-31")
    assert why(version="1.2", changes=ch("correction"), published="2027-06-01") == ""
    assert "before day 10" in why(retrospective=False, published="2026-12-09")
    assert why(retrospective=False, published="2026-12-10") == ""


def test_a_live_month_is_not_announced_before_day_ten():
    try:
        _reports_site([_report()], [{"month": "2026-12", "publishes": "2027-01-01"}])
    except ValueError as e:
        assert "before day 10" in str(e)
    else:
        raise AssertionError("an early publication date was accepted")


def test_a_new_report_version_keeps_the_old_files():
    new = _report(version="1.1", published="2027-02-15", changes=[{"type": "fda_list", "what": "Two decisions added."}])
    pages, files, _o = _reports_site([_report(), new])
    assert {f"reports/2026-11/2026-11-v{v}.{x}" for v in ("1", "1.1") for x in ("pdf", "csv", "json")} <= set(files)
    pg = pages["reports/2026-11/index.html"]
    assert "version 1.1 (15 February 2027)" in pg and "What changed in version 1.1" in pg and "Earlier version 1," in pg


def test_reports_preview_stays_outside_the_repository():
    import reports
    for p in (_ROOT, _ROOT / "docs", _ROOT / "docs" / "reports"):
        try:
            reports.preview(build, tempfile.mkdtemp(), p, "2026-12-21T07:31")
        except SystemExit as e:
            assert "outside this repository" in str(e)
        else:
            raise AssertionError(p)


# --- 2.82: the HTA body NICE is matched only as the uppercase name or its full name; never the software company --------

_NICE_BODY = ("NICE recommends AI software for fracture detection", "NICE's plan for AI in the NHS", "Draft guidance (NICE) on AI triage",
              "National Institute for Health and Care Excellence consults on AI", "AI in HTA: the NICE-recommended pathway")
_NICE_NOT_BODY = ("Be nice to your chatbot", "Be Nice to Your Chatbot", "Nice to lay off 500 employees as it struggles with AI",
                  "Ciklum and NiCE partner to bring agentic AI to enterprises", "NICE Ltd reports AI growth",
                  "NICE CXone adds an AI agent", "NICE adds AI agents for the contact centre", "NICE AI for contact-center staff",
                  "NICE leads in AI customer experience", "NICE stock weighs AI growth against efficiency push", "A nicer AI assistant")


def test_nice_is_the_hta_body_only_in_uppercase_or_in_full():
    import re
    for t in _NICE_BODY:
        assert re.search(r"\bnice\b", build.body_lower(t)) and build.names_nice(t), t
    for t in _NICE_NOT_BODY:
        assert not re.search(r"\bnice\b", build.body_lower(t)) and not build.names_nice(t), t
    # the company's context anywhere in the item's text decides; other words are only lower-cased
    assert not build.names_nice("NICE expands its AI platform. The contact centre software maker said ...")
    assert build.body_lower("FDA and MHRA: Be Good") == "fda and mhra: be good"


def _nice_item(title, **kw):
    return dict({"id": "n1", "title": title, "summary": "", "source": "NICE (UK) \u2014 news query", "layer": "regulation",
                 "url": "https://news.google.com/rss/articles/n1", "gnews": True, "publisher": "A newspaper", "date": "2026-11-04",
                 "tier": "weekly"}, **kw)


def test_a_news_search_item_is_nice_only_when_its_text_names_the_body():
    topic = next(t for t in build.TOPICS if t["slug"] == "nice-evaluations")["pred"]
    for title in _NICE_NOT_BODY:
        i = _nice_item(title)
        assert build.country_of(i) is None and build.region_of(i) == "" and not topic(i), title
        assert not any(dict(c).get("NICE") for c in build._body_role_counts([i]).values()), title
        assert "Major regulator / HTA body" not in build.rank_score(i)[1] and "NICE" not in build._event_bodies(i), title
        assert build.refine_regulation_layer([_nice_item(title)])[0]["layer"] == "industry", title
        assert build.relevance_gate([_nice_item(title)]) == [], title                     # no health signal left
    i = _nice_item("NICE Listens: hearing the public's views on AI in health and care")
    assert build.country_of(i) == "United Kingdom" and topic(i) and "NICE" in build._event_bodies(i)
    assert dict(build._body_role_counts([i])["hta"]) == {"NICE": 1}
    assert build.refine_regulation_layer([i])[0]["layer"] == "regulation"
    # NICE's own channel is the body whatever its title says
    own = _nice_item("AI could help NHS pathologists", source="NICE \u2014 News", url="https://www.nice.org.uk/news/a", gnews=False)
    assert build.country_of(own) == "United Kingdom" and topic(own) and dict(build._body_role_counts([own])["hta"]) == {"NICE": 1}


def test_nice_elsewhere_in_the_rules_is_the_body_too():
    acc = lambda t: build.refine_access_layer([_nice_item(t, source="Market access news", layer="access")])[0]["layer"]
    assert acc("NICE says AI could help clinicians") == "heor" and acc("Be nice to your AI, clinicians say") == "industry"
    assert build.access_facets(_nice_item("NICE decision on AI reimbursement", layer="access"))[1] == "HTA agency"
    assert build.access_facets(_nice_item("A nice surprise on AI reimbursement", source="Health news", layer="access"))[1] != "HTA agency"
    assert build.reimbursement_pathway_of({"title": "NICE EVA for AI", "summary": ""}) == ["NICE EVA"]
    assert build.reimbursement_pathway_of({"title": "A nice eva story", "summary": ""}) == []
    assert not build._health_relevant("Be nice to your AI assistant") and build._health_relevant("NICE on AI")


def test_nice_gold_rows_and_version():
    import json
    rows = [r for r in json.loads((_ROOT / "classification_gold.json").read_text(encoding="utf-8"))["items"] if r.get("case") == "2.82"]
    assert len(rows) == 3
    by = {r["expect_stage"]: r for r in rows if r["expect_stage"] != "(excluded)"}
    assert set(by) == {"regulation"} and by["regulation"]["expect_region"] == "Europe"
    assert all(r["expect_region"] == "" for r in rows if r["expect_stage"] == "(excluded)")
    assert build.TAXONOMY_VERSION in ("2.82", "2.83", "2.84", "2.85", "2.86", "2.87")



# --- 2.83 / 2026-12-21: digital health needs an AI term; a DTx or DiGA without AI is out in every domain -------------
_DTX_OUT = ("FDA Clears Prescription Digital Therapeutic for Negative Symptoms of Schizophrenia",
            "Digital Therapeutics (DTx): FDA, DiGA & RCT Guide", "Sleep app listed in the DiGA directory",
            "Ministry Tightens Digital Therapeutic Efficacy Standards")


def _news283(title, layer, text=_AB):
    return _gate_item(title, layer, text, url="https://example.org/a", source="Some News")


def test_283_a_digital_health_pathway_is_not_a_technology_signal():
    for t in ("FDA adds two behavioral health firms to TEMPO pilot", "Sleep app listed in the DiGA directory",
              "Payer covers prescription digital therapeutics", "PECAN listing for a remote monitoring app"):
        assert not build.has_tech_signal({"title": t, "summary": ""}), t
        for layer in ("research", "clinical", "heor", "industry"):
            assert build.adjacent_reason(_news283(t, layer)), (layer, t)
    # the methods-paper exception is gone: a methods paper on valuing digital health technologies needs an AI term too
    for t in ("Recommendations for the Economic Evaluation of Digital Health Technologies: A Modified Nominal Group Technique.",
              "Value frameworks for digital health technologies: a comparative analysis."):
        for layer in ("heor", "clinical"):
            assert build.adjacent_reason(_gate_item(t, layer, _AB)) == "health without AI", (layer, t)
    assert not hasattr(build, "is_digital_value_methods")
    # an AI term anywhere the gate reads keeps a digital-health item
    assert build.adjacent_reason(_gate_item("Uptake of a digital therapeutic", "clinical",
                                            _AB + "A machine learning model personalised the sessions.")) == ""
    assert build.adjacent_reason(_gate_item("AI-Driven Digital Therapeutic for Insomnia: Development and Clinical "
                                            "Validation", "clinical", _AB)) == ""


def test_283_a_digital_therapeutic_or_diga_without_ai_is_out_in_every_domain():
    r = build.adjacent_reason
    for t in _DTX_OUT:
        for layer in build.LAYERS:
            assert r(_news283(t, layer)) == build.DTX_WITHOUT_AI, (layer, t)
        it = _news283(t, "regulation")
        assert build.is_adjacent(it) and build.healthcare_relevance(it) == build.ADJACENT_AI
    for layer in ("regulation", "access"):
        # an AI term in the title or the text keeps it
        assert r(_news283("AI-enabled digital therapeutics in pharmacy practice", layer)) == ""
        assert r(_news283(_DTX_OUT[0], layer, _AB + "The software uses a machine learning model.")) == ""
        # not about a digital therapeutic or DiGA: Regulation and Market access stay ungated
        for t in ("PECAN listing for a remote monitoring app", "FDA adds two behavioral health firms to TEMPO pilot",
                  "Uptake of a care programme", "Novo wins approval for CagriSema"):
            assert r(_news283(t, layer)) == "", (layer, t)
    # named only in the text, not the subject: not this rule
    assert r(_news283("Germany updates hospital funding", "access", "The reform also changes DiGA prices.")) == ""
    # a journal item whose abstract the build does not hold is still not judged on its title
    it = _gate_item("A Digital Therapeutic Platform for Swallowing and Drooling Problems in Parkinson's", "clinical", "")
    assert build.relevance_basis(it) == build.BASIS_TITLE_ONLY and r(it) == ""
    assert build.DTX_WITHOUT_AI in build.SCOPE_NOTE and "methods paper" not in build.SCOPE_NOTE


def test_283_gold_rows_and_version():
    import json
    rows = [r for r in json.loads((_ROOT / "classification_gold.json").read_text(encoding="utf-8"))["items"]
            if r.get("case") == "2.83"]
    out = [r for r in rows if r["expect_stage"] == "(excluded)"]
    kept = [r for r in rows if r["expect_stage"] != "(excluded)"]
    assert len(out) == 5 and len(kept) == 2
    stage = lambda r: build.classify_for_eval({k: r[k] for k in ("title", "source", "url", "declared_layer", "gnews")})["stage"]
    assert {stage(r) for r in out} == {"industry", "heor", "regulation", "access"}      # gated and ungated domains
    assert all(r.get("summary_terms") for r in rows)
    assert all(build._REL_AI_TERMS_RE.search(r["title"].lower()) for r in kept)
    assert not any(build._REL_AI_TERMS_RE.search(r["title"].lower()) for r in out)
    assert ("2026-12-21", "2.83") in build.COUNTING_RULES


def test_284_taxonomy_and_counting_rules():
    assert ("2026-12-22", "2.84") in build.COUNTING_RULES


def test_285_taxonomy_and_counting_rules():
    assert ("2026-12-22", "2.85") in build.COUNTING_RULES


def test_286_taxonomy_and_counting_rules():
    assert ("2026-12-23", "2.86") in build.COUNTING_RULES


def test_287_taxonomy_and_counting_rules():
    assert build.TAXONOMY_VERSION == "2.87" and build.COUNTING_RULES[-1] == ("2026-12-23", "2.87")


_ACC283 = ("Classification accuracy 91% (95% CI 83\u201396%; n = 79; all three of scope, domain and item type correct; "
           "measured on taxonomy 2.82, sampled 21 Dec 2026; one reviewer)")
_GUARD283 = f"measured on taxonomy 2.82 (current {build.TAXONOMY_VERSION}; later changes in Corrections)"


def test_283_the_published_accuracy_figure():
    st = build.fresh_accuracy_stats()
    assert {k: st[k] for k in ("pct", "lo", "hi", "n", "date", "taxonomy")} == \
        {"pct": 91, "lo": 83, "hi": 96, "n": 79, "date": "2026-12-21", "taxonomy": "2.82"}
    assert build.accuracy_sentence() == _ACC283
    assert build.accuracy_taxonomy_note(st) == _GUARD283
    assert build.footer_reliability()[0] == _ACC283
    assert build.reliability_lines()[0] == ("Classification accuracy", _ACC283[len("Classification accuracy "):])
    assert build.methods_summary_lines()[:2] == ["Classification accuracy: " + _ACC283[len("Classification accuracy "):] + ".",
                                                 "Decision-identification accuracy: not yet measured."]
    assert build.accuracy_question_lines() == [
        "In scope (AI in health): 94% (95% CI 86\u201397%; n = 79)", "Domain: 94% (95% CI 86\u201397%; n = 80)",
        "Item type: 98% (95% CI 91\u201399%; n = 80)"]
    assert build.decision_labels_line() == "5 of 5 formal decisions correctly labelled (all coverage or payment changes)"
    # the template figure is still what a template gives, when a template is passed
    assert build.fresh_accuracy_stats(templates=[], rolling=[]) is None
    _i, _o, pages = _site_with_history()
    for fn, pg in pages.items():
        txt = _css_free_text(pg)
        assert _ACC283 in txt, fn                                          # the footer of every page
        assert "re-measurement pending" not in txt and "72%" not in txt, fn
    me = _css_free_text(pages["methods.html"])
    val = me.split("Accuracy, quality checks and build health", 1)[1]
    assert val.index(_ACC283) < val.index("About the accuracy figure")
    for x in [_GUARD283[0].upper() + _GUARD283[1:], *build.accuracy_question_lines(), build.decision_labels_line(),
              "72 of 79 items correct on all three"]:
        assert x in val, x
    seg = val.split("Decision labels", 1)[1].split("Interval", 1)[0]
    assert build.decision_labels_line() in seg and "%" not in seg          # the decision labels carry no percentage
    assert "Not yet measured: reviewed samples do not yet carry a materiality verdict." in val
    import validate_build as vb
    assert vb.accuracy_taxonomy_issues(st, me) == []



# --- 2026-12-21: the Reports tab is on; August-November 2026 retrospective reports (v1) ------------------------------
_PUBLIC_NOTES = {"AI use confirmed by the maintainer"}


def test_reports_are_switched_on_with_the_publish_list_sitemap_and_feed():
    import validate_build as vb
    assert build.REPORTS_ENABLED is True
    pats = vb.publish_patterns((_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8"))
    for f in ("docs/reports/index.html", "docs/reports/2026-11/2026-11-v1.pdf", "docs/reports/feed.xml", "docs/sitemap.xml"):
        assert vb.is_published(f, pats), f
    assert [l for _t, _f, l in build.site_tabs()] == ["Briefing", "Analysis", "Evidence", "Reports", "Methods", "About"]


def test_the_published_report_data_holds_only_published_items_and_counts():
    import reports
    data = reports.load(build.REPORTS_DATA)
    assert reports.all_issues(data) == []
    assert list(data["months"]) == ["2026-11", "2026-10", "2026-09", "2026-08"]
    assert data["panel"] == {"upcoming": [{"month": "2026-12", "publishes": "2027-01-10"}]}
    eco = {m: len(vs[0]["economic"]) for m, vs in data["months"].items()}
    assert eco == {"2026-08": 5, "2026-09": 3, "2026-10": 3, "2026-11": 1}
    files = sorted(p.name for p in build.REPORTS_DATA.iterdir())
    assert files == sorted([f"2026-{m}-v1.{x}" for m in ("08", "09", "10", "11") for x in ("json", "pdf")] + ["panel.json", "errata.json"])
    assert [(e["month"], e["version"], e["date"]) for e in data["errata"]] == [("2026-11", "1", "2026-12-21"),
                                                                                 ("2026-10", "1", "2026-12-21")]   # 2.84
    for m, vs in data["months"].items():
        r = vs[0]
        assert r["version"] == "1" and r["retrospective"] is True and r["_pdf"]
        for x in r["economic"]:
            assert set(x) <= {"title", "url", "source", "date", "confirmed", "note"} and x["confirmed"] is True, x
            assert x.get("note", "AI use confirmed by the maintainer") in _PUBLIC_NOTES
    keys = {"month", "version", "published", "published_at", "retrospective", "period", "replayed", "basis", "taxonomy",
            "counts", "metadata", "fda_list", "payment", "regulatory", "economic", "trials", "notes", "changes"}
    for p in build.REPORTS_DATA.glob("2026-*.json"):
        assert set(json.loads(p.read_text(encoding="utf-8"))) == keys, p.name


def test_the_reports_check_reads_the_written_site_and_skips_a_stand_in_render():
    items = _clean_items()
    o = build.overview_stats(items)
    meta = {"generated_at": "now", "taxonomy_version": build.TAXONOMY_VERSION, "n_items": len(items), "check_links": False,
            "docs_dir": tempfile.mkdtemp()}
    r = validate_build.run_validation(items, o, {"contributing": 3, "expected": 5, "failed": []}, meta, build,
                                      rendered_html=_render_html(items, o))
    assert [i.detail for i in r.errors if i.code == "RP01_reports_switch"] == ["no page links to the reports", "no report pages"]
    assert not [i for i in _vbuild(items).errors if i.code == "RP01_reports_switch"]


def test_an_economic_row_shows_its_approved_note():
    eco = [{"title": "An economic model of an AI app", "url": "https://example.org/e", "source": "Example journal",
            "date": "2026-11-05", "confirmed": True, "note": "AI use confirmed by the maintainer"}]
    pages, _files, _o = _reports_site([_report(economic=eco)])
    pg = pages["reports/2026-11/index.html"]
    assert "AI use confirmed by the maintainer" in pg and "Listed after review by the maintainer." in pg
    csv_text = pages["reports/2026-11/2026-11-v1.csv"]
    assert "Listed after review by the maintainer. AI use confirmed by the maintainer." in csv_text


def test_the_reports_have_an_rss_feed_and_the_site_a_sitemap():
    import xml.dom.minidom as md, reports
    pages, files, out = _reports_site([_report(), _report(month="2026-10")])
    assert "reports/feed.xml" in files
    doc = md.parseString(pages["reports/feed.xml"])
    links = [n.firstChild.data for n in doc.getElementsByTagName("link")]
    assert reports.LIVE_SITE + "reports/2026-11/" in links and reports.LIVE_SITE + "reports/2026-10/" in links
    assert len(doc.getElementsByTagName("item")) == 2
    for f in ("reports/index.html", "reports/2026-11/index.html"):
        assert 'type="application/rss+xml"' in pages[f], f
    xml = build.sitemap_xml(files)
    locs = [n.firstChild.data for n in md.parseString(xml).getElementsByTagName("loc")]
    for f in ("index.html", "evidence.html", "analysis.html", "methods.html", "about.html", "coverage.html",
              "corrections.html", "reports/index.html", "reports/2026-11/index.html", "reports/how/index.html"):
        assert build.LIVE_SITE + f in locs, f
    assert not [l for l in locs if not l.endswith(".html")]



# --- 2026-12-21: complete footers; the 2.75 correction; six tabs on one row on a phone --------------------------------
import html as html_mod  # noqa: E402


def _foot(pg):
    return pg.split('<footer class="pagefoot">', 1)[1].split("</footer>", 1)[0]


def test_coverage_and_corrections_carry_the_standard_footer():
    import re as _re
    items, o, pages, _j = _render_site()
    health = {"failed": []}
    cov, _docs, _rows, _s = _cov_write(health=health)
    saved = build.DOCS
    build.DOCS = Path(tempfile.mkdtemp())
    try:
        build.write_corrections("2026-12-08T07:13:00Z", health)
        corr = (build.DOCS / "corrections.html").read_text(encoding="utf-8")
    finally:
        build.DOCS = saved
    acc = html_mod.escape(build.accuracy_sentence(build.fresh_accuracy_stats()))
    for name, pg in (("coverage", cov), ("corrections", corr)):
        assert pg.count('<footer class="pagefoot">') == 1, name
        f = _foot(pg)
        assert acc in f and "decision identification: " in f and "Last update: all sources retrieved" in f, name
        assert "taxonomy 2.82" in f and "n = 79" in f and "95% CI 83" in f, name
        assert build.CITE_AS.format(date="2026-12-08", version=build.TAXONOMY_VERSION) in f, name
        assert [l for _t, _f, l in build.site_tabs()] == _re.findall(r'<a href="[^"]+">(\w+)</a>', f.split('class="footnav"', 1)[1].split("</nav>", 1)[0])
    # the same footer lines as the main pages (one source for all three; the build status depends on the build)
    main = _foot(pages["index.html"])
    for cls in ("fcav", "frel"):
        line = _re.search(rf'<p class="{cls}">.*?</p>', main).group(0).split(" \u00b7 Last update")[0]
        assert line in _foot(cov) and line in _foot(corr), cls


def test_report_pages_say_the_accuracy_figure_does_not_apply_and_cite_the_report():
    import reports
    r, r2 = _report(), _report(month="2026-10")
    pages, _files, _o = _reports_site([r, r2])
    line = "The site\u2019s accuracy figure does not apply to retrospective reports."
    for f, pg in pages.items():
        if not f.endswith(".html"):
            continue
        ft = _foot(pg)
        assert html_mod.escape(line) in ft and "Classification accuracy" not in ft, f
    for f, rr in (("reports/2026-11/index.html", r), ("reports/2026-10/index.html", r2), ("reports/index.html", r)):
        assert '<p class="cite">' + html_mod.escape("Cite as: " + reports.cite(rr)) + "</p>" in _foot(pages[f]), f
    assert "Monthly report, November 2026, version 1" in reports.cite(r)


def test_every_taxonomy_change_since_2_74_has_a_correction():
    import re as _re
    log = (_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    vers = {v for v in _re.findall(r"^## \S+ \(taxonomy (2\.\d+)", log, _re.M) if int(v.split(".")[1]) > 74}
    assert {"2.75", "2.83"} <= vers
    corr = json.loads((_ROOT / "corrections.json").read_text(encoding="utf-8"))["entries"]
    assert vers <= {e["taxonomy"] for e in corr}
    e = [x for x in corr if x["taxonomy"] == "2.75"]
    assert len(e) == 2 and all(x["date"] == "2026-12-17" for x in e)
    assert [x["taxonomy"] for x in corr] == sorted((x["taxonomy"] for x in corr), key=lambda v: tuple(map(int, v.split("."))))


def test_six_tabs_fit_one_row_on_a_phone_and_the_footer_links_can_wrap():
    import re as _re
    phone = build.CSS.split("@media(max-width:640px){", 1)[1]
    tabs = _re.search(r"\.tabs\{([^}]*)\}", phone).group(1)
    tab = _re.search(r"\.tab\{([^}]*)\}", phone).group(1)
    assert "flex-wrap:nowrap" in tabs and "overflow-x:auto" in tabs
    assert "font-size:clamp(12px," in tab
    _i, _o, pages, _j = _render_site()
    nav = _foot(pages["index.html"]).split('class="footnav"', 1)[1].split("</nav>", 1)[0]
    assert "&#160;\u00b7&#160;" not in nav and build.FOOT_DOT in nav



# --- 2026-12-23: FDA's list is shown by its latest update, on Analysis and the Briefing; never as feed items ---------
import datetime as _dt50, re as _re50


def _fda_row50(num, device="Tool", company="Example Co", date="2026-09-30"):
    path = {"K": "510(k)", "D": "De Novo", "P": "PMA"}[num[0]]
    return {"number": num, "device": device, "company": company, "pathway": path, "date": date, "url": build.fda_device_url(num)}


def _fda_panel50(rows, updated="2026-12-09"):
    return build.fda_list_panel([_fda_row50(*r) for r in rows], updated, "", {})


def test_fda_list_update_is_what_the_list_gained_since_the_last_read():
    first = [_fda_row50("K250001", date="2026-06-29"), _fda_row50("K260001", date="2026-07-01"),
             _fda_row50("DEN260002", "Zeta", date="2026-09-30"), _fda_row50("P260003", "Alpha", date="2026-09-30")]
    cache = {}
    p = build.fda_list_panel(first, "2026-12-09", "", cache)
    # first read: the 9 December 2026 update is every decision after the previous list's latest (29 June)
    assert (p["list_date"], p["n"], p["first"], p["last"]) == ("2026-12-09", 3, "2026-07-01", "2026-09-30")
    assert [r["number"] for r in p["rows"]] == ["P260003", "DEN260002", "K260001"]      # newest decision first
    # the page date moves without a new device: still the 9 December update
    p = build.fda_list_panel(first, "2026-12-20", "", cache)
    assert (p["list_date"], p["n"]) == ("2026-12-09", 3)
    # a read that misses rows, then has them again, adds nothing
    build.fda_list_panel(first[:2], "2026-12-20", "", cache)
    assert build.fda_list_panel(first, "2026-12-20", "", cache)["list_date"] == "2026-12-09"
    # new numbers: a new update, a late-listed older decision included
    more = first + [_fda_row50("K260009", date="2026-11-02"), _fda_row50("K250009", date="2026-05-01")]
    p = build.fda_list_panel(more, "2027-03-10", "", cache)
    assert (p["list_date"], p["n"], p["first"], p["last"]) == ("2027-03-10", 2, "2026-05-01", "2026-11-02")
    # a failed read keeps the stored state
    before = json.dumps(cache, sort_keys=True)
    assert build.fda_list_panel([], "", "OSError", cache)["ok"] is False and json.dumps(cache, sort_keys=True) == before
    # no stored state and an unknown list: nothing is claimed as added
    p = build.fda_list_panel(more, "2027-03-10", "", {})
    assert p["ok"] and p["n"] == 0 and "added" not in build.fda_list_html(p)
    assert build.fda_update_line_html(p, _dt50.date(2027, 3, 11)) == ""


def test_fda_panel_and_briefing_line_state_the_latest_update():
    p = _fda_panel50([(f"K2600{n:02d}", f"Device {n:02d}", "Example Co", f"2026-0{7 + n % 3}-{n + 1:02d}") for n in range(11)]
                     + [("K260099", "Device 99", "Example Co", "2026-09-30")])
    h = _html_unescape(build.fda_list_html(p))
    assert ">FDA’s list</a>, updated 9 Dec 2026: 12 devices added (decisions 1 Jul 2026–30 Sep 2026)." in h
    assert h.count("<li>") == 10 and "10 of 12 shown" in h and 'href="data/fda-list-latest.csv"' in h
    assert 'id="fda-list"' in h and build.FDA_RECENT_LAG in h
    assert "This panel is for reference: it adds no feed items and no formal decisions." in h and "no other count" not in h
    line = lambda d, q=p: _re50.sub(r"<[^>]+>", "", _html_unescape(build.fda_update_line_html(q, d)))
    want = "FDA updated its AI-device list on 9 December 2026: 12 devices added (decided July–September 2026) →"
    assert line(_dt50.date(2026, 12, 9)) == line(_dt50.date(2027, 1, 8)) == want                 # up to 30 days
    assert line(_dt50.date(2027, 1, 9)) == "" and line(_dt50.date(2026, 12, 8)) == ""
    assert 'href="analysis.html#fda-list"' in build.fda_update_line_html(p, _dt50.date(2026, 12, 20))
    one = _fda_panel50([("K260001", "Tool", "Co", "2026-09-30")])
    assert line(_dt50.date(2026, 12, 20), one).endswith("1 device added (decided September 2026) →")
    assert build.month_range_text("2026-12-02", "2027-02-03") == "December 2026–February 2027"
    assert build.fda_list_html(None) == "" == build.fda_update_line_html(None, _dt50.date(2026, 12, 20))


def test_fda_list_csv_holds_every_device_of_the_update_and_is_published():
    import csv, io
    rows = [_fda_row50(f"K2600{n:02d}", "=Long name " + "x" * 150 if n == 0 else f"Device {n}") for n in range(12)]
    p = build.fda_list_panel(rows, "2026-12-09", "", {})
    saved, build.DOCS = build.DOCS, Path(tempfile.mkdtemp())
    f = build.DOCS / "data" / "fda-list-latest.csv"
    try:
        build.write_fda_list_csv(p)
        got = list(csv.DictReader(io.StringIO(f.read_text(encoding="utf-8-sig"))))
        # a failed read, or no update to state, leaves the last file as it was
        kept = f.read_bytes()
        unknown = build.fda_list_panel(rows + [_fda_row50("K260099", date="2026-11-11")], "2027-01-01", "", {})
        for q in (None, build.fda_list_panel([], "", "OSError", {}), unknown):
            build.write_fda_list_csv(q)
        assert f.read_bytes() == kept
    finally:
        build.DOCS = saved
    assert list(got[0]) == ["number", "device", "company", "pathway", "decision_date", "list_date", "link"] and len(got) == 12
    r0 = next(r for r in got if r["number"] == "K260000")
    assert r0["device"].startswith("'=Long name") and len(r0["device"]) > 150            # full name, formula-safe
    assert (r0["pathway"], r0["decision_date"], r0["list_date"]) == ("510(k)", "2026-09-30", "2026-12-09")
    assert r0["link"] == build.fda_device_url("K260000")
    import validate_build as vb
    pats = [x[5:] if x.startswith("docs/") else x
            for x in vb.publish_patterns((_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8"))]
    assert "data/" in pats or "data/fda-list-latest.csv" in pats, pats


def test_fda_list_makes_no_feed_item_and_moves_no_count():
    import copy, inspect
    items, o = _pipeline()
    p = _fda_panel50([(f"K2600{n:02d}", f"AI device {n}", "Example Co", "2026-09-30") for n in range(12)])
    at = _dt50.datetime(2026, 12, 20, 8, 0, tzinfo=_dt50.timezone.utc)
    n0 = len(items)
    h0, a0 = build.overview_html(copy.deepcopy(items), None, dict(o), built_at=at)
    h1, a1 = build.overview_html(items, None, dict(o, fda_list=p), built_at=at)
    line, panel = build.fda_update_line_html(p, at.date()), build.fda_list_html(p)
    assert line in h1 and panel in a1 and h1.replace(line, "") == h0 and a1.replace(panel, "") == a0     # nothing else changes
    assert len(items) == n0
    src = inspect.getsource(build.main)
    assert "fda_list_panel(*_fda_rows, cache)" in src and 'o["fda_list"] = fda_panel' in src and "write_fda_list_csv(fda_panel)" in src
    assert src.count("_fda_rows") == 3 and src.count("fetch_fda_list") == 1        # read, tested, passed to the panel: no item


# --- 2026-12-21: FDA renamed its list ("Super Intelligence-Enabled Medical Devices") and moved it; one shared address ----
_FDA_NEW = ("https://www.fda.gov/medical-devices/super-intelligence-enabled-medical-devices/"
            "list-super-intelligence-enabled-medical-devices")


def test_fda_list_address_is_fdas_current_one_and_every_report_uses_it():
    assert build.FDA_AI_LIST_PAGE == _FDA_NEW
    files = sorted((_ROOT / "reports").glob("2026-*.json"))
    assert len(files) == 4
    for f in files:
        r = json.loads(f.read_text(encoding="utf-8"))
        assert r["fda_list"]["url"] == build.FDA_AI_LIST_PAGE, f.name
        for x in r["fda_list"]["rows"]:
            assert x["url"] == build.fda_device_url(x["number"]), x["number"]
    assert build.fda_device_url("K261677").endswith("pmn.cfm?ID=K261677")
    assert build.fda_device_url("DEN250001").endswith("denovo.cfm?id=DEN250001")
    assert build.fda_device_url("X1") == build.FDA_AI_LIST_PAGE


def test_analysis_panel_names_fdas_renamed_list_and_keeps_our_label():
    h = build.fda_list_html(_fda_panel50([("K260001", "Tool", "Co", "2026-09-30")]))
    assert f'<a href="{build.FDA_AI_LIST_PAGE}" rel="noopener">FDA’s list</a>, updated 9 Dec 2026: ' in h
    assert "Super Intelligence-Enabled Medical Devices (formerly AI-enabled)" in h
    assert "Recent FDA AI-enabled device authorisations" in h and "FDA list of AI-enabled medical devices" not in h


def test_report_links_match_their_item_records():
    import validate_build as vb, reports
    r = _report()
    reg = r["regulatory"]
    official = sorted(vb.REPORT_OFFICIAL_PAGES)[0]
    r["regulatory"] = reg + [{"title": "An official page", "url": official, "body": "MHRA", "date": "2026-11-12",
                             "kind": "consultation_guidance", "official_page": True}]
    r["counts"]["consultations_guidance"] += 1
    r["fda_list"]["url"] = build.FDA_AI_LIST_PAGE
    for x in r["fda_list"]["rows"]:
        x["url"] = build.fda_device_url(x["number"])
    r["regulatory"][0]["url"] = build.fda_device_url("K260001")
    _p, _f, out = _reports_site([r])
    docs = out
    records = {x["url"] for x in reg} | {p["url"] + "#h-9" for p in r["payment"]} | {q["url"] for p in r["payment"]
                                                                                    for q in p["provisions"]}
    assert vb.report_link_issues(docs, build, records) == []
    assert vb.report_link_issues(docs, build, None) is None                     # no records: not checked
    # a link with no record, a wrong FDA list address and a wrong device link are each reported
    f = docs / "reports" / "2026-11" / "2026-11-v1.json"
    d = json.loads(f.read_text(encoding="utf-8"))
    d["regulatory"][1]["url"] = "https://example.org/not-a-record"
    d["fda_list"]["url"] = "https://www.fda.gov/old-list"
    d["fda_list"]["rows"][0]["url"] = "https://example.org/K260001"
    f.write_text(json.dumps(d), encoding="utf-8")
    got = vb.report_link_issues(docs, build, records)
    assert len(got) == 3 and any("not-a-record" in g for g in got) and any("FDA\u2019s list" in g for g in got), got
    # the official pages are listed, one per known report link
    assert len(vb.REPORT_OFFICIAL_PAGES) == 8



# --- 2.84: press-release distribution sites and market-research releases are excluded in every domain ---------
_284_ALL_LAYERS = ("regulation", "industry", "clinical", "access", "heor", "research")


def test_284_a_release_on_a_press_release_distribution_site_is_excluded_by_publisher_or_host():
    base = {"title": "Acme launches AI triage software for emergency departments", "summary": "", "gnews": True,
            "url": "https://news.google.com/rss/articles/CBMiABC", "source": "A news search"}
    for pub in ("openPR.com", "EIN Presswire", "PRWeb", "PR Newswire", "Newswire", "PRLog", "Pressat", "IssueWire",
                "24-7 Press Release"):
        assert build.is_wire_release(dict(base, publisher=pub)), pub
    for host in ("https://www.openpr.com/news/archives/1/x.html", "https://www.einpresswire.com/article/1/x",
                 "https://www.prweb.com/releases/x.html", "https://www.newswire.com/news/x", "https://www.prlog.org/1-x.html",
                 "https://www.pressat.co.uk/releases/x/", "https://www.issuewire.com/x", "https://www.24-7pressrelease.com/x"):
        assert build.is_wire_release(dict(base, gnews=False, url=host)), host
    # the publisher's own address, as a news search gives it
    assert build.is_wire_release(dict(base, publisher_url="https://www.openpr.com"))
    for layer in _284_ALL_LAYERS:
        assert build.apply_classification_refiners([dict(base, publisher="openPR.com", layer=layer)]) == [], layer
    # the host, not the title: news outlets and journals stay
    for pub, url in (("STAT", "https://www.statnews.com/2026/12/01/x/"), ("Nature", "https://www.nature.com/articles/x"),
                     ("The Times of India", "https://timesofindia.indiatimes.com/x"), ("Open Praxis", "https://openpraxis.org/x")):
        assert not build.is_wire_release(dict(base, gnews=False, publisher=pub, url=url)), pub
    assert not build.is_wire_release(dict(base, title="openPR: an AI model for open prostate resection outcomes"))


def test_284_a_market_research_release_is_excluded_in_every_domain():
    titles = ("CMS-Reimbursed Imaging AI Software Market Competitive Landscape and Outlook 2026 to 2035",
              "AI in Medical Imaging Market Outlook 2026",
              "Healthcare AI market forecast 2026-2033: key players",
              "AI Diagnostics Market Size, Share and Trends Report",
              "Clinical decision support AI market to grow at 38% CAGR",
              "AI-based ECG analysis market: forecast 2025 to 2032",
              "Digital Pathology AI Market Analysis and Growth Opportunities")
    item = {"source": "A news search", "publisher": "A news site", "gnews": True, "summary": "",
            "url": "https://news.google.com/rss/articles/CBMiABC"}
    for t in titles:
        assert build.is_market_report(t), t
        for layer in _284_ALL_LAYERS:
            assert build.apply_classification_refiners([dict(item, title=t, layer=layer)]) == [], (t, layer)
    for t in ("Market access for AI devices in Germany: the DiGA route", "AI forecasts hospital demand 2026 to 2030",
              "Outlook for AI regulation in 2026", "Budget impact of AI screening, 2026 to 2035",
              "CMS finalises AI payment for 2027", "Forecasting sepsis with machine learning",
              "AI market access and reimbursement outlook: an HTA review"):
        assert not build.is_market_report(t), t
    assert "press-release distribution site" in build.SCOPE_NOTE and "market-research release" in build.SCOPE_NOTE



# --- 2.84: abstract lookup for title-only journal and preprint items; title-only items rank lower ------------
class _R284:
    def __init__(self, status=200, text="", data=None):
        self.status_code, self.text, self._d = status, text, data
        self.content = text.encode("utf-8")
        self.ok = status < 400

    def json(self):
        return self._d


def _get284(routes, asked):
    def get(url, params=None, **kw):
        key = url + ("?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items())) if params else "")
        asked.append(key)
        for pat, resp in routes:
            if pat in key:
                if isinstance(resp, Exception):
                    raise resp
                return resp
        return _R284(404, "")
    return get


def _npj284(title, doi):
    return {"title": title, "source": "npj Digital Medicine", "layer": "clinical", "tier": "monthly", "summary":
            f"npj Digital Medicine, Published online: 19 December 2026; doi:{doi}", "id": doi[-6:],
            "url": f"https://www.nature.com/articles/{doi.split('/')[1]}", "date": "2026-12-19"}


_XML284 = ("<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>1</PMID><Article><Abstract><AbstractText>"
           "We trained a deep learning model on 4,000 bleeding episodes.</AbstractText></Abstract></Article>"
           "</MedlineCitation><PubmedData><ArticleIdList/></PubmedData></PubmedArticle></PubmedArticleSet>")


def test_284_item_doi_is_read_from_the_link_or_the_summary():
    assert build.item_doi({"url": "https://doi.org/10.1101/2026.12.01.123456v1"}) == "10.1101/2026.12.01.123456v1"
    assert build.item_doi(_npj284("x", "10.1038/s41746-026-03565-7")) == "10.1038/s41746-026-03565-7"
    assert build.item_doi({"url": "https://www.example.org/a", "summary": "no identifier"}) == ""


def test_284_abstract_lookup_crossref_then_pubmed_then_publisher_and_the_gate_reads_it():
    vr = _npj284("A randomized feasibility trial of virtual reality acupuncture imagery therapy for chronic low back pain",
                 "10.1038/s41746-026-03565-7")
    dhl = _npj284("Factors associated with digital health literacy: A cross-sectional study", "10.1038/s41746-026-03542-0")
    bleed = _npj284("Next-generation bleeding monitoring after surgery", "10.1038/s41746-026-00001-1")
    ecg = _npj284("An ECG model for hypertensive heart disease screening", "10.1038/s41746-026-00002-2")
    for i in (vr, dhl, bleed, ecg):
        assert build.relevance_basis(i) == build.BASIS_TITLE_ONLY
    page = ('<html><head><meta name="dc.description" content="We screened hypertensive heart disease from a single-lead '
            'ECG using the network\'s convolutional layers, trained on 120,000 recordings, and validated it externally."></head>')
    asked = []
    get = _get284([
        ("api.crossref.org/works/10.1038/s41746-026-03565-7", _R284(200, data={"message": {"abstract":
            "<jats:p>We developed a virtual reality-guided acupuncture imagery therapy prototype and assessed its "
            "feasibility in adults with chronic low back pain.</jats:p>"}})),
        ("api.crossref.org/works/10.1038/s41746-026-03542-0", _R284(200, data={"message": {"abstract":
            "<jats:p>We used machine learning to rank factors associated with digital health literacy.</jats:p>"}})),
        ("api.crossref.org/works/10.1038/s41746-026-00001-1", _R284(200, data={"message": {}})),
        ("esearch.fcgi?db=pubmed&retmode=json&term=10.1038/s41746-026-00001-1[doi]",
         _R284(200, data={"esearchresult": {"idlist": ["1"]}})),
        ("efetch.fcgi", _R284(200, _XML284)),
        ("api.crossref.org/works/10.1038/s41746-026-00002-2", _R284(404, "")),
        ("esearch.fcgi?db=pubmed&retmode=json&term=10.1038/s41746-026-00002-2[doi]",
         _R284(200, data={"esearchresult": {"idlist": []}})),
        ("www.nature.com/articles/s41746-026-00002-2", _R284(200, page))], asked)
    cache = {}
    st = build.attach_abstracts([vr, dhl, bleed, ecg], cache, get=get, sleep=lambda _s: None)
    assert st == {"candidates": 4, "found": 4, "Crossref": 2, "PubMed": 1, "publisher": 1}
    assert [build.relevance_basis(i) for i in (vr, dhl, bleed, ecg)] == [
        "abstract via Crossref", "abstract via Crossref", "abstract via PubMed", "abstract via publisher"]
    assert "virtual reality-guided acupuncture" in vr["_text"] and "<jats" not in vr["_text"]
    assert ecg["_text"].endswith("validated it externally.")             # an apostrophe does not end the description
    # the gate reads the abstract: no AI term in the VR trial, AI in the other three
    assert build.adjacent_reason(vr) == "health without AI"
    assert [build.adjacent_reason(i) for i in (dhl, bleed, ecg)] == ["", "", ""]
    # 2.84: a learning method an abstract names without "AI" is a technology signal
    for t in ("evidence-graph construction influenced downstream graph-learning performance", "a graph neural network",
              "transfer learning from adult ECGs", "self-supervised pretraining", "contrastive learning of images"):
        assert build.has_tech_signal({"title": "Rare disease classification", "summary": t}), t
    # cached by DOI: no second request
    n = len(asked)
    again = [dict(x, _text="", _text_via="") for x in (vr, dhl)]
    build.attach_abstracts(again, cache, get=get, sleep=lambda _s: None)
    assert len(asked) == n and again[0]["_text_via"] == "Crossref"
    assert all(k.startswith("abs:") and v.get("seen") for k, v in cache.items())


def test_284_abstract_lookup_fails_open_and_rejects_a_generic_page_description():
    it = _npj284("A model of sepsis onset in intensive care", "10.1038/s41746-026-00003-3")
    generic = ('<meta name="description" content="Nature.com is the home of the world\'s leading scientific journals and '
               'news, publishing research across every field of science since 1869, with articles from many disciplines.">')
    for routes in ([("api.crossref.org", RuntimeError("down"))],
                   [("api.crossref.org", _R284(200, data={"message": {}})), ("esearch", _R284(500, "")),
                    ("www.nature.com", _R284(200, generic))]):
        x = dict(it)
        st = build.attach_abstracts([x], {}, get=_get284(routes, []), sleep=lambda _s: None)
        assert st["found"] == 0 and build.relevance_basis(x) == build.BASIS_TITLE_ONLY and not build.is_adjacent(x)
    # only journal and preprint items whose abstract the build does not hold are looked up
    held = dict(it, _text="We used a neural network.")
    news = dict(it, source="A news search", gnews=True, url="https://news.google.com/rss/articles/CBMi1", layer="industry")
    asked = []
    assert build.attach_abstracts([held, news], {}, get=_get284([], asked), sleep=lambda _s: None)["candidates"] == 0
    assert asked == []
    assert "abstract via Crossref, PubMed or the publisher" in build.RULE_TEXT_NOTE


def test_284_a_title_only_item_ranks_one_point_lower():
    it = _npj284("A model of sepsis onset in intensive care", "10.1038/s41746-026-00003-3")
    read = dict(it, _text="We trained a gradient boosting model.", _text_via="Crossref")
    (a, why_a), (b, _w) = build.rank_score(it), build.rank_score(read)
    assert a == b - 1 and f"Relevance read from the title only: {build.TITLE_ONLY_POINTS}" in why_a
    assert build.TITLE_ONLY_POINTS == "\u22121"



# --- 2.87: intake reads the relevance gate's AI vocabulary; an abstract without a DOI comes from PubMed -------------
def _j287(title, summary="", **k):
    return dict({"id": "x", "title": title, "summary": summary, "source": "Some Journal", "tier": "weekly", "layer": "clinical",
                 "url": "https://example.org/a", "date": "2026-12-20", "stype": "Journal / evidence"}, **k)


def test_287_a_method_only_title_passes_intake():
    for t in ("Mixture of experts for sepsis prognosis", "A neural ODE of glucose dynamics in patients with diabetes",
              "Retrieval-augmented generation for discharge letters", "Diffusion models for chest radiographs",
              "PathNet: grading prostate biopsies", "Vision\u2010language models read mammograms"):
        assert build.ai_or_digital(t) and build.relevance_gate([_j287(t)]), t
    # the term may be in the summary or the keywords, as before; a named network counts in the title only
    assert build.ai_or_digital("Sepsis prognosis", "We used a mixture of experts.") and build.ai_or_digital("Sepsis", "", ["Flow matching"])
    assert not build.ai_or_digital("Grading prostate biopsies", "PathNet was compared.")
    # digital health without AI still enters (the gate judges it); no signal does not
    assert build.ai_or_digital("Telehealth for heart failure") and build.ai_or_digital("SaMD guidance")
    assert build.ai_or_digital("When an Algorithm Renews a Prescription") and not build.ai_or_digital("Statins", "a treatment algorithm")
    assert not build.relevance_gate([_j287("Statins after stroke: a randomised trial")])


def test_287_intake_and_gate_share_one_ai_vocabulary():
    import inspect
    for fn in (build.ai_or_digital, build.has_tech_signal, build.featured_title_has_ai):
        src = inspect.getsource(fn)
        assert "names_ai(" in src and "_REL_AI_TERMS_RE" not in src and "_AI_METHOD_RE" not in src, fn.__name__
    assert not hasattr(build, "_AI_RE") and not hasattr(build, "_ai_relevant")
    # whatever the gate reads as AI in a title or summary, intake lets in
    for s in ("machine learning", "an ai scribe", "random forest", "triage algorithm", "yolo detector", "agentic workflow"):
        assert build.has_tech_signal({"title": "x", "summary": s}) and build.ai_or_digital("x", s), s


def test_287_a_drug_agent_is_not_an_ai_agent():
    for t in ("Cytotoxic agents in breast cancer", "Lipid-lowering therapy with no change in agent or dose",
              "Multi-agent chemotherapy for leukaemia", "A novel oral agent for obesity", "Single-agent pembrolizumab",
              "Imaging agents for prostate cancer"):
        assert not build.names_ai(t) and not build.ai_or_digital(t), t
    for t in ("Conversational agents for depression", "An autonomous agent for insulin dosing", "AI agents in the clinic",
              "Agent-to-agent communication between providers and payers", "Computer-use agents at a health insurer",
              "A multi-agent framework for tumour boards", "Agentic triage", "LLM agents for coding charts",
              "Empathic interaction with artificial agents"):
        assert build.names_ai(t) and build.ai_or_digital(t), t


def _pm287(pmid, title, abstract):
    return (f"<PubmedArticle><MedlineCitation><PMID>{pmid}</PMID><Article><ArticleTitle>{title}</ArticleTitle><Abstract>"
            f"<AbstractText>{abstract}</AbstractText></Abstract></Article></MedlineCitation><PubmedData><ArticleIdList/>"
            "</PubmedData></PubmedArticle>")


def test_287_an_item_without_a_doi_is_looked_up_on_pubmed_by_pmid_or_exact_title():
    ai_t, no_t = "Screening for hypertensive heart disease in primary care", "Follow-up after hip surgery in older adults"
    by_id = _j287("AI-enabled ECG for hypertension", url="https://pubmed.ncbi.nlm.nih.gov/43219024/", source="PubMed")
    by_title, dropped = _j287(ai_t, id="t"), _j287(no_t, id="d")
    for i in (by_id, by_title, dropped):
        assert build.relevance_basis(i) == build.BASIS_TITLE_ONLY and build.adjacent_reason(i) == ""
    asked, waits = [], []
    ids = lambda *x: _R284(200, data={"esearchresult": {"idlist": list(x)}})
    get = _get284([
        ("id=43219024&", _R284(200, "<S>" + _pm287("43219024", "AI-enabled ECG", "We <i>trained</i> a deep "
                               "learning model on 4,000 recordings.") + "</S>")),
        ('"screening for hypertensive heart disease in primary care"[Title]', ids("11", "12")),
        ("id=11,12&", _R284(200, "<S>" + _pm287("11", "Comment on: " + ai_t, "A comment on machine learning in primary care practice.")
                            + _pm287("12", ai_t + ".", "We fitted a neural network to primary-care records.") + "</S>")),
        ('"follow up after hip surgery in older adults"[Title]', ids("13")),
        ("id=13&", _R284(200, "<S>" + _pm287("13", no_t, "We telephoned patients six weeks after their operation.") + "</S>"))], asked)
    cache = {}
    st = build.attach_abstracts([by_id, by_title, dropped], cache, get=get, sleep=waits.append)
    assert st == {"candidates": 3, "found": 3, "PubMed": 3} and all("crossref" not in a for a in asked)
    assert len(asked) == 5 and waits == [1, 1, 1, 1]                                      # one request a second
    assert by_id["_text"] == "We trained a deep learning model on 4,000 recordings."        # text inside markup is kept
    assert "neural network" in by_title["_text"] and build.relevance_basis(by_title) == "abstract via PubMed"
    # then the relevance gate reads it
    assert [build.adjacent_reason(i) for i in (by_id, by_title, dropped)] == ["", "", "health without AI"]
    assert set(cache) == {"abs:pmid:43219024", "abs:title:" + build._title_key(ai_t), "abs:title:" + build._title_key(no_t)}
    again = dict(by_title, _text="", _text_via="")
    build.attach_abstracts([again], cache, get=get, sleep=waits.append)
    assert len(asked) == 5 and again["_text_via"] == "PubMed"                              # cached


def test_287_a_pubmed_record_without_an_abstract_is_followed_by_its_doi():
    rec = ("<S>" + _pm287("5", "Prior authorization in Medicare", "") + "</S>").replace(
        "<ArticleIdList/>", '<ArticleIdList><ArticleId IdType="doi">10.1000/x.1</ArticleId></ArticleIdList>')
    get = lambda asked: _get284([("id=5&", _R284(200, rec)), ("api.crossref.org/works/10.1000/x.1", _R284(200, data={"message": {
        "abstract": "We measured service use after an algorithm-based prior authorization model."}}))], asked)
    url, asked = "https://pubmed.ncbi.nlm.nih.gov/5000000/", []
    # the DOI the build already read from the record: no PubMed request first
    held = _j287("Prior authorization in Medicare", url=url, _doi="10.1000/x.1")
    assert build.item_doi(held) == "" and build.attach_abstracts([held], {}, get=get(asked), sleep=lambda _s: None)["Crossref"] == 1
    assert len(asked) == 1 and build.relevance_basis(held) == "abstract via Crossref"
    # otherwise PubMed gives it
    asked = []
    it = _j287("Prior authorization in Medicare after AI review")
    rec2 = rec.replace("Prior authorization in Medicare", "Prior authorization in Medicare after AI review")
    get6 = _get284([("esearch", _R284(200, data={"esearchresult": {"idlist": ["5"]}})), ("id=5&", _R284(200, rec2)),
                    ("api.crossref.org/works/10.1000/x.1", _R284(200, data={"message": {"abstract":
                     "We measured service use after an algorithm-based prior authorization model."}}))], asked)
    assert build.attach_abstracts([it], {}, get=get6, sleep=lambda _s: None)["Crossref"] == 1 and len(asked) == 3


def test_287_the_pubmed_lookup_fails_open_and_needs_one_exact_title():
    t = "Screening for hypertensive heart disease in primary care"
    two = "<S>" + _pm287("1", t, "We fitted a neural network to primary-care records.") + _pm287("2", t, "A second paper with the very same title here.") + "</S>"
    near = "<S>" + _pm287("1", t + ": a protocol", "We will fit a neural network to primary-care records.") + "</S>"
    ids = lambda *x: _R284(200, data={"esearchresult": {"idlist": list(x)}})
    for routes in ([("esearch", RuntimeError("down"))], [("esearch", _R284(500, ""))], [("esearch", ids())],
                   [("esearch", ids("1", "2")), ("efetch", _R284(200, two))], [("esearch", ids("1")), ("efetch", _R284(200, near))],
                   [("esearch", ids("1")), ("efetch", _R284(200, "not xml"))]):
        x = _j287(t)
        st = build.attach_abstracts([x], {}, get=_get284(routes, []), sleep=lambda _s: None)
        assert (st["candidates"], st["found"]) == (1, 0) and build.relevance_basis(x) == build.BASIS_TITLE_ONLY, routes
        assert build.adjacent_reason(x) == ""
    # a cut or very short title is not searched
    asked = []
    for title in ("Editorial", "AI in medicine", "Screening for hypertensive heart disease in primary\u2026"):
        assert build.attach_abstracts([_j287(title)], {}, get=_get284([], asked), sleep=lambda _s: None)["candidates"] == 0
    assert asked == [] and "exact title" in build.RULE_TEXT_NOTE and "vocabulary as the relevance gate" in build.RULE_TEXT_NOTE


def test_287_gold_rows():
    rows = [r for r in json.loads((_ROOT / "classification_gold.json").read_text(encoding="utf-8"))["items"] if r.get("case") == "2.87"]
    assert len(rows) == 3 and all(r["expect_stage"] == "clinical" for r in rows[:2]) and rows[2]["expect_stage"] == "(excluded)"
    method, nodoi, drug = rows
    assert not method.get("summary_terms") and build.ai_or_digital(method["title"])          # intake reads the title alone
    assert not build.item_doi(nodoi) and build.abstract_key(nodoi).startswith("abs:pmid:")
    assert not build.names_ai(drug["title"], " ; ".join(drug.get("summary_terms") or []))


# --- 2.84: report FDA line wording, errata without a new version, the site's header format ------------------
def test_284_fda_line_says_no_entries_yet_and_points_to_classification_orders():
    import re as _re
    import reports
    fr_order = {"title": "Final order: classification of the example AI device", "body": "FDA", "date": "2026-11-05",
                "kind": "decision", "official_page": True,
                "url": "https://www.federalregister.gov/documents/2026/11/05/2026-00001/medical-devices-example"}
    empty = {"url": "https://www.fda.gov/example", "updated": "2026-12-09", "latest": "2026-09-30", "rows": []}
    base = dict(counts=dict(_report()["counts"], fda_list=0, fda_overlap=0, formal_decisions=4), fda_list=empty)
    r = _report(regulatory=_report()["regulatory"] + [fr_order], **base)
    txt = _re.sub(r"<[^>]+>", "", reports.fda_line(r))
    assert txt == ("FDA\u2019s AI-enabled device list: no November entries yet (list updated 9 December 2026); "
                   "1 FDA classification order listed under regulatory items")
    assert '<a href="https://www.fda.gov/example"' in reports.fda_line(r) and reports.issues(r) == []
    two = _report(regulatory=_report()["regulatory"] + [fr_order, dict(fr_order, date="2026-11-20")],
                  **dict(base, counts=dict(base["counts"], formal_decisions=5)))
    assert _re.sub(r"<[^>]+>", "", reports.fda_line(two)).endswith("; 2 FDA classification orders listed under regulatory items")
    # no order in the month: the line ends at the list date
    oct_ = _report("2026-10", **base)
    oct_["counts"]["formal_decisions"] = 3
    assert _re.sub(r"<[^>]+>", "", reports.fda_line(oct_)) == (
        "FDA\u2019s AI-enabled device list: no October entries yet (list updated 9 December 2026)")
    # a month with entries keeps its count
    assert "<b>2</b>" in reports.fda_line(_report())


def test_284_an_erratum_corrects_wording_without_a_new_version_and_is_listed_under_errata():
    import reports
    nov = _report(notes=["The payment rules were first detected on 9 December 2026, after a source for them was added "
                         "on 8 December. That source is not among the 103."])
    err = [{"month": "2026-11", "version": "1", "date": "2026-12-21",
            "what": "Clarified the FDA line; \u201cCounted separately from the 103 sources\u201d replaces \u201cThat source "
                    "is not among the 103\u201d.",
            "replace": [["That source is not among the 103.", "Counted separately from the 103 sources."]]}]
    pages, files, out = _reports_site([nov, _report("2026-10")], errata=err)
    pg = pages["reports/2026-11/index.html"]
    assert "Counted separately from the 103 sources." in pg and "That source is not among the 103." not in pg
    assert "Erratum, 21 December 2026" in pg and "Clarified the FDA line" in pg and 'href="../how/index.html#errata"' in pg
    assert "Erratum" not in pages["reports/2026-10/index.html"]
    how = pages["reports/how/index.html"]
    assert '<h2 class="sec" id="errata">Errata</h2>' in how and "November 2026, version 1 (21 December 2026)" in how
    # the version's own files are unchanged: the downloads keep the published wording
    assert "That source is not among the 103." in pages["reports/2026-11/2026-11-v1.json"]
    assert '"version": "1"' in pages["reports/2026-11/2026-11-v1.json"] and "errat" not in pages["reports/2026-11/2026-11-v1.json"]
    # the PDF body carries the erratum
    data = reports.load(_reports_dir([nov], err))
    assert "Erratum, 21 December 2026" in reports.body(data["months"]["2026-11"], "how/", pdf=True)
    # an erratum must name a published version, come after it, and replace text that is there
    for bad in (dict(err[0], version="2"), dict(err[0], date="2026-12-19"), dict(err[0], replace=[["not there", "x"]])):
        assert reports.all_issues(reports.load(_reports_dir([nov], [bad]))), bad


def _reports_dir(versions, errata):
    import reports
    d = Path(tempfile.mkdtemp())
    for r in versions:
        (d / f"{reports.file_stem(r)}.json").write_text(json.dumps(r), encoding="utf-8")
    (d / "errata.json").write_text(json.dumps(errata), encoding="utf-8")
    return d


def test_284_report_header_uses_build_time_and_the_report_shows_its_own_date():
    pages, _f, _o = _reports_site([_report()])
    pg = pages["reports/2026-11/index.html"]
    assert '<b>Updated <time datetime="2026-12-21T07:31Z" title="UTC">21 Dec 2026 07:31 UTC</time></b>' in pg
    assert '<p class="rp-pub">Published 20 December 2026, version 1</p>' in pg
    assert '<p class="rp-pub">Published 20 December 2026, version 1</p>' in pages["reports/index.html"]
    # a daily build passes its own time, not the latest report's
    import inspect
    assert "built_iso" in inspect.signature(build.write_reports).parameters
    assert "write_sitemap(write_reports(now.strftime(" in Path(build.__file__).read_text(encoding="utf-8")
    saved = build.DOCS, build.REPORTS_ENABLED
    build.DOCS, build.REPORTS_ENABLED = Path(tempfile.mkdtemp()), True
    try:
        build.write_reports("2026-12-22T08:05:41Z")
        pg = (build.DOCS / "reports" / "2026-11" / "index.html").read_text(encoding="utf-8")
    finally:
        build.DOCS, build.REPORTS_ENABLED = saved
    assert "Updated <time" in pg and "22 Dec 2026 08:05 UTC" in pg



# --- 2026-12-21: no Google News decoder; a Google News item keeps its news.google.com link -------------------------
def test_no_google_news_decoder_and_items_keep_their_google_news_link():
    src = Path(build.__file__).read_text(encoding="utf-8")
    for gone in ("batchexecute", "garturl", "_resolve_gnews_url", "resolve_gnews_urls", "GNEWS_RESOLUTION",
                 "gnews_resolution", "data-n-a-sg"):
        assert gone not in src, gone
    u = "https://news.google.com/rss/articles/CBMiABC?oc=5"
    items = [{"url": u, "title": "x"}, {"url": "https://www.fda.gov/a", "title": "y"}]
    assert build.mark_gnews_items(items) == 1
    gn, native = items
    assert gn["gnews"] is True and not gn.get("resolved_url") and build.link_url(gn) == u
    assert build.link_status(gn) == "via Google News" and build.link_status(native) == "direct"
    assert build._via_gnews_html(gn) == ' <span class="viagn-q">(via Google News)</span>'
    assert not build.featured_link_ok(gn) and build.featured_link_ok(native)
    assert "unresolved via Google News" not in src and "decoded publisher" not in src and "decoded article" not in src
    import validate_build as vb
    assert "E12_gnews_prevalence" in Path(vb.__file__).read_text(encoding="utf-8")



def test_third_party_actions_are_pinned_to_a_commit_sha_with_the_version_in_a_comment():
    import re as _re
    found = 0
    for wf in sorted((_ROOT / ".github" / "workflows").glob("*.yml")):
        for line in wf.read_text(encoding="utf-8").splitlines():
            m = _re.search(r"uses:\s*([\w.-]+)/([\w./-]+)@(\S+)(.*)", line)
            if not m or m.group(1) in ("actions", "github"):
                continue
            found += 1
            assert _re.fullmatch(r"[0-9a-f]{40}", m.group(3)), (wf.name, line)
            assert _re.search(r"#\s*v\d+\.\d+\.\d+", m.group(4)), (wf.name, line)
    assert found >= 2



def test_licence_line_in_readme_about_and_license_data():
    line = ("Code: MIT. Data, reports and classifications: CC BY 4.0. Third-party titles and links remain \u00a9 their "
            "publishers.")
    assert build.LICENCE_LINE == line
    assert line in (_ROOT / "README.md").read_text(encoding="utf-8")
    data = (_ROOT / "LICENSE-DATA").read_text(encoding="utf-8")
    assert line in data and "https://creativecommons.org/licenses/by/4.0/" in data
    assert "MIT License" in (_ROOT / "LICENSE").read_text(encoding="utf-8")
    written, static, pages, docs = _written_docs()
    about = pages["docs/about.html"] if "docs/about.html" in pages else next(v for k, v in pages.items() if k.endswith("about.html"))
    sec = about.split('id="licence"', 1)[1].split("</section>", 1)[0]
    assert html_mod.escape(line) in sec or line in sec
    assert "LICENSE-DATA" in sec and "LICENSE" in sec
    # the reports' cite block is unchanged
    import reports
    assert "CC BY" not in reports.cite({"month": "2026-11", "version": "1", "published": "2026-12-21", "taxonomy": "2.84"})



# --- 2.85: materials science or sensor engineering with no health use is not published ----------------------------
def test_285_materials_science_without_health_use_is_adjacent_in_every_gated_domain():
    cui = ("Fabrication of CuI/Ti3C2Tx Mott-Schottky Junctions via Interface Engineering for High-Performance NO2 Sensing "
           "and Humidity Algorithm Compensation.")
    abstract = ("In the fields of environmental monitoring, industrial safety, and human health protection, there is a "
                "growing need for NO2 sensors. We introduce a machine learning-assisted humidity compensation strategy.")
    base = {"title": cui, "source": "PubMed", "url": "https://pubmed.ncbi.nlm.nih.gov/43218272/", "summary": abstract,
            "_text": abstract}
    for layer in ("clinical", "heor", "research", "industry"):
        assert build.adjacent_reason(dict(base, layer=layer)) == build.MATERIALS_WITHOUT_HEALTH, layer
    assert build.adjacent_reason(dict(base, layer="clinical"), title_only=True) == build.MATERIALS_WITHOUT_HEALTH
    for layer in ("regulation", "access"):
        assert build.adjacent_reason(dict(base, layer=layer)) != build.MATERIALS_WITHOUT_HEALTH, layer
    # a health use in the title keeps the item
    for t in ("MXene-based wearable sweat sensor with machine learning for glucose monitoring",
              "Graphene field-effect transistor biosensor with deep learning detects SARS-CoV-2",
              "Breath analysis gas sensor array with machine learning for lung cancer screening",
              "Machine learning for perovskite X-ray detectors in medical imaging",
              "A Biomarker Signature from Erythrocyte Extracellular Vesicles Distinguishes Parkinson's Disease.",
              # a health use with no health term, and a health term with no listed use
              "Fabrication of an MXene nanocomposite sweat sensor for lactate monitoring",
              "Gas sensor array for exhaled NH3 with machine learning",
              "Fabrication of perovskite thin films for cancer treatment with machine learning"):
        assert build.adjacent_reason(dict(base, title=t, layer="clinical")) == "", t
    assert "materials science or sensor engineering with no health use" in build.SCOPE_NOTE



# --- 2.86: AI methods named without "AI"; Clinical evidence is human health only ----------------------------------
_CARE = "We followed 400 patients in routine care and report diagnosis, treatment and quality of life. " * 4
_M286 = ("retrieval-augmented generation", "a RAG pipeline", "a Swin Transformer", "a transformer encoder", "neural ODEs",
         "multi-task learning", "a mixture of experts", "vision-language pretraining", "visual question answering",
         "a diffusion model", "YOLOv8", "the Segment Anything Model", "flow matching", "a re-ranker", "prompt engineering",
         "an information bottleneck", "multiple-instance learning", "weakly supervised labels",
         "multimodal learning", "distributionally robust learning", "belief-state learning",
         "cross-attention", "a tabular generator", "neuromorphic computing")


def test_286_methods_named_without_ai_are_a_technology_signal_in_the_gate_and_the_featured_title():
    for m in _M286:
        for layer in ("clinical", "heor"):
            assert build.adjacent_reason(_gate_item("Outcomes in routine care", layer, _CARE + f"We used {m}.")) == "", (layer, m)
        assert build.featured_title_has_ai({"title": f"Outcomes of care with {m}"}), m
    # a named network counts in the title only, and case-sensitively
    net = _gate_item("CardioNet for heart failure in routine care", "clinical", _CARE)
    assert build.adjacent_reason(net) == "" and build.featured_title_has_ai(net)
    assert build.adjacent_reason(_gate_item("Heart failure in routine care", "clinical", _CARE + "See CardioNet.")) == "health without AI"
    for t in ("RAG complex deficiency in newborns", "Drift diffusion model of choice in patients", "Bass diffusion model of drug uptake",
              "Multimodal learning for nursing students", "Records from PhysioNet in heart failure", "A safety net for patients"):
        assert build.adjacent_reason(_gate_item(t, "clinical", _CARE)) == "health without AI", t
        assert not build.featured_title_has_ai({"title": t}), t


def test_286_a_clinical_item_about_plants_animals_or_industry_is_not_human_health():
    out = ("MLA-YOLO11n: a tomato disease detection model with adaptive weighted loss and multi-scale feature fusion",
           "Wearable automated cough detection in horses with chronic cough: model development and validation",
           "Machine learning in veterinary medicine", "Deep learning for canine heart disease screening",
           "Deep learning for plant disease detection", "Machine learning forecasts of oil spills and health",
           "Machine learning for a waste-to-energy plant", "Deep learning based ultrasonic nondestructive testing: a review",
           "Nonlinear response of vegetation to climate change and human activities: machine learning and environmental health")
    for t in out:
        assert build.adjacent_reason(_gate_item(t, "clinical", _CARE)) == build.NOT_HUMAN_HEALTH, t
        assert build.adjacent_reason(_gate_item(t, "clinical", "")) == build.NOT_HUMAN_HEALTH, t      # read from the title
        assert build.adjacent_reason(_gate_item(t, "clinical"), title_only=True) == build.NOT_HUMAN_HEALTH, t
        assert build.adjacent_reason(_gate_item(t, "regulation", _CARE)) == "", t
    for t in ("Machine learning for wheat allergy", "Deep learning for zoonotic infection in cattle",
              "Robot dog and AI for older people", "Deep learning for maxillary canine impaction",
              "AI triage of patients exposed to oil spills", "AI and therapy dogs in dementia",
              "RICE score and machine learning in cardiology", "Multi-crop deep learning for lung nodules"):
        assert build.adjacent_reason(_gate_item(t, "clinical", _CARE)) == "", t


def test_286_a_clinical_item_needs_a_health_term_once_its_abstract_is_held():
    plain = "We trained a machine learning model on video of university players and compared their skill scores over a term. " * 3
    t = "AI-enhanced video feedback for badminton skill training"
    assert build.adjacent_reason(_gate_item(t, "clinical", plain)) == "AI without health"
    # a health term anywhere the gate reads keeps it, the added terms included
    for term in ("patients", "vaccination", "immunisation", "sleep", "polysomnography", "smoking", "cigarettes", "vaping", "nicotine",
                 "tobacco", "opioid", "substance use", "cannabis", "cognitive impairment", "knee pain", "well-being",
                 "emotional support", "osteoarthritis", "asthma", "COPD", "obesity", "pregnancy", "fractures", "epilepsy",
                 "seizures", "autism", "Parkinson", "Alzheimer", "migraine", "hypertension", "mortality", "symptoms"):
        assert build.adjacent_reason(_gate_item(t, "clinical", plain + term)) == "", term
        assert build.adjacent_reason(_gate_item(t, "clinical", plain, keywords=[term])) == "", term
    # no abstract, no judgement: a journal item, and an item read from its title and short summary
    assert build.adjacent_reason(_gate_item(t, "clinical", "")) == ""
    page = dict(_gate_item(t, "clinical", "", url="https://example.org/a", source="Some Society"), summary="A good practices report.")
    assert build.relevance_basis(page) == "title and short summary" and build.adjacent_reason(page) == ""


def test_286_the_scope_note_and_gold_rows():
    import json
    assert "Clinical evidence is human health only" in build.SCOPE_NOTE and "veterinary included" in build.SCOPE_NOTE
    rows = [r for r in json.loads((_ROOT / "classification_gold.json").read_text(encoding="utf-8"))["items"]
            if r.get("case") == "2.86"]
    out = [r for r in rows if r["expect_stage"] == "(excluded)"]
    kept = [r for r in rows if r["expect_stage"] == "clinical"]
    assert len(out) == 2 and len(kept) == 2 and len(rows) == 4
    stage = lambda r: build.classify_for_eval({k: r[k] for k in ("title", "source", "url", "declared_layer", "gnews")})["stage"]
    assert {stage(r) for r in rows} == {"clinical"}
    assert all(build.is_non_human_subject(r["title"]) for r in out)
    # one kept row is AI by its title's method only; the other has no abstract
    assert sorted(bool(r.get("summary_terms")) for r in kept) == [False, True]


# --- 2026-12-21: footer licence, featured eligibility (AI term in the title), "kept private" wording ----------------
def test_footer_licence_on_every_page_including_reports():
    want_site = ('Code: <a href="https://github.com/asarmah123/ai-health-evidence-monitor/blob/main/LICENSE" rel="noopener">'
                 'MIT</a> \u00b7 Data: <a href="https://github.com/asarmah123/ai-health-evidence-monitor/blob/main/LICENSE-DATA" '
                 'rel="noopener">CC BY 4.0</a>')
    assert build.FOOTER_LICENCE_HTML == want_site
    written, static, pages, docs = _written_docs()
    html_pages = {k: v for k, v in pages.items() if k.endswith(".html")}
    assert len(html_pages) >= 7
    for name, pg in html_pages.items():
        foot = pg.split('<footer class="pagefoot">', 1)[1]
        assert want_site in foot, name
        assert "MIT licence" not in foot, name
    pages_r, _f, _o = _reports_site([_report(), _report("2026-10")])
    for name, pg in pages_r.items():
        if name.endswith(".html"):
            assert want_site in pg.split('<footer class="pagefoot">', 1)[1], name


def test_featured_clinical_and_research_need_an_ai_term_in_the_title():
    assert build.FEATURED_AI_TITLE_LAYERS == ("clinical", "research")
    bio = _feat_item("bio", 1, layer="clinical", source="PubMed", url="https://pubmed.ncbi.nlm.nih.gov/43217996/",
                     stype="Journal / evidence", record_status="journal-indexed article", study_design="real_world",
                     _text="Machine learning and bioinformatics pipelines prioritised candidate biomarkers.",
                     title="Bioinformatics-driven biomarker discovery in colorectal cancer: from computational "
                           "candidates to clinical evidence.")
    nxt = _feat_item("nxt", 2, layer="clinical", source="PubMed", url="https://pubmed.ncbi.nlm.nih.gov/1/",
                     stype="Journal / evidence", record_status="journal-indexed article", study_design="rct",
                     _text="A deep learning system detected polyps during colonoscopy.",
                     title="Deep learning for colorectal polyp detection: a randomised trial")
    reg = _feat_item("reg", 1, stype="Regulator", url="https://regulator.example/x", title="Regulator authorises AI tool")
    assert not build.featured_title_has_ai(bio) and build.featured_title_has_ai(nxt)
    clin = lambda pool: [s["item"]["id"] for s in _slots(pool) if s["label"] == "Clinical evidence"]
    assert clin([bio, nxt, reg]) == ["nxt"]                       # the next eligible item
    assert clin([bio, reg]) == []                                 # or the slot is omitted
    # other slots are unchanged: a Regulatory or Market access item needs no AI term in its title
    assert [s["item"]["id"] for s in _slots([dict(reg, title="Regulator authorises software"), nxt])
            if s["label"] == "Regulatory"] == ["reg"]
    for t in ("Machine-learning triage in the ED", "An LLM for discharge letters", "Convolutional networks for CT",
              "Computer-aided detection of polyps", "A predictive algorithm for sepsis"):
        assert build.featured_title_has_ai({"title": t}), t
    assert ("Clinical evidence and Research: only an item whose title names AI or an AI method "
            "(the relevance check\u2019s vocabulary).") in build.FEATURED_RULE_LINE


def test_source_list_wording_is_kept_private_everywhere():
    line = "Representative examples are shown; the full source list and query strings are kept private."
    assert build.SOURCE_LIST_LINE == line
    for name in ("README.md", "SOURCES.md", "build.py", "validate_build.py", "reports.py"):
        text = (_ROOT / name).read_text(encoding="utf-8")
        assert "maintained privately" not in text, name
    for name in ("README.md", "SOURCES.md"):
        assert line in (_ROOT / name).read_text(encoding="utf-8"), name
    written, static, pages, docs = _written_docs()
    joined = "\n".join(pages.values())
    assert "maintained privately" not in joined and joined.count(line) >= 3



def test_formal_decisions_are_defined_against_fdas_list_on_how_and_methods():
    """2026-12-22: after the FDA sentence, on 'How this report is made' and in Methods -> Limitations; the published
    month pages are unchanged."""
    import re as _re
    fda = "FDA\u2019s list of AI-enabled devices is a separate line, counted by FDA number and never added to formal decisions."
    new = ("Formal decisions are those the monitor identified in its sources as they appeared. FDA\u2019s list is FDA\u2019s "
           "own later record, so it can show more decisions than the monitor\u2019s sources reported at the time.")
    assert build.FORMAL_VS_FDA_LIST == new
    pages_r, _f, _o = _reports_site([_report(), _report("2026-10")])
    how = _re.sub(r"\s+", " ", _re.sub(r"<[^>]+>", " ", pages_r["reports/how/index.html"]))
    assert fda in how and new in how and how.index(new) > how.index(fda)
    for name, pg in pages_r.items():
        if name.endswith(".html") and not name.startswith("reports/how/"):
            assert "own later record" not in pg, name
    written, static, pages, docs = _written_docs()
    lim = pages["methods.html"].split('id="limitations"', 1)[1].split('id="questions"', 1)[0]
    lim = _re.sub(r"\s+", " ", _re.sub(r"<[^>]+>", " ", lim))
    assert fda in lim and new in lim and lim.index(new) > lim.index(fda)



def test_social_preview_uses_preview_v2_and_the_short_home_title():
    """2026-12-22: a new image path so link previews refresh; the home page title is the short name."""
    import re as _re
    docs = _ROOT / "docs"
    assert (docs / "preview.png").is_file()
    assert (docs / "preview-v2.png").read_bytes() == (docs / "preview.png").read_bytes()
    wf = (_ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
    assert "docs/preview-v2.png" in wf
    assert build.HOME_TITLE == "AI in Health \u00b7 Evidence Monitor"
    written, static, pages, _d = _written_docs()
    base = "https://asarmah123.github.io/ai-health-evidence-monitor/"
    social = {k: v for k, v in pages.items() if k.endswith(".html") and 'property="og:image"' in v}
    assert {"index.html", "evidence.html", "analysis.html", "methods.html", "about.html"} <= set(social)
    # 2026-12-23: the Coverage, Corrections and report pages too
    social["coverage.html"], social["corrections.html"] = pages["coverage.html"], pages["corrections.html"]
    rp, _f, _o = _reports_site([_report(), _report("2026-10")])
    social.update({k: v for k, v in rp.items() if k.endswith(".html")})
    assert {"reports/index.html", "reports/how/index.html", "reports/2026-11/index.html"} <= set(social)
    for name, pg in social.items():
        where = _re.search(r'<link rel="canonical" href="([^"]+)">', pg)
        where = where.group(1) if where else base + name
        assert where.startswith(base) and f'<meta property="og:url" content="{where}">' in pg, name
        assert pg.count('property="og:description"') == pg.count('name="twitter:description"') == pg.count('name="twitter:card"') == 1, name
        d = _re.search(r'<meta name="description" content="([^"]*)">', pg).group(1)
        assert f'<meta property="og:description" content="{d}">' in pg and f'<meta name="twitter:description" content="{d}">' in pg, name
        assert f'<meta property="og:image" content="{base}preview-v2.png">' in pg, name
        assert f'<meta name="twitter:image" content="{base}preview-v2.png">' in pg, name
        assert "preview.png" not in pg, name
        assert '<meta property="og:image:alt" content="AI in Health \u00b7 Evidence Monitor">' in pg, name
        t = _re.search(r"<title>([^<]*)</title>", pg).group(1)
        assert f'<meta property="og:title" content="{t}">' in pg, name
        assert f'<meta name="twitter:title" content="{t}">' in pg, name
        if name == "index.html":
            assert t == "AI in Health \u00b7 Evidence Monitor"
        else:
            assert t == build.page_title(t.split(" \u2014 ")[0]) and t.split(" \u2014 ")[0], name


if __name__ == "__main__":
    sys.exit(_run())
