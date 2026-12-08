#!/usr/bin/env bash
# Regenerate results/*.json from public data. Read-only RPC and HTTP; raw data stays in cache/.
# Env: STATE_RPC (archive eth_call, default mainnet.base.org), LOGS_RPC (eth_getLogs, default publicnode),
#      IPFS_GATEWAY (default https://ipfs.io/ipfs/). SAMPLE = registration files fetched per URI scheme.
set -euo pipefail
cd "$(dirname "$0")"
SAMPLE="${SAMPLE:-2000}"
NODE_VERSION=v22.23.5
UA="Mozilla/5.0 (compatible; research-scan/0.1)"

if [ ! -x cache/tools/node/bin/node ]; then
  mkdir -p cache/tools && cd cache/tools
  f="node-$NODE_VERSION-linux-x64.tar.xz"
  curl -sS -m 300 -A "$UA" -o SHASUMS256.txt "https://nodejs.org/dist/$NODE_VERSION/SHASUMS256.txt"
  curl -sS -m 300 -A "$UA" -o "$f" "https://nodejs.org/dist/$NODE_VERSION/$f"
  grep " $f\$" SHASUMS256.txt | sha256sum -c -
  tar xf "$f" && rm -rf node && mv "node-$NODE_VERSION-linux-x64" node
  cd ../..
fi
if [ ! -d cache/tools/a0ts/node_modules/agent0-sdk ]; then
  mkdir -p cache/tools/a0ts
  (cd cache/tools/a0ts && PATH="$PWD/../node/bin:$PATH" npm install --ignore-scripts --no-audit --no-fund agent0-sdk@1.7.1)
fi

python3 sources.py
python3 state.py 200 3
python3 verify.py
python3 fetch.py "$SAMPLE" 16
python3 stats.py
python3 compat.py > /dev/null
python3 payments.py 6 6000000
