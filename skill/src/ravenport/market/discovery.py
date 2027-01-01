"""Read-only chain adapter and replay of portable public snapshots."""

from pathlib import Path

from eth_abi import decode
from eth_abi.exceptions import DecodingError
from .notes import versions
from .listings import (
    Missing,
    address,
    calldata,
    checked_bytes,
    digest,
    hexdata,
    inspect,
    parse,
    registration,
    require,
    uint,
)

PUBLISHED = digest(b"Published(address,uint256,bytes32)")
PUBLICATION_NOTE = digest(b"PublicationNote(address,uint256,bytes32,string,bytes32)")
UPGRADED = digest(b"Upgraded(address)")
URI_EVENTS = [
    digest(b"Registered(uint256,string,address)"),
    digest(b"URIUpdated(uint256,string,address)"),
]
IMPL_SLOT = "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc"


def archive(paths):
    """Only explicitly supplied public files. Never follow URLs in untrusted data."""
    files = {}
    for path in map(Path, paths):
        for file in path.glob("*.json") if path.is_dir() else [path]:
            if file.is_file() and not file.is_symlink():
                raw = file.read_bytes()
                files[digest(raw)] = raw

    def fetch(h):
        if h not in files:
            raise Missing("No original content matches the hash")
        return files[h]

    return fetch


def _publication(event, enabled):
    # A portable snapshot is an input, never a source of verification verdicts.
    keys = (
        "address",
        "registry",
        "agentId",
        "block",
        "index",
        "blockHash",
        "transactionHash",
        "contentHash",
        "agentURI",
        "implementation",
    )
    result = {k: event[k] for k in keys if k in event}
    require(
        result.get("agentURI") is None or isinstance(result["agentURI"], str),
        "Invalid publication URI",
    )
    impl = result.get("implementation")
    if impl is not None:
        impl = address(impl)
    if impl not in enabled or "note" not in event:
        return result
    note = event["note"]
    require(
        isinstance(note, dict)
        and {"content", "contentBytes", "contentHash"} <= note.keys(),
        "The note is missing original fields",
    )
    encoded = hexdata(note["contentBytes"])
    try:
        content = bytes.fromhex(encoded[2:]).decode("utf-8")
    except UnicodeDecodeError:
        content = None
    require(
        content == note["content"], "The displayed note differs from its original bytes"
    )
    result["note"] = dict(
        content=content,
        contentBytes=encoded,
        contentHash=hexdata(note["contentHash"], 32),
    )
    return result


def catalog(snapshot, fetch, now, contract_reader=None):
    keys = (
        "source",
        "demo",
        "chainId",
        "proxy",
        "registry",
        "from",
        "to",
        "blockHash",
        "cutoff",
        "implementationSlotAtCutoff",
        "acceptedImplementations",
        "noteImplementations",
        "limitations",
    )
    scope = {k: snapshot["scope"][k] for k in keys if k in snapshot["scope"]}
    for key in ("source", "cutoff", "implementationSlotAtCutoff", "limitations"):
        require(
            key not in scope or isinstance(scope[key], str), "Invalid snapshot scope"
        )
    require("demo" not in scope or type(scope["demo"]) is bool, "Invalid demo flag")
    chain = uint(scope["chainId"])
    reg = address(scope["registry"])
    proxy = address(scope["proxy"])
    start, end = uint(scope["from"]), uint(scope["to"])
    hexdata(scope["blockHash"], 32)
    require(chain > 0 and start <= end, "Invalid chain or block range")
    implementations = scope.get("acceptedImplementations", [])
    require(
        isinstance(implementations, list),
        "Trusted implementations must be a list of addresses",
    )
    accepted = {address(a) for a in implementations}
    enabled = versions(chain, proxy, scope)
    require(
        enabled.issubset(accepted),
        "The note implementation is outside the trusted proxy allowlist",
    )
    publications = {}
    positions = {}
    blocks = {end: scope["blockHash"]}
    for event in snapshot["events"]:
        if (
            event.get("removed")
            or event.get("address") != proxy
            or event.get("registry") != reg
        ):
            continue
        if not start <= uint(event["block"]) <= end:
            continue
        pos = event["block"], uint(event["index"])
        hexdata(event["blockHash"], 32)
        hexdata(event["transactionHash"], 32)
        hexdata(event["contentHash"], 32)
        if accepted:
            require(
                event.get("implementation") in accepted,
                "The publication came from an untrusted proxy implementation",
            )
        event = _publication(event, enabled)
        require(
            pos not in positions or positions[pos] == event,
            "Conflicting events at the same log position. Rebuild the index",
        )
        require(
            blocks.setdefault(pos[0], event["blockHash"]) == event["blockHash"],
            "Conflicting block hashes. Rebuild the index",
        )
        positions[pos] = event
    for pos in sorted(positions):
        event = positions[pos]
        publications[uint(event["agentId"])] = event

    profiles = []
    for agent_id, event in publications.items():
        key = f"eip155:{chain}:{reg}", agent_id
        state = snapshot["states"].get(str(agent_id), {})
        profile = {
            "agentRegistry": key[0],
            "agentId": str(agent_id),
            "publication": event,
            "owner": state.get("owner"),
            "status": "unknown",
            "listings": [],
        }
        profiles.append(profile)

        def check_contract(signer, data):
            calls = state.setdefault("calls", {})
            if contract_reader is not None:
                calls[data] = contract_reader(signer, data)
            return calls.get(data)

        try:
            obj = registration(parse(checked_bytes(fetch, event["contentHash"])), key)
            rows = inspect(key, obj, state, fetch, check_contract, now)
            if "active" in obj:
                profile["active"] = obj["active"] is True
            profile.update(
                status="matched",
                listings=rows,
                name=obj["name"],
                publishedContacts={
                    "note": "Contact details at publication have not been verified for the current owner.",
                    "entries": [
                        {"name": e.get("name"), "endpoint": e.get("endpoint")}
                        for e in obj.get("services", [])
                        if e.get("name") != "Ravenport"
                    ],
                },
            )
        except Missing as exc:
            profile.update(reason=str(exc))
        except (ValueError, RecursionError) as exc:
            profile.update(status="invalid", reason=str(exc))
    notice = "Only the supplied snapshot and original content were checked. Verify on-chain provenance, coverage and finality separately. Escrow, history and capacity usage remain unverified."
    if enabled:
        notice += " Notes are statements by the parties. Neither their content nor the meaning of their hashes has been verified."
    return {"scope": scope, "queryTime": now, "profiles": profiles, "notice": notice}


def scan(
    rpc,
    source,
    chain,
    proxy,
    reg,
    start,
    cutoff,
    fetch,
    now,
    step=2000,
    implementations=(),
    note_implementations=(),
):
    """Replay against one explicitly chosen node, abort on missing coverage or reorg."""
    require(int(rpc("eth_chainId"), 16) == chain, "RPC chain ID mismatch")
    proxy, reg = address(proxy), address(reg)
    block = rpc("eth_getBlockByNumber", cutoff, False)
    end = int(block["number"], 16)
    require(uint(start) <= end and step > 0, "Invalid query range")
    tag = hex(end)
    implementation = rpc("eth_getStorageAt", proxy, IMPL_SLOT, tag)
    accepted = [address(a) for a in implementations]
    enabled = versions(
        chain, proxy, {"noteImplementations": list(note_implementations)}
    )
    require(
        enabled.issubset(accepted),
        "The note implementation is outside the trusted proxy allowlist",
    )
    scope = {
        "source": source,
        "chainId": chain,
        "proxy": proxy,
        "registry": reg,
        "from": start,
        "to": end,
        "blockHash": block["hash"],
        "cutoff": cutoff,
        "implementationSlotAtCutoff": implementation,
        "acceptedImplementations": accepted,
        "limitations": "Based on the logs returned by the node for the requested range. Verify the starting block, deployment, implementation history and finality separately.",
    }
    events = []
    states = {}
    if enabled:
        scope["noteImplementations"] = sorted(enabled)
    snap = {"scope": scope, "events": events, "states": states}

    def call(to, data, at=tag):
        return rpc("eth_call", {"to": to, "data": data}, at)

    def read(to, data, at=tag):
        try:
            return call(to, data, at)
        except (OSError, ValueError, KeyError):
            return None

    def lookup_implementation(height, index, block_hash):
        # The end-of-block slot alone cannot identify an implementation before a same-block upgrade.
        before = None
        if height:
            word = hexdata(
                rpc("eth_getStorageAt", proxy, IMPL_SLOT, hex(height - 1)), 32
            )
            if int(word, 16):
                before = address("0x" + word[-40:])
        upgrades = rpc(
            "eth_getLogs",
            {
                "address": proxy,
                "fromBlock": hex(height),
                "toBlock": hex(height),
                "topics": [UPGRADED],
            },
        )
        for log in sorted(upgrades, key=lambda item: int(item["logIndex"], 16)):
            if log.get("removed") or int(log["logIndex"], 16) >= index:
                continue
            require(
                address(log["address"]) == proxy
                and log["blockHash"] == block_hash
                and len(log["topics"]) == 2
                and log["topics"][0] == UPGRADED
                and log["data"] == "0x",
                "Proxy upgrade event mismatch",
            )
            before = address("0x" + hexdata(log["topics"][1], 32)[-40:])
        return before

    def lookup_uri(agent_id, height, index, block_hash):
        # Start with the previous block, then replay earlier registry logs in this block.
        result = None
        if height:
            raw = read(
                reg,
                calldata("tokenURI(uint256)", ["uint256"], [agent_id]),
                hex(height - 1),
            )
            if raw and raw != "0x":
                try:
                    result = decode(["string"], bytes.fromhex(raw[2:]))[0]
                except (ValueError, DecodingError):
                    pass
        try:
            logs = rpc(
                "eth_getLogs",
                {
                    "address": reg,
                    "fromBlock": hex(height),
                    "toBlock": hex(height),
                    "topics": [URI_EVENTS, f"0x{agent_id:064x}"],
                },
            )
            for log in sorted(logs, key=lambda x: int(x["logIndex"], 16)):
                if not log.get("removed") and int(log["logIndex"], 16) < index:
                    require(
                        address(log["address"]) == reg
                        and log["blockHash"] == block_hash
                        and log["topics"][0] in URI_EVENTS
                        and log["topics"][1] == f"0x{agent_id:064x}",
                        "Registry URI update source mismatch",
                    )
                    result = decode(["string"], bytes.fromhex(log["data"][2:]))[0]
        except (OSError, ValueError, KeyError, DecodingError):
            return None
        return result or None

    for low in range(start, end + 1, step):
        high = min(low + step - 1, end)
        logs = rpc(
            "eth_getLogs",
            {
                "address": proxy,
                "fromBlock": hex(low),
                "toBlock": hex(high),
                "topics": [PUBLISHED, "0x" + "00" * 12 + reg[2:]],
            },
        )
        for log in logs:
            if log.get("removed"):
                continue
            topics = log["topics"]
            require(
                address(log["address"]) == proxy
                and len(topics) == 4
                and topics[:2] == [PUBLISHED, "0x" + "00" * 12 + reg[2:]]
                and log["data"] == "0x",
                "Invalid Published event source or format",
            )
            height, index = int(log["blockNumber"], 16), int(log["logIndex"], 16)
            tx = log["transactionHash"]
            receipt = rpc("eth_getTransactionReceipt", tx)
            canonical = rpc("eth_getBlockByNumber", hex(height), False)
            require(
                low <= height <= high
                and canonical["hash"] == log["blockHash"] == receipt["blockHash"]
                and receipt["transactionHash"] == tx
                and int(receipt["status"], 16) == 1
                and any(
                    all(
                        e[k] == log[k]
                        for k in ("address", "topics", "data", "logIndex")
                    )
                    for e in receipt["logs"]
                ),
                "Receipt or block mismatch. Repeat the read",
            )
            agent_id = int(hexdata(topics[2], 32), 16)
            impl = (
                lookup_implementation(height, index, log["blockHash"])
                if accepted
                else None
            )
            require(
                not accepted or impl in accepted,
                "The publication came from an untrusted proxy implementation",
            )
            events.append(
                {
                    "address": proxy,
                    "registry": reg,
                    "agentId": agent_id,
                    "implementation": impl,
                    "block": height,
                    "index": index,
                    "blockHash": log["blockHash"],
                    "transactionHash": tx,
                    "contentHash": topics[3],
                    "agentURI": lookup_uri(agent_id, height, index, log["blockHash"]),
                }
            )
            if impl in enabled:
                from ravenport.indexer.logs import decode_log

                for candidate in receipt["logs"]:
                    if (
                        address(candidate["address"]) == proxy
                        and int(candidate["logIndex"], 16) == index + 1
                        and candidate["topics"] == [PUBLICATION_NOTE, *topics[1:]]
                    ):
                        require(
                            not candidate.get("removed")
                            and candidate["transactionHash"] == tx
                            and candidate["blockHash"] == log["blockHash"]
                            and int(candidate["blockNumber"], 16) == height,
                            "Note log position mismatch",
                        )
                        note = decode_log(candidate, {"proxy": {proxy}}, chain)["args"]
                        events[-1]["note"] = {
                            k: note[k]
                            for k in ("content", "contentHash", "contentBytes")
                        }
            if str(agent_id) in states:
                continue
            state = states[str(agent_id)] = {}
            raw = read(reg, calldata("ownerOf(uint256)", ["uint256"], [agent_id]))
            if raw and len(raw) == 66 and raw.startswith("0x" + "00" * 12):
                owner = state["owner"] = "0x" + raw[-40:]
                try:
                    state["code"] = rpc("eth_getCode", owner, tag)
                except (OSError, ValueError, KeyError):
                    pass
    catalog(
        snap, fetch, now, read
    )  # save the precise ERC-1271 call results for offline replay
    require(
        rpc("eth_getBlockByNumber", tag, False)["hash"] == block["hash"],
        "The cutoff block changed. Repeat the read",
    )
    return snap
