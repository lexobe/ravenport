"""The fact-graph output contract shared by the reference indexer, the SQL mirror and the harness.

Every value is a string or null: addresses and bytes32 as lowercase 0x-hex, integers in decimal.
A table is written as JSON lines, one array of values per row in column order, rows sorted, so two
implementations agree exactly when their files are byte-identical.
"""

import hashlib
import json
from pathlib import Path

TABLES = {
    "agents": ["agent_registry", "agent_id"],
    "wallets": ["address"],
    "listings": ["agent_registry", "agent_id", "listing_uri_hex", "listing_hash"],
    "edges": ["chain_id", "nesp", "order_id", "proxy", "client", "contractor", "listing_kind", "listing_uri_hex",
              "listing_hash", "tx_hash", "block_number", "log_index", "implementation"],
    "bindings": ["chain_id", "nesp", "order_id", "role", "agent_registry", "agent_id", "agent_owner", "wallet", "proxy",
                 "tx_hash", "block_number", "log_index", "implementation"],
    "lifecycle": ["chain_id", "nesp", "order_id", "block_number", "log_index", "tx_hash", "block_time", "event", "args"],
    "tags": ["proxy", "tx_hash", "block_number", "log_index", "event", "implementation", "nesp", "order_id", "role",
             "status", "reasons"],
    "malformed": ["emitter", "tx_hash", "block_number", "log_index", "event"],
    "listing_checks": ["agent_registry", "agent_id", "listing_uri_hex", "listing_hash", "result"],
}

# SPEC §7.2: the NESP events that are lifecycle facts, by name. Only the four that SPEC §9 makes public
# (OrderCreated, EscrowDeposited, ForfeitPolicySet, Accepted) have their layout in this repository; the
# others are decoded from the locally built ABI artifact at run time.
LIFECYCLE_EVENTS = ("OrderCreated", "EscrowDeposited", "Accepted", "ReadyMarked", "DueExtended", "ReviewExtended",
                    "DisputeRaised", "Settled", "AmountSettled", "Forfeited", "ForfeitPolicySet", "Cancelled",
                    "BalanceCredited")

# SPEC §10 item 15 is open: two qualifying OrderRegistered for one (nesp, orderId), or two qualifying
# AgentBound for one (nesp, orderId, role). Both readings are implemented; neither is the default.
DUPLICATE_RULES = ("reject_all", "keep_first")

# Why an OrderRegistered or AgentBound from an official proxy does not count (SPEC §7.3).
REASONS = ("after_accepted", "before_order_created", "before_registration", "client_mismatch", "duplicate", "no_edge",
           "no_order_created", "not_in_registration_tx", "other_proxy", "unlisted_nesp", "wallet_mismatch")


def canonical_lines(table, rows):
    cols = TABLES[table]
    lines = []
    for row in rows:
        values = [row[c] for c in cols]
        assert all(v is None or isinstance(v, str) for v in values), (table, row)
        lines.append(json.dumps(values, separators=(",", ":")))
    return sorted(lines)


def write_canonical(tables, outdir):
    """Writes each table to <outdir>/<table>.jsonl and returns {table: sha256 of the file}."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    digests = {}
    for table in TABLES:
        body = "".join(line + "\n" for line in canonical_lines(table, tables[table])).encode()
        (outdir / f"{table}.jsonl").write_bytes(body)
        digests[table] = hashlib.sha256(body).hexdigest()
    return digests
