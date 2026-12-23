# Classification taxonomy

*AI in Health — Clinical, Regulatory & Market Access Evidence Monitor. Taxonomy version **2.87**
(stamped in `build.json` and every export). Every label below is assigned by explicit,
deterministic rules over source, terminology and evidence signals — **no machine-learning model** —
so identical inputs always produce identical output and historical comparisons stay valid.*

Definitions are published openly and may be cited or adopted. If you disagree with a rule, open an
issue — the rules improve by being argued with.

---

## 1. Evidence stage (`stage`)

Six interconnected evidence and decision domains that technologies may encounter at different stages of development and adoption. These dimensions interact, overlap, and are not all required for every technology. Each item is assigned exactly one stage. For display only, the site groups the stages into **evidence generation** (research, clinical), **institutional assessment** (regulatory; HEOR, HTA & value), **routes to adoption** (market access: coverage, reimbursement, procurement, commissioning) and **market context** (industry). HEOR, HTA & value is shown once, under institutional assessment, because value evidence and HTA outputs are classified together.

| Stage | Question it answers | What belongs here |
|---|---|---|
| **Research & evidence** (`research`) | *Can AI do this?* | Frontier AI models, methods, benchmarks and evaluation techniques directly relevant to healthcare/biomedical AI. Generic AI with no material biomedical focus is excluded. |
| **Clinical evidence & trials** (`clinical`) | *Does it work in patients?* | Clinical studies, trials and real-world evaluations of AI performance, safety or effectiveness in healthcare. |
| **Regulatory, safety & authorisation** (`regulation`) | *What requirements, expectations and authorisations apply?* | Regulatory, safety and governance developments: regulatory guidance, AI-governance and safety expectations, and AI-enabled medical-device authorisations. Guidance and consultations are not authorisations; an authorisation is a formal regulatory determination. |
| **HEOR, HTA & value** (`heor`) | *How is the clinical, economic and broader healthcare value assessed, and how can it inform adoption and funding decisions?* | Health technology assessment, health economics, cost-effectiveness, budget impact and value frameworks. |
| **Market access, reimbursement & coverage** (`access`) | *How does it reach practice?* | Coverage decisions, reimbursement policy, procurement/commissioning and payer guidance. |
| **Industry, investment & partnerships** (`industry`) | *Who is doing business?* | Commercial strategy, investment/M&A, partnerships, product launches and enterprise adoption involving a commercial actor. |

A precision-refinement pipeline corrects boundary cases after the first-pass stage — e.g. a
News/VC/commercial item never sits in an evidence stage; a regulator/HTA body's *safe-AI-adoption*
plan routes to Regulation; a policy/opinion "review" is treated as commentary and excluded; and
out-of-scope items (pharmaceutical drug approvals, veterinary/agriculture/materials science) are dropped.
A title that is only a conference-supplement header ("Abstract Supplement: …") names no study and is dropped (2.72).
An economic evaluation (economic impact, cost-effectiveness, budget impact, cost-utility) is **HEOR**, even when it
also reports clinical outcomes (2.72).
An access item with no payment, HTA-value or industry signal goes to Regulation only when its text (or, for a body's
own feed, the feed name) carries a regulatory signal; the name of an HTA or dual-role body (NICE, CDA-AMC, G-BA, IQWiG,
PBAC, MSAC, Zorginstituut, HAS) is not such a signal. An item whose only signal is such a name is that body's news: it
goes to **HEOR & HTA** (to **Market access** when its title names payment, reimbursement or coverage), with materiality
`news_commentary` and no decision type, so it never counts as a formal HTA recommendation or any other decision (2.75).

**Procurement has two perspectives.** *Provider procurement* — a hospital, health system or national purchaser decides to buy or implement a technology, or runs a tender — is **Market access** (materiality `adoption_procurement` when published by the purchasing body's own channel, 2.64). *Vendor-side commercial activity* — a company wins a contract, signs a distribution agreement or announces a partnership — is **Industry**.

---

## 2. Evidence type (`evidence_type`)

The kind of item, from NLM publication type (most reliable, PubMed only), then preprint provenance,
then study-design / regulatory / commercial signals.

- **Study / evidence:** `Journal study` · `Preprint` (arXiv/medRxiv/bioRxiv provenance only) · `Review` · `Systematic review` · `Meta-analysis` · `RCT` · `Trial registry` · `Real-world evidence` · `Study protocol`
- **Value / HEOR:** `Economic evaluation` · `HEOR / value` · `HTA report` · `HTA perspective` · `Value framework` · `Budget impact` · `Methodology`
- **Regulatory:** `Regulatory authorisation` · `Reported authorisation (unconfirmed)` (2.76) · `Regulatory guidance` · `Regulatory programme` · `Rule / legislation` · `Enforcement / safety` · `Consultation / policy` · `AI governance`
- **Access:** `Payment policy` · `Coverage determination` · `Coding` · `Coverage or payment (unspecified)` (2.76; was `Payment / coverage`) · `Market access`
- **Professional bodies:** `Professional-body guidance` (2.76)
- **Industry:** `Deployment` · `Product launch` · `Partnership` · `Executive move` · `Acquisition` · `Funding round` · `Company strategy` · `Industry news` · `Industry analysis`
- **Cross-cutting:** `News` · `Legal / litigation` · `Commentary` (commentary is excluded from the feed)

*Type rules of note:* `Executive move` requires a genuine appointment/departure (not a C-suite title
in an interview); a journal-published paper is a `Journal study`, never a `Preprint`. `Regulatory authorisation`
means a granted authorisation; an authorisation that is proposed, sought, planned, drafted, consulted on or applied for
is `Consultation / policy` (2.72), and a news report of it stays news commentary. At a regulator's own channel, formal-decision
materiality is for granted authorisations and decisions: a call for applications or a service, tool or portal notice
decides nothing (2.73). FDA's own 510(k), De Novo or PMA record is always an authorisation, whatever words the device's name
holds (2026-12-20).

*2.76 rules.*

1. **Reported is not confirmed.** An item that is not from the deciding body's own channel cannot carry a decision type
   or a decision evidence type. A granted authorisation read anywhere but at a regulator's own channel (source type
   Regulator) is `Reported authorisation (unconfirmed)`; an access item from the press, a news search or any other
   publisher has an empty `decision_type` (only a regulator or an HTA body / payer channel carries one). Materiality
   is unchanged: it already required the body's own channel.
2. **Payment is not coverage.** `Payment / coverage` is split by what the item records: `Payment policy` (a payment
   rule or fee schedule, a payment rate or payment classification, separate or add-on payment), `Coverage
   determination` (a national or local coverage determination, a coverage decision), `Coding` (a code assignment),
   else `Coverage or payment (unspecified)`. A provision of an official payer rule document is typed from the rule's
   title and its own. Figure A6 shows the split.
3. **Parent document.** The provisions of one official instrument carry it: `parent_doc` (its title) and
   `parent_doc_id` (the Federal Register document number where the item's own link carries one, else the document
   id). Evidence and the Briefing read "1 of 4 provisions in …"; Figures A6 and A7 note "N developments from M
   documents". Each provision remains a development.
4. **Professional bodies** (the AMA, specialty societies and colleges) issuing guidance, principles, a policy, a
   statement or a framework: `Professional-body guidance`. Never a regulator in Figure A4 and never a regulatory
   decision (materiality `news_commentary` when the trade press reports it, else `other`).
5. **Economic content.** A title naming a cost model, cost-effectiveness, cost-utility, budget impact or resource use
   puts a clinical or research item in HEOR & HTA, typed `Economic evaluation` (`Budget impact` keeps its own type),
   or `Methodology` when the title is about a method (method, framework, estimation, forecasting, prediction). Never
   Clinical evidence.
6. **Trial registrations** (`Trial registry`) are stored with maturity label `Trial registration` (level 2, as
   before) and shown as "Trial registration, no results": their own bar in Figure A2, never under a study design.

*2.77 rules.*

1. **Decision type at the deciding body's own channel.** An item from the deciding body's own channel carries a real
   decision type from what it records: an official payment provision (`Payment policy` evidence type) → `Payment
   policy`; a coverage determination → `Coverage`; a code assignment → `Payment / coding`; a granted authorisation read
   at a regulator's own channel (Regulatory stage) → `Authorisation`; an HTA body's own assessment report (HEOR & HTA
   stage, source type HTA / payer) → `HTA recommendation`. Never `Unknown` when the rule family is identified. Reported
   elsewhere, the decision type stays empty (2.76). Materiality is unchanged: `Payment policy` counts as a coverage or
   payment change, as its evidence type already did.
2. **Study design** (`study_design`, `design_source`, `design_tags`). Clinical evidence and Research items only;
   every other domain exports `not applicable` and shows no design label (HEOR & HTA items show their subtype
   instead), so "Design not stated" never appears outside those two domains. Precedence: the publication type indexed with a
   journal article (PubMed, already in the fetched metadata) > title and metadata rules > `not_stated` ("Design not
   stated in title or summary"). Values: `rct` · `prospective` · `retrospective` · `diagnostic_accuracy` ·
   `external_validation` · `real_world` · `systematic_review` · `meta_analysis` · `economic_evaluation` · `preprint` ·
   `trial_registration`. `design_source` is `pubtype`, `title rule` or `none`. An item fitting two designs has a primary
   design and secondary tags (for example a meta-analysis tagged systematic review, an RCT preprint tagged rct). A
   preprint and a trial registration are read from their provenance first. An observational publication type reads
   prospective or retrospective when the title says so, else real-world. A protocol is prospective only when its title
   names no design. Items that are not studies (commentary, HTA reports, value frameworks, methods papers, market
   access, legal, guidance) have no design. Figure A2 and the Evidence "Design" filter use the study design; the stored
   maturity level (`evidence_maturity`) and the history row keep their 2.74 values.
3. **HEOR & HTA subtype** (`heor_subtype`, HEOR & HTA stage only): `Cost-effectiveness / cost-utility` ·
   `Cost-consequence / budget impact` · `Resource use / RWE` · `Methodology` (including AI-assisted evidence
   synthesis) · `HTA output` (an assessment or recommendation from the HTA body's own channel only) · `HTA-body news` ·
   `Other / not identified`. First rule that applies: an HTA body's news (2.75) → HTA-body news; an assessment, appraisal or
   recommendation at the HTA body's own channel → HTA output; a methods title → Methodology; then cost-effectiveness,
   then budget impact or costs, then resource use or real-world data. A Methodology item is about methods, never
   evidence that a product is cost-effective. Analysis shows the split under HEOR & HTA (a table); Evidence has a
   subtype filter.

*2.78 rules.*

1. **Study design and record status are separate.** `study_design` keeps the design only: `rct` · `prospective` ·
   `retrospective` · `diagnostic_accuracy` · `external_validation` · `real_world` · `systematic_review` ·
   `meta_analysis` · `economic_evaluation`; `not_stated` ("Design not stated in title or summary"). `preprint` and
   `trial_registration` are no longer designs: a preprint or a trial registration is read like any other study and
   keeps its own design where one is identified (a preprinted retrospective study is `retrospective`; a registration
   titled as a randomised trial is `rct`). Supersedes 2.76 rule 6 and the provenance-first step of 2.77 rule 2.
2. **Record status** (`record_status`, every item): `peer-reviewed article` · `preprint` · `trial registry record` ·
   `conference abstract` · `other`. First rule that applies: a trial registry → trial registry record; a preprint
   server, or the publication type Preprint → preprint; outside a journal or bibliographic database → other; indexed
   as a congress or meeting abstract, or titled as an abstract supplement or proceedings → conference abstract;
   indexed or titled as an editorial, comment, letter, news item, erratum, correction or retraction notice, or typed
   commentary → other; otherwise peer-reviewed article. The rules do not check a journal's review process. Figure A2
   has two parts, study design (where identified) and record status; an item card shows the record status of a
   preprint, a registration or a conference abstract next to its design.
3. **Evidence maturity 0** (`Discovery`, a preprint) records publication status (not yet peer-reviewed), not the
   research value of the work. The stored levels are unchanged.

*2.79 rules.*

1. **Journal-indexed article.** The record status for a journal or bibliographic-database article is
   `journal-indexed article`, displayed "Journal-indexed article": indexed as a journal article in a bibliographic database;
   peer-review status is not independently verified. It was `peer-reviewed article` in 2.78. The rule that assigns it
   is unchanged (2.78 rule 2), and no other facet changes.

*2.80 rules.*

1. **Relevance gate.** A Research or Industry item is `Adjacent AI` when it is *health without AI* (no AI term
   (including predictive analytics) or AI method in its title or summary, and not from an AI-native source; digital
   health without an AI term, such as an app, a wearable, telehealth or "digital health", is not a technology signal,
   except a named digital-health pathway: DiGA, digital therapeutics, PECAN, FDA's TEMPO pilot; removed in 2.83), *AI without health*
   (no health term; health-operations terms such as revenue cycle, EHR, care coordination, clinician, patient,
   provider and payer, named EHR vendors and health-AI organisations, and the clinical areas, anatomy and diseases
   the clinical-focus figure reads, such as cardiac, myocardial, tumour, stroke or sepsis, count as health), or
   *basic biology* (a title about proteins, genes, cells or molecules with no health term in the title). Adjacent AI
   is not published: it is in no page, count, featured slot, RSS feed or export, and stays in the private detection
   log. A Clinical, Regulatory, HEOR & HTA or Market-access item is health by its domain and is never Adjacent AI. A
   Research or Industry item with both signals and no more specific relevance is `Direct clinical` (Research) or
   `Healthcare operations` (Industry). The gold grader reads each row's summary terms; a row that stores none is graded
   on the basic-biology test only, because the absence of a term cannot be read from a title alone.
2. **Geography keys are whole tokens.** A key matches only with a non-alphanumeric character before it and, after an
   optional demonym ending (-n, -ese, -ian, -an, -i), after it: "EMA" no longer matches the end of a drug name
   ("CagriSema"), "G-BA" no longer matches "learning-based", "NECA" no longer matches "AstraZeneca", "Elevance" no
   longer matches "relevance"; "Korean", "Japanese" and "Indian" still place an item.
3. **Vendor press.** An item carried by a press-release wire (the feed name, the publisher a news search names, or the
   link host) is excluded in every domain unless its title names a public, academic or professional issuer. A
   regulator approval reported only in such a release is excluded, not kept as a reported authorisation (unconfirmed).
   (Since 2.58 only coverage and regulatory claims were excluded, and only by feed name.)
   **Investor content** is excluded in every domain too, read from the title: stocks to buy or watch, stocks for a
   year, "best" or numbered stock lists, buy / sell ratings, stock price targets, and lists of two or more exchange
   tickers. A report that only mentions a company's share price or one ticker stays, and supplies ("vaccine stocks")
   are not shares.
   **Round-ups.** A journal-indexed article is never a news round-up, whatever its title: a journal's review column
   ("A round-up of developments in real-world evidence…") keeps its domain instead of moving to Industry.
4. **Ranking.** A trial registration −1 (was +1 "Registered trial", so −2 net); a news item or web page about education or
   training only −1. At equal score an official formal decision (formal materiality at the deciding body's own channel)
   ranks first and a trial registration or a preprint last, in Top updates, the RSS feeds, the featured slots and the
   Evidence importance sort. The Clinical evidence featured slot prefers, within its window, a journal-indexed
   article, then a preprint, then a trial registration.

*2.81 rules.*

1. **Event and webinar listings** are excluded in every domain, read from the title: a virtual event, a webinar, an event
   named as the title ("… Conference: <topic>", "… Forum 2026"), an announced or hosted conference or summit,
   "register now", "join us", "save the date". A report from an event (takeaways, "at …", what was said) is not a
   listing, nor is a journal article, preprint or trial record about one.
2. **Relevance gate in Clinical evidence and HEOR & HTA.** These items now need the technology signal of 2.80 rule 1 too:
   an AI term, an AI method or a named digital-health pathway; without it they are `Adjacent AI` (health without AI) and
   are not published. Exception, in either domain: a methods paper on how digital health technologies are valued, assessed
   or reimbursed (the title names the technologies, the value question and a method); an economic evaluation of one
   digital product is not a methods paper. Regulatory and Market-access items are still not gated. (2.83: the pathway
   signal and the methods-paper exception are removed; see the 2.83 rules.)
3. **Which text the gate reads.** Title, full abstract and indexed keywords where available; for a trial registration the
   official title, summary, detailed description, conditions, keywords, interventions and arms. Every other facet
   reads the title and metadata with the short display summary. A journal, preprint or registry item in Clinical
   evidence or HEOR & HTA whose abstract or description the build does not hold is **not judged** and stays:
   `relevance_basis` is `title only — not gated`.
4. **AI terms.** Added: classifier(s), semi-supervised, automated sleep staging or scoring.

*2.82 rule.*

1. **NICE.** The HTA body is matched only as the uppercase whole word "NICE" (including "NICE's") or as "National Institute
   for Health and Care Excellence". The ordinary word ("nice", "Nice") never names it, nor does the software company:
   NiCE, NICE Ltd, NICE CXone, or a text about contact centres, customer experience or the company's stock. This holds in
   every rule that reads the name (relevance, domain, jurisdiction, body, payer type, topic, ranking). A news-search item
   is NICE's only when its own title or summary names the body, not because a search for NICE found it.

*2.83 rules.*

1. **Digital health needs an AI term.** A named digital-health pathway (DiGA, digital therapeutics, PECAN, FDA's TEMPO
   pilot) is no longer a technology signal, and the methods-paper exception of 2.81 rule 2 is removed. A Research,
   Clinical evidence, HEOR & HTA or Industry item about digital health is published only with an AI term, an AI method
   or an AI-native source; without one it is `Adjacent AI` (health without AI).
2. **Digital therapeutics and DiGA in every domain.** An item whose title is about a digital therapeutic or DiGA
   (digital therapeutic, prescription digital therapeutic, DTx, DiGA, digital health application) and whose text has no
   AI term is `Adjacent AI` (digital therapeutic without AI) and is not published, in every domain, Regulation and
   Market access included. A DiGA or digital therapeutic named only in the text is not this rule. A journal, preprint
   or registry item whose abstract the build does not hold is still not judged on its title (2.81 rule 3).
3. **Why.** The classification audit of 21 December 2026 found non-AI digital health items in scope.

*2.84 rules.*

1. **Press-release distribution sites.** A release carried by a press-release distribution site (openPR, EIN
   Presswire, PRWeb, Newswire, PRLog, Pressat, IssueWire, 24-7 Press Release), read from the publisher's name or the
   site's address and never from the title, is treated as a wire release: a company's own release is not published in
   any domain.
2. **Market-research releases.** A title about a market's size, share, outlook, forecast, research, trends or growth,
   a CAGR, or an outlook or forecast over a span of years ("Outlook 2026 to 2035") is not published in any domain.
   "Market access" is not a market report.
3. **Abstract lookup.** A journal or preprint item that arrives with its title only is looked up by its DOI: Crossref's
   abstract, then PubMed by DOI, then the article page's own description (only when it reads as this article's). The
   lookup is polite (one request a second, the monitor's own User-Agent) and cached by DOI; a failure leaves the item
   as it was. The relevance gate then reads the abstract, and `relevance_basis` records `abstract via Crossref`,
   `abstract via PubMed` or `abstract via publisher`. An item still without one stays (`title only — not gated`).
4. **Learning methods.** Graph learning, graph neural networks, transfer learning, representation learning,
   self-supervised and contrastive learning are a technology signal.
5. **Ranking.** An item whose relevance was read from its title only ranks one point lower, so Briefing Latest and
   Featured prefer items confirmed from their text.

*2.85 rules.*

1. **Materials science without health use.** A title about materials science, chemistry or sensor engineering
   (fabrication, heterojunctions, MXenes, nanocomposites, thin films, perovskites, catalysts, batteries, gas sensing)
   with no health term and no health use (a biosensor, a body fluid, a wearable, an implant, imaging) is `Adjacent AI`
   ("materials science without health use") and is not published, in every domain but Regulation and Market access.
   It is read from the title: boilerplate in an abstract ("human health protection") is not a health use.

*2.86 rules.*

1. **AI methods named without "AI".** Named methods are a technology signal in the relevance gate and in the featured-title
   check: retrieval-augmented generation (RAG), transformer variants, neural ODEs, multi-task learning, mixture of
   experts, vision-language models, visual question answering, diffusion models, YOLO, Segment Anything, flow matching,
   re-rankers, prompt engineering, information bottleneck, multiple-instance, weakly supervised, multimodal, robust and
   belief-state learning, attention mechanisms, tabular generators and neuromorphic computing. In the title only, a
   named network ("...Net") counts too; dataset names (ImageNet, PhysioNet) do not.
2. **Human health only.** A Clinical evidence title about plants, animals (veterinary included), ecosystems, energy or
   industrial testing is `Adjacent AI` ("not human health") and is not published, unless the title also names patients,
   clinics, cancer, surgery, therapy or similar. "Disease", "health" and "screening" alone do not make it human.
3. **A health term.** A Clinical evidence item with no health term in its title, abstract, registry record or keywords is
   `Adjacent AI` (AI without health) and is not published. It is judged only when the build holds the abstract or
   registry record: an item without one stays.

*2.87 rules.*

1. **One AI vocabulary.** The intake filter, the relevance gate and the featured-title check read the same list of AI
   terms and methods. An item whose title names only a method ("mixture of experts", "neural ODE", "vision-language
   model") now passes intake. Intake also keeps items with a digital-health term; the relevance gate then judges them.
2. **"Agent" needs a context.** "Agent" alone is no longer an AI term, because it most often names a drug or a contrast
   agent. "AI agent", "conversational agent", "autonomous agent", "computer-use agent", "agent-to-agent" and "multi-agent
   system" are.
3. **Abstracts without a DOI.** A journal or preprint item that arrives with its title only and has no DOI in its link is
   looked up by the DOI of its PubMed record, else on PubMed by its number or its exact title (one record must have that
   title). The relevance gate then reads the abstract. A lookup that finds nothing leaves the item as it was.

---

## 3. Evidence strength (`evidence_strength`)

How much weight the item's content carries.

`Primary evidence` · `Secondary evidence` · `Policy signal` · `Market signal` · `Commentary`

---

## 4. Facets

| Facet | Values |
|---|---|
| **Relevance basis** (`relevance_basis`, export only; 2.81) | `abstract via Crossref` · `abstract via PubMed` · `abstract via publisher` (2.84) · `title, full abstract and keywords` · `title and registry record` · `title and short summary` · `title only — not gated` · `AI-only source` · `not applied in this domain` |
| **Healthcare relevance** (`healthcare_relevance`; 2.80) | `Direct clinical` · `Healthcare operations` · `Biomedical research` · `Adjacent AI` (not published since 2.80) · `General AI` |
| **AI modality** (`ai_modality`) | `Imaging AI` · `Generative AI / LLM` · `Clinical decision support` · `Digital therapeutic` · `Predictive ML` · `Remote monitoring` · `Robotics` · `Drug discovery AI` |
| **Evidence maturity** (`evidence_maturity`) | `Discovery` → `Retrospective` → `Prospective` → `Randomised` → `Real-world` → `Synthesis` → `Economic model` → `HTA` → `Value evidence`; `Not stated` (2.74); `Trial registration` (2.76) (stored labels; displayed wording below) |
| **Study design** (`study_design`, 2.77; 2.78) | `rct` · `prospective` · `retrospective` · `diagnostic_accuracy` · `external_validation` · `real_world` · `systematic_review` · `meta_analysis` · `economic_evaluation`; `not_stated`; `not applicable` (other domains); with `design_source` (`pubtype` · `title rule` · `none`) and `design_tags` |
| **Record status** (`record_status`, 2.78; 2.79) | `journal-indexed article` · `preprint` · `trial registry record` · `conference abstract` · `other` |
| **HEOR & HTA subtype** (`heor_subtype`, 2.77) | `Cost-effectiveness / cost-utility` · `Cost-consequence / budget impact` · `Resource use / RWE` · `Methodology` · `HTA output` · `HTA-body news` · `Other / not identified` |
| **Materiality** (`materiality`, 2.63; rule 2.64; 2.67) | `formal_regulatory_decision` · `formal_hta_recommendation` · `coverage_or_payment_change` · `proposed_decision` · `adoption_procurement` · `new_evidence` · `news_commentary` · `other` |

Since 2.74 a study whose title and summary name no design is stored as `Not stated` (value `not_stated`), no longer
as the default `Retrospective`; a study that says retrospective keeps `Retrospective`. The CSV / JSON column
`evidence_maturity` holds the level (0 to 4) and `not_stated` for these studies; the classification history and the
build history (clinical evidence by design) use the same value. `Not stated` is displayed as "Design not
stated in title or summary": no design the rules recognise in the title, the short summary or the indexed publication
type, which does not mean the study states none.
`Discovery` (maturity 0, a preprint server's item) is publication status, not research value; since 2.78 the record
status says it ("Preprint (not peer-reviewed)"). The Evidence filter, the item label and the study-design breakdown
use the same displayed label.

Facets are automated triage signals, not authoritative determinations, and may contain errors.

**Materiality** (shown on the site as "Item type"; the export column keeps its name) says what kind of event an item reports. It is derived only from the stage, source type (body role), evidence type and decision type, first rule that applies: opinion (Commentary, HTA perspective) → `news_commentary`; a consultation or proposal (evidence type Consultation / policy, e.g. a PROPOSED CMS rule or a regulator's own consultation) read at a regulator's or HTA / payer body's own source → `proposed_decision` (2.67; reported by the press, a news search or another publisher it is `news_commentary`, 2.68), never a decision; a coverage or payment change (decision type Coverage or Payment / coding, or evidence type Payment / coverage) read at a regulator's or HTA / payer body's own source → `coverage_or_payment_change`; an HTA recommendation or HTA report read at an HTA / payer source → `formal_hta_recommendation`; procurement, a funding programme or a deployment read at a regulator's or HTA / payer body's own source → `adoption_procurement` (since 2.64, commentary about payment or deployment from the press, a news search or other publishers is `news_commentary`); a regulatory authorisation, guidance, rule / legislation or enforcement / safety action read at a regulator's own source → `formal_regulatory_decision` (the same event reported by the press is `news_commentary`; since 2.69, regulator strategy documents and commission / advisory reports are `other`, conference or agenda news is `news_commentary`, and medicines notices with no AI or software signal are `other`); a study, trial, review, economic evaluation or a paper about HTA → `new_evidence`; news and company events → `news_commentary`; anything else (programmes, governance) → `other`. It is not a verdict on an item's impact.

---

## 5. Jurisdiction (`country`, `region`)

Country read from structured metadata (a trial's location, a regulator's jurisdiction) or a
distinctive body/geography term — never inferred from a news query's target country or from the publisher's
location, and never from a key inside a longer word (2.80: "EMA" is not the end of "CagriSema"). An item with neither is "not specified" in the exports and is counted as "Not specified" in the regions
figure (A8). Country maps to a macro-region:

**North America · Europe · Asia-Pacific · Latin America · Middle East & Africa**

---

## 6. Body role

Named bodies are split by their function (2.71): **regulator** (determines whether a regulated technology can be marketed for its intended use) · **HTA body** (assesses value; its recommendations inform decisions) · **payer / health system** (decides coverage, funding and purchasing) · **professional society** (sets standards, no binding
decision).

| Role | Bodies (* = both assessment and decision functions) |
|---|---|
| Regulator | FDA, EMA, MHRA, PMDA, NMPA, TGA, MFDS, HSA, CDSCO, SFDA, SAHPRA, BfArM*, MOHAP, Swissmedic, Health Canada, Fimea, ANVISA, COFEPRIS, ANMAT |
| HTA body | NICE*, IQWiG, HAS, CADTH, PBAC, MSAC, NECA, HITAP, ACE, ICER, KCE, NCPE, HIQA, AOTMiT, RedETS, CONITEC*, Zorginstituut*, TLV*, NoMA* |
| Payer / health system | CMS, NHS England, Chuikyo, NHSA, Amgros, G-BA*, HIRA*, AIFA* |
| Professional society | ISPOR, HTAi, INAHTA, AMA (2.76) |

A body is shown under its main function. Per item, a coverage, payment or procurement change (materiality `coverage_or_payment_change` or `adoption_procurement`) counts a regulator — e.g. a DiGA directory listing — or a body with both functions as payer / health system, and an HTA recommendation (`formal_hta_recommendation`) counts a body with both functions as an HTA body. The source type of an official HTA or payer channel stays `HTA / payer` (shown as "HTA body or payer"); BfArM's own channel is typed Regulator. Ranking is unchanged. Matched by source and, for distinctive acronyms only, free text. NHS England's own channel counts as HTA / payer (England's payer / commissioner, 2.65); DHSC is
government policy (source type Other), never a formal decision. Official payer rule documents (2.66) are HTA / payer, and final decisions are kept apart from proposals: a final decision is Payment / coverage; a proposal is Consultation / policy (materiality `proposed_decision`, 2.67), never a decision. A news report of the same decision links to the official item and never leads the featured slot.

---

## 7. Clinical area

Specialty tagged by keyword: Radiology & imaging · Cardiology · Oncology · Ophthalmology ·
Pathology · Neurology · Gastroenterology · Dermatology · Mental health · Endocrine / diabetes ·
Pulmonology. "Malignant" in a non-cancer phrase (malignant arrhythmia, malignant hypertension or hyperthermia) is not
Oncology (2.72).

---

## 8. Reimbursement pathway

The access route a coverage-relevant item concerns (keyword-tagged): NTAP · CPT / coding · DiGA ·
PECAN · NICE EVA · LCD / MAC · Reimbursement (general).

Provider purchasing and reimbursement are separate mechanisms that can apply alone or together; this facet tags only items that concern a payer route.

---

## 9. Ranking & trends

- **Ranking** is additive and self-explaining — explicit signals (device authorisations,
  economic-endpoint trials, major-regulator actions, recency) sum to a score, and each item exposes
  its own "why ranked" breakdown. Ranking reflects **priority, not confidence**. A trial registration scores −1 and
  an education or training-only news item −1; at equal score an official formal decision ranks first and a trial
  registration or a preprint last (2.80).
- **Trends** compare each tracked term to its own trailing 28-day baseline, framed as **attention,
  not importance**; term counts use a leading word-boundary match so "agent" isn't inflated by "reagent".
- **Trending** ranks a term only with at least 3 mentions in the build, at least +50% vs its baseline (2026-12-19, a
  display floor; no classification change) and a baseline of at least 1 per build;
  the count, baseline and percentage are shown together, and smaller counts are listed as "low counts, not
  ranked"; the Home insights use the same floor (2.72).
- **Near-duplicates.** Reports of one story are reduced to its lead (a primary link over a Google News redirect, then
  dated, then the fullest title). An item merges only when its title shares at least 3 specific words with the lead's
  and they are 70% or more of the shorter title's specific words, or 40% or more of both titles' together. Generic words
  (real, world, AI, health, study, model, clinical, care…) do not count, an item never merges through another member,
  and two items with different document identifiers (DOI, PMID, NCT, FDA decision number, Federal Register number, arXiv id) never merge
  (2026-12-19). An FDA device record is matched by its FDA number only, never by title (2026-12-20).
- **Events.** An item joins a development only when it matches the development's lead, and never one with a different
  document identifier (2026-12-19). Items reporting the same development (the same body named, overlapping key terms, dates within ±3
  days) are grouped as one event led by the body's own item when there is one; counts show events, with items in
  brackets where they differ; nothing is dropped and exports keep every item with `cluster_id` and `cluster_lead` (yes
  for the lead report of its development; `is_primary`, the same values, is deprecated and kept for one release) (2.72).
- **Provenance (exports).** `source_role` says what kind of source an item comes from: official (a regulator, HTA body
  or payer), journal, preprint or trial registry when the item is the source's own publication, else industry press or
  other news/commentary (every item reached through Google News is one of these two). `source_ref` is the document
  identifier the item's metadata carries (DOI, PMID, NCT, Federal Register document number, official document id),
  else empty. `link_status` is direct or via Google News (the link is the Google News article link, marked "(via Google
  News)"; never the publisher's homepage; Google News links are not decoded, from 21 December 2026).
  Regulator, HTA-body and payer panels, the most-active line and the "above its recent norm" insight count events too,
  with items in brackets (2.73). The above-norm insight compares event counts only with event history, and stays off
  until 7 builds of it exist.
- **Featured.** Up to three slots (Regulatory, Market access, Clinical evidence). In Regulatory and Market access the
  highest-ranked official-channel item of the last 30 days leads; otherwise, and in Clinical evidence, the
  highest-ranked primary or official-source item of the last 72 hours, else 7 days, else a secondary report. Clinical
  evidence prefers a journal-indexed article with an identified design, then one without, then a preprint, then a
  registration. An item whose `relevance_basis` is `title only — not gated` is never featured. With fewer than two
  slots filled the section is not shown. The Regulatory
  slot takes only an item from a regulator (source type Regulator) or one that reports a formal regulatory decision
  or a proposed decision (2.75).
- **No causal or predictive claims** — the monitor reports *what changed and how unusual it is versus
  a baseline*, never *why* or *what's next*.

---

*When a classification or ranking rule changes, `TAXONOMY_VERSION` is bumped and this document is
updated. Every published build stamps the version so the past is never silently reclassified.*
