"""The party's persistent record: one JSON file under stateDir, rewritten atomically after every change.

Shape:
  msgs[id]    the messages that take an id (negotiation §5 item 2): every Ravenport message sent, and every one
              received that passed all receive checks. {type, sentByMe, msg, t, ...}; offers add {status, endpoint,
              contextId, acceptId, dealAt, orderKey}, accepts add {verdict}.
  rejected[id] accepts treated as not received and declined. They take no id, but negotiation §5 answers a
              repeated accept id from the first conclusion. {msg, t, declineId}.
  orders[key] key "chainId:nesp:orderId"; {chainId, nesp, orderId, offerId, noticeOfferId, status, reasons,
              binding}; noticeOfferId is the deal a registered notice named, offerId the deal last judged.
  log         [{t, event, id, detail}].
Offer status is stored as valid | deal | declined | superseded; expiry is computed when read.
"""

import json
import os
import threading
import time
from pathlib import Path


class Store:
    def __init__(self, state_dir: str):
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "party.json"
        self.lock = threading.RLock()
        if self.path.exists():
            self.data = json.loads(self.path.read_text())
        else:
            self.data = {"msgs": {}, "orders": {}, "log": []}
        self.data.setdefault("rejected", {})

    @property
    def msgs(self) -> dict:
        return self.data["msgs"]

    @property
    def rejected(self) -> dict:
        return self.data["rejected"]

    @property
    def orders(self) -> dict:
        return self.data["orders"]

    def save(self) -> None:
        with self.lock:
            tmp = self.path.with_name(self.path.name + ".tmp")
            with open(tmp, "w") as f:
                json.dump(self.data, f, indent=1, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)

    def log(self, event: str, mid: str | None = None, detail: str = "") -> None:
        with self.lock:
            self.data["log"].append({"t": time.time(), "event": event, "id": mid, "detail": detail})
            self.save()


def order_key(chain_id: int, nesp: str, order_id: int) -> str:
    return f"{chain_id}:{nesp}:{order_id}"
