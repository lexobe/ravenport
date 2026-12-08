"""Drive a journal's goals to the chain state they ask for.

Every step first settles the transactions already journaled for it: it looks each hash up, rebroadcasts the
same signed bytes while the account nonce is still open, and treats a transaction as dropped only when the nonce
has moved past it without it. Only then does it read the chain, decide, and, if something is still missing, sign
one new transaction, journal it, and broadcast it.
"""

import os
from dataclasses import dataclass
from pathlib import Path

from eth_account import Account

from .chain import ZERO_ADDR, Rpc, RpcError, RpcUnavailable, poll, revert_name, sign_tx
from .contracts import (ACCEPT_ORDER, ALLOWANCE, APPROVE, BIND_CONTRACTOR, CREATE_AND_DEPOSIT, CREATE_ORDER,
                        NO_SLOT, ORDER_CREATED, OWNER_OF, RAVENPORT_ERRORS, REGISTER_ORDER, ROLE_CLIENT,
                        ROLE_CONTRACTOR, Agent, Listing, OrderKey, Slot, binding_digest, sign_digest)
from .facts import Verdict, accept_verdict, bind_verdict, read_facts, register_verdict
from .journal import Journal, Tx, all_journals

STEPS = ("create", "register", "bind", "accept")
EXIT = {"done": 0, "refused": 2, "closed": 3, "pending": 4, "waiting": 5}
PENDING, UNKNOWN, DROPPED = "pending", "unknown", "dropped"


class Stop(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass
class Ctx:
    rpc: Rpc
    chain_id: int
    ravenport: str
    nesp: str
    state_dir: Path
    wait: float
    from_block: int
    key: str | None = None
    owner_key: str | None = None

    @property
    def account(self) -> str:
        return Account.from_key(self.key).address.lower()

    def order_key(self, order_id: int) -> OrderKey:
        return OrderKey(self.chain_id, self.nesp, order_id)


def say(msg: str) -> None:
    print(msg, flush=True)


def fault(point: str) -> None:
    """Test hook: RAVENPORT_FAULT=<point> ends the process here, as a crash would."""
    if os.environ.get("RAVENPORT_FAULT") == point:
        os._exit(86)


def tx_state(ctx: Ctx, tx: Tx, account: str) -> dict | str:
    """The receipt, or PENDING (the node holds it), UNKNOWN (the node does not know it and its nonce is still open,
    so the stored bytes can still be mined) or DROPPED (another transaction used its nonce)."""
    receipt = ctx.rpc("eth_getTransactionReceipt", tx.hash)
    if receipt:
        return receipt
    if ctx.rpc("eth_getTransactionByHash", tx.hash):
        return PENDING
    if ctx.rpc.nonce(account, "latest") > tx.nonce:
        return ctx.rpc("eth_getTransactionReceipt", tx.hash) or DROPPED
    return UNKNOWN


def settle(ctx: Ctx, tx: Tx) -> dict | None:
    """The receipt of a journaled transaction, or None if it was dropped. Rebroadcasts the stored bytes while the
    nonce is open. Raises Stop("pending") when the outcome is still open after the wait."""
    sent = False

    def look():
        nonlocal sent
        state = tx_state(ctx, tx, ctx.account)
        if state == UNKNOWN and not sent:
            sent = True
            try:
                ctx.rpc("eth_sendRawTransaction", tx.raw)
            except RpcError:
                pass
        return None if state in (PENDING, UNKNOWN) else state

    try:
        out = poll(look, ctx.wait)
    except RpcUnavailable as e:
        raise Stop("pending", f"{tx.step} tx {tx.hash}: outcome unknown, the RPC did not answer ({e}). Nothing new "
                              "was signed; run `resume` when the RPC answers") from None
    if out is None:
        raise Stop("pending", f"{tx.step} tx {tx.hash} (nonce {tx.nonce}) is not mined yet and can still be mined; "
                              "no other transaction is signed for this step until it lands or its nonce is used. "
                              "Run `resume` later")
    if out == DROPPED:
        say(f"{tx.step}: tx {tx.hash} was dropped; nonce {tx.nonce} went to another transaction")
        return None
    return out


def settle_all(ctx: Ctx, j: Journal, step: str) -> dict | None:
    """Settle every journaled transaction of a step; the first successful receipt, if any."""
    for tx in j.txs_for(step):
        receipt = settle(ctx, tx)
        if receipt and receipt["status"] == "0x1":
            return receipt
        if receipt:
            say(f"{step}: tx {tx.hash} reverted in block {int(receipt['blockNumber'], 16)}")
    return None


def send_new(ctx: Ctx, j: Journal, step: str, to: str, data: bytes, value: int = 0) -> dict | None:
    """Simulate, sign, journal, broadcast and settle one new transaction."""
    call = {"from": ctx.account, "to": to, "data": "0x" + data.hex(), "value": hex(value)}
    try:
        gas = int(ctx.rpc("eth_estimateGas", call), 16)
    except RpcError as e:
        raise Stop("refused", f"{step} would revert: {revert_name(e.data, RAVENPORT_ERRORS)}") from None
    nonce = ctx.rpc.nonce(ctx.account, "pending")
    gas_price = int(ctx.rpc("eth_gasPrice"), 16) * 2
    raw, tx_hash = sign_tx(ctx.key, ctx.chain_id, nonce, to, data, value, gas * 13 // 10, gas_price)
    tx = Tx(step, tx_hash, raw, nonce)
    j.txs.append(tx)
    j.save()
    fault(f"after-sign:{step}")
    say(f"{step}: signed tx {tx_hash} (nonce {nonce}), journaled; broadcasting")
    try:
        ctx.rpc("eth_sendRawTransaction", raw)
    except (RpcError, RpcUnavailable) as e:
        say(f"{step}: broadcast gave no clear answer ({e}); looking the hash up")
    fault(f"after-send:{step}")
    return settle(ctx, tx)


def _order_from_receipt(ctx: Ctx, j: Journal, receipt: dict) -> int:
    created = [ORDER_CREATED.decode(log) for log in receipt["logs"]
               if log["address"].lower() == ctx.nesp and log["topics"][0] == ORDER_CREATED.topic]
    mine = [c for c in created if c["client"] == ctx.account]
    if len(mine) != 1:
        raise Stop("refused", f"create receipt {receipt['transactionHash']} has {len(mine)} OrderCreated logs "
                              f"for this wallet; expected one")
    return mine[0]["orderId"]


def _create_still_mined(ctx: Ctx, j: Journal) -> bool:
    receipt = ctx.rpc("eth_getTransactionReceipt", j.txs_for("create")[-1].hash)
    return bool(receipt) and receipt["blockHash"] == j.create_block


def _pending_create_elsewhere(ctx: Ctx, j: Journal) -> str | None:
    for other in all_journals(ctx.state_dir):
        if (other.path == j.path or other.account != ctx.account or other.chain_id != ctx.chain_id
                or other.order_id is not None or not other.txs_for("create")):
            continue
        if tx_state(ctx, other.txs_for("create")[-1], ctx.account) in (PENDING, UNKNOWN):
            return other.name
    return None


def ensure_create(ctx: Ctx, j: Journal) -> str:
    if j.order_id is not None:
        if _create_still_mined(ctx, j):
            return f"order {j.order_id} created (block {j.create_block})"
        say(f"create: the block {j.create_block} that held order {j.order_id} is no longer on the chain; "
            "re-checking the create transaction")
        old, j.order_id, j.create_block = j.order_id, None, None
        j.save()
    else:
        old = None
    receipt = settle_all(ctx, j, "create")
    if receipt is None:
        if (busy := _pending_create_elsewhere(ctx, j)) is not None:
            raise Stop("pending", f"create intent {busy!r} of this wallet still has a transaction that can be mined; "
                                  "finish it first (resume) so no second order is created by mistake")
        p = j.goals["create"]
        token, amount = p["token"], p["amount"]
        if amount and token != ZERO_ADDR:
            ensure_approve(ctx, j, token, amount)
        args = (token, p["contractor"], p["dueSec"], p["revSec"], p["disSec"], ZERO_ADDR, 0, p["forfeitPolicy"])
        if amount:
            data, value = CREATE_AND_DEPOSIT.calldata(*args, amount), amount if token == ZERO_ADDR else 0
        else:
            data, value = CREATE_ORDER.calldata(*args), 0
        receipt = send_new(ctx, j, "create", ctx.nesp, data, value)
        if not receipt or receipt["status"] != "0x1":
            raise Stop("refused", "the create transaction did not create an order; see above")
    j.order_id, j.create_block = _order_from_receipt(ctx, j, receipt), receipt["blockHash"]
    j.save()
    moved = f" (was {old} before the chain reorganised)" if old not in (None, j.order_id) else ""
    return f"order {j.order_id} created in tx {receipt['transactionHash']}{moved}"


def ensure_approve(ctx: Ctx, j: Journal, token: str, amount: int) -> None:
    settle_all(ctx, j, "approve")
    if ctx.rpc.call(token, ALLOWANCE, ctx.account, ctx.nesp) >= amount:
        return
    receipt = send_new(ctx, j, "approve", token, APPROVE.calldata(ctx.nesp, amount))
    if not receipt or receipt["status"] != "0x1":
        raise Stop("refused", f"approve of {amount} to NESP did not land; see above")


def listing_of(p: dict | None) -> Listing | None:
    return Listing(p["kind"], p["uri"], bytes.fromhex(p["hash"].removeprefix("0x"))) if p else None


def agent_slot(ctx: Ctx, j: Journal, step: str, role: int, agent: Agent, key: OrderKey, listing: Listing) -> Slot:
    """The agent slot for a call: empty consent when this wallet owns the agent, else the owner's signature."""
    owner = ctx.rpc.call(agent.registry, OWNER_OF, agent.agent_id).lower()
    if owner == ctx.account:
        return Slot(agent)
    p = j.goals[step]
    if not p.get("signature") and ctx.owner_key:
        signer = Account.from_key(ctx.owner_key).address.lower()
        if signer != owner:
            raise Stop("refused", f"the owner key is {signer}, but agent {agent} is owned by {owner}")
        nonce = os.urandom(32)
        digest = binding_digest(ctx.ravenport, role, agent, key, ctx.account, listing, nonce)
        p["nonce"], p["signature"] = "0x" + nonce.hex(), "0x" + sign_digest(digest, ctx.owner_key).hex()
        j.save()
    if not p.get("signature"):
        raise Stop("refused", f"agent {agent} is owned by {owner}, not this wallet {ctx.account}. Give the owner's "
                              "AgentBinding signature (--signature and --binding-nonce, from `owner sign-binding`) "
                              "or the owner key (--owner-key-env / --owner-keystore)")
    return Slot(agent, bytes.fromhex(p["nonce"][2:]), bytes.fromhex(p["signature"][2:]))


def _ravenport_step(ctx: Ctx, j: Journal, step: str, decide) -> str:
    """Shared shape of register, bind and accept: settle, read, decide, send once, read again. `decide` returns a
    Verdict to stop on, or the (to, calldata) of the one transaction still needed."""
    settle_all(ctx, j, step)
    key = ctx.order_key(j.order_id)
    verdict = decide(read_facts(ctx.rpc, ctx.ravenport, key, ctx.from_block), key)
    if isinstance(verdict, Verdict):
        if verdict.kind == "done":
            return verdict.message
        raise Stop(verdict.kind, verdict.message)
    receipt = send_new(ctx, j, step, *verdict)
    after = decide(read_facts(ctx.rpc, ctx.ravenport, key, ctx.from_block), key)
    if not isinstance(after, Verdict):
        raise Stop("refused", f"{step} tx did not take effect; nothing else was sent")
    if after.kind == "done":
        return f"landed in tx {receipt['transactionHash']}" if receipt else after.message
    raise Stop(after.kind, after.message)


def ensure_register(ctx: Ctx, j: Journal) -> str:
    p = j.goals["register"]
    listing, agent = listing_of(p["listing"]), Agent.parse(p["agent"]) if p.get("agent") else None

    def decide(f, key):
        v = register_verdict(f, ctx.account, listing, agent)
        if v.kind != "go":
            return v
        slot = agent_slot(ctx, j, "register", ROLE_CLIENT, agent, key, listing).abi() if agent else NO_SLOT
        return ctx.ravenport, REGISTER_ORDER.calldata(ctx.nesp, key.order_id, slot, listing.abi())

    return _ravenport_step(ctx, j, "register", decide)


def ensure_bind(ctx: Ctx, j: Journal) -> str:
    p = j.goals["bind"]
    given, agent = listing_of(p.get("listing")), Agent.parse(p["agent"])

    def decide(f, key):
        v = bind_verdict(f, ctx.account, agent, given)
        if v.kind != "go":
            return v
        listing = given or f.listing
        if listing is None:
            return Verdict("refused", f"no OrderRegistered log from block {ctx.from_block}; pass the listing "
                                      "(--listing-kind, --listing-uri, --listing-hash) or a lower --from-block")
        slot = agent_slot(ctx, j, "bind", ROLE_CONTRACTOR, agent, key, listing).abi()
        return ctx.ravenport, BIND_CONTRACTOR.calldata(ctx.nesp, key.order_id, slot, listing.abi())

    return _ravenport_step(ctx, j, "bind", decide)


def ensure_accept(ctx: Ctx, j: Journal) -> str:
    no_agent = j.goals["accept"].get("noAgent", False)

    def decide(f, key):
        v = accept_verdict(f, ctx.account, no_agent)
        return v if v.kind != "go" else (ctx.nesp, ACCEPT_ORDER.calldata(key.order_id))

    return _ravenport_step(ctx, j, "accept", decide)


ENSURE = {"create": ensure_create, "register": ensure_register, "bind": ensure_bind, "accept": ensure_accept}


def drive(ctx: Ctx, j: Journal, force: str | None = None) -> int:
    """Run every unfinished goal of a journal in flow order; `force` re-runs a goal even if it was final.
    Returns the exit code of the first goal that stops, else 0."""
    if j.chain_id != ctx.chain_id or j.nesp != ctx.nesp or j.ravenport != ctx.ravenport:
        say(f"{j.name}: journal is for chain {j.chain_id}, Ravenport {j.ravenport}, NESP {j.nesp}; "
            "this RPC and configuration point elsewhere")
        return EXIT["refused"]
    if j.account != ctx.account:
        say(f"{j.name}: journal belongs to wallet {j.account}, not {ctx.account}")
        return EXIT["refused"]
    for step in STEPS:
        goal = j.goals.get(step)
        if goal is None or (goal.get("final") and step != force and step != "create"):
            continue
        try:
            message = ENSURE[step](ctx, j)
            kind = "done"
        except Stop as stop:
            kind, message = stop.kind, str(stop)
        goal["final"] = kind in ("done", "refused", "closed")
        j.save()
        say(f"{step}: {kind}: {message}")
        if kind != "done":
            return EXIT[kind]
    return 0
