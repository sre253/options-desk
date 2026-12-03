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

## Round 3: seed 9 (fresh days, fresh labellers, after the final-review fixes), FAIL

The final-review fixes ran between rounds 2 and 3. They changed the parser in these ways:
- An expiry it does not recognise becomes unresolvable instead of today.
- An implausible credit is flagged.
- Patterns A, D and E from round 2 were fixed.
- Pattern B (entries without sell/buy verbs) was tried and then removed, because it produced false entries from status lines.

Re-scored on the seed-8 labels, which are no longer blind: false 2.0%, missed 10.9%, linked 94.4%.

| | Raw | Parser errors only | Parser errors plus the deliberate gaps |
|---|---|---|---|
| messages | 520 | | |
| labelled entries | 57 | | |
| parsed entries | 51 | | |
| matched | 49 | | |
| false | 2 (3.9%) | 2 (3.9%), FAIL | 2 (3.9%), FAIL |
| missed | 8 (14.0%) | 3 (5.3%), FAIL | 7 (12.3%), FAIL |
| exits linked | 92/108 (85.2%) | 97/108 (89.8%), FAIL | 97/108 (89.8%), FAIL |
| images | 26 | | |

How the 26 mismatches were adjudicated:

| | Parser error | Deliberate gap | Label error | Guide ambiguous |
|---|---|---|---|---|
| false | 2 | 0 | 0 | 0 |
| missed | 3 | 4 | 0 | 1 |
| unlinked | 11 | 0 | 1 | 4 |

The deliberate gaps are entries written without sell/buy verbs.

New parser error patterns, described in my own words:

- **A.** The "N% on strikes" form is too narrow (it misses "remaining", "%+", a side written before the strikes, and no side at all). 7 unlinked.
- **B.** Stop-loss wording is not read as an exit. 2 unlinked.
- **C.** A trim with no percentage, such as "N out of M" or a bare trim. 3 unlinked.
- **D.** A strike pair written with a hyphen is not read as a pair. 1 unlinked.
- **E.** A trailing contract count is read as a credit range. 1 false and 1 missed.
- **F.** A real ticker that is also on the stop-word list is rejected after the sell verb. 1 missed.
- **G.** The buy leg is joined with "and". 1 missed.
- **H.** A futures root is dropped and the entry is booked as SPX. 1 false.

## Round 4: seed 10 (fresh days, fresh labellers, after X2 fixes), FAIL, with LLM arms

The labels are in `rc-archive/labels-seed10/`: 20 days, 543 rows, 60 labelled entries, 187 exits and 50 images. The LLM arms were scored on the droplet with the prompt pinned as `x3-v1`. No call failed in any arm.

| Arm | Parsed | False | Missed | Exits linked | Cost | Verdict |
|---|---|---|---|---|---|---|
| regex | | 1 (1.8%) | 5 (8.3%) | 136/187 (72.7%) | $0 | FAIL (missed, linked) |
| Haiku 5.5 | 58 | 2 (3.4%) | 4 (6.7%) | 159/187 (85.0%) | $0.04 | FAIL (all three) |
| Opus 5.5 | 58 | 1 (1.7%) | 3 (5.0%) | 170/187 (90.9%) | $1.28 | FAIL (linked only) |
| regex + Haiku agreement | 55 | 0 (0.0%) | 5 (8.3%) | 125/187 (66.8%) | $0 (cached) | FAIL (missed, linked) |
| regex + Opus agreement | 55 | 0 (0.0%) | 5 (8.3%) | 127/187 (67.9%) | $0 (cached) | FAIL (missed, linked) |

The regex arm also had 1 duplicate booking. None of the other arms had any.

What this shows:
- Agreement mode removes every false entry. But it can only miss what the regex parser misses, and it links only the exits both sides agree on. So it is safe and incomplete.
- Opus alone is the closest arm. It is at the missed bar and under the false bar, and it is 4 points short on linked exits. At about $1.30 for 20 days, it would cost about $2 a month on live traffic.
- None of these mismatches has been adjudicated yet. Raw numbers in earlier rounds improved after adjudication.

## Outcome

The gate is not passed after three blind rounds. Every fresh sample turns up phrasings that earlier samples did not contain. The fixes stop false entries, but the long tail of exit and entry wording keeps the missed and linked rates under the bar.

Milestone 1 uses the parser only in paper replay books, and the attribution report shows any mis-parsed alert. Live trading on parsed alerts needs the gate to pass. Whether to keep widening the grammar (rounds with new blind samples) or change the approach is the owner's decision.

## After milestone-2 T4 (R51, R52, "tomorrow's" exits, fix round 1), regex arm

These seeds are no longer blind: they were used to develop earlier rounds, so this is a regression check, not a gate.

| Seed | False | Missed | Exits linked | Before T4 |
|---|---|---|---|---|
| 8 | 1 | 8 | 87/108 | 1 / 8 / 91 |
| 9 | 0 | 6 | 89/108 | 0 / 6 / 92 |
| 10 | 1 | 5 | 136/187 | 1 / 5 / 136 |

Entries are unchanged. Compared with the parser before T4, 9 labelled exits no longer score as linked and 2 new ones do:
- **6 lost to a labelling convention.** A credit side with no strikes is now `underlying_side`: one exit per ticker the message names, or any underlying when it names none (R51: a side is not a generic exit). The labels predate R51 and mark these `generic`. By seed: 3, 2 and 1.
- **3 lost to R52.** Each is a "when you see ..." exit with a state ("in gains", a %, a level), which the owner ruled is not an exit. The labels predate R52. One per seed.
- **2 gained (seed 10).** A condition that governs only a later re-entry or hold clause ("..., once it's green we look for a new entry") no longer suppresses the exit before it.
