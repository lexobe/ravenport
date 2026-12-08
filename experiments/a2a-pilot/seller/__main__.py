"""PY -m seller --env ENV --role seller|bidder: serve on parties[role].port until killed."""

import argparse
import json
import threading

import transport

from .party import Party


def main() -> None:
    p = argparse.ArgumentParser(prog="seller")
    p.add_argument("--env", required=True)
    p.add_argument("--role", choices=("seller", "bidder"), required=True)
    a = p.parse_args()
    env = json.load(open(a.env))
    party = Party(env, a.role)
    transport.serve(env["parties"][a.role]["port"], party.handle)
    threading.Event().wait()


if __name__ == "__main__":
    main()
