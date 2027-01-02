# TEST · Deployment and direct order receipts

Only chain 84532. Position is zero-based. The coverage column is a finalized height recorded after the transaction, not its inclusion block. Amounts use native test wei. The [machine-readable index](deployment.json) includes fee components. Do not submit these actions again.

|Action|Block / position|Covered through|Hash|Value sent|Network fee|
|---|---:|---:|---|---:|---:|
| NESP 36 | 79325364 / 2 | 79327166 | [`0x963bafc1cf911663dd269403683547716028b03744ee09053cfa5bbcd2efa9ae`](https://sepolia.basescan.org/tx/0x963bafc1cf911663dd269403683547716028b03744ee09053cfa5bbcd2efa9ae) | 0 | 26462732313971 |
| Fixed fee validator | 79333404 / 4 | 79334706 | [`0xd2b3d684e5789593f1a58d2e301d1cf3feaf9e5d83104183f1f2f225cd429b77`](https://sepolia.basescan.org/tx/0xd2b3d684e5789593f1a58d2e301d1cf3feaf9e5d83104183f1f2f225cd429b77) | 0 | 802626076909 |
| Install validator | 79340882 / 5 | 79342753 | [`0x9f6d2ac48330017b6bc5e87083942a66708954f20d9940f019c702b395d9fc1d`](https://sepolia.basescan.org/tx/0x9f6d2ac48330017b6bc5e87083942a66708954f20d9940f019c702b395d9fc1d) | 0 | 299874386499 |
| Direct order 1 · create | 79356654 / 2 | 79357447 | [`0xf52282fb84ebb5d3f40ef9c99808423352768e7254482aa3eb6d2d1ebb3c5a39`](https://sepolia.basescan.org/tx/0xf52282fb84ebb5d3f40ef9c99808423352768e7254482aa3eb6d2d1ebb3c5a39) | 100000 | 1883850066079 |
| Direct order 1 · accept | 79364388 / 2 | 79365629 | [`0x998c6a324cb2447fbb71a4119391228e45a9e4c1ac051b3a5c04d83b07f166bf`](https://sepolia.basescan.org/tx/0x998c6a324cb2447fbb71a4119391228e45a9e4c1ac051b3a5c04d83b07f166bf) | 20000 | 646914007691 |
| Direct order 1 · buyer settlement | 79371716 / 2 | 79373135 | [`0x37582c36316a75afbcb2c08b7f450cec84e9a850aaacf8497993b3cd37905658`](https://sepolia.basescan.org/tx/0x37582c36316a75afbcb2c08b7f450cec84e9a850aaacf8497993b3cd37905658) | 0 | 729138014560 |
| Direct order 1 · seller withdrawal | 79379424 / 3 | 79381096 | [`0xce4b711f5f69de309658974e4800f136bd98556e64e3d7e3f9f6c1807adae222`](https://sepolia.basescan.org/tx/0xce4b711f5f69de309658974e4800f136bd98556e64e3d7e3f9f6c1807adae222) | 0 | 199344006582 |
| Upgrade Safe | 79394980 / 6 | 79395656 | [`0x7af3505d572d42995f5bfa143b4c7eb661f91e0aef65b04909e546d708e52f8e`](https://sepolia.basescan.org/tx/0x7af3505d572d42995f5bfa143b4c7eb661f91e0aef65b04909e546d708e52f8e) | 0 | 1702584002587 |
| Fee Safe | 79402589 / 3 | 79403906 | [`0xcb9f3114e4f3ee50ccf554674cbf08c878df81ef58ae9099f3ca091fc74a1816`](https://sepolia.basescan.org/tx/0xcb9f3114e4f3ee50ccf554674cbf08c878df81ef58ae9099f3ca091fc74a1816) | 0 | 1702584000569 |
| Upgrade timelock | 79409818 / 4 | 79409850 | [`0x792f106c667e96811f5d0f14c697debf4d02038c55d1eecf99ee62f1df90872d`](https://sepolia.basescan.org/tx/0x792f106c667e96811f5d0f14c697debf4d02038c55d1eecf99ee62f1df90872d) | 0 | 9676752007546 |
| Fee timelock | 79416612 / 4 | 79417003 | [`0x3e8c7ac40326e27adf0a0aaea3473988fbf2d4067e4a081c7304d042ea313fdc`](https://sepolia.basescan.org/tx/0x3e8c7ac40326e27adf0a0aaea3473988fbf2d4067e4a081c7304d042ea313fdc) | 0 | 9676680023313 |
| Ravenport implementation | 79423336 / 2 | 79425340 | [`0xdb07d624a0fbec038c287639e7747b1baedea16ed7c47bf0b7c2097b00faec48`](https://sepolia.basescan.org/tx/0xdb07d624a0fbec038c287639e7747b1baedea16ed7c47bf0b7c2097b00faec48) | 0 | 16890036070091 |
| Ravenport proxy | 79431108 / 3 | 79431281 | [`0x4eda202c8dd453f4306dc098d60d3f10e2eafeaf92ca6e560d45040f66989cba`](https://sepolia.basescan.org/tx/0x4eda202c8dd453f4306dc098d60d3f10e2eafeaf92ca6e560d45040f66989cba) | 0 | 1943886009236 |
| Seller acceptance helper | 79656568 / 8 | 79657078 | [`0xdd3631d91d294315704944ef2a9211abe6aca737e5d3282a2cea3eb2bc591e09`](https://sepolia.basescan.org/tx/0xdd3631d91d294315704944ef2a9211abe6aca737e5d3282a2cea3eb2bc591e09) | 0 | 8238018272676 |

The 14 calls above account for **80,855,019,258,309 wei** in network fees. They cover ten contract deployments/configuration actions and four direct core actions. The wider test campaign reconciled 32 finalized transactions and 83,477,951,317,185 wei of total network fees. The totals overlap. The other 18 entries cover wallet funding, returns and a zero-value payment test. They are excluded from this deployment index. No operating ledger or wallet data is distributed.

The Safe transactions call a factory. Verify the created Safe through receipt logs and its own runtime. The helper was deployed after the proxy and the deployment account's intervening activity. Discard any earlier predicted helper address. Registry contracts are external dependencies.
