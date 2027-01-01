"""Public receipt projection for bounded v36 replay."""

from ravenport.market.listings import address, hexdata, require
from .logs import number


def _hash(value):
    return hexdata(value, 32)


def _rows(value):
    require(isinstance(value, list), "missing RPC array")
    return value


def _log(raw):
    require(
        isinstance(raw, dict) and raw.get("removed", False) is False,
        "removed or missing log",
    )
    return dict(
        address=address(raw["address"]),
        logIndex=number(raw["logIndex"]),
        blockNumber=number(raw["blockNumber"]),
        blockHash=_hash(raw["blockHash"]),
        transactionIndex=number(raw["transactionIndex"]),
        transactionHash=_hash(raw["transactionHash"]),
        topics=[_hash(t) for t in _rows(raw["topics"])],
        data=hexdata(raw["data"]),
    )


def _block(rpc, height):
    block = rpc("eth_getBlockByNumber", hex(height), False)
    require(
        isinstance(block, dict) and number(block["number"]) == height,
        f"missing block {height}",
    )
    return block


def _receipts(rpc, block, emitters):
    height, block_hash = number(block["number"]), _hash(block["hash"])
    next_index = 0
    for tx_index, tx in enumerate(_rows(block["transactions"])):
        tx = _hash(tx)
        receipt = rpc("eth_getTransactionReceipt", tx)
        require(
            isinstance(receipt, dict)
            and _hash(receipt["transactionHash"]) == tx
            and number(receipt["transactionIndex"]) == tx_index
            and _hash(receipt["blockHash"]) == block_hash
            and number(receipt["blockNumber"]) == height,
            f"missing or inconsistent receipt {tx}",
        )
        rows, status = _rows(receipt["logs"]), number(receipt["status"])
        require(
            status == 1 or (status == 0 and not rows),
            f"unsuccessful receipt with logs {tx}",
        )
        for raw in rows:
            row = _log(raw)
            require(
                row["transactionHash"] == tx
                and row["transactionIndex"] == tx_index
                and row["blockHash"] == block_hash
                and row["blockNumber"] == height
                and row["logIndex"] == next_index,
                f"inconsistent receipt logs {tx}",
            )
            next_index += 1
            if row["address"] in emitters:
                yield row
