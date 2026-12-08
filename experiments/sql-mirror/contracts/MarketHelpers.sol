// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Ravenport } from "../../../src/Ravenport.sol";

/// A smart-wallet stand-in: runs several calls in one transaction, as SPEC §6.2 step 4 allows.
contract Batch {
    struct Call {
        address target;
        uint256 value;
        bytes data;
    }

    function run(Call[] calldata calls) external payable {
        for (uint256 i; i < calls.length; ++i) {
            (bool ok, bytes memory result) = calls[i].target.call{ value: calls[i].value }(calls[i].data);
            if (!ok) {
                assembly {
                    revert(add(result, 0x20), mload(result))
                }
            }
        }
    }

    receive() external payable { }
}

/// A malicious implementation (SPEC §7.4): from the proxy it can call any contract and emit any log.
contract ForgingRavenport is Ravenport {
    function forge(address target, bytes calldata callData, bytes32[4] calldata topics, bytes calldata logData)
        external
        payable
    {
        if (target != address(0)) {
            (bool ok,) = target.call{ value: msg.value }(callData);
            require(ok, "call failed");
        }
        bytes memory data = logData;
        bytes32 t0 = topics[0];
        bytes32 t1 = topics[1];
        bytes32 t2 = topics[2];
        bytes32 t3 = topics[3];
        assembly {
            log4(add(data, 0x20), mload(data), t0, t1, t2, t3)
        }
    }
}
