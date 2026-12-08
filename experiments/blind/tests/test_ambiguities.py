"""ambiguities.json quotes the spec verbatim and points only at vectors that exist."""

import json

from conftest import BLIND

REPO = BLIND.parent.parent
SPEC_TEXT = (REPO / "SPEC.md").read_text() + (REPO / "specs/spec-negotiation.md").read_text()


def names(node) -> set[str]:
    if isinstance(node, dict):
        return ({node["name"]} if isinstance(node.get("name"), str) else set()) | set().union(*map(names, node.values()))
    if isinstance(node, list):
        return set().union(set(), *map(names, node))
    return set()


def test_ambiguities_are_well_formed(vectors):
    items = json.loads((BLIND / "ambiguities.json").read_text())["items"]
    known = names(vectors)
    assert len({i["id"] for i in items}) == len(items)
    for i in items:
        assert i["severity"] in ("high", "medium", "low"), i["id"]
        assert i["divergence"] in ("yes", "likely", "edge-case", "no"), i["id"]
        assert i["quote"] in SPEC_TEXT, i["id"]
        assert i["proposal"] is None or i["proposal"]["current"] in SPEC_TEXT, i["id"]
        assert set(i["vectors"]) <= known, (i["id"], set(i["vectors"]) - known)
