"""ravenport: the two-step Ravenport flow from the command line, safe to rerun after any crash or timeout.

  client create      NESP createOrder / createAndDeposit (approves an ERC-20 to NESP first when needed)
  client register    Ravenport.registerOrder for an order this wallet created
  contractor bind    Ravenport.bindContractor for an order naming this wallet as contractor
  contractor accept  NESP acceptOrder, after checking the registration and this wallet's binding
  owner sign-binding an agent owner's AgentBinding signature for another wallet
  status             what is done on chain for an order and what can still be done
  resume             finish whatever the journals in the state directory still have pending

Exit codes: 0 done, 1 usage or RPC error, 2 refused (conflict or not allowed), 3 closed (this step can never
happen for the order), 4 pending (a transaction is in flight or its outcome is unknown; run resume), 5 waiting
(the other party has to act first).
"""

import argparse
import json
import os
import sys
from pathlib import Path

from eth_account import Account

from .chain import ZERO_ADDR, Rpc, RpcError, RpcUnavailable, address
from .contracts import (BINDING_DIGEST, KINDS, OWNER_OF, RAVENPORT_NESP, ROLE_CLIENT, ROLE_CONTRACTOR, STATES,
                        Agent, binding_digest, binding_tuple, sign_digest)
from .facts import compensation, format_table, read_facts, situation, status_rows
from .flows import DROPPED, EXIT, PENDING, UNKNOWN, Ctx, drive, listing_of, pending_create, say, tx_state
from .journal import Journal, all_journals, intent_path, order_path


def _key(env: str, keystore: str | None, password_env: str) -> str | None:
    if keystore:
        if password_env not in os.environ:
            raise ValueError(f"keystore {keystore}: set its password in {password_env}")
        return "0x" + bytes(Account.decrypt(json.loads(Path(keystore).read_text()), os.environ[password_env])).hex()
    return os.environ.get(env)


def _listing(a) -> dict | None:
    if a.listing_uri is None:
        return None
    content_hash = bytes.fromhex(a.listing_hash.removeprefix("0x"))
    if len(content_hash) != 32:
        raise ValueError("--listing-hash must be 32 bytes")
    return {"kind": KINDS.index(a.listing_kind), "uri": a.listing_uri, "hash": "0x" + content_hash.hex()}


def _signature_goal(a, old: dict | None, same: bool) -> dict:
    if a.signature:
        if not a.binding_nonce or len(bytes.fromhex(a.binding_nonce.removeprefix("0x"))) != 32:
            raise ValueError("--signature needs the 32-byte --binding-nonce it covers")
        return {"nonce": "0x" + a.binding_nonce.removeprefix("0x"), "signature": "0x" + a.signature.removeprefix("0x")}
    if same and old and old.get("signature"):
        return {"nonce": old["nonce"], "signature": old["signature"]}
    return {}


def _order_journal(ctx: Ctx, role: str, order_id: int) -> Journal:
    path = order_path(ctx.state_dir, role, ctx.chain_id, ctx.nesp, order_id)
    if path.exists():
        return Journal.load(path)
    return Journal(path, role, ctx.chain_id, ctx.account, ctx.ravenport, ctx.nesp, order_id=order_id)


def _finish(ctx: Ctx, j: Journal, force: str | None) -> int:
    code = drive(ctx, j, force)
    if j.order_id is not None and code not in (EXIT["refused"], EXIT["pending"]):
        f = read_facts(ctx.rpc, ctx.ravenport, ctx.order_key(j.order_id), ctx.from_block)
        say(f"order {j.order_id}: {situation(f)}")
    return code


def cmd_create(ctx: Ctx, a) -> int:
    path = intent_path(ctx.state_dir, "client", a.intent)
    token = ZERO_ADDR if a.token.lower() == "eth" else address(a.token)
    goal = {"token": token, "contractor": address(a.contractor), "dueSec": a.due, "revSec": a.rev, "disSec": a.dis,
            "forfeitPolicy": a.forfeit_policy, "amount": a.amount}
    j = Journal.load(path) if path.exists() else Journal(path, "client", ctx.chain_id, ctx.account, ctx.ravenport,
                                                         ctx.nesp)
    old = j.goals.get("create")
    if old is not None and {k: v for k, v in old.items() if k != "final"} != goal:
        say(f"intent {a.intent!r} already holds a different order: {old}. Use another --intent for a new order")
        return EXIT["refused"]
    if old is None:
        if (busy := pending_create(ctx)) is not None:
            say(f"create intent {busy!r} of this wallet has a transaction that can still be mined. Finish it first "
                f"(resume, or rerun it with --intent {busy}); a new intent now could create a second order by mistake")
            return EXIT["pending"]
        j.goals["create"] = goal
        j.save()
    say(f"intent {a.intent!r}: journal {j.path}")
    return _finish(ctx, j, "create")


def cmd_register(ctx: Ctx, a) -> int:
    if a.intent:
        path = intent_path(ctx.state_dir, "client", a.intent)
        if not path.exists():
            say(f"no intent {a.intent!r} in {ctx.state_dir}")
            return EXIT["refused"]
        j = Journal.load(path)
    else:
        j = _order_journal(ctx, "client", a.order_id)
    listing = _listing(a)
    if listing is None:
        say("give the listing: --listing-kind, --listing-uri, --listing-hash")
        return 1
    agent = str(Agent.parse(a.agent)) if a.agent else None
    old = j.goals.get("register")
    same = bool(old) and old["listing"] == listing and old.get("agent") == agent
    j.goals["register"] = {"listing": listing, "agent": agent, **_signature_goal(a, old, same)}
    j.save()
    return _finish(ctx, j, "register")


def cmd_bind(ctx: Ctx, a) -> int:
    j = _order_journal(ctx, "contractor", a.order_id)
    agent, listing = str(Agent.parse(a.agent)), _listing(a)
    old = j.goals.get("bind")
    same = bool(old) and old.get("agent") == agent and old.get("listing") == listing
    j.goals["bind"] = {"agent": agent, "listing": listing, **_signature_goal(a, old, same)}
    j.save()
    return _finish(ctx, j, "bind")


def cmd_accept(ctx: Ctx, a) -> int:
    j = _order_journal(ctx, "contractor", a.order_id)
    j.goals["accept"] = {"noAgent": a.no_agent, "agent": str(Agent.parse(a.agent)) if a.agent else None}
    j.save()
    return _finish(ctx, j, "accept")


def cmd_sign_binding(ctx: Ctx, a) -> int:
    role = ROLE_CLIENT if a.role == "client" else ROLE_CONTRACTOR
    agent, key, wallet = Agent.parse(a.agent), ctx.order_key(a.order_id), address(a.wallet)
    listing = listing_of(_listing(a))
    if listing is None:
        listing = read_facts(ctx.rpc, ctx.ravenport, key, ctx.from_block).listing
        if listing is None:
            say(f"order {a.order_id} has no registered listing yet; pass --listing-kind, --listing-uri, --listing-hash")
            return EXIT["waiting"]
    owner = ctx.rpc.call(agent.registry, OWNER_OF, agent.agent_id).lower()
    if owner != ctx.account:
        say(f"agent {agent} is owned by {owner}; this key is {ctx.account}, so its signature would not verify")
        return EXIT["refused"]
    nonce = bytes.fromhex(a.binding_nonce.removeprefix("0x")) if a.binding_nonce else os.urandom(32)
    digest = binding_digest(ctx.ravenport, role, agent, key, wallet, listing, nonce)
    on_chain = ctx.rpc.call(ctx.ravenport, BINDING_DIGEST, binding_tuple(role, agent, key, wallet, listing, nonce))
    if on_chain != digest:
        say(f"Ravenport computes digest 0x{on_chain.hex()} but this CLI computes 0x{digest.hex()}; not signing")
        return EXIT["refused"]
    print(json.dumps({"role": a.role, "agent": str(agent), "orderId": a.order_id, "nesp": ctx.nesp, "wallet": wallet,
                      "listing": str(listing), "nonce": "0x" + nonce.hex(),
                      "signature": "0x" + sign_digest(digest, ctx.key).hex()}))
    return 0


def _pending_steps(ctx: Ctx, journals: list[Journal]) -> dict[str, str]:
    pending = {}
    for j in journals:
        for step in ("approve", "create", "register", "bind", "accept"):
            txs = j.txs_for(step)
            if txs and tx_state(ctx, txs[-1], j.account) in (PENDING, UNKNOWN):
                pending[step] = txs[-1].hash
    return pending


def _journal_line(ctx: Ctx, j: Journal) -> str:
    parts = []
    for tx in j.txs:
        state = tx_state(ctx, tx, j.account)
        if isinstance(state, dict):
            state = "mined" if state["status"] == "0x1" else "reverted"
        elif state == UNKNOWN:
            state = "signed, not on the node (resume rebroadcasts it)"
        elif state == DROPPED:
            state = "dropped (nonce used by another tx)"
        parts.append(f"{tx.step} {tx.hash} nonce {tx.nonce}: {state}")
    order = f"order {j.order_id}" if j.order_id is not None else "no order id yet"
    return f"{j.role}/{j.name} ({j.account}, {order}): " + ("; ".join(parts) or "nothing signed yet")


def cmd_status(ctx: Ctx, a) -> int:
    journals = [j for j in all_journals(ctx.state_dir) if j.chain_id == ctx.chain_id and j.nesp == ctx.nesp]
    if a.intent:
        path = intent_path(ctx.state_dir, "client", a.intent)
        if not path.exists():
            say(f"no intent {a.intent!r} in {ctx.state_dir}")
            return EXIT["refused"]
        j = Journal.load(path)
        if j.order_id is None:
            pending = _pending_steps(ctx, [j])
            out = {"intent": a.intent, "orderId": None, "rows": [
                ["NESP create", "client", "pending" if pending else "none",
                 f"tx {pending['create']} not mined" if "create" in pending else "nothing in flight; run resume"]],
                "situation": "No order yet: the create transaction has not landed. No second order is signed "
                             "while it can still land.", "journals": [_journal_line(ctx, j)]}
            return _print_status(out, a.json)
        order_id = j.order_id
    elif a.order_id is not None:
        order_id = a.order_id
    else:
        lines = [_journal_line(ctx, j) for j in journals]
        print("\n".join(lines) if lines else f"no journals in {ctx.state_dir}")
        return 0
    mine = [j for j in journals if j.order_id == order_id]
    f = read_facts(ctx.rpc, ctx.ravenport, ctx.order_key(order_id), ctx.from_block)
    rows = status_rows(f, _pending_steps(ctx, mine))
    note = compensation(f) if f.order.exists and f.accepted_block is None and f.order.state == 0 else ""
    out = {"order": {"chainId": ctx.chain_id, "nesp": ctx.nesp, "orderId": order_id},
           "nespState": STATES[f.order.state] if f.order.exists else None, "situation": situation(f),
           "ifAbandoned": note, "rows": [list(r) for r in rows], "facts": _facts_json(f),
           "journals": [_journal_line(ctx, j) for j in mine]}
    return _print_status(out, a.json)


def _facts_json(f) -> dict:
    """The chain facts a party checks against its deal (SPEC §6.3, negotiation §5), as data rather than prose."""
    o = f.order
    bound = lambda b: None if b is None else {"agent": str(b.agent), "agentOwner": b.agent_owner,
                                              "wallet": b.wallet, "tx": b.tx, "block": b.block}
    return {
        "nespOrder": None if not o.exists else {
            "client": o.client, "contractor": o.contractor, "token": o.token, "escrow": str(o.escrow),
            "dueSec": o.due_sec, "revSec": o.rev_sec, "disSec": o.dis_sec, "feeRecipient": o.fee_recipient,
            "feeBps": o.fee_bps, "forfeitPolicy": o.forfeit_policy},
        "registered": f.registration.registered,
        "listing": None if f.listing is None else {"kind": f.listing.kind, "uri": f.listing.uri,
                                                   "contentHash": "0x" + f.listing.content_hash.hex()},
        "registeredTx": f.registered_tx,
        "clientBinding": bound(f.client_bound),
        "contractorBinding": bound(f.contractor_bound),
        "acceptedBlock": f.accepted_block,
    }


def _print_status(out: dict, as_json: bool) -> int:
    if as_json:
        print(json.dumps(out, indent=2))
        return 0
    if out.get("order"):
        o = out["order"]
        print(f"order {o['orderId']} on chain {o['chainId']}, NESP {o['nesp']}")
    print(f"situation: {out['situation']}")
    print(format_table([tuple(r) for r in out["rows"]]))
    if out.get("ifAbandoned"):
        print(f"if abandoned: {out['ifAbandoned']}")
    for line in out["journals"]:
        print(f"journal {line}")
    return 0


def cmd_resume(ctx: Ctx, a) -> int:
    if a.intent and not intent_path(ctx.state_dir, "client", a.intent).exists():
        say(f"no intent {a.intent!r} in {ctx.state_dir}")
        return EXIT["refused"]
    journals = [Journal.load(intent_path(ctx.state_dir, "client", a.intent))] if a.intent else all_journals(ctx.state_dir)
    code = 0
    for j in journals:
        if j.account != ctx.account:
            continue
        say(f"== {j.role}/{j.name}")
        code = max(code, _finish(ctx, j, None))
    return code


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--rpc", default=os.environ.get("RAVENPORT_RPC"), help="JSON-RPC URL (env RAVENPORT_RPC)")
    common.add_argument("--ravenport", default=os.environ.get("RAVENPORT_ADDRESS"),
                        help="Ravenport proxy address (env RAVENPORT_ADDRESS)")
    common.add_argument("--nesp", help="NESP address; defaults to Ravenport.nesp() and must equal it")
    common.add_argument("--state-dir", type=Path,
                        default=Path(os.environ.get("RAVENPORT_STATE_DIR", "~/.local/state/ravenport")).expanduser(),
                        help="journal directory (env RAVENPORT_STATE_DIR)")
    common.add_argument("--key-env", default="RAVENPORT_KEY", help="environment variable holding the wallet key")
    common.add_argument("--keystore", help="keystore file for the wallet key instead of --key-env")
    common.add_argument("--password-env", default="RAVENPORT_KEYSTORE_PASSWORD", help="variable with the keystore password")
    common.add_argument("--wait", type=float, default=120, help="seconds to wait for a receipt")
    common.add_argument("--rpc-timeout", type=float, default=30, help="seconds before an RPC call counts as unanswered")
    common.add_argument("--from-block", type=int, default=0, help="first block to search for logs")

    def listing_args(p, required=False):
        p.add_argument("--listing-kind", choices=KINDS, default="service")
        p.add_argument("--listing-uri", required=required)
        p.add_argument("--listing-hash", required=required)

    def signature_args(p):
        p.add_argument("--signature", help="the agent owner's AgentBinding signature, when the owner is another wallet")
        p.add_argument("--binding-nonce", help="the nonce that signature covers")
        p.add_argument("--owner-key-env", help="variable holding the agent owner's key, to sign the binding here")
        p.add_argument("--owner-keystore", help="keystore file of the agent owner (password in env "
                                                "RAVENPORT_OWNER_KEYSTORE_PASSWORD)")

    root = argparse.ArgumentParser(prog="ravenport", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    roles = root.add_subparsers(dest="role", required=True)

    client = roles.add_parser("client").add_subparsers(dest="cmd", required=True)
    p = client.add_parser("create", parents=[common])
    p.add_argument("--intent", required=True, help="name of this order intent; rerunning with it never makes a second order")
    p.add_argument("--contractor", required=True)
    p.add_argument("--token", default="eth", help="'eth' or an ERC-20 address")
    p.add_argument("--amount", type=int, default=0, help="escrow to deposit at creation, in token units")
    p.add_argument("--due", type=int, default=0, help="dueSec; 0 lets NESP use its default")
    p.add_argument("--rev", type=int, default=0, help="revSec; 0 lets NESP use its default")
    p.add_argument("--dis", type=int, default=0, help="disSec; 0 lets NESP use its default")
    p.add_argument("--forfeit-policy", type=int, choices=(0, 1, 2), default=0, help="0 default, 1 Donate, 2 Lock")
    p.set_defaults(fn=cmd_create)
    p = client.add_parser("register", parents=[common])
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("--intent", help="a create intent of this CLI")
    which.add_argument("--order-id", type=int, help="an order created elsewhere by this wallet")
    p.add_argument("--agent", help="client agent REGISTRY:ID (required for a demand listing)")
    listing_args(p, required=True)
    signature_args(p)
    p.set_defaults(fn=cmd_register)

    contractor = roles.add_parser("contractor").add_subparsers(dest="cmd", required=True)
    p = contractor.add_parser("bind", parents=[common])
    p.add_argument("--order-id", type=int, required=True)
    p.add_argument("--agent", required=True, help="contractor agent REGISTRY:ID")
    listing_args(p)
    signature_args(p)
    p.set_defaults(fn=cmd_bind)
    p = contractor.add_parser("accept", parents=[common])
    p.add_argument("--order-id", type=int, required=True)
    p.add_argument("--no-agent", action="store_true", help="accept without a contractor binding")
    p.add_argument("--agent", help="REGISTRY:ID the binding must name; without it any binding counts, since only this wallet can bind")
    p.set_defaults(fn=cmd_accept)

    owner = roles.add_parser("owner").add_subparsers(dest="cmd", required=True)
    p = owner.add_parser("sign-binding", parents=[common])
    p.add_argument("--role", choices=("client", "contractor"), required=True)
    p.add_argument("--agent", required=True, help="REGISTRY:ID owned by this key")
    p.add_argument("--order-id", type=int, required=True)
    p.add_argument("--wallet", required=True, help="the wallet that will send the registration or binding")
    p.add_argument("--binding-nonce", help="32-byte nonce; random when omitted")
    listing_args(p)
    p.set_defaults(fn=cmd_sign_binding)

    p = roles.add_parser("status", parents=[common])
    which = p.add_mutually_exclusive_group()
    which.add_argument("--intent")
    which.add_argument("--order-id", type=int)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_status, cmd=None)

    p = roles.add_parser("resume", parents=[common])
    p.add_argument("--intent", help="only this create intent")
    p.set_defaults(fn=cmd_resume, cmd=None)
    return root


def main(argv: list[str] | None = None) -> int:
    a = _parser().parse_args(argv)
    if not a.rpc or not a.ravenport:
        say("set --rpc and --ravenport (or RAVENPORT_RPC and RAVENPORT_ADDRESS)")
        return 1
    try:
        rpc = Rpc(a.rpc, a.rpc_timeout)
        ravenport = address(a.ravenport)
        nesp = rpc.call(ravenport, RAVENPORT_NESP).lower()
        if a.nesp and address(a.nesp) != nesp:
            say(f"Ravenport {ravenport} supports NESP {nesp}, not {address(a.nesp)}")
            return EXIT["refused"]
        owner_key = None
        if getattr(a, "owner_key_env", None) or getattr(a, "owner_keystore", None):
            owner_key = _key(a.owner_key_env or "", a.owner_keystore, "RAVENPORT_OWNER_KEYSTORE_PASSWORD")
        ctx = Ctx(rpc, int(rpc("eth_chainId"), 16), ravenport, nesp, a.state_dir, a.wait, a.from_block,
                  key=_key(a.key_env, a.keystore, a.password_env), owner_key=owner_key)
        if ctx.key is None and a.fn is not cmd_status:
            say(f"no wallet key: set {a.key_env} or pass --keystore")
            return 1
        return a.fn(ctx, a)
    except RpcUnavailable as e:
        say(f"RPC unavailable: {e}. Nothing was signed after the last journaled transaction; run resume later")
        return EXIT["pending"]
    except (RpcError, ValueError) as e:
        say(f"error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
