#!/usr/bin/env python3
"""Fails when a file git would commit, outside lib/, holds part of NESP's non-public interface.

NESP is private. Its public interface (nesp#9, SPEC §9) is getOrder, createOrder, createAndDeposit and acceptOrder,
and the events OrderCreated, EscrowDeposited, ForfeitPolicySet and Accepted. For every other function, error and
event in the locally built ABI (.nesp/NESPCore.json) this looks, in every file `git ls-files` lists or would add
(tracked, or untracked and not ignored), outside lib/, for:

  - its canonical signature, e.g. name(uint256,address), written out;
  - a Solidity declaration with that signature (function, error, event, or a public state variable's getter),
    whatever its parameter names, in any .sol file;
  - its selector (functions, errors) or topic (events) as hex;
  - a function's name as a string literal ("name", 'name' or "name(..."), the way a test calls it by name.

Only two functions may be called by name, with their signature looked up in the artifact at run time: cancelOrder,
which cli/ and the A2A pilot use to cancel the orders they leave open, and depositEscrow, which SPEC §7.2 prints. A
name outside a quoted string, such as a lifecycle event name SPEC prints in a Markdown code span, is not reported. Items OpenZeppelin also declares under lib/ count as
public. Needs .nesp/ (exit 2 without it,
which is not a pass); CI has no .nesp/, so run it locally before pushing:

  python3 -I script/nesp-leakcheck.py
"""

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ARTIFACT = ROOT / ".nesp" / "NESPCore.json"
PUBLIC = {"getOrder", "createOrder", "createAndDeposit", "acceptOrder",
          "OrderCreated", "EscrowDeposited", "ForfeitPolicySet", "Accepted"}
CALLABLE_BY_NAME = {"cancelOrder", "depositEscrow"}

# ---------------------------------------------------------------- keccak-256 (no third-party package needed)

_RC = [0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000, 0x000000000000808B,
       0x0000000080000001, 0x8000000080008081, 0x8000000000008009, 0x000000000000008A, 0x0000000000000088,
       0x0000000080008009, 0x000000008000000A, 0x000000008000808B, 0x800000000000008B, 0x8000000000008089,
       0x8000000000008003, 0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
       0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008]
_ROT = [[0, 36, 3, 41, 18], [1, 44, 10, 45, 2], [62, 6, 43, 15, 61], [28, 55, 25, 21, 56], [27, 20, 39, 8, 14]]
_MASK = (1 << 64) - 1


def _rol(x, n):
    return ((x << n) | (x >> (64 - n))) & _MASK if n else x


def _permute(a):
    for rc in _RC:
        c = [a[x][0] ^ a[x][1] ^ a[x][2] ^ a[x][3] ^ a[x][4] for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rol(c[(x + 1) % 5], 1) for x in range(5)]
        a = [[a[x][y] ^ d[x] for y in range(5)] for x in range(5)]
        b = [[0] * 5 for _ in range(5)]
        for x in range(5):
            for y in range(5):
                b[y][(2 * x + 3 * y) % 5] = _rol(a[x][y], _ROT[x][y])
        a = [[b[x][y] ^ (~b[(x + 1) % 5][y] & b[(x + 2) % 5][y]) for y in range(5)] for x in range(5)]
        a[0][0] ^= rc
    return a


def keccak256(data: bytes) -> bytes:
    rate = 136
    msg = bytearray(data) + b"\x01"
    msg += b"\x00" * (-len(msg) % rate)
    msg[-1] |= 0x80
    a = [[0] * 5 for _ in range(5)]
    for off in range(0, len(msg), rate):
        block = msg[off:off + rate]
        for i in range(rate // 8):
            a[i % 5][i // 5] ^= int.from_bytes(block[8 * i:8 * i + 8], "little")
        a = _permute(a)
    return b"".join(a[i % 5][i // 5].to_bytes(8, "little") for i in range(4))


assert keccak256(b"").hex() == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
assert keccak256(b"transfer(address,uint256)")[:4].hex() == "a9059cbb"

# ---------------------------------------------------------------- signatures


def abi_type(item):
    t = item["type"]
    if t.startswith("tuple"):
        return "(" + ",".join(abi_type(c) for c in item["components"]) + ")" + t[len("tuple"):]
    return t


def non_public(abi):
    """(kind, name, signature) for every function, error and event outside the public interface."""
    out = []
    for item in abi:
        if item["type"] in ("function", "error", "event") and item["name"] not in PUBLIC:
            out.append((item["type"], item["name"],
                        f"{item['name']}({','.join(abi_type(i) for i in item['inputs'])})"))
    return out


ELEMENTARY = re.compile(r"^(address|bool|string|bytes\d*|u?int\d*|byte)(\[\d*\])*$")
LOCATIONS = {"memory", "calldata", "storage", "indexed", "payable"}


def norm_type(t):
    t = re.sub(r"^uint(?=$|\[)", "uint256", t)
    t = re.sub(r"^int(?=$|\[)", "int256", t)
    return re.sub(r"^byte(?=$|\[)", "bytes1", t)


def split_top(s):
    parts, depth, cur = [], 0, ""
    for ch in s:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur)
    return parts


def param_types(params):
    """Canonical types of a Solidity parameter list, or None if one is a struct or another user type."""
    types = []
    for p in split_top(params):
        words = [w for w in p.replace("\n", " ").split() if w not in LOCATIONS]
        if not words or not ELEMENTARY.match(words[0]):
            return None
        types.append(norm_type(words[0]))
    return types


def balanced(text, start):
    """The text inside the parentheses that open at text[start]."""
    depth = 0
    for i in range(start, len(text)):
        depth += text[i] == "("
        depth -= text[i] == ")"
        if depth == 0:
            return text[start + 1:i]
    return None


DECL = re.compile(r"\b(function|error|event)\s+([A-Za-z_$][\w$]*)\s*\(")
GETTER = re.compile(r"\b(address|bool|string|bytes\d*|u?int\d*)\s+public\s+(?:constant\s+|immutable\s+)?([A-Za-z_]\w*)\s*[=;]")
MAPPING_GETTER = re.compile(r"\bmapping\s*\(")


def declared_signatures(text):
    """Signatures that Solidity source declares: functions, errors, events and public getters."""
    sigs = []
    for m in DECL.finditer(text):
        inner = balanced(text, m.end() - 1)
        types = None if inner is None else param_types(inner)
        if types is not None:
            sigs.append((m.start(), f"{m.group(2)}({','.join(types)})"))
    for m in GETTER.finditer(text):
        sigs.append((m.start(), f"{m.group(2)}()"))
    covered = -1
    for m in MAPPING_GETTER.finditer(text):
        if m.start() < covered:
            continue  # a mapping nested in one already read
        inner = balanced(text, m.end() - 1)
        if inner is None:
            continue
        covered = m.end() + len(inner) + 1
        keys = []
        while inner is not None:
            key, _, rest = inner.partition("=>")
            words = key.split()
            keys.append(norm_type(words[0]) if words else "?")
            rest = rest.strip()
            inner = balanced(rest, rest.index("(")) if rest.startswith("mapping") else None
        tail = re.match(r"\s*public\s+([A-Za-z_]\w*)", text[covered:])
        if tail and all(ELEMENTARY.match(k) for k in keys):
            sigs.append((m.start(), f"{tail.group(1)}({','.join(keys)})"))
    return sigs


def line_of(text, index):
    return text.count("\n", 0, index) + 1


def main():
    if not ARTIFACT.exists():
        print(f"leakcheck: {ARTIFACT.relative_to(ROOT)} is missing; build it with script/build-nesp.sh. NOT checked.")
        sys.exit(2)
    items = non_public(json.loads(ARTIFACT.read_text())["abi"])

    library_sigs = set()
    for path in (ROOT / "lib").rglob("*.sol"):
        library_sigs.update(sig for _, sig in declared_signatures(path.read_text(errors="replace")))
    exempt = sorted(i[2] for i in items if i[2] in library_sigs)
    items = [i for i in items if i[2] not in library_sigs]

    by_sig = {sig: f"{kind} {sig}" for kind, _, sig in items}
    hexes = {}
    for kind, _, sig in items:
        digest = keccak256(sig.encode()).hex()
        hexes[digest if kind == "event" else digest[:8]] = f"{'topic' if kind == 'event' else 'selector'} of {sig}"
    by_name = {name: f"function name {name} as a string literal"
               for kind, name, _ in items if kind == "function" and name not in CALLABLE_BY_NAME}
    name_re = re.compile(r"[\"'](" + "|".join(map(re.escape, sorted(by_name))) + r")(?=[\"'(])") if by_name else None
    # A selector or topic standing alone, or a selector opening a longer 0x blob such as raw calldata.
    hex_re = re.compile(r"(?<![0-9a-fA-F])(?:(?:0x)?([0-9a-fA-F]{64}|[0-9a-fA-F]{8})(?![0-9a-fA-F])"
                        r"|0x([0-9a-fA-F]{8})(?=[0-9a-fA-F]))")

    listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                            check=True, capture_output=True, text=True).stdout.split("\n")
    files = [f for f in listed if f and not f.startswith("lib/") and (ROOT / f).is_file()]

    hits = []
    for f in files:
        text = (ROOT / f).read_text(errors="replace")
        for sig, what in by_sig.items():
            for m in re.finditer(re.escape(sig), text):
                hits.append(f"{f}:{line_of(text, m.start())}: signature {what}")
        if f.endswith(".sol"):
            for index, sig in declared_signatures(text):
                if sig in by_sig:
                    hits.append(f"{f}:{line_of(text, index)}: declares {by_sig[sig]}")
        for m in name_re.finditer(text) if name_re else ():
            hits.append(f"{f}:{line_of(text, m.start())}: {by_name[m.group(1)]}")
        for m in hex_re.finditer(text):
            what = hexes.get((m.group(1) or m.group(2)).lower())
            if what:
                hits.append(f"{f}:{line_of(text, m.start())}: {what}")

    print(f"leakcheck: {len(files)} files outside lib/, {len(items)} non-public NESPCore items, {len(hits)} hits")
    print(f"  callable by name: {', '.join(sorted(CALLABLE_BY_NAME))}")
    print(f"  not checked, also declared under lib/: {', '.join(exempt) or 'none'}")
    for h in sorted(set(hits)):
        print("  " + h)
    sys.exit(1 if hits else 0)


if __name__ == "__main__":
    main()
