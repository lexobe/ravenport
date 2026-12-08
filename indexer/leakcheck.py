"""Fails when a file under indexer/ that git would commit names part of NESP's non-public interface.

SPEC §9 makes four NESP functions and four events public. Everything else in the locally built ABI
(.nesp/NESPCore.json) stays out of the repository: function names, event signatures, topic hashes, and
argument names that SPEC.md does not already print.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

from eth_utils import keccak

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PUBLIC_FUNCTIONS = {"getOrder", "createOrder", "createAndDeposit", "acceptOrder"}
PUBLIC_EVENTS = {"OrderCreated", "EscrowDeposited", "ForfeitPolicySet", "Accepted"}
# Argument names that are ordinary words (and Python builtins) and identify no layout on their own.
PLAIN_WORDS = {"next", "prev", "account", "eta", "deadline", "validator"}


def forbidden(abi, spec_text, public_text):
    out = {}
    for item in abi:
        if item["type"] not in ("function", "event") or item["name"] in PUBLIC_FUNCTIONS | PUBLIC_EVENTS:
            continue
        sig = f"{item['name']}({','.join(i['type'] for i in item['inputs'])})"
        if item["type"] == "function":
            out[item["name"]] = f"function {item['name']}"
        else:
            out[sig] = f"event signature {item['name']}"
            out[item["name"] + "("] = f"event layout {item['name']}"
            out[keccak(text=sig).hex()] = f"topic of {item['name']}"
        for i in item["inputs"]:
            name = i["name"].lstrip("_")
            if len(name) > 2 and name not in PLAIN_WORDS and not re.search(rf"\b{name}\b", spec_text) and not re.search(rf"\b{name}\b", public_text):
                out[name] = f"argument {name} of {item['name']}"
    return out


def main():
    abi = json.loads((ROOT / ".nesp" / "NESPCore.json").read_text())["abi"]
    spec_text = (ROOT / "SPEC.md").read_text() + (ROOT / "specs" / "spec-contract.md").read_text()
    public_text = (ROOT / "src" / "Ravenport.sol").read_text()
    tokens = forbidden(abi, spec_text, public_text)
    files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "indexer"], cwd=ROOT,
                           check=True, capture_output=True, text=True).stdout.split()
    hits = []
    for f in files:
        text = (ROOT / f).read_text(errors="replace")
        for token, what in tokens.items():
            found = (token in text.lower() if what.startswith("topic")
                     else re.search(rf"(?<![A-Za-z0-9_]){re.escape(token)}{'' if token.endswith('(') else '(?![A-Za-z0-9_])'}",
                                    text))
            if found:
                hits.append(f"{f}: {what}")
    print(f"leakcheck: {len(files)} files, {len(tokens)} non-public tokens, {len(hits)} hits")
    for h in hits:
        print("  " + h)
    sys.exit(1 if hits else 0)


if __name__ == "__main__":
    main()
