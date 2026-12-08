"""Verdicts are pure functions of the facts, so a state the chain rarely shows can be built directly."""

from ravenport_cli.contracts import INITIALIZED, Agent, Order, OrderKey, Registration
from ravenport_cli.facts import Bound, Facts, accept_verdict

NESP, ME, CLIENT, REGISTRY = "0x" + "11" * 20, "0x" + "22" * 20, "0x" + "33" * 20, "0x" + "44" * 20
ZERO = "0x" + "00" * 20
AGENT = Agent(REGISTRY, 7)


def facts(contractor_bound_flag: bool, bound: bool) -> Facts:
    order = Order(CLIENT, ME, ZERO, INITIALIZED, 1, 1, 10, 0, 0, 0, 1, ZERO, 0, 0)
    registration = Registration(b"\x01" * 32, ZERO, contractor_bound_flag, 0)
    log = Bound(AGENT, ME, ME, "0x" + "ab" * 32, 5) if bound else None
    return Facts(key=OrderKey(31337, NESP, 1), order=order, registration=registration, listing=None,
                 registered_tx=None, client_bound=None, contractor_bound=log, accepted_block=None, now=0)


def test_accept_needs_both_the_log_and_the_registration_flag():
    assert accept_verdict(facts(True, True), ME, no_agent=False, agent=AGENT).kind == "go"
    held = accept_verdict(facts(False, True), ME, no_agent=False, agent=AGENT)
    assert held.kind == "waiting" and "SPEC §6.3" in held.message
    assert accept_verdict(facts(True, False), ME, no_agent=False, agent=AGENT).kind == "refused"
