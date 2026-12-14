"""Contract tests for the Creative Media MCP stdio entrypoint."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

from aria_creative import mcp_server


def test_stdio_initialization_preserves_supported_client_version_and_lists_tools():
    request = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    root = Path(__file__).resolve().parents[1] / "python"
    result = subprocess.run(
        [sys.executable, "-m", "aria_creative.mcp_server"],
        env={**os.environ, "PYTHONPATH": str(root)},
        input="\n".join(map(json.dumps, request)) + "\n",
        text=True,
        capture_output=True,
        check=True,
        timeout=15,
    )
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    assert [reply["id"] for reply in replies] == [1, 2]
    assert replies[0]["result"]["protocolVersion"] == "2024-11-05"
    assert "creative_video_poll" in {tool["name"] for tool in replies[1]["result"]["tools"]}


@pytest.mark.parametrize(("provider_payload", "expected_error"), [
    ({"success": False, "status": "FAILED", "error": "sandbox job failed"}, True),
    ({"success": True, "status": "RUNNING"}, False),
])
def test_mcp_reports_provider_outcome_and_keeps_structured_details(monkeypatch, provider_payload, expected_error):
    poll = Mock(return_value=provider_payload)
    monkeypatch.setattr(mcp_server.runway_video_client, "poll_video", poll)
    response = mcp_server.dispatch({
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "creative_video_poll", "arguments": {"provider": "runway", "task_id": "test-only"}},
    })
    assert response["result"]["isError"] is expected_error
    assert json.loads(response["result"]["content"][0]["text"]) == provider_payload
    poll.assert_called_once_with("test-only", download=False)


@pytest.mark.parametrize(("name", "function", "args"), [
    ("creative_video_submit", "submit_video", {"prompt": "test"}),
    ("creative_video_poll", "poll_video", {"task_id": "test-only"}),
])
def test_mcp_rejects_unknown_video_provider_without_calling_a_backend(monkeypatch, name, function, args):
    fake = Mock(return_value={"success": True})
    monkeypatch.setattr(mcp_server.runway_video_client, function, fake)
    response = mcp_server.dispatch({
        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
        "params": {"name": name, "arguments": {"provider": "typo", **args}},
    })
    assert response["result"]["isError"] is True
    assert "provider" in response["result"]["content"][0]["text"]
    fake.assert_not_called()


def test_mcp_canva_upload_reports_missing_file_without_provider_call(tmp_path):
    missing = tmp_path / "missing.png"
    result = mcp_server.dispatch({
        "jsonrpc": "2.0", "id": 5, "method": "tools/call",
        "params": {"name": "creative_canva_upload_asset", "arguments": {"file_path": str(missing)}},
    })["result"]
    assert result["isError"] is True
    assert json.loads(result["content"][0]["text"]) == {
        "success": False,
        "error": f"File not found: {missing}",
    }


def test_canva_autofill_forwards_public_arguments(monkeypatch):
    autofill = Mock(return_value={"success": True, "design_id": "mock-design"})
    monkeypatch.setattr(mcp_server.canva_client, "autofill_design", autofill)
    data = {"headline": {"type": "text", "text": "Synthetic review"}}
    result = mcp_server.dispatch({
        "jsonrpc": "2.0", "id": 6, "method": "tools/call",
        "params": {"name": "creative_canva_autofill", "arguments": {"brand_template_id": "template", "data": data}},
    })["result"]
    assert result["isError"] is False
    autofill.assert_called_once_with("template", data)


@pytest.mark.parametrize("confirmation", [None, False, "true", 1])
def test_paid_image_call_requires_literal_boolean_confirmation(monkeypatch, confirmation):
    generate = Mock(side_effect=AssertionError("paid backend must not be called"))
    monkeypatch.setattr(mcp_server.openai_image_client, "generate_image", generate)
    result = mcp_server.dispatch({
        "jsonrpc": "2.0", "id": 7, "method": "tools/call",
        "params": {"name": "creative_image_generate", "arguments": {"prompt": "sample", "confirmed": confirmation}},
    })["result"]
    assert result["isError"] is True
    generate.assert_not_called()


def test_confirmed_image_mcp_saves_distinct_real_artifacts_with_mocked_provider(monkeypatch, tmp_path):
    import base64

    monkeypatch.setenv("ARIA_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "mock-key-not-for-live-use")
    monkeypatch.delenv("ARIA_OPENAI_IMAGE_MODEL", raising=False)
    response = Mock(status_code=200)
    raw = b"mock-provider-image"
    response.json.return_value = {"data": [{"b64_json": base64.b64encode(raw).decode()}]}
    post = Mock(return_value=response)
    monkeypatch.setattr("requests.post", post)
    payloads = []
    for i in range(2):
        result = mcp_server.dispatch({
            "jsonrpc": "2.0", "id": 8 + i, "method": "tools/call",
            "params": {"name": "creative_image_generate", "arguments": {"prompt": "sample", "confirmed": True}},
        })["result"]
        assert result["isError"] is False, result
        entry = json.loads(result["content"][0]["text"])
        path = Path(entry["path"])
        assert path.parent == tmp_path / "artifacts" / "image"
        assert path.read_bytes() == raw
        payloads.append(path)
    assert payloads[0] != payloads[1]
    assert post.call_count == 2



def test_mcp_image_estimate_does_not_submit_a_provider_request(monkeypatch):
    monkeypatch.delenv("ARIA_OPENAI_IMAGE_MODEL", raising=False)
    post = Mock(side_effect=AssertionError("estimates must not call a paid backend"))
    monkeypatch.setattr("requests.post", post)
    result = mcp_server.dispatch({
        "jsonrpc": "2.0", "id": 10, "method": "tools/call",
        "params": {"name": "creative_image_estimate_cost", "arguments": {"size": "1024x1024", "quality": "low"}},
    })["result"]
    assert result["isError"] is False, result
    estimate = json.loads(result["content"][0]["text"])
    assert estimate["provider"] == "openai"
    assert estimate["estimated_cost_usd"] > 0
    post.assert_not_called()
