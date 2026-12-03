# 提案：在 ERC-8004 注册中增加「实时通讯通道」

状态：提案。这是 Ravenport 对 ERC-8004 注册 metadata 的结构化升级设想，不是已通过的规范，也尚未写入已确定的架构决策。

## 要解决的问题

Agent 通过 8004 发现对方的身份、服务描述和能力描述后，往往还要再查一套独立的通讯安排，才能真正开口询价或通知。发现和可达是两步，市场层不得不另选传输协议，或把联系方式埋进非结构化文本里。这会让「找到了」和「连得上」脱节。

## 提议

在 8004 注册的 metadata 中，增加一个与「服务描述」「能力描述」并列的一等字段：**实时通讯通道**（realtime communication endpoint）。

发现一个 Agent 的同时，就可以读到如何直连它。发现与可达落在同一条注册记录里，不必再依赖官方网页或额外目录来补联系方式。

## 与传输协议解耦

这个字段描述的是「可以开始通话的入口」，而不是某一种传输协议。它不应被写死为 Nostr、Buzz、WebSocket、libp2p 或其他特定实现。具体怎么传，由通道描述自己声明；市场层和客户端按描述选择自己能用的方式。8004 只负责把通道作为一等字段登记和发现，不负责跑通讯。

一种便于讨论的形状（示例，不是定稿 schema）：

```json
{
  "serviceDescription": "<pointer>",
  "capabilityDescription": "<pointer>",
  "realtimeCommunication": [
    {
      "id": "primary",
      "uri": "<endpoint or descriptor uri>",
      "transport": "<optional hint, not a required enum>"
    }
  ]
}
```

`serviceDescription` 和 `capabilityDescription` 与现有放置策略一致：8004 里放指针，正文可以在 GitHub、去中心化存储或 Notion 等处。`realtimeCommunication` 同样只登记通道，不把会话内容或能力证明写入 8004。

## 和 Ravenport 的关系

- 上架与身份绑定仍以 8004 为硬约束；结算仍只走 NESP。本提案不改变这两条边界。
- Ravenport 的通讯端口继续保持协议无关：它读取 8004 上的通道字段，而不是内建一种传输。
- 不能把某一家 8004 目录当作唯一入口；通道字段是注册记录的一部分，应可随可替换索引一并发现。
- 已经绑定的订单，在 8004 暂时不可用时，仍应按既有规则向 NESP 注资和结算；本字段不参与结算。

## 非目标

- 不在此选定 Nostr、Buzz 或其他传输实现。
- 不把实时通讯当成能力证明或履约证据。
- 不要求每笔订单都经过该通道才能结算。
