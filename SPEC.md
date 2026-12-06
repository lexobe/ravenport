# Ravenport 规范（SPEC）

状态：草案。
来源：[issue #1](https://github.com/lexobe/ravenport/issues/1)、[issue #2](https://github.com/lexobe/ravenport/issues/2) 及随后的设计讨论。

本文是 Ravenport 唯一可信的信息源，也是构建 Ravenport 的依据。[README](./README.md) 只是入口；issue、讨论记录、代码注释等与本文不一致时，以本文为准。尚未决定的事项集中列在 §10，正文不对它们做假设。

文中 MUST、MUST NOT、SHOULD、MAY 按 RFC 2119 / RFC 8174 解释。

## 1. 原则与分层

- Ravenport 遵循 Permissionless（无需许可）、Trustless（无需信任）、Arbitration-free（无需仲裁）。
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
- 发现层可替换、可重建。不能把某一家 8004 目录或官方入口当作唯一入口。
- 已经下单的订单，即使 8004 目录或官方前端暂时不可用，双方仍可直接向 NESP 注资和结算。
- 任何一层都不替另一层做解释：
  - NESP 不知道 Ravenport 的存在，Ravenport 只使用 NESP 的通用代下单入口（§9）；
  - agent 和挂单的引用只记录在 Ravenport 自己的事件里。
- 三条原则在合约上的体现：
  - Permissionless：任何人都能调用，任何 8004 注册表都能使用；
  - Trustless：合约没有管理员、不可升级、不托管资金；
  - Arbitration-free：下单之后合约不再参与，争议和超时完全由 NESP 状态机处理。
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
  verifyingContract: <Ravenport 合约地址>
}

AgentOrderAuth {
  uint8   role;               // 0 = client，1 = contractor
  address identityRegistry;
  uint256 agentId;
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

类型哈希为 `keccak256("AgentOrderAuth(uint8 role,address identityRegistry,uint256 agentId,address client,address contractor,address tokenAddr,uint48 dueSec,uint48 revSec,uint48 disSec,uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce)")`。`string` 字段按 EIP-712 取 `keccak256` 后编码。

各字段的作用：

| 字段 | 作用 |
|---|---|
| `role` | 防止同一个 agent 的买方授权被当作卖方授权使用 |
| `identityRegistry`、`agentId` | 把签名锁定在这一个 agent 上 |
| `client` | 只有这个钱包能使用该授权，授权泄露后别人也用不了 |
| `contractor`、`tokenAddr`、三个时间窗 | 签名覆盖订单的全部创建参数，挪不到别的订单上 |
| `listingKind`、`listingUri`、`listingHash` | 双方确认的是同一份挂单文档的同一个版本 |
| `nonce` | 同一个 `(identityRegistry, agentId, nonce)` 只能使用一次 |
| 域中的 `chainId`、`verifyingContract` | 签名只在这条链、这个 Ravenport 部署上有效；部署又绑定唯一的 NESP（§5.1） |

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
- ERC-8004 定义的结构中没有 `demands` 字段，通用 8004 工具会忽略它。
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
- `contentHash = keccak256(文档原始字节)`，不做 JSON 规范化。
- 来源由注册文件条目的签名证明（§3）。

### 4.2 挂单地址的稳定性

- 挂单的 URI 一旦被订单引用，MUST NOT 再改指别的挂单。服务换了地址就是新服务，按挂单统计的历史不会自动延续，但 agent 级别的信用不受影响。
- 挂单文档 SHOULD 放在 agent 自己掌控的固定 `https://` 地址，版本由 `contentHash` 锁定。若用 `ipfs://`，每改一版就是一个新挂单。

### 4.3 议价结果与具体任务

议价结果和具体任务输入，是双方之间的链下签名对象，由双方各自保存，不上链。

## 5. Ravenport 合约

### 5.1 约束

- 没有管理员，不可升级，不可暂停，不收费；没有 `receive()`，也没有资金清扫函数。
- 每次部署在构造时绑定一个 NESP 合约地址，只在同一条链上工作。
- 每笔交易结束后，合约 MUST NOT 持有任何资金。误转入合约的代币无法取回。
- 唯一的可变存储是 `usedNonce`，其余信息只通过事件发出。
- 入口 MUST 加重入锁。nonce MUST 在任何资金转移之前标记。

### 5.2 状态与常量

| 名称 | 类型 | 说明 |
|---|---|---|
| `nesp` | `immutable` | 绑定的 NESP 合约地址 |
| EIP-712 域 | 构造时确定 | 见 §2.2 |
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
   - 用 `client = msg.sender`、本次的 `order` 和 `listing`、该槽的 `nonce` 与对应的 `role`，重建 `AgentOrderAuth` 并计算 EIP-712 摘要；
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

说明：

- `ownerOf` 和 `isValidSignature` 都是只读调用。代币转账可能回调本合约，由重入锁挡住。
- 买方固定为调用者，Ravenport 不支持替他人下单。NESP 的代下单入口允许指定任意买方，Ravenport 不开放这一能力。
- 下单之后的接单、交付、确认、争议、协商结算和提现，双方 MUST 直接调用 NESP。经 Ravenport 转发时，NESP 看到的调用者会是 Ravenport，身份不对。

### 5.5 revokeAuth

```solidity
function revokeAuth(address identityRegistry, uint256 agentId, bytes32 nonce) external;
```

- 调用者 MUST 是该 agent 当前的 owner，否则回滚 `ErrNotAgentOwner`。
- nonce 已用过时回滚 `ErrNonceUsed`；否则标记为已用，并发出 `AuthRevoked`。
- 用途：议价没谈成时，卖方可以作废已经交出去的授权。即使不作废，买方拿它也只能下一张卖方不接的单，不影响信用（§7.3）。

### 5.6 只读函数

| 函数 | 用途 |
|---|---|
| `nesp()` | 绑定的 NESP 地址 |
| `usedNonce(identityRegistry, agentId, nonce)` | 授权是否已用或已撤销 |
| `authDigest(AgentOrderAuth)` | 返回待签摘要，供 agent 与签名工具对照 |
| `eip712Domain()` | ERC-5267，钱包据此显示签名域 |

### 5.7 事件

```solidity
event OrderPlaced(
    uint256 indexed orderId,
    uint256 indexed clientAgentId,
    uint256 indexed contractorAgentId,
    address client,
    address contractor,
    address clientRegistry,       // 零地址 = 未填
    address contractorRegistry,
    uint8   listingKind,
    string  listingUri,
    bytes32 listingHash
);

event AuthRevoked(address indexed identityRegistry, uint256 indexed agentId, bytes32 nonce);
```

- `agentId` 可能为 0。判断一个槽是否已填写，看对应的注册表地址是否为零地址。
- 代币和时间窗不重复记录，同一笔交易中 NESP 的 `OrderCreated` 已有这些字段。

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

协商通道：双方使用对方注册文件 `services` 中已有的通讯端点（例如 A2A）。Ravenport 不规定传输方式，只规定协商中要交换的内容：

- 所针对的挂单（`kind`、URI 和 `contentHash`）；
- 议定的结算参数、价格和双方钱包地址；
- 双方为本单签署的 `AgentOrderAuth`。

### 6.2 下单步骤

1. 双方在链下议定挂单、价格、时间窗和双方钱包地址。
2. 卖方的 owner 签署 `role = 1` 的 `AgentOrderAuth`，交给买方。挂单是需求且卖方不挂 agent 时，省略这一步。
3. 买方的 owner 签署 `role = 0` 的 `AgentOrderAuth`。挂单是服务且买方不挂 agent 时，省略这一步。
4. 买方钱包调用 `placeOrder`。ERC-20 订单需事先 approve Ravenport 合约；智能钱包可以把 approve 和下单合成一笔交易。
5. 同一笔交易中，NESP 发出 `OrderCreated`、`OrderCreatedFor`（以及注资时的 `EscrowDeposited`），Ravenport 发出 `OrderPlaced`。
6. 卖方完成 §6.3 的自检后，直接调用 NESP 的 `acceptOrder`。
7. 此后双方全部直接与 NESP 交互。

`amount = 0` 时，买方之后直接调用 NESP 的 `depositEscrow` 注资。

### 6.3 成交价与自检

- 成交价不上链，托管额由买方注资。
- 买方下单前 MUST 核对：挂单文档的哈希等于 `contentHash`，并且文档属于预期的 agent（§7.2）。agent 授权由合约核对，买方无须再在链下验签。
- 卖方 `acceptOrder` 之前，符合本规范的客户端：
  - MUST 拒接没有对应 `OrderPlaced` 的订单（以官方部署为准，§8）；
  - MUST 核对 `OrderPlaced` 中卖方的 agent 是自己（卖方槽已填写时），且挂单正是协商的那一份；
  - MUST 确认托管额与议定价一致；
  - MAY 拒接买方 agent 未填写的订单。

## 7. 核对与信用

### 7.1 订单归属

- 一张订单属于 Ravenport，当且仅当官方 Ravenport 部署发出了带有该 `orderId` 的 `OrderPlaced`（§8）。
- `OrderPlaced` 中已填写的 agent 槽，在下单时已由合约核对，链下无须重新验签。
- 核对结果只取决于链上记录：NFT 后来转手，不影响已下订单的归属。

### 7.2 挂单核对

- 取得挂单文档的原始字节后，`keccak256` MUST 等于 `listingHash`。取不到原文时，无法核对挂单版本，但不影响 agent 层面的归属。
- 文档的 `registrations` MUST 包含挂单所属的 agent：服务对应 `OrderPlaced` 的卖方 agent，需求对应买方 agent。
- 不满足时，该订单仍计入 agent 层面，但不计入该挂单的统计。

### 7.3 统计范围

信用统计和排序 MUST 只计入卖方已在 NESP 调用 `acceptOrder` 的订单，即 NESP 发出过 `Accepted` 的订单。

| 订单情况 | 信用 | 统计 |
|---|---|---|
| 没有 `OrderPlaced`（直接在 NESP 下的单） | 不计 | 不计 |
| 卖方未接单 | 不计 | 不计 |
| 接单后被没收（`Forfeited`） | 计入，记在两个已填写的 agent 上 | 计 |
| 接单后正常结算（`Settled`）或取消 | 不计 | MAY 统计 |

防抹黑：买方无法不经卖方同意让卖方留下没收记录。卖方要同意两次：

1. 下单时，卖方 agent 的授权签名（§2.2）。没有签名时 `placeOrder` 回滚。
2. NESP 的 `acceptOrder`。只有卖方本人能调用；订单只有接单后才可能进入争议，只有争议超时才会被没收。未接单的订单只能取消，托管款全额退回买方。

### 7.4 信用口径

- 没收是唯一可信的信用信号。成交记录可以刷出来，不作信用依据，只用于统计。
- 归因分两层：
  - agent 层：`OrderPlaced` 中已填写的 agent，加上 NESP 订单状态；
  - 挂单层：`(agent, listingUri, listingHash)`，须先通过 §7.2 的核对。
- 剩余风险：一个真实的对手方，可以在卖方接单后花费全部托管款把订单拖到没收，而他自己的 agent 也会留下没收记录。这在无仲裁设计中无法消除。读取方 MAY 按"不同的对手方 agent"去重计数。

### 7.5 实现要求

- 信用 = NESP 的 `Forfeited` 按 `orderId` 连接官方 Ravenport 部署的 `OrderPlaced`，并满足 §7.3。
- Ravenport MUST 提供开源的参考索引器，按 §7.1–§7.4 输出每张订单的归属与统计结果。
- Dune 等平台可以作为公开镜像，用纯 SQL 即可实现，无须调用外部服务。
- 任何实现对同一订单 MUST 得出相同的结果。
- 读取方自行决定认哪些 Ravenport 部署和哪些 8004 注册表。
- 前端或索引器展示的订单视图，只是 NESP 状态与 Ravenport 事件的只读投影，MUST NOT 当作第二份账本。

### 7.6 排序与搜索

排序与搜索不属于本协议。任何人都可以提供，官方提供的只是其中之一。

## 8. 部署与经济

- 首期部署在 Base（`eip155:8453`），以后支持多链。
- 每条链上，每个 NESP 部署对应一个官方 Ravenport 部署。官方部署地址在部署后列于本节。
- 合约不可升级。需要修改时部署新合约，EIP-712 域的 `version` 改为 `"2"`；读取方把新旧部署合并统计。
- 合约可以被任何人重新部署。非官方部署产生的订单是否计入，由读取方决定。
- NESP 不收协议费，Ravenport 合约也不收费。上架服务和 mint 8004 身份都无法收费。其他收费方式待定。
- 被没收的资金按 NESP 规则由 governance 提取，用于整套系统的运营。
- 不使用 x402。是否支持 NESP，由每份挂单文档的 `settlement.nesp` 声明（§4.1）；注册文件顶层不另设类似 `x402Support` 的开关。

## 9. 依赖的 NESP 变更

见 [lexobe/nesp#4](https://github.com/lexobe/nesp/issues/4)，合约与规范尚未修改：

- 新增通用代下单入口 `createOrderFor` / `createAndDepositFor`：
  - 订单的 `client` 取参数；托管款从调用者 `msg.sender` 扣；
  - 不设白名单；
  - 代下单时额外发出 `OrderCreatedFor(orderId, creator)`。
- `settleWithSigs` 支持 ERC-1271。NESP 白皮书 §5.1 已有此要求，当前合约只做 ECDSA。

原先在 NESP 订单中增加外部引用字段的方案（[lexobe/nesp#3](https://github.com/lexobe/nesp/pull/3)）已撤回。

## 10. 待定事项

1. 协商消息的具体格式：§6.1 规定了要交换哪些内容，但还没有定义报价、议价结果等消息的字段与编码。
2. NESP 协议费以外的收费方式（§8）。
3. 签名者范围：目前只认 NFT owner。是否也认 8004 授权的操作者（ERC-721 `getApproved` / `isApprovedForAll`），让 owner 的私钥可以离线保存。
4. 注册表在其他链上的 agent：合约只能在链上核对同链的 8004 注册表，首期不支持。
5. permit（EIP-2612）版下单：首期不做。
