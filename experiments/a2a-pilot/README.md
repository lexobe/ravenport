# A2A pilot of the two-step flow

Two parties, a buyer and a seller, each written by a separate agent from SPEC.md §2.2, §4, §6 and
specs/spec-negotiation.md alone, negotiate over A2A 0.3.0 `message/send` and take real orders through
the two-step flow of lexobe/ravenport#25 on a local anvil running the real NESPCore. Every chain step of
the flow goes through the Ravenport CLI (`cli/`) as a subprocess.

## Layout

- `buyer/`, `seller/`: the two parties. They share only `transport.py` (HTTP and CLI runs, both logged).
  Each lists the points where the spec let it choose in its own `ambiguities.json`.
- `control-api.md`: what the harness fixes and the spec does not: processes, keys, listings, the A2A
  binding and the control calls the runner uses.
- `harness/`: chain setup (`setup.py`, `devchain.sh`), the runner (`pilot.py`), `metrics.py`,
  `crosscheck.py`, `ambiguities.py` (pairs the two ambiguity lists by topic and fails unless every id
  is covered) and `leakcheck.py` (fails when a file here names NESP's non-public interface). `env/` holds
  the 8004 stand-in.
- `results/`: the committed run. `scenarios.json` (every check), `outcomes.json` (per scenario: orders,
  final NESP state, Ravenport and NESP events), `wire.jsonl` (every HTTP exchange), `cli.jsonl` (every
  CLI run with its exit code), `metrics.json`, `crosscheck.json`, `party-state.json` (before the
  probes S16-S18), `party-state-final.json`, `ambiguity-crosscheck.json`.

## Rerun

```sh
experiments/a2a-pilot/run.sh /path/to/nesp-checkout   # NESP 9a3fd0406b0d03ea94f9bfb0954b64b31dec80c0
```

The NESP checkout is needed only when `.nesp/` does not already hold NESPCore from that commit. NESP
source and bytecode never enter git. The runner uses two NESP functions outside SPEC §9,
`cancelOrder` and `depositEscrow`, by name only: their signatures come from the local artifact at run
time, and results keep only the public NESP events. Set `PILOT_PYTHON` to a Python with `requirements.txt` installed, or let `run.sh`
create `.venv/`. `run.sh` ends by writing `results/ambiguity-crosscheck.json` and running the leak
check over everything here, `results/` included; it exits non-zero on a hit.

Each party's own tests run without the runner; each suite starts its own anvil from `harness/devchain.sh`:

```sh
cd experiments/a2a-pilot
PILOT_ROOT=$(cd ../.. && pwd) $PY -m pytest -q -p no:cacheprovider seller/tests/
PILOT_ROOT=$(cd ../.. && pwd) $PY -m pytest -q -p no:cacheprovider buyer/tests/
```
