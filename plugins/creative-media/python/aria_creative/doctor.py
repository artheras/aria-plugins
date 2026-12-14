"""Offline readiness report. Never authenticate or contact providers."""
from __future__ import annotations

from importlib.util import find_spec
import json
import math
import os
import time
from typing import Any

from . import openai_image_client
from ._compat import providers_file


def _mapping(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _present(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _setting(name: str) -> bool:
    return _present(os.getenv(name))


def report() -> dict:
    """Return setup metadata only: never include token values or config contents."""
    try:
        config = json.loads(providers_file().read_text(encoding="utf-8"))
        if not isinstance(config, dict) or any(
            section in config and not isinstance(config[section], dict) for section in ("data", "llm")
        ):
            raise ValueError("invalid configuration structure")
        config_status = "loaded"
    except FileNotFoundError:
        config, config_status = {}, "missing"
    except (OSError, ValueError, RecursionError):
        config, config_status = {}, "unreadable_or_invalid"

    data = _mapping(config.get("data"))
    llm = _mapping(config.get("llm"))
    dependencies = {
        name: find_spec(module) is not None
        for name, module in (("requests", "requests"), ("Pillow", "PIL"), ("PyJWT", "jwt"))
    }

    def credential(name: str, variable: str) -> bool:
        return _setting(variable) or any(_present(_mapping(section.get(name)).get("api_key")) for section in (llm, data))

    def provider(config_state: str, hint: str, *requires: str) -> dict:
        missing = [name for name in ("requests", *requires) if not dependencies[name]]
        return {
            "status": "missing_dependencies" if missing else config_state,
            "credential_status": config_state,
            "missing_dependencies": missing,
            "next_step": f"Install {', '.join(missing)} in the MCP Python environment." if missing else hint,
        }

    figma_ready = _setting("FIGMA_API_KEY") or _present(_mapping(data.get("figma")).get("api_key"))
    runway_ready = credential("runway", "RUNWAYML_API_SECRET")
    openai_ready = credential("openai", "OPENAI_API_KEY")
    openai_state = "configured" if openai_ready else "not_configured"
    openai_hint = "Set OPENAI_API_KEY in the MCP environment."
    if openai_ready:
        try:
            openai_image_client.resolve_image_model()
            openai_hint = "Use the estimate tool before an explicitly approved paid image request."
        except ValueError:
            openai_state = "invalid_model"
            openai_hint = "Set ARIA_OPENAI_IMAGE_MODEL to a supported OpenAI image model or unset it."

    kling = _mapping(data.get("kling"))
    env_pair = [_setting("KLING_ACCESS_KEY"), _setting("KLING_SECRET_KEY")]
    file_pair = [_present(kling.get(key)) for key in ("access_key", "secret_key")]
    kling_state = (
        "configured" if all(env_pair) or all(file_pair) else "incomplete"
        if any(env_pair + file_pair) else "not_configured"
    )

    canva = _mapping(data.get("canva"))
    try:
        expiry = float(canva.get("expires_at", 0))
        if not math.isfinite(expiry):
            expiry = 0
    except (TypeError, ValueError, OverflowError):
        expiry = 0
    if not _present(canva.get("access_token")):
        canva_state, canva_hint = "not_configured", "Connect Canva using /canva connect."
    elif expiry - time.time() > 60:
        canva_state, canva_hint = "configured", "Local expiry is current; provider scopes are not checked here."
    elif all(_present(canva.get(key)) for key in ("refresh_token", "client_id", "client_secret")):
        canva_state, canva_hint = "refresh_available", "The first Canva call may refresh the access token."
    else:
        canva_state, canva_hint = "reconnect_required", "Reconnect Canva; the cached access token is expired or near expiry."

    return {
        "mode": "offline",
        "provider_access_verified": False,
        "provider_config": config_status,
        "dependencies": dependencies,
        "providers": {
            "figma": provider("configured" if figma_ready else "not_configured", "Figma file reads still require provider authorization." if figma_ready else "Set FIGMA_API_KEY in the MCP environment."),
            "canva": provider(canva_state, canva_hint),
            "openai_images": provider(openai_state, openai_hint),
            "openai_image_edit": provider(openai_state, openai_hint, "Pillow"),
            "kling": provider(kling_state, "Kling video requests may incur charges." if kling_state == "configured" else "Configure both KLING_ACCESS_KEY and KLING_SECRET_KEY in the same source.", "PyJWT"),
            "runway": provider("configured" if runway_ready else "not_configured", "Runway video requests may incur charges." if runway_ready else "Set RUNWAYML_API_SECRET in the MCP environment."),
        },
    }


def main() -> None:
    print(json.dumps(report(), indent=2))


if __name__ == "__main__":
    main()
