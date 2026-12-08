-- Shapes raw eth_getLogs output into a table shaped like Dune's `<chain>.logs`.
-- This is the ingestion step a platform such as Dune already does; it decodes nothing.
-- Dune stores hashes, topics and data as varbinary; here they are lowercase 0x-hex text.
-- $LOGS_JSON is replaced with the file path by run.py.
CREATE OR REPLACE TABLE logs AS
SELECT
    blockNumber::UBIGINT                  AS block_number,
    to_timestamp(blockTimestamp::UBIGINT) AS block_time,
    lower(blockHash)                      AS block_hash,
    lower(transactionHash)                AS tx_hash,
    transactionIndex::UBIGINT             AS tx_index,
    logIndex::UBIGINT                     AS "index",
    lower(address)                        AS contract_address,
    lower(topics[1])                      AS topic0,
    lower(topics[2])                      AS topic1,
    lower(topics[3])                      AS topic2,
    lower(topics[4])                      AS topic3,
    lower(data)                           AS data
FROM read_json('$LOGS_JSON', format = 'array');
