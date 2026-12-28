"""Tests for standard MCP Server tool registration and execution."""

from __future__ import annotations

import asyncio
import json

from resona.mcp_server import create_mcp_server


def test_mcp_server_registers_all_core_tools() -> None:
    mcp = create_mcp_server()
    tools = asyncio.run(mcp.list_tools())
    names = {t.name for t in tools}
    expected = {
        "identify_bgm",
        "batch_identify_bgm",
        "tracklist_bgm",
        "verify_bgm_candidate",
        "mine_bilibili_music_clues",
        "index_local_music_library",
        "check_resona_environment",
    }
    assert expected.issubset(names)


def test_mcp_environment_tool_returns_valid_json() -> None:
    mcp = create_mcp_server()
    result = asyncio.run(mcp.call_tool("check_resona_environment", {}))
    # Support both mcp 2.x CallToolResult (.content) and mcp 1.x tuple/list return
    if hasattr(result, "content"):
        content = result.content
    elif isinstance(result, tuple):
        content = result[0]
    else:
        content = result
    text = content[0].text
    payload = json.loads(text)
    assert payload["ffmpeg"] is True
    assert "ncm" in payload["engines"]
    assert "shazam" in payload["engines"]
