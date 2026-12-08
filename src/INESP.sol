// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

/// @notice The one NESP read Ravenport depends on. Field order and types are NESP's public ABI (nesp#9).
interface INESP {
    struct Order {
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
        uint8 forfeitPolicy;
    }

    /// @dev Returns an all-zero order for an id NESP never created.
    function getOrder(uint256 orderId) external view returns (Order memory);
}
