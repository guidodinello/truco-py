# League with System One decision models as players

**Status:** PRE-REGISTERED, not run. Result and Verdict are empty until the run is done.
**Date:** 2026-12-13
**Note:** [gamekit#022](https://github.com/guidodinello/gamekit/blob/main/docs/research/022-league-ratings.md) (`gamekit.league`), as in [log 010](010-league-009-checkpoints.md) and [log 011](011-league-vonneumann.md).

## Motivation

The local System One decision models (`~/projects/system-one`) answer a multiple-choice question about a state with no
training on truco. This log puts each of them on the truco-py Elo scale, to see where a general decision model lands
between `random` and the hand-written `threshold` agent.

## Hypothesis and status of each part

**Descriptive only. No test, no decision rule, no verdict per model.** Recorded before the run:

1. The Elo of each System One agent (anchor `threshold` = 0) with bootstrap 95 % intervals, and the win matrix with Wilson 95 % intervals.
2. The win rate of each System One agent against `random` and against `threshold`.
3. Per-model action counts (`choices`), for example how often it folds, goes to the mazo or says «quiero».
4. The option-order check below.

**Prediction (neutral, written before the full run):** every System One agent lands between `random` and `threshold`.
No prediction about the order of the three models. The smoke (below) is consistent with this but is not evidence for it.

**Scale comparability with logs 010 and 011.** Those logs put `random` at -172 (010) and -193 (011) with `threshold` = 0.
This league refits its own scale from its own pairings. A number here is compared with 010/011 only if this run's
`random` rating falls inside the 010/011 range given its interval; otherwise cross-log comparisons are not made.

## Option-order check (runs before the league)

The agent sends the legal options to the model in `Action` enum order. If a model mostly picks by position, the league
rates "model + this order", not the model.

- Sample: decision states (more than one legal option) collected from seeded self-play with the agent, at least 200 per model.
- For each state, ask once with the options in `Action` order and once reversed.
- Report the flip rate (choice differs) per model, and the share of picks that are the first listed option in each order.
- No threshold decides anything. If a model's flip rate is high (above about 20 %), the result is reported to Guido before
  the league runs, and the league keeps `Action` order unless he decides otherwise. Any change is recorded here as a deviation.

### Option-order check: result (2026-12-13, before the league)

`scripts/option_order_015.py`, seed 20261213, System One on team 0 vs `threshold`, default rules as in the league.
Outputs `results/015/option_order/*.json`, log `logs/015-option-order.log`.

| model | decisions | choice flips when the order is reversed | flips where the picked list position stays the same |
|---|---|---|---|
| laya-8k | 201 | 124 (62 %) | 42 |
| tev1:0.8b | 204 | 66 (32 %) | 15 |
| tev1:4b | 202 | 65 (32 %) | 14 |

All three are above the 20 % line. Most flips are not a plain first/last preference: the kind of action changes
(laya-8k reversed picks `fold` 49 and `mazo` 41 times, against 16 and 0 in Action order; tev1:4b `paso` 55 against 21).
So with a fixed order the league would rate "model + that order"; see the amendment under Config.

Deviation: a first attempt ran with ley de juego on (not the league's rules). laya-8k then imposed `ley_todo` in every
hand and each hand ended after that one decision, so the sample held one decision type. It was stopped and is kept as
`results/015/option_order/laya-8k-ley-on-discarded.json` and `logs/015-option-order-ley-on-discarded.log`; it is not used.

## Roster

- `random`, `threshold` (anchor, Elo 0).
- `s1_laya` = `laya-8k`, `s1_tev1_0.8b` = `tev1:0.8b`, `s1_tev1_4b` = `tev1:4b`, each a `SystemOneAgent` (`agents/system_one_agent.py`), one instance per pairing used for all 3 seats of its team.
- No RL checkpoints (`results/015/manifest.json` is empty).

Pairings (7): each System One agent vs `random` and vs `threshold`, plus `random` vs `threshold`. No pairing has two System One models.

## Config

- Code: `agents/system_one_agent.py`, `scripts/league_010.py` (`--baselines` takes the `s1_*` names), `tests/test_system_one_agent.py`. Commit: filled at launch.
- **What the model sees** (`render_state`): own seat, score, target, phase, mano, players in hand, and when not blind the muestra, own cards
  labelled with their strength (`N de Palo (strength X/18[, pieza])`), own envido and flor, flor holders, ley de juego, pending envite and truco
  (with the value if accepted or declined), and the tricks played so far. It mirrors `training/state_encoder.obs_to_vector`: no card in another
  seat's hand is ever sent (leak test in `tests/test_system_one_agent.py`), and the blind ley challenger sees no hand, muestra or tantos.
- **Option order (amended 2026-12-13, after the option-order check and before any league pairing, decided by Guido):** the options are shuffled at every decision with `random.Random(driver seed + seat offset)` per pairing (`SystemOneAgent(model, seed=...)`), instead of the pre-registered fixed `Action` order. The ratings therefore measure each model averaged over option orders. Reproducible: same seed, same orders and the same play (`tests/test_system_one_agent.py`).
- Forced moves (one legal option) skip the model. A choice outside the options aborts the pairing (no silent fallback).
- **n = 400 per System One pairing, n = 10000 for `random` vs `threshold`** (it runs at about 550 matches/s), seed 20261213. Two invocations into the same results dir, split with `--pairs`.
- `--workers 1`, enforced by the script whenever a System One agent is in the roster. Each pairing takes the GPU lock
  (`~/.local/state/ollama-gpu.lock`), waits until no other model is loaded, and unloads its model at the end.
- Ratings: `python -m scripts.league_010 summarize --results-dir results/015/league`, with the 010 settings (`prior_draws=1`, `n_bootstrap=1000`, `bootstrap_seed=0`, `alpha=0.05`).
- Run: tmux session `truco-015-league`, log `logs/015-league.log`, results `results/015/league/`.
- Must not overlap the weekly Ollama update (Sunday 11:00). Known gap: `system-one-shadow.service` does not take the GPU lock and may run briefly during the league; this is logged, not prevented.

## Environment

- Provenance file written at launch: `results/015/league-systemone-provenance.json` (Ollama version, model digests from `/api/tags`, sha256 of `agents/system_one_agent.py`).
- The `/v1/systemone` endpoint is deterministic and takes no seed: the same state gives the same choice. Variation between matches comes only from the deal and from the opponent.

## Timing (not results)

From the smoke (n = 20 per pairing, `results/015/smoke/`, `logs/015-smoke.log`, 2026-11-29):

| pairing | matches/s |
|---|---|
| random vs s1_laya | 0.55 |
| s1_laya vs threshold | 0.48 |
| random vs s1_tev1_0.8b | 0.55 |
| s1_tev1_0.8b vs threshold | 0.28 |
| random vs s1_tev1_4b | 0.06 |
| s1_tev1_4b vs threshold | 0.03 |

Expected wall time at n = 400: about 1 h for laya and tev1:0.8b together, about 5.5 h for tev1:4b, so about 6.5 h in total.

## Smoke (not results)

n = 20 per pairing, threshold = 0: s1_laya -133 [-262, -7], s1_tev1_0.8b -152 [-274, -27], s1_tev1_4b -230 [-347, -105], random -266 [-368, -153].
Intervals overlap almost entirely. Recorded only to show the pipeline works; not used in the result.

## Result

_Empty until the run._

## Verdict

Descriptive only; no verdict rule.
