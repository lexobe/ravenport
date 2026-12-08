// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Test } from "forge-std/Test.sol";
import { console } from "forge-std/console.sol";
import { StdInvariant } from "forge-std/StdInvariant.sol";
import { Ravenport } from "../../src/Ravenport.sol";
import { RealNesp, INespCore } from "../helpers/RealNesp.sol";
import { MockNESP } from "../mocks/MockNESP.sol";
import { TwoStepHandler } from "./TwoStepHandler.sol";

/// Composed invariants of Ravenport and a NESP driven by TwoStepHandler, which mixes NESP's creation, acceptance and
/// cancellation with registerOrder, bindContractor, revokeAuth and agent transfers. Each sequence ends by appending the
/// handler's action counts to COVERAGE_FILE, so a campaign that never reached a success can be told apart from one
/// that held.
abstract contract TwoStepInvariantsBase is StdInvariant, Test {
    string internal constant COVERAGE_DIR = "cache/two-step-invariants";

    TwoStepHandler internal handler;
    Ravenport internal ravenport;

    /// The NESP under test and the selector its parties cancel an Initialized order with.
    function _nesp() internal virtual returns (INespCore core, bytes4 cancelSelector, bool feeOrders);

    function _label() internal pure virtual returns (string memory);

    function setUp() public {
        (INespCore core, bytes4 cancelSelector, bool feeOrders) = _nesp();
        handler = new TwoStepHandler(core, cancelSelector, feeOrders);
        ravenport = handler.ravenport();

        bytes4[] memory selectors = new bytes4[](10);
        selectors[0] = TwoStepHandler.createOrder.selector;
        selectors[1] = TwoStepHandler.createOrder.selector;
        selectors[2] = TwoStepHandler.registerOrder.selector;
        selectors[3] = TwoStepHandler.registerOrder.selector;
        selectors[4] = TwoStepHandler.bindContractor.selector;
        selectors[5] = TwoStepHandler.bindContractor.selector;
        selectors[6] = TwoStepHandler.acceptOrder.selector;
        selectors[7] = TwoStepHandler.cancelOnNesp.selector;
        selectors[8] = TwoStepHandler.revokeAuth.selector;
        selectors[9] = TwoStepHandler.transferAgent.selector;
        targetContract(address(handler));
        targetSelector(FuzzSelector({ addr: address(handler), selectors: selectors }));
    }

    function _assertNoViolation(uint8 property) internal view {
        assertEq(handler.violations(property), 0, handler.firstViolation(property));
    }

    /// Every successful registration or binding happened while NESP reported the order Initialized.
    function invariant_BindOnlyWhileInitialized() public view {
        _assertNoViolation(handler.P_INITIALIZED());
    }

    /// At most one registration and one contractor binding per (nesp, orderId), each with its one event.
    function invariant_OneRegistrationOneBinding() public view {
        _assertNoViolation(handler.P_ONCE());
    }

    /// Only the NESP client registers and only the NESP contractor binds, on the supported NESP only.
    function invariant_OnlyThePartiesAct() public view {
        _assertNoViolation(handler.P_PARTIES());
    }

    /// Ravenport never holds ETH or tokens and never has an allowance.
    function invariant_NoCustody() public view {
        assertEq(address(ravenport).balance, 0, "Ravenport holds ETH");
        assertEq(handler.token().balanceOf(address(ravenport)), 0, "Ravenport holds tokens");
        assertEq(handler.token().allowance(address(ravenport), address(handler.core())), 0, "allowance to NESP");
        for (uint256 i; i < handler.actorCount(); ++i) {
            address actor = handler.actors(i);
            assertEq(handler.token().allowance(address(ravenport), actor), 0, "allowance to a party");
            assertEq(handler.token().allowance(actor, address(ravenport)), 0, "a party approved Ravenport");
        }
    }

    /// AgentBound records ownerOf at the call, the calling wallet and the role.
    function invariant_RecordedOwnerIsOwnerAtTheCall() public view {
        _assertNoViolation(handler.P_OWNER());
    }

    /// A wallet that is not the agent owner binds only with the owner's signature and an unspent nonce.
    function invariant_NonOwnerNeedsSignatureAndFreshNonce() public view {
        _assertNoViolation(handler.P_AUTH());
    }

    /// Each call succeeds exactly when the brief's rules allow it (no extra rejection, no extra acceptance).
    function invariant_OutcomeMatchesTheRules() public view {
        _assertNoViolation(handler.P_ORACLE());
    }

    /// registration() and usedNonce() equal the handler's ghost after every call.
    function invariant_StorageMatchesTheGhost() public view {
        _assertNoViolation(handler.P_STORAGE());
        for (uint256 i; i < handler.touchedCount(); ++i) {
            (address registry, uint256 agentId, bytes32 nonce) = handler.touchedAt(i);
            assertEq(
                ravenport.usedNonce(registry, agentId, nonce),
                handler.spent(keccak256(abi.encode(registry, agentId, nonce))),
                "usedNonce"
            );
        }
    }

    function afterInvariant() public {
        vm.createDir(COVERAGE_DIR, true);
        vm.writeLine(string.concat(COVERAGE_DIR, "/", _label(), ".jsonl"), handler.coverageJson());
    }
}

contract TwoStepInvariantsMockTest is TwoStepInvariantsBase {
    function _nesp() internal override returns (INespCore, bytes4, bool) {
        return (INespCore(address(new MockNESP())), MockNESP.mockCancel.selector, true);
    }

    function _label() internal pure override returns (string memory) {
        return "mock";
    }
}

/// Skips without .nesp/; such a skip is not a pass. Makes no fee-bearing orders, so the fee rule is checked on the
/// mock only.
contract TwoStepInvariantsRealNespTest is TwoStepInvariantsBase {
    function _nesp() internal override returns (INespCore, bytes4, bool) {
        INespCore core = INespCore(RealNesp.deployForSuite());
        console.log(RealNesp.FEE_CASES_SKIPPED);
        return (core, RealNesp.selector("cancelOrder"), false);
    }

    function _label() internal pure override returns (string memory) {
        return "real-nesp";
    }
}
