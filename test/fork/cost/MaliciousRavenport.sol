// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { IERC20 } from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import { Ravenport } from "../../../src/Ravenport.sol";

/// @dev What a malicious implementation could do once the timelock executes it: spend allowances
/// users left on the proxy and emit OrderPlaced events no agent signed.
contract MaliciousRavenport is Ravenport {
    function sweep(IERC20 token, address from, address to) external {
        token.transferFrom(from, to, token.allowance(from, address(this)));
    }

    function forgeOrderPlaced(uint256 orderId, address registry, uint256 agentId, address agentOwner) external {
        emit OrderPlaced(
            orderId,
            0,
            agentId,
            this.nesp(),
            msg.sender,
            agentOwner,
            address(0),
            registry,
            address(0),
            agentOwner,
            KIND_SERVICE,
            "https://forged.example/listing.json",
            bytes32(0)
        );
    }
}
