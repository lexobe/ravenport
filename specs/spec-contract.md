# Ravenport 合约规范

本文是 [SPEC.md](../SPEC.md) 的子规范，规定 Ravenport 合约（SPEC §5）。SPEC.md 的全部约束都适用于本文。两者不一致时，以 SPEC.md 为准。

文中 MUST、MUST NOT、SHOULD、MAY 按 RFC 2119 / RFC 8174 解释。

## 1. 约束

- 部署形式为 UUPS 代理（ERC-1967），实现合约 MUST 在构造时禁用初始化。对外只有代理地址：EIP-712 域的 `verifyingContract`、索引器认的都是它。
- owner 的特权只有升级实现（`upgradeToAndCall`），以及转移或放弃 owner 身份（`transferOwnership`、`renounceOwnership`）：
  - owner MUST 是时间锁合约，由多签提议和执行，延迟 MUST 不少于 7 天（与 L2BEAT Stages 对 Stage 1 退出窗口的要求一致）；
  - 时间锁的作用：恶意实现能发出伪造的 `OrderRegistered` 和 `AgentBound`。延迟让读取方来得及决定是否认新实现（SPEC §7.3）；
  - 没有暂停、收费、资金清扫函数，没有注册表白名单，也没有供 owner 改写 `nesp`、`usedNonce` 或登记记录的函数。
- 首期保留升级。审计完成、官方运营方宣布当前支持的 NESP 版本为长期版本，且自上一次执行升级起连续 6 个月没有再执行升级之后，owner MUST 调用 `renounceOwnership()` 永久关闭升级（owner 变为零地址，此后任何升级都通不过授权检查）。
- 每次升级 MUST 保持：
  - 已有存储的含义，特别是 `usedNonce` 和 `registrations`，否则用过的授权可以重放，已登记的订单可以再次登记或绑定。存储使用 ERC-7201 命名空间布局：命名空间 id 为 `ravenport.storage.Ravenport`，根槽位为 `0x7dca00cf40f19622f905bacde35bde907ca43ef04c6c3a573e8e6c2d0828d300`，成员依次为 `nesp`、`usedNonce`、`registrations`。`owner` 存在 OpenZeppelin `OwnableUpgradeable` 自己的命名空间 `openzeppelin.storage.Ownable` 中；
  - `AgentBinding` 结构改变时，EIP-712 域的 `version` 递增，旧签名随之失效。
- 每个新实现 MUST 在时间锁排期之前通过本仓库的全部测试，并满足本节其余约束。
- 从 `placeOrder` 版实现升级到本实现时，`nesp` 和 `usedNonce` 原样保留，`registrations` 接在它们之后。旧实现的 `AgentOrderAuth` 签名在本实现中没有任何代码路径，域的 `version` 也已改为 `"2"`，所以永远不能通过验证。
- 代理在任一时刻只支持一个 NESP 部署，即存储中的 `nesp`，并且只在同一条链上工作。切换 NESP 只能通过一次升级完成（SPEC §8）。
- 订单的键是 `(chainId, nesp, orderId)`。`registerOrder` 和 `bindContractor` 都显式传入 `nesp`，它不等于存储中的 `nesp` 时回滚，所以合约不会把订单对照调用者没有指明的 NESP 来读。
- 合约不持有也不转移资金：没有 `payable` 函数，没有 `receive()`，不调用任何代币。对本合约的任何调用 MUST NOT 改变它持有的 ETH 和代币余额。
- 直接转入的代币，以及经 `selfdestruct` 强行转入的 ETH，会留在合约里。它们无法取回，也不会被任何调用动用。
- 合约发起的外部调用 MUST 都是只读调用（`STATICCALL`）：注册表的 `ownerOf`、NESP 的 `getOrder`，以及 ERC-1271 的 `isValidSignature`。被调用方在这些调用中改不了任何状态，所以合约不设重入锁。
- Ravenport MUST NOT 提供 NESP 的操作入口，包括建单、注资、接单、交付、确认、争议、协商结算和提现。经其他合约转发时，NESP 看到的调用者不是当事人，所以各方直接调用 NESP。
- 业务状态只有 `nesp`、`usedNonce` 和 `registrations`，其余信息只通过事件发出。

## 2. 状态与常量

| 名称 | 类型 | 说明 |
|---|---|---|
| `nesp` | 存储 | 当前支持的 NESP 地址；初始化时写入，只能随升级改变 |
| `usedNonce` | `mapping(address => mapping(uint256 => mapping(bytes32 => bool)))` | 按 `(identityRegistry, agentId, nonce)` 记录授权是否已用或已撤销 |
| `registrations` | `mapping(address => mapping(uint256 => Registration))` | 按 `(nesp, orderId)` 记录登记；`listingDigest` 不为零即已登记 |
| `owner` | 存储 | 有权升级的地址，即时间锁合约；关闭升级后为零地址 |
| EIP-712 域 | `name`、`version` 写在实现中 | 见 §3；`verifyingContract` 为代理地址 |
| `AGENT_BINDING_TYPEHASH` | `constant bytes32` | 见 §3 |
| `ROLE_CLIENT`、`ROLE_CONTRACTOR` | `constant uint8` | 分别为 0、1 |
| `KIND_SERVICE`、`KIND_DEMAND` | `constant uint8` | 分别为 0、1 |

## 3. 数据结构

```solidity
struct AgentSlot {
    address identityRegistry;   // 同链的 8004 Identity Registry；零地址表示不填
    uint256 agentId;
    bytes32 nonce;              // 只在需要签名时使用（§6）
    bytes   signature;          // 该 agent 当前 owner 对 AgentBinding 的签名
}

struct ListingRef {
    uint8   kind;               // 0 = 卖方的服务，1 = 买方的需求
    string  uri;
    bytes32 contentHash;
}

struct Registration {
    bytes32 listingDigest;      // 不为零即已登记
    address clientRegistry;     // 零地址表示登记时没有绑定买方 agent
    bool    contractorBound;
    uint256 clientAgentId;
}
```

- `listingDigest = keccak256(abi.encode(kind, keccak256(bytes(uri)), contentHash))`。
- 每个槽各自携带注册表地址，合约不写死某一个 8004 注册表。
- 参数里没有费率。登记要求 NESP 订单的 `feeRecipient` 为零地址、`feeBps` 为 0（§4）。

agent 绑定的授权（SPEC §2.2）是 EIP-712 结构 `AgentBinding`：

```
Domain {
  name:              "Ravenport"
  version:           "2"
  chainId:           <Ravenport 合约所在链>
  verifyingContract: <Ravenport 代理合约地址>
}

AgentBinding {
  uint8   role;               // 0 = client，1 = contractor
  address identityRegistry;
  uint256 agentId;
  address nesp;               // 订单所在的 NESP 部署
  uint256 orderId;
  address wallet;             // 提交绑定的钱包，即该角色在 NESP 订单中的钱包
  uint8   listingKind;        // 0 = 服务，1 = 需求
  string  listingUri;
  bytes32 listingHash;
  bytes32 nonce;              // 签名者每次随机生成
}
```

- 类型串为 `AgentBinding(uint8 role,address identityRegistry,uint256 agentId,address nesp,uint256 orderId,address wallet,uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce)`。`AGENT_BINDING_TYPEHASH` 是它的 keccak256，即 `0x5403de367ac11412cb285b9f9478ead132ba1c734bdb5f4aff1e75c79ead5c0d`。
- `string` 字段按 EIP-712 取 `keccak256` 后编码。摘要按 EIP-712 由域分隔符和结构哈希算出。

## 4. registerOrder

```solidity
function registerOrder(
    address nesp,
    uint256 orderId,
    AgentSlot  calldata clientAgent,
    ListingRef calldata listing
) external;
```

依次执行：

1. `listing.kind` MUST 为 0 或 1，否则回滚 `ErrBadListingKind`。
2. `nesp` MUST 等于存储中的 `nesp`，否则回滚 `ErrUnsupportedNesp`。然后调用 `getOrder(orderId)` 读订单。
3. 订单的 `client` MUST 等于 `msg.sender`，否则回滚 `ErrNotClient`。NESP 没有创建过的 `orderId` 读出全零，`client` 为零地址，也在这一步回滚。
4. 订单的 `state` MUST 为 0（Initialized），否则回滚 `ErrNotInitialized`。
5. 订单的 `feeRecipient` MUST 为零地址且 `feeBps` MUST 为 0，否则回滚 `ErrFeeNotZero`。
6. 该 `(nesp, orderId)` MUST 尚未登记，否则回滚 `ErrAlreadyRegistered`。
7. 需求挂单（`kind = 1`）的买方槽 MUST 已填写，否则回滚 `ErrListingOwnerMissing`。服务挂单的买方槽可以不填。
8. 写入 `listingDigest`，发出 `OrderRegistered`。买方槽已填写时，再写入 `clientRegistry` 和 `clientAgentId`，并以 `role = 0` 执行绑定（§6）。

- 绑定失败时，整次登记一起回滚。
- 买方固定为调用者，即 NESP 订单记录的买方。Ravenport 不支持替他人登记。
- 买方槽未填写时，其中的 `agentId`、`nonce` 和 `signature` 被忽略。

## 5. bindContractor

```solidity
function bindContractor(
    address nesp,
    uint256 orderId,
    AgentSlot  calldata contractorAgent,
    ListingRef calldata listing
) external;
```

依次执行：

1. `contractorAgent` MUST 已填写，否则回滚 `ErrNoAgent`。
2. `nesp` MUST 等于存储中的 `nesp`，否则回滚 `ErrUnsupportedNesp`。然后调用 `getOrder(orderId)` 读订单。
3. 订单的 `contractor` MUST 等于 `msg.sender`，否则回滚 `ErrNotContractor`。
4. 订单的 `state` MUST 为 0（Initialized），否则回滚 `ErrNotInitialized`。
5. 该 `(nesp, orderId)` MUST 已登记，否则回滚 `ErrNotRegistered`。
6. 传入 `listing` 的 `listingDigest` MUST 等于登记的值，否则回滚 `ErrListingMismatch`。
7. 卖方 MUST 尚未绑定，否则回滚 `ErrAlreadyBound`。
8. `contractorAgent` 的 `(identityRegistry, agentId)` MUST NOT 等于登记的买方 agent，否则回滚 `ErrSameAgent`。
9. 记下卖方已绑定，并以 `role = 1` 执行绑定（§6）。

- 卖方固定为调用者。绑定不是接单：卖方随后自己调用 NESP 的 `acceptOrder`（SPEC §6.2）。
- 接单后订单不再是 Initialized，`registerOrder` 和 `bindContractor` 都在核对状态的一步回滚。因此接单之后无法补登记或补绑定。

## 6. 绑定

`registerOrder` 和 `bindContractor` 对一个已填写的槽依次执行：

1. 调用 `IERC721(identityRegistry).ownerOf(agentId)` 取当前 owner；调用失败时回滚（§10）。
2. owner 等于 `msg.sender` 时，这次调用本身就是 owner 的同意。合约不验签名，不使用 nonce，槽中的 `nonce` 和 `signature` 被忽略。
3. owner 不等于 `msg.sender` 时，合约 MUST 依次执行：
   - 用该槽的 `identityRegistry`、`agentId`、`nonce`，本次的 `role`、`nesp`、`orderId`、`listing`，以及 `wallet = msg.sender`，重建 `AgentBinding` 并计算摘要；
   - 用 `SignatureChecker.isValidSignatureNow(owner, digest, signature)` 验证（规则见 SPEC §2.3），失败回滚 `ErrBadAuth`；
   - 该 nonce 已用过或已撤销时回滚 `ErrNonceUsed`；否则标记为已用。
4. 发出 `AgentBound`。`agentOwner` 是第 1 步读到的 owner，`wallet` 是 `msg.sender`。

## 7. revokeAuth

```solidity
function revokeAuth(address identityRegistry, uint256 agentId, bytes32 nonce) external;
```

- 调用者 MUST 是该 agent 当前的 owner，否则回滚 `ErrNotAgentOwner`。
- nonce 已用过时回滚 `ErrNonceUsed`；否则标记为已用，并发出 `AuthRevoked`。
- 用途：owner 签了 `AgentBinding` 而对方钱包尚未使用时，作废这份签名。签名写明了钱包、订单、角色和挂单，即使不作废，它也只能把这个 agent 绑定到这一张订单的这一个角色上。

## 8. 只读函数

| 函数 | 选择器 | 用途 |
|---|---|---|
| `nesp()` | `0x3e666d95` | 当前支持的 NESP 地址 |
| `owner()` | `0x8da5cb5b` | 有权升级的地址；零地址表示升级已永久关闭 |
| `usedNonce(address,uint256,bytes32)` | `0xf20b0649` | 授权是否已用或已撤销 |
| `registration(address,uint256)` | `0xf0aaebe8` | 按 `(nesp, orderId)` 返回 `Registration`，即 tuple `(bytes32,address,bool,uint256)`；未登记时全零 |
| `listingDigest((uint8,string,bytes32))` | `0x336848e1` | 按 §3 计算 `ListingRef` 的摘要，供卖方对照登记 |
| `bindingDigest((uint8,address,uint256,address,uint256,address,uint8,string,bytes32,bytes32))` | `0x12f42664` | 按 §3 计算 `AgentBinding` 的待签摘要，供 agent 与签名工具对照 |
| `eip712Domain()` | `0x84b0196e` | ERC-5267，钱包据此显示签名域 |

- 写入口的选择器：`registerOrder(address,uint256,(address,uint256,bytes32,bytes),(uint8,string,bytes32))` 为 `0x598a6e7c`，`bindContractor(address,uint256,(address,uint256,bytes32,bytes),(uint8,string,bytes32))` 为 `0x490e5dd3`，`revokeAuth(address,uint256,bytes32)` 为 `0x6ac3ece7`。

## 9. 事件

```solidity
event OrderRegistered(
    uint256 indexed orderId,
    address indexed nesp,         // 订单所在的 NESP 部署
    address indexed client,       // 登记者，即 NESP 订单的买方
    uint8   listingKind,
    string  listingUri,
    bytes32 listingHash
);

event AgentBound(
    uint256 indexed orderId,
    address indexed identityRegistry,
    uint256 indexed agentId,
    address nesp,
    uint8   role,                 // 0 = client，1 = contractor
    address agentOwner,           // 绑定时核对所用的 owner
    address wallet                // 提交绑定的钱包，即该角色在 NESP 订单中的钱包
);

event AuthRevoked(address indexed identityRegistry, uint256 indexed agentId, bytes32 nonce);
```

- 三个事件的 topic0 依次为 `0x3ac1df4dd8ff70ba13def2e7cc17b770ce99fa0152f46df3d53550969aa63d55`、`0x06880aaff17f0860b4ec3ddc243a2585825c561f50986830a84cb231ee0be541`、`0xb0d0a21114b36d3cb73035ee271f660a5834966b4575f6b40ef21e10e16ca79a`。
- 同一代理对每个 `(nesp, orderId)` 至多发出一条 `OrderRegistered`，对每个 `(nesp, orderId, role)` 至多发出一条 `AgentBound`。买方的 `AgentBound` 在同一次 `registerOrder` 中紧跟 `OrderRegistered` 发出；卖方的 `AgentBound` 由之后的 `bindContractor` 发出。未填写的买方槽不发 `AgentBound`。
- `agentOwner` 是 §6 第 1 步读到的 `ownerOf(agentId)`。同一笔交易中之后的调用（例如智能钱包的批量调用）仍可能转走这个 agent，所以它不一定是交易结束时的 owner，但它确实同意了这次绑定。读取方无须回放 8004 的转移记录，就能关联同一 owner 名下的多个 agent。同一 agent 在不同订单中的 owner 不同，说明它的 NFT 在两次绑定之间转过手。
- `agentId` 可能为 0。Base 上的官方注册表（SPEC §8）从 0 开始编号，0 号 agent 存在。
- 代币、时间窗和托管额不记录在 Ravenport 事件中，NESP 的 `OrderCreated` 和 `getOrder` 有这些字段。
- 不同 NESP 部署的 `orderId` 各自编号，订单的唯一键是 `(chainId, nesp, orderId)`。
- 升级和 owner 变更由标准事件记录：ERC-1967 的 `Upgraded(address indexed implementation)` 与 `OwnershipTransferred`。

## 10. 错误

全部错误都不带参数，例如 `error ErrBadListingKind();`。`ownerOf` 或 `getOrder` 调用回滚时，合约原样抛出被调用方的回滚数据；注册表地址没有代码时，以空数据回滚。

| 错误 | 选择器 | 触发条件 |
|---|---|---|
| `ErrBadListingKind` | `0x83c625e9` | `listing.kind` 不是 0 或 1 |
| `ErrUnsupportedNesp` | `0xc16efee6` | 传入的 `nesp` 不是存储中的 `nesp` |
| `ErrNotClient` | `0xd0e2c8cd` | `registerOrder` 的调用者不是订单的买方，或订单不存在 |
| `ErrNotContractor` | `0x12005860` | `bindContractor` 的调用者不是订单的卖方，或订单不存在 |
| `ErrNotInitialized` | `0x0ec02fa7` | 订单已不是 Initialized |
| `ErrFeeNotZero` | `0x7b572b11` | 订单的 `feeRecipient` 或 `feeBps` 不为零 |
| `ErrAlreadyRegistered` | `0x4bf3a1c8` | 订单已经登记 |
| `ErrListingOwnerMissing` | `0xc16c0c54` | 需求挂单的买方槽未填写 |
| `ErrNoAgent` | `0xe2df0e96` | `bindContractor` 的卖方槽未填写 |
| `ErrNotRegistered` | `0xb93191b3` | 绑定卖方时订单尚未登记 |
| `ErrListingMismatch` | `0x034af346` | 传入的挂单与登记的不同 |
| `ErrAlreadyBound` | `0xcf0c5485` | 卖方已经绑定 |
| `ErrSameAgent` | `0x2674f902` | 卖方 agent 与登记的买方 agent 相同 |
| `ErrBadAuth` | `0xb4a78f7d` | 签名不是当前 owner 的有效签名 |
| `ErrNonceUsed` | `0xac67238c` | 授权已用过或已撤销 |
| `ErrNotAgentOwner` | `0xa34a246b` | `revokeAuth` 的调用者不是当前 owner |
