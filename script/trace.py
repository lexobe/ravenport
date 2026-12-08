#!/usr/bin/env python3
"""Trace every normative statement in the specs to the check that backs it.

Reads SPEC.md and specs/*.md, extracts each sentence or table row that holds
MUST, MUST NOT, SHOULD, SHOULD NOT or MAY, and joins it to script/trace.toml.
Prints a JSON report on stdout and exits 1 if the map and the specs disagree.

  python3 script/trace.py            # resolve in-repo checks and evidence branches
  python3 script/trace.py --in-repo  # CI: resolve in-repo checks only
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tomllib
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAP = "script/trace.toml"
DOCS = {"SPEC.md": "spec", "specs/spec-contract.md": "contract", "specs/spec-negotiation.md": "negotiation"}
BRANCHES = {
    "exp/real-nesp-harness",
    "exp/wallets-cost",
    "exp/8004-trust",
    "exp/blind-impl",
    "exp/blind-vs-contract",
    "exp/fact-sufficiency",
    "exp/chain-scan",
    "exp/composed-invariants",
    "exp/a2a-pilot",
    "exp/sql-mirror",
}
STATUSES = ("backed", "partial", "offchain-unchecked", "not-testable", "missing")
KEYWORD = re.compile(r"(?<![A-Za-z])(MUST NOT|MUST|SHOULD NOT|SHOULD|MAY)(?![A-Za-z])")
HEADING = re.compile(r"^#{1,6}\s+(\d+(?:\.\d+)*)\.?\s")
TOKEN = re.compile(r"`([^`]+)`|([A-Za-z][A-Za-z0-9_]{2,})")
STOPWORDS = {"must", "not", "should", "may", "spec", "and", "the"}


def slug_tokens(text):
    out = []
    for code, word in TOKEN.findall(text):
        tok = re.sub(r"[^a-z0-9]+", "-", (code or word).lower()).strip("-")
        if 2 <= len(tok) <= 24 and tok not in STOPWORDS and not tok.startswith("0x") and tok not in out:
            out.append(tok)
    return out[:3]


def short_hash(text, n):
    return hashlib.sha1(re.sub(r"\s+", "", text).encode()).hexdigest()[:n]


def is_lead_in(unit):
    return unit.rstrip("。").endswith(("：", ":")) or "以下各项" in unit or "如下" in unit


def keywords_of(text):
    return list(dict.fromkeys(KEYWORD.findall(text)))


def extract(doc, text):
    """Yield one statement per sentence (or table row) that holds a keyword.

    A line that introduces a list ("MUST 保持：", "MUST 核对以下各项") hands its
    keyword to each list item below it, and its own lead-in sentence is dropped:
    the items are the obligations.
    """
    section, fenced, parents, lead = "0", False, [], None
    for lineno, line in enumerate(text.splitlines(), 1):
        if line.startswith("```"):
            fenced = not fenced
            continue
        if fenced or "RFC 2119" in line:
            continue
        if not line.strip():
            if lead and lead["started"]:
                lead = None
            continue
        if line.startswith("#"):
            m = HEADING.match(line)
            section = m.group(1) if m else "0"
            parents, lead = [], None
            continue
        indent = len(line) - len(line.lstrip())
        body = line.strip()
        is_item = re.match(r"^([-*]|\d+\.)\s", body) is not None
        while parents and parents[-1][0] >= indent:
            parents.pop()
        inherited = None
        if lead and is_item and (indent > lead["indent"] or not lead["is_item"]):
            lead["started"] = True
            inherited = lead
        else:
            lead = None
        context = inherited["text"] if inherited else (parents[-1][1] if parents else None)
        if is_item:
            parents.append((indent, body))
        units = [body] if body.startswith("|") else [s + "。" for s in body.split("。") if s.strip()]
        if not body.endswith(("。", "|")):
            units[-1] = units[-1].rstrip("。")
        line_keywords = keywords_of(body)
        if line_keywords and not body.startswith("|") and is_lead_in(body):
            dropped = [u for u in units if keywords_of(u) and is_lead_in(u)]
            units = [u for u in units if u not in dropped]
            given = keywords_of("".join(dropped)) or line_keywords
            lead = {"indent": indent, "is_item": is_item, "keywords": given, "text": body, "started": False}
        if inherited:
            rest = "".join(u for u in units if not keywords_of(u))
            units = [u for u in units if keywords_of(u)] + ([rest] if rest else [])
        for unit in units:
            keywords = keywords_of(unit)
            if not keywords and inherited:
                keywords = inherited["keywords"]
            if not keywords:
                continue
            yield {
                "file": doc,
                "section": section,
                "line": lineno,
                "keywords": keywords,
                "inherited": not keywords_of(unit),
                "text": unit,
                "context": context,
            }


def assign_ids(statements):
    for s in statements:
        kw = s["keywords"][0].lower().replace(" ", "-")
        tokens = slug_tokens(s["text"])
        s["base"] = f"{DOCS[s['file']]}/{s['section']}/{kw}" + ("-" + "-".join(tokens) if tokens else "")
        s["id"] = s["base"] if tokens else f"{s['base']}-{short_hash(s['text'], 6)}"
    clashes = Counter(s["id"] for s in statements)
    for s in statements:
        if clashes[s["id"]] > 1:
            s["id"] = f"{s['id']}-{short_hash(s['text'], 4)}"
        del s["base"]
    dupes = [i for i, n in Counter(s["id"] for s in statements).items() if n > 1]
    return [f"two statements share id {i}; reword one of them" for i in dupes]


def find_json(node, claim):
    """Return the object a claim id names: a JSON pointer, or an object whose id or name equals it."""
    if claim.startswith("/"):
        for key in claim[1:].split("/"):
            if isinstance(node, list) and key.isdigit() and int(key) < len(node):
                node = node[int(key)]
            elif isinstance(node, dict) and key in node:
                node = node[key]
            else:
                return None
        return node
    stack = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if cur.get("id") == claim or cur.get("name") == claim:
                return cur
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return None


class Resolver:
    """Checks that a ref names a test or claim that exists."""

    def __init__(self, root, in_repo_only):
        self.root, self.in_repo_only, self.cache = root, in_repo_only, {}

    def source(self, branch, path):
        if (branch, path) not in self.cache:
            if branch is None:
                f = self.root / path
                text = f.read_text() if f.is_file() else None
            else:
                r = subprocess.run(
                    ["git", "-C", str(self.root), "show", f"origin/{branch}:{path}"], capture_output=True, text=True
                )
                text = r.stdout if r.returncode == 0 else None
            self.cache[(branch, path)] = text
        return self.cache[(branch, path)]

    def check(self, ref, strength):
        """Return (error or None, verdict or None, whether the ref was resolved)."""
        if ref.startswith("exp/"):
            m = re.fullmatch(r"(exp/[a-z0-9-]+):([^#]+)#(.+)", ref)
            if not m:
                return f"evidence ref {ref!r} is not branch:path#claimId", None, False
            branch, path, claim = m.groups()
            if branch not in BRANCHES:
                return f"evidence ref {ref!r} names a branch outside the evidence set", None, False
            if self.in_repo_only:
                return None, None, False
        else:
            m = re.fullmatch(r"([^:#]+\.(?:sol|py)):([A-Za-z0-9_]+)|([^:#]+\.json)#(.+)", ref)
            if not m:
                return f"in-repo ref {ref!r} is not <path>.(sol|py):<name> or <path>.json#<claimId>", None, False
            branch = None
            path, claim = m.group(1, 2) if m.group(1) else m.group(3, 4)
            if path.startswith("/") or ".." in path.split("/"):
                return f"in-repo ref {ref!r} leaves the repository", None, False
        src = self.source(branch, path)
        where = f"origin/{branch}:{path}" if branch else path
        if src is None:
            return f"{ref}: {where} does not exist (fetch the branch?)", None, True
        if not path.endswith(".json"):
            if not re.search(rf"(function|def)\s+{re.escape(claim)}\s*\(", src):
                return f"{ref}: {where} defines no {claim}", None, True
            return None, None, True
        target = find_json(json.loads(src), claim)
        if target is None:
            return f"{ref}: {where} has no claim {claim!r}", None, True
        verdict = target.get("verdict", target.get("match")) if isinstance(target, dict) else None
        if strength == "full" and verdict not in (None, "VERIFIED", True):
            return f"{ref}: full link to a claim whose verdict is {verdict!r}", verdict, True
        return None, verdict, True


def check_entry(sid, entry, statement, resolver, errors):
    """Validate one map entry, resolve its refs, and set the statement's status."""
    evidence, status = entry.get("evidence", []), entry.get("status")
    if evidence and status:
        errors.append(f"{sid}: give evidence or a status, not both")
    if not evidence and status not in ("offchain-unchecked", "not-testable", "missing"):
        errors.append(f"{sid}: no evidence and no valid status (got {status!r})")
    if status == "not-testable" and not entry.get("reason"):
        errors.append(f"{sid}: not-testable needs a reason")
    links = []
    for ev in evidence:
        strength = ev.get("strength")
        if strength not in ("full", "partial"):
            errors.append(f"{sid}: {ev.get('ref')}: strength must be full or partial")
        if strength == "partial" and not ev.get("gap"):
            errors.append(f"{sid}: {ev.get('ref')}: a partial link must say what it leaves uncovered (gap)")
        err, verdict, resolved = resolver.check(ev.get("ref", ""), strength)
        if err:
            errors.append(f"{sid}: {err}")
        link = {"ref": ev.get("ref"), "strength": strength, "resolved": resolved}
        link.update({k: v for k, v in (("gap", ev.get("gap")), ("verdict", verdict)) if v is not None})
        links.append(link)
    for ref in entry.get("rationale", []):
        err, _, _ = resolver.check(ref, None)
        if err:
            errors.append(f"{sid}: rationale {err}")
    if evidence:
        status = "backed" if any(ev.get("strength") == "full" for ev in evidence) else "partial"
    statement["status"] = status
    statement["evidence"] = links
    for key in ("rationale", "reason", "note", "suggest"):
        if entry.get(key):
            statement[key] = entry[key]


def run(root, in_repo_only):
    statements = []
    for path in DOCS:
        statements.extend(extract(path, (root / path).read_text()))
    errors = assign_ids(statements)
    mapping = tomllib.loads((root / MAP).read_text())
    by_id = {s["id"]: s for s in statements}
    resolver = Resolver(root, in_repo_only)
    for sid in sorted(mapping.keys() - by_id.keys()):
        errors.append(f"{sid}: map entry points to a statement that no longer exists")
    for s in statements:
        if s["id"] in mapping:
            check_entry(s["id"], mapping[s["id"]], s, resolver, errors)
        else:
            errors.append(f"{s['id']}: no map entry for line {s['line']} of {s['file']}: {s['text']}")
            s["status"] = None
    by_file = {path: Counter(s["status"] for s in statements if s["file"] == path) for path in DOCS}

    def listing(status):
        rows = []
        for s in statements:
            if s["status"] == status:
                row = {k: s[k] for k in ("id", "file", "line", "keywords", "text", "suggest") if k in s}
                if status == "partial":
                    row["gaps"] = [e["gap"] for e in s["evidence"] if e.get("gap")]
                rows.append(row)
        return rows

    return {
        "ok": not errors,
        "mode": "in-repo" if in_repo_only else "full",
        "errors": errors,
        "counts": {
            "total": len(statements),
            "byStatus": {st: sum(c[st] for c in by_file.values()) for st in STATUSES},
            "byFile": {path: {st: c[st] for st in STATUSES} for path, c in by_file.items()},
        },
        "missing": listing("missing"),
        "partial": listing("partial"),
        "statements": statements,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--in-repo", action="store_true", help="resolve in-repo checks only; skip evidence branches")
    args = ap.parse_args()
    report = run(ROOT, args.in_repo)
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    print()
    for e in report["errors"]:
        print(f"trace: {e}", file=sys.stderr)
    sys.exit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()


