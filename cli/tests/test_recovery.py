"""Crashes, lost RPC replies, conflicts, late registrations, cancels and a reorg, on the real NESPCore."""

import re

import pytest

from chainenv import ACCEPT_ORDER, CANCEL_ORDER, LISTING, OTHER_LISTING, create_args, rows, status
from ravenport_cli.chain import RpcError, sign_tx
from ravenport_cli.contracts import (ACCEPTED, AGENT_BOUND, CREATE_ORDER, GET_ORDER, ORDER_CREATED, ORDER_REGISTERED,
                                     REGISTRATION, Order, Registration)

CRASH = 86


def journal_hash(env, who: str, step: str, *args: str) -> str:
    [line] = status(env, who, *args)["journals"]
    return re.search(rf"{step} (0x[0-9a-f]{{64}})", line).group(1)


def created_by(env, who: str) -> list[dict]:
    return [c for c in env.logs(env.nesp, ORDER_CREATED) if c["client"] == env.addr[who]]


def setup_order(env, intent: str = "a") -> str:
    assert env.cli("client", *create_args(env, intent)).returncode == 0
    return str(status(env, "client", "--intent", intent)["order"]["orderId"])


def register(env, intent: str, *extra: str, **kw):
    return env.cli("client", "client", "register", "--intent", intent, "--agent", env.agent(1), *extra, **kw)


@pytest.mark.parametrize("retry", [["resume"], "same-command"], ids=["resume", "same-command"])
def test_crash_after_signing_before_sending_rebroadcasts_the_same_bytes(env, retry):
    assert env.cli("client", *create_args(env, "a"), fault="after-sign:create").returncode == CRASH
    assert env.nonce("client") == 0 and not created_by(env, "client")
    st = status(env, "client", "--intent", "a")
    assert rows(st) == {"NESP create": "pending"}
    signed = journal_hash(env, "client", "create", "--intent", "a")

    out = env.cli("client", *(retry if retry != "same-command" else create_args(env, "a")))

    assert out.returncode == 0
    assert [c["tx"] for c in created_by(env, "client")] == [signed]
    assert env.nonce("client") == 1


def test_crash_after_sending_waits_for_that_transaction(env):
    env.rpc("evm_setAutomine", False)
    assert env.cli("client", *create_args(env, "a"), fault="after-send:create").returncode == CRASH
    sent = journal_hash(env, "client", "create", "--intent", "a")
    assert rows(status(env, "client", "--intent", "a")) == {"NESP create": "pending"}

    rerun = env.cli("client", *create_args(env, "a"), wait=1)
    new_intent = env.cli("client", *create_args(env, "b"), wait=1)

    assert rerun.returncode == 4 and "can still be mined" in rerun.stdout
    assert new_intent.returncode == 4 and "'a'" in new_intent.stdout
    assert int(env.rpc("eth_getTransactionCount", env.addr["client"], "pending"), 16) == 1
    env.rpc("evm_mine")
    env.rpc("evm_setAutomine", True)
    assert env.cli("client", "resume").returncode == 0
    assert [c["tx"] for c in created_by(env, "client")] == [sent]


@pytest.mark.parametrize("hang", [3, 0], ids=["reply-times-out", "connection-dropped"])
def test_lost_reply_to_the_broadcast_finds_the_mined_transaction(env, proxy, hang):
    proxy.lose("eth_sendRawTransaction", forward=True, hang=hang)

    out = env.cli("client", *create_args(env, "a"), rpc=proxy.url)

    assert out.returncode == 0
    assert proxy.seen.count("eth_sendRawTransaction") == 1
    assert len(created_by(env, "client")) == 1 and env.nonce("client") == 1


def test_lost_broadcast_and_dead_rpc_leave_a_pending_intent_that_resume_finishes(env, proxy):
    proxy.lose("eth_sendRawTransaction", forward=False, then_down=True)

    out = env.cli("client", *create_args(env, "a"), rpc=proxy.url)

    assert out.returncode == 4 and "outcome unknown" in out.stdout
    assert env.nonce("client") == 0
    proxy.down = False
    assert env.cli("client", "resume", rpc=proxy.url).returncode == 0
    assert len(created_by(env, "client")) == 1


def test_create_is_signed_again_only_after_its_nonce_went_elsewhere(env):
    assert env.cli("client", *create_args(env, "a"), fault="after-sign:create").returncode == CRASH
    first = journal_hash(env, "client", "create", "--intent", "a")
    env.send(env.keys["client"], env.addr["other"], b"", value=1)

    out = env.cli("client", "resume")

    assert out.returncode == 0 and "was dropped" in out.stdout
    [created] = created_by(env, "client")
    assert created["tx"] != first


def test_crashed_registration_is_pending_and_resume_registers(env):
    order_id = setup_order(env)
    assert register(env, "a", *LISTING, fault="after-sign:register").returncode == CRASH
    st = status(env, "client", "--order-id", order_id)
    assert rows(st)["Ravenport register"] == "pending"
    assert st["situation"].startswith("Created on NESP but not registered")

    assert env.cli("client", "resume").returncode == 0

    assert len(env.logs(env.ravenport, ORDER_REGISTERED)) == 1


def test_conflicting_registration_is_refused(env):
    order_id = setup_order(env)
    assert register(env, "a", *LISTING).returncode == 0
    nonce = env.nonce("client")

    other_listing = register(env, "a", *OTHER_LISTING)
    no_agent = env.cli("client", "client", "register", "--order-id", order_id, *LISTING)

    assert (other_listing.returncode, no_agent.returncode) == (2, 2)
    assert "conflict" in other_listing.stdout and "conflict" in no_agent.stdout
    assert env.nonce("client") == nonce
    [registered] = env.logs(env.ravenport, ORDER_REGISTERED)
    assert registered["listingUri"] == "ipfs://listing-a"


def test_contractor_accepts_only_after_registration_and_its_binding(env):
    order_id = setup_order(env)
    accept = ["contractor", "accept", "--order-id", order_id]

    early = env.cli("contractor", *accept)
    assert early.returncode == 5 and "not registered" in early.stdout
    assert register(env, "a", *LISTING).returncode == 0
    unbound = env.cli("contractor", *accept)
    assert unbound.returncode == 2 and "bind your agent first" in unbound.stdout
    assert env.cli("contractor", "contractor", "bind", "--order-id", order_id, "--agent", env.agent(2)).returncode == 0
    other_agent = env.cli("contractor", "contractor", "bind", "--order-id", order_id, "--agent", env.agent(4))

    assert other_agent.returncode == 2 and "conflict" in other_agent.stdout
    assert [b["agentId"] for b in env.logs(env.ravenport, AGENT_BOUND) if b["role"] == 1] == [2]
    assert not env.logs(env.nesp, ACCEPTED)
    assert env.cli("contractor", *accept).returncode == 0
    assert len(env.logs(env.nesp, ACCEPTED)) == 1


def test_registration_after_acceptance_is_refused_for_good(env):
    order_id = setup_order(env)
    env.send(env.keys["contractor"], env.nesp, ACCEPT_ORDER.calldata(int(order_id)))

    out = register(env, "a", *LISTING)
    bind = env.cli("contractor", "contractor", "bind", "--order-id", order_id, "--agent", env.agent(2), *LISTING)

    assert out.returncode == 3
    assert "accepted on NESP" in out.stdout and "can never be registered" in out.stdout
    assert "Compensation, not rollback: NESP lets the contractor" in out.stdout and "rolled back" not in out.stdout
    assert bind.returncode == 3
    assert not env.logs(env.ravenport, ORDER_REGISTERED) and not env.logs(env.ravenport, AGENT_BOUND)
    st = status(env, "client", "--order-id", order_id)
    assert st["situation"].startswith("Accepted on NESP without a Ravenport registration")
    assert rows(st)["Ravenport register"] == "closed" and rows(st)["Ravenport bind"] == "closed"


@pytest.mark.parametrize("failure", ["lost-broadcast", "crash"])
def test_bound_but_not_accepted_resumes_the_accept(env, proxy, failure):
    order_id = setup_order(env)
    assert register(env, "a", *LISTING).returncode == 0
    assert env.cli("contractor", "contractor", "bind", "--order-id", order_id, "--agent", env.agent(2)).returncode == 0
    accept = ["contractor", "accept", "--order-id", order_id]
    if failure == "crash":
        assert env.cli("contractor", *accept, fault="after-sign:accept").returncode == CRASH
    else:
        proxy.lose("eth_sendRawTransaction", forward=False, then_down=True)
        assert env.cli("contractor", *accept, rpc=proxy.url).returncode == 4
        proxy.down = False

    st = status(env, "contractor", "--order-id", order_id)
    assert rows(st)["Ravenport bind"] == "done" and rows(st)["NESP accept"] == "pending"
    assert "Binding is not acceptance" in st["situation"] and not env.logs(env.nesp, ACCEPTED)

    assert env.cli("contractor", "resume", rpc=proxy.url).returncode == 0

    assert len(env.logs(env.nesp, ACCEPTED)) == 1 and env.nonce("contractor") == 2
    assert rows(status(env, "contractor", "--order-id", order_id))["NESP accept"] == "done"


def test_cancel_after_registration_stays_as_history(env):
    order_id = setup_order(env)
    assert register(env, "a", *LISTING).returncode == 0
    assert env.cli("contractor", "contractor", "bind", "--order-id", order_id, "--agent", env.agent(2)).returncode == 0
    env.send(env.keys["client"], env.nesp, CANCEL_ORDER.calldata(int(order_id)))

    accept = env.cli("contractor", "contractor", "accept", "--order-id", order_id)
    again = register(env, "a", *LISTING)
    table = env.cli("client", "status", "--order-id", order_id)

    assert accept.returncode == 3 and "can never be accepted" in accept.stdout
    assert again.returncode == 0 and "already registered" in again.stdout
    st = status(env, "client", "--order-id", order_id)
    assert st["situation"].startswith(
        "Cancelled on NESP before acceptance after registration and contractor binding. This is real history")
    assert rows(st) == {"NESP create": "done", "Ravenport register": "done", "Ravenport bind": "done",
                        "NESP accept": "closed", "NESP state": "Cancelled"}
    assert not env.logs(env.nesp, ACCEPTED)
    assert "situation: Cancelled on NESP" in table.stdout
    assert re.search(r"^NESP accept\s+contractor\s+closed", table.stdout, re.M)


def test_reorg_that_hands_the_order_id_to_another_client(env):
    order_id = setup_order(env)
    other = env.addr["other"]
    data = CREATE_ORDER.calldata("0x" + "00" * 20, env.addr["contractor"], 0, 0, 0, "0x" + "00" * 20, 0, 0)
    raw, _ = sign_tx(env.keys["other"], env.chain_id, 0, env.nesp, data, 0, 500_000,
                     int(env.rpc("eth_gasPrice"), 16) * 2)
    try:
        env.rpc("anvil_reorg", 1, [[raw, 0]])
    except RpcError as e:
        pytest.skip(f"anvil_reorg unavailable: {e}")
    assert Order.decode(env.rpc.call(env.nesp, GET_ORDER, int(order_id))).client == other

    by_id = env.cli("client", "client", "register", "--order-id", order_id, *LISTING)
    by_intent = register(env, "a", *LISTING)

    assert by_id.returncode == 2 and f"client is {other}" in by_id.stdout
    assert by_intent.returncode == 0 and f"was {order_id} before the chain reorganised" in by_intent.stdout
    new_id = status(env, "client", "--intent", "a")["order"]["orderId"]
    assert new_id != int(order_id)
    assert Order.decode(env.rpc.call(env.nesp, GET_ORDER, new_id)).client == env.addr["client"]
    assert not Registration.decode(env.rpc.call(env.ravenport, REGISTRATION, env.nesp, int(order_id))).registered
    assert Registration.decode(env.rpc.call(env.ravenport, REGISTRATION, env.nesp, new_id)).registered
    assert len(created_by(env, "client")) == 1
