"""Minimal Solidity ABI codec: uintN, address, bool, bytesN, bytes, string, tuples, T[]."""

from Crypto.Hash import keccak as _keccak


def keccak256(data: bytes) -> bytes:
    return _keccak.new(digest_bits=256, data=data).digest()


def selector(signature: str) -> bytes:
    return keccak256(signature.encode())[:4]


def split_top(inner: str) -> list[str]:
    parts, depth, start = [], 0, 0
    for i, ch in enumerate(inner):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(inner[start:i])
            start = i + 1
    parts.append(inner[start:])
    return [p for p in parts if p]


def is_dynamic(t: str) -> bool:
    if t.endswith("[]") or t in ("bytes", "string"):
        return True
    if t.startswith("("):
        return any(is_dynamic(c) for c in split_top(t[1:-1]))
    return False


def head_size(t: str) -> int:
    if is_dynamic(t):
        return 32
    if t.startswith("("):
        return sum(head_size(c) for c in split_top(t[1:-1]))
    return 32


def word(value: int) -> bytes:
    return value.to_bytes(32, "big")


def encode_static_atom(t: str, v) -> bytes:
    if t.startswith("uint"):
        bits = int(t[4:] or 256)
        if not 0 <= v < 1 << bits:
            raise ValueError(f"{v} out of range for {t}")
        return word(v)
    if t == "address":
        b = bytes.fromhex(v[2:]) if isinstance(v, str) else v
        if len(b) != 20:
            raise ValueError(f"bad address {v}")
        return b.rjust(32, b"\0")
    if t == "bool":
        return word(int(bool(v)))
    if t.startswith("bytes"):
        b = bytes.fromhex(v[2:]) if isinstance(v, str) else v
        if len(b) != int(t[5:]):
            raise ValueError(f"bad {t} length")
        return b.ljust(32, b"\0")
    raise ValueError(f"unsupported type {t}")


def encode_one(t: str, v) -> bytes:
    if t in ("bytes", "string"):
        b = v.encode() if isinstance(v, str) and t == "string" else (bytes.fromhex(v[2:]) if isinstance(v, str) else v)
        return word(len(b)) + b.ljust((len(b) + 31) // 32 * 32, b"\0")
    if t.endswith("[]"):
        return word(len(v)) + encode([t[:-2]] * len(v), v)
    if t.startswith("("):
        return encode(split_top(t[1:-1]), v)
    return encode_static_atom(t, v)


def encode(types: list[str], values) -> bytes:
    if len(types) != len(values):
        raise ValueError("arity mismatch")
    head_len = sum(head_size(t) for t in types)
    heads, tails = [], []
    for t, v in zip(types, values):
        if is_dynamic(t):
            heads.append(word(head_len + sum(len(x) for x in tails)))
            tails.append(encode_one(t, v))
        else:
            heads.append(encode_one(t, v))
    return b"".join(heads) + b"".join(tails)


def decode(types: list[str], data: bytes) -> list:
    out, pos = [], 0
    for t in types:
        if is_dynamic(t):
            out.append(decode_one(t, data, int.from_bytes(data[pos:pos + 32], "big")))
            pos += 32
        else:
            out.append(decode_one(t, data, pos))
            pos += head_size(t)
    return out


def decode_one(t: str, data: bytes, pos: int):
    if t in ("bytes", "string"):
        n = int.from_bytes(data[pos:pos + 32], "big")
        b = data[pos + 32:pos + 32 + n]
        return b.decode() if t == "string" else "0x" + b.hex()
    if t.endswith("[]"):
        n = int.from_bytes(data[pos:pos + 32], "big")
        return decode([t[:-2]] * n, data[pos + 32:])
    if t.startswith("("):
        return decode(split_top(t[1:-1]), data[pos:])
    w = data[pos:pos + 32]
    if t.startswith("uint"):
        return int.from_bytes(w, "big")
    if t == "address":
        return "0x" + w[12:].hex()
    if t == "bool":
        return w[-1] == 1
    if t.startswith("bytes"):
        return "0x" + w[:int(t[5:])].hex()
    raise ValueError(f"unsupported type {t}")
