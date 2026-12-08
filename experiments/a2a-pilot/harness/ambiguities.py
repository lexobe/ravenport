"""Pair the two parties' ambiguity lists by topic and write results/ambiguity-crosscheck.json.

Each topic names the seller and buyer entries that answer the same open question, whether their choices
differ, and the pilot check that observed the difference (from results/scenarios.json). Every id in both
lists must appear in some topic; the script refuses to write otherwise, so a changed list cannot slip by.
Usage: ambiguities.py RESULTS_DIR
"""
import json
import pathlib
import sys

PILOT = pathlib.Path(__file__).resolve().parent.parent

# differ: "yes" (the two choices still lead to different behaviour), "no" (they agree in effect), "one-sided"
# (only one party faces the question), "resolved" (a spec commit made it one rule; `before` says how the
# parties differed on the earlier base and what that broke). evidence: substrings of check names.
TOPICS = [
    {"topic": "supersession: who is the same sender and counterparty",
     "seller": ["supersede-identity"], "buyer": ["supersession-identity"], "differ": "resolved",
     "how": "f7a2acf: both compare terms wallets, so a counter to the buyer's agent and one to its bare wallet "
            "supersede each other on both sides.",
     "before": "The seller identified a party by its agent, the buyer by its wallet. S17 failed on the old base: "
               "the buyer saw the first counter expired, the seller valid, and the buyer refused an accept the "
               "seller would have honoured.",
     "evidence": ["supersedes the first on both sides", "no deal on the superseded counter"]},
    {"topic": "supersession: what is the same listing, and does an unsent offer supersede",
     "seller": ["supersede-listing-identity"], "buyer": ["supersession-scope"], "differ": "yes",
     "how": "The seller takes a listing as (kind, uri); the buyer as the full ListingRef with contentHash, and "
            "counts an offer built but not sent. After a listing document changes, a new offer on it supersedes "
            "the old one for the seller only. Not exercised: no listing changed during the run.",
     "evidence": []},
    {"topic": "which ids a message takes",
     "seller": ["which-ids-are-used", "replayed-offer-silence"], "buyer": ["seen-id-scope"], "differ": "resolved",
     "how": "f7a2acf: only sent messages and messages that passed every check take an id, so a forged copy sent "
            "first does not block the real message. A repeated offer id gets silence on both sides.",
     "before": "The buyer burned every id that arrived, the seller only accepted ones. Probe P1 split them on the "
               "old base (seller accepted the real message, buyer stayed silent).",
     "evidence": ["P1 a forged copy", "a replayed offer is treated as not received"]},
    {"topic": "repeated accept ids",
     "seller": ["repeat-decline-bytes"], "buyer": ["repeat-accept-decline", "accept-repeat-scope"], "differ": "no",
     "how": "Both resend the stored decline unchanged and answer a repeated accept from its first conclusion. "
            "Because the rule also covers an accept that failed its checks, a garbage copy of an accept sent "
            "first fixes a decline for the real accept on both sides (probe P6): the deal is blocked. That is the "
            "spec as written, reported as an open problem.",
     "evidence": ["a replayed accept that was declined", "a replayed accept that made a deal", "P6 a garbage copy"]},
    {"topic": "an accept undone by a later decline",
     "seller": ["offer-after-our-accept-is-declined"], "buyer": ["late-decline-of-accept-in-response"],
     "differ": "no",
     "how": "Both drop the deal, return the offer to its own state and leave any order on chain as it is.",
     "evidence": ["a late accept gets a signed decline"]},
    {"topic": "`from` against the sender's side of the terms",
     "seller": ["from-must-match-terms"], "buyer": ["which-side-sent", "from-of-my-messages"], "differ": "resolved",
     "how": "f7a2acf: `from` must equal the sender's agent in the terms, else the message is a format error.",
     "before": "The seller rejected a mismatching `from`, the buyer never compared it. Probe P2 split them on the "
               "old base (seller silent, buyer accepted).",
     "evidence": ["P2 from null"]},
    {"topic": "non-canonical strings on receipt",
     "seller": ["number-and-case-strictness", "terms-nesp-case"],
     "buyer": ["hex-case-on-receipt", "agent-registry-canonical", "terms-nesp-case"], "differ": "resolved",
     "how": "f7a2acf: an agentRegistry not in canonical form is a format error. Both still read hex fields and "
            "terms.nesp addresses in any case.",
     "before": "The seller hashed a checksummed agentRegistry in canonical form and accepted, the buyer rejected "
               "it; the three digests (buyer, seller, runner) split three ways. Probe P3 failed on the old base.",
     "evidence": ["P3 a checksummed agentRegistry"]},
    {"topic": "an offer on another NESP, or not naming the receiver",
     "seller": ["official-nesp"], "buyer": ["offer-not-addressed-to-me"], "differ": "yes",
     "how": "The seller declines an offer on another NESP by policy; the buyer treats it as a format failure and "
            "stays silent. Not exercised: all traffic used one NESP.",
     "evidence": []},
    {"topic": "offers against a listing, and 0 windows",
     "seller": ["offer-matches-listing", "zero-window-listing-offer", "zero-window-demand-bid"],
     "buyer": ["bid-terms-vs-demand", "listing-check-scope", "accept-checks-on-counter", "zero-window-listing-offer"],
     "differ": "no",
     "how": "Both require the exact ListingRef, token and windows of the listing and decline a mismatch; only the "
            "price is negotiated. Neither signs terms with a 0 window: the buyer refuses to offer on svc-erc20, "
            "the seller stays silent on a 0-window offer and refuses to bid on a 0-window demand.",
     "evidence": ["no deal on svc-erc20", "0 windows as not received", "seller counters at the listing price",
                  "buyer counters the bid at its budget"]},
    {"topic": "which deal an order answers when no notice names it",
     "seller": ["order-to-deal-without-notice", "earliest-deal-clock", "task-hash-differs"],
     "buyer": ["order-to-deal-link", "unnotified-order-mapping", "task-hash"], "differ": "resolved",
     "how": "c162e25 and f7a2acf: the earliest open deal of identical terms by the seller's own deal time; when "
            "the candidates' taskHash differ the seller waits for the notice. The buyer always notifies when the "
            "seller has an endpoint and sends no taskHash.",
     "before": "The seller took the newest matching deal; the buyer's stand-in any matching deal.",
     "evidence": ["ties each order to the earliest open deal"]},
    {"topic": "one order per deal",
     "seller": ["one-order-claim"], "buyer": ["one-deal-one-order-buyer"], "differ": "no",
     "how": "The seller claims a deal before its first bind or accept; the buyer refuses a second order for a deal "
            "unless forced, and the forced one is refused by the seller.",
     "evidence": ["seller refuses: a second order", "buyer refuses a second order for one deal by itself"]},
    {"topic": "the registered notice",
     "seller": ["notice-names-no-deal"], "buyer": ["notify-delivery", "registered-tx-hash"], "differ": "no",
     "how": "The buyer notifies once per run with txHash from the CLI's status facts (3efe0d1); the seller reads "
            "the registration itself and relies on neither txHash nor a notice naming no deal of its own.",
     "evidence": ["buyer notifies the registered order", "the second order's notification is delivered",
                  "bidder finds the order by scanning"]},
    {"topic": "escrow at creation and the seller's wait",
     "seller": ["escrow-wait"], "buyer": ["escrow-at-creation"], "differ": "no",
     "how": "The buyer deposits the full price with createAndDeposit; the seller waits on a short escrow and checks "
            "again later.",
     "evidence": ["seller accepts escrow = price + 1 wei", "seller does not accept while escrow is half",
                  "after a stranger tops it up"]},
    {"topic": "forfeit policy when nothing was agreed",
     "seller": ["forfeit-policy"], "buyer": ["forfeit-policy"], "differ": "no",
     "how": "The buyer creates with 0 (recorded as 1); the seller accepts any policy.",
     "evidence": []},
    {"topic": "orders without a client agent",
     "seller": ["client-agent-optional"], "buyer": [], "differ": "one-sided",
     "how": "The seller accepts them when the deal's clientAgent is null too.",
     "evidence": ["no client agent registered"]},
    {"topic": "windows recorded by NESP and the overflow check",
     "seller": ["nesp-default-windows", "overflow-recorded-zero-window"],
     "buyer": ["overflow-check-by-buyer", "overflow-zero-window"], "differ": "resolved",
     "how": "c162e25 and f7a2acf: deal windows are above 0 and the seller's check uses the windows getOrder "
            "returns, so no party reads NESP's defaults. The buyer still refuses on its own to create an order "
            "that fails the overflow check, unless forced; the spec places the check on the seller only.",
     "before": "Both read NESP's default-window constants, which are outside the public interface.",
     "evidence": ["the order's windows overflow", "seller refuses: latest timestamp",
                  "observed: whether the buyer creates"]},
    {"topic": "proof that a binding is the seller's own",
     "seller": ["own-binding-proof"], "buyer": [], "differ": "one-sided",
     "how": "Only the seller checks its binding before accepting; it also passes --agent to the CLI (3efe0d1).",
     "evidence": ["AgentBound role 1"]},
    {"topic": "registration files and discovery",
     "seller": ["demand-discovery"], "buyer": ["registration-file-shape", "a2a-endpoint-discovery"], "differ": "no",
     "how": "Both require type …#registration-v1 and ignore `active`; each reads the other's file as the "
            "control contract writes it.",
     "evidence": ["found svc-erc20-timed in the seller's registration file", "buyer counters the bid at its budget"]},
    {"topic": "DataParts per A2A Message",
     "seller": ["datapart-recognition"], "buyer": ["datapart-form"], "differ": "yes",
     "how": "The seller processes every Ravenport DataPart in a Message, the buyer only the first. Both send one "
            "per Message, so it was not exercised.",
     "evidence": []},
    {"topic": "accepts of an unknown offer and declines of an unknown target",
     "seller": ["decline-signer-without-offer"], "buyer": ["decline-unknown-accept", "decline-type-of-unknown-target"],
     "differ": "resolved",
     "how": "f7a2acf: no decline for an accept whose replyTo is not an offer of the receiver's, and a decline is "
            "signed over replyType, so a decline obtained for an accept does not decline an offer with that id.",
     "before": "The seller declined such accepts with its own signer, the buyer stayed silent (probe P4). The "
               "seller's choice was a signing oracle (probe P5): a garbage accept reusing an in-flight offer's id "
               "got a signed decline that declined the real offer at its sender.",
     "evidence": ["P4 an accept naming", "P5a", "P5b", "replyType 1 (an accept) leaves the counter valid"]},
    {"topic": "an accept that gets no response",
     "seller": ["accept-without-response"], "buyer": ["accept-without-response"], "differ": "no",
     "how": "Both resend the identical bytes (seller up to three times, buyer once), then report no deal. Not "
            "exercised.",
     "evidence": []},
    {"topic": "messages to or from a party without an endpoint",
     "seller": ["offer-on-demand-by-request"], "buyer": ["offerer-without-endpoint", "counter-expiry"],
     "differ": "no",
     "how": "Replies to an agentless party travel only in responses; the buyer answers bids at once in the "
            "response and gives its counters 600 s, the seller stores a counter that arrives as a request.",
     "evidence": ["buyer accepts the agentless bid in its answer", "buyer accepts an agentless bid"]},
    {"topic": "the state of an offer the receiver declined",
     "seller": ["declined-from-receiver-view"], "buyer": ["declined-state-of-received-offer"], "differ": "no",
     "how": "Both record it as declined.",
     "evidence": ["seller declines a low offer with a signed decline", "buyer's signed decline of the counter"]},
    {"topic": "choices only the buyer makes",
     "seller": [], "buyer": ["context-id", "order-status-not-stored"], "differ": "one-sided",
     "how": "A contextId per offer, not checked on receipt; order status computed from the chain when read.",
     "evidence": []},
    {"topic": "the digest control op on a 0-window offer",
     "seller": ["digest-of-zero-window-offer"], "buyer": [], "differ": "one-sided",
     "how": "A harness operation, not protocol: the seller computes the digest even for 0 windows.",
     "evidence": []},
]


def main() -> None:
    results = pathlib.Path(sys.argv[1]).resolve()
    lists = {p: {a["id"]: a for a in json.loads((PILOT / p / "ambiguities.json").read_text())}
             for p in ("seller", "buyer")}
    checks = json.loads((results / "scenarios.json").read_text()) if (results / "scenarios.json").exists() else []
    named = {p: {i for t in TOPICS for i in t[p]} for p in lists}
    missing = {p: sorted(set(lists[p]) - named[p]) for p in lists}
    unknown = {p: sorted(named[p] - set(lists[p])) for p in lists}
    if any(missing.values()) or any(unknown.values()):
        sys.exit(f"topics do not cover the lists exactly: missing {missing}, unknown {unknown}")
    out = []
    for t in TOPICS:
        seen = [{"scenario": c["scenario"][:3], "check": c["check"], "pass": c["pass"]}
                for c in checks if any(e in c["check"] for e in t["evidence"])]
        out.append({**{k: t[k] for k in ("topic", "differ", "how") if k in t}, **({"before": t["before"]} if "before" in t else {}),
                    "seller": [{k: lists["seller"][i].get(k) for k in ("id", "choice", "resolvedBy")}
                               for i in t["seller"]],
                    "buyer": [{k: lists["buyer"][i].get(k) for k in ("id", "choice", "resolvedBy")}
                              for i in t["buyer"]],
                    "brokeChecks": [s for s in seen if not s["pass"]], "passedChecks": len([s for s in seen if s["pass"]])})
    summary = {d: len([t for t in TOPICS if t["differ"] == d]) for d in ("yes", "no", "one-sided", "resolved")}
    summary["differAndBroke"] = [t["topic"] for t in out if t["differ"] == "yes" and t["brokeChecks"]]
    summary["failedEvidence"] = [t["topic"] for t in out if t["brokeChecks"]]
    summary["ids"] = {p: len(lists[p]) for p in lists}
    (results / "ambiguity-crosscheck.json").write_text(json.dumps({"summary": summary, "topics": out}, indent=1,
                                                                  ensure_ascii=False) + "\n")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
