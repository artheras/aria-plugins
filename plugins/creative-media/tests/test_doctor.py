import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

from aria_creative import doctor, figma_client, mcp_server


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("ARIA_CONFIG_DIR", str(tmp_path))
    for name in (
        "FIGMA_API_KEY", "OPENAI_API_KEY", "RUNWAYML_API_SECRET",
        "KLING_ACCESS_KEY", "KLING_SECRET_KEY", "ARIA_OPENAI_IMAGE_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(doctor, "find_spec", lambda _name: object())
    network = Mock(side_effect=AssertionError("doctor must not access the network"))
    monkeypatch.setattr("requests.get", network)
    monkeypatch.setattr("requests.post", network)
    yield tmp_path
    network.assert_not_called()


def test_unconfigured_and_invalid_provider_file_states(isolated):
    missing = doctor.report()
    assert missing["provider_config"] == "missing"
    assert all(tool["status"] == "not_configured" for tool in missing["providers"].values())
    config = isolated / "providers.json"
    config.write_text('{"data": "bad-shape"}')
    assert doctor.report()["provider_config"] == "unreadable_or_invalid"
    config.write_text("not json")
    assert doctor.report()["provider_config"] == "unreadable_or_invalid"


def test_reporting_no_secrets_and_no_mix_of_kling_credentials(isolated, monkeypatch):
    monkeypatch.setenv("KLING_SECRET_KEY", "not-reported-env")
    monkeypatch.setenv("RUNWAYML_API_SECRET", "not-reported-runway")
    monkeypatch.setattr(doctor.time, "time", lambda: 500)
    config = isolated / "providers.json"
    content = {
        "data": {
            "figma": {"api_key": "not-reported-figma"},
            "kling": {"access_key": "not-reported-file"},
            "canva": {"access_token": "not-reported-canva", "expires_at": 520,
                      "refresh_token": "not-reported-refresh", "client_id": "id",
                      "client_secret": "not-reported-secret"},
        }
    }
    config.write_text(json.dumps(content))
    before = config.read_bytes()
    report = doctor.report()
    assert report["provider_access_verified"] is False
    assert report["providers"]["canva"]["status"] == "refresh_available"
    assert report["providers"]["runway"]["status"] == "configured"
    assert report["providers"]["kling"]["status"] == "incomplete"
    assert report["providers"]["figma"]["status"] == "configured"
    assert figma_client._headers() == {"X-Figma-Token": "not-reported-figma"}
    assert "not-reported" not in json.dumps(report)
    assert config.read_bytes() == before


@pytest.mark.parametrize("expiry", ["garbage", "NaN", "Infinity", None])
def test_unusable_canva_expiration_does_not_mask_reconnect(isolated, expiry):
    (isolated / "providers.json").write_text(json.dumps({
        "data": {"canva": {"access_token": "test-only", "expires_at": expiry}},
    }))
    assert doctor.report()["providers"]["canva"]["status"] == "reconnect_required"


def test_dependency_and_invalid_model_report(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setenv("ARIA_OPENAI_IMAGE_MODEL", "unsupported-model-value")
    monkeypatch.setattr(doctor, "find_spec", lambda module: None if module in {"PIL", "jwt"} else object())
    result = doctor.report()
    assert result["providers"]["openai_images"]["status"] == "invalid_model"
    assert result["providers"]["openai_image_edit"]["status"] == "missing_dependencies"
    assert result["providers"]["openai_image_edit"]["credential_status"] == "invalid_model"
    assert result["providers"]["kling"]["missing_dependencies"] == ["PyJWT"]
    assert "unsupported-model-value" not in json.dumps(result)


def test_doctor_via_actual_cli_and_mcp_stdio(isolated):
    root = Path(__file__).resolve().parents[1] / "python"
    kwargs = dict(
        env={**os.environ, "PYTHONPATH": str(root)},
        text=True, capture_output=True, check=True, timeout=10,
    )
    standalone = subprocess.run([sys.executable, "-m", "aria_creative.doctor"], **kwargs)
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "creative_doctor"}}
    stdio = subprocess.run(
        [sys.executable, "-m", "aria_creative.mcp_server"],
        input=json.dumps(request) + "\n", **kwargs,
    )
    result = json.loads(stdio.stdout)["result"]
    assert result["isError"] is False
    assert json.loads(result["content"][0]["text"]) == json.loads(standalone.stdout)
    tool = next(tool for tool in mcp_server.TOOLS if tool["name"] == "creative_doctor")
    assert tool["annotations"]["readOnlyHint"] is True
    assert tool["annotations"]["openWorldHint"] is False
