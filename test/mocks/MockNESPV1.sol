// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { INESPV1 } from "./RavenportV1.sol";

/// A pre-two-step NESP deployment as RavenportV1 used it: on-behalf creation entries and the 13-field getOrder
/// without forfeitPolicy. The brief calls such deployments incompatible with the two-step Ravenport.
contract MockNESPV1 is INESPV1 {
    struct OrderV1 {
        address client;
        address contractor;
        address tokenAddr;
        uint8 state;
        uint48 dueSec;
        uint48 revSec;
        uint256 escrow;
        uint48 startTime;
        uint48 readyAt;
        uint48 disputeStart;
        uint48 disSec;
        address feeRecipient;
        uint16 feeBps;
    }

    uint256 public nextId = 1;
    mapping(uint256 => OrderV1) internal orders;

    function createOrderFor(
        address client,
        address tokenAddr,
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        address feeRecipient,
        uint16 feeBps
    ) public returns (uint256 orderId) {
        orderId = nextId++;
        OrderV1 storage o = orders[orderId];
        (o.client, o.contractor, o.tokenAddr) = (client, contractor, tokenAddr);
        (o.dueSec, o.revSec, o.disSec) = (dueSec, revSec, disSec);
        (o.feeRecipient, o.feeBps) = (feeRecipient, feeBps);
    }

    function createAndDepositFor(
        address client,
        address tokenAddr,
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        address feeRecipient,
        uint16 feeBps,
        uint256 amount
    ) external payable returns (uint256 orderId) {
        orderId = createOrderFor(client, tokenAddr, contractor, dueSec, revSec, disSec, feeRecipient, feeBps);
        orders[orderId].escrow = amount;
    }

    function getOrder(uint256 orderId) external view returns (OrderV1 memory) {
        return orders[orderId];
    }
}
