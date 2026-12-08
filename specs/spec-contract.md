# Ravenport 合约规范

本文是 [SPEC.md](../SPEC.md) 的子规范，规定 Ravenport 合约（SPEC §5）。SPEC.md 的全部约束都适用于本文。两者不一致时，以 SPEC.md 为准。

文中 MUST、MUST NOT、SHOULD、MAY 按 RFC 2119 / RFC 8174 解释。

## 1. 约束

- 部署形式为 UUPS 代理（ERC-1967），实现合约 MUST 在构造时禁用初始化。对外只有代理地址：EIP-712 域的 `verifyingContract`、用户的代币授权、索引器认的都是它。
- owner 的特权只有升级实现（`upgradeToAndCall`），以及转移或放弃 owner 身份（`transferOwnership`、`renounceOwnership`）：
  - owner MUST 是时间锁合约，由多签提议和执行，延迟 MUST 不少于 7 天（与 L2BEAT Stages 对 Stage 1 退出窗口的要求一致）；
  - 时间锁的作用：用户给代理的代币授权在升级后仍然有效，恶意实现还能发出伪造的 `OrderPlaced`。延迟让用户来得及撤销授权，让读取方来得及决定是否认新实现（SPEC §7.3）；
  - 没有暂停、收费、资金清扫函数，没有注册表白名单，也没有供 owner 改写 `nesp` 或 `usedNonce` 的函数。
- 首期保留升级。审计完成、官方运营方宣布当前绑定的 NESP 版本为长期版本，且自上一次执行升级起连续 6 个月没有再执行升级之后，owner MUST 调用 `renounceOwnership()` 永久关闭升级（owner 变为零地址，此后任何升级都通不过授权检查）。
- 每次升级 MUST 保持：
  - 已有存储的含义，特别是 `usedNonce`，否则用过的授权可以重放。存储使用 ERC-7201 命名空间布局：命名空间 id 为 `ravenport.storage.Ravenport`，根槽位为 `0x7dca00cf40f19622f905bacde35bde907ca43ef04c6c3a573e8e6c2d0828d300`，成员依次为 `nesp`、`usedNonce`。`owner` 存在 OpenZeppelin `OwnableUpgradeable` 自己的命名空间 `openzeppelin.storage.Ownable` 中；
  - `AgentOrderAuth` 结构改变时，EIP-712 域的 `version` 递增，旧签名随之失效。
- 每个新实现 MUST 在时间锁排期之前通过本仓库的全部测试，并满足本节其余约束。
- 代理在任一时刻只绑定一个 NESP 部署，只在同一条链上工作。切换 NESP 只能通过一次升级完成（SPEC §8）。
- 没有 `receive()`。对本合约的任何调用 MUST NOT 改变它持有的 ETH 和代币余额；每次调用结束后，它对 NESP 的代币授权 MUST 为 0。
- 直接转入的代币，以及经 `selfdestruct` 强行转入的 ETH，会留在合约里。它们无法取回，也不会被任何调用动用。
- 业务状态只有 `nesp` 和 `usedNonce`，其余信息只通过事件发出。
- `placeOrder` 和 `revokeAuth` MUST 加重入锁。nonce MUST 在合约发起任何资金转移之前标记。

## 2. 状态与常量

| 名称 | 类型 | 说明 |
|---|---|---|
| `nesp` | 存储 | 当前绑定的 NESP 地址；初始化时写入，只能随升级改变 |
| `owner` | 存储 | 有权升级的地址，即时间锁合约；关闭升级后为零地址 |
| EIP-712 域 | `name`、`version` 写在实现中 | 见 SPEC §2.2；`verifyingContract` 为代理地址 |
| `AGENT_ORDER_AUTH_TYPEHASH` | `constant bytes32` | 见 SPEC §2.2 |
| `ROLE_CLIENT`、`ROLE_CONTRACTOR` | `constant uint8` | 分别为 0、1 |
| `KIND_SERVICE`、`KIND_DEMAND` | `constant uint8` | 分别为 0、1 |
| `usedNonce` | `mapping(address => mapping(uint256 => mapping(bytes32 => bool)))` | 按 `(identityRegistry, agentId, nonce)` 记录授权是否已用或已撤销 |

## 3. 数据结构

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

## 4. placeOrder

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
3. 先买方槽（`clientAgent`）、后卖方槽（`contractorAgent`），对每个已填写的槽，合约 MUST 依次执行：
   - 调用 `IERC721(identityRegistry).ownerOf(agentId)` 取当前 owner；调用失败时回滚（§8）；
   - 用 `client = msg.sender`、当前绑定的 `nesp`、本次的 `order` 和 `listing`、该槽的 `nonce` 与对应的 `role`，重建 `AgentOrderAuth` 并计算 EIP-712 摘要；
   - 用 `SignatureChecker.isValidSignatureNow(owner, digest, signature)` 验证（规则见 SPEC §2.3），失败回滚 `ErrBadAuth`；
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
5. 发出 `OrderPlaced`（§7），返回 NESP 的 `orderId`。

- `ownerOf` 和 `isValidSignature` 都是只读调用。代币转账可能回调本合约，由重入锁挡住。
- 买方固定为调用者，Ravenport 不支持替他人下单。NESP 的代下单入口允许指定任意买方，Ravenport 不开放这一能力。
- Ravenport MUST NOT 提供下单之后的 NESP 操作入口，包括接单、交付、确认、争议、协商结算和提现。经其他合约转发时，NESP 看到的调用者不是当事人，所以双方直接调用 NESP。

## 5. revokeAuth

```solidity
function revokeAuth(address identityRegistry, uint256 agentId, bytes32 nonce) external;
```

- 调用者 MUST 是该 agent 当前的 owner，否则回滚 `ErrNotAgentOwner`。
- nonce 已用过时回滚 `ErrNonceUsed`；否则标记为已用，并发出 `AuthRevoked`。
- 用途：议价没谈成时，卖方可以作废已经交出去的授权。即使不作废，买方拿它也只能下一张卖方不接的单，不会给卖方留下争议或没收记录（SPEC §7.4）。

## 6. 只读函数

| 函数 | 用途 |
|---|---|
| `nesp()` | 当前绑定的 NESP 地址 |
| `owner()` | 有权升级的地址；零地址表示升级已永久关闭 |
| `usedNonce(identityRegistry, agentId, nonce)` | 授权是否已用或已撤销 |
| `authDigest(AgentOrderAuth)` | 返回待签摘要，供 agent 与签名工具对照 |
| `eip712Domain()` | ERC-5267，钱包据此显示签名域 |

- `authDigest` 的参数是按 SPEC §2.2 字段顺序编码的 tuple。函数签名为 `authDigest((uint8,address,uint256,address,address,address,address,uint48,uint48,uint48,uint8,string,bytes32,bytes32))`，选择器为 `0x8e1bd350`，返回 `bytes32`。

## 7. 事件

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
  - Base 上的官方注册表（SPEC §8）从 0 开始编号，0 号 agent 存在。按 agentId 主题筛选 0，会同时得到未填写的槽和 0 号 agent 的订单，只有注册表字段能区分两者。
- `clientOwner`、`contractorOwner` 是合约验签所用的 owner，即核对该槽签名时读到的 `ownerOf(agentId)`，不一定是交易结束时的 owner（SPEC §2.2）。读取方无须回放 8004 的转移记录，就能关联同一 owner 名下的多个 agent。同一 agent 在不同订单中的 owner 不同，说明它的 NFT 在两单之间转过手。
- 代币和时间窗不重复记录，同一笔交易中 NESP 的 `OrderCreated` 已有这些字段。
- 不同 NESP 部署的 `orderId` 各自从 1 开始，订单的唯一键是 `(nesp, orderId)`。
- 升级和 owner 变更由标准事件记录：ERC-1967 的 `Upgraded(address indexed implementation)` 与 `OwnershipTransferred`。

## 8. 错误

全部错误都不带参数，例如 `error ErrBadListingKind();`。`ownerOf` 调用回滚时，合约原样抛出注册表的回滚数据；注册表地址没有代码时，以空数据回滚。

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
