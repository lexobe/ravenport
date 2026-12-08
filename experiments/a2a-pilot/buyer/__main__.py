"""Start the buyer party: `.venv/bin/python -m buyer --env ENV --role buyer` from experiments/a2a-pilot/."""

import argparse
import json
import threading

import transport

from .party import Buyer


def main() -> None:
    p = argparse.ArgumentParser(prog="buyer")
    p.add_argument("--env", required=True)
    p.add_argument("--role", default="buyer", choices=["buyer"])
    a = p.parse_args()
    with open(a.env) as f:
        env = json.load(f)
    party = Buyer(env, a.role)
    transport.serve(party.port, party.handle)
    print(f"buyer serving on {party.base} as agent {party.agent['agentId']}", flush=True)
    threading.Event().wait()


if __name__ == "__main__":
    main()
