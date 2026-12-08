"""Start the seller party: `.venv/bin/python -m seller --env ENV --role seller|bidder` from experiments/a2a-pilot/."""

import argparse
import json
import threading

import transport

from .party import Party


def main() -> None:
    p = argparse.ArgumentParser(prog="seller")
    p.add_argument("--env", required=True)
    p.add_argument("--role", required=True, choices=["seller", "bidder"])
    a = p.parse_args()
    with open(a.env) as f:
        party = Party(json.load(f), a.role)
    transport.serve(party.port, party.handle)
    print(f"{a.role} serving on {party.base}", flush=True)
    threading.Event().wait()


if __name__ == "__main__":
    main()
