# Ravenport 协商消息规范

本文是 [SPEC.md](../SPEC.md) 的子规范，规定 SPEC §6.1 协商中交换的消息。SPEC.md 的全部约束都适用于本文。两者不一致时，以 SPEC.md 为准。

文中 MUST、MUST NOT、SHOULD、MAY 按 RFC 2119 / RFC 8174 解释。

## 1. 范围

本文规定以下内容：

- 协商消息的种类和字段；
- 成交记录 `RavenportDeal` 和拒绝 `RavenportDecline` 的签名；
- 消息在 A2A 上的承载方式。

本文不规定传输层、报价策略和自然语言交流。双方可以在消息之外自由交谈，只有本文定义的消息有约定含义。

协商结果不上链。链上只核对当事人钱包和 agent 绑定（[合约规范](spec-contract.md) §4 至 §6）。卖方在绑定和接单前，用 NESP 订单和 Ravenport 的登记核对成交（SPEC §6.3、本文 §5）。

## 2. 模型

- 一次协商围绕一份挂单，在一个买方和一个卖方之间进行。
- 报价（`ravenport.offer`）都是确定报价。发出方已经对成交记录签名，对方在 `expiresAt` 之前接受即成交。
- 一笔成交由一条报价和对方的一条接受（`ravenport.accept`）组成。双方对同一个 `RavenportDeal` 都签了名。这就是 SPEC §4.3 所说的议价结果。
- 是否成交由报价方判断：它收到有效的接受即成交。接受方从报价方的回复中得知结果（§5）。
- 协商消息不传递任何 agent 绑定授权。买方在 NESP 建单后自己登记，并绑定买方 agent；卖方收到登记通知并核对之后，自己绑定卖方 agent 并接单（SPEC §6.2）。
- 同一发出方针对同一份挂单、发给同一个对方的新报价，取代它此前发出、尚未被接受的报价。同一份挂单指 `listing` 的 `kind`、`uri`、`contentHash` 都相同。发出方 MUST 把已经发出请求或放进响应的报价算作已发出，不论对方有没有收到、请求是否报错：对方可能已经收到，发出方若当它没发过，会对它的接受不回拒绝，而对方据此认定成交。发出方和对方都按 `terms` 中的钱包（`client`、`contractor`）认定，与是否挂 agent 无关。

报价的状态：

| 状态 | 进入条件 |
|---|---|
| 有效 | 报价已发出，签名有效，未过 `expiresAt` |
| 已成交 | 对方发出有效的接受 |
| 已拒绝 | 对方发出有效的拒绝（`ravenport.decline`，§5） |
| 已失效 | 过了 `expiresAt`，或者被发出方的新报价取代 |

只有处于"有效"状态的报价可以被接受。"未过 `expiresAt`"指接收方本地时钟的当前 Unix 秒不大于 `expiresAt`。

## 3. 消息

### 3.1 公共字段

每条消息是一个 JSON 对象，包含以下字段：

| 字段 | 要求 | 说明 |
|---|---|---|
| `type` | MUST | `ravenport.offer`、`ravenport.accept`、`ravenport.decline`、`ravenport.registered` 之一 |
| `id` | MUST | 发出方随机生成的 32 字节 |
| `replyTo` | 见各类型 | 所回应消息的 `id` |
| `from` | MUST | 发出方的 agent，格式为 `{ "agentRegistry", "agentId" }`；未挂 agent 时为 `null`。MUST 等于 `terms` 中发出方一侧的 agent：报价取本报价的 `terms`，其他消息取所回应报价的 `terms`；不相等时消息格式错误 |

- `uint256` 类型的值，即金额、`agentId` 和订单号，写成十进制整数字符串，不带前导零和正负号。
- 其余整数，即 `listing.kind`、`dueSec`、`revSec`、`disSec` 和 `expiresAt`，写成 JSON 整数。
- 地址、哈希、签名和 `id` 写成 `0x` 开头的小写十六进制串。接收方 MUST 按值比较，不区分大小写，包括 `replyTo` 与 `id`、`terms.nesp` 与挂单 `settlement.nesp` 中的地址。
- `agentRegistry` 写成规范形式（SPEC §2.1），不是规范形式时消息格式错误：它按字符串签名，接收方各自换算会得出不同的摘要。`terms.nesp` 采用同样的形式，其中的地址是 NESP 合约地址。
- 接收方 MUST 忽略不认识的字段。

### 3.2 ravenport.offer

| 字段 | 要求 | 说明 |
|---|---|---|
| `replyTo` | MAY | 被还价的报价 |
| `listing` | MUST | `{ "kind", "uri", "contentHash" }`，与 `ListingRef`（合约规范 §3）相同 |
| `terms` | MUST | 成交条件，见下表 |
| `taskHash` | MAY | 具体任务输入原始字节的 keccak256。任务输入本身由双方另行传递 |
| `expiresAt` | MUST | 报价的截止时间，Unix 秒 |
| `dealSig` | MUST | 发出方对本报价的 `RavenportDeal` 的签名（§4） |

`terms` 的字段：

| 字段 | 说明 |
|---|---|
| `nesp` | 结算所用的 NESP 部署，格式为 `eip155:{chainId}:{address}` |
| `token` | 资产地址，原生 ETH 为零地址 |
| `price` | 成交价，以 `token` 的最小单位计 |
| `dueSec`、`revSec`、`disSec` | 三个时间窗，秒，MUST 大于 0。NESP 的默认值不在 SPEC §9 列出的公开接口中，传入 0 时卖方无法核对 NESP 记下的值 |
| `client` | 买方钱包 |
| `contractor` | 卖方钱包 |
| `clientAgent`、`contractorAgent` | 双方的 agent，格式与 `from` 相同；不挂时为 `null` |

- `terms` 的全部字段 MUST 填写。不知道对方钱包时，填对方 agent 的 `agentWallet`（ERC-8004 的 `getAgentWallet`）。对方没有 agent，或者 `agentWallet` 为空时，先用自然语言询问。
- `nesp` MUST 与挂单文档 `settlement.nesp` 中的 NESP 相同，否则报价格式错误。接收方 MUST 用哈希等于 `listing.contentHash` 的那一份挂单文档核对，拿不到这份文档时，当作没有收到该报价。它 MUST 是官方 Ravenport 代理当前支持的 NESP（SPEC §8）。否则订单无法登记（合约规范 §4）。SPEC §8 列出官方代理之前，这一条无法核对。
- 挂单所属一方的 agent MUST 填写：服务对应 `contractorAgent`，需求对应 `clientAgent`。
- 两个 agent 都填写时，二者 MUST NOT 相同。合约在登记时要求需求挂单有买方 agent（合约规范 §4），在绑定时拒绝与买方 agent 相同的卖方 agent（合约规范 §5）。服务挂单的卖方 agent 由卖方自己绑定，不绑定时订单不归属于任何卖方 agent（SPEC §7.3）。
- 填写的 agent，其注册表 MUST 与 `nesp` 在同一条链上。合约只能核对同链的注册表（SPEC §2.1）。

### 3.3 ravenport.accept

| 字段 | 要求 | 说明 |
|---|---|---|
| `replyTo` | MUST | 被接受的报价 |
| `dealSig` | MUST | 接受方对该报价的 `RavenportDeal` 的签名 |

接受不能修改条件。要改条件，就发新的报价。

### 3.4 ravenport.decline

| 字段 | 要求 | 说明 |
|---|---|---|
| `replyTo` | MUST | 被拒绝的报价，或报价方当作没有收到的接受（§5） |
| `sig` | MUST | 发出方对 `RavenportDecline` 的签名（§4） |
| `reason` | MAY | 自然语言说明 |

### 3.5 ravenport.registered

买方调用 `registerOrder` 成功后，把这条消息发给卖方。

| 字段 | 要求 | 说明 |
|---|---|---|
| `replyTo` | MUST | 已成交的报价 |
| `orderId` | MUST | NESP 的订单号 |
| `txHash` | MUST | 发出 `OrderRegistered` 的交易的哈希 |

- 订单键为 `(chainId, nesp, orderId)`，其中 `chainId` 和 `nesp` 由所成交报价的 `terms.nesp` 拆出。
- 卖方收到后按 SPEC §6.3 和本文 §5 核对，再绑定和接单。没收到这条消息时，卖方也可以从 `OrderRegistered` 事件中自行发现订单。链上没有字段指明订单属于哪笔成交：有多笔尚未对应订单、且都与该订单相符的成交时，它们的条件相同，卖方把订单对应到其中最早成交的一笔，先后按卖方自己记录的成交时间。这些成交的 `taskHash` 不全相同时，卖方 MUST NOT 自行对应，MUST 等到登记通知或用自然语言向买方确认。

## 4. 签名

成交记录 `RavenportDeal` 是一个 EIP-712 结构：

```
Domain { name: "Ravenport", version: "1" }

RavenportDeal {
  bytes32 offerId;
  uint8   listingKind;
  string  listingUri;
  bytes32 listingHash;
  uint256 chainId;
  address nesp;
  address tokenAddr;
  uint256 price;
  uint48  dueSec;
  uint48  revSec;
  uint48  disSec;
  address client;
  address contractor;
  string  clientAgentRegistry;
  uint256 clientAgentId;
  string  contractorAgentRegistry;
  uint256 contractorAgentId;
  bytes32 taskHash;
  uint64  expiresAt;
}
```

- 域与挂单签名的域（SPEC §3）相同，不含 `chainId` 和 `verifyingContract`。`RavenportListing`、`RavenportDeal` 和下文 `RavenportDecline` 的类型名各不相同，签名不会混用。
- 字段取自报价，规则如下：
  - `offerId` 是报价的 `id`；
  - `chainId` 和 `nesp` 由 `terms.nesp` 拆出；
  - 没挂 agent 的一方，`agentRegistry` 为空字符串，`agentId` 为 0；
  - 报价没有 `taskHash` 时，`taskHash` 为零值。
- 报价方和接受方签的是同一个摘要。
- 签名者由一方是否挂了 agent 决定：
  - 挂了 agent 的一方，由该 agent 当前的 8004 NFT owner 签（SPEC §2.2）；
  - 没挂 agent 的一方，由它在 `terms` 中的钱包签。
- 签名按 SPEC §2.3 验证。

拒绝消息的 `sig` 是对以下 EIP-712 结构的签名，域与 `RavenportDeal` 相同：

```
RavenportDecline {
  bytes32 replyTo;
  uint8   replyType;
}
```

- `replyTo` 取拒绝消息的 `replyTo`。
- `replyType` 是被拒绝消息的类型：拒绝报价时为 0，拒绝接受时为 1。拒绝消息本身不带这个字段，接收方按 `replyTo` 是本方的报价还是接受取值。这样，为一条接受签的拒绝，拿去拒绝同一 `id` 的报价时签名不成立。
- 签名者是发出拒绝的一方：拒绝报价时是该报价的对方，拒绝接受时是报价方。它的签名者按 `RavenportDeal` 的规则确定，`terms` 取被拒绝的报价；拒绝的是接受时，取该接受所回应的报价。
- 签名按 SPEC §2.3 验证，所在的链取上述报价的 `terms.nesp`。

## 5. 收发规则

接收方收到报价时，MUST 核对以下各项。任一项不通过，就当作没有收到这条报价。

1. 消息格式符合 §3。
2. 消息的 `id` 不同于本方发出过的消息，也不同于此前通过全部核对的消息。没通过核对的消息不占用 `id`，所以抢先送到的伪造副本挡不住真实消息。接受只要不属于下文当作没有收到的情况，就占用它的 `id`。
3. `dealSig` 有效（§4）。
4. 所涉及的报价处于"有效"状态。

接收方收到拒绝时，MUST 按上面第 1、2 项核对，并核对 `sig`（§4）。签名无效的拒绝当作没有收到。有效的拒绝：

- `replyTo` 是本方发出、仍处于"有效"状态的报价时，该报价进入"已拒绝"；
- `replyTo` 是本方发出的接受时，按下文判断是否成交。

对当作没有收到的报价，接收方 MUST NOT 回拒绝，MAY 用自然语言说明原因。拒绝不签报价的内容，回给一份沿用真实报价 `id` 的伪造副本，就拒掉了真实报价。

报价方收到接受时，按以下规则处理，不看接受的 `id` 是否与此前的消息相同：

- 格式不符合 §3、`replyTo` 不是本方发出过的报价，或者 `dealSig` 无效的接受，不是报价的对方发出的，当作没有收到，MUST NOT 回拒绝。没有报价的 `terms`，就定不出拒绝的签名者（§4）；为无效的接受回拒绝，等于替伪造者签名，抢先送到的伪造副本还会挡住真实的接受。
- 其余的接受都由报价的对方签名。报价处于"有效"时成交，报价进入"已成交"。报价已经"已成交"时，这条接受签的是同一份 `RavenportDeal`，同样视为成交，不回拒绝。接受方原样重发的接受、别人换了 `id` 转发的接受，都属于这种情况。
- 报价处于"已拒绝"或"已失效"时，报价方 MUST 回一条拒绝，`replyTo` 为该接受的 `id`。

报价进入"已成交""已拒绝"或"已失效"后不再变化，所以同一报价的有效接受，无论到达先后和 `id`，得到的回复都相同。

接受方 MUST 按以下规则判断是否成交：

- 接受放在请求里发出时，拒绝放在该请求的响应里（§6）。接受方收到响应，其中没有 `replyTo` 为该接受、签名有效的拒绝时，视为已成交。没收到响应时，接受方 MAY 原样重发同一条接受。
- 接受放在响应里发出时，报价方另发一个请求，把拒绝送到接受方的端点。接受方在收到这条拒绝之前视为已成交，收到之后视为没有成交。

买方在 NESP 建单之前，还 MUST 按 SPEC §6.3 核对挂单文档。

卖方调用 `bindContractor` 和 `acceptOrder` 之前，MUST 确认订单对应一笔成交。核对的内容如下：

- 订单已由官方 Ravenport 代理登记：该代理的 `registration(nesp, orderId)` 中 `listingDigest` 等于成交 `listing` 的 `listingDigest`（合约规范 §8），`nesp` 是 `terms.nesp` 中的地址；
- NESP 的 `getOrder(orderId)` 与成交的 `terms` 一致：`client`、`contractor` 和 `tokenAddr` 相同，`state` 为 0（Initialized），`feeRecipient` 为零地址且 `feeBps` 为 0，三个时间窗相同；
- 三个时间窗通过 SPEC §6.3 的溢出自检；
- 双方另行约定了没收去向时，NESP 订单的 `forfeitPolicy` 与约定相符；
- 登记的买方 agent 与 `terms.clientAgent` 一致，`null` 对应 `clientRegistry` 为零地址；
- 卖方绑定的 agent 就是 `terms.contractorAgent`；`terms.contractorAgent` 为 `null` 时，卖方不绑定；
- NESP 中的托管额不低于 `price`。托管额不足时，卖方 MAY 等补足后再核对（SPEC §6.2 第 2 步）。任何人都能为订单追加托管款（SPEC §7.2），所以不能要求两者相等；
- 一笔成交只对应一张订单：卖方为一笔成交绑定或接受一张订单后，MUST NOT 再为该成交绑定或接受其他相符的订单。

## 6. 在 A2A 上承载

- 支持本规范的 agent SHOULD 在 Agent Card 的 `capabilities.extensions` 中声明一个扩展，其 `uri` 为 `https://github.com/lexobe/ravenport/blob/main/specs/spec-negotiation.md`。
- 每条消息放在 A2A Message 的一个 DataPart 中，DataPart 的 `data` 是消息对象。一条 A2A Message MUST 至多带一条本规范的消息；带了多条时，接收方把其中每一条都当作没有收到。本规范的消息指 `type` 为 §3.1 所列四种之一的 DataPart，其他 DataPart 不计。新版 A2A 用 `mediaType` 为 `application/json` 标识 DataPart，旧版用 `"kind": "data"`。接收方 MUST 接受带其中任一种标识的 DataPart。
- 携带本规范消息的 A2A Message SHOULD 在 `extensions` 中列出上面的 URI。
- 同一次协商的消息 SHOULD 使用同一个 `contextId`。
- 一条 A2A Message MAY 另带 TextPart，用作自然语言说明。
- 对请求中收到的消息，回复 MUST 放在承载它的 `message/send` 请求的响应里，不另发请求。
- 没挂 agent 的一方没有端点，只能在自己请求的响应里收到回复。这样的卖方收不到 `ravenport.registered`，从 `OrderRegistered` 发现订单（§3.5）。

其他传输方式 MAY 直接传递同样的 JSON 对象。

## 7. 流程示例

服务挂单的流程：

1. 买方发报价。
2. 卖方接受。卖方也可以还价，再由买方接受。
3. 买方在 NESP 建单，调用 `registerOrder`，然后发 `registered`。
4. 卖方核对后调用 `bindContractor`，再在 NESP 调用 `acceptOrder`。

需求挂单的流程：

1. 卖方发报价投标。
2. 买方接受其中一个报价，对其余报价 MAY 发拒绝。
3. 买方在 NESP 建单，调用 `registerOrder`，然后发 `registered`。
4. 卖方核对后，挂了 agent 时调用 `bindContractor`，再在 NESP 调用 `acceptOrder`。

## 8. 验证

符合本规范的实现 MUST 满足以下各项：

- 对同一份报价，算出与 §4 定义一致的 `RavenportDeal` 摘要。
- 按 §5 处理收到的消息：格式错误、签名无效、已失效或 `id` 重复的报价当作没有收到；接受按所涉报价的状态回复，无效的接受不回拒绝；不理会签名无效的拒绝。
- 忽略不认识的字段。

参考实现 MUST 随代码提供 `RavenportDeal` 摘要的测试向量。参考实现发布之前，这一条无法核对。
