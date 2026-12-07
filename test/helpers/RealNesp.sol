// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Vm } from "forge-std/Vm.sol";

/// @dev Deploys the NESPCore artifact that script/build-nesp.sh writes to .nesp/.
library RealNesp {
    Vm private constant VM = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
    string internal constant ARTIFACT = ".nesp/NESPCore.json";

    function available() internal view returns (bool) {
        return VM.exists(ARTIFACT);
    }

    function deploy(address governance) internal returns (address) {
        return VM.deployCode(ARTIFACT, abi.encode(governance));
    }
}

/// @dev Mirrors NESP's `Order` struct; enums decode as uint8.
struct NespOrder {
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

interface INespCore {
    function getOrder(uint256 orderId) external view returns (NespOrder memory);
    function depositEscrow(uint256 orderId, uint256 amount) external payable;
    function acceptOrder(uint256 orderId) external;
    function markReady(uint256 orderId) external;
    function approveReceipt(uint256 orderId) external;
    function withdraw(address tokenAddr) external;
    function withdrawableOf(address tokenAddr, address account) external view returns (uint256);
}
