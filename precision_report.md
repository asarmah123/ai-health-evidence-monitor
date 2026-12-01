# Classification precision — 2026-12-01

## Current accuracy (fresh sample)

**72%** of items classified correctly (18/25; 95% CI 52–86%, Wilson). Pooled over every human-reviewed weekly sample; an item is correct only if the reviewer marked it `ok` (`wrong` and `ambiguous` count against).
Most recent reviewed sample: **2026-09-14**. Rule changes made after that date are not reflected until a newer sample is reviewed.

- review_template.json (reviewed 2026-09-14): ok 18 · wrong 7 · ambiguous 0

## Regression stability (gold)

> **Read this as regression stability, not current accuracy.** It measures whether the classifier
> still reproduces its own human-corrected gold (frozen + rolling) — high = *stable*, not *accurate
> on new content*. Current accuracy comes from the weekly fresh-sample review; promote it to keep the
> gold growing.

### frozen-regression — 76 items

| facet | accuracy | graded |
|---|---|---|
| stage | 100% | 76/76 |
| source_type | 100% | 76/76 |
| region | 100% | 14/14 |
| evidence_type | 100% | 76/76 |
| strength | 100% | 76/76 |
| decision_type | 100% | 5/5 |
| payer_type | 100% | 5/5 |

**Per-class stage (precision / recall · n):**
- `(excluded)` — P 100% / R 100% · n=1
- `access` — P 100% / R 100% · n=2
- `clinical` — P 100% / R 100% · n=24
- `heor` — P 100% / R 100% · n=4
- `industry` — P 100% / R 100% · n=29
- `regulation` — P 100% / R 100% · n=5
- `research` — P 100% / R 100% · n=11

**Per-class source_type (precision / recall · n):**
- `Industry press` — P 100% / R 100% · n=18
- `Journal / evidence` — P 100% / R 100% · n=23
- `Other` — P 100% / R 100% · n=21
- `Preprint / research` — P 100% / R 100% · n=6
- `Trial registry` — P 100% / R 100% · n=8

### rolling-live — 35 items

| facet | accuracy | graded |
|---|---|---|
| stage | 100% | 35/35 |
| source_type | 100% | 35/35 |
| region | 100% | 16/16 |
| evidence_type | 100% | 35/35 |
| strength | 100% | 35/35 |
| decision_type | 100% | 4/4 |
| payer_type | 100% | 4/4 |

**Per-class stage (precision / recall · n):**
- `(excluded)` — P 100% / R 100% · n=4
- `access` — P 100% / R 100% · n=3
- `clinical` — P 100% / R 100% · n=5
- `heor` — P 100% / R 100% · n=2
- `industry` — P 100% / R 100% · n=6
- `regulation` — P 100% / R 100% · n=5
- `research` — P 100% / R 100% · n=10

**Per-class source_type (precision / recall · n):**
- `Industry press` — P 100% / R 100% · n=3
- `Journal / evidence` — P 100% / R 100% · n=10
- `Other` — P 100% / R 100% · n=13
- `Preprint / research` — P 100% / R 100% · n=4
- `Regulator` — P 100% / R 100% · n=2
- `Trial registry` — P 100% / R 100% · n=3

### Change vs previous run (2026-12-01)
- **frozen-regression**: no change ≥0.5pt
- **rolling-live**: no change ≥0.5pt
