"""SystemOneAgent: protocol, legal moves, determinism and what the model is allowed to see.

A fake decider stands in for Ollama, so no test touches the network or the GPU.
"""

import json
from typing import Any

import pytest

from agents.base import Agent
from agents.system_one_agent import QUESTION, SystemOneAgent, card_label, render_state
from engine.game import TrucoGame
from engine.phases import Phase
from engine.rules import Rules


class FakeDecider:
    """Picks the option at ``pick`` (index into the sent criteria) and records each request."""

    def __init__(self, pick: int = -1, choice: str | None = None) -> None:
        self.pick = pick
        self.choice = choice
        self.requests: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    def decide(
        self, model: str, state: dict[str, Any], questions: dict[str, Any]
    ) -> dict[str, Any]:
        self.requests.append((model, state, questions))
        keys = list(questions[QUESTION]["criteria"])
        choice = self.choice if self.choice is not None else keys[self.pick]
        return {"answers": {QUESTION: {"type": "choice", "choice": choice}}}


def _play_hand(game: TrucoGame, agent: SystemOneAgent, seed: int) -> None:
    state = game.reset(seed=seed)
    for _ in range(200):
        if state.phase == Phase.DONE:
            return
        cp = state.current_player
        legal = game.legal_actions(state)
        action = agent.choose_action(state, legal, cp)
        assert action in legal
        game.apply_action(state, action)
    pytest.fail("hand did not finish in 200 actions")


def test_satisfies_protocol():
    assert isinstance(SystemOneAgent("m", FakeDecider()), Agent)


@pytest.mark.parametrize("pick", [0, -1])
@pytest.mark.parametrize("ley", [False, True])
def test_always_returns_legal_action(pick: int, ley: bool):
    game = TrucoGame(rules=Rules(ley_de_juego=ley))
    agent = SystemOneAgent("m", FakeDecider(pick=pick))
    for seed in range(20):
        _play_hand(game, agent, seed)
    assert agent.calls > 0


def test_forced_move_skips_the_model():
    game = TrucoGame()
    state = game.reset(seed=0)
    legal = game.legal_actions(state)
    fake = FakeDecider()
    agent = SystemOneAgent("m", fake)
    assert agent.choose_action(state, legal[:1], state.current_player) == legal[0]
    assert fake.requests == [] and agent.calls == 0


def test_options_are_sent_in_action_order():
    game = TrucoGame()
    state = game.reset(seed=3)
    legal = game.legal_actions(state)
    fake = FakeDecider(pick=0)
    agent = SystemOneAgent("m", fake)
    agent.choose_action(state, list(reversed(legal)), state.current_player)
    agent.choose_action(state, legal, state.current_player)
    first, second = (list(q[QUESTION]["criteria"].items()) for _, _, q in fake.requests)
    assert first == second


def test_choice_outside_the_options_raises():
    game = TrucoGame()
    state = game.reset(seed=0)
    agent = SystemOneAgent("m", FakeDecider(choice="not_an_option"))
    with pytest.raises(ValueError, match="not_an_option"):
        agent.choose_action(state, game.legal_actions(state), state.current_player)


def test_model_never_sees_another_seats_hidden_cards():
    """Leak test: no card still in another seat's hand may appear in the request."""
    game = TrucoGame(rules=Rules(ley_de_juego=True))
    fake = FakeDecider(pick=0)
    agent = SystemOneAgent("m", fake)
    checked = 0
    for seed in range(30):
        state = game.reset(seed=seed)
        while state.phase != Phase.DONE:
            p = state.current_player
            legal = game.legal_actions(state)
            n_before = len(fake.requests)
            action = agent.choose_action(state, legal, p)
            if len(fake.requests) > n_before:
                _, sent_state, questions = fake.requests[-1]
                text = json.dumps([sent_state, questions], ensure_ascii=False)
                for seat, hand in enumerate(state.cards_in_hand):
                    if seat == p:
                        continue
                    for card in hand:
                        # labels open a JSON string or follow "play "; "1 de X" never
                        # matches inside "11 de X" with this prefix
                        label = card_label(card, None)
                        assert f'"{label}' not in text and f"play {label}" not in text
                checked += 1
            game.apply_action(state, action)
    assert checked > 100


def test_ley_challenger_decides_blind():
    """S2 Art 79, as in obs_to_vector: no hand, muestra or tantos before the ley is decided."""
    game = TrucoGame(rules=Rules(ley_de_juego=True))
    state = game.reset(seed=0)
    assert state.phase == Phase.LEY and state.ley_team == -1
    sent = render_state(state, state.current_player)
    for key in ("your_cards", "muestra", "your_envido", "your_flor", "flor_holders"):
        assert key not in sent
    text = json.dumps(sent, ensure_ascii=False)
    for card in [state.muestra, *state.cards_in_hand[state.current_player]]:
        assert f'"{card_label(card, None)}' not in text


def test_option_order_probe_separates_position_from_content():
    """Always picking the first listed option flips; picking by content never does."""
    from scripts.option_order_015 import collect, summarize

    positional = summarize(collect("m", FakeDecider(pick=0), 50, seed=1))
    assert positional["decisions"] >= 50
    assert positional["first_listed_rate_fwd"] == 1.0
    assert positional["first_listed_rate_rev"] == 1.0
    assert positional["flip_rate"] > 0.9  # every decision has 2+ distinct options

    class ByContent(FakeDecider):
        def decide(self, model, state, questions):
            choice = min(questions[QUESTION]["criteria"])  # alphabetical: order-independent
            return {"answers": {QUESTION: {"type": "choice", "choice": choice}}}

    content = summarize(collect("m", ByContent(), 50, seed=1))
    assert content["flip_rate"] == 0.0


def _orders(seed: int | None) -> list[list[str]]:
    game = TrucoGame()
    fake = FakeDecider(pick=0)
    agent = SystemOneAgent("m", fake, seed=seed)
    for s in range(10):
        _play_hand(game, agent, s)
    return [list(q[QUESTION]["criteria"]) for _, _, q in fake.requests]


def test_seeded_agent_shuffles_options_of_one_state():
    game = TrucoGame()
    state = game.reset(seed=3)
    legal = game.legal_actions(state)
    assert len(legal) > 2
    unseeded, seeded = FakeDecider(pick=0), FakeDecider(pick=0)
    a, b = SystemOneAgent("m", unseeded), SystemOneAgent("m", seeded, seed=7)
    for _ in range(20):
        a.choose_action(state, legal, state.current_player)
        b.choose_action(state, legal, state.current_player)
    action_order = [list(q[QUESTION]["criteria"]) for _, _, q in unseeded.requests]
    shuffled = [list(q[QUESTION]["criteria"]) for _, _, q in seeded.requests]
    assert all(o == action_order[0] for o in action_order)
    assert all(sorted(o) == sorted(action_order[0]) for o in shuffled)  # same options
    assert len({tuple(o) for o in shuffled}) > 1  # order varies between decisions


def test_seeded_agent_is_reproducible():
    assert _orders(7) == _orders(7)
    assert _orders(7) != _orders(8)
