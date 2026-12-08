import json
import sys
from pathlib import Path

import pytest

BLIND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BLIND))


@pytest.fixture(scope="session")
def vectors() -> dict:
    return json.loads((BLIND / "vectors.json").read_text())
