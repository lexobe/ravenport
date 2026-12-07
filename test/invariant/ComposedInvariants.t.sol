// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Test } from "forge-std/Test.sol";
import { StdInvariant } from "forge-std/StdInvariant.sol";
import { IERC20 } from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import { RealNesp, INespCore, NespOrder, NespState } from "../helpers/RealNesp.sol";
import { ComposedHandler } from "./ComposedHandler.sol";

/// @dev P1-P6 of the composed system: Ravenport + the real NESPCore + ERC-721 identity registries. Skipped when
/// .nesp/ has no artifact. Each sequence ends with a liveness probe whose counts go to COVERAGE_FILE.
contract ComposedInvariantsTest is StdInvariant, Test {
    string internal constant COVERAGE_DIR = "cache/composed-invariants";
    string internal constant COVERAGE_FILE = "cache/composed-invariants/coverage.jsonl";

    ComposedHandler internal handler;
    INespCore internal core;
    address internal ravenport;

    function setUp() public {
        if (!RealNesp.available()) vm.skip(true);
        core = INespCore(RealNesp.deploy(makeAddr("governance")));
        handler = new ComposedHandler(address(core));
        ravenport = address(handler.ravenport());

        bytes4[] memory selectors = new bytes4[](19);
        selectors[0] = ComposedHandler.placeOrder.selector;
        selectors[1] = ComposedHandler.placeOrder.selector;
        selectors[2] = ComposedHandler.revokeAuth.selector;
        selectors[3] = ComposedHandler.transferAgent.selector;
        selectors[4] = ComposedHandler.setHook.selector;
        selectors[5] = ComposedHandler.acceptOrder.selector;
        selectors[6] = ComposedHandler.markReady.selector;
        selectors[7] = ComposedHandler.approveReceipt.selector;
        selectors[8] = ComposedHandler.raiseDispute.selector;
        selectors[9] = ComposedHandler.extendDue.selector;
        selectors[10] = ComposedHandler.extendReview.selector;
        selectors[11] = ComposedHandler.timeoutSettle.selector;
        selectors[12] = ComposedHandler.timeoutForfeit.selector;
        selectors[13] = ComposedHandler.cancelOrder.selector;
        selectors[14] = ComposedHandler.depositEscrow.selector;
        selectors[15] = ComposedHandler.withdraw.selector;
        selectors[16] = ComposedHandler.settleWithSigs.selector;
        selectors[17] = ComposedHandler.createDirect.selector;
        selectors[18] = ComposedHandler.warp.selector;
        targetContract(address(handler));
        targetSelector(FuzzSelector({ addr: address(handler), selectors: selectors }));
    }

    /// P1 Anti-smear: a Ravenport order whose contractor agent slot is filled reaches Disputing or Forfeited only
    /// if its contractor called acceptOrder and the slot carried a valid signature of the agent's owner.
    function invariant_P1_AntiSmear() public view {
        _assertNoViolation(1);
        for (uint256 i; i < handler.ravenportOrderCount(); i++) {
            uint256 id = handler.ravenportOrders(i);
            (, bool filled, bool sigValid, bool accepted, bool everDisputing,,,) = handler.facts(id);
            if (!filled) continue;
            uint8 state = core.getOrder(id).state;
            if (everDisputing || state == NespState.DISPUTING || state == NespState.FORFEITED) {
                assertTrue(accepted, "P1: disputed or forfeited without acceptOrder from the contractor");
                assertTrue(sigValid, "P1: disputed or forfeited without a valid owner signature");
            }
        }
    }

    /// P2 No custody: after every call Ravenport holds no ETH, no token, and no allowance to NESP.
    function invariant_P2_NoCustody() public view {
        assertEq(ravenport.balance, 0, "P2: Ravenport holds ETH");
        for (uint256 i = 1; i < 4; i++) {
            IERC20 token = IERC20(handler.tokens(i));
            assertEq(token.balanceOf(ravenport), 0, "P2: Ravenport holds tokens");
            assertEq(token.allowance(ravenport, address(core)), 0, "P2: Ravenport left an allowance to NESP");
        }
    }

    /// P3 Nonce: each (registry, agentId, nonce) is consumed or revoked at most once, and usedNonce reports
    /// exactly the keys that were.
    function invariant_P3_NonceOnce() public view {
        _assertNoViolation(3);
        for (uint256 i; i < handler.touchedKeyCount(); i++) {
            (address registry, uint256 agentId, bytes32 nonce) = handler.touchedKey(i);
            uint256 uses = handler.nonceUses(keccak256(abi.encode(registry, agentId, nonce)));
            assertLe(uses, 1, "P3: nonce used twice");
            assertEq(
                _usedNonce(registry, agentId, nonce), uses == 1, "P3: usedNonce disagrees with consumes and revokes"
            );
        }
    }

    /// P4 Correspondence: every OrderPlaced pairs with a NESP order created in the same call with the caller as
    /// client, the signed contractor, token and windows, zero fee and escrow = amount; and the reverse.
    function invariant_P4_Correspondence() public view {
        _assertNoViolation(4);
        assertEq(handler.placedEvents(), handler.createdForRavenportEvents(), "P4: OrderPlaced vs OrderCreatedFor");
        assertEq(handler.placedEvents(), handler.ravenportOrderCount(), "P4: OrderPlaced count");
    }

    /// P5 Binding: every filled slot in OrderPlaced names the slot's agent and the ownerOf read at placement, and
    /// that owner signed; unfilled slots record registry, agentId and owner as 0.
    function invariant_P5_Binding() public view {
        _assertNoViolation(5);
    }

    /// P6 Escrow conservation: per order, deposits = live escrow + payouts + refunds + forfeits; per asset, NESP's
    /// balance = live escrow + withdrawable balances + forfeit pool.
    function invariant_P6_EscrowConservation() public view {
        _assertNoViolation(6);
        uint256 n = core.nextOrderId();
        uint256[4] memory escrow;
        for (uint256 id = 1; id < n; id++) {
            NespOrder memory o = core.getOrder(id);
            (,,,,, uint256 deposited, uint256 credited, uint256 forfeited) = handler.facts(id);
            assertEq(deposited, o.escrow + credited + forfeited, "P6: per-order conservation");
            escrow[_tokenIndex(o.tokenAddr)] += o.escrow;
        }
        for (uint256 t; t < 4; t++) {
            address tokenAddr = handler.tokens(t);
            uint256 owed = escrow[t] + core.forfeitBalance(tokenAddr);
            for (uint256 i; i < handler.principalCount(); i++) {
                owed += core.withdrawableOf(tokenAddr, handler.principalAt(i));
            }
            uint256 held = tokenAddr == address(0) ? address(core).balance : IERC20(tokenAddr).balanceOf(address(core));
            assertEq(held, owed, "P6: NESP balance differs from what it owes");
        }
    }

    function afterInvariant() public {
        handler.drain();
        _assertNoViolation(6);
        vm.createDir(COVERAGE_DIR, true);
        vm.writeLine(COVERAGE_FILE, handler.coverageJson());
    }

    function _assertNoViolation(uint8 property) internal view {
        assertEq(handler.violations(property), 0, handler.firstViolation(property));
    }

    function _usedNonce(address registry, uint256 agentId, bytes32 nonce) internal view returns (bool) {
        (bool ok, bytes memory ret) = ravenport.staticcall(
            abi.encodeWithSignature("usedNonce(address,uint256,bytes32)", registry, agentId, nonce)
        );
        require(ok, "usedNonce reverted");
        return abi.decode(ret, (bool));
    }

    function _tokenIndex(address tokenAddr) internal view returns (uint256) {
        for (uint256 t; t < 4; t++) {
            if (handler.tokens(t) == tokenAddr) return t;
        }
        revert("unknown token");
    }
}
