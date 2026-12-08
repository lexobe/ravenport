// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Vm } from "forge-std/Vm.sol";
import { stdError } from "forge-std/StdError.sol";
import { RavenportTestBase } from "../RavenportTestBase.sol";
import { Ravenport } from "../../src/Ravenport.sol";
import { RealNesp, INespCore, NespOrder, NespState } from "../helpers/RealNesp.sol";
import { MockIdentityRegistry } from "../mocks/MockIdentityRegistry.sol";
import { ReentrantERC20 } from "../mocks/MockERC20.sol";
import { HookRelay } from "./ComposedHandler.sol";

contract ForceSend {
    constructor(address payable to) payable {
        selfdestruct(to);
    }
}

/// @dev Deterministic probes that pin down the edges of P1-P6 on the real NESPCore: what each property does not
/// cover, and the counterexamples the invariant campaign found. Skipped when .nesp/ has no artifact.
contract ComposedProbesTest is RavenportTestBase {
    INespCore internal core;
    uint256 internal nonceCounter;

    function setUp() public override {
        super.setUp();
        if (!RealNesp.available()) vm.skip(true);
        core = INespCore(RealNesp.deploy(makeAddr("governance")));
        ravenport = _deployProxy(address(core));
        vm.warp(1_750_000_000);
    }

    // ---------------------------------------------------------------- P6 liveness counterexamples

    /// The contractor alone can lock a funded order forever: extendReview to a window whose end overflows uint48,
    /// then markReady. Every exit out of Reviewing computes readyAt + revSec and panics.
    function test_P6Liveness_ContractorLocksEscrowWithOverflowingReviewWindow() public {
        uint256 id = _placeEthWithSeller(_order(address(0)), 1 ether);
        vm.startPrank(seller);
        core.acceptOrder(id);
        core.extendReview(id, type(uint48).max);
        core.markReady(id);
        vm.stopPrank();

        for (uint256 i; i < 3; i++) {
            vm.warp(block.timestamp + 365 days * 100 ** i);
            _expectOverflow(buyer, abi.encodeCall(INespCore.approveReceipt, (id)));
            _expectOverflow(buyer, abi.encodeCall(INespCore.raiseDispute, (id)));
            _expectOverflow(seller, abi.encodeCall(INespCore.raiseDispute, (id)));
            _expectOverflow(seller, abi.encodeCall(INespCore.cancelOrder, (id)));
            _expectOverflow(buyer, abi.encodeCall(INespCore.cancelOrder, (id)));
            _expectOverflow(makeAddr("anyone"), abi.encodeCall(INespCore.timeoutSettle, (id)));
        }
        NespOrder memory o = core.getOrder(id);
        assertEq(o.state, NespState.REVIEWING, "stuck in Reviewing");
        assertEq(o.escrow, 1 ether, "escrow locked");
    }

    /// A dispute window signed at placement whose end overflows uint48 locks the escrow once either side disputes:
    /// settleWithSigs and timeoutForfeit both compute disputeStart + disSec and panic.
    function test_P6Liveness_OverflowingDisputeWindowLocksEscrow() public {
        Ravenport.OrderParams memory order = _order(address(0));
        order.disSec = type(uint48).max;
        uint256 id = _placeEthWithSeller(order, 1 ether);
        vm.prank(seller);
        core.acceptOrder(id);
        vm.prank(buyer);
        core.raiseDispute(id);

        vm.warp(block.timestamp + 365 days * 1000);
        bytes memory settle = abi.encodeCall(
            INespCore.settleWithSigs, (id, 0, buyer, seller, 0, block.timestamp + 1, new bytes(65), new bytes(65))
        );
        _expectOverflow(buyer, settle);
        _expectOverflow(makeAddr("anyone"), abi.encodeCall(INespCore.timeoutForfeit, (id)));
        _expectReverts(buyer, abi.encodeCall(INespCore.cancelOrder, (id)));
        assertEq(core.getOrder(id).state, NespState.DISPUTING, "stuck in Disputing");
        assertEq(core.getOrder(id).escrow, 1 ether, "escrow locked");
    }

    // ---------------------------------------------------------------- P1 edges

    /// The deterministic companion of P1: with the seller's signed auth in hand, a buyer can create the order but
    /// cannot move it out of Initialized except by cancelling, which refunds the whole escrow to the buyer.
    function test_P1_UnacceptedOrderCanOnlyBeCancelledWithFullRefund() public {
        uint256 id = _placeEthWithSeller(_order(address(0)), 1 ether);
        vm.warp(block.timestamp + 3650 days);
        _expectRevertSelector(
            buyer, abi.encodeCall(INespCore.raiseDispute, (id)), bytes4(keccak256("ErrInvalidState()"))
        );
        _expectRevertSelector(
            buyer, abi.encodeCall(INespCore.timeoutForfeit, (id)), bytes4(keccak256("ErrInvalidState()"))
        );
        _expectRevertSelector(
            buyer, abi.encodeCall(INespCore.acceptOrder, (id)), bytes4(keccak256("ErrUnauthorized()"))
        );
        _expectRevertSelector(buyer, abi.encodeCall(INespCore.markReady, (id)), bytes4(keccak256("ErrInvalidState()")));
        _expectRevertSelector(
            buyer, abi.encodeCall(INespCore.approveReceipt, (id)), bytes4(keccak256("ErrInvalidState()"))
        );

        vm.prank(buyer);
        core.cancelOrder(id);
        assertEq(core.getOrder(id).state, NespState.CANCELLED, "Cancelled");
        assertEq(core.withdrawableOf(address(0), buyer), 1 ether, "full refund to the buyer");
    }

    /// P1 holds per (identityRegistry, agentId). Anyone can deploy a registry that reports them as owner of any
    /// agentId; the order then binds that registry, not the real one, so the trust assumption is the registry.
    function test_P1_FakeRegistryBindsItselfNotTheRealAgent() public {
        address attacker;
        uint256 attackerKey;
        (attacker, attackerKey) = makeAddrAndKey("attacker");
        MockIdentityRegistry fake = new MockIdentityRegistry();
        fake.mint(attacker, SELLER_AGENT);

        Ravenport.OrderParams memory order = _order(address(0));
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        Ravenport.AgentOrderAuth memory auth = _realAuth(CONTRACTOR, SELLER_AGENT, order, listing);
        auth.identityRegistry = address(fake);
        Ravenport.AgentSlot memory slot = _slot(attackerKey, auth);

        vm.recordLogs();
        vm.prank(buyer);
        ravenport.placeOrder(order, _noSlot(), slot, listing, 0);
        (address contractorRegistry, address contractorOwner, uint256 contractorAgentId) =
            _placedContractor(vm.getRecordedLogs());

        assertEq(contractorAgentId, SELLER_AGENT, "same agentId number");
        assertEq(contractorRegistry, address(fake), "but the fake registry, a different agent");
        assertEq(contractorOwner, attacker, "signed by the fake registry's owner");
        assertTrue(contractorRegistry != address(registry), "the real agent is not named");
    }

    // ---------------------------------------------------------------- P5 edge

    /// OrderPlaced records ownerOf at the signature check. A token callback later in the same transaction can move
    /// the agent, so "owner at the end of the transaction or block" is not what OrderPlaced records.
    function test_P5_RecordedOwnerIsOwnerAtCheckNotAtEndOfTx() public {
        ReentrantERC20 hooked = new ReentrantERC20();
        HookRelay relay = new HookRelay();
        address newOwner = makeAddr("newOwner");
        vm.prank(buyerOwner);
        registry.setApprovalForAll(address(relay), true);
        hooked.setHook(
            address(relay), abi.encodeCall(HookRelay.moveAgent, (registry, buyerOwner, newOwner, BUYER_AGENT))
        );

        Ravenport.OrderParams memory order = _order(address(hooked));
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        hooked.mint(buyer, 5e18);
        vm.prank(buyer);
        hooked.approve(address(ravenport), 5e18);

        vm.recordLogs();
        vm.prank(buyer);
        ravenport.placeOrder(
            order,
            _slot(buyerOwnerKey, _realAuth(CLIENT, BUYER_AGENT, order, listing)),
            _slot(sellerOwnerKey, _realAuth(CONTRACTOR, SELLER_AGENT, order, listing)),
            listing,
            5e18
        );
        address clientOwner = _placedClientOwner(vm.getRecordedLogs());

        assertEq(clientOwner, buyerOwner, "OrderPlaced records the owner that signed");
        assertEq(registry.ownerOf(BUYER_AGENT), newOwner, "the agent changed hands inside the same transaction");
    }

    // ---------------------------------------------------------------- P3 edge

    /// An unused auth is checked against the owner at use, not at signing. After a sale it fails; if the agent
    /// comes back to the signer it works again, unless the signer or an interim owner revoked its nonce.
    function test_P3_UnusedAuthRevivesWhenAgentReturnsToSigner() public {
        Ravenport.OrderParams memory order = _order(address(0));
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        Ravenport.AgentSlot memory slot = _slot(sellerOwnerKey, _realAuth(CONTRACTOR, SELLER_AGENT, order, listing));
        address buyerOfAgent = makeAddr("buyerOfAgent");

        vm.prank(sellerOwner);
        registry.transferFrom(sellerOwner, buyerOfAgent, SELLER_AGENT);
        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        vm.prank(buyer);
        ravenport.placeOrder(order, _noSlot(), slot, listing, 0);

        vm.prank(buyerOfAgent);
        registry.transferFrom(buyerOfAgent, sellerOwner, SELLER_AGENT);
        vm.prank(buyer);
        ravenport.placeOrder(order, _noSlot(), slot, listing, 0);
        assertTrue(ravenport.usedNonce(address(registry), SELLER_AGENT, slot.nonce), "the revived auth was consumed");
    }

    // ---------------------------------------------------------------- P2 edge

    /// Tokens sent straight to Ravenport and ETH forced in by selfdestruct stay there; no Ravenport call moves them,
    /// and placeOrder still works and leaves holdings and allowance unchanged.
    function test_P2_DonationsStayAndCallsLeaveHoldingsUnchanged() public {
        token.mint(address(ravenport), 7e18);
        new ForceSend{ value: 3 ether }(payable(address(ravenport)));

        Ravenport.OrderParams memory order = _order(address(token));
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        token.mint(buyer, 5e18);
        vm.prank(buyer);
        token.approve(address(ravenport), 5e18);
        vm.prank(buyer);
        uint256 id = ravenport.placeOrder(
            order, _noSlot(), _slot(sellerOwnerKey, _realAuth(CONTRACTOR, SELLER_AGENT, order, listing)), listing, 5e18
        );
        _placeEthWithSeller(_order(address(0)), 1 ether);

        assertEq(core.getOrder(id).escrow, 5e18, "escrow");
        assertEq(token.balanceOf(address(ravenport)), 7e18, "donated tokens unchanged");
        assertEq(address(ravenport).balance, 3 ether, "forced ETH unchanged");
        assertEq(token.allowance(address(ravenport), address(core)), 0, "no allowance left");
    }

    // ---------------------------------------------------------------- helpers

    function _placeEthWithSeller(Ravenport.OrderParams memory order, uint256 amount) internal returns (uint256) {
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        Ravenport.AgentSlot memory slot = _slot(sellerOwnerKey, _realAuth(CONTRACTOR, SELLER_AGENT, order, listing));
        vm.deal(buyer, amount);
        vm.prank(buyer);
        return ravenport.placeOrder{ value: amount }(order, _noSlot(), slot, listing, amount);
    }

    function _realAuth(
        uint8 role,
        uint256 agentId,
        Ravenport.OrderParams memory order,
        Ravenport.ListingRef memory listing
    ) internal returns (Ravenport.AgentOrderAuth memory auth) {
        auth = _auth(role, agentId, keccak256(abi.encode("probe", nonceCounter++)), order, listing);
        auth.nesp = address(core);
    }

    function _expectOverflow(address caller, bytes memory data) internal {
        vm.prank(caller);
        (bool ok, bytes memory ret) = address(core).call(data);
        assertFalse(ok, "call must revert");
        assertEq(ret, stdError.arithmeticError, "reverts with Panic(0x11) overflow");
    }

    function _expectReverts(address caller, bytes memory data) internal {
        vm.prank(caller);
        (bool ok,) = address(core).call(data);
        assertFalse(ok, "call must revert");
    }

    function _expectRevertSelector(address caller, bytes memory data, bytes4 selector) internal {
        vm.prank(caller);
        (bool ok, bytes memory ret) = address(core).call(data);
        assertFalse(ok, "call must revert");
        assertEq(bytes4(ret), selector, "revert reason");
    }

    function _placedLog(Vm.Log[] memory logs) internal view returns (Vm.Log memory) {
        for (uint256 i; i < logs.length; i++) {
            if (logs[i].emitter == address(ravenport) && logs[i].topics[0] == Ravenport.OrderPlaced.selector) {
                return logs[i];
            }
        }
        revert("no OrderPlaced");
    }

    function _placedContractor(Vm.Log[] memory logs) internal view returns (address, address, uint256) {
        Vm.Log memory l = _placedLog(logs);
        (,,,, address contractorRegistry,, address contractorOwner) =
            abi.decode(l.data, (address, address, address, address, address, address, address));
        return (contractorRegistry, contractorOwner, uint256(l.topics[3]));
    }

    function _placedClientOwner(Vm.Log[] memory logs) internal view returns (address clientOwner) {
        (,,,,, clientOwner,) =
            abi.decode(_placedLog(logs).data, (address, address, address, address, address, address, address));
    }
}
