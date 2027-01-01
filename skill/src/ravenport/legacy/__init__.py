"""Compatibility for the retired standalone client36 interface.

These routines never load a wallet or grant permission to transact.
"""

from hashlib import sha256
import json
from pathlib import Path
import re
import sys


SOURCE = "b528d95b6e7fe4af233671a7613630539ccfdf0f"
STATUS_SHA256 = "c30d65ff516e2d27b475540bc303169bd5eb0a9ab01e3f50760b78a411659c63"


def _need(ok):
    if not ok:
        raise ValueError("Invalid offline input")


def _parse(data):
    def unique(rows):
        fields = dict(rows)
        _need(len(fields) == len(rows))
        return fields

    def invalid(_):
        raise ValueError("Expected integer or string")

    return json.loads(
        data, object_pairs_hook=unique, parse_float=invalid, parse_constant=invalid
    )


def _input(stream):
    data = stream.read(131073)
    _need(len(data) <= 131072)
    obj = _parse(data)
    _need(type(obj) is dict)
    return obj


def _status(root):
    path = Path(root) / "market-36.json"
    installed = path.exists() or path.is_symlink()
    if installed:
        _need(path.is_file() and not path.is_symlink())
        data = path.read_bytes()
        _need(sha256(data).hexdigest() == STATUS_SHA256)
        doc = _parse(data)
        _need(doc["source"] == SOURCE and doc["version"] == 36)
        _need(doc["trading"] is False and doc["authority"] is False)
        _need([v["chainId"] for v in doc["networks"]] == [84532, 8453])
        _need(
            all(v["route"] is None and v["state"] == "CLOSED" for v in doc["networks"])
        )
    return dict(
        version=36,
        source=SOURCE,
        configuration="CLOSED_SNAPSHOT" if installed else "MISSING",
        networks=[84532, 8453],
        liveOrders=False,
    )


def review(args, root, stream):
    """Return legacy status, public result and exit code. No dispatch to product actions."""
    if not args or args == ["status"]:
        return "CLOSED", _status(root), 0
    if args == ["intake"]:
        from .intake import assess

        return "HOLD", assess(**_input(stream)), 2
    if args == ["inspect"]:
        from .checks import inspect

        return "HOLD", inspect(_input(stream)), 2
    if len(args) in (6, 7) and args[0] in ("compare", "local"):
        mode, chain, proxy, core, order, *files = args
        _need(chain in ("84532", "8453") and re.fullmatch("[1-9][0-9]{0,77}", order))
        local = mode == "local"
        _need(len(files) == (1 if local else 2))
        from .query import lookup

        report = lookup(
            Path(files[0]),
            Path(files[-1]),
            chain_id=int(chain),
            proxy=proxy,
            core=core,
            order_id=int(order),
            local_example=local,
        )
        _need(
            report["verified"] is False
            and report["authorized"] is False
            and report["officialRoute"] is None
        )
        _need(report["status"] == ("LOCAL" if local else "HOLD"))
        return report["status"], report, 0 if local else 2
    return (
        "HOLD",
        dict(reason="No approved live transaction, inbox, or official query route."),
        2,
    )


def main(root):
    """Used only by the source compatibility wrapper, never an installed command."""
    stop = dict(
        authorized=False,
        signing=False,
        dispatch=False,
        broadcast=False,
        externalSend=False,
        trading=False,
        calls=[],
        official=False,
    )
    try:
        _need(__debug__ and sys.flags.isolated == 1 and sys.dont_write_bytecode)
        state, result, code = review(sys.argv[1:], root, sys.stdin.buffer)
        output = json.dumps(
            dict(**stop, status=state, result=result), allow_nan=False, indent=2
        )
    except Exception as exc:
        code = 2
        output = json.dumps(
            dict(
                **stop,
                status="HOLD",
                diagnostic=type(exc).__name__,
                reason="Incomplete, invalid or inconsistent input. No retry.",
            )
        )
    print(output)
    return code
