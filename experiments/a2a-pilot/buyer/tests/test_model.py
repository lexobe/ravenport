"""Negotiation §3 format checks on received messages."""

import copy

import pytest

from buyer.model import FormatError, parse_message
from buyer.tests.test_eip712 import sample_offer


def wire() -> dict:
    o = sample_offer(True, False)
    w = o.wire()
    w["dealSig"] = "0x" + "11" * 65
    return w


def test_unknown_fields_are_ignored_and_upper_case_hex_is_read_by_value():
    w = wire()
    w["extra"] = {"anything": 1}
    w["id"] = w["id"].upper().replace("0X", "0x")
    assert parse_message(w).id == w["id"].lower()


@pytest.mark.parametrize("mutate", [
    lambda w: w["terms"].pop("client"),
    lambda w: w["terms"].update(price="0100"),
    lambda w: w["terms"].update(price=100),
    lambda w: w["terms"].update(dueSec="3600"),
    lambda w: w["terms"]["contractorAgent"].update(agentRegistry=w["terms"]["contractorAgent"]["agentRegistry"].upper()),
    lambda w: w["terms"].update(contractorAgent=None),
    lambda w: w["terms"].update(clientAgent=w["terms"]["contractorAgent"]),
    lambda w: w.update(id="0x1234"),
    lambda w: w.pop("from"),
    lambda w: w["listing"].update(kind=2),
    lambda w: w["terms"].update(dueSec=0),
    lambda w: w["terms"].update(disSec=0),
])
def test_malformed_offers_are_not_received(mutate):
    w = copy.deepcopy(wire())
    mutate(w)
    with pytest.raises(FormatError):
        parse_message(w)


def test_accept_and_decline_need_reply_to():
    with pytest.raises(FormatError):
        parse_message({"type": "ravenport.accept", "id": "0x" + "00" * 32, "from": None, "dealSig": "0x00"})
    with pytest.raises(FormatError):
        parse_message({"type": "ravenport.decline", "id": "0x" + "00" * 32, "from": None, "sig": "0x00"})
