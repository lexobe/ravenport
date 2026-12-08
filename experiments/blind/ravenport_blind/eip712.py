"""EIP-712 hashing for flat structs (no nested struct members), per eips.ethereum.org/EIPS/eip-712."""

from dataclasses import dataclass

from .abi import encode_static_atom, keccak256

DOMAIN_FIELD_ORDER = (("string", "name"), ("string", "version"), ("uint256", "chainId"), ("address", "verifyingContract"))


@dataclass(frozen=True)
class StructType:
    name: str
    fields: tuple[tuple[str, str], ...]

    def encode_type(self) -> str:
        return f"{self.name}(" + ",".join(f"{t} {n}" for t, n in self.fields) + ")"

    def type_hash(self) -> bytes:
        return keccak256(self.encode_type().encode())

    def hash_struct(self, values: dict) -> bytes:
        if set(values) != {n for _, n in self.fields}:
            raise ValueError(f"{self.name}: fields {sorted(values)} != {sorted(n for _, n in self.fields)}")
        enc = [self.type_hash()]
        for t, n in self.fields:
            v = values[n]
            if t == "string":
                enc.append(keccak256(v.encode("utf-8")))
            elif t == "bytes":
                enc.append(keccak256(v))
            else:
                enc.append(encode_static_atom(t, v))
        return keccak256(b"".join(enc))


def domain_type(domain: dict) -> StructType:
    return StructType("EIP712Domain", tuple(f for f in DOMAIN_FIELD_ORDER if f[1] in domain))


def domain_separator(domain: dict) -> bytes:
    return domain_type(domain).hash_struct(domain)


def digest(domain: dict, struct: StructType, values: dict) -> bytes:
    return keccak256(b"\x19\x01" + domain_separator(domain) + struct.hash_struct(values))
