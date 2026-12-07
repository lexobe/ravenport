// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { RavenportTestBase } from "../RavenportTestBase.sol";
import { Ravenport } from "../../src/Ravenport.sol";
import { RealNesp, INespCore, NespOrder } from "../helpers/RealNesp.sol";

/// @dev Runs Ravenport against the real NESPCore. Skipped when .nesp/ has no artifact.
contract RealNespSmokeTest is RavenportTestBase {
    uint8 internal constant SETTLED = 4;
    INespCore internal core;

    function setUp() public override {
        super.setUp();
        if (!RealNesp.available()) vm.skip(true);
        core = INespCore(RealNesp.deploy(makeAddr("governance")));
        ravenport = _deployProxy(address(core));
    }

    function test_EthServiceOrderLandsInRealNesp() public {
        uint256 orderId = _placeEth(1 ether);

        NespOrder memory o = core.getOrder(orderId);
        assertEq(o.client, buyer, "client is the caller, not Ravenport");
        assertEq(o.contractor, seller, "contractor");
        assertEq(o.tokenAddr, address(0), "token");
        assertEq(o.escrow, 1 ether, "escrow");
        assertEq(o.state, 0, "Initialized");
        assertEq(o.feeRecipient, address(0), "feeRecipient");
        assertEq(o.feeBps, 0, "feeBps");
        assertEq(address(ravenport).balance, 0, "Ravenport holds no ETH");
        assertEq(address(core).balance, 1 ether, "NESP holds the escrow");
    }

    function test_Erc20OrderWithBothAgentsLandsInRealNesp() public {
        Ravenport.OrderParams memory order = _order(address(token));
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        token.mint(buyer, 100e18);

        vm.startPrank(buyer);
        token.approve(address(ravenport), 100e18);
        uint256 orderId = ravenport.placeOrder(
            order,
            _realSlot(buyerOwnerKey, CLIENT, BUYER_AGENT, order, listing),
            _realSlot(sellerOwnerKey, CONTRACTOR, SELLER_AGENT, order, listing),
            listing,
            100e18
        );
        vm.stopPrank();

        assertEq(core.getOrder(orderId).escrow, 100e18, "escrow");
        assertEq(token.balanceOf(address(ravenport)), 0, "Ravenport holds no tokens");
        assertEq(token.balanceOf(address(core)), 100e18, "NESP holds the escrow");
    }

    function test_UnfundedOrderIsFundedDirectlyOnNesp() public {
        uint256 orderId = _placeEth(0);
        vm.deal(buyer, 1 ether);
        vm.prank(buyer);
        core.depositEscrow{ value: 1 ether }(orderId, 1 ether);
        assertEq(core.getOrder(orderId).escrow, 1 ether, "escrow");
    }

    function test_PartiesSettleDirectlyOnNesp() public {
        uint256 orderId = _placeEth(1 ether);

        vm.prank(seller);
        core.acceptOrder(orderId);
        vm.prank(seller);
        core.markReady(orderId);
        vm.prank(buyer);
        core.approveReceipt(orderId);

        assertEq(core.getOrder(orderId).state, SETTLED, "Settled");
        uint256 before = seller.balance;
        vm.prank(seller);
        core.withdraw(address(0));
        assertEq(seller.balance - before, 1 ether, "seller paid");
    }

    function _placeEth(uint256 amount) internal returns (uint256) {
        Ravenport.OrderParams memory order = _order(address(0));
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        Ravenport.AgentSlot memory sellerSlot = _realSlot(sellerOwnerKey, CONTRACTOR, SELLER_AGENT, order, listing);
        vm.deal(buyer, amount);
        vm.prank(buyer);
        return ravenport.placeOrder{ value: amount }(order, _noSlot(), sellerSlot, listing, amount);
    }

    function _realSlot(
        uint256 key,
        uint8 role,
        uint256 agentId,
        Ravenport.OrderParams memory order,
        Ravenport.ListingRef memory listing
    ) internal view returns (Ravenport.AgentSlot memory) {
        Ravenport.AgentOrderAuth memory auth = _auth(
            role, agentId, keccak256(abi.encode(role, agentId)), order, listing
        );
        auth.nesp = address(core);
        return _slot(key, auth);
    }
}
