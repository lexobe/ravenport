"""Sums the per-run counters ComposedInvariantsTest.afterInvariant writes, one JSON object per line."""

import collections
import json
import sys


def load(path):
    total = collections.Counter()
    runs = 0
    with open(path) as f:
        for line in f:
            if line.strip():
                total.update(json.loads(line))
                runs += 1
    return runs, dict(sorted(total.items()))


if __name__ == "__main__":
    runs, total = load(sys.argv[1] if len(sys.argv) > 1 else "cache/composed-invariants/coverage.jsonl")
    print(json.dumps({"runs": runs, "counters": total}, indent=1))
