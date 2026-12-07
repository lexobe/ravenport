// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { ERC721 } from "@openzeppelin/contracts/token/ERC721/ERC721.sol";

contract MockIdentityRegistry is ERC721("ERC-8004 Identity", "AGENT") {
    function mint(address to, uint256 agentId) external {
        _mint(to, agentId);
    }
}
