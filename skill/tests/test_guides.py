"""Check the installed guides against their source without following external links."""

import re
from importlib.metadata import distribution
from pathlib import Path
import pytest


def test_installed_documentation():
    source = Path(__file__).resolve().parents[1]
    import ravenport

    if (source / "src").resolve() in Path(ravenport.__file__).resolve().parents:
        pytest.skip("Run this packaging check against an installed wheel")
    dist = distribution("ravenport")
    (readme,) = [
        p for p in dist.files if str(p).endswith("share/doc/ravenport/README.md")
    ]
    base = readme.locate().resolve().parent
    for name in (
        "README.md",
        "SKILL.md",
        "NOTICE.md",
        "READ-36.md",
        "BUILD-OWS.md",
        "EXECUTION.md",
        "AUDIT.md",
    ):
        path = base / name
        assert path.read_bytes() == (source / name).read_bytes()
        for link in re.findall(r"\]\(([^)]+)\)", path.read_text()):
            if link.startswith("https://"):
                continue
            target = Path(link.split("#")[0])
            assert (base / target).resolve().is_relative_to(base)
            assert (base / target).read_bytes() == (source / target).read_bytes()


def test_review_only_sources_are_not_installed():
    import ravenport

    root = Path(__file__).resolve().parents[1]
    if (root / "src").resolve() in Path(ravenport.__file__).resolve().parents:
        return
    for path in distribution("ravenport").files:
        assert "audit" not in path.parts and path.name not in {
            "official.py",
            "official_receipt.py",
            "official_batch.py",
            "official_prefetch.py",
        }
