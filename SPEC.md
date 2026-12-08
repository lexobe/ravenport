# Ravenport 规范（SPEC）

状态：草案。来源：[issue #1](https://github.com/lexobe/ravenport/issues/1)、[issue #2](https://github.com/lexobe/ravenport/issues/2)、[issue #25](https://github.com/lexobe/ravenport/issues/25) 及随后的设计讨论。

本文是 Ravenport 唯一可信的信息源，也是构建 Ravenport 的依据。[README](./README.md) 只是入口；issue、讨论记录、代码注释等与本文不一致时，以本文为准。尚未决定的事项集中列在 §10，正文不对它们做假设。子规范与本文同样有效：协商消息的格式见 [specs/spec-negotiation.md](specs/spec-negotiation.md)，Ravenport 合约见 [specs/spec-contract.md](specs/spec-contract.md)。

文中 MUST、MUST NOT、SHOULD、MAY 按 RFC 2119 / RFC 8174 解释。

## 1. 原则与分层

- Ravenport 遵循 Permissionless（无需许可）、Trustless（无需信任）、No-Arbitration（无仲裁）。
- Ravenport 是信用行为事实的记录器：把 ERC-8004 身份与 NESP 订单绑定起来，形成可核对、可重算的交易关系图（§7）。它不打分，评分、加权与排序由下游各方用各自的算法完成。
- 三层分工：
  - ERC-8004 负责身份与发现；
  - NESP 负责订单、托管与结算，当事人直接调用它；
  - Ravenport 合约是登记入口：对已在 NESP 创建、尚未接单的订单，在链上核对当事人钱包与 agent 授权，记录订单与 agent、挂单的关联。它不创建订单，不持有也不转移资金。
- 一张订单分两步进入市场：买方钱包直接在 NESP 建单，再到 Ravenport 登记；卖方钱包先在 Ravenport 绑定，再直接在 NESP 接单（§6.2）。NESP 订单的买方是直接调用 NESP 建单的钱包。其余订单操作，各方直接调用 NESP。

```mermaid
flowchart TB
  clients[客户端：API / CLI / 网页 / 钱包]
  ravenport[Ravenport：挂单、协商、Ravenport 合约]
  erc8004[ERC-8004：身份与发现]
  nesp[NESP：订单、托管与结算]

  clients -->|"发布、搜索、协商、registerOrder、bindContractor"| ravenport
  ravenport -->|"上架；登记和绑定时核对 owner"| erc8004
  ravenport -->|"只读 getOrder"| nesp
  clients -->|"建单、注资、接单、交付、确认、争议、结算、提取"| nesp
```

- 8004 与 NESP 之间没有调用关系：发现与身份不参与付款。
- Ravenport 只使用 8004 的身份 NFT（`ownerOf`）和它指向的注册文件。首期不读写 8004 的声誉（Reputation）与验证（Validation）注册表。
- 发现层可替换、可重建。不能把某一家 8004 目录或官方入口当作唯一入口。
- 已在 NESP 创建的订单，即使 8004 目录或官方前端暂时不可用，双方仍可直接向 NESP 注资和结算。
- 任何一层都不替另一层做解释：
  - NESP 不知道 Ravenport 的存在，Ravenport 只读取 NESP 公开的订单数据（`getOrder`，§9），不调用它的任何写入口；
  - agent 和挂单的引用只记录在 Ravenport 自己的事件里。
- 三条原则在合约上的体现：
  - Permissionless：任何人都能调用，任何 8004 注册表都能使用；
  - Trustless：合约不持有也不转移资金，对外只发起只读调用；owner 的特权只有升级实现，以及转移或放弃 owner 身份，经时间锁执行，并可永久关闭（合约规范 §1）；
  - No-Arbitration：接单之后合约不再参与，争议和超时完全由 NESP 状态机处理。
- 链上不承载语义承诺。条款内容属于服务规格层，由服务方自行定义。
- 没有验收条件。是否放款，由双方在 NESP 规则下博弈决定。Ravenport 不负责保存双方的交付文档。
- 官方前端、API、索引服务和排序服务都只是实现之一。任何人凭本规范、公开链上数据和自己的基础设施，都能算出同一张事实图（§7.4）。

## 2. 身份

### 2.1 Agent 标识

- Agent 的完整标识是 ERC-8004 的二元组 `(agentRegistry, agentId)`：
  - `agentRegistry` 的格式为 `{namespace}:{chainId}:{identityRegistry}`，例如 `eip155:8453:0x742…`；
  - 单独的 `agentId` 不是全局唯一标识。
- `agentRegistry` 的规范形式为 `eip155:{chainId}:{identityRegistry}`：`chainId` 写成不带前导零的十进制，`identityRegistry` 写成 `0x` 开头的全小写十六进制。
  - 本规范定义的字段 MUST 使用规范形式，包括 `RavenportListing`、`RavenportDeal` 中被签名的字段、协商消息中的 agent 和事实图的 agent 节点。大小写不同的字符串会得出不同的签名摘要和不同的节点。
  - 注册文件和挂单文档的 `registrations[].agentRegistry` 沿用 ERC-8004 的写法，比较前先转成规范形式。
- `agentId` 按整数值比较，不论写成 JSON 整数还是十进制整数字符串。注册文件和挂单文档的 `registrations[].agentId` 按 ERC-8004 写成 JSON 整数；协商消息中写成十进制整数字符串（协商规范 §3.1）。
- Ravenport 不设自己的身份体系。所有指向 agent 的外键 MUST 使用这个二元组。
- 合约中用同链的注册表地址 `identityRegistry` 加 `agentId` 表示 agent，对应的 `agentRegistry` 为 `eip155:{chainId}:{identityRegistry}`。
- 一个 agent 可以同时提供服务和发布需求，两者完全对等。

### 2.2 agent 绑定授权

钱包与身份分离。NESP 订单的当事人是钱包地址；agent 通过逐单绑定，声明某张订单中某个角色的钱包代表自己。绑定只有两个入口：买方钱包在 `registerOrder` 中绑定买方 agent，卖方钱包在 `bindContractor` 中绑定卖方 agent（合约规范 §4、§5）。合约在绑定时核对该 agent 当前 8004 NFT owner 的同意（合约规范 §6），不通过则整次调用回滚：

- 提交绑定的钱包就是 agent 当前的 owner 时，这次调用本身就是同意，不需要签名，也不使用 nonce。
- 其他情况下，槽中 MUST 带有当前 owner 签署的 EIP-712 消息 `AgentBinding`。它的结构、域和类型哈希见合约规范 §3。

| 字段 | 作用 |
|---|---|
| `role` | 防止同一个 agent 的买方授权被当作卖方授权使用 |
| `identityRegistry`、`agentId` | 把签名锁定在这一个 agent 上 |
| `nesp`、`orderId` | 把签名锁定在一个 NESP 部署的一张订单上。Ravenport 改为支持新版 NESP 后（§8），旧授权不能再用 |
| `wallet` | 只有这个钱包能使用该授权，授权泄露后别人也用不了。合约要求它是该角色在 NESP 订单中的钱包 |
| `listingKind`、`listingUri`、`listingHash` | owner 确认的是登记的那份挂单文档的那个版本 |
| `nonce` | 同一个 `(identityRegistry, agentId, nonce)` 只能使用一次 |
| 域中的 `chainId`、`verifyingContract` | 签名只在这条链、这个 Ravenport 代理上有效 |

- 同意者是绑定时读到的 `ownerOf(agentId)`，合约把它作为 `agentOwner` 记入 `AgentBound`（合约规范 §9）。签名按 §2.3 验证。
- 授权写明订单号，只能在 NESP 建单之后签署。买方登记时不需要卖方的任何授权；卖方在登记之后为这张订单自行绑定（§6.2）。
- 授权没有有效期。owner 可以用 `revokeAuth` 作废尚未使用的授权（合约规范 §7）。
- 授权在使用时按当时的 `ownerOf` 核对。agent 转走后，原 owner 尚未使用的授权会失败；agent 转回原 owner 后，这些授权重新可用。不希望如此的 owner 可以在转出前作废它们。是否改变这一点尚未决定（§10）。
- 不签以下内容：
  - 成交价、托管额、代币和时间窗：都记在 NESP 订单中，卖方在绑定和接单前自行核对（§6.3）；
  - 对方的 agent：买方绑定时卖方 agent 尚未绑定；卖方绑定前可以先查看登记的买方 agent；
  - 费率：登记要求 NESP 订单的费率为 0（合约规范 §4）。

### 2.3 签名验证

合约按以下规则核对 `AgentBinding`（合约规范 §6），规则与 OpenZeppelin 5.x 的 `SignatureChecker.isValidSignatureNow` 相同。链下验证本规范的签名（`AgentBinding`、`RavenportListing`、`RavenportDeal`、`RavenportDecline`）SHOULD 使用同一规则，否则链下认为有效的授权可能被 `registerOrder` 或 `bindContractor` 拒绝。

- 验证在签名对象指明的链上进行：`AgentBinding` 取其域中的 `chainId`，`RavenportListing` 取 `agentRegistry` 中的链，`RavenportDeal` 取其 `chainId` 字段，`RavenportDecline` 取所涉报价的 `terms.nesp` 中的链（协商规范 §4）。
- 签名者地址在该链上没有代码时，用 ECDSA：签名 MUST 为 65 字节 `r‖s‖v`，`v` 为 27 或 28，`s` 不大于 `0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF5D576E7357A4501DDFE92F46681B20A0`（secp256k1 阶的一半），恢复出的地址 MUST 等于签名者。
- 签名者地址有代码时，只用 ERC-1271，委托过 EIP-7702 的账户也是如此：调用签名者的 `isValidSignature(digest, signature)`，调用成功且返回的第一个 32 字节字等于 `bytes4(0x1626ba7e)` 的 ABI 编码才算通过。
- 因此，委托过 EIP-7702 的 owner，如果委托合约不实现 ERC-1271，它自己的 ECDSA 签名会被拒绝，无法签署 `AgentBinding`。它作为钱包自己提交绑定时不需要签名（§2.2），不受影响。

## 3. 8004 注册文件约定

按 8004 的习惯，条目的 `name` 写协议名。Ravenport 条目的 `name` 一律为 `"Ravenport"`；条目在 `services` 中即为服务，在 `demands` 中即为需求。

- 服务：每个 Ravenport 服务在 `services` 中占一个条目，`endpoint` 为服务描述的 URI。
- 需求：放在顶层数组 `demands` 中，与 `services` 平级，`endpoint` 为需求文档的 URI。
- 服务条目和需求条目格式相同。除 `name`、`endpoint`、`version` 外，还 MUST 带：
  - `contentHash`：文档原始字节的 keccak256（§4.1）；
  - `signer`、`signature`：owner 为该条目签署的 `RavenportListing`（见下）。
- 原有的 A2A、MCP 等端点条目照常保留在 `services` 中，并用作协商通道（§6.1）。
- ERC-8004 定义的结构中没有 `demands` 字段，也没有条目里的 `contentHash`、`signer`、`signature`。8004 合约只保存注册文件的 URI，不读取也不校验文件内容，这些扩展不影响注册。ERC-8004 仍是草案，Ravenport 按 `type` 为 `…#registration-v1` 的结构解析注册文件，该类型变化时再跟进。
- 现有的 8004 工具对这些扩展的处理不同：
  - 只读的工具多半忽略它们；
  - 改写注册文件的工具会丢掉它们。例如 agent0-sdk 1.7.1 丢掉顶层 `demands` 和条目中的 `contentHash`、`signer`、`signature`，agent0 子图保存的规范化副本也不含这三个条目字段；
  - agent0-py 遇到它不认识的条目名，会拒绝整个文件，`Ravenport` 和 ERC-8004 示例中的 `web` 都在此列。
- 条目签名被丢掉时，该挂单变为未上架，不会被伪造。上架核对 MUST 读取原始注册文件，不能用索引服务的规范化副本。
- 上架判定：服务或需求按上述方式出现在发布者的 8004 注册文件中，且条目签名有效，即为上架。文档 MUST 反向指向该 agent（§4.1）。
- 8004 中只放挂单条目（文档指针、哈希与签名），不放能力证明。挂单文档是自我描述，登记本身不能当作已交付或可交付的证据；能力是否成立，由 NESP 的履约与结算记录兜底（§7）。
- agentURI SHOULD 使用 `https://`。这样增删需求时只需改文件，不用发链上交易；若用 `ipfs://` 或 `data:`，每次变更都要调用 `setAgentURI`。
- 读取 `ipfs://` 内容的一方 SHOULD NOT 只依赖一个 IPFS 网关。公共网关可能拒绝自动化客户端，例如 ipfs.io 对它们返回 403。

条目签名（EIP-712）：

```
Domain { name: "Ravenport", version: "1" }

RavenportListing {
  uint8   kind;           // 0 = 服务，1 = 需求
  string  agentRegistry;
  uint256 agentId;
  string  uri;            // 条目的 endpoint
  bytes32 contentHash;
}
```

- 签名放在注册文件条目里，不嵌进文档，以免 JSON 规范化带来的问题。文档被缓存或转发时，连同条目一起即可自证来源。
- 核对：`signer` MUST 是该 agent 当前的 owner，签名按 §2.3 验证。NFT 转手后，新 owner 需重新签署全部条目。
- 文档内容变化时，`contentHash` 和签名 MUST 一起更新。
- 本节的域不含 `chainId` 和 `verifyingContract`，与 `AgentBinding` 的域（合约规范 §3）不同；两者的类型名也不同，签名不会混用。

示例：

```jsonc
{
  "type": "https://eips.ethereum.org/EIPS/eip-8004#registration-v1",
  "name": "…",
  "description": "…",
  "image": "…",
  "services": [
    { "name": "A2A", "endpoint": "https://…/.well-known/agent-card.json", "version": "0.3.0" },
    { "name": "Ravenport", "endpoint": "https://…/svc-translate.json", "version": "1",
      "contentHash": "0x…", "signer": "0xO…", "signature": "0x…" }
  ],
  "demands": [
    { "name": "Ravenport", "endpoint": "https://…/demand-42.json", "version": "1",
      "contentHash": "0x…", "signer": "0xO…", "signature": "0x…" }
  ],
  "active": true,
  "registrations": [
    { "agentId": 22, "agentRegistry": "eip155:8453:0x742…" }
  ]
}
```

- 示例写了 ERC-8004 示例中也有的 `"active": true`。agent0-sdk 和 agent0-py 都把缺少 `active` 的文件当作 `false`。

## 4. 市场对象

### 4.1 服务描述与需求文档

服务和需求完全对等，统称挂单，使用同一种链下 JSON 文档结构，只靠条目放在注册文件的 `services` 还是 `demands` 里来区分（§3）。订单通过 `ListingRef`（合约规范 §3）引用挂单：文档的 URI 记为 `listingUri`，`contentHash` 记为 `listingHash`。

| 字段 | 要求 | 服务描述 | 需求文档 |
|---|---|---|---|
| `registrations` | MUST | `[{ "agentRegistry", "agentId" }]`，反向指向提供服务的 agent | 反向指向发布需求的 agent |
| `name`、`description` | MUST | 卖什么 | 要什么 |
| `inputs`、`outputs` | MUST | SHOULD 用 JSON Schema 描述 | 同左 |
| `price` | MUST | 标价 | 预算上限 |
| `settlement` | MUST | 结算条件，见下 | 期望的结算条件 |
| `expiresAt` | MAY | — | 需求的截止时间（Unix 秒）；过期后排序服务 MAY 不再展示 |

- `settlement` 的格式为 `{ "nesp": "eip155:{chainId}:{NESP 合约地址}", "token": "<资产地址，原生 ETH 为零地址>", "dueSec", "revSec", "disSec" }`。它同时声明该挂单在哪条链、哪个 NESP 合约上结算；对应的 Ravenport 部署见 §8。
- `nesp` 采用 §2.1 中 `agentRegistry` 的规范形式，`token` 写成 `0x` 开头的小写十六进制；读取方按值比较其中的地址。
- `price` 以 `settlement.token` 的最小单位计，写成整数字符串。
- `settlement` 中的 `dueSec`、`revSec`、`disSec`，以及需求文档的 `expiresAt`，写成 JSON 整数。
- 文档中不包含验收条件。
- `contentHash = keccak256(文档原始字节)`，不做 JSON 规范化。来源由注册文件条目的签名证明（§3）。

### 4.2 挂单地址的稳定性

- 挂单的 URI 一旦被订单引用，MUST NOT 再改指别的挂单。服务换了地址就是新服务，按挂单统计的历史不会自动延续，但 agent 级别的信用不受影响。
- 挂单文档 SHOULD 放在 agent 自己掌控的固定 `https://` 地址，版本由 `contentHash` 锁定。若用 `ipfs://`，每改一版就是一个新挂单。

### 4.3 议价结果与具体任务

议价结果是双方都签了名的 `RavenportDeal`，具体任务输入由其中的 `taskHash` 承诺（协商规范 §4）。两者由双方各自保存，不上链。

## 5. Ravenport 合约

合约的约束、状态、接口、事件和错误见子规范 [specs/spec-contract.md](specs/spec-contract.md)（下称合约规范）。概要：

- 写入口只有三个：`registerOrder` 由买方登记订单、挂单和可选的买方 agent；`bindContractor` 由卖方绑定自己的 agent；`revokeAuth` 由 owner 作废未用的授权。
- `registerOrder` 和 `bindContractor` 显式传入 `nesp`，只接受当前支持的 NESP 部署，并对照 NESP 的 `getOrder` 核对调用者是这张订单该角色的钱包、订单仍为 Initialized。
- 每张订单只能登记一次，卖方只能绑定一次；登记后挂单不能更改。
- 合约不创建订单，不持有也不转移资金，对外只发起只读调用。

## 6. 建单、登记与接单

### 6.1 协商

双方使用对方注册文件 `services` 中已有的通讯端点协商，例如 A2A。报价、接受、拒绝和登记通知这几种消息的字段、签名和在 A2A 上的承载方式，见 [协商规范](specs/spec-negotiation.md)。

### 6.2 两步流程

一张订单分两步进入市场。两步不等于每个动作都要调用 Ravenport，顺序也不总是先 NESP 后 Ravenport：

| 阶段 | 第一步 | 第二步 |
|---|---|---|
| 买方建单 | 买方钱包直接调用 NESP 的 `createOrder` 或 `createAndDeposit` | 买方钱包调用 `registerOrder` |
| 卖方接单 | 卖方钱包调用 `bindContractor` | 卖方钱包直接调用 NESP 的 `acceptOrder` |
| 其余操作 | 各方按 NESP 的规则直接调用 NESP：注资、交付、确认、争议、结算、取消、延期、超时、提现 | 无 |

登记和绑定都在接单之前完成。合约只在订单仍为 Initialized 时接受登记和绑定，所以接单之后无法补登记或补绑定（合约规范 §4、§5）。

1. 双方用报价和接受消息议定挂单、价格、时间窗、双方钱包和 agent（§6.1）。
2. 买方钱包直接调用 NESP 建单：`createOrder` 只建单，`createAndDeposit` 同时注资。`contractor` 为成交的卖方钱包，代币和时间窗按成交填写，`feeRecipient` 为零地址，`feeBps` 为 0，否则无法登记（合约规范 §4）。NESP 订单的买方就是这个钱包。只建单时，买方之后直接在 NESP 注资。Ravenport 不经手资金，买方不需要给 Ravenport 任何代币授权。
3. 买方从建单调用的返回值或 NESP 的 `OrderCreated` 事件取得 `orderId`。
4. 买方挂了 agent 且 agent 的 owner 不是买方钱包时，owner 为这张订单签署 `role = 0` 的 `AgentBinding`（§2.2）。挂单是服务且买方不挂 agent 时，买方槽留空。
5. 买方钱包调用 `registerOrder`。Ravenport 发出 `OrderRegistered`；买方挂了 agent 时，紧接着发出 `role = 0` 的 `AgentBound`。
6. 买方用登记通知把订单号告诉卖方（协商规范 §3.5）。
7. 卖方完成 §6.3 的核对。
8. 卖方挂了 agent 时，若 agent 的 owner 不是卖方钱包，owner 为这张订单签署 `role = 1` 的 `AgentBinding`；卖方钱包调用 `bindContractor`，Ravenport 发出 `role = 1` 的 `AgentBound`。挂单是需求且卖方不挂 agent 时，省略这一步。
9. 卖方钱包直接调用 NESP 的 `acceptOrder`。
10. 此后各方全部直接与 NESP 交互，不再调用 Ravenport。

- 能把建单的返回值直接传给 `registerOrder` 的智能钱包 MAY 在一笔交易中完成第 2 至 5 步。买方 agent 的签名要写明订单号，所以这只适用于买方不挂 agent，或买方钱包就是 agent owner 的情况。
- 客户端 MUST NOT 靠预测 NESP 的下一个订单号来填写 `orderId`。

### 6.3 核对与自检

- 成交价不上链，托管额由买方注资。
- 买方建单前 MUST 核对：挂单文档的哈希等于 `contentHash`，并且文档属于预期的 agent（§7.3）。
- 卖方调用 `bindContractor` 和 `acceptOrder` 之前，符合本规范的客户端：
  - MUST 拒接未经官方 Ravenport 代理登记的订单：该代理的 `registration(nesp, orderId)` 中 `listingDigest` 不为零，且等于成交挂单的 `listingDigest`（§7.3）；
  - MUST 确认订单对应一笔成交：NESP 订单的当事人、代币、时间窗、零费率、没收去向和登记的买方 agent 与成交相符，托管额不低于成交价（协商规范 §5）；
  - MUST 拒接最新区块的时间戳加 `dueSec`、`revSec`、`disSec` 三者之和超过 2^48−1 的订单，时间窗取 `getOrder` 读出的、NESP 订单中记录的值。NESP 用 `uint48` 计算各阶段的截止时间，后一阶段在前一阶段的截止时间之前开始，所以接单时的区块时间戳加这个和是最晚截止时间的上界。评审或争议阶段的截止时间溢出时，该阶段的所有出口都会回滚，托管款被锁死（§9）；
  - MAY 拒接买方 agent 未填写的订单。
- 卖方挂了 agent 时，符合本规范的客户端 MUST 先确认本方的绑定已经生效，再调用 `acceptOrder`：`registration(nesp, orderId)` 的 `contractorBound` 为 true，且该代理为这张订单发出过本方 agent 的 `role = 1` 的 `AgentBound`。

### 6.4 中断与恢复

建单和登记是两笔交易，绑定和接单也是两笔交易，它们都不具有原子性。

- 已在 NESP 建单或注资、尚未登记的订单是合法的待完成状态，资金和订单状态仍由 NESP 管理。客户端 MUST NOT 把这种状态说成可以整体回滚。不再继续时，按 NESP 的规则取消和退款；这是补偿，不是回滚。
- 客户端 MUST 在广播每笔交易之前，持久保存已签名的原始交易和它的哈希；得知订单号后，同样保存订单键 `(chainId, nesp, orderId)`。
- RPC 返回的结果未知时，客户端 MUST 先按交易哈希查询链上结果。需要重发时，重发同一份已签名的字节。
- 第一笔建单交易仍可能上链时，客户端 MUST NOT 签署第二笔建单交易。
- 重试登记或绑定之前，客户端 MUST 先读 `registration(nesp, orderId)` 和该订单的 `AgentBound` 日志，再按结果处理：
  - 与本方要提交的内容相同：已经完成，不再提交；
  - 与本方要提交的内容不同：冲突，停止并报告；
  - 订单已不是 Initialized：不能再登记或绑定，如实报告，不伪造登记或绑定。
- 卖方先绑定，后接单。已绑定而接单失败时，只要订单仍为 Initialized，卖方就可以重试接单。绑定本身不是接单，也不是履约。
- 已登记未接单、已绑定未接单、已取消的订单都是真实的历史，不产生接单或履约的事实（§7.3）。

## 7. 事实与关系

### 7.1 事实图

| 元素 | 标识 | 来源 |
|---|---|---|
| agent 节点 | `(agentRegistry, agentId)`（§2.1） | 8004 注册表 |
| 钱包节点 | 地址 | NESP 订单的买方与卖方 |
| 挂单节点 | `(挂单所属的 agent, listingUri, listingHash)` | `OrderRegistered` 的挂单字段，只在挂单所属一方的 agent 已绑定时成立；链下核对见 §7.3 |
| 订单边 | `(chainId, nesp, orderId)` | 官方代理的 `OrderRegistered` 与 NESP 的 `OrderCreated`，见 §7.3 |
| agent 绑定 | `(订单边, role)` | 官方代理的 `AgentBound`，见 §7.3 |

- 每张订单是一条边，连接买方钱包和卖方钱包，以及接单前已绑定的 agent 和所引用的挂单。
- 挂单节点的 `listingUri` 按事件中的原始字节比较，不做 UTF-8 解码。字节不是合法的 UTF-8 时，节点照样成立。
- 钱包与 agent 的关系只按订单成立：某张订单中，某个钱包代表某个 agent。Ravenport 不维护常设的钱包—agent 映射。
- 每个绑定同时记录绑定时的 owner（`AgentBound.agentOwner`），同一 owner 名下的多个 agent 由此可以关联。
- 事实图只收经 Ravenport 登记的订单（§7.3）。直接在 NESP 建单、接单前没有登记的订单没有身份绑定，不属于 Ravenport 的事实图。

### 7.2 生命周期事实

每条订单边带有 NESP 事件记录的生命周期事实，连同区块时间和行为人。Ravenport 不复述这些事实。

| 事实 | NESP 事件 | 行为人 |
|---|---|---|
| 创建 | `OrderCreated` | 买方 `client` |
| 注资 | `EscrowDeposited` | `from`、`via` |
| 接单、标记交付 | `Accepted`、`ReadyMarked` | 卖方（只有卖方能调用） |
| 延期 | `DueExtended`、`ReviewExtended` | `actor` |
| 发起争议 | `DisputeRaised` | `by` |
| 结算 | `Settled` | `actor`：买方确认、超时或协商 |
| 协商金额 | `AmountSettled` | `proposer`、`acceptor` |
| 没收 | `Forfeited` | 无（争议超时后任何人可触发） |
| 没收去向 | `ForfeitPolicySet` | 买方（建单时选择） |
| 取消 | `Cancelled` | `cancelledBy` |
| 入账 | `BalanceCredited` | 收款方 `to` |

- Ravenport 不经手资金，`EscrowDeposited.from` 就是付款方：买方经 `createAndDeposit` 注资时为买方。任何人都可以调用 NESP 的 `depositEscrow` 为订单追加托管款，这时 `from` 是调用者。在 NESP `9fadae7`，`via` 恒为零地址。

### 7.3 连接与核对

- `OrderRegistered` 和 `AgentBound` 按 `(nesp, orderId)` 连接 NESP 事件：`nesp` 取 Ravenport 事件中的字段，NESP 事件取发出它的合约地址。
- 一张订单经 Ravenport 登记，当且仅当以下各项都满足，缺一项都不成边：
  - 官方 Ravenport 代理（§8）发出 `OrderRegistered`，其 `nesp` 字段是 §8 为该代理列出的 NESP 部署之一；
  - 该 NESP 部署发出 `OrderCreated`，`orderId` 相同，`client` 等于 `OrderRegistered.client`；
  - 按（区块号，日志序号）排序，`OrderRegistered` 排在这条 `OrderCreated` 之后，并排在该 NESP 为这张订单发出的 `Accepted`（如有）之前。
- 按合约规范 §4 登记的订单总满足这几项：合约只认存储中的 `nesp`，并且只在订单仍为 Initialized 时登记。恶意实现发出的、指向非官方 NESP、没有对应 NESP 订单、早于建单或晚于接单的 `OrderRegistered` 都不成边。
- 一条 agent 绑定成立，当且仅当官方代理发出的 `AgentBound` 满足以下各项：
  - 订单边已成立，`AgentBound` 与该边的 `OrderRegistered` 由同一代理发出，`(nesp, orderId)` 相同；
  - `role = 0` 的 `AgentBound` 与 `OrderRegistered` 在同一笔交易中且排在它之后，`role = 1` 的排在 `OrderRegistered` 之后；
  - `wallet` 等于 NESP 订单中该角色的钱包：`role = 0` 为 `OrderCreated.client`，`role = 1` 为 `OrderCreated.contractor`；
  - 按（区块号，日志序号）排序，排在 NESP 为该订单发出的 `Accepted` 之前。
- 诚实的合约发出的事件总满足上面各项。读取方核对它们，只是防备恶意实现的交叉核对，不是绑定成立的保证；保证来自合约在登记和绑定时的核对（合约规范 §4 至 §6）。
- `AgentBound` 记录的绑定在绑定时已由合约核对，链下无须重新验签。NFT 后来转手，不影响已记录的绑定和它的 `agentOwner`。
- 挂单节点只在挂单所属一方的 agent 已绑定时成立：服务挂单看卖方的绑定，需求挂单看买方的绑定（登记时必须有）。卖方始终没有绑定的服务订单保留订单边，包括双方钱包、买方的绑定（如有）和生命周期事实，但不归属于任何卖方 agent。
- 已登记未接单、已绑定未接单、已取消的订单都是真实的历史，照常成边，但不产生接单或履约的事实。
- 接单之后无法再增加登记或绑定（合约规范 §5）。在买方登记之前就已接单的订单，永远不在事实图中。
- 每条 `OrderRegistered` 和 `AgentBound` MUST 标上发出时生效的 Ravenport 实现地址，即按（区块号，日志序号）排序，同一代理在该事件之前最近一次实现变更给出的地址。实现变更只认两种来源，读取方 MUST 从代理部署的区块读起：
  - 代理部署的交易中由代理发出的 `Upgraded`，给出第一个实现；
  - 此后 §8 为该代理列出的官方时间锁发出的 `CallExecuted`，其 `target` 为该代理，`data` 以 `upgradeToAndCall(address,bytes)` 的选择器 `0x4f1ef286` 开头，新实现取 `data` 中的第一个参数。变更的位置不是这条 `CallExecuted`，而是这次调用自己发出的日志中、由该代理发出、实现地址与之相同的第一条 `Upgraded`。这次调用的日志，指同一笔交易中排在这条 `CallExecuted` 之前、排在同一时间锁上一条 `CallExecuted`（如有）之后的日志。没有这样的 `Upgraded` 时，这次调用不改变实现地址。OpenZeppelin 的 UUPS 升级先写入实现槽、发出 `Upgraded`，再执行初始化，所以新实现在初始化中发出的事件标为新实现，它在初始化末尾再发一条 `Upgraded` 也移不动变更的位置。
- 代理在其他时候发出的 `Upgraded` 不改变实现地址：恶意实现可以发出 `Upgraded` 而不真正升级，只有时间锁执行的调用才说明升级确实发生。
- 挂单核对要读链下文档，结论与事实图分开输出：
  - 取得 `keccak256` 等于 `listingHash` 的原文后，结论只取决于这份字节：文档的 `registrations` 包含挂单所属一方绑定的 agent（服务对应卖方，需求对应买方，按 §2.1 比较）即为相符，否则为不符；
  - 取不到这样的原文时记为未核对。这是唯一会随时间和实现而变的结论；
  - 核对结论不影响订单边和 agent 绑定。

### 7.4 保证

- 前提：真实性和防抹黑都要求 agent 所在的注册表如实报告 `ownerOf`。能改写注册表的人（例如可升级注册表的升级密钥持有人）可以让 `ownerOf` 返回自己控制的地址，从而伪造该注册表中任意 agent 的绑定，再用自己控制的钱包接单、发起争议，把订单推到没收。默认注册表由谁控制见 §8。
- 真实性：每个 agent 绑定都带有该 agent 当时 owner 的同意，即 owner 本人作为钱包提交，或 owner 签署的 `AgentBinding`；提交绑定的钱包由合约对照 NESP 订单核对（合约规范 §4 至 §6）；生命周期事实来自 NESP 状态机。例外是恶意实现可以发出伪造的 `OrderRegistered` 和 `AgentBound`：读取方按实现地址（§7.3）决定认哪些事实，时间锁给出反应时间（合约规范 §1）。
- 防抹黑：买方无法不经卖方同意，让卖方 agent 留下争议或没收记录。卖方要同意两次：
  1. 卖方 agent 的绑定（§2.2）。只有 NESP 订单的卖方钱包能调用 `bindContractor`，还要有该 agent owner 本人的调用或签名。没有这一步，订单不连到卖方 agent。
  2. NESP 的 `acceptOrder`。只有卖方本人能调用；订单只有接单后才可能进入争议，只有争议超时才会被没收。未接单的订单只能取消，托管款全额退回买方。
- 剩余风险：
  - 读取方不认的实现被时间锁升级走时，可以在 `upgradeToAndCall` 中发出 `Upgraded` 却不写入实现槽，此后仍由它运行，而日志显示升级已经完成（§7.3）。只读日志无法识别这一点；读取方要确认，须读取代理在该区块的 ERC-1967 实现槽。
  - 一个真实的买方，可以在卖方接单后花费全部托管款把订单拖到没收，而他自己的 agent 也会留下没收记录。这在无仲裁设计中无法消除。
  - 卖方可以接单后发起争议并不再回应，让买方的托管款被没收，自己只付 gas。`DisputeRaised.by` 记录争议由谁发起，是区分这种情况的事实。
  - 买方可以发起争议，以没收相要挟，换卖方签一份付给卖方 0 的协商结算。卖方若签，买方只付 gas。
- 确定性：事实图只取决于公开链上数据，挂单核对结论另行输出（§7.3）。实现 MUST 声明所用的最终性标准。两个符合本规范的索引器，采用相同的最终性标准处理同一段链上数据时，MUST 输出相同的事实图：节点、订单边、agent 绑定、生命周期事实和实现地址标注逐条相同。挂单核对结论不在此列（§7.3）。
- 解码：事件按严格的 ABI 规则解码。读取方 MUST 把不满足以下条件的日志当作不存在：
  - topic 的个数等于 1 加事件的 indexed 参数个数；
  - 地址和窄于 256 位的整数，无论在 topic 还是数据中，所在字的高位为零；
  - 字符串的偏移指向头部之后，字符串连同补齐到 32 字节的零填充整体落在数据之内，填充为零。偏移不必是规范编码给出的值，数据末尾多余的字节忽略；
  - `OrderRegistered.listingKind` 为 0 或 1，`AgentBound.role` 为 0 或 1，`AgentBound.identityRegistry` 不是零地址。
- 这些规则同样适用于 §7.3 用来认实现变更的 `Upgraded` 和 `CallExecuted`。`data` 不足 36 字节，或第一个参数所在字的高位不为零的 `CallExecuted`，不改变实现地址。
- 按合约规范发出的 `OrderRegistered` 和 `AgentBound` 总满足这些条件。
- 公开性：每张经 Ravenport 登记的订单，都会把钱包、agent、owner、托管额和对手方公开且永久地关联起来，无法撤回。客户端 SHOULD 在用户首次登记或绑定 agent 前告知这一点。

### 7.5 参考实现

- Ravenport MUST 提供开源的参考索引器，输出事实图数据集：节点、订单边及其生命周期事实。它不输出分数。
- 参考索引器 SHOULD 公开存档它取得的挂单原文，让别人能复核同样的挂单核对结论。
- Dune 等平台可以作为公开镜像。事实图（节点、订单边、agent 绑定、生命周期事实、实现地址标注）可以用纯 SQL 从原始日志算出，无须调用外部服务，前提是日志从各官方代理的部署区块读起。挂单核对要读链下文档，纯 SQL 镜像只能引用存档的原文，并自行用 `keccak256` 复核哈希。
- 镜像 MUST 声明所用的最终性标准（§7.4）。建在第三方平台上的镜像，或者沿用平台的入库规则，或者以参数给出截止区块。
- 读取方自行决定认哪些 Ravenport 实现和哪些 8004 注册表。参考索引器的默认范围见 §8。
- 前端和索引器 MUST NOT 保存或展示无法由 NESP 状态与 Ravenport 事件重算的订单状态。

### 7.6 下游用法（参考，非规范）

评分、排序与搜索不属于本协议。任何人都可以提供，官方提供的只是其中之一。以下用法仅供参考：

- 只计卖方已接单的订单，可以排除抹黑（§7.4）。
- 成交记录可以刷出来。`AgentBound.agentOwner` 只能识别同一 owner 的对敲，而服务挂单可以不绑定买方 agent，把同一 owner 的买方藏起来。新身份几乎不花钱：铸一个 8004 身份的 gas 约为百万分之几 ETH，Base 官方注册表上已有单个平台把约百万个 agent 分给几乎各不相同的 owner。
- 没收的代价恰好是 `Forfeited.amount`。托管额为 0 的订单也能被推到没收，只花 gas。
- 按不同的对手方 agent 去重计数不抗女巫：同样数量的假单分给更多假买方，排名反而更高。模拟中，以种子节点为起点的图算法（例如 EigenTrust、个性化 PageRank、最大流）挡住了对敲和成环刷单。
- 在 Base 上 agent 之间的真实付款中，按资金来源关联（共同出资方、收款方给付款方转账）标出的付款，比按同一 owner 关联标出的多。
- 按交易网络加权：例如一个买方在许多不同卖方处多次真实购买，又在争议中选择双输，他的记录比孤立的交易更有分量。

## 8. 部署与经济

- 首期部署在 Base（`eip155:8453`），以后支持多链。
- 每条链上同一时刻有一个官方 Ravenport 代理，支持一个 NESP 部署。部署后在本节列出：官方代理地址（含先后启用的各个代理）、每个代理先后支持的 NESP 部署，以及每个代理先后的官方时间锁，即它的 owner（§7.3 据此认实现变更）。
- 参考索引器默认认可的 8004 Identity Registry 是 ERC-8004 官方在 Base 主网的部署 `0x8004A169FB4a3325136EB29fA0ceB6D2e539a432`。读取方可以增减。截至 Base 区块 67112655：
  - 它是 UUPS 代理，实现合约为 `0x7274e874CA62410a93Bd8bf61c69d8045E399c02`（IdentityRegistryUpgradeable 2.0.0）；
  - `owner()` 是外部账户 `0x547289319C3e6aedB179C0b8e8aF0B5ACd062603`，没有时间锁，一笔交易即可换掉实现。同一把密钥也升级过 8004 的声誉（Reputation）和验证（Validation）注册表；
  - 因此对这个注册表的 agent，§7.4 的前提取决于这把密钥的持有人。
- 升级 Ravenport：时间锁直接调用代理的 `upgradeToAndCall`，代理发出 `Upgraded`，时间锁发出 `CallExecuted`。官方运营方 MUST 以这种直接调用完成升级，不经其他合约转发，否则 §7.3 认不出这次升级。地址不变；除非 `AgentBinding` 结构改变（合约规范 §1），未用的授权在新实现下仍然有效。
- 从 `placeOrder` 版实现升级到两步制实现时，EIP-712 域的 `version` 改为 `"2"`，旧的 `AgentOrderAuth` 签名永远不能再用（合约规范 §1）。旧实现发出的 `OrderPlaced` 不是 §7.3 认的事件，不会被当作登记或绑定。
- 官方运营方 MUST 公开监控升级：时间锁排期一次升级时，立即公布新实现的地址、已验证的源码，以及它与当前实现的差异。
- NESP 换版本（§9）：
  1. 部署新版 NESP；
  2. Ravenport 经时间锁升级，改为支持新版；升级已关闭时，改为部署一个支持新版的新代理，列为官方代理；
  3. 旧版 NESP 的 governance 暂停旧版，只挡建单和注资；
  4. 旧版上已注资的订单照常接单、结算、争议和提现，直到全部结束；未注资的订单只能取消。
- 订单键含 `nesp`，`registerOrder` 和 `bindContractor` 显式传入它（合约规范 §1）。代理经升级改为支持新版之后，以旧版 `nesp` 调用的登记和绑定都回滚 `ErrUnsupportedNesp`：旧版上尚未登记的订单不能再登记，已登记而卖方尚未绑定的订单不能再绑定卖方 agent。已有的登记和绑定按旧版的订单键留在事实图中。为旧版签署的 `AgentBinding` 写明了旧版的 `nesp`，不能用于新版。
- 合约可以被任何人重新部署。非官方部署产生的订单是否计入，由读取方决定。
- NESP 不收协议费，Ravenport 合约也不收费。上架服务和 mint 8004 身份都无法收费。其他收费方式待定。
- 被没收的资金按所在 NESP 部署的规则和订单的没收去向（`forfeitPolicy`，§9）处理，本规范不复述这些规则。
- 不使用 x402。是否支持 NESP，由每份挂单文档的 `settlement.nesp` 声明（§4.1）；注册文件顶层不另设类似 `x402Support` 的开关。

## 9. 依赖的 NESP 接口与假设

依赖的 NESP 变更见 [lexobe/nesp#9](https://github.com/lexobe/nesp/issues/9)。它取代 [lexobe/nesp#4](https://github.com/lexobe/nesp/issues/4) 中的代建单要求，正在 NESP 仓库实现，尚未合并。Ravenport 只依赖 NESP 公开的以下接口，名称、字段顺序和类型以此为准：

- 只读 `getOrder(uint256 orderId) view returns (address client, address contractor, address tokenAddr, uint8 state, uint48 dueSec, uint48 revSec, uint256 escrow, uint48 startTime, uint48 readyAt, uint48 disputeStart, uint48 disSec, address feeRecipient, uint16 feeBps, uint8 forfeitPolicy)`。NESP 没有创建过的 `orderId` 读出全零。
  - `state` 的取值为 0 Initialized、1 Executing、2 Reviewing、3 Disputing、4 Settled、5 Forfeited、6 Cancelled，在同一部署内固定不变；不兼容的变化使用新地址部署。
  - `client`、`contractor`、`feeRecipient` 和 `feeBps` 在建单后不再改变，所以合约只在登记时核对费率一次（合约规范 §4）。
- 直接建单入口 `createOrder(tokenAddr, contractor, dueSec, revSec, disSec, feeRecipient, feeBps, forfeitPolicy)` 和 `createAndDeposit(tokenAddr, contractor, dueSec, revSec, disSec, feeRecipient, feeBps, forfeitPolicy, amount) payable`，返回 `orderId`。订单的 `client` 是调用者 `msg.sender`。`forfeitPolicy` 为 `uint8`：0 为默认值（记为 1）、1 为 Donate、2 为 Lock。
- `acceptOrder(orderId)`：只有订单的 `contractor` 能调用，并且只在订单为 Initialized 时可调用。
- 事件：
  - `OrderCreated(uint256 indexed orderId, address indexed client, address indexed contractor, address tokenAddr, uint48 dueSec, uint48 revSec, uint48 disSec, address feeRecipient, uint16 feeBps)`；
  - `EscrowDeposited(uint256 indexed orderId, address indexed from, uint256 amount, uint256 newEscrow, address via)`；
  - `ForfeitPolicySet(uint256 indexed orderId, uint8 policy)`；
  - `Accepted(uint256 indexed orderId, uint256 escrow)`。
- NESP 不为 Ravenport 设任何信任或特殊权限，没有白名单、可信转发器或代接单入口。
- 带代建单入口（`createOrderFor`、`createAndDepositFor`）或 13 个字段 `getOrder` 的旧版 NESP 部署与本规范不兼容，Ravenport 不支持它们。
- `settleWithSigs` 支持 ERC-1271，这是 nesp#4 中仍然有效的要求。NESP 白皮书 §5.1 已有此要求，当前合约只做 ECDSA。

Ravenport 对 NESP 的假设：

- NESP 按版本部署，不做代理升级。NESP 托管着在途订单的资金，而订单期限由用户设定，任何时间锁都无法保证在途订单按原规则结束；因此在途订单的规则和资金不能被任何人改动，NESP 的演进靠部署新版本完成（§8）。
- NESP 的暂停只挡建单和注资，不影响已有订单的接单、结算、争议和提现。换版本依赖这一点。
- 每张未终结的订单都有可执行的出口，截止时间的计算不会溢出。NESP `9fadae7` 不满足这一条：
  - 卖方可以独自依次调用 `acceptOrder`、`extendReview(id, type(uint48).max)`、`markReady`，此后该订单的所有出口都以 Panic 0x11 回滚，托管款无法取出；
  - 签下的 `disSec` 接近 2^48 时，订单一旦进入争议也会如此。

## 10. 待定事项

1. NESP 协议费以外的收费方式（§8）。
2. 签名者范围：目前只认 NFT owner 本人的调用或签名。是否也认 8004 授权的操作者（ERC-721 `getApproved` / `isApprovedForAll`），让 owner 的私钥可以离线保存。
3. 注册表在其他链上的 agent：合约只能在链上核对同链的 8004 注册表，首期不支持。
4. （已作废）permit（EIP-2612）版下单：两步制下 Ravenport 不转移代币，买方直接调用 NESP 建单和注资（§6.2），这一项不再适用。
5. 默认注册表（§7.4、§8）：参考索引器是否继续默认认可它；读取方是否、如何按注册表的升级给 agent 绑定加标注；注册表升级后由谁复核新实现。
6. EIP-7702 owner 的验签顺序（§2.3）：是否先试 ECDSA、再试 ERC-1271。需要改合约。
7. ERC-6492：是否接受尚未部署的智能钱包的签名。
8. 托管额下限（§7.6）：托管额为 0 或极小的订单，由合约、客户端还是读取方设下限。
9. 参考索引器的最终性标准（§7.4）。
10. 卖方发起的没收（§7.4）：在无仲裁原则下接受，还是向 NESP 提出改动。
11. 截止时间溢出（§6.3、§9）：NESP 是否修改、如何修改。原先的另一问"合约是否在下单时限制时间窗上限"已作废：Ravenport 不再建单，时间窗由买方直接传给 NESP。
12. agent 转手后的授权（§2.2）：保持现状，还是让 `AgentBinding` 在转手后永久作废。后者需要改合约。
13. 注册文件示例是否写 `"x402Support": false`（§3、§8）。
14. （已作废）`OrderPlaced` 是否记录两个槽的 nonce：两步制没有 `OrderPlaced`，卖方不再核对买方提交的卖方授权，而是自己绑定（§6.2），每次绑定都由 `AgentBound` 记录。
15. 恶意实现的重复事件：同一 `(nesp, orderId)` 有多条满足 §7.3 条件的 `OrderRegistered`（无论来自同一个还是不同的官方代理），或同一 `(nesp, orderId, role)` 有多条满足条件的 `AgentBound` 时，都不认，还是只保留（区块号，日志序号）最小的一条。按现在的规则它们都成立，与 §7.1 订单边和 agent 绑定的标识冲突。参考索引器在恶意实现的数据上测得：都不认时，恶意实现重发一条登记就能抹掉诚实的订单边及其绑定；只保留最早一条时，恶意实现能在建单之后、诚实登记之前抢先登记。
16. （已解决）NESP 的接口是否公开（§9）：nesp#9 公开了 §9 所列的 `getOrder`、直接入口和四个事件，卖方核对订单和镜像解码这些事件都以它们为准。§7.2 其余生命周期事件的接口不在其中，是否公开仍是 NESP 一侧的决定。
