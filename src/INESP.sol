// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

interface INESP {
    function createOrderFor(
        address client,
        address tokenAddr,
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        address feeRecipient,
        uint16 feeBps
    ) external returns (uint256 orderId);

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
    ) external payable returns (uint256 orderId);
}
