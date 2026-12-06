// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Ravenport } from "../../src/Ravenport.sol";

/// A next implementation that keeps the storage layout and can rebind `nesp` during the upgrade call.
contract RavenportV2 is Ravenport {
    bytes32 private constant STORAGE_LOCATION = 0x7dca00cf40f19622f905bacde35bde907ca43ef04c6c3a573e8e6c2d0828d300;

    function version() external pure returns (uint256) {
        return 2;
    }

    function rebindNesp(address newNesp) external reinitializer(2) {
        assembly {
            sstore(STORAGE_LOCATION, newNesp)
        }
    }
}
