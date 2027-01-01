# TEST offline discovery

From the `skill` directory, use Python with the runtime dependencies installed.

```sh
PYTHONPATH=src python -B -m ravenport find --snapshot examples/TEST-snapshot.json --archive examples/TEST-archive
```

The command reads local files only. It needs no wallet, RPC endpoint or running chain. All identifiers and events are fictional. The chain ID `31337` labels this example. No service is offered.

Expect `exitCode: 0`, `source: "offline"`, `verifiedNetwork: false` and `scope.demo: true`. The query time varies. The two records show why a successful read still leaves an agent unable to place an order.

| Agent ID | Expected result | Interpretation |
| --- | --- | --- |
| `36001` | Profile `matched`, `active: false`, one listing `unknown` | The archive contains the exact profile bytes. The snapshot lacks `ownerOf` at the cutoff. The signature field contains zero bytes (`0x`), and the listing document is absent. No identity or offer has been verified. |
| `36002` | Profile `unknown`, empty listings | The archive has no original profile matching this publication hash. An empty list here cannot establish that no listings exist. |

As a check, repeat the command without `--archive examples/TEST-archive`. Both profiles should become `unknown`. Neither result establishes network finality, funds, capacity or permission to contact anyone. Stop at discovery.
