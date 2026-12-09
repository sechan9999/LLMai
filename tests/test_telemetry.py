"""Tests for what the agent loops record in telemetry."""
import json
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from llmai import telemetry
from llmai.agent import AgentLoop
from llmai.llm import OllamaClient
from llmai.permissions import PermissionManager
from server.agent_ws import WebSocketAgent

READ_CALL = {
    "id": "1",
    "function": {"name": "read_file", "arguments": json.dumps({"path": "a.py"})},
}


@pytest.fixture()
def outcomes():
    """Capture each tool span's outcome instead of exporting it."""
    captured = []

    @contextmanager
    def fake_tool_span(*, name, args):
        oc = telemetry.ToolOutcome()
        captured.append(oc)
        yield MagicMock(), oc

    with patch.object(telemetry, "tool_span", fake_tool_span):
        yield captured


def _cli_agent(mode):
    llm = MagicMock(spec=OllamaClient)
    llm.model = "test-model"
    llm.chat.side_effect = [
        {"content": "", "tool_calls": [READ_CALL]},
        {"content": "done", "tool_calls": None},
    ]
    pm = PermissionManager()
    pm.set_mode("read_file", mode)
    return AgentLoop(llm=llm, permissions=pm)


def _ws_agent(mode):
    agent = WebSocketAgent("http://localhost:11434", "qwen2.5-coder", MagicMock())

    async def fake_send(msg_type, **kwargs):
        pass

    agent._send = fake_send
    agent.rules["read_file"] = mode
    return agent


class TestDeniedToolIsNotAnError:
    def test_cli_denial(self, outcomes):
        _cli_agent("deny").run("go", print_fn=lambda *a: None)
        assert outcomes[0].permission == "deny"
        assert outcomes[0].error is False

    def test_cli_failed_tool_is_still_an_error(self, outcomes):
        with patch("llmai.agent.execute_tool", return_value="Error: no such file"):
            _cli_agent("allow").run("go", print_fn=lambda *a: None)
        assert outcomes[0].permission == "allow"
        assert outcomes[0].error is True

    async def test_ws_denial(self, outcomes):
        await _ws_agent("deny")._exec_tool("read_file", {"path": "a.py"})
        assert outcomes[0].permission == "deny"
        assert outcomes[0].error is False


class TestOutputTokens:
    def test_output_uses_the_input_estimator(self):
        recorded = []
        with patch.object(telemetry, "record_tokens",
                          lambda **kw: recorded.append(kw)), \
             patch("llmai.agent.execute_tool", return_value="file content"):
            _cli_agent("allow").run("go", print_fn=lambda *a: None)

        first_out = next(r for r in recorded if r["direction"] == "out")
        expected = telemetry.estimate_tokens(
            [{"content": "", "tool_calls": [READ_CALL]}]
        )
        assert first_out["count"] == expected
        # A tool-call-only reply has no text, but it still produced tokens.
        assert first_out["count"] > 0
