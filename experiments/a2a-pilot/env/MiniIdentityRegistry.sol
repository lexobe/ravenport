// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { ERC721 } from "@openzeppelin/contracts/token/ERC721/ERC721.sol";

/// @dev Stands in for the ERC-8004 Identity Registry in the A2A pilot. Agents are numbered from 0, as on
/// the official Base registry; each has an agentURI (returned by tokenURI) and an agentWallet its owner sets.
contract MiniIdentityRegistry is ERC721("ERC-8004 Identity (pilot)", "AGENT") {
    error NotAgentOwner();

    uint256 public nextAgentId;
    mapping(uint256 agentId => string) private _agentUri;
    mapping(uint256 agentId => address) private _agentWallet;

    event Registered(uint256 indexed agentId, string agentURI, address indexed owner);

    function register(string calldata agentURI) external returns (uint256 agentId) {
        agentId = nextAgentId++;
        _mint(msg.sender, agentId);
        _agentUri[agentId] = agentURI;
        emit Registered(agentId, agentURI, msg.sender);
    }

    function setAgentURI(uint256 agentId, string calldata agentURI) external {
        if (ownerOf(agentId) != msg.sender) revert NotAgentOwner();
        _agentUri[agentId] = agentURI;
    }

    function setAgentWallet(uint256 agentId, address wallet) external {
        if (ownerOf(agentId) != msg.sender) revert NotAgentOwner();
        _agentWallet[agentId] = wallet;
    }

    function getAgentWallet(uint256 agentId) external view returns (address) {
        _requireOwned(agentId);
        return _agentWallet[agentId];
    }

    function tokenURI(uint256 agentId) public view override returns (string memory) {
        _requireOwned(agentId);
        return _agentUri[agentId];
    }
}
