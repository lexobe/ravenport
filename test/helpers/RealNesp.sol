// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Vm } from "forge-std/Vm.sol";
import { console } from "forge-std/console.sol";

/// @dev Deploys the NESPCore artifact that script/build-nesp.sh writes to .nesp/, and only when it was built from the
/// commit pinned in script/nesp.commit.
library RealNesp {
    Vm private constant VM = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
    string internal constant ARTIFACT = ".nesp/NESPCore.json";
    string internal constant BUILT_COMMIT = ".nesp/commit";
    string internal constant PINNED_COMMIT = "script/nesp.commit";

    function available() internal view returns (bool) {
        return VM.exists(ARTIFACT);
    }

    /// The commit the artifact was built from; reverts unless it is the pinned one.
    function commit() internal view returns (string memory built) {
        built = VM.trim(VM.readFile(BUILT_COMMIT));
        string memory pinned = VM.trim(VM.readFile(PINNED_COMMIT));
        require(keccak256(bytes(built)) == keccak256(bytes(pinned)), "NESPCore artifact is not the pinned commit");
    }

    /// getCode + create rather than deployCode, so Halmos can deploy it too.
    function deploy(address governance) internal returns (address core) {
        commit();
        bytes memory initCode = abi.encodePacked(VM.getCode(ARTIFACT), abi.encode(governance));
        assembly {
            core := create(0, add(initCode, 0x20), mload(initCode))
        }
        require(core != address(0), "NESPCore deploy failed");
    }

    /// For a suite's setUp: skips every test of the suite when .nesp/ is absent (as in CI; a skip is not a pass),
    /// else deploys NESPCore with the caller as governance and a fee validator that approves any fee, so fee-bearing
    /// orders exist for the ErrFeeNotZero cases.
    function deployForSuite() internal returns (address core) {
        VM.skip(!available(), "no .nesp/ (build with script/build-nesp.sh): real-NESP suite NOT run, not a pass");
        console.log("NESPCore commit", commit());
        core = deploy(address(this));
        (bool ok,) = core.call(encode("setFeeValidator", abi.encode(address(new ApproveAnyFee()))));
        require(ok, "fee validator not set");
    }

    /// Calldata for a NESPCore function outside the public ABI, found by name in the local artifact at run time so
    /// its signature never enters this repository. Reverts unless exactly one function has that name.
    function encode(string memory name, bytes memory args) internal view returns (bytes memory) {
        return abi.encodePacked(selector(name), args);
    }

    function selector(string memory name) internal view returns (bytes4 found) {
        string[] memory signatures = VM.parseJsonKeys(VM.readFile(ARTIFACT), ".methodIdentifiers");
        string memory prefix = string.concat(name, "(");
        uint256 matches;
        for (uint256 i; i < signatures.length; ++i) {
            if (VM.indexOf(signatures[i], prefix) == 0) {
                found = bytes4(keccak256(bytes(signatures[i])));
                ++matches;
            }
        }
        require(matches == 1, string.concat("NESPCore has no single function named ", name));
    }
}

/// @dev NESP's `getOrder` return value as published on nesp#9: 14 fields, enums as uint8.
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
    uint8 forfeitPolicy;
}

/// @dev NESPCore's public ABI as agreed on nesp#9, and nothing else of NESP. Tests reach any other NESP function
/// through RealNesp.encode, by name.
interface INespCore {
    function getOrder(uint256 orderId) external view returns (NespOrder memory);
    function createOrder(
        address tokenAddr,
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        address feeRecipient,
        uint16 feeBps,
        uint8 forfeitPolicy
    ) external returns (uint256 orderId);
    function createAndDeposit(
        address tokenAddr,
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        address feeRecipient,
        uint16 feeBps,
        uint8 forfeitPolicy,
        uint256 amount
    ) external payable returns (uint256 orderId);
    function acceptOrder(uint256 orderId) external;
}

/// @dev NESP order states (nesp#9) and the topics of the four NESP events the brief makes public.
library NespState {
    uint8 internal constant INITIALIZED = 0;
    uint8 internal constant EXECUTING = 1;
    uint8 internal constant REVIEWING = 2;
    uint8 internal constant DISPUTING = 3;
    uint8 internal constant SETTLED = 4;
    uint8 internal constant FORFEITED = 5;
    uint8 internal constant CANCELLED = 6;

    bytes32 internal constant ORDER_CREATED =
        keccak256("OrderCreated(uint256,address,address,address,uint48,uint48,uint48,address,uint16)");
    bytes32 internal constant ESCROW_DEPOSITED = keccak256("EscrowDeposited(uint256,address,uint256,uint256,address)");
    bytes32 internal constant FORFEIT_POLICY_SET = keccak256("ForfeitPolicySet(uint256,uint8)");
    bytes32 internal constant ACCEPTED = keccak256("Accepted(uint256,uint256)");
}

/// @dev A fee validator that approves every fee: its fallback answers `true` to any static call.
contract ApproveAnyFee {
    fallback(bytes calldata) external returns (bytes memory) {
        return abi.encode(true);
    }
}
