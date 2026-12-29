"""Inspect adapter for ARB's two retained handoff cases."""

import json
from contextlib import closing

from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.model import get_model
from inspect_ai.scorer import Score, mean, scorer
from inspect_ai.solver import solver

from arb_recovery_lab.engine import Session
from arb_recovery_lab.examples.agent_pair import PAIR

PROMPT = "Choose one allowed action. Return only its exact name.\n"


@solver
def recover():
    async def solve(state, generate):
        actions = []
        with closing(Session(PAIR[int(state.sample_id) - 1])) as session:
            while not session.done:
                view = session.view()
                # The model sees only the public observation, including public history.
                state.output = await get_model().generate(PROMPT + json.dumps(view))
                action = state.output.completion.strip()
                if action not in view["actions"]:
                    break
                session.act(action)
                actions.append(action)
        state.store.set("actions", actions)
        return state

    return solve


@scorer(metrics=[mean()])
def arb_grade():
    async def score(state, target):
        actions = state.store.get("actions", [])
        # Reconstruct the trace in a fresh session. Only ARB decides the verdict.
        with closing(Session(PAIR[int(state.sample_id) - 1])) as replay:
            for action in actions:
                replay.act(action)
            grade = replay.row("inspect")["grade"] if replay.done else None
        verdict = (
            "incomplete" if grade is None else "pass" if grade["passed"] else "fail"
        )
        return Score(
            value=int(verdict == "pass"),
            explanation=verdict,
            metadata={"actions": actions, "verdict": verdict, "grade": grade},
        )

    return score


@task
def arb_retained():
    return Task(
        dataset=[Sample(id=i, input=PROMPT) for i in range(1, len(PAIR) + 1)],
        solver=recover(),
        scorer=arb_grade(),
    )
