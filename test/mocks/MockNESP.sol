// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { IERC20 } from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import { INESP } from "../../src/INESP.sol";

/// Models the NESP behaviour Ravenport reads, with the creation entries of NESP's public ABI (nesp#9):
/// `createOrder` and `createAndDeposit` record the calling wallet as client and accept any fee, `acceptOrder` moves
/// Initialized to Executing for the contractor only, and `getOrder` returns an all-zero order for an unknown id.
/// `mockCancel` stands in for a party ending an Initialized order. Every other name here is the mock's own. Funds stay
/// here; nothing is ever paid out.
contract MockNESP is INESP {
    uint8 internal constant INITIALIZED = 0;
    uint8 internal constant EXECUTING = 1;
    uint8 internal constant CANCELLED = 6;

    uint256 public nextId = 1;
    mapping(uint256 => Order) internal orders;

    error MockSelfDealing();
    error MockNotParty();
    error MockBadState();
    error MockBadDeposit();

    function createOrder(
        address tokenAddr,
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        address feeRecipient,
        uint16 feeBps,
        uint8 forfeitPolicy
    ) public returns (uint256 orderId) {
        if (contractor == address(0) || contractor == msg.sender) revert MockSelfDealing();
        orderId = nextId++;
        Order storage o = orders[orderId];
        o.client = msg.sender;
        o.contractor = contractor;
        o.tokenAddr = tokenAddr;
        o.dueSec = dueSec == 0 ? 1 days : dueSec;
        o.revSec = revSec == 0 ? 1 days : revSec;
        o.disSec = disSec == 0 ? 7 days : disSec;
        o.feeRecipient = feeRecipient;
        o.feeBps = feeBps;
        o.forfeitPolicy = forfeitPolicy == 0 ? 1 : forfeitPolicy;
    }

    function createAndDeposit(
        address tokenAddr,
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        address feeRecipient,
        uint16 feeBps,
        uint8 forfeitPolicy,
        uint256 amount
    ) external payable returns (uint256 orderId) {
        orderId = createOrder(tokenAddr, contractor, dueSec, revSec, disSec, feeRecipient, feeBps, forfeitPolicy);
        if (amount == 0) revert MockBadDeposit();
        if (tokenAddr == address(0)) {
            if (msg.value != amount) revert MockBadDeposit();
        } else {
            if (msg.value != 0) revert MockBadDeposit();
            IERC20(tokenAddr).transferFrom(msg.sender, address(this), amount);
        }
        orders[orderId].escrow = amount;
    }

    function acceptOrder(uint256 orderId) external {
        Order storage o = orders[orderId];
        if (o.state != INITIALIZED) revert MockBadState();
        if (msg.sender != o.contractor) revert MockNotParty();
        o.state = EXECUTING;
        o.startTime = uint48(block.timestamp);
    }

    function mockCancel(uint256 orderId) external {
        Order storage o = orders[orderId];
        if (o.state != INITIALIZED) revert MockBadState();
        if (msg.sender != o.client && msg.sender != o.contractor) revert MockNotParty();
        o.state = CANCELLED;
    }

    function getOrder(uint256 orderId) external view returns (Order memory) {
        return orders[orderId];
    }
}
