"""Fails when a file under experiments/a2a-pilot that git would commit names part of NESP's non-public interface.

The same rule as indexer/leakcheck.py: SPEC §9 makes four NESP functions and four events public; every other
function name, event signature, event topic and argument name in the locally built ABI (.nesp/NESPCore.json)
stays out of git; argument names are allowed when SPEC.md, specs/spec-contract.md or src/Ravenport.sol already
print them. Exceptions, by name only, with the signature read from the artifact at run time as cli/tests do:
`cancelOrder` (the runner cancels orders it left open) and `depositEscrow` (SPEC §7.2 prints it; S08 needs a
stranger's top-up). Bare event names that are also getOrder state values in SPEC §9 (Settled, Forfeited,
Cancelled) are allowed as words; their layouts, signatures and topics are not. Path segments (`/name/`) are
not names.
Usage: leakcheck.py [--only] [PATH ...]   default: the tracked and untracked files of experiments/a2a-pilot
       plus PATHs; --only scans just the PATHs (for a party author's own folder).
"""
import json
import pathlib
import re
import subprocess
import sys

from eth_utils import keccak

ROOT = pathlib.Path(__file__).resolve().parents[3]
PILOT = ROOT / "experiments" / "a2a-pilot"
PUBLIC_FUNCTIONS = {"getOrder", "createOrder", "createAndDeposit", "acceptOrder"}
PUBLIC_EVENTS = {"OrderCreated", "EscrowDeposited", "ForfeitPolicySet", "Accepted"}
ALLOWED_NAMES = {"cancelOrder", "depositEscrow"}  # by name only; the signature comes from the artifact at run time
STATE_WORDS = {"Settled", "Forfeited", "Cancelled"}  # getOrder state values printed in SPEC §9
PLAIN_WORDS = {"next", "prev", "account", "eta", "deadline", "validator"}


def forbidden(abi: list, spec_text: str) -> dict[str, str]:
    out = {}
    for item in abi:
        if item["type"] not in ("function", "event") or item["name"] in PUBLIC_FUNCTIONS | PUBLIC_EVENTS:
            continue
        sig = f"{item['name']}({','.join(i['type'] for i in item['inputs'])})"
        if item["type"] == "function":
            if item["name"] not in ALLOWED_NAMES:
                out[item["name"]] = f"function {item['name']}"
            out[sig] = f"function signature {item['name']}"
            out[keccak(text=sig)[:4].hex()] = f"selector of {item['name']}"
        else:
            out[sig] = f"event signature {item['name']}"
            out[item["name"] + "("] = f"event layout {item['name']}"
            if item["name"] not in STATE_WORDS:
                out[item["name"]] = f"event {item['name']}"
            out[keccak(text=sig).hex()] = f"topic of {item['name']}"
        for i in item["inputs"]:
            name = i["name"].lstrip("_")
            if len(name) > 2 and name not in PLAIN_WORDS and not re.search(rf"\b{name}\b", spec_text):
                out[name] = f"argument {name} of {item['name']}"
    return out


def main() -> None:
    abi = json.loads((ROOT / ".nesp" / "NESPCore.json").read_text())["abi"]
    spec_text = "".join((ROOT / p).read_text() for p in ("SPEC.md", "specs/spec-contract.md", "src/Ravenport.sol"))
    tokens = forbidden(abi, spec_text)
    args = [a for a in sys.argv[1:] if a != "--only"]
    files = [] if "--only" in sys.argv[1:] else subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "."], cwd=PILOT, check=True,
        capture_output=True, text=True).stdout.split()
    paths = [PILOT / f for f in files] + [pathlib.Path(p).resolve() for p in args]
    paths = [p for q in paths for p in ([q] if q.is_file() else sorted(x for x in q.rglob("*") if x.is_file()))]
    hits = []
    for path in paths:
        if "__pycache__" in path.parts or ".selftest" in path.parts:
            continue
        text = path.read_text(errors="replace")
        low = text.lower()
        for token, what in tokens.items():
            if what.startswith(("topic", "selector")):
                found = token in low
            elif token.endswith("("):
                found = re.search(rf"(?<![A-Za-z0-9_/]){re.escape(token)}", text)
            else:
                found = re.search(rf"(?<![A-Za-z0-9_/]){re.escape(token)}(?![A-Za-z0-9_/])", text)
            if found:
                hits.append(f"{path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}: {what}")
    print(f"leakcheck: {len(paths)} files, {len(tokens)} non-public tokens, {len(hits)} hits")
    for h in hits:
        print("  " + h)
    sys.exit(1 if hits else 0)


if __name__ == "__main__":
    main()
