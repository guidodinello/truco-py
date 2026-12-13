"""
SystemOneAgent: a System One decision model (Ollama ``/v1/systemone``) as a truco player.

Each decision is one ``choice`` question: the state is rendered as a JSON object of what seat
``p`` may see, and every legal action becomes one option. The model's ``choice`` is mapped back
to the ``Action``. No search, no training: this measures the stock model's zero-shot play.

Information rule: the rendering mirrors ``training.state_encoder.obs_to_vector``. It reads only
seat ``p``'s private fields (hand, envido, flor score) plus public table state, and while a
ley de juego is still being decided (``phase == LEY and ley_team == -1``) it hides the hand, the
muestra and the tantos, as the encoder does. Card strength is annotated per card: that is a
function of public rules the RL agent learns from the same inputs, so it adds no information.

Determinism: the endpoint has no temperature or seed, and options are always sent in ``Action``
order, so the same state gives the same choice. ``RENDER_SHA256`` fingerprints this module (the
renderer and the instructions) for provenance.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import random
import time
import urllib.request
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

from engine.actions import Action, action_to_card, is_card_action
from engine.card import card_strength
from engine.game_state import ENVITE_ENVIDO, ENVITE_FLOR, Card, GameState, team_of
from engine.phases import Phase
from engine.truco import PALOS, es_pieza
from log import get_logger

logger = get_logger(__name__)

OLLAMA_URL = "http://localhost:11434"
KEEP_ALIVE = "5m"
TIMEOUT_S = 300
QUESTION = "move"
MAX_STRENGTH = 18  # card_strength range is [0, 18]
RENDER_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()

INSTRUCTIONS = (
    "You are one player in a match of Uruguayan truco, 3 players per team, with a muestra. "
    "Your two teammates play with the same policy as you. Pick the move that gives your "
    "team the best chance to win the whole match (first team to the target points). "
    "Higher card strength wins a trick; the team that wins 2 of 3 tricks wins the hand."
)

_ACTION_TEXT: dict[Action, str] = {
    Action.FOLD: "«no quiero»: decline the pending call; the caller scores the declined stake",
    Action.QUIERO: "«quiero»: accept the pending call at its current stake",
    Action.FLOR_PASS: "do not envite in the flor contest; flors are compared as they stand",
    Action.ENVIDO: "call envido (+2 tantos)",
    Action.REAL_ENVIDO: "call real envido (+3 tantos)",
    Action.DOS_REAL_ENVIDO: "call dos real envido (+6 tantos)",
    Action.TRES_REAL_ENVIDO: "call tres real envido (+9 tantos)",
    Action.HASTA_IGUALAR: "call hasta igualar (the tantos that level the scores)",
    Action.FALTA_ENVIDO: "call falta envido (the falta: what the leader needs to win)",
    Action.CONTRA_FLOR_AL_RESTO: "call contra flor al resto (the resto, rival flors paid too)",
    Action.TRUCO: "call truco: raise the hand to 2 points",
    Action.RETRUCO: "call retruco: raise the hand to 3 points",
    Action.VALE_CUATRO: "call vale cuatro: raise the hand to 4 points",
    Action.PASO: "«paso»: you leave the hand, your teammates play on",
    Action.MAZO: "go to the mazo: your whole side gives up the hand",
    Action.LEY_PASS: "do not impose a ley de juego",
    Action.LEY_TODO: "impose a ley de juego «todo dicho»: falta envido, resto and truco",
    Action.LEY_FALTA: "impose a ley de juego: falta envido",
    Action.LEY_RESTO: "impose a ley de juego: resto",
    Action.LEY_FALTA_RESTO: "impose a ley de juego: falta envido and resto",
    Action.LEY_FALTA_TRUCO: "impose a ley de juego: falta envido and truco",
    Action.LEY_TRUCO: "impose a ley de juego: truco",
    Action.LEY_RESTO_TRUCO: "impose a ley de juego: resto and truco",
    Action.LEY_QUIERO_ENVITE: "accept only the envite part of the imposed ley de juego",
    Action.LEY_QUIERO_TRUCO: "accept only the truco part of the imposed ley de juego",
}

_PHASE_TEXT = {
    Phase.FLOR: "flor contest: decide whether to envite",
    Phase.ENVIDO: "an envido call is waiting for an answer",
    Phase.TRUCO: "a truco call is waiting for an answer",
    Phase.PLAY: "your turn in a trick: play a card, make a call, or leave",
    Phase.LEY: "a ley de juego: impose one, or answer it",
}


class Decider(Protocol):
    def decide(
        self, model: str, state: dict[str, Any], questions: dict[str, Any]
    ) -> dict[str, Any]: ...


class HttpDecider:
    """Ollama ``/v1/systemone`` over stdlib HTTP. Raises on any transport or HTTP error."""

    def __init__(self, base_url: str = OLLAMA_URL) -> None:
        self.base_url = base_url.rstrip("/")

    def decide(
        self, model: str, state: dict[str, Any], questions: dict[str, Any]
    ) -> dict[str, Any]:
        body = {"model": model, "state": state, "questions": questions, "keep_alive": KEEP_ALIVE}
        req = urllib.request.Request(
            self.base_url + "/v1/systemone",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            out: dict[str, Any] = json.load(resp)
        return out


def card_label(card: Card, muestra: Card | None) -> str:
    palo, numero = card
    label = f"{numero} de {PALOS[palo]}"
    if muestra is None:
        return label
    pm, nm = muestra
    strength = card_strength(palo, numero, pm, nm)
    pieza = ", pieza" if es_pieza(palo, numero, pm, nm) else ""
    return f"{label} (strength {strength}/{MAX_STRENGTH}{pieza})"


def _card_key(card: Card) -> str:
    palo, numero = card
    return f"play_{numero}_{PALOS[palo].lower()}"


def option_key(action: Action) -> str:
    return _card_key(action_to_card(action)) if is_card_action(action) else action.name.lower()


def _seat(seat: int, p: int) -> str:
    if seat == p:
        return f"seat {seat} (you)"
    return f"seat {seat} ({'teammate' if team_of(seat) == team_of(p) else 'rival'})"


def render_state(state: GameState, p: int) -> dict[str, Any]:
    """What seat ``p`` may see, as a JSON-ready dict. Mirrors ``obs_to_vector``'s visibility."""
    me, rival = team_of(p), 1 - team_of(p)
    blind = state.phase == Phase.LEY and state.ley_team == -1
    muestra = None if blind else state.muestra
    out: dict[str, Any] = {
        "you": _seat(p, p),
        "score": {"your_team": state.scores[me], "rivals": state.scores[rival]},
        "target": state.target,
        "falta": state.falta,
        "phase": _PHASE_TEXT.get(state.phase, state.phase.name),
        "mano": _seat(state.mano, p),
        "players_in_hand": [_seat(s, p) for s in state.order if state.in_play[s]],
    }
    if blind:
        out["note"] = "cards are not shown yet: a ley de juego is decided before the muestra"
    else:
        out["muestra"] = card_label(state.muestra, None)
        out["your_cards"] = [card_label(c, muestra) for c in state.cards_in_hand[p]]
        out["your_envido"] = state.envido[p]
        if state.has_flor[p]:
            out["your_flor"] = state.flor_score[p]
        out["flor_holders"] = [_seat(s, p) for s in state.flor_holders]
    if state.ley_team != -1:
        out["ley_de_juego"] = {
            "imposed_by": "your team" if state.ley_team == me else "rivals",
            "bundle": Action(state.ley_bundle).name.lower(),
        }
    if state.envite_kind in (ENVITE_ENVIDO, ENVITE_FLOR) and state.envite_team != -1:
        out["pending_envite"] = {
            "kind": "flor" if state.envite_kind == ENVITE_FLOR else "envido",
            "called_by": _seat(state.envite_caller, p),
            "tantos_if_accepted": state.envite_total,
            "tantos_already_accepted": state.envite_accepted,
        }
    out["envido_settled"] = state.envido_done
    out["hand_value"] = state.truco_level
    if state.truco_pending:
        out["pending_truco"] = {
            "called_by": "your team" if state.truco_team == me else "rivals",
            "value_if_accepted": state.truco_level + 1,
            "value_if_declined": state.truco_level,
        }
    tricks = []
    for t, trick in enumerate(state.tricks):
        if not trick:
            continue
        w = state.trick_winners[t]
        tricks.append(
            {
                "trick": t + 1,
                "cards": {_seat(s, p): card_label(c, muestra) for s, c in trick.items()},
                "won_by": "in progress"
                if w == -1 and t == state.trick_num
                else ("tie/none" if w == -1 else ("your team" if w == me else "rivals")),
            }
        )
    out["tricks"] = tricks
    return out


def _option_text(action: Action, muestra: Card | None) -> str:
    if is_card_action(action):
        return "play " + card_label(action_to_card(action), muestra)
    return _ACTION_TEXT[action]


class SystemOneAgent:
    """A decision model picks among the legal actions. One HTTP call per non-forced move."""

    name = "systemone"

    def __init__(self, model: str, decider: Decider | None = None, seed: int | None = None) -> None:
        self.model = model
        self._decider = decider or HttpDecider()
        # seed=None: options in Action order. With a seed, the order is shuffled at every decision,
        # because the models' choices depend on it (log 015, option-order check).
        self._rng = None if seed is None else random.Random(seed)
        self.choices: Counter[str] = Counter()  # option key -> times chosen (forced moves too)
        self.calls = 0

    def reset(self) -> None:
        pass

    def choose_action(
        self, state: GameState, legal_actions: list[Action], player_idx: int
    ) -> Action:
        if len(legal_actions) == 1:
            action = legal_actions[0]
            self.choices[option_key(action)] += 1
            return action
        blind = state.phase == Phase.LEY and state.ley_team == -1
        muestra = None if blind else state.muestra
        ordered = sorted(legal_actions)  # Action order: independent of how legal_actions is built
        if self._rng is not None:
            self._rng.shuffle(ordered)
        options = {option_key(a): a for a in ordered}
        criteria = {k: _option_text(a, muestra) for k, a in options.items()}
        questions = {
            QUESTION: {"type": "choice", "instructions": INSTRUCTIONS, "criteria": criteria}
        }
        resp = self._decider.decide(self.model, render_state(state, player_idx), questions)
        self.calls += 1
        choice = resp["answers"][QUESTION]["choice"]
        if choice not in options:
            raise ValueError(f"{self.model} chose {choice!r}, not one of {sorted(options)}")
        self.choices[choice] += 1
        return options[choice]


# ----------------------------------------------------------------------
# Running against a shared local Ollama
# ----------------------------------------------------------------------

GPU_LOCK = Path.home() / ".local" / "state" / "ollama-gpu.lock"
IDLE_POLL_S = 10


def _get(path: str, base_url: str = OLLAMA_URL) -> dict[str, Any]:
    with urllib.request.urlopen(base_url + path, timeout=TIMEOUT_S) as resp:
        out: dict[str, Any] = json.load(resp)
    return out


@contextmanager
def ollama_gpu_lock(model: str) -> Iterator[None]:
    """Hold the shared GPU lock (system-one README, "One model job at a time"), then wait
    until Ollama has no model loaded other than ``model``: a resident model from another job
    would make Ollama swap the two on every call."""
    GPU_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with GPU_LOCK.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        while others := [m["name"] for m in _get("/api/ps")["models"] if m["name"] != model]:
            logger.info("waiting for Ollama to unload %s", others)
            time.sleep(IDLE_POLL_S)
        try:
            yield
        finally:
            unload(model)


def unload(model: str, base_url: str = OLLAMA_URL) -> None:
    """Free the GPU now instead of after ``KEEP_ALIVE``, so the next job need not wait."""
    body = json.dumps({"model": model, "keep_alive": 0}).encode()
    req = urllib.request.Request(
        base_url + "/api/generate", data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT_S):
        pass


def provenance(models: dict[str, str]) -> dict[str, Any]:
    """Ollama version, each model's digest and this module's hash, for the experiment log."""
    digests = {m["name"]: m["digest"] for m in _get("/api/tags")["models"]}
    return {
        "ollama_version": _get("/api/version")["version"],
        "render_sha256": RENDER_SHA256,
        "models": {
            name: {"tag": tag, "digest": digests[tag if ":" in tag else f"{tag}:latest"]}
            for name, tag in models.items()
        },
    }
