"""Run the implementation against vectors.json: recompute every output from its inputs, and hold behaviour to the hand-written `expect`."""

import gen_vectors
from ravenport_blind import factgraph
from ravenport_blind import ravenport as rp
from ravenport_blind.chain import FakeChain
from ravenport_blind.jsonio import from_json
from ravenport_blind.negotiation import OfferBook


def test_file_is_current(vectors):
    assert gen_vectors.build() == vectors


def test_spec_typehash_string_is_reproduced(vectors):
    assert vectors["constants"]["agentOrderAuthEncodeType"] == (
        "AgentOrderAuth(uint8 role,address identityRegistry,uint256 agentId,address nesp,address client,address contractor,"
        "address tokenAddr,uint48 dueSec,uint48 revSec,uint48 disSec,uint8 listingKind,string listingUri,bytes32 listingHash,"
        "bytes32 nonce)")
    assert vectors["constants"] == rp.constants()


def test_agent_order_auth(vectors):
    for v in vectors["agentOrderAuth"]:
        d, m = from_json(v["domain"]), from_json(v["message"])
        assert "0x" + rp.auth_digest(d["chainId"], d["verifyingContract"], m).hex() == v["digest"], v["name"]
        assert rp.auth_digest_calldata(m) == v["authDigestCalldata"], v["name"]


def test_ravenport_listing(vectors):
    for v in vectors["ravenportListing"]:
        assert "0x" + rp.listing_digest(from_json(v["message"])).hex() == v["digest"], v["name"]


def test_ravenport_deal(vectors):
    from ravenport_blind.negotiation import deal_values, parse_message
    for v in vectors["ravenportDeal"]:
        deal = deal_values(parse_message(v["offer"] | {"dealSig": "0x"}))
        assert deal == from_json(v["deal"]), v["name"]
        assert "0x" + rp.deal_digest(deal).hex() == v["digest"], v["name"]


def test_place_order(vectors):
    for v in vectors["placeOrder"]:
        args = from_json(v["args"])
        assert rp.place_order_calldata(args) == v["calldata"], v["name"]
        result = rp.place_order(FakeChain.from_json(v["chain"]), v["msgSender"], int(v["msgValue"]), args, int(v["nextOrderId"]))
        assert result == v["result"], v["name"]
        assert {k: result[k] for k in v["expect"] if k in result} == v["expect"], v["name"]


def test_negotiation(vectors):
    for s in vectors["negotiation"]:
        book = OfferBook(FakeChain.from_json(s["chain"]))
        for i, step in enumerate(s["steps"]):
            effective, reason = book.receive(step["message"], step["now"])
            assert {"effective": effective, "reason": reason} == step["expect"], (s["name"], i)
        last = s["steps"][-1]["now"]
        assert {k: book.state(k, last).value for k in s["expectStates"]} == s["expectStates"], s["name"]


def project(graph: dict) -> dict:
    keep = ("orderId", "nesp", "implementation", "client", "contractor", "clientAgent", "contractorAgent")
    return {
        "edges": [{k: e[k] for k in keep} | {"facts": [[f["fact"], f["event"], f["blockNumber"]] for f in e["facts"]]}
                  for e in graph["edges"]],
        "agents": graph["nodes"]["agents"],
        "wallets": graph["nodes"]["wallets"],
        "listings": graph["nodes"]["listings"],
        "duplicateOrderPlacedBlocks": [d["blockNumber"] for d in graph["duplicateOrderPlaced"]],
    }


def test_fact_graph(vectors):
    for v in vectors["factGraph"]:
        p = v["params"]
        graph = factgraph.fold(v["logs"], chain_id=p["chainId"], official_proxies=p["officialProxies"],
                               nesp_abi=v["nespAbi"], finalized_block=p["finalizedBlock"])
        assert graph == v["result"], v["name"]
        assert project(graph) == v["expect"], v["name"]


def test_fold_ignores_log_order(vectors):
    v = vectors["factGraph"][0]
    p = v["params"]
    graph = factgraph.fold(list(reversed(v["logs"])), chain_id=p["chainId"], official_proxies=p["officialProxies"],
                           nesp_abi=v["nespAbi"], finalized_block=p["finalizedBlock"])
    assert graph == v["result"]


def test_listing_check(vectors):
    for v in vectors["listingCheck"]:
        doc = None if v["documentHex"] is None else bytes.fromhex(v["documentHex"][2:])
        assert factgraph.verify_listing(doc, v["listingHash"], v["owner"]) == v["expect"] == v["result"], v["name"]
