// Load each fixture through agent0-sdk's own loader (data: URI path, no network) and publish
// serializer, and report what survives. Usage: node agent0ts_check.mjs <fixtures.json> <agent0-sdk dir>
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const [fixturesPath, sdkDir] = process.argv.slice(2);
const { SDK, buildErc8004RegistrationJson } = await import(join(sdkDir, 'dist', 'index.js'));
const version = JSON.parse(readFileSync(join(sdkDir, 'package.json'), 'utf8')).version;
const sdk = new SDK({ chainId: 8453, rpcUrl: 'http://127.0.0.1:9' });
const SIG = ['contentHash', 'signer', 'signature'];
const out = { version };
for (const [name, doc] of Object.entries(JSON.parse(readFileSync(fixturesPath, 'utf8')))) {
  const uri = 'data:application/json;base64,' + Buffer.from(JSON.stringify(doc)).toString('base64');
  try {
    const rf = await sdk._loadRegistrationFile(uri);
    const json = buildErc8004RegistrationJson(rf, { chainId: 8453, identityRegistryAddress: '0x8004A169FB4a3325136EB29fA0ceB6D2e539a432' });
    const rp = (json.services || []).filter((e) => e.name === 'Ravenport');
    out[name] = {
      parsed: true,
      active_after_parse: rf.active,
      round_trip_keeps_demands: 'demands' in json,
      round_trip_keeps_ravenport_service: rp.length > 0,
      round_trip_keeps_entry_signature_fields: rp.length > 0 && rp.every((e) => SIG.every((k) => k in e)),
    };
  } catch (e) {
    out[name] = { parsed: false, error: String(e && e.message ? e.message : e) };
  }
}
console.log(JSON.stringify(out));
