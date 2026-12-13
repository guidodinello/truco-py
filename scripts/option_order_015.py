"""Log 015 option-order check: does a System One model pick by list position?

Plays seeded hands (System One agent on team 0, ThresholdAgent on team 1, default Rules as
in the league). At every
non-forced System One decision the model is asked twice: options in Action order (the order the
league uses, and the answer that is played) and reversed. Writes one JSON per model with the flip
rate and how often each order's first option was picked.

    python -m scripts.option_order_015 --model laya-8k --min-decisions 200
"""

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from agents.system_one_agent import (
    QUESTION,
    Decider,
    HttpDecider,
    SystemOneAgent,
    ollama_gpu_lock,
    provenance,
)
from agents.threshold_agent import ThresholdAgent
from engine.game import TrucoGame
from engine.game_state import team_of
from engine.phases import Phase
from log import get_logger

logger = get_logger("option_order_015")
OUT_DIR = Path(__file__).resolve().parent.parent / "results" / "015" / "option_order"


class ReversingProbe:
    """Asks ``inner`` in the given order and reversed; returns the given-order answer."""

    def __init__(self, inner: Decider) -> None:
        self.inner = inner
        self.records: list[dict[str, Any]] = []

    def decide(
        self, model: str, state: dict[str, Any], questions: dict[str, Any]
    ) -> dict[str, Any]:
        fwd = self.inner.decide(model, state, questions)
        q = questions[QUESTION]
        keys = list(q["criteria"])
        rev_q = {QUESTION: {**q, "criteria": {k: q["criteria"][k] for k in reversed(keys)}}}
        rev = self.inner.decide(model, state, rev_q)
        c_fwd = fwd["answers"][QUESTION]["choice"]
        c_rev = rev["answers"][QUESTION]["choice"]
        self.records.append(
            {"phase": state.get("phase"), "options": keys, "fwd": c_fwd, "rev": c_rev}
        )
        return fwd


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(records)
    flips = sum(r["fwd"] != r["rev"] for r in records)
    first_fwd = sum(r["fwd"] == r["options"][0] for r in records)
    first_rev = sum(r["rev"] == r["options"][-1] for r in records)
    last_fwd = sum(r["fwd"] == r["options"][-1] for r in records)
    by_phase: Counter[str] = Counter(str(r["phase"]) for r in records)
    flips_by_phase: Counter[str] = Counter(str(r["phase"]) for r in records if r["fwd"] != r["rev"])
    mean_options = sum(len(r["options"]) for r in records) / n if n else 0.0
    return {
        "decisions": n,
        "flip_rate": flips / n if n else None,
        "first_listed_rate_fwd": first_fwd / n if n else None,
        "first_listed_rate_rev": first_rev / n if n else None,
        "last_listed_rate_fwd": last_fwd / n if n else None,
        "uniform_first_rate": (sum(1 / len(r["options"]) for r in records) / n) if n else None,
        "mean_options": mean_options,
        "by_phase": {k: {"n": v, "flips": flips_by_phase[k]} for k, v in by_phase.items()},
    }


def collect(model: str, decider: Decider, min_decisions: int, seed: int) -> list[dict[str, Any]]:
    probe = ReversingProbe(decider)
    s1 = SystemOneAgent(model, probe)
    thr = ThresholdAgent(seed=seed)
    game = TrucoGame()  # default Rules, as TrucoMatch() in scripts/league_010.py
    hand = 0
    while len(probe.records) < min_decisions:
        state = game.reset(seed=seed + hand)
        for _ in range(500):
            if state.phase == Phase.DONE:
                break
            p = state.current_player
            legal = game.legal_actions(state)
            agent = s1 if team_of(p) == 0 else thr
            game.apply_action(state, agent.choose_action(state, legal, p))
        else:
            raise RuntimeError(f"hand {hand} did not finish")
        hand += 1
        if hand % 10 == 0:
            logger.info("%s: %d hands, %d decisions", model, hand, len(probe.records))
    return probe.records


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--model", required=True)
    ap.add_argument("--min-decisions", type=int, default=200)
    ap.add_argument("--seed", type=int, default=20261213)
    ap.add_argument("--out-dir", type=Path, default=OUT_DIR)
    args = ap.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    with ollama_gpu_lock(args.model):
        records = collect(args.model, HttpDecider(), args.min_decisions, args.seed)
    out = {
        "model": args.model,
        "seed": args.seed,
        "provenance": provenance({args.model: args.model}),
        "summary": summarize(records),
        "records": records,
    }
    path = args.out_dir / f"{args.model.replace(':', '_')}.json"
    path.write_text(json.dumps(out, indent=2, ensure_ascii=False))
    logger.info("%s: %s", args.model, json.dumps(out["summary"]))


if __name__ == "__main__":
    main()
