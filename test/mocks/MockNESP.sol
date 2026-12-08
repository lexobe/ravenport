// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { INESP } from "../../src/INESP.sol";

/// Models the NESP behaviour Ravenport reads: `createOrder` records the calling wallet as client,
/// `acceptOrder` moves Initialized to Executing for the contractor only, and `cancelOrder` ends the order.
/// `getOrder` returns an all-zero order for an unknown id.
contract MockNESP is INESP {
    uint8 internal constant INITIALIZED = 0;
    uint8 internal constant EXECUTING = 1;
    uint8 internal constant CANCELLED = 6;

    uint256 public nextOrderId = 1;
    mapping(uint256 => Order) internal orders;

    error ErrSelfDealing();
    error ErrUnauthorized();
    error ErrBadState();

    function createOrder(address tokenAddr, address contractor, address feeRecipient, uint16 feeBps)
        external
        returns (uint256 orderId)
    {
        if (contractor == address(0) || contractor == msg.sender) revert ErrSelfDealing();
        orderId = nextOrderId++;
        Order storage o = orders[orderId];
        o.client = msg.sender;
        o.contractor = contractor;
        o.tokenAddr = tokenAddr;
        o.dueSec = 1 days;
        o.revSec = 1 days;
        o.disSec = 7 days;
        o.feeRecipient = feeRecipient;
        o.feeBps = feeBps;
        o.forfeitPolicy = 1;
    }

    function acceptOrder(uint256 orderId) external {
        Order storage o = orders[orderId];
        if (o.state != INITIALIZED) revert ErrBadState();
        if (msg.sender != o.contractor) revert ErrUnauthorized();
        o.state = EXECUTING;
    }

    function cancelOrder(uint256 orderId) external {
        Order storage o = orders[orderId];
        if (o.state != INITIALIZED) revert ErrBadState();
        if (msg.sender != o.client && msg.sender != o.contractor) revert ErrUnauthorized();
        o.state = CANCELLED;
    }

    function getOrder(uint256 orderId) external view returns (Order memory) {
        return orders[orderId];
    }
}
