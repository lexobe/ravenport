# Ravenport 规范（SPEC）

状态：草案。来源：[issue #1](https://github.com/lexobe/ravenport/issues/1)、[issue #2](https://github.com/lexobe/ravenport/issues/2) 及随后的设计讨论。

本文是 Ravenport 唯一可信的信息源，也是构建 Ravenport 的依据。[README](./README.md) 只是入口；issue、讨论记录、代码注释等与本文不一致时，以本文为准。尚未决定的事项集中列在 §10，正文不对它们做假设。协商消息的格式见子规范 [specs/spec-negotiation.md](specs/spec-negotiation.md)，它与本文同样有效。

文中 MUST、MUST NOT、SHOULD、MAY 按 RFC 2119 / RFC 8174 解释。

## Scope of the v36 controlled TEST operation

The [Base Sepolia TEST role specification](specs/spec-sepolia-test-roles.md) is authoritative for that operation only. The `placeOrder` flow documented below belongs to the earlier contract interface. The v36 client creates orders at the core and registers the resulting ID separately. This operational reference changes no legacy contract rule.

## 1. 原则与分层

- Ravenport 遵循 Permissionless（无需许可）、Trustless（无需信任）、No-Arbitration（无仲裁）。
- Ravenport 是信用行为事实的记录器：把 ERC-8004 身份与 NESP 订单绑定起来，形成可核对、可重算的交易关系图（§7）。它不打分，评分、加权与排序由下游各方用各自的算法完成。
- 三层分工：
  - ERC-8004 负责身份与发现；
  - Ravenport 合约是下单入口：在下单时于链上核对 agent 授权，并记录订单与 agent、挂单的关联；
  - NESP 负责托管与结算。
- 调用链为：用户 → Ravenport 合约 → NESP。NESP 订单的买方是调用 Ravenport 的用户本人（§5.4）。下单之后的订单操作，双方直接调用 NESP。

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
  - Trustless：合约不托管资金；唯一的特权是升级，经时间锁执行，并可永久关闭（§5.1）；
  - No-Arbitration：下单之后合约不再参与，争议和超时完全由 NESP 状态机处理。
- 链上不承载语义承诺。条款内容属于服务规格层，由服务方自行定义。
- 没有验收条件。是否放款，由双方在 NESP 规则下博弈决定。Ravenport 不负责保存双方的交付文档。
- 官方前端、API、索引服务和排序服务都只是实现之一。任何人凭本规范、公开链上数据和自己的基础设施，MUST 能得到相同的结果。

## 2. 身份

### 2.1 Agent 标识

- Agent 的完整标识是 ERC-8004 的二元组 `(agentRegistry, agentId)`：
  - `agentRegistry` 的格式为 `{namespace}:{chainId}:{identityRegistry}`，例如 `eip155:8453:0x742…`；
  - 单独的 `agentId` 不是全局唯一标识。
- Ravenport 不设自己的身份体系。所有指向 agent 的外键 MUST 使用这个二元组。
- 合约中用同链的注册表地址 `identityRegistry` 加 `agentId` 表示 agent，对应的 `agentRegistry` 为 `eip155:{chainId}:{identityRegistry}`。
- 一个 agent 可以同时提供服务和发布需求，两者完全对等。

### 2.2 订单授权

钱包与身份分离。NESP 订单的当事人是钱包地址；agent 通过逐单签名，声明某张订单里的钱包代表自己。

每张订单中每个填写了的 agent 槽，MUST 带有该 agent 当前 8004 NFT owner 签署的 EIP-712 消息 `AgentOrderAuth`。合约在下单时核对（§5.4），不通过则整笔交易回滚。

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

- 签名者是下单时刻该 agent 的 owner，取自 `ownerOf(agentId)`。owner 是外部账户时用 ECDSA 验证，是合约时用 ERC-1271 验证。
- 授权没有有效期。owner 可以用 `revokeAuth` 作废尚未使用的授权（§5.5）。
- 时间窗签的是传入值。传入 0 时，NESP 会将其替换为默认值，签名双方签的也是 0。
- 不签以下内容：
  - 成交价：不上链，由卖方在接单前自行核对（§6.3）；
  - 对方的 agent：卖方接单本身就是同意，接单前可以先查看 `OrderPlaced`；
  - 费率：合约固定为 0。

## 3. 8004 注册文件约定

按 8004 的习惯，条目的 `name` 写协议名。Ravenport 条目的 `name` 一律为 `"Ravenport"`；条目在 `services` 中即为服务，在 `demands` 中即为需求。

- 服务：每个 Ravenport 服务在 `services` 中占一个条目，`endpoint` 为服务描述的 URI。
- 需求：放在顶层数组 `demands` 中，与 `services` 平级，`endpoint` 为需求文档的 URI。
- 服务条目和需求条目格式相同。除 `name`、`endpoint`、`version` 外，还 MUST 带：
  - `contentHash`：文档原始字节的 keccak256（§4.1）；
  - `signer`、`signature`：owner 为该条目签署的 `RavenportListing`（见下）。
- 原有的 A2A、MCP 等端点条目照常保留在 `services` 中，并用作协商通道（§6.1）。
- ERC-8004 定义的结构中没有 `demands` 字段，也没有条目里的 `contentHash`、`signer`、`signature`，通用 8004 工具会忽略它们。8004 合约只保存注册文件的 URI，不读取也不校验文件内容，这些扩展不影响注册。ERC-8004 仍是草案，Ravenport 按 `type` 为 `…#registration-v1` 的结构解析注册文件，该类型变化时再跟进。
- 上架判定：服务或需求按上述方式出现在发布者的 8004 注册文件中，且条目签名有效，即为上架。文档 MUST 反向指向该 agent（§4.1）。
- 8004 中只放挂单条目（文档指针、哈希与签名），不放能力证明。挂单文档是自我描述，登记本身不能当作已交付或可交付的证据；能力是否成立，由 NESP 的履约与结算记录兜底（§7）。
- agentURI SHOULD 使用 `https://`。这样增删需求时只需改文件，不用发链上交易；若用 `ipfs://` 或 `data:`，每次变更都要调用 `setAgentURI`。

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
- 核对：`signer` MUST 是该 agent 当前的 owner。外部账户用 ECDSA；合约在 `agentRegistry` 所在链上用 ERC-1271。NFT 转手后，新 owner 需重新签署全部条目。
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
  "registrations": [
    { "agentId": 22, "agentRegistry": "eip155:8453:0x742…" }
  ]
}
```

## 4. 市场对象

### 4.1 服务描述与需求文档

服务和需求完全对等，统称挂单，使用同一种链下 JSON 文档结构，只靠条目放在注册文件的 `services` 还是 `demands` 里来区分（§3）。订单通过 `ListingRef`（§5.3）引用挂单：文档的 URI 记为 `listingUri`，`contentHash` 记为 `listingHash`。

| 字段 | 要求 | 服务描述 | 需求文档 |
|---|---|---|---|
| `registrations` | MUST | `[{ "agentRegistry", "agentId" }]`，反向指向提供服务的 agent | 反向指向发布需求的 agent |
| `name`、`description` | MUST | 卖什么 | 要什么 |
| `inputs`、`outputs` | MUST | SHOULD 用 JSON Schema 描述 | 同左 |
| `price` | MUST | 标价 | 预算上限 |
| `settlement` | MUST | 结算条件，见下 | 期望的结算条件 |
| `expiresAt` | MAY | — | 需求的截止时间（Unix 秒）；过期后排序服务 MAY 不再展示 |

- `settlement` 的格式为 `{ "nesp": "eip155:{chainId}:{NESP 合约地址}", "token": "<资产地址，原生 ETH 为零地址>", "dueSec", "revSec", "disSec" }`。它同时声明该挂单在哪条链、哪个 NESP 合约上结算；对应的 Ravenport 部署见 §8。
- `price` 以 `settlement.token` 的最小单位计，写成整数字符串。
- 文档中不包含验收条件。
- `contentHash = keccak256(文档原始字节)`，不做 JSON 规范化。来源由注册文件条目的签名证明（§3）。

### 4.2 挂单地址的稳定性

- 挂单的 URI 一旦被订单引用，MUST NOT 再改指别的挂单。服务换了地址就是新服务，按挂单统计的历史不会自动延续，但 agent 级别的信用不受影响。
- 挂单文档 SHOULD 放在 agent 自己掌控的固定 `https://` 地址，版本由 `contentHash` 锁定。若用 `ipfs://`，每改一版就是一个新挂单。

### 4.3 议价结果与具体任务

议价结果是双方都签了名的 `RavenportDeal`，具体任务输入由其中的 `taskHash` 承诺（协商规范 §4）。两者由双方各自保存，不上链。

## 5. Ravenport 合约

### 5.1 约束

- 部署形式为 UUPS 代理（ERC-1967），实现合约 MUST 在构造时禁用初始化。对外只有代理地址：EIP-712 域的 `verifyingContract`、用户的代币授权、索引器认的都是它。
- owner 的特权只有升级实现（`upgradeToAndCall`），以及转移或放弃 owner 身份（`transferOwnership`、`renounceOwnership`）：
  - owner MUST 是时间锁合约，由多签提议和执行，延迟 MUST 不少于 7 天（与 L2BEAT Stages 对 Stage 1 退出窗口的要求一致）；
  - 时间锁的作用：用户给代理的代币授权在升级后仍然有效，恶意实现还能发出伪造的 `OrderPlaced`。延迟让用户来得及撤销授权，让读取方来得及决定是否认新实现（§7.3）；
  - 没有暂停、收费、资金清扫函数，也没有供 owner 改写 `nesp` 或 `usedNonce` 的函数。
- 首期保留升级。以下条件全部满足后，owner MUST 调用 `renounceOwnership()` 永久关闭升级（owner 变为零地址，此后任何升级都通不过授权检查）：
  - 审计完成；
  - 自上一次执行升级起，连续 6 个月没有再执行升级；
  - 官方运营方已宣布当前绑定的 NESP 版本为长期版本。
- 每次升级 MUST 保持：
  - 已有存储的含义，特别是 `usedNonce`，否则用过的授权可以重放；存储使用 ERC-7201 命名空间布局，命名空间 id 为 `ravenport.storage.Ravenport`；
  - 本节的其余约束；
  - `AgentOrderAuth` 结构改变时，EIP-712 域的 `version` 递增，旧签名随之失效。
- 代理在任一时刻只绑定一个 NESP 部署，只在同一条链上工作。切换 NESP 只能通过一次升级完成（§8）。
- 没有 `receive()`。每笔交易结束后，合约 MUST NOT 持有任何资金。误转入合约的代币无法取回。
- 业务状态只有 `nesp` 和 `usedNonce`，其余信息只通过事件发出。
- `placeOrder` 和 `revokeAuth` MUST 加重入锁。nonce MUST 在合约发起任何资金转移之前标记。

### 5.2 状态与常量

| 名称 | 类型 | 说明 |
|---|---|---|
| `nesp` | 存储 | 当前绑定的 NESP 地址；初始化时写入，只能随升级改变 |
| `owner` | 存储 | 有权升级的地址，即时间锁合约；关闭升级后为零地址 |
| EIP-712 域 | `name`、`version` 写在实现中 | 见 §2.2；`verifyingContract` 为代理地址 |
| `AGENT_ORDER_AUTH_TYPEHASH` | `constant bytes32` | 见 §2.2 |
| `ROLE_CLIENT`、`ROLE_CONTRACTOR` | `constant uint8` | 分别为 0、1 |
| `KIND_SERVICE`、`KIND_DEMAND` | `constant uint8` | 分别为 0、1 |
| `usedNonce` | `mapping(address => mapping(uint256 => mapping(bytes32 => bool)))` | 按 `(identityRegistry, agentId, nonce)` 记录授权是否已用或已撤销 |

### 5.3 数据结构

```solidity
struct OrderParams {
    address contractor;
    address tokenAddr;          // 零地址为 ETH
    uint48  dueSec;
    uint48  revSec;
    uint48  disSec;
}

struct AgentSlot {
    address identityRegistry;   // 同链的 8004 Identity Registry；零地址表示不填
    uint256 agentId;
    bytes32 nonce;
    bytes   signature;          // 该 agent 当前 owner 对 AgentOrderAuth 的签名
}

struct ListingRef {
    uint8   kind;               // 0 = 卖方的服务，1 = 买方的需求
    string  uri;
    bytes32 contentHash;
}
```

- 费率不在参数中。合约调用 NESP 时固定传入 `feeRecipient = address(0)`、`feeBps = 0`。
- 每个槽各自携带注册表地址，合约不写死某一个 8004 注册表。

### 5.4 placeOrder

```solidity
function placeOrder(
    OrderParams calldata order,
    AgentSlot   calldata clientAgent,
    AgentSlot   calldata contractorAgent,
    ListingRef  calldata listing,
    uint256 amount                       // 0 = 只下单不注资
) external payable returns (uint256 orderId);
```

在同一笔交易中依次执行：

1. 检查挂单：
   - `listing.kind` MUST 为 0 或 1，否则回滚 `ErrBadListingKind`；
   - 挂单所属一方的槽 MUST 已填写：服务对应卖方槽，需求对应买方槽，否则回滚 `ErrListingOwnerMissing`；
   - 另一方的槽可以不填。
2. 两个槽都已填写时，二者 MUST NOT 是同一个 agent，否则回滚 `ErrSameAgent`。
3. 对每个已填写的槽依次执行：
   - 调用 `IERC721(identityRegistry).ownerOf(agentId)` 取当前 owner；调用失败时回滚；
   - 用 `client = msg.sender`、当前绑定的 `nesp`、本次的 `order` 和 `listing`、该槽的 `nonce` 与对应的 `role`，重建 `AgentOrderAuth` 并计算 EIP-712 摘要；
   - 用 `SignatureChecker.isValidSignatureNow(owner, digest, signature)` 验证，失败回滚 `ErrBadAuth`；
   - 该 nonce 已用过时回滚 `ErrNonceUsed`；否则标记为已用。
4. 处理资金并调用 NESP，买方固定为 `msg.sender`：
   - `amount = 0`：`msg.value` MUST 为 0；调用 `nesp.createOrderFor`。
   - ETH 订单（`tokenAddr` 为零地址）：`msg.value` MUST 等于 `amount`；调用 `nesp.createAndDepositFor{value: amount}`。
   - ERC-20 订单：`msg.value` MUST 为 0。依次执行：
     1. 从调用者转入 `amount`，实际到账 MUST 恰好为 `amount`；
     2. 只给 NESP 批准 `amount`；
     3. 调用 `nesp.createAndDepositFor`；
     4. 结束时本合约的该代币余额 MUST 回到调用前的值。
   - `msg.value` 不符时回滚 `ErrValueMismatch`；到账或余额不符时回滚 `ErrTransferMismatch`。
5. 发出 `OrderPlaced`（§5.7），返回 NESP 的 `orderId`。

- `ownerOf` 和 `isValidSignature` 都是只读调用。代币转账可能回调本合约，由重入锁挡住。
- 买方固定为调用者，Ravenport 不支持替他人下单。NESP 的代下单入口允许指定任意买方，Ravenport 不开放这一能力。
- 下单之后的接单、交付、确认、争议、协商结算和提现，双方 MUST 直接调用 NESP。经 Ravenport 转发时，NESP 看到的调用者会是 Ravenport，身份不对。

### 5.5 revokeAuth

```solidity
function revokeAuth(address identityRegistry, uint256 agentId, bytes32 nonce) external;
```

- 调用者 MUST 是该 agent 当前的 owner，否则回滚 `ErrNotAgentOwner`。
- nonce 已用过时回滚 `ErrNonceUsed`；否则标记为已用，并发出 `AuthRevoked`。
- 用途：议价没谈成时，卖方可以作废已经交出去的授权。即使不作废，买方拿它也只能下一张卖方不接的单，不会给卖方留下争议或没收记录（§7.4）。

### 5.6 只读函数

| 函数 | 用途 |
|---|---|
| `nesp()` | 当前绑定的 NESP 地址 |
| `owner()` | 有权升级的地址；零地址表示升级已永久关闭 |
| `usedNonce(identityRegistry, agentId, nonce)` | 授权是否已用或已撤销 |
| `authDigest(AgentOrderAuth)` | 返回待签摘要，供 agent 与签名工具对照 |
| `eip712Domain()` | ERC-5267，钱包据此显示签名域 |

### 5.7 事件

```solidity
event OrderPlaced(
    uint256 indexed orderId,
    uint256 indexed clientAgentId,
    uint256 indexed contractorAgentId,
    address nesp,                 // 本单所在的 NESP 部署
    address client,
    address contractor,
    address clientRegistry,       // 零地址 = 未填
    address contractorRegistry,
    address clientOwner,          // 下单时买方 agent 的 owner；未填为零地址
    address contractorOwner,
    uint8   listingKind,
    string  listingUri,
    bytes32 listingHash
);

event AuthRevoked(address indexed identityRegistry, uint256 indexed agentId, bytes32 nonce);
```

- `agentId` 可能为 0。判断一个槽是否已填写，看对应的注册表地址是否为零地址。未填写的槽，事件中的 `agentId` 和 owner MUST 记为 0，不论调用者传入什么。
- `clientOwner`、`contractorOwner` 是合约验签所用的 owner，即下单时刻的 `ownerOf(agentId)`。读取方无须回放 8004 的转移记录，就能关联同一 owner 名下的多个 agent。
- 代币和时间窗不重复记录，同一笔交易中 NESP 的 `OrderCreated` 已有这些字段。
- 不同 NESP 部署的 `orderId` 各自从 1 开始，订单的唯一键是 `(nesp, orderId)`。
- 升级和 owner 变更由标准事件记录：ERC-1967 的 `Upgraded(address indexed implementation)` 与 `OwnershipTransferred`。

### 5.8 错误

| 错误 | 触发条件 |
|---|---|
| `ErrBadListingKind` | `listing.kind` 不是 0 或 1 |
| `ErrListingOwnerMissing` | 挂单所属一方的槽未填写 |
| `ErrSameAgent` | 两个槽是同一个 agent |
| `ErrBadAuth` | 签名不是当前 owner 签的 |
| `ErrNonceUsed` | 授权已用过或已撤销 |
| `ErrNotAgentOwner` | `revokeAuth` 的调用者不是当前 owner |
| `ErrValueMismatch` | `msg.value` 与 `amount` 或币种不符 |
| `ErrTransferMismatch` | 代币实际到账或调用后余额不符 |

## 6. 下单流程

### 6.1 协商

双方使用对方注册文件 `services` 中已有的通讯端点协商，例如 A2A。报价、接受、拒绝和下单通知这几种消息的字段、签名和在 A2A 上的承载方式，见 [协商规范](specs/spec-negotiation.md)。

### 6.2 下单步骤

1. 双方用报价和接受消息议定挂单、价格、时间窗和双方钱包地址（§6.1）。
2. 卖方的 owner 签署 `role = 1` 的 `AgentOrderAuth`，随卖方的报价或接受交给买方。挂单是需求且卖方不挂 agent 时，省略这一步。
3. 买方的 owner 签署 `role = 0` 的 `AgentOrderAuth`。挂单是服务且买方不挂 agent 时，省略这一步。
4. 买方钱包调用 `placeOrder`。`amount = 0` 时只下单不注资，买方之后直接调用 NESP 的 `depositEscrow` 注资。ERC-20 订单需事先 approve Ravenport 代理；符合本规范的客户端 MUST 只批准本单的 `amount`，不做无限授权（§5.1）。智能钱包可以把 approve 和下单合成一笔交易。
5. 同一笔交易中，NESP 发出 `OrderCreated`、`OrderCreatedFor`（以及注资时的 `EscrowDeposited`），Ravenport 发出 `OrderPlaced`。买方随后用 `ravenport.placed` 消息把订单号告诉卖方。
6. 卖方完成 §6.3 的自检后，直接调用 NESP 的 `acceptOrder`。
7. 此后双方全部直接与 NESP 交互。

### 6.3 成交价与自检

- 成交价不上链，托管额由买方注资。
- 买方下单前 MUST 核对：挂单文档的哈希等于 `contentHash`，并且文档属于预期的 agent（§7.3）。agent 授权由合约核对，买方无须再在链下验签。
- 卖方 `acceptOrder` 之前，符合本规范的客户端：
  - MUST 拒接没有对应 `OrderPlaced` 的订单（以官方代理为准，§8）；
  - MUST 核对 `OrderPlaced` 中卖方的 agent 是自己（卖方槽已填写时），且挂单正是协商的那一份；
  - MUST 确认订单对应一笔成交，托管额等于成交价（协商规范 §5）；
  - MAY 拒接买方 agent 未填写的订单。

## 7. 事实与关系

### 7.1 事实图

| 元素 | 标识 | 来源 |
|---|---|---|
| agent 节点 | `(agentRegistry, agentId)`（§2.1） | 8004 注册表 |
| 钱包节点 | 地址 | 订单的买方与卖方 |
| 挂单节点 | `(agent, listingUri, listingHash)` | `OrderPlaced`；链下核对见 §7.3 |
| 订单边 | `(chainId, nesp, orderId)` | 官方代理的 `OrderPlaced`，连接 NESP 的 `OrderCreated` |

- 每张订单是一条边，连接买方钱包和卖方钱包，以及下单时双方已绑定的 agent 和所引用的挂单。
- 钱包与 agent 的关系只按订单成立：某张订单中，某个钱包代表某个 agent。Ravenport 不维护常设的钱包—agent 映射。
- 每个已绑定的 agent 同时记录下单时的 owner（`OrderPlaced` 的 owner 字段），同一 owner 名下的多个 agent 由此可以关联。
- 事实图只收经 Ravenport 下的订单，即官方代理发出过 `OrderPlaced` 的订单（§7.3）。直接在 NESP 下的订单没有身份绑定，不属于 Ravenport 的事实图。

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

### 7.3 连接与核对

- `OrderPlaced` 按 `(nesp, orderId)` 连接 NESP 事件：`nesp` 取 `OrderPlaced` 中的字段，NESP 事件取发出它的合约地址。
- 一张订单经 Ravenport 下单，当且仅当官方 Ravenport 代理发出了对应的 `OrderPlaced`（§8）。
- `OrderPlaced` 中已填写的 agent 槽在下单时已由合约核对，链下无须重新验签。NFT 后来转手，不影响已记录的绑定。
- 每条 `OrderPlaced` MUST 标上发出时生效的 Ravenport 实现地址，按代理的 `Upgraded` 事件确定。
- 挂单核对要读链下文档，结论与事实图分开输出：
  - 取得 `keccak256` 等于 `listingHash` 的原文后，结论只取决于这份字节：文档的 `registrations` 包含挂单所属的 agent（服务对应卖方，需求对应买方）即为相符，否则为不符；
  - 取不到这样的原文时记为未核对。这是唯一会随时间和实现而变的结论；
  - 核对结论不影响订单边和 agent 绑定。

### 7.4 保证

- 真实性：每个 agent 绑定都带有该 agent 当时 owner 的签名，由合约在下单时核对（§5.4）；生命周期事实来自 NESP 状态机。例外是恶意实现可以发出伪造的 `OrderPlaced`：读取方按实现地址（§7.3）决定认哪些事实，时间锁给出反应时间（§5.1）。
- 防抹黑：买方无法不经卖方同意，让卖方 agent 留下争议或没收记录。卖方要同意两次：
  1. 下单时，卖方 agent 的授权签名（§2.2）。没有签名时 `placeOrder` 回滚。
  2. NESP 的 `acceptOrder`。只有卖方本人能调用；订单只有接单后才可能进入争议，只有争议超时才会被没收。未接单的订单只能取消，托管款全额退回买方。
- 剩余风险：一个真实的对手方，可以在卖方接单后花费全部托管款把订单拖到没收，而他自己的 agent 也会留下没收记录。这在无仲裁设计中无法消除。
- 确定性：事实图只取决于公开链上数据，挂单核对结论另行输出（§7.3）。实现 MUST 声明所用的最终性标准；标准相同时，任何实现对同一段链上数据 MUST 得出相同的事实图。
- 公开性：每张经 Ravenport 的订单，都会把钱包、agent、owner、托管额和对手方公开且永久地关联起来，无法撤回。客户端 SHOULD 在用户首次签署 `AgentOrderAuth` 前告知这一点。

### 7.5 参考实现

- Ravenport MUST 提供开源的参考索引器，输出事实图数据集：节点、订单边及其生命周期事实。它不输出分数。
- 参考索引器 SHOULD 公开存档它取得的挂单原文，让别人能复核同样的挂单核对结论。
- Dune 等平台可以作为公开镜像，用纯 SQL 即可实现，无须调用外部服务。
- 读取方自行决定认哪些 Ravenport 实现和哪些 8004 注册表。参考索引器的默认范围见 §8。
- 前端或索引器展示的订单视图，只是 NESP 状态与 Ravenport 事件的只读投影，MUST NOT 当作第二份账本。

### 7.6 下游用法（参考，非规范）

评分、排序与搜索不属于本协议。任何人都可以提供，官方提供的只是其中之一。以下用法仅供参考：

- 只计卖方已接单的订单，可以排除抹黑（§7.4）。
- 成交记录可以刷出来，例如同一 owner 用两个 agent 对敲，可按 `OrderPlaced` 的 owner 字段识别；没收要求接单后双方都付出代价，更难伪造。
- 按不同的对手方 agent 去重计数，削弱单个对手方的影响。
- 按交易网络加权：例如一个买方在许多不同卖方处多次真实购买，又在争议中选择双输，他的记录比孤立的交易更有分量。

## 8. 部署与经济

- 首期部署在 Base（`eip155:8453`），以后支持多链。
- 每条链上同一时刻有一个官方 Ravenport 代理，指向一个 NESP 部署。官方代理地址（含先后启用的各个代理）在部署后列于本节。
- 参考索引器默认认可的 8004 Identity Registry 是 ERC-8004 官方在 Base 主网的部署 `0x8004A169FB4a3325136EB29fA0ceB6D2e539a432`。读取方可以增减。
- 升级 Ravenport：时间锁执行 `upgradeToAndCall`，代理发出 `Upgraded`。地址不变；除非 `AgentOrderAuth` 结构改变（§5.1），未用的授权在新实现下仍然有效。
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

## 10. 待定事项

1. NESP 协议费以外的收费方式（§8）。
2. 签名者范围：目前只认 NFT owner。是否也认 8004 授权的操作者（ERC-721 `getApproved` / `isApprovedForAll`），让 owner 的私钥可以离线保存。
3. 注册表在其他链上的 agent：合约只能在链上核对同链的 8004 注册表，首期不支持。
4. permit（EIP-2612）版下单：首期不做。
