"""One JSON file per intent. It keeps only what the chain cannot give back: the goals the user asked for, every
transaction signed for them (raw bytes, hash, nonce) and the order key once a receipt names it. Each save writes
a temporary file, fsyncs it and renames it over the old one, so a crash leaves either the old or the new file.
"""

import json
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

VERSION = 1
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


@dataclass
class Tx:
    step: str
    hash: str
    raw: str
    nonce: int
    signed_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))


@dataclass
class Journal:
    path: Path
    role: str
    chain_id: int
    account: str
    ravenport: str
    nesp: str
    order_id: int | None = None
    create_block: str | None = None
    goals: dict = field(default_factory=dict)
    txs: list[Tx] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.path.stem

    def txs_for(self, step: str) -> list[Tx]:
        return [t for t in self.txs if t.step == step]

    def save(self) -> None:
        body = {k: v for k, v in asdict(self).items() if k != "path"}
        body["version"] = VERSION
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w") as f:
            json.dump(body, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        dir_fd = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)

    @classmethod
    def load(cls, path: Path) -> "Journal":
        body = json.loads(path.read_text())
        if body.pop("version") != VERSION:
            raise ValueError(f"{path}: unknown journal version")
        body["txs"] = [Tx(**t) for t in body["txs"]]
        return cls(path=path, **body)


def intent_path(state_dir: Path, role: str, intent: str) -> Path:
    if not _NAME.fullmatch(intent) or intent.startswith("order-"):
        raise ValueError(f"intent name {intent!r}: use letters, digits, '.', '_' or '-', not starting with 'order-'")
    return state_dir / role / f"{intent}.json"


def order_path(state_dir: Path, role: str, chain_id: int, nesp: str, order_id: int) -> Path:
    return state_dir / role / f"order-{chain_id}-{nesp}-{order_id}.json"


def all_journals(state_dir: Path) -> list[Journal]:
    return [Journal.load(p) for p in sorted(state_dir.glob("*/*.json"))]
