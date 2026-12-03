# Parser blind-label check (roadmap Phase 0 gate), 2026-12-03

Counts only. The labels, which contain the message text, are kept outside the repo in `rc-archive/labels/` (seed 7) and `rc-archive/labels-seed8/` (seed 8).

**Bar:** at most 2% false entries (of parsed), at most 5% missed entries (of labelled), and at least 95% of exits linked.

**Method:** `scripts/label_days.py` picks 20 random 2026 days across `rc`, `2k` and `optiont1`. Two fresh labellers, who never saw the parser or its tests, label every message. `scripts/score_parser.py` then compares `desk/alerts_rc.parse()` against those labels.

## Round 1: seed 7 (blind), FAIL

| | Count |
|---|---|
| messages | 479 |
| labelled entries | 48 |
| parsed entries | 35 |
| matched | 28 |
| false | 7 (20.0%) |
| missed | 20 (41.7%) |
| duplicates | 0 |
| exits linked | 32/133 (24.1%) |
| images | 39 |

The parser was then fixed, using synthetic test cases only. Re-scored on the same seed-7 labels, which is no longer blind, it gave 0% false, 0% missed and 82.7% of exits linked. The remaining gaps were ambiguities in the labelling guide, which became guide v2.

## Round 2: seed 8 (fresh days, fresh labellers, guide v2), FAIL

| | Raw | Adjudicated (parser errors only) |
|---|---|---|
| messages | 466 | |
| labelled entries | 55 | |
| parsed entries | 50 | |
| matched | 48 | |
| false | 2 (4.0%) | 1 (2.0%), at the bar |
| missed | 7 (12.7%) | 6 (10.9%), FAIL |
| duplicates | 0 | |
| exits linked | 100/108 (92.6%) | 105/108 (97.2%), pass |
| images | 25 | |

How the 17 mismatches were adjudicated:

| | Parser error | Label error | Guide ambiguous |
|---|---|---|---|
| false | 1 | 0 | 1 |
| missed | 6 | 0 | 1 |
| unlinked | 3 | 1 | 4 |

Parser error patterns, described in my own words:

- **A.** A ticker placed before a side phrase that comes ahead of the sell verb is ignored, so the index defaults to SPX. This caused 1 false and 1 missed.
- **B.** An entry written without sell/buy verbs, for example "adding more" or "take <ticker> <pair> <side>", with the credit somewhere in the message. This caused 4 missed.
- **C.** A long strike with a dropped digit is rejected as an invalid spread. This caused 1 missed.
- **D.** A close verb followed by a ticker and side words before the strike pair is not recognised. This caused 2 unlinked.
- **E.** A misspelt gains/profits noun (with a doubled letter) is not recognised. This caused 1 unlinked.

## Outcome

The gate is not passed. The plan allowed one re-score, and that has been used. The parser was not tuned on the seed-8 sample, because that would overfit the gate.

Milestone 1 uses the parser only in paper replay books, and the attribution report shows any mis-parsed alert. Live trading on parsed alerts needs the gate to pass. That means fixing patterns A–D and running a fresh blind check on new days (seed 9).
