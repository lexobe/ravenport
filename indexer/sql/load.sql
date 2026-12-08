-- Shapes raw eth_getLogs output into a table shaped like Dune's `<chain>.logs`. Nothing is decoded here.
-- Hashes, topics and data stay lowercase 0x-hex text (Dune stores them as varbinary).
-- mirror.py replaces $LOGS_JSON with the file path.
CREATE OR REPLACE TABLE logs AS
SELECT
    blockNumber::UBIGINT                  AS block_number,
    to_timestamp(blockTimestamp::UBIGINT) AS block_time,
    lower(transactionHash)                AS tx_hash,
    logIndex::UBIGINT                     AS "index",
    lower(address)                        AS contract_address,
    lower(topics[1])                      AS topic0,
    lower(topics[2])                      AS topic1,
    lower(topics[3])                      AS topic2,
    lower(topics[4])                      AS topic3,
    lower(data)                           AS data
FROM read_json('$LOGS_JSON', format = 'array');
