"""A2A 0.3.0 JSON-RPC envelopes carrying one Ravenport message in a DataPart (negotiation §6)."""

import json
import uuid

from .listings import NEGOTIATION_EXT
from .model import TYPES


def _message(role: str, context_id: str, obj: dict | None, text: str | None = None) -> dict:
    parts = []
    if obj is not None:
        parts.append({"kind": "data", "data": obj})
    if text:
        parts.append({"kind": "text", "text": text})
    return {"kind": "message", "role": role, "messageId": str(uuid.uuid4()), "contextId": context_id, "parts": parts,
            "extensions": [NEGOTIATION_EXT] if obj is not None else []}


def request(obj: dict, context_id: str) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": "message/send",
                       "params": {"message": _message("user", context_id, obj)}}).encode()


def response(rpc_id, context_id: str, obj: dict | None, text: str | None = None) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": rpc_id, "result": _message("agent", context_id, obj, text)}).encode()


def error(rpc_id, code: int, message: str) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}).encode()


def ravenport_parts(message) -> list[dict]:
    """Every DataPart (`kind: "data"` or `mediaType: application/json`) holding a Ravenport message object."""
    if not isinstance(message, dict):
        return []
    out = []
    for p in message.get("parts") or []:
        if not isinstance(p, dict) or not (p.get("kind") == "data" or p.get("mediaType") == "application/json"):
            continue
        data = p.get("data")
        if isinstance(data, dict) and data.get("type") in TYPES:
            out.append(data)
    return out


def ravenport_part(message) -> dict | None:
    """The Ravenport message of an A2A Message that carries exactly one (negotiation §6), else None."""
    parts = ravenport_parts(message)
    return parts[0] if len(parts) == 1 else None


def parse_request(body: bytes) -> tuple[object, dict]:
    """(JSON-RPC id, A2A message) of a message/send request; raises ValueError otherwise."""
    req = json.loads(body)
    if not isinstance(req, dict) or req.get("method") != "message/send":
        raise ValueError("not a message/send request")
    message = (req.get("params") or {}).get("message")
    if not isinstance(message, dict):
        raise ValueError("params.message is not an A2A Message")
    return req.get("id"), message


def parse_response(raw: bytes) -> dict | None:
    """The A2A Message in a JSON-RPC result, or None."""
    try:
        out = json.loads(raw)
    except ValueError:
        return None
    result = out.get("result") if isinstance(out, dict) else None
    return result if isinstance(result, dict) and result.get("kind", "message") == "message" else None
