-- ABI word decoding in DuckDB SQL. Every value leaves as canonical text:
-- addresses and bytes32 as lowercase 0x-hex, integers as decimal.
-- Dune (Trino) equivalents are listed in README.md.

-- 32-byte word i (0-based) of a 0x-hex data string, as 64 hex characters.
CREATE OR REPLACE MACRO word(data, i) AS substr(data, 3 + 64 * i, 64);

-- A topic without its 0x prefix.
CREATE OR REPLACE MACRO tword(topic) AS substr(topic, 3);

CREATE OR REPLACE MACRO addr(w) AS '0x' || substr(w, 25, 40);

-- DuckDB has no 256-bit integer. Values below 2^128 go through UHUGEINT; larger ones are summed
-- from powers of two in BIGNUM, whose addition is exact.
CREATE OR REPLACE TABLE pow2 AS
WITH RECURSIVE p(k, v) AS (SELECT 0, 1::BIGNUM UNION ALL SELECT k + 1, v + v FROM p WHERE k < 255)
SELECT * FROM p;

CREATE OR REPLACE MACRO u256(w) AS
    CASE
        WHEN substr(w, 1, 32) = repeat('0', 32) THEN ('0x' || substr(w, 33, 32))::UHUGEINT::VARCHAR
        ELSE (
            SELECT sum(v)::VARCHAR FROM pow2
            WHERE ((('0x' || substr(w, 64 - k // 4, 1))::INTEGER >> (k % 4)) & 1) = 1
        )
    END;

-- A byte offset or length read from a word; NULL when it cannot be one (above 2^32).
CREATE OR REPLACE MACRO u32(w) AS
    CASE WHEN substr(w, 1, 56) = repeat('0', 56) THEN ('0x' || substr(w, 57, 8))::UBIGINT::BIGINT END;

-- Strict ABI decoding: a word holding a type narrower than 256 bits MUST have zero high bits.
-- eth_abi rejects the whole log otherwise; the mirror does the same.
CREATE OR REPLACE MACRO fits(w, bits) AS substr(w, 1, (256 - bits) // 4) = repeat('0', (256 - bits) // 4);

-- Bytes of an ABI `string`/`bytes` whose offset sits in head word i, as hex without 0x.
-- NULL unless the offset lies at or after the head (head_words long), and the length, the bytes and
-- their zero padding to a 32-byte boundary all lie inside the data.
CREATE OR REPLACE MACRO dyn_hex(data, i, head_words) AS (
    WITH h AS (SELECT u32(word(data, i)) AS off, (length(data) - 2) // 2 AS size),
         l AS (SELECT off, size, u32(substr(data, 3 + 2 * off, 64)) AS len
               FROM h WHERE off >= 32 * head_words AND off + 32 <= size),
         p AS (SELECT off, size, len, (32 - len % 32) % 32 AS pad FROM l)
    SELECT substr(data, 3 + 2 * (off + 32), 2 * len) FROM p
    WHERE off + 32 + len + pad <= size
      AND substr(data, 3 + 2 * (off + 32 + len), 2 * pad) = repeat('0', 2 * pad)
);

-- UTF-8 text of hex bytes; NULL when the bytes are not valid UTF-8.
CREATE OR REPLACE MACRO utf8(hex) AS try(decode(unhex(hex)));

-- `{namespace}:{chainId}:{identityRegistry}` in the canonical form of SPEC §2.1.
CREATE OR REPLACE MACRO agent_registry(chain_id, registry) AS 'eip155:' || chain_id::VARCHAR || ':' || registry;
