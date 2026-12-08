"""PY -m buyer --env ENV --role buyer: serve the buyer party on parties.buyer.port until killed."""

import argparse
import json
import sys
import threading

import transport

from .party import Buyer


def main() -> int:
    p = argparse.ArgumentParser(prog="buyer")
    p.add_argument("--env", required=True)
    p.add_argument("--role", required=True, choices=["buyer"])
    a = p.parse_args()
    with open(a.env) as f:
        env = json.load(f)
    party = Buyer(env, a.role)
    transport.serve(env["parties"][a.role]["port"], party.handle)
    print(f"buyer serving on {env['parties'][a.role]['baseUrl']}", flush=True)
    threading.Event().wait()
    return 0


if __name__ == "__main__":
    sys.exit(main())
