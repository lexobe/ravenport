// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { ReentrancyGuardTransient } from "@openzeppelin/contracts/utils/ReentrancyGuardTransient.sol";
import { RavenportTestBase, Ravenport } from "./RavenportTestBase.sol";
import { MockERC20, FeeOnTransferERC20, ReentrantERC20 } from "./mocks/MockERC20.sol";

contract FundingTest is RavenportTestBase {
    Ravenport.ListingRef internal service;

    function setUp() public override {
        super.setUp();
        service = _listing(SERVICE);
    }

    function _placeFunded(Ravenport.OrderParams memory order, uint256 amount, uint256 value)
        internal
        returns (uint256)
    {
        Ravenport.AgentSlot memory slot = _sellerSlot(order, service);
        vm.deal(buyer, value);
        vm.prank(buyer);
        return ravenport.placeOrder{ value: value }(order, _noSlot(), slot, service, amount);
    }

    function _expectFundedRevert(bytes4 err, Ravenport.OrderParams memory order, uint256 amount, uint256 value)
        internal
    {
        Ravenport.AgentSlot memory slot = _sellerSlot(order, service);
        vm.deal(buyer, value);
        vm.expectRevert(err);
        vm.prank(buyer);
        ravenport.placeOrder{ value: value }(order, _noSlot(), slot, service, amount);
    }

    function _fundBuyer(MockERC20 asset, uint256 amount) internal {
        asset.mint(buyer, amount);
        vm.prank(buyer);
        asset.approve(address(ravenport), amount);
    }

    // amount = 0

    function test_ZeroAmountCreatesUnfundedOrder() public {
        uint256 ethOrderId = _placeFunded(_order(address(0)), 0, 0);
        _assertHoldsNothing(address(0));

        Ravenport.OrderParams memory tokenOrder = _order(address(token));
        Ravenport.AgentSlot memory slot =
            _slot(sellerOwnerKey, _auth(CONTRACTOR, SELLER_AGENT, "second", tokenOrder, service));
        vm.prank(buyer);
        uint256 tokenOrderId = ravenport.placeOrder(tokenOrder, _noSlot(), slot, service, 0);
        _assertHoldsNothing(address(token));

        _assertNespOrder(ethOrderId, address(0), 0);
        _assertNespOrder(tokenOrderId, address(token), 0);
    }

    function testFuzz_RevertWhen_ZeroAmountCarriesValue(uint256 value) public {
        value = bound(value, 1, 1e30);
        _expectFundedRevert(Ravenport.ErrValueMismatch.selector, _order(address(0)), 0, value);
        _expectFundedRevert(Ravenport.ErrValueMismatch.selector, _order(address(token)), 0, value);
    }

    // ETH

    function testFuzz_EthOrderForwardsValueToEscrow(uint256 amount) public {
        amount = bound(amount, 1, 1e30);
        uint256 orderId = _placeFunded(_order(address(0)), amount, amount);

        _assertNespOrder(orderId, address(0), amount);
        assertEq(address(nesp).balance, amount);
        assertEq(buyer.balance, 0);
        _assertHoldsNothing(address(0));
    }

    function testFuzz_RevertWhen_EthValueDiffersFromAmount(uint256 amount, uint256 value) public {
        amount = bound(amount, 1, 1e30);
        value = bound(value, 0, 1e30);
        vm.assume(value != amount);
        _expectFundedRevert(Ravenport.ErrValueMismatch.selector, _order(address(0)), amount, value);
    }

    // ERC-20

    function testFuzz_TokenOrderMovesExactAmountIntoEscrow(uint256 amount) public {
        amount = bound(amount, 1, 1e30);
        _fundBuyer(token, amount);
        uint256 orderId = _placeFunded(_order(address(token)), amount, 0);

        _assertNespOrder(orderId, address(token), amount);
        assertEq(token.balanceOf(address(nesp)), amount);
        assertEq(token.balanceOf(buyer), 0);
        assertEq(token.allowance(buyer, address(ravenport)), 0);
        _assertHoldsNothing(address(token));
    }

    function test_RevertWhen_TokenOrderCarriesValue() public {
        _fundBuyer(token, 100);
        _expectFundedRevert(Ravenport.ErrValueMismatch.selector, _order(address(token)), 100, 1);
    }

    function test_RevertWhen_TokenChargesTransferFee() public {
        FeeOnTransferERC20 feeToken = new FeeOnTransferERC20();
        _fundBuyer(feeToken, 10_000);
        _expectFundedRevert(Ravenport.ErrTransferMismatch.selector, _order(address(feeToken)), 10_000, 0);
    }

    function test_RevertWhen_NespLeavesTokensInRavenport() public {
        nesp.setPullShortfall(1);
        _fundBuyer(token, 100);
        _expectFundedRevert(Ravenport.ErrTransferMismatch.selector, _order(address(token)), 100, 0);
    }

    function test_RevertWhen_BuyerApprovedLessThanAmount() public {
        token.mint(buyer, 100);
        vm.prank(buyer);
        token.approve(address(ravenport), 99);
        Ravenport.OrderParams memory order = _order(address(token));
        Ravenport.AgentSlot memory slot = _sellerSlot(order, service);
        vm.expectRevert();
        vm.prank(buyer);
        ravenport.placeOrder(order, _noSlot(), slot, service, 100);
    }

    // spec-contract §1: nonce before funds, reentrancy lock

    function test_NonceIsUsedBeforeTokensMove() public {
        ReentrantERC20 observer = new ReentrantERC20();
        observer.setHook(
            address(ravenport), abi.encodeCall(Ravenport.usedNonce, (address(registry), SELLER_AGENT, "seller-nonce"))
        );
        _fundBuyer(observer, 100);
        _placeFunded(_order(address(observer)), 100, 0);

        assertTrue(abi.decode(observer.lastHookResult(), (bool)));
    }

    function test_RevertWhen_TokenReentersPlaceOrder() public {
        ReentrantERC20 attacker = new ReentrantERC20();
        Ravenport.OrderParams memory order = _order(address(attacker));
        Ravenport.AgentSlot memory freshSlot =
            _slot(sellerOwnerKey, _auth(CONTRACTOR, SELLER_AGENT, "reentry", order, service));
        attacker.setHook(
            address(ravenport), abi.encodeCall(Ravenport.placeOrder, (order, _noSlot(), freshSlot, service, 0))
        );
        _fundBuyer(attacker, 100);
        _expectFundedRevert(ReentrancyGuardTransient.ReentrancyGuardReentrantCall.selector, order, 100, 0);
    }

    function test_RevertWhen_TokenReentersRevokeAuth() public {
        ReentrantERC20 attacker = new ReentrantERC20();
        attacker.setHook(
            address(ravenport), abi.encodeCall(Ravenport.revokeAuth, (address(registry), SELLER_AGENT, "other"))
        );
        _fundBuyer(attacker, 100);
        _expectFundedRevert(
            ReentrancyGuardTransient.ReentrancyGuardReentrantCall.selector, _order(address(attacker)), 100, 0
        );
    }
}
