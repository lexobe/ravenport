from eth_abi import decode
from ravenport.market.discovery import IMPL_SLOT
from . import A, digest, raw, require


def verify_runtime(node, m, tag, names=None):
    hashes = m["runtimeKeccak256"]
    for name in names or hashes:
        code = raw(node("eth_getCode", m[name], tag))
        require(code and digest(code) == hashes[name], "runtime mismatch " + name)
    slot = node("eth_getStorageAt", m["proxy"], IMPL_SLOT, tag)
    require(
        decode([A], raw(slot, 32))[0] == m["implementation"], "implementation changed"
    )
