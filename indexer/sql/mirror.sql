-- The SPEC §7 fact graph of two-step Ravenport in DuckDB SQL.
-- Inputs: `logs` (load.sql); the reader's SPEC §8 list as `params(chain_id, duplicate_rule)`,
-- `cfg_proxies(proxy, deployment_tx)`, `cfg_proxy_nesps(proxy, nesp)` and `cfg_proxy_timelocks(proxy, timelock)`;
-- and the view `nesp_lifecycle`, which mirror.py generates at run time from NESP's ABI artifact (one row per SPEC §7.2
-- event, strictly decoded, with its arguments as canonical JSON).
-- Layouts written here are public: Ravenport's events, ERC-1967 Upgraded, OpenZeppelin TimelockController's
-- CallExecuted, NESP's OrderCreated and Accepted.

CREATE OR REPLACE TABLE rp_logs AS
SELECT l.*,
       CASE l.topic0
           -- OrderRegistered(uint256,address,address,uint8,string,bytes32)
           WHEN '0x3ac1df4dd8ff70ba13def2e7cc17b770ce99fa0152f46df3d53550969aa63d55' THEN 'OrderRegistered'
           -- AgentBound(uint256,address,uint256,address,uint8,address,address)
           WHEN '0x06880aaff17f0860b4ec3ddc243a2585825c561f50986830a84cb231ee0be541' THEN 'AgentBound'
           -- Upgraded(address)
           WHEN '0xbc7cd75a20ee27fd9adebab32041f755214dbc6bffa90cc0225b39da2e5c2d3b' THEN 'Upgraded'
       END AS event
FROM logs l
JOIN cfg_proxies p ON l.contract_address = p.proxy;

-- SPEC §7.4: a log that is not a strict ABI encoding of its event, or carries a listingKind or role other
-- than 0 or 1, or a zero identityRegistry, is treated as absent. topic3 present means exactly four topics.
CREATE OR REPLACE TABLE registered AS
SELECT contract_address AS proxy, tx_hash, block_number, "index" AS log_index,
       u256(tword(topic1)) AS order_id, addr(tword(topic2)) AS nesp, addr(tword(topic3)) AS client,
       u256(word(data, 0)) AS listing_kind, dyn_hex(data, 1, 3) AS listing_uri_hex, '0x' || word(data, 2) AS listing_hash
FROM rp_logs
WHERE event = 'OrderRegistered'
  AND topic3 IS NOT NULL
  AND has_words(data, 3)
  AND fits(tword(topic2), 160) AND fits(tword(topic3), 160) AND fits(word(data, 0), 8)
  AND u256(word(data, 0)) IN ('0', '1')
  AND dyn_hex(data, 1, 3) IS NOT NULL;

CREATE OR REPLACE TABLE bound AS
SELECT contract_address AS proxy, tx_hash, block_number, "index" AS log_index,
       u256(tword(topic1)) AS order_id, addr(tword(topic2)) AS identity_registry, u256(tword(topic3)) AS agent_id,
       addr(word(data, 0)) AS nesp, u256(word(data, 1)) AS role, addr(word(data, 2)) AS agent_owner,
       addr(word(data, 3)) AS wallet
FROM rp_logs
WHERE event = 'AgentBound'
  AND topic3 IS NOT NULL
  AND has_words(data, 4)
  AND fits(tword(topic2), 160) AND fits(word(data, 0), 160) AND fits(word(data, 1), 8)
  AND fits(word(data, 2), 160) AND fits(word(data, 3), 160)
  AND u256(word(data, 1)) IN ('0', '1')
  AND addr(tword(topic2)) <> '0x' || repeat('0', 40);

CREATE OR REPLACE TABLE upgrades AS
SELECT contract_address AS proxy, tx_hash, block_number, "index" AS log_index, addr(tword(topic1)) AS implementation
FROM rp_logs
WHERE event = 'Upgraded' AND topic1 IS NOT NULL AND topic2 IS NULL AND fits(tword(topic1), 160);

-- CallExecuted(bytes32 indexed id, uint256 indexed index, address target, uint256 value, bytes data), from
-- OpenZeppelin's TimelockController, decoded strictly (SPEC §7.4) from any emitter.
CREATE OR REPLACE TABLE timelock_calls AS
SELECT contract_address AS timelock, tx_hash, block_number, "index" AS log_index,
       addr(word(data, 0)) AS target, dyn_hex(data, 2, 3) AS calldata,
       lag("index") OVER (PARTITION BY tx_hash, contract_address ORDER BY block_number, "index") AS previous_log_index
FROM logs
WHERE topic0 = '0xc2617efa69bab66782fa219543714338489c4e9e178271560a91b82c3f612b58'
  AND topic2 IS NOT NULL AND topic3 IS NULL
  AND has_words(data, 3) AND fits(word(data, 0), 160)
  AND dyn_hex(data, 2, 3) IS NOT NULL;

CREATE OR REPLACE TABLE out_malformed AS
SELECT contract_address AS emitter, tx_hash, block_number::VARCHAR AS block_number, "index"::VARCHAR AS log_index, event
FROM rp_logs l
WHERE event IS NOT NULL
  AND NOT EXISTS (
      SELECT 1 FROM (SELECT block_number, log_index FROM registered UNION ALL SELECT block_number, log_index FROM bound
                     UNION ALL SELECT block_number, log_index FROM upgrades) d
      WHERE d.block_number = l.block_number AND d.log_index = l."index")
UNION ALL
SELECT contract_address, tx_hash, block_number::VARCHAR, "index"::VARCHAR, 'CallExecuted'
FROM logs l
WHERE topic0 = '0xc2617efa69bab66782fa219543714338489c4e9e178271560a91b82c3f612b58'
  AND contract_address IN (SELECT timelock FROM cfg_proxy_timelocks)
  AND NOT EXISTS (SELECT 1 FROM timelock_calls c WHERE c.block_number = l.block_number AND c.log_index = l."index");

-- A call to upgradeToAndCall(address,bytes) (selector 0x4f1ef286) from a timelock listed for its target proxy,
-- naming the implementation in the first argument word, which must be whole and clean.
CREATE OR REPLACE TABLE upgrade_calls AS
SELECT c.target AS proxy, c.tx_hash, c.block_number, c.log_index, c.previous_log_index,
       addr(substr(c.calldata, 11, 64)) AS implementation
FROM timelock_calls c
JOIN cfg_proxy_timelocks pt ON pt.proxy = c.target AND pt.timelock = c.timelock
WHERE substr(c.calldata, 1, 10) = '0x4f1ef286' AND length(c.calldata) >= 10 + 64
  AND fits(substr(c.calldata, 11, 64), 160);

-- SPEC §7.3: such a call takes effect at the first Upgraded naming the same implementation that the proxy
-- emitted among the call's own logs: in the same transaction, after the same timelock's previous CallExecuted
-- and before this one. Without one it changes nothing.
CREATE OR REPLACE TABLE timelock_upgrades AS
SELECT DISTINCT * FROM (
    SELECT c.proxy, u.block_number, u.log_index, c.implementation
    FROM upgrade_calls c
    JOIN upgrades u ON u.proxy = c.proxy AND u.tx_hash = c.tx_hash AND u.implementation = c.implementation
                   AND before(u.block_number, u.log_index, c.block_number, c.log_index)
                   AND (c.previous_log_index IS NULL OR u.log_index > c.previous_log_index)
    QUALIFY row_number() OVER (PARTITION BY c.block_number, c.log_index
                               ORDER BY u.block_number, u.log_index) = 1
);

-- SPEC §7.3: the implementation in force when an event was emitted is the latest implementation change for
-- the same proxy before it, by (block, logIndex). A change is the proxy's Upgraded in its deployment
-- transaction, or a timelock upgrade above; any other Upgraded changes nothing.
CREATE OR REPLACE TABLE tagged AS
WITH timeline AS (
    SELECT u.proxy, u.block_number, u.log_index, u.implementation, FALSE AS is_fact
    FROM upgrades u JOIN cfg_proxies p ON p.proxy = u.proxy AND p.deployment_tx = u.tx_hash
    UNION ALL SELECT proxy, block_number, log_index, implementation, FALSE FROM timelock_upgrades
    UNION ALL SELECT proxy, block_number, log_index, NULL, TRUE FROM registered
    UNION ALL SELECT proxy, block_number, log_index, NULL, TRUE FROM bound
)
SELECT block_number, log_index,
       last_value(implementation IGNORE NULLS) OVER (
           PARTITION BY proxy ORDER BY block_number, log_index ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
       ) AS implementation, is_fact
FROM timeline;

-- NESP's public events, from any emitter: the edge rule names the emitter through `nesp`.
-- OrderCreated(uint256 indexed orderId, address indexed client, address indexed contractor, address tokenAddr,
--              uint48 dueSec, uint48 revSec, uint48 disSec, address feeRecipient, uint16 feeBps)
CREATE OR REPLACE TABLE created AS
SELECT contract_address AS emitter, block_number, "index" AS log_index,
       u256(tword(topic1)) AS order_id, addr(tword(topic2)) AS client, addr(tword(topic3)) AS contractor
FROM logs
WHERE topic0 = '0xb75bee53d1393f9e6c809b8326b594d805bbe9fac960cdec16992b27ba7bc767'
  AND topic3 IS NOT NULL
  AND has_words(data, 6)
  AND fits(tword(topic2), 160) AND fits(tword(topic3), 160)
  AND fits(word(data, 0), 160) AND fits(word(data, 1), 48) AND fits(word(data, 2), 48) AND fits(word(data, 3), 48)
  AND fits(word(data, 4), 160) AND fits(word(data, 5), 16);

-- Accepted(uint256 indexed orderId, uint256 escrow)
CREATE OR REPLACE TABLE accepted AS
SELECT contract_address AS emitter, block_number, "index" AS log_index, u256(tword(topic1)) AS order_id
FROM logs
WHERE topic0 = '0xb76abbe4f718d3a5437da4640abcd02e3a2e2975873bd4b168d55f8df507780b'
  AND topic1 IS NOT NULL AND topic2 IS NULL
  AND has_words(data, 1);

-- §7.3 edge rule: an OrderRegistered from an official proxy whose `nesp` is listed for that proxy, after an
-- OrderCreated from that contract with the same orderId and client, and before its first Accepted.
-- The OrderCreated logs of each registration's (nesp, orderId), from the contract its `nesp` names.
CREATE OR REPLACE TABLE reg_orders AS
SELECT r.block_number, r.log_index, c.client = r.client AS same_client,
       before(c.block_number, c.log_index, r.block_number, r.log_index) AS earlier
FROM registered r
JOIN created c ON c.emitter = r.nesp AND c.order_id = r.order_id;

CREATE OR REPLACE TABLE reg_facts AS
SELECT r.*, t.implementation,
       EXISTS (SELECT 1 FROM cfg_proxy_nesps n WHERE n.proxy = r.proxy AND n.nesp = r.nesp) AS listed,
       EXISTS (SELECT 1 FROM reg_orders o WHERE o.block_number = r.block_number AND o.log_index = r.log_index) AS has_order,
       EXISTS (SELECT 1 FROM reg_orders o WHERE o.block_number = r.block_number AND o.log_index = r.log_index
                                            AND o.same_client) AS has_client,
       EXISTS (SELECT 1 FROM reg_orders o WHERE o.block_number = r.block_number AND o.log_index = r.log_index
                                            AND o.same_client AND o.earlier) AS created_before,
       EXISTS (SELECT 1 FROM accepted a WHERE a.emitter = r.nesp AND a.order_id = r.order_id
                                          AND before(a.block_number, a.log_index, r.block_number, r.log_index)) AS accepted_before
FROM registered r
JOIN tagged t ON t.is_fact AND t.block_number = r.block_number AND t.log_index = r.log_index;

CREATE OR REPLACE TABLE reg_checked AS
SELECT *, listed AND created_before AND NOT accepted_before AS qualifies FROM reg_facts;

-- SPEC §10 item 15 (open): several qualifying events for one key. `keep_first` keeps the earliest by
-- (block, logIndex); `reject_all` keeps none of them.
CREATE OR REPLACE MACRO survives(rn, n) AS
    CASE (SELECT duplicate_rule FROM params) WHEN 'keep_first' THEN rn = 1 WHEN 'reject_all' THEN n = 1 END;

CREATE OR REPLACE TABLE reg_final AS
WITH ranked AS (
    SELECT *,
           row_number() OVER (PARTITION BY nesp, order_id, qualifies ORDER BY block_number, log_index) AS rn,
           count(*) OVER (PARTITION BY nesp, order_id, qualifies) AS n
    FROM reg_checked
)
SELECT *, qualifies AND survives(rn, n) AS is_edge,
       concat_ws(',',
           CASE WHEN accepted_before THEN 'after_accepted' END,
           CASE WHEN has_client AND NOT created_before THEN 'before_order_created' END,
           CASE WHEN has_order AND NOT has_client THEN 'client_mismatch' END,
           CASE WHEN qualifies AND NOT survives(rn, n) THEN 'duplicate' END,
           CASE WHEN NOT has_order THEN 'no_order_created' END,
           CASE WHEN NOT listed THEN 'unlisted_nesp' END) AS reasons
FROM ranked;

CREATE OR REPLACE TABLE edges AS
WITH first_created AS (
    SELECT emitter, order_id, client, contractor,
           row_number() OVER (PARTITION BY emitter, order_id, client ORDER BY block_number, log_index) AS rn
    FROM created
)
SELECT r.*, c.contractor
FROM reg_final r
JOIN first_created c ON c.emitter = r.nesp AND c.order_id = r.order_id AND c.client = r.client AND c.rn = 1
WHERE r.is_edge;

-- §7.3 binding rule: each check against the edge's OrderRegistered and NESP's events for the order.
CREATE OR REPLACE TABLE bound_checked AS
SELECT b.*, t.implementation, e.order_id IS NULL AS no_edge,
       concat_ws(',',
           CASE WHEN EXISTS (SELECT 1 FROM accepted a WHERE a.emitter = b.nesp AND a.order_id = b.order_id
                                                        AND before(a.block_number, a.log_index, b.block_number, b.log_index))
                THEN 'after_accepted' END,
           CASE WHEN before(b.block_number, b.log_index, e.block_number, e.log_index) THEN 'before_registration' END,
           CASE WHEN b.role = '0' AND b.tx_hash <> e.tx_hash THEN 'not_in_registration_tx' END,
           CASE WHEN b.proxy <> e.proxy THEN 'other_proxy' END,
           CASE WHEN (b.role = '0' AND b.wallet <> e.client) OR (b.role = '1' AND b.wallet <> e.contractor)
                THEN 'wallet_mismatch' END) AS checks
FROM bound b
JOIN tagged t ON t.is_fact AND t.block_number = b.block_number AND t.log_index = b.log_index
LEFT JOIN edges e ON e.nesp = b.nesp AND e.order_id = b.order_id;

CREATE OR REPLACE TABLE bound_final AS
WITH ranked AS (
    SELECT *, NOT no_edge AND checks = '' AS qualifies
    FROM bound_checked
), counted AS (
    SELECT *,
           row_number() OVER (PARTITION BY nesp, order_id, role, qualifies ORDER BY block_number, log_index) AS rn,
           count(*) OVER (PARTITION BY nesp, order_id, role, qualifies) AS n
    FROM ranked
)
SELECT *, qualifies AND survives(rn, n) AS is_binding,
       CASE WHEN no_edge THEN 'no_edge'
            WHEN qualifies AND NOT survives(rn, n) THEN 'duplicate'
            ELSE checks END AS reasons
FROM counted;

-- Outputs, every column as text.
CREATE OR REPLACE TABLE out_edges AS
SELECT (SELECT chain_id FROM params)::VARCHAR AS chain_id, nesp, order_id, proxy, client, contractor, listing_kind,
       listing_uri_hex, listing_hash, tx_hash, block_number::VARCHAR AS block_number, log_index::VARCHAR AS log_index,
       implementation
FROM edges;

CREATE OR REPLACE TABLE out_bindings AS
SELECT (SELECT chain_id FROM params)::VARCHAR AS chain_id, nesp, order_id, role,
       'eip155:' || (SELECT chain_id FROM params)::VARCHAR || ':' || identity_registry AS agent_registry, agent_id,
       agent_owner, wallet, proxy, tx_hash, block_number::VARCHAR AS block_number, log_index::VARCHAR AS log_index,
       implementation
FROM bound_final
WHERE is_binding;

CREATE OR REPLACE TABLE out_agents AS
SELECT DISTINCT agent_registry, agent_id FROM out_bindings;

CREATE OR REPLACE TABLE out_wallets AS
SELECT client AS address FROM out_edges UNION SELECT contractor FROM out_edges;

-- §7.3: a listing belongs to the contractor's agent for a service (kind 0), the client's for a demand (kind 1).
CREATE OR REPLACE TABLE out_listings AS
SELECT DISTINCT b.agent_registry, b.agent_id, e.listing_uri_hex, e.listing_hash
FROM out_edges e
JOIN out_bindings b ON b.nesp = e.nesp AND b.order_id = e.order_id
WHERE (e.listing_kind = '0' AND b.role = '1') OR (e.listing_kind = '1' AND b.role = '0');

-- The listing check needs archived document bytes and is out of scope: every node is unchecked.
CREATE OR REPLACE TABLE out_listing_checks AS
SELECT agent_registry, agent_id, listing_uri_hex, listing_hash, 'unchecked' AS result FROM out_listings;

-- §7.2: NESP's events for each edge, joined on the emitting contract and the orderId.
CREATE OR REPLACE TABLE out_lifecycle AS
SELECT (SELECT chain_id FROM params)::VARCHAR AS chain_id, l.emitter AS nesp, l.order_id,
       l.block_number::VARCHAR AS block_number, l.log_index::VARCHAR AS log_index, l.tx_hash,
       epoch(l.block_time)::BIGINT::VARCHAR AS block_time, l.event, l.args
FROM nesp_lifecycle l
WHERE EXISTS (SELECT 1 FROM edges e WHERE e.nesp = l.emitter AND e.order_id = l.order_id);

CREATE OR REPLACE TABLE out_tags AS
SELECT proxy, tx_hash, block_number::VARCHAR AS block_number, log_index::VARCHAR AS log_index,
       'OrderRegistered' AS event, implementation, nesp, order_id, NULL::VARCHAR AS role,
       CASE WHEN is_edge THEN 'accepted' ELSE 'rejected' END AS status, reasons
FROM reg_final
UNION ALL
SELECT proxy, tx_hash, block_number::VARCHAR, log_index::VARCHAR, 'AgentBound', implementation, nesp, order_id, role,
       CASE WHEN is_binding THEN 'accepted' ELSE 'rejected' END, reasons
FROM bound_final;
