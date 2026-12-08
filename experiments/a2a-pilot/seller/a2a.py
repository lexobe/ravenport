"""A2A 0.3.0 JSON-RPC envelope (negotiation §6): each Ravenport message rides in one DataPart of a Message."""

import json
import uuid

from .codec import EXTENSION_URI


def message(msgs: list[dict], role: str, context_id: str | None, text: str | None = None) -> dict:
    parts = [{"kind": "data", "data": m} for m in msgs]
    if text:
        parts.append({"kind": "text", "text": text})
    out = {"kind": "message", "role": role, "messageId": str(uuid.uuid4()), "parts": parts}
    if context_id:
        out["contextId"] = context_id
    if msgs:
        out["extensions"] = [EXTENSION_URI]
    return out


def request(msgs: list[dict], context_id: str | None, text: str | None = None) -> bytes:
    body = {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": "message/send",
            "params": {"message": message(msgs, "user", context_id, text)}}
    return json.dumps(body).encode()


def response(req_id, msgs: list[dict], context_id: str | None, text: str | None = None) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": req_id, "result": message(msgs, "agent", context_id, text)}).encode()


def error(req_id, code: int, text: str) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": text}}).encode()


def data_parts(msg) -> list:
    """Ravenport message objects in a Message: DataParts marked `kind: data` (A2A 0.3) or `mediaType:
    application/json` (newer A2A), whose data carries a `ravenport.*` type."""
    if not isinstance(msg, dict) or not isinstance(msg.get("parts"), list):
        return []
    out = []
    for p in msg["parts"]:
        if not isinstance(p, dict) or not isinstance(p.get("data"), dict):
            continue
        if p.get("kind") == "data" or p.get("mediaType") == "application/json":
            if str(p["data"].get("type", "")).startswith("ravenport."):
                out.append(p["data"])
    return out


def parse_request(body: bytes) -> tuple[object, dict]:
    """(JSON-RPC id, the params.message) or ValueError with a JSON-RPC error code in args[1]."""
    try:
        req = json.loads(body)
    except ValueError:
        raise ValueError("parse error", -32700, None) from None
    if not isinstance(req, dict) or req.get("jsonrpc") != "2.0":
        raise ValueError("invalid request", -32600, None)
    rid = req.get("id")
    if req.get("method") != "message/send":
        raise ValueError(f"method not found: {req.get('method')}", -32601, rid)
    msg = (req.get("params") or {}).get("message") if isinstance(req.get("params"), dict) else None
    if not isinstance(msg, dict):
        raise ValueError("params.message must be an A2A Message", -32602, rid)
    return rid, msg


def parse_response(body: bytes) -> dict | None:
    """The result Message of a JSON-RPC response, or None when there is none."""
    try:
        out = json.loads(body)
    except ValueError:
        return None
    res = out.get("result") if isinstance(out, dict) else None
    return res if isinstance(res, dict) else None
