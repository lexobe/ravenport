"""The party's persisted record: one JSON file under stateDir, replaced atomically on every change.

Shapes (all JSON):
  offers[id]       {"msg": wire offer, "sentByMe", "state": valid|deal|declined|superseded, "contextId",
                    "myAccept": {"msg", "outcome": sent|deal|declined|unanswered} | absent}
  seen[id]         ids taken (negotiation §5): every message sent, and every one received that passed all checks:
                    {"dir": in|out, "type", "outcome", "decline": null}
  acceptsIn[id]    the first conclusion on an accept of one of my offers, for answering a repeat of its id:
                    {"outcome": deal|not-received, "decline": wire | null}
  deals[offerId]   {"offer": wire, "accept": wire, "t"}  (both signatures, kept by each side, SPEC §4.3)
  placements[intent] {"intent", "offerId", "plan", "notify", "phase": planned|created|registered|failed,
                    "order": {"chainId", "nesp", "orderId"} | null, "registerTx", "notified", "reply", "reasons"}
  cancels["chainId:nesp:orderId"] {"raw", "hash"}   (signed bytes saved before broadcast, SPEC §6.4)
  log              [{"t", "event", "id", "detail"}]
"""

import json
import os
import threading
import time
from pathlib import Path

EMPTY = {"offers": {}, "seen": {}, "acceptsIn": {}, "deals": {}, "placements": {}, "cancels": {}, "log": []}


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.data = json.loads(path.read_text()) if path.exists() else {}
        for key, empty in EMPTY.items():
            self.data.setdefault(key, json.loads(json.dumps(empty)))

    def save(self) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            with open(tmp, "w") as f:
                json.dump(self.data, f, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            fd = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def log(self, event: str, mid: str | None, detail: str) -> None:
        with self.lock:
            self.data["log"].append({"t": time.time(), "event": event, "id": mid, "detail": detail})
            self.save()

    def __getitem__(self, key: str):
        return self.data[key]
