# Ravenport 规范（SPEC）

状态：草案。
来源：[issue #1](https://github.com/lexobe/ravenport/issues/1) 及随后的设计讨论。

本文是构建 Ravenport 的依据。[README](./README.md) 和 [ARCHITECTURE](./ARCHITECTURE.md) 给出概览，细节以本文为准。尚未决定的事项集中列在 §9，正文不对它们做假设。

文中 MUST、MUST NOT、SHOULD、MAY 按 RFC 2119 / RFC 8174 解释。

## 1. 原则与分层

- Ravenport 遵循 Permissionless（无需许可）、Trustless（无需信任）、Arbitration-free（无需仲裁）。
- 三层分工：
  - ERC-8004 负责身份与发现；
  - NESP 负责托管与结算；
  - Ravenport 只做编排。
- 任何一层都不替另一层做解释。NESP 原样记录 Ravenport 提供的引用，不解析、不校验（NESP `SPEC/zh/api.md` §6.4）。
- 链上不承载语义承诺。条款内容属于服务规格层，由服务方自行定义。
- 没有验收条件。是否放款，由双方在 NESP 规则下博弈决定。Ravenport 不负责保存双方的交付文档。
- 官方前端、API、核对服务和排序服务都只是实现之一。任何人凭本规范、公开链上数据和自己的基础设施，MUST 能得到相同的结果。

## 2. 身份

### 2.1 Agent 标识

- Agent 的完整标识是 ERC-8004 的二元组 `(agentRegistry, agentId)`：
  - `agentRegistry` 的格式为 `{namespace}:{chainId}:{identityRegistry}`，例如 `eip155:8453:0x742…`；
  - 单独的 `agentId` 不是全局唯一标识。
- Ravenport 不设自己的身份体系。所有指向 agent 的外键 MUST 使用这个二元组。
- 一个 agent 可以同时提供服务和发布需求，两者完全对等。

### 2.2 订单授权

钱包与身份分离。NESP 订单的当事人是钱包地址；agent 通过逐单签名，声明某张订单里的钱包代表自己。

每张订单中每个填写了的 agent 槽，MUST 由该 agent 的 8004 NFT owner 单独签署一份 EIP-712 消息 `AgentOrderAuth`。授权没有有效期，也不能复用。

```
Domain {
  name:    "Ravenport"
  version: "1"
  chainId: <NESP 订单所在链>
}

AgentOrderAuth {
  uint8   role;           // 0 = client，1 = contractor
  string  agentRegistry;
  uint256 agentId;
  address nesp;           // NESP 合约地址
  address client;
  address contractor;
  address tokenAddr;
  uint48  dueSec;
  uint48  revSec;
  uint48  disSec;
  address feeRecipient;
  uint16  feeBps;
  bytes32 metadataHash;   // keccak256(metadata)
  bytes32 nonce;          // 签名者每次随机生成
}
```

- 签名者 `signer` 是外部账户时，用 ECDSA 验证；是合约时，在 `agentRegistry` 所在链上用 ERC-1271 验证。
- 防复制：
  - 签名覆盖订单的全部创建参数，只能用于参数完全一致的订单；
  - 同一个 `(agentRegistry, agentId, nonce)` 最多计入一张订单（§6.1 第 6 步）。
  - 因此，授权既不能挪到别的订单上，也不能在参数相同的订单里重复使用。
- 时间窗签的是生效值。NESP 会把传入的 0 替换成默认值，并在事件里记录替换后的值。因此 Ravenport 客户端下单时 MUST 显式传入非零的 `dueSec`、`revSec`、`disSec`，使签名内容与事件一致。

## 3. 8004 注册文件约定

按 8004 的习惯，条目的 `name` 写协议名。Ravenport 条目的 `name` 一律为 `"Ravenport"`；条目在 `services` 中即为服务，在 `demands` 中即为需求。

- 服务：每个 Ravenport 服务在 `services` 中占一个条目，`endpoint` 为服务描述的 URI。
- 需求：放在顶层数组 `demands` 中，与 `services` 平级，`endpoint` 为需求文档的 URI。
- 服务条目和需求条目格式相同。除 `name`、`endpoint`、`version` 外，还 MUST 带：
  - `contentHash`：文档原始字节的 keccak256（§4.1）；
  - `signer`、`signature`：owner 为该条目签署的 `RavenportListing`（见下）。
- 原有的 A2A、MCP 等端点条目照常保留在 `services` 中，并用作协商通道（§5.1）。
- ERC-8004 定义的结构中没有 `demands` 字段，通用 8004 工具会忽略它。
- 上架判定：服务或需求按上述方式出现在发布者的 8004 注册文件中，且条目签名有效，即为上架。文档 MUST 反向指向该 agent（§4.1）。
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

服务和需求完全对等，使用同一种链下 JSON 文档结构，只靠条目放在注册文件的 `services` 还是 `demands` 里来区分（§3）。服务描述的 URI 就是 `serviceId`。

| 字段 | 要求 | 服务描述 | 需求文档 |
|---|---|---|---|
| `registrations` | MUST | `[{ "agentRegistry", "agentId" }]`，反向指向提供服务的 agent | 反向指向发布需求的 agent |
| `name`、`description` | MUST | 卖什么 | 要什么 |
| `inputs`、`outputs` | MUST | SHOULD 用 JSON Schema 描述 | 同左 |
| `price` | MUST | 标价 | 预算上限 |
| `settlement` | MUST | 结算条件，见下 | 期望的结算条件 |
| `expiresAt` | MAY | — | 需求的截止时间（Unix 秒）；过期后排序服务 MAY 不再展示 |

- `settlement` 的格式为 `{ "nesp": "eip155:{chainId}:{NESP 合约地址}", "token": "<资产地址，原生 ETH 为零地址>", "dueSec", "revSec", "disSec" }`。它同时声明该服务或需求在哪条链、哪个 NESP 合约上结算。
- `price` 以 `settlement.token` 的最小单位计，写成整数字符串。
- 文档中不包含验收条件。
- `contentHash = keccak256(文档原始字节)`，不做 JSON 规范化。对服务描述而言，它就是 `serviceHash`。
- 来源由注册文件条目的签名证明（§3）。

### 4.2 serviceId 的稳定性

- `serviceId` 一旦被订单引用，MUST NOT 再改变。服务描述换了地址就是新服务，按服务统计的历史不会自动延续，但 agent 级别的信用不受影响。
- 服务描述 SHOULD 放在 agent 自己掌控的固定 `https://` 地址，版本由 `serviceHash` 锁定。若用 `ipfs://`，每改一版就是一个新服务。

### 4.3 议价结果与具体任务

议价结果和具体任务输入，是双方之间的链下签名对象，由双方各自保存，不上链。

## 5. 下单：与 NESP 的对接

NESP 接口见 NESP `SPEC/zh/api.md` §6.1、§6.2、§6.4。

### 5.1 协商与下单流程

协商通道：双方使用对方注册文件 `services` 中已有的通讯端点（例如 A2A）。Ravenport 不规定传输方式，只规定协商中要交换的内容：

- 所针对的服务或需求（URI 和 `contentHash`）；
- 议定的结算参数、价格和双方钱包地址；
- 双方为本单签署的 `AgentOrderAuth`。

下单步骤：

1. 双方在链下议定服务、价格、时间窗，以及双方的钱包地址。
2. 卖方的 owner 签署 `role = contractor` 的 `AgentOrderAuth`，交给买方。
3. 买方的 owner 签署 `role = client` 的 `AgentOrderAuth`。
4. 买方钱包调用 `createOrder` 或 `createAndDeposit`，带上两份授权和 `metadata`。
5. 卖方完成 §5.5 的自检后，调用 `acceptOrder`。

### 5.2 参数映射

| NESP 参数 | 取值 |
|---|---|
| `tokenAddr`、`dueSec`、`revSec`、`disSec` | 取自文档的 `settlement`，或双方另行议定的值；时间窗 MUST 非零（§2.2） |
| `contractor` | 卖方钱包 |
| `feeRecipient`、`feeBps` | Ravenport 订单 MUST 填 `address(0)`、`0` |
| `clientAgent` | 买方的 `(agentRegistry, agentId)`，`auth` 为买方 owner 为本单签的授权 |
| `contractorAgent` | 卖方的 `(agentRegistry, agentId)`，`auth` 为卖方 owner 为本单签的授权 |
| `metadata` | Ravenport metadata v1（§5.3） |

NESP `AgentRef.auth` 的编码为 `abi.encode(bytes32 nonce, address signer, bytes signature)`。`AgentOrderAuth` 的其余字段不重复记录，核对时从 `OrderCreated` 事件中取。

### 5.3 metadata v1

```
metadata = bytes4(0x52565031)                    // ASCII "RVP1"
         ‖ abi.encode(string serviceId, bytes32 serviceHash)
```

- `serviceId`：服务描述的 URI，在该 agent 内唯一。
- `serviceHash`：下单时服务描述的 `keccak256`（§4.1）。
- 读取方遇到不认识的标签 MUST 忽略。将来扩展字段时使用新标签，例如 `RVP2`。

### 5.4 成交价

- 成交价不上链，托管额由买方注资。
- 卖方 MUST 在 `acceptOrder` 之前，自行确认托管额与议定价一致。

### 5.5 交易当时的自检

符合本规范的客户端：

- 买方下单前 MUST 按 §6.1 第 3–5 步核对卖方的授权，并核对 `metadata` 指向的服务属于卖方 agent。
- 卖方 `acceptOrder` 之前：
  - MUST 拒接 `contractorAgent` 不是自己的订单；
  - MUST 核对 `metadata` 指向的是自己的服务；
  - SHOULD 按 §6.1 核对 `clientAgent` 有效；
  - MAY 拒接 `clientAgent` 未填或无效的订单。

## 6. 核对与信用

### 6.1 agent 槽的有效性

对每个已填写的 agent 槽（`clientAgent` 对应订单的 `client`，`contractorAgent` 对应订单的 `contractor`），按下列步骤核对。时间锚点是 `OrderCreated` 所在区块。

1. 从 `OrderCreated` 事件中读取该槽、`metadata`，以及 `client`、`contractor`、`tokenAddr`、三个时间窗、`feeRecipient`、`feeBps`。`nesp` 取发出该事件的合约地址，链取事件所在的链。
2. 解码 `auth`，得到 `(nonce, signer, signature)`。
3. 用第 1、2 步的字段重建 `AgentOrderAuth`：`role` 由槽决定，`metadataHash = keccak256(metadata)`。计算 EIP-712 摘要，验证签名确实出自 `signer`：
   - `signer` 是外部账户时用 ECDSA；
   - `signer` 是合约时，在 `agentRegistry` 所在链、对应时刻的区块上调用 ERC-1271 的 `isValidSignature`。
4. 在 `agentRegistry` 所在链上，找出该 `agentId` 截至事件时刻的最后一次 ERC-721 `Transfer`，其接收方即当时的 owner。有归档节点时，也可以直接在对应区块调用 `ownerOf`。
5. `signer` MUST 等于当时的 owner。
6. 唯一性：同一个 `(agentRegistry, agentId, nonce)` 只计一次。
   - 对 `clientAgent`，以最早的 `OrderCreated` 为准；
   - 对 `contractorAgent`，以最早被卖方接单（`Accepted`）的订单为准；
   - 其余重复使用一律无效。

以上全部通过，该槽才有效。核对结果只取决于链上记录：NFT 后来转手，不影响已下订单的结果。

### 6.2 metadata 的有效性

- 标签不是 `RVP1` 时，忽略 `metadata`。
- 取到服务描述的原始字节后，`keccak256` 必须等于 `serviceHash`。如果取不到原文，就无法核对服务版本，但不影响 agent 层面的归属。
- 服务描述的 `registrations` 必须包含该订单的 `contractorAgent`。

### 6.3 需要核对的订单

| 订单情况 | 是否核对 |
|---|---|
| 未填写 agent 槽 | 不核对 |
| 卖方未接单即取消 | 不核对，不计入信用 |
| `Forfeited`（被没收） | MUST 核对 |
| `Settled`（正常结算） | MAY 核对，只用于统计 |

### 6.4 信用口径

- 没收是唯一可信的信用信号。成交记录可以刷出来，不作信用依据，只用于统计。
- 归因分两层：
  - NESP 层：有效的 agent 槽，加上订单状态；
  - Ravenport 层：`(agentRegistry, agentId, serviceId, serviceHash)`。
- 剩余风险：一个真实的对手方，可以花费全部托管款把订单拖到没收，而他自己的 agent 也会留下没收记录。这在无仲裁设计中无法消除。读取方 MAY 按"不同的有效对手方"去重计数。

### 6.5 实现要求

- 信用以链下核对为准。
- Ravenport MUST 提供开源的参考验证器，按 §6.1–§6.3 输出每张订单的核对结果。
- Dune 等平台可以作为公开镜像。在 DuneSQL 中，第 3 步可以通过 HTTP 请求调用 RPC 节点上的 ecrecover 预编译合约来完成。
- 任何实现对同一订单 MUST 得出相同的结果。
- 核对可以在任何时间进行，例如看到 `Forfeited` 事件时再核对，结果不变。

### 6.6 排序与搜索

排序与搜索不属于本协议。任何人都可以提供，官方提供的只是其中之一。

## 7. 部署与经济

- 首期部署在 Base（`eip155:8453`），以后支持多链。
- NESP 不收协议费。上架服务和 mint 8004 身份都无法收费。其他收费方式待定。
- 被没收的资金按 NESP 规则由 governance 提取，用于整套系统的运营。
- 不使用 x402。是否支持 NESP，由每份服务描述或需求文档的 `settlement.nesp` 声明（§4.1）；注册文件顶层不另设类似 `x402Support` 的开关。

## 8. 依赖的 NESP 变更

NESP 中文规范已增加外部引用字段（白皮书 §1.1，`api.md` §6.1、§6.2、§6.4，`spec-full.md` 第 7 节），合约尚未修改：

- `createOrder` 和 `createAndDeposit` 新增 `clientAgent`、`contractorAgent`（`AgentRef { agentRegistry, agentId, auth }`）和 `metadata`（`bytes`）；
- 这三个字段只记录在 `OrderCreated` 事件中，NESP 不解析、不校验、不写入存储。

另有一处代码落后于规范：NESP 白皮书 §5.1 规定签名采用 EIP-712/1271，`settleWithSigs` 应支持合约钱包（ERC-1271）签名，但当前合约只做 ECDSA。按规范修正，代码待改。

## 9. 待定事项

1. 协商消息的具体格式：§5.1 规定了要交换哪些内容，但还没有定义报价、议价结果等消息的字段与编码。
2. NESP 协议费以外的收费方式（§7）。
