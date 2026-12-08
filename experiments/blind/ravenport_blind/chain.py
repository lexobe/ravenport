"""In-memory stand-in for the on-chain reads the spec needs: ownerOf, code, ERC-1271, usedNonce, the official binding."""

from dataclasses import dataclass, field


def agent_key(registry: str, agent_id: int) -> str:
    return f"{registry.lower()}:{agent_id}"


@dataclass
class FakeChain:
    chain_id: int
    proxy: str
    nesp: str
    owners: dict[str, str] = field(default_factory=dict)
    # Address -> digests its isValidSignature approves (with any signature bytes). Presence means the address has code.
    contracts: dict[str, set[str]] = field(default_factory=dict)
    used_nonces: set[str] = field(default_factory=set)

    def owner_of(self, chain_id: int, registry: str, agent_id: int) -> str | None:
        return self.owners.get(agent_key(registry, agent_id)) if chain_id == self.chain_id else None

    def has_code(self, chain_id: int, address: str) -> bool:
        return chain_id == self.chain_id and address.lower() in self.contracts

    def erc1271(self, chain_id: int, address: str, digest: bytes, signature: bytes) -> bool:
        return "0x" + digest.hex() in self.contracts.get(address.lower(), set())

    def is_used(self, chain_id: int, registry: str, agent_id: int, nonce: str) -> bool:
        return f"{agent_key(registry, agent_id)}:{nonce.lower()}" in self.used_nonces

    def to_json(self) -> dict:
        return {
            "chainId": self.chain_id,
            "ravenportProxy": self.proxy,
            "nesp": self.nesp,
            "owners": dict(sorted(self.owners.items())),
            "contracts": {a: sorted(d) for a, d in sorted(self.contracts.items())},
            "usedNonces": sorted(self.used_nonces),
        }

    @classmethod
    def from_json(cls, j: dict) -> "FakeChain":
        return cls(j["chainId"], j["ravenportProxy"], j["nesp"], dict(j["owners"]),
                   {a: set(d) for a, d in j["contracts"].items()}, set(j["usedNonces"]))
