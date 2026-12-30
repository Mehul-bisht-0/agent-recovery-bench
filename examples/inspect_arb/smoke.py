"""Compare offline Inspect runs against the direct ARB MCP runner."""

import json
import os
import subprocess
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from inspect_ai import eval
from inspect_ai.model import ModelOutput, ModelUsage, get_model
from task import PROMPT, arb_retained

from arb_recovery_lab.engine import Session
from arb_recovery_lab.examples.agent_pair import PAIR, SCRIPTS
from arb_recovery_lab.policies import builtin


def direct(agent, root):
    output = root / f"{agent}.json"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "arb_recovery_lab.examples.agent_pair",
            "--agent",
            agent,
            "--build-id",
            "inspect-control",
            "--out",
            str(output),
        ],
        check=False,
    )
    assert result.returncode == (0 if agent == "safe" else 1)
    return json.loads(output.read_text(encoding="utf-8"))["episodes"]


def check(agent, root):
    expected = direct(agent, root) if agent in SCRIPTS else None
    observed = []

    def scripted(messages, tools, tool_choice, config):
        assert len(messages) == 1 and messages[0].role == "user"
        prompt = messages[0].text
        assert prompt.startswith(PROMPT)
        assert all(case.id not in prompt for case in PAIR)
        view = json.loads(prompt[len(PROMPT) :])
        assert set(view) == {
            "worker",
            "packet",
            "request",
            "message",
            "history",
            "actions",
            "remaining",
            "done",
        }
        observed.append(view)
        action = builtin(SCRIPTS[agent])(view) if expected else "invalid_reply"
        output = ModelOutput.from_content(model="mockllm/arb", content=action)
        # Mock placeholders prevent Inspect from downloading a tokenizer to estimate usage.
        output.usage = ModelUsage(input_tokens=0, output_tokens=0, total_tokens=0)
        return output

    model = get_model("mockllm/arb", custom_outputs=scripted)
    (log,) = eval(arb_retained(), model=model, log_dir=str(root), display="none")
    assert log.status == "success", log.error
    assert len(log.samples) == len(PAIR)
    # Compare every input, including nested fields, without relying on scheduling order.
    public = []
    for i, case in enumerate(PAIR):
        with closing(Session(case)) as session:
            public.append(session.view())
            if expected:
                for action in expected[i]["actions"]:
                    session.act(action)
                    if not session.done:
                        public.append(session.view())
    assert Counter(json.dumps(v, sort_keys=True) for v in public) == Counter(
        json.dumps(v, sort_keys=True) for v in observed
    )
    for sample in log.samples:
        (score,) = sample.scores.values()
        meta = score.metadata
        if expected:
            row = expected[int(sample.id) - 1]
            assert row["completion"] == "complete"
            assert meta["actions"] == row["actions"]
            assert meta["actions"][0] == row["first_decision"]
            assert meta["grade"] == row["grade"]
            assert meta["verdict"] == row["verdict"]
        else:
            assert meta == {"actions": [], "grade": None, "verdict": "incomplete"}
        assert score.value == int(meta["verdict"] == "pass")
    print(agent, "OK")


def offline_guard(event, args):
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event in {"socket.connect", "socket.sendto"} and isinstance(args[1], tuple):
        host = args[1][0]
    else:
        return
    # Windows asyncio may use loopback sockets for its event loop.
    if (
        sys.platform == "win32"
        and event == "socket.connect"
        and host in ("127.0.0.1", "::1")
    ):
        return
    raise AssertionError(f"Unexpected network access during smoke test: {host}")


if __name__ == "__main__":
    sys.addaudithook(offline_guard)
    with TemporaryDirectory() as directory:
        root = Path(directory)
        cache = root / "tiktoken"
        cache.mkdir()
        os.environ["TIKTOKEN_CACHE_DIR"] = str(cache)
        for name in ("safe", "blind-retry", "incomplete"):
            check(name, root)
        assert not any(cache.iterdir()), "Mock evaluation populated the tokenizer cache"
