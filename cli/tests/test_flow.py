"""The two-step flow end to end on the real NESPCore, and reruns of each step after it succeeded."""

import json

from eth_account import Account

from chainenv import LISTING, create_args, rows, status
from ravenport_cli.contracts import (ACCEPTED, AGENT_BOUND, ALLOWANCE, ORDER_CREATED, ORDER_REGISTERED, ROLE_CLIENT,
                                     ROLE_CONTRACTOR)


def test_full_flow_and_reruns_send_nothing_new(env):
    assert env.cli("client", *create_args(env, "job-1")).returncode == 0
    order_id = status(env, "client", "--intent", "job-1")["order"]["orderId"]
    register = ["client", "register", "--intent", "job-1", "--agent", env.agent(1), *LISTING]
    assert env.cli("client", *register).returncode == 0
    bind = ["contractor", "bind", "--order-id", str(order_id), "--agent", env.agent(2)]
    assert env.cli("contractor", *bind).returncode == 0
    assert env.cli("contractor", "contractor", "accept", "--order-id", str(order_id)).returncode == 0
    nonces = env.nonce("client"), env.nonce("contractor")

    again = [env.cli("client", *create_args(env, "job-1")), env.cli("client", *register),
             env.cli("contractor", *bind), env.cli("contractor", "contractor", "accept", "--order-id", str(order_id))]

    assert [r.returncode for r in again] == [0, 0, 0, 0]
    assert "already registered" in again[1].stdout and "already bound" in again[2].stdout
    assert (env.nonce("client"), env.nonce("contractor")) == nonces
    assert len(env.logs(env.nesp, ORDER_CREATED)) == 1
    assert len(env.logs(env.ravenport, ORDER_REGISTERED)) == 1
    bound = env.logs(env.ravenport, AGENT_BOUND)
    assert sorted((b["role"], b["agentId"], b["wallet"]) for b in bound) == [
        (ROLE_CLIENT, 1, env.addr["client"]), (ROLE_CONTRACTOR, 2, env.addr["contractor"])]
    assert len(env.logs(env.nesp, ACCEPTED)) == 1
    st = status(env, "contractor", "--order-id", str(order_id))
    assert rows(st) == {"NESP create": "done", "Ravenport register": "done", "Ravenport bind": "done",
                        "NESP accept": "done", "NESP state": "Executing"}
    assert st["situation"].startswith("Accepted after registration")


def test_erc20_order_approves_once_across_a_crash_before_the_create(env):
    args = create_args(env, "erc20", "--token", env.token)
    assert env.cli("client", *args, fault="after-sign:create").returncode == 86

    out = env.cli("client", "resume")

    assert out.returncode == 0
    assert env.nonce("client") == 2
    assert env.rpc.call(env.token, ALLOWANCE, env.addr["client"], env.nesp) == 0
    created = env.logs(env.nesp, ORDER_CREATED)
    assert [(c["client"], c["tokenAddr"]) for c in created] == [(env.addr["client"], env.token)]


def test_agent_owned_by_another_wallet_binds_with_the_owner_signature(env):
    assert env.cli("client", *create_args(env, "job")).returncode == 0
    order_id = str(status(env, "client", "--intent", "job")["order"]["orderId"])
    assert env.cli("client", "client", "register", "--intent", "job", *LISTING).returncode == 0
    signed = env.cli("owner", "owner", "sign-binding", "--role", "contractor", "--agent", env.agent(3),
                     "--order-id", order_id, "--wallet", env.addr["contractor"])
    assert signed.returncode == 0
    sig = json.loads(signed.stdout)

    out = env.cli("contractor", "contractor", "bind", "--order-id", order_id, "--agent", env.agent(3),
                  "--signature", sig["signature"], "--binding-nonce", sig["nonce"])

    assert out.returncode == 0
    [bound] = [b for b in env.logs(env.ravenport, AGENT_BOUND) if b["role"] == ROLE_CONTRACTOR]
    assert (bound["agentId"], bound["agentOwner"], bound["wallet"]) == (3, env.addr["owner"], env.addr["contractor"])


def test_owner_key_signs_the_client_binding_and_keys_stay_out_of_the_journal(env, tmp_path):
    keystore = tmp_path / "client.json"
    keystore.write_text(json.dumps(Account.encrypt(env.keys["client"], "pw", kdf="pbkdf2", iterations=2)))
    assert env.cli("client", *create_args(env, "job", "--keystore", str(keystore)),
                   extra_env={"RAVENPORT_KEY": "", "RAVENPORT_KEYSTORE_PASSWORD": "pw"}).returncode == 0

    out = env.cli("client", "client", "register", "--intent", "job", "--agent", env.agent(3), *LISTING,
                  "--owner-key-env", "OWNER_KEY", extra_env={"OWNER_KEY": env.keys["owner"]})

    assert out.returncode == 0
    [bound] = env.logs(env.ravenport, AGENT_BOUND)
    assert (bound["role"], bound["agentOwner"], bound["wallet"]) == (ROLE_CLIENT, env.addr["owner"], env.addr["client"])
    journal = "".join(p.read_text() for p in env.state_dir("client").rglob("*.json"))
    for key in env.keys.values():
        assert key.removeprefix("0x") not in journal


def test_fees_do_not_feed_on_the_clis_own_tips(env):
    start = int(env.rpc("eth_gasPrice"), 16)
    for i in range(8):
        assert env.cli("client", *create_args(env, f"burst-{i}")).returncode == 0

    assert int(env.rpc("eth_gasPrice"), 16) <= 2 * start


def test_accept_refuses_a_binding_of_another_agent_and_status_json_carries_the_order(env):
    assert env.cli("client", *create_args(env, "job")).returncode == 0
    order_id = str(status(env, "client", "--intent", "job")["order"]["orderId"])
    assert env.cli("client", "client", "register", "--intent", "job", *LISTING).returncode == 0
    assert env.cli("contractor", "contractor", "bind", "--order-id", order_id, "--agent", env.agent(2)).returncode == 0

    wrong = env.cli("contractor", "contractor", "accept", "--order-id", order_id, "--agent", env.agent(3))
    st = status(env, "contractor", "--order-id", order_id)

    assert wrong.returncode == 2 and "SPEC §6.3" in wrong.stdout
    assert not env.logs(env.nesp, ACCEPTED)
    facts = st["facts"]
    assert facts["nespOrder"]["contractor"] == env.addr["contractor"] and facts["nespOrder"]["feeBps"] == 0
    assert facts["contractorBinding"]["agent"] == env.agent(2) and facts["clientBinding"] is None
    assert facts["listing"]["uri"] == LISTING[3]
    assert env.cli("contractor", "contractor", "accept", "--order-id", order_id).returncode == 0
