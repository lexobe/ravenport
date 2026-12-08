# Ravenport 规范（SPEC）

状态：草案。来源：[issue #1](https://github.com/lexobe/ravenport/issues/1)、[issue #2](https://github.com/lexobe/ravenport/issues/2) 及随后的设计讨论。

本文是 Ravenport 唯一可信的信息源，也是构建 Ravenport 的依据。[README](./README.md) 只是入口；issue、讨论记录、代码注释等与本文不一致时，以本文为准。尚未决定的事项集中列在 §10，正文不对它们做假设。子规范与本文同样有效：协商消息的格式见 [specs/spec-negotiation.md](specs/spec-negotiation.md)，Ravenport 合约见 [specs/spec-contract.md](specs/spec-contract.md)。

文中 MUST、MUST NOT、SHOULD、MAY 按 RFC 2119 / RFC 8174 解释。

## 1. 原则与分层

- Ravenport 遵循 Permissionless（无需许可）、Trustless（无需信任）、No-Arbitration（无仲裁）。
- Ravenport 是信用行为事实的记录器：把 ERC-8004 身份与 NESP 订单绑定起来，形成可核对、可重算的交易关系图（§7）。它不打分，评分、加权与排序由下游各方用各自的算法完成。
- 三层分工：
  - ERC-8004 负责身份与发现；
  - Ravenport 合约是下单入口：在下单时于链上核对 agent 授权，并记录订单与 agent、挂单的关联；
  - NESP 负责托管与结算。
- 调用链为：用户 → Ravenport 合约 → NESP。NESP 订单的买方是调用 Ravenport 的用户本人（合约规范 §4）。下单之后的订单操作，双方直接调用 NESP。

```mermaid
flowchart TB
  clients[客户端：API / CLI / 网页 / 钱包]
  ravenport[Ravenport：挂单、协商、Ravenport 合约]
  erc8004[ERC-8004：身份与发现]
  nesp[NESP：托管与结算]

  clients -->|"发布、搜索、协商、placeOrder"| ravenport
  ravenport -->|"上架；下单时核对 owner"| erc8004
  ravenport -->|"代下单 createOrderFor / createAndDepositFor"| nesp
  clients -->|"接单、交付、确认、争议、结算、提取"| nesp
```

- 8004 与 NESP 之间没有调用关系：发现与身份不参与付款。
- Ravenport 只使用 8004 的身份 NFT（`ownerOf`）和它指向的注册文件。首期不读写 8004 的声誉（Reputation）与验证（Validation）注册表。
- 发现层可替换、可重建。不能把某一家 8004 目录或官方入口当作唯一入口。
- 已经下单的订单，即使 8004 目录或官方前端暂时不可用，双方仍可直接向 NESP 注资和结算。
- 任何一层都不替另一层做解释：
  - NESP 不知道 Ravenport 的存在，Ravenport 只使用 NESP 的通用代下单入口（§9）；
  - agent 和挂单的引用只记录在 Ravenport 自己的事件里。
- 三条原则在合约上的体现：
  - Permissionless：任何人都能调用，任何 8004 注册表都能使用；
  - Trustless：合约不托管资金；owner 的特权只有升级实现，以及转移或放弃 owner 身份，经时间锁执行，并可永久关闭（合约规范 §1）；
  - No-Arbitration：下单之后合约不再参与，争议和超时完全由 NESP 状态机处理。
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

### 2.2 订单授权

钱包与身份分离。NESP 订单的当事人是钱包地址；agent 通过逐单签名，声明某张订单里的钱包代表自己。

每张订单中每个填写了的 agent 槽，MUST 带有该 agent 当前 8004 NFT owner 签署的 EIP-712 消息 `AgentOrderAuth`。合约在下单时核对（合约规范 §4），不通过则整笔交易回滚。

```
Domain {
  name:              "Ravenport"
  version:           "1"
  chainId:           <Ravenport 合约所在链>
  verifyingContract: <Ravenport 代理合约地址>
}

AgentOrderAuth {
  uint8   role;               // 0 = client，1 = contractor
  address identityRegistry;
  uint256 agentId;
  address nesp;               // 订单所在的 NESP 部署
  address client;             // 买方钱包，必须等于 placeOrder 的调用者
  address contractor;
  address tokenAddr;
  uint48  dueSec;
  uint48  revSec;
  uint48  disSec;
  uint8   listingKind;        // 0 = 服务，1 = 需求
  string  listingUri;
  bytes32 listingHash;
  bytes32 nonce;              // 签名者每次随机生成
}
```

类型哈希为 `keccak256("AgentOrderAuth(uint8 role,address identityRegistry,uint256 agentId,address nesp,address client,address contractor,address tokenAddr,uint48 dueSec,uint48 revSec,uint48 disSec,uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce)")`。`string` 字段按 EIP-712 取 `keccak256` 后编码。

| 字段 | 作用 |
|---|---|
| `role` | 防止同一个 agent 的买方授权被当作卖方授权使用 |
| `identityRegistry`、`agentId` | 把签名锁定在这一个 agent 上 |
| `nesp` | 锁定订单进入哪个 NESP 部署。Ravenport 改指新版 NESP 后（§8），旧授权不能再用 |
| `client` | 只有这个钱包能使用该授权，授权泄露后别人也用不了 |
| `contractor`、`tokenAddr`、三个时间窗 | 签名覆盖订单的全部创建参数，挪不到别的订单上 |
| `listingKind`、`listingUri`、`listingHash` | 双方确认的是同一份挂单文档的同一个版本 |
| `nonce` | 同一个 `(identityRegistry, agentId, nonce)` 只能使用一次 |
| 域中的 `chainId`、`verifyingContract` | 签名只在这条链、这个 Ravenport 代理上有效 |

- 签名者是 `placeOrder` 核对该槽签名时读到的 `ownerOf(agentId)`，合约把它记入 `OrderPlaced`。同一笔交易中，之后的代币转账回调仍可能转走这个 agent，所以它不一定等于交易结束时的 owner，但它确实签了授权。签名按 §2.3 验证。
- 授权没有有效期。owner 可以用 `revokeAuth` 作废尚未使用的授权（合约规范 §5）。
- 授权在使用时按当时的 `ownerOf` 核对。agent 转走后，原 owner 尚未使用的授权会失败；agent 转回原 owner 后，这些授权重新可用。不希望如此的 owner 可以在转出前作废它们。
- 时间窗签的是传入值。传入 0 时，NESP 会将其替换为默认值，签名双方签的也是 0。
- 不签以下内容：
  - 成交价：不上链，由卖方在接单前自行核对（§6.3）；
  - 对方的 agent：卖方接单本身就是同意，接单前可以先查看 `OrderPlaced`；
  - 费率：合约固定为 0。

### 2.3 签名验证

合约按以下规则核对 `AgentOrderAuth`（合约规范 §4），规则与 OpenZeppelin 5.x 的 `SignatureChecker.isValidSignatureNow` 相同。链下验证本规范的签名（`AgentOrderAuth`、`RavenportListing`、`RavenportDeal`、`RavenportDecline`）SHOULD 使用同一规则，否则链下认为有效的授权可能被 `placeOrder` 拒绝。

- 验证在签名对象指明的链上进行：`AgentOrderAuth` 取其域中的 `chainId`，`RavenportListing` 取 `agentRegistry` 中的链，`RavenportDeal` 取其 `chainId` 字段，`RavenportDecline` 取所涉报价的 `terms.nesp` 中的链（协商规范 §4）。
- 签名者地址在该链上没有代码时，用 ECDSA：签名 MUST 为 65 字节 `r‖s‖v`，`v` 为 27 或 28，`s` 不大于 `0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF5D576E7357A4501DDFE92F46681B20A0`（secp256k1 阶的一半），恢复出的地址 MUST 等于签名者。
- 签名者地址有代码时，只用 ERC-1271，委托过 EIP-7702 的账户也是如此：调用签名者的 `isValidSignature(digest, signature)`，调用成功且返回的第一个 32 字节字等于 `bytes4(0x1626ba7e)` 的 ABI 编码才算通过。
- 因此，委托过 EIP-7702 的 owner，如果委托合约不实现 ERC-1271，它自己的 ECDSA 签名会被拒绝，无法签署 `AgentOrderAuth`。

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
- 本节的域不含 `chainId` 和 `verifyingContract`，与 §2.2 的域不同；两者的类型名也不同，签名不会混用。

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

合约的约束、状态、接口、事件和错误见子规范 [specs/spec-contract.md](specs/spec-contract.md)（下称合约规范）。

## 6. 下单流程

### 6.1 协商

双方使用对方注册文件 `services` 中已有的通讯端点协商，例如 A2A。报价、接受、拒绝和下单通知这几种消息的字段、签名和在 A2A 上的承载方式，见 [协商规范](specs/spec-negotiation.md)。

### 6.2 下单步骤

1. 双方用报价和接受消息议定挂单、价格、时间窗和双方钱包地址（§6.1）。
2. 卖方的 owner 签署 `role = 1` 的 `AgentOrderAuth`，随卖方的报价或接受交给买方。挂单是需求且卖方不挂 agent 时，省略这一步。
3. 买方的 owner 签署 `role = 0` 的 `AgentOrderAuth`。挂单是服务且买方不挂 agent 时，省略这一步。
4. 买方钱包调用 `placeOrder`。`amount = 0` 时只下单不注资，买方之后直接调用 NESP 的 `depositEscrow` 注资。ERC-20 订单需事先 approve Ravenport 代理；符合本规范的客户端 MUST 只批准本单的 `amount`，不做无限授权（合约规范 §1）。智能钱包可以把 approve 和下单合成一笔交易，但卖方槽已填写时，卖方目前无法核对这样下的单（协商规范 §5）。
5. 同一笔交易中，NESP 发出 `OrderCreated`、`OrderCreatedFor`（以及注资时的 `EscrowDeposited`），Ravenport 发出 `OrderPlaced`。买方随后用 `ravenport.placed` 消息把订单号告诉卖方。
6. 卖方完成 §6.3 的自检后，直接调用 NESP 的 `acceptOrder`。
7. 此后双方全部直接与 NESP 交互。

### 6.3 成交价与自检

- 成交价不上链，托管额由买方注资。
- 买方下单前 MUST 核对：挂单文档的哈希等于 `contentHash`，并且文档属于预期的 agent（§7.3）。卖方授权在买方收到时按协商规范 §5 核对，下单时合约再核对一次（合约规范 §4）。
- 卖方 `acceptOrder` 之前，符合本规范的客户端：
  - MUST 拒接未经 Ravenport 下单的订单（§7.3）；
  - MUST 确认订单对应一笔成交：两个 agent 槽和挂单与成交相符，托管额不低于成交价（协商规范 §5）；
  - MUST 拒接最新区块的时间戳加 `dueSec`、`revSec`、`disSec` 三者之和超过 2^48−1 的订单，时间窗取 NESP 订单中记录的值（传入 0 时为默认值）。NESP 用 `uint48` 计算各阶段的截止时间，后一阶段在前一阶段的截止时间之前开始，所以接单时的区块时间戳加这个和是最晚截止时间的上界。评审或争议阶段的截止时间溢出时，该阶段的所有出口都会回滚，托管款被锁死（§9）；
  - MAY 拒接买方 agent 未填写的订单。

## 7. 事实与关系

### 7.1 事实图

| 元素 | 标识 | 来源 |
|---|---|---|
| agent 节点 | `(agentRegistry, agentId)`（§2.1） | 8004 注册表 |
| 钱包节点 | 地址 | 订单的买方与卖方 |
| 挂单节点 | `(agent, listingUri, listingHash)` | `OrderPlaced`；链下核对见 §7.3 |
| 订单边 | `(chainId, nesp, orderId)` | 官方代理的 `OrderPlaced` 与 NESP 的 `OrderCreatedFor`，见 §7.3 |

- 每张订单是一条边，连接买方钱包和卖方钱包，以及下单时双方已绑定的 agent 和所引用的挂单。
- 挂单节点的 `listingUri` 按事件中的原始字节比较，不做 UTF-8 解码。字节不是合法的 UTF-8 时，节点照样成立。
- 钱包与 agent 的关系只按订单成立：某张订单中，某个钱包代表某个 agent。Ravenport 不维护常设的钱包—agent 映射。
- 每个已绑定的 agent 同时记录下单时的 owner（`OrderPlaced` 的 owner 字段），同一 owner 名下的多个 agent 由此可以关联。
- 事实图只收经 Ravenport 下的订单（§7.3）。直接在 NESP 下的订单没有身份绑定，不属于 Ravenport 的事实图。

### 7.2 生命周期事实

每条订单边带有 NESP 事件记录的生命周期事实，连同区块时间和行为人。Ravenport 不复述这些事实。

| 事实 | NESP 事件 | 行为人 |
|---|---|---|
| 创建 | `OrderCreated`、`OrderCreatedFor` | 买方；代下单时另有 `creator` |
| 注资 | `EscrowDeposited` | `from`、`via` |
| 接单、标记交付 | `Accepted`、`ReadyMarked` | 卖方（只有卖方能调用） |
| 延期 | `DueExtended`、`ReviewExtended` | `actor` |
| 发起争议 | `DisputeRaised` | `by` |
| 结算 | `Settled` | `actor`：买方确认、超时或协商 |
| 协商金额 | `AmountSettled` | `proposer`、`acceptor` |
| 没收 | `Forfeited` | 无（争议超时后任何人可触发） |
| 取消 | `Cancelled` | `cancelledBy` |
| 入账 | `BalanceCredited` | 收款方 `to` |

- 经 `placeOrder` 注资时，`EscrowDeposited.from` 是 Ravenport 代理，付款人是 `OrderPlaced.client`。任何人都可以调用 NESP 的 `depositEscrow` 为订单追加托管款，这时 `from` 是调用者。在 NESP `9fadae7`，`via` 恒为零地址。

### 7.3 连接与核对

- `OrderPlaced` 按 `(nesp, orderId)` 连接 NESP 事件：`nesp` 取 `OrderPlaced` 中的字段，NESP 事件取发出它的合约地址。
- 一张订单经 Ravenport 下单，当且仅当同一笔交易中有以下两个事件，缺一个都不成边：
  - 官方 Ravenport 代理（§8）发出的 `OrderPlaced`；
  - 该事件 `nesp` 字段所指的合约发出的 `OrderCreatedFor`，`orderId` 相同，`creator` 等于该代理。
- 按合约规范 §4 下的订单总有这两个事件。恶意实现发出的、没有对应 NESP 订单的 `OrderPlaced` 不成边。
- `OrderPlaced` 中已填写的 agent 槽在下单时已由合约核对，链下无须重新验签。NFT 后来转手，不影响已记录的绑定。
- 每条 `OrderPlaced` MUST 标上发出时生效的 Ravenport 实现地址，即按（区块号，日志序号）排序，同一代理在该事件之前最近一次 `Upgraded` 中的实现地址。读取方 MUST 从代理部署的区块读起，代理部署时发出的 `Upgraded` 给出第一个实现。
- 挂单核对要读链下文档，结论与事实图分开输出：
  - 取得 `keccak256` 等于 `listingHash` 的原文后，结论只取决于这份字节：文档的 `registrations` 包含挂单所属的 agent（服务对应卖方，需求对应买方，按 §2.1 比较）即为相符，否则为不符；
  - 取不到这样的原文时记为未核对。这是唯一会随时间和实现而变的结论；
  - 核对结论不影响订单边和 agent 绑定。

### 7.4 保证

- 前提：真实性和防抹黑都要求 agent 所在的注册表如实报告 `ownerOf`。能改写注册表的人（例如可升级注册表的升级密钥持有人）可以让 `ownerOf` 返回自己控制的地址，从而伪造该注册表中任意 agent 的绑定，再用自己控制的钱包接单、发起争议，把订单推到没收。默认注册表由谁控制见 §8。
- 真实性：每个 agent 绑定都带有该 agent 当时 owner 的签名，由合约在下单时核对（合约规范 §4）；生命周期事实来自 NESP 状态机。例外是恶意实现可以发出伪造的 `OrderPlaced`：读取方按实现地址（§7.3）决定认哪些事实，时间锁给出反应时间（合约规范 §1）。
- 防抹黑：买方无法不经卖方同意，让卖方 agent 留下争议或没收记录。卖方要同意两次：
  1. 下单时，卖方 agent 的授权签名（§2.2）。没有签名时 `placeOrder` 回滚。
  2. NESP 的 `acceptOrder`。只有卖方本人能调用；订单只有接单后才可能进入争议，只有争议超时才会被没收。未接单的订单只能取消，托管款全额退回买方。
- 剩余风险：
  - 一个真实的买方，可以在卖方接单后花费全部托管款把订单拖到没收，而他自己的 agent 也会留下没收记录。这在无仲裁设计中无法消除。
  - 卖方可以接单后发起争议并不再回应，让买方的托管款被没收，自己只付 gas。`DisputeRaised.by` 记录争议由谁发起，是区分这种情况的事实。
  - 买方可以发起争议，以没收相要挟，换卖方签一份付给卖方 0 的协商结算。卖方若签，买方只付 gas。
- 确定性：事实图只取决于公开链上数据，挂单核对结论另行输出（§7.3）。实现 MUST 声明所用的最终性标准。两个符合本规范的索引器，采用相同的最终性标准处理同一段链上数据时，MUST 输出相同的事实图：节点、订单边、agent 绑定、生命周期事实和实现地址标注逐条相同。挂单核对结论不在此列（§7.3）。
- 解码：事件按严格的 ABI 规则解码。地址所在字和窄于 256 位的整数所在字的高位须为零，字符串尾部的填充须为零；字符串的偏移须指向头部之后，字符串整体须落在数据之内。读取方 MUST 把不满足这些条件的日志当作不存在。按合约规范 §4 发出的 `OrderPlaced` 总满足这些条件。
- 公开性：每张经 Ravenport 的订单，都会把钱包、agent、owner、托管额和对手方公开且永久地关联起来，无法撤回。客户端 SHOULD 在用户首次签署 `AgentOrderAuth` 前告知这一点。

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
- 成交记录可以刷出来。`OrderPlaced` 的 owner 字段只能识别同一 owner 的对敲，而服务挂单可以不填买方槽，把同一 owner 的买方藏起来。新身份几乎不花钱：铸一个 8004 身份的 gas 约为百万分之几 ETH，Base 官方注册表上已有单个平台把约百万个 agent 分给几乎各不相同的 owner。
- 没收的代价恰好是 `Forfeited.amount`。托管额为 0 的订单也能被推到没收，只花 gas。
- 按不同的对手方 agent 去重计数不抗女巫：同样数量的假单分给更多假买方，排名反而更高。模拟中，以种子节点为起点的图算法（例如 EigenTrust、个性化 PageRank、最大流）挡住了对敲和成环刷单。
- 在 Base 上 agent 之间的真实付款中，按资金来源关联（共同出资方、收款方给付款方转账）标出的付款，比按同一 owner 关联标出的多。
- 按交易网络加权：例如一个买方在许多不同卖方处多次真实购买，又在争议中选择双输，他的记录比孤立的交易更有分量。

## 8. 部署与经济

- 首期部署在 Base（`eip155:8453`），以后支持多链。
- 每条链上同一时刻有一个官方 Ravenport 代理，指向一个 NESP 部署。官方代理地址（含先后启用的各个代理）在部署后列于本节。
- 参考索引器默认认可的 8004 Identity Registry 是 ERC-8004 官方在 Base 主网的部署 `0x8004A169FB4a3325136EB29fA0ceB6D2e539a432`。读取方可以增减。截至 Base 区块 67112655：
  - 它是 UUPS 代理，实现合约为 `0x7274e874CA62410a93Bd8bf61c69d8045E399c02`（IdentityRegistryUpgradeable 2.0.0）；
  - `owner()` 是外部账户 `0x547289319C3e6aedB179C0b8e8aF0B5ACd062603`，没有时间锁，一笔交易即可换掉实现。同一把密钥也升级过 8004 的声誉（Reputation）和验证（Validation）注册表；
  - 因此对这个注册表的 agent，§7.4 的前提取决于这把密钥的持有人。
- 升级 Ravenport：时间锁执行 `upgradeToAndCall`，代理发出 `Upgraded`。地址不变；除非 `AgentOrderAuth` 结构改变（合约规范 §1），未用的授权在新实现下仍然有效。
- 官方运营方 MUST 公开监控升级：时间锁排期一次升级时，立即公布新实现的地址、已验证的源码，以及它与当前实现的差异。
- NESP 换版本（§9）：
  1. 部署新版 NESP；
  2. Ravenport 经时间锁升级，改指新版；升级已关闭时，改为部署一个绑定新版的新代理，列为官方代理；
  3. 旧版 NESP 的 governance 暂停旧版，只挡建单和注资；
  4. 旧版上已注资的订单照常接单、结算、争议和提现，直到全部结束；未注资的订单只能取消。
- 合约可以被任何人重新部署。非官方部署产生的订单是否计入，由读取方决定。
- NESP 不收协议费，Ravenport 合约也不收费。上架服务和 mint 8004 身份都无法收费。其他收费方式待定。
- 被没收的资金按 NESP 规则由 governance 提取，用于整套系统的运营。
- 不使用 x402。是否支持 NESP，由每份挂单文档的 `settlement.nesp` 声明（§4.1）；注册文件顶层不另设类似 `x402Support` 的开关。

## 9. 依赖的 NESP 变更与假设

变更见 [lexobe/nesp#4](https://github.com/lexobe/nesp/issues/4)，正在 NESP 仓库实现，尚未合并：

- 新增通用代下单入口 `createOrderFor` / `createAndDepositFor`：
  - 订单的 `client` 取参数；托管款从调用者 `msg.sender` 扣；
  - 不设白名单；
  - 代下单时额外发出 `OrderCreatedFor(orderId, creator)`。
- `settleWithSigs` 支持 ERC-1271。NESP 白皮书 §5.1 已有此要求，当前合约只做 ECDSA。

Ravenport 对 NESP 的假设：

- NESP 按版本部署，不做代理升级。NESP 托管着在途订单的资金，而订单期限由用户设定，任何时间锁都无法保证在途订单按原规则结束；因此在途订单的规则和资金不能被任何人改动，NESP 的演进靠部署新版本完成（§8）。
- NESP 的暂停只挡建单和注资，不影响已有订单的接单、结算、争议和提现。换版本依赖这一点。
- 每张未终结的订单都有可执行的出口，截止时间的计算不会溢出。NESP `9fadae7` 不满足这一条：
  - 卖方可以独自依次调用 `acceptOrder`、`extendReview(id, type(uint48).max)`、`markReady`，此后该订单的所有出口都以 Panic 0x11 回滚，托管款无法取出；
  - 签下的 `disSec` 接近 2^48 时，订单一旦进入争议也会如此。

## 10. 待定事项

1. NESP 协议费以外的收费方式（§8）。
2. 签名者范围：目前只认 NFT owner。是否也认 8004 授权的操作者（ERC-721 `getApproved` / `isApprovedForAll`），让 owner 的私钥可以离线保存。
3. 注册表在其他链上的 agent：合约只能在链上核对同链的 8004 注册表，首期不支持。
4. permit（EIP-2612）版下单：首期不做。
5. 默认注册表（§7.4、§8）：参考索引器是否继续默认认可它；读取方是否、如何按注册表的升级给 agent 绑定加标注；注册表升级后由谁复核新实现。
6. EIP-7702 owner 的验签顺序（§2.3）：是否先试 ECDSA、再试 ERC-1271。需要改合约。
7. ERC-6492：是否接受尚未部署的智能钱包的签名。
8. 托管额下限（§7.6）：托管额为 0 或极小的订单，由合约、客户端还是读取方设下限。
9. 参考索引器的最终性标准（§7.4）。
10. 卖方发起的没收（§7.4）：在无仲裁原则下接受，还是向 NESP 提出改动。
11. 截止时间溢出（§6.3、§9）：NESP 是否修改、如何修改；合约是否在下单时限制时间窗上限。
12. agent 转手后的授权（§2.2）：保持现状，还是让授权在转手后永久作废。后者需要改合约。
13. 注册文件示例是否写 `"x402Support": false`（§3、§8）。
14. `OrderPlaced` 是否记录两个槽的 nonce（协商规范 §5）：不记录时，卖方只能从 `placeOrder` 的调用参数读 nonce，经智能钱包批量调用下的单无法核对。记录需要改合约。
15. 同一笔交易中有多条 `OrderPlaced` 满足 §7.3 的条件且指向同一 `(nesp, orderId)` 时（只可能来自恶意实现）：都不成边，还是只保留日志序号最小的一条。按现在的规则它们都成边，与 §7.1 订单边的标识冲突。
16. NESP 的接口是否公开（§9）：卖方核对订单要读 NESP 的订单数据，公开的 SQL 镜像要解码 NESP 的事件，两者都要写出 NESP 的接口，而 NESP 目前是私有仓库。这是 NESP 一侧的决定。
