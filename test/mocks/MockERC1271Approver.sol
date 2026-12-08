// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { IERC1271 } from "@openzeppelin/contracts/interfaces/IERC1271.sol";

/// Approves exactly the digests it was told to, whatever the signature bytes, like a Safe with pre-approved hashes.
contract MockERC1271Approver is IERC1271 {
    mapping(bytes32 => bool) public approved;

    function approve(bytes32 digest) external {
        approved[digest] = true;
    }

    function isValidSignature(bytes32 hash, bytes calldata) external view returns (bytes4) {
        return approved[hash] ? this.isValidSignature.selector : bytes4(0);
    }
}
