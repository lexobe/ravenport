-- The Ravenport fact graph (SPEC §7.1–§7.3) in DuckDB SQL.
-- Inputs: `logs` (load.sql), reader configuration `params(chain_id)` and `cfg_proxies(proxy)`,
-- and the view `nesp_args`, which run.py generates from NESP's ABI at runtime (one row per decoded
-- argument of every NESP event that carries an orderId).

-- Every OrderPlaced from a configured proxy, decoded strictly: a log that is not a canonical ABI
-- encoding (dirty high bits in an address or uint8 word, a string pointer into the head, nonzero
-- string padding, data cut short) is dropped, as eth_abi drops it. Solidity never emits such a log;
-- a malicious implementation can.
CREATE OR REPLACE TABLE placed AS
WITH raw AS (
    SELECT l.contract_address AS proxy, l.tx_hash, l.block_number, l."index" AS log_index, l.block_time,
           u256(tword(l.topic1)) AS order_id,
           u256(tword(l.topic2)) AS client_agent_id,
           u256(tword(l.topic3)) AS contractor_agent_id,
           addr(word(l.data, 0)) AS nesp,
           addr(word(l.data, 1)) AS client,
           addr(word(l.data, 2)) AS contractor,
           addr(word(l.data, 3)) AS client_registry,
           addr(word(l.data, 4)) AS contractor_registry,
           addr(word(l.data, 5)) AS client_owner,
           addr(word(l.data, 6)) AS contractor_owner,
           u256(word(l.data, 7)) AS listing_kind,
           dyn_hex(l.data, 8, 10) AS listing_uri_hex,
           '0x' || word(l.data, 9) AS listing_hash
    FROM logs l
    JOIN cfg_proxies p ON l.contract_address = p.proxy
    -- OrderPlaced(uint256,uint256,uint256,address,address,address,address,address,address,address,uint8,string,bytes32)
    WHERE l.topic0 = '0xb0ff7ff0b8b8ee59efc92c3fb6b61c515d739a69666a02cb3e6f0ca221008887'
      AND l.topic3 IS NOT NULL
      AND length(l.data) >= 2 + 64 * 10
      AND list_bool_and([fits(word(l.data, i), 160) FOR i IN range(7)])
      AND fits(word(l.data, 7), 8)
)
SELECT * FROM raw WHERE listing_uri_hex IS NOT NULL;

-- ERC-1967 Upgraded(address) from each configured proxy, the constructor's included.
CREATE OR REPLACE TABLE upgrades AS
SELECT l.contract_address AS proxy, l.block_number, l."index" AS log_index, addr(tword(l.topic1)) AS implementation
FROM logs l
JOIN cfg_proxies p ON l.contract_address = p.proxy
WHERE l.topic0 = '0xbc7cd75a20ee27fd9adebab32041f755214dbc6bffa90cc0225b39da2e5c2d3b'
  AND fits(tword(l.topic1), 160);

-- §7.3: the implementation in force when each OrderPlaced was emitted: the latest Upgraded from the
-- same proxy before it. (Trino spells the window call `last_value(implementation) IGNORE NULLS OVER`.)
CREATE OR REPLACE TABLE tagged AS
WITH timeline AS (
    SELECT proxy, block_number, log_index, implementation, NULL AS tx_hash FROM upgrades
    UNION ALL
    SELECT proxy, block_number, log_index, NULL, tx_hash FROM placed
)
SELECT tx_hash, log_index,
       last_value(implementation IGNORE NULLS) OVER (
           PARTITION BY proxy ORDER BY block_number, log_index ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
       ) AS implementation
FROM timeline;

-- §7.3 edge rule: OrderCreatedFor in the same transaction, from the contract that `nesp` names, with
-- the same orderId and the proxy as creator.
CREATE OR REPLACE TABLE out_order_placed AS
SELECT
    o.*,
    t.implementation,
    EXISTS (
        SELECT 1 FROM nesp_args c
        WHERE c.event = 'OrderCreatedFor' AND c.arg = 'creator'
          AND c.tx_hash = o.tx_hash
          AND c.contract_address = o.nesp
          AND c.order_id = o.order_id
          AND c.value = o.proxy
    ) AS is_edge
FROM placed o
JOIN tagged t ON t.tx_hash = o.tx_hash AND t.log_index = o.log_index;

CREATE OR REPLACE TABLE out_edges AS
SELECT (SELECT chain_id FROM params) AS chain_id, nesp, order_id, proxy, implementation, tx_hash, block_number,
       log_index, epoch(block_time)::BIGINT AS block_time, client, contractor, listing_kind, listing_uri_hex,
       utf8(listing_uri_hex) AS listing_uri, listing_hash
FROM out_order_placed
WHERE is_edge;

-- §7.1: per order, which wallet represents which agent, and the owner that signed (a zero registry
-- means the slot is empty, whatever agentId and owner the event carries).
CREATE OR REPLACE TABLE out_bindings AS
SELECT e.chain_id, e.nesp, e.order_id, e.block_number, e.log_index, 'client' AS role,
       agent_registry(e.chain_id, o.client_registry) AS agent_registry, o.client_agent_id AS agent_id,
       o.client AS wallet, o.client_owner AS owner
FROM out_edges e JOIN out_order_placed o USING (tx_hash, log_index)
WHERE o.client_registry <> '0x0000000000000000000000000000000000000000'
UNION ALL
SELECT e.chain_id, e.nesp, e.order_id, e.block_number, e.log_index, 'contractor',
       agent_registry(e.chain_id, o.contractor_registry), o.contractor_agent_id, o.contractor, o.contractor_owner
FROM out_edges e JOIN out_order_placed o USING (tx_hash, log_index)
WHERE o.contractor_registry <> '0x0000000000000000000000000000000000000000';

CREATE OR REPLACE TABLE out_agent_nodes AS
SELECT DISTINCT agent_registry, agent_id FROM out_bindings;

CREATE OR REPLACE TABLE out_wallet_nodes AS
SELECT client AS address FROM out_edges UNION SELECT contractor FROM out_edges;

-- A listing belongs to the contractor's agent for a service (kind 0) and the client's for a demand (kind 1).
CREATE OR REPLACE TABLE out_listing_nodes AS
SELECT DISTINCT b.agent_registry, b.agent_id, e.listing_uri_hex, e.listing_uri, e.listing_hash
FROM out_edges e
JOIN out_bindings b USING (block_number, log_index)
WHERE (e.listing_kind = '0' AND b.role = 'contractor') OR (e.listing_kind = '1' AND b.role = 'client');

-- The same agent signed by different owners in consecutive orders: its NFT changed hands in between.
CREATE OR REPLACE TABLE out_owner_changes AS
WITH seq AS (
    SELECT agent_registry, agent_id, nesp, order_id, owner,
           lag(nesp) OVER w AS prev_nesp, lag(order_id) OVER w AS prev_order_id, lag(owner) OVER w AS prev_owner
    FROM out_bindings
    WINDOW w AS (PARTITION BY agent_registry, agent_id ORDER BY block_number, log_index)
)
SELECT agent_registry, agent_id, prev_nesp, prev_order_id, prev_owner, nesp, order_id, owner
FROM seq
WHERE prev_owner IS NOT NULL AND prev_owner <> owner;

-- §7.2: every NESP event for an edge's (nesp, orderId), joined on the emitting contract.
CREATE OR REPLACE TABLE out_lifecycle AS
SELECT (SELECT chain_id FROM params) AS chain_id, a.contract_address AS nesp, a.order_id, a.block_number,
       a.log_index, a.tx_hash, epoch(a.block_time)::BIGINT AS block_time, a.event, a.arg, a.value
FROM nesp_args a
WHERE EXISTS (SELECT 1 FROM out_edges e WHERE e.nesp = a.contract_address AND e.order_id = a.order_id);

-- AuthRevoked(address indexed identityRegistry, uint256 indexed agentId, bytes32 nonce)
CREATE OR REPLACE TABLE out_auth_revocations AS
SELECT l.contract_address AS proxy, l.tx_hash, l.block_number, l."index" AS log_index,
       agent_registry((SELECT chain_id FROM params), addr(tword(l.topic1))) AS agent_registry,
       u256(tword(l.topic2)) AS agent_id, '0x' || word(l.data, 0) AS nonce
FROM logs l
JOIN cfg_proxies p ON l.contract_address = p.proxy
WHERE l.topic0 = '0xb0d0a21114b36d3cb73035ee271f660a5834966b4575f6b40ef21e10e16ca79a'
  AND l.topic2 IS NOT NULL
  AND length(l.data) >= 2 + 64
  AND fits(tword(l.topic1), 160);
