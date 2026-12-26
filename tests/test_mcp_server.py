"""The MCP tool surface is a contract with agent-runner, not an implementation detail.

Agents are prompted against these exact tool names and parameters; an SDK
major bump that renames or drops one breaks every caller without an error on
this side. Hard-won fact 21: the 1.x -> 2.x move crash-looped the container.
"""

import asyncio
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent

TOOLS = {
    "recall": ["query", "date_from", "date_to", "source", "limit"],
    "first_mention": ["term"],
    "evolution": ["topic", "bin_width"],
    "tally": ["question"],
    "timeline": ["date_from", "date_to", "sources"],
    "open_commitments": ["older_than_days"],
    "ground": ["claim", "limit"],
    "lifeline_ask": ["question", "since", "until"],
}


def test_dockerfile_and_pyproject_pin_the_same_mcp_range():
    # Runs without mcp installed. Two pins that drift apart is how the image
    # ends up on a major the code was never ported to.
    docker = re.search(r"pip install.*'mcp([^']*)'", (ROOT / "Dockerfile.mcp").read_text()).group(1)
    pyproject = re.search(r'"mcp([^"]*)"', (ROOT / "pyproject.toml").read_text()).group(1)
    assert docker == pyproject
    assert "<" in docker, "an unbounded mcp pin pulls the next breaking major"


def test_tool_surface_is_unchanged():
    # The 1.0 snapshot test: it must never skip. `make test` and CI install httpx and
    # the mcp SDK so it runs; a missing SDK is an ImportError here, a red test.
    from chronicle.mcp_server import mcp

    tools = asyncio.run(mcp.list_tools())
    assert {t.name: list(t.input_schema["properties"]) for t in tools} == TOOLS
    assert all(t.description for t in tools)


def test_client_sends_the_api_bearer_when_a_token_is_set(monkeypatch):
    import importlib

    from chronicle import mcp_server
    monkeypatch.setenv("CHRONICLE_API_TOKEN", "s3cret")
    importlib.reload(mcp_server)
    assert mcp_server._client.headers["authorization"] == "Bearer s3cret"
    monkeypatch.delenv("CHRONICLE_API_TOKEN")
    importlib.reload(mcp_server)
    assert "authorization" not in mcp_server._client.headers


def test_a_refused_question_tells_the_caller_why(monkeypatch):
    import httpx
    import pytest

    from chronicle import mcp_server
    monkeypatch.setattr(mcp_server, "_client", httpx.AsyncClient(base_url="http://api", transport=httpx.MockTransport(
        lambda req: httpx.Response(404, json={"detail": "no events found in that window for those sources"}))))
    from mcp.server.mcpserver.exceptions import ToolError
    with pytest.raises(ToolError, match="no events found"):   # through the SDK, which hides any other error's text
        asyncio.run(mcp_server.mcp.call_tool("lifeline_ask", {"question": "How long did I code yesterday?"}))
