"""Stdio MCP server exposing creative & media tools (Figma, Canva, OpenAI Images, Kling, Runway)."""
from __future__ import annotations

import json
import sys
from typing import Any, Dict

from . import (
    canva_client,
    doctor,
    figma_client,
    kling_video_client,
    openai_image_client,
    runway_video_client,
)

DEFAULT_PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", DEFAULT_PROTOCOL_VERSION)


def _video_client(provider: str) -> Any:
    if provider == "kling":
        return kling_video_client
    if provider == "runway":
        return runway_video_client
    raise ValueError("provider must be kling or runway")


TOOLS = [
    {
        "name": "creative_doctor",
        "description": "Check local provider setup and Python dependencies without contacting providers.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "creative_figma_summary",
        "description": "Read-only Figma file summary by file key.",
        "inputSchema": {
            "type": "object",
            "properties": {"file_key": {"type": "string"}},
            "required": ["file_key"],
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
    },
    {
        "name": "creative_figma_comments",
        "description": "List comments on a Figma file.",
        "inputSchema": {
            "type": "object",
            "properties": {"file_key": {"type": "string"}},
            "required": ["file_key"],
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
    },
    {
        "name": "creative_canva_autofill",
        "description": "Autofill a Canva brand template with text/image fields.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "brand_template_id": {"type": "string"},
                "data": {"type": "object"},
            },
            "required": ["brand_template_id", "data"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
    },
    {
        "name": "creative_canva_upload_asset",
        "description": "Upload a local image asset to Canva.",
        "inputSchema": {
            "type": "object",
            "properties": {"file_path": {"type": "string"}},
            "required": ["file_path"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
    },
    {
        "name": "creative_image_estimate_cost",
        "description": "Get an illustrative image cost estimate without submitting a paid request.",
        "inputSchema": {
            "type": "object",
            "properties": {"size": {"type": "string"}, "quality": {"type": "string"}},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "creative_image_generate",
        "description": "Generate a paid image and return an artifact path. Estimate the cost and obtain explicit user approval first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "size": {"type": "string"},
                "quality": {"type": "string"},
                "confirmed": {"type": "boolean", "description": "True only after explicit user approval of the paid request."},
            },
            "required": ["prompt", "confirmed"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
    },
    {
        "name": "creative_image_edit",
        "description": "Edit a local image with the paid OpenAI Images API. Estimate the cost and obtain explicit user approval first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_path": {"type": "string"},
                "prompt": {"type": "string"},
                "size": {"type": "string"},
                "quality": {"type": "string"},
                "confirmed": {"type": "boolean", "description": "True only after explicit user approval of the paid request."},
            },
            "required": ["image_path", "prompt", "confirmed"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
    },
    {
        "name": "creative_video_submit",
        "description": "Submit a video generation job to Kling or Runway.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "provider": {"type": "string", "enum": ["kling", "runway"]},
                "prompt": {"type": "string"},
                "duration": {"type": "integer"},
            },
            "required": ["provider", "prompt"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
    },
    {
        "name": "creative_video_poll",
        "description": "Poll a Kling or Runway video generation job status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "provider": {"type": "string", "enum": ["kling", "runway"]},
                "task_id": {"type": "string"},
            },
            "required": ["provider", "task_id"],
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
    },
]


def call_tool(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if name == "creative_doctor":
        if args:
            raise ValueError("creative_doctor takes no arguments")
        return doctor.report()
    if name == "creative_figma_summary":
        return figma_client.get_file_summary(args["file_key"])
    if name == "creative_figma_comments":
        return figma_client.list_comments(args["file_key"])
    if name == "creative_canva_autofill":
        return canva_client.autofill_design(args["brand_template_id"], args["data"])
    if name == "creative_canva_upload_asset":
        return canva_client.upload_asset(args["file_path"])
    if name == "creative_image_estimate_cost":
        return openai_image_client.estimate_cost(
            size=args.get("size", "1024x1536"), quality=args.get("quality", "high"),
            model=openai_image_client.resolve_image_model(), provider="openai",
        )
    if name in {"creative_image_generate", "creative_image_edit"}:
        if args.get("confirmed") is not True:
            raise ValueError("estimate the cost and get explicit user approval before setting confirmed=true")
        image_options = {
            "size": args.get("size", "1024x1536"),
            "quality": args.get("quality", "high"),
            "model": openai_image_client.resolve_image_model(),
            "confirmed": True,
        }
        if name == "creative_image_generate":
            return openai_image_client.generate_image(args["prompt"], provider="openai", **image_options)
        return openai_image_client.edit_image(args["image_path"], args["prompt"], **image_options)
    if name == "creative_video_submit":
        mod = _video_client(args.get("provider", ""))
        return mod.submit_video(args["prompt"], duration=args.get("duration", 5))
    if name == "creative_video_poll":
        mod = _video_client(args.get("provider", ""))
        return mod.poll_video(args["task_id"], download=False)
    raise ValueError(f"Unknown tool: {name}")


def dispatch(msg: Dict[str, Any]) -> Dict[str, Any] | None:
    method = msg.get("method")
    if "id" not in msg:
        return None
    reply: Dict[str, Any] = {"jsonrpc": "2.0", "id": msg["id"]}
    if method == "initialize":
        requested = (msg.get("params") or {}).get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
        return {
            **reply,
            "result": {
                "protocolVersion": version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "aria-creative-media", "version": "0.1.0"},
            },
        }
    if method == "ping":
        return {**reply, "result": {}}
    if method == "tools/list":
        return {**reply, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params") or {}
        try:
            res = call_tool(str(params.get("name") or ""), dict(params.get("arguments") or {}))
            return {
                **reply,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                    "isError": res.get("success") is False,
                },
            }
        except Exception as exc:
            return {
                **reply,
                "result": {"content": [{"type": "text", "text": str(exc)}], "isError": True},
            }
    return {**reply, "error": {"code": -32601, "message": "Method not found"}}


def main() -> None:
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            resp = dispatch(json.loads(line))
        except Exception:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if resp is not None:
            print(json.dumps(resp, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
