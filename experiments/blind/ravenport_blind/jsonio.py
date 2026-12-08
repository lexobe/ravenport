"""vectors.json writes every Solidity uint as a decimal string; these keys are converted back to int on load."""

UINT_KEYS = {"role", "agentId", "dueSec", "revSec", "disSec", "listingKind", "kind", "chainId", "price",
             "clientAgentId", "contractorAgentId", "expiresAt", "amount"}


def to_json(obj):
    if isinstance(obj, dict):
        return {k: to_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_json(v) for v in obj]
    if isinstance(obj, int) and not isinstance(obj, bool):
        return str(obj)
    return obj


def from_json(obj):
    if isinstance(obj, dict):
        return {k: int(v) if k in UINT_KEYS and isinstance(v, str) else from_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [from_json(v) for v in obj]
    return obj
