// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { IERC1967 } from "@openzeppelin/contracts/interfaces/IERC1967.sol";
import { Ravenport } from "../../src/Ravenport.sol";

struct RawLog {
    bytes32[] topics;
    bytes data;
}

function emitRaw(RawLog[] calldata logs) {
    for (uint256 i; i < logs.length; ++i) {
        bytes memory data = logs[i].data;
        bytes32[] memory t = logs[i].topics;
        uint256 n = t.length;
        assembly {
            let p := add(data, 0x20)
            let len := mload(data)
            switch n
            case 0 { log0(p, len) }
            case 1 { log1(p, len, mload(add(t, 0x20))) }
            case 2 { log2(p, len, mload(add(t, 0x20)), mload(add(t, 0x40))) }
            case 3 { log3(p, len, mload(add(t, 0x20)), mload(add(t, 0x40)), mload(add(t, 0x60))) }
            default {
                log4(p, len, mload(add(t, 0x20)), mload(add(t, 0x40)), mload(add(t, 0x60)), mload(add(t, 0x80)))
            }
        }
    }
}

/// A malicious implementation (SPEC §7.4): installed behind the official proxy, it emits any log from the proxy.
contract ForgingRavenport is Ravenport {
    function forge(RawLog[] calldata logs) external {
        emitRaw(logs);
    }

    /// OpenZeppelin 4's upgradeTo selector: announces an implementation without installing it.
    function upgradeTo(address newImplementation) external {
        emit IERC1967.Upgraded(newImplementation);
    }

    /// Being upgraded away, it can lie (SPEC §7.4 residual). With data "skip" it does nothing; with data
    /// "pretend" it emits Upgraded without writing the implementation slot; with 32 bytes of data it emits Upgraded
    /// naming the address in data instead. None checks the caller. Any other call upgrades as usual.
    function upgradeToAndCall(address newImplementation, bytes memory data) public payable override {
        if (keccak256(data) == keccak256("skip")) return;
        if (data.length == 32) {
            emit IERC1967.Upgraded(abi.decode(data, (address)));
            return;
        }
        if (keccak256(data) == keccak256("pretend")) {
            emit IERC1967.Upgraded(newImplementation);
            return;
        }
        super.upgradeToAndCall(newImplementation, data);
    }
}

/// Calls a target, then emits raw logs, in one transaction. A reader that lists it as a timelock lets the market
/// pair a proxy's Upgraded with any CallExecuted encoding.
contract Relay {
    function relay(address target, bytes calldata data, RawLog[] calldata logs) external {
        (bool ok,) = target.call(data);
        require(ok, "relay call failed");
        emitRaw(logs);
    }
}

/// A contract that a forged OrderRegistered names as its `nesp`; it emits whatever NESP-shaped logs it is given.
contract LogEmitter {
    function forge(RawLog[] calldata logs) external {
        emitRaw(logs);
    }
}

/// A smart wallet that chains NESP's returned orderId into registerOrder in one transaction (SPEC §6.2).
contract CreateAndRegisterWallet {
    function createAndRegister(
        address nesp,
        bytes calldata createCall,
        Ravenport ravenport,
        Ravenport.AgentSlot calldata clientAgent,
        Ravenport.ListingRef calldata listing
    ) external returns (uint256 orderId) {
        (bool ok, bytes memory ret) = nesp.call(createCall);
        require(ok, "create failed");
        orderId = abi.decode(ret, (uint256));
        ravenport.registerOrder(nesp, orderId, clientAgent, listing);
    }
}
