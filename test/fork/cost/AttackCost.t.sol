// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Vm } from "forge-std/Vm.sol";
import { IERC20 } from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import { TimelockController } from "@openzeppelin/contracts/governance/TimelockController.sol";
import { Ravenport } from "../../../src/Ravenport.sol";
import { INespCore } from "../../helpers/RealNesp.sol";
import { ForkBase, INespLifecycle } from "../ForkBase.sol";
import { MaliciousRavenport } from "./MaliciousRavenport.sol";

/// @dev Measures what each honest and adversarial path costs on a Base fork with the real 8004
/// registry and NESPCore. Step labels start with who pays: "attacker:", "victim:", "user:" or
/// "anyone:". Results go to experiments/attack-cost/raw/<scenario>.json.
contract AttackCostTest is ForkBase {
    address internal constant USDC = 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913;
    uint256 internal constant ESCROW = 0.01 ether;
    uint256 internal constant ESCROW_USDC = 25e6;
    string internal constant AGENT_URI = "https://agent.example/.well-known/registration.json";

    address internal buyer;
    uint256 internal buyerKey;
    address internal seller;
    uint256 internal sellerKey;
    uint256 internal buyerAgent;
    uint256 internal sellerAgent;

    function setUp() public override {
        super.setUp();
        (buyer, buyerKey) = makeAddrAndKey("buyer");
        (seller, sellerKey) = makeAddrAndKey("seller");
        buyerAgent = _register(buyer);
        sellerAgent = _register(seller);
        vm.deal(buyer, 1 ether);
        vm.deal(seller, 1 ether);
    }

    // ---- Honest baseline ----

    function test_HonestLifecycleEth() public {
        uint256 placedAt = block.timestamp;
        uint256 orderId = _placeBoth("user: buyer placeOrder (ETH, both agents)", buyer, seller, ESCROW);
        vm.warp(block.timestamp + 10 minutes);
        _txOk("user: seller acceptOrder", seller, address(nesp), 0, abi.encodeCall(INespCore.acceptOrder, (orderId)));
        vm.warp(block.timestamp + 1 days);
        _txOk("user: seller markReady", seller, address(nesp), 0, abi.encodeCall(INespCore.markReady, (orderId)));
        vm.warp(block.timestamp + 1 hours);
        _txOk(
            "user: buyer approveReceipt", buyer, address(nesp), 0, abi.encodeCall(INespCore.approveReceipt, (orderId))
        );
        uint256 lockedSeconds = block.timestamp - placedAt;
        _txOk("user: seller withdraw", seller, address(nesp), 0, abi.encodeCall(INespCore.withdraw, (address(0))));

        assertEq(nesp.getOrder(orderId).state, SETTLED, "Settled");
        _nonGasCost("lockedWei", ESCROW);
        _nonGasCost("lockedSeconds", lockedSeconds);
        _writeScenario(
            "honest_lifecycle_eth",
            "honest ETH order, both agents bound; accept after 10 min, ready after 1 day, approve after 1 h"
        );
    }

    function test_HonestLifecycleUsdc() public {
        deal(USDC, buyer, ESCROW_USDC);
        Ravenport.OrderParams memory order = _order(seller, USDC);
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        bytes memory place = _placeOrderData(
            order,
            _eoaSlot(buyerKey, CLIENT, buyerAgent, buyer, order, listing),
            _eoaSlot(sellerKey, CONTRACTOR, sellerAgent, buyer, order, listing),
            listing,
            ESCROW_USDC
        );
        uint256 placedAt = block.timestamp;
        _txOk(
            "user: buyer approve Ravenport for exactly the escrow",
            buyer,
            USDC,
            0,
            abi.encodeCall(IERC20.approve, (address(ravenport), ESCROW_USDC))
        );
        vm.recordLogs();
        _txOk("user: buyer placeOrder (USDC, both agents)", buyer, address(ravenport), 0, place);
        uint256 orderId = _placed(vm.getRecordedLogs()).orderId;
        assertEq(IERC20(USDC).allowance(buyer, address(ravenport)), 0, "approval used up");
        vm.warp(block.timestamp + 10 minutes);
        _txOk("user: seller acceptOrder", seller, address(nesp), 0, abi.encodeCall(INespCore.acceptOrder, (orderId)));
        vm.warp(block.timestamp + 1 days);
        _txOk("user: seller markReady", seller, address(nesp), 0, abi.encodeCall(INespCore.markReady, (orderId)));
        vm.warp(block.timestamp + 1 hours);
        _txOk(
            "user: buyer approveReceipt", buyer, address(nesp), 0, abi.encodeCall(INespCore.approveReceipt, (orderId))
        );
        uint256 lockedSeconds = block.timestamp - placedAt;
        _txOk("user: seller withdraw", seller, address(nesp), 0, abi.encodeCall(INespCore.withdraw, (USDC)));

        assertEq(IERC20(USDC).balanceOf(seller), ESCROW_USDC, "seller paid");
        _nonGasCost("lockedUsdcUnits", ESCROW_USDC);
        _nonGasCost("lockedSeconds", lockedSeconds);
        _writeScenario(
            "honest_lifecycle_usdc",
            "honest USDC order with an exact approval; accept after 10 min, ready after 1 day, approve after 1 h"
        );
    }

    // ---- Sybil identities and wash trading ----

    function test_SybilIdentity() public {
        address main = makeAddr("sybilMain");
        address fresh = makeAddr("sybilFresh");
        vm.deal(main, 1 ether);
        _txOk("attacker: fund a fresh address", main, fresh, 0.0001 ether, "");
        bytes memory ret = _txOk(
            "attacker: register an 8004 identity",
            fresh,
            address(REGISTRY),
            0,
            abi.encodeCall(REGISTRY.register, (AGENT_URI))
        );
        assertEq(REGISTRY.ownerOf(abi.decode(ret, (uint256))), fresh, "new identity");
        _writeScenario("sybil_identity", "one more 8004 identity from a fresh address funded by the attacker");
    }

    function test_WashTradeSameOwner() public {
        (address owner, uint256 key) = makeAddrAndKey("washOwner");
        address sellingWallet = makeAddr("washSellingWallet");
        uint256 agentA = _register(owner);
        uint256 agentB = _register(owner);

        vm.recordLogs();
        _txOk(
            "attacker: placeOrder with zero escrow, both agents owned by one key",
            owner,
            address(ravenport),
            0,
            _serviceOrderData(owner, key, agentA, sellingWallet, key, agentB, 0)
        );
        Placed memory p = _placed(vm.getRecordedLogs());
        assertEq(p.clientOwner, p.contractorOwner, "same owner visible in OrderPlaced");
        _txOk(
            "attacker: acceptOrder", sellingWallet, address(nesp), 0, abi.encodeCall(INespCore.acceptOrder, (p.orderId))
        );
        _txOk(
            "attacker: approveReceipt", owner, address(nesp), 0, abi.encodeCall(INespCore.approveReceipt, (p.orderId))
        );

        assertEq(nesp.getOrder(p.orderId).state, SETTLED, "a settled order with zero escrow");
        _writeScenario(
            "wash_same_owner",
            "one key owns both agents and settles a zero-escrow order; OrderPlaced shows clientOwner == contractorOwner"
        );
    }

    function test_WashTradeDisguised() public {
        (address ownerA, uint256 keyA) = makeAddrAndKey("disguisedA");
        (address ownerB, uint256 keyB) = makeAddrAndKey("disguisedB");
        uint256 agentA = _register(ownerA);
        uint256 agentB = _register(ownerB);
        vm.deal(ownerA, 1 ether);
        _txOk("attacker: fund the second identity's wallet", ownerA, ownerB, 0.0001 ether, "");

        vm.recordLogs();
        _txOk(
            "attacker: placeOrder with real escrow between two owners",
            ownerA,
            address(ravenport),
            ESCROW,
            _serviceOrderData(ownerA, keyA, agentA, ownerB, keyB, agentB, ESCROW)
        );
        Placed memory p = _placed(vm.getRecordedLogs());
        assertTrue(p.clientOwner != p.contractorOwner, "owners differ, so the owner field does not link them");
        uint256 placedAt = block.timestamp;
        _txOk("attacker: acceptOrder", ownerB, address(nesp), 0, abi.encodeCall(INespCore.acceptOrder, (p.orderId)));
        _txOk(
            "attacker: approveReceipt", ownerA, address(nesp), 0, abi.encodeCall(INespCore.approveReceipt, (p.orderId))
        );
        _txOk(
            "attacker: withdraw escrow back", ownerB, address(nesp), 0, abi.encodeCall(INespCore.withdraw, (address(0)))
        );

        assertEq(nesp.getOrder(p.orderId).state, SETTLED, "Settled");
        _nonGasCost("lockedWei", ESCROW);
        _nonGasCost("lockedSeconds", block.timestamp - placedAt);
        _writeScenario(
            "wash_disguised", "two owner keys of one person trade real escrow; the escrow returns, only gas is spent"
        );
    }

    // ---- Griefing ----

    function test_BuyerForcesForfeit() public {
        uint256 orderId = _placeBoth("attacker: buyer placeOrder (ETH)", buyer, seller, ESCROW);
        uint256 placedAt = block.timestamp;
        _txOk("victim: seller acceptOrder", seller, address(nesp), 0, abi.encodeCall(INespCore.acceptOrder, (orderId)));
        _txOk(
            "attacker: buyer raiseDispute",
            buyer,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.raiseDispute, (orderId))
        );
        _txReverts(
            "victim: seller tries cancelOrder during dispute",
            seller,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.cancelOrder, (orderId)),
            bytes4(keccak256("ErrInvalidState()"))
        );
        vm.warp(block.timestamp + _order(seller, address(0)).disSec);
        _txOk(
            "attacker: timeoutForfeit (anyone may call)",
            buyer,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.timeoutForfeit, (orderId))
        );

        assertEq(nesp.getOrder(orderId).state, FORFEITED, "Forfeited");
        _nonGasCost("attackerEscrowLostWei", ESCROW);
        _nonGasCost("lockedWei", ESCROW);
        _nonGasCost("lockedSeconds", block.timestamp - placedAt);
        _writeScenario(
            "grief_buyer_forfeit",
            "buyer disputes right after acceptance and stays silent; escrow is forfeited after disSec (5 days)"
        );
    }

    function test_BuyerForfeitsZeroEscrowOrder() public {
        uint256 orderId = _placeBoth("attacker: buyer placeOrder with zero escrow", buyer, seller, 0);
        _txOk(
            "victim: seller accepts without checking escrow",
            seller,
            address(nesp),
            0,
            abi.encodeCall(INespCore.acceptOrder, (orderId))
        );
        _txOk(
            "attacker: buyer raiseDispute",
            buyer,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.raiseDispute, (orderId))
        );
        vm.warp(block.timestamp + _order(seller, address(0)).disSec);
        _txOk(
            "attacker: timeoutForfeit",
            buyer,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.timeoutForfeit, (orderId))
        );

        assertEq(nesp.getOrder(orderId).state, FORFEITED, "Forfeited with nothing at stake");
        _writeScenario(
            "grief_buyer_zero_escrow",
            "if the seller accepts a zero-escrow order, the buyer gets a forfeit on the seller's agent for gas only"
        );
    }

    function test_SellerForcesForfeit() public {
        uint256 orderId = _placeBoth("victim: buyer placeOrder (ETH)", buyer, seller, ESCROW);
        uint256 placedAt = block.timestamp;
        _txOk(
            "attacker: seller acceptOrder", seller, address(nesp), 0, abi.encodeCall(INespCore.acceptOrder, (orderId))
        );
        _txOk(
            "attacker: seller raiseDispute",
            seller,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.raiseDispute, (orderId))
        );
        _txReverts(
            "victim: buyer tries cancelOrder during dispute",
            buyer,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.cancelOrder, (orderId)),
            bytes4(keccak256("ErrInvalidState()"))
        );
        vm.warp(block.timestamp + _order(seller, address(0)).disSec);
        _txOk(
            "attacker: timeoutForfeit",
            seller,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.timeoutForfeit, (orderId))
        );

        assertEq(nesp.getOrder(orderId).state, FORFEITED, "Forfeited");
        _nonGasCost("victimEscrowLostWei", ESCROW);
        _nonGasCost("lockedWei", ESCROW);
        _nonGasCost("lockedSeconds", block.timestamp - placedAt);
        _writeScenario(
            "grief_seller_forfeit",
            "seller accepts, disputes and stays silent; the buyer's escrow is forfeited and the seller risks only gas"
        );
    }

    // ---- Smear without acceptance ----

    function test_SmearWithoutAcceptance() public {
        (address attacker, uint256 attackerKey) = makeAddrAndKey("smearer");
        uint256 attackerAgent = _register(attacker);
        vm.deal(attacker, 1 ether);
        bytes4 invalidState = bytes4(keccak256("ErrInvalidState()"));

        _txReverts(
            "attacker: placeOrder naming the victim's agent with the attacker's own signature",
            attacker,
            address(ravenport),
            ESCROW,
            _serviceOrderData(attacker, 0, 0, seller, attackerKey, sellerAgent, ESCROW),
            Ravenport.ErrBadAuth.selector
        );
        _txReverts(
            "attacker: placeOrder on the victim's service without the seller slot",
            attacker,
            address(ravenport),
            ESCROW,
            _serviceOrderData(attacker, 0, 0, seller, 0, 0, ESCROW),
            Ravenport.ErrListingOwnerMissing.selector
        );

        vm.recordLogs();
        _txOk(
            "attacker: placeOrder with an authorization the victim gave during negotiation",
            attacker,
            address(ravenport),
            ESCROW,
            _serviceOrderData(attacker, 0, 0, seller, sellerKey, sellerAgent, ESCROW)
        );
        Vm.Log[] memory placeLogs = vm.getRecordedLogs();
        uint256 orderId = _placed(placeLogs).orderId;
        _txReverts(
            "attacker: raiseDispute before acceptance",
            attacker,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.raiseDispute, (orderId)),
            invalidState
        );
        vm.warp(block.timestamp + 30 days);
        _txReverts(
            "attacker: timeoutForfeit 30 days later",
            attacker,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.timeoutForfeit, (orderId)),
            invalidState
        );
        _txOk(
            "attacker: cancelOrder, escrow refunded",
            attacker,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.cancelOrder, (orderId))
        );
        assertEq(nesp.getOrder(orderId).state, CANCELLED, "Cancelled");
        assertEq(nesp.getOrder(orderId).startTime, 0, "never accepted");
        _assertNoAcceptance(placeLogs, orderId);
        _assertNoAcceptance(vm.getRecordedLogs(), orderId);

        _smearOutsideRavenport(attacker, invalidState);
        _smearWalletWithoutAgent(attacker, attackerKey, attackerAgent);
        _writeScenario(
            "smear_without_acceptance",
            "without the seller's acceptance no dispute or forfeit can be recorded; an unaccepted order can only be cancelled"
        );
    }

    function _smearOutsideRavenport(address attacker, bytes4 invalidState) internal {
        vm.recordLogs();
        bytes memory ret = _txOk(
            "attacker: order directly on NESP naming the victim's wallet",
            attacker,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.createOrder, (address(0), seller, 0, 0, 0, address(0), 0))
        );
        assertEq(_ravenportEvents(vm.getRecordedLogs()), 0, "no OrderPlaced: outside the fact graph");
        _txReverts(
            "attacker: raiseDispute on the direct NESP order",
            attacker,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.raiseDispute, (abi.decode(ret, (uint256)))),
            invalidState
        );
    }

    function _smearWalletWithoutAgent(address attacker, uint256 attackerKey, uint256 attackerAgent) internal {
        Ravenport.OrderParams memory order = _order(seller, address(0));
        Ravenport.ListingRef memory demand = _listing(DEMAND);
        Ravenport.AgentSlot memory own = _eoaSlot(attackerKey, CLIENT, attackerAgent, attacker, order, demand);
        vm.recordLogs();
        _txOk(
            "attacker: demand order naming the victim's wallet, seller slot empty",
            attacker,
            address(ravenport),
            0,
            _placeOrderData(order, own, _noSlot(), demand, 0)
        );
        Placed memory p = _placed(vm.getRecordedLogs());
        assertEq(p.contractor, seller, "the victim's wallet appears as contractor");
        assertEq(p.contractorRegistry, address(0), "but no agent is bound");
        assertEq(p.contractorOwner, address(0), "and no owner");
    }

    // ---- Front-running and revocation ----

    function test_FrontRunWithLeakedAuth() public {
        address attacker = makeAddr("frontRunner");
        vm.deal(attacker, 1 ether);
        bytes memory buyerTx = _serviceOrderData(buyer, buyerKey, buyerAgent, seller, sellerKey, sellerAgent, ESCROW);

        _txReverts(
            "attacker: replay the buyer's pending calldata from another address",
            attacker,
            address(ravenport),
            ESCROW,
            buyerTx,
            Ravenport.ErrBadAuth.selector
        );
        _txReverts(
            "attacker: reuse the leaked seller authorization with the attacker's own buyer agent",
            makeAddr("frontRunnerOwner"),
            address(ravenport),
            0,
            _leakedSellerAuthData("frontRunnerOwner"),
            Ravenport.ErrBadAuth.selector
        );
        bytes32 sellerNonce = _auth(CONTRACTOR, sellerAgent, buyer, _order(seller, address(0)), _listing(SERVICE)).nonce;
        assertFalse(ravenport.usedNonce(address(REGISTRY), sellerAgent, sellerNonce), "seller nonce unused");
        _txOk("user: buyer's own transaction still lands", buyer, address(ravenport), ESCROW, buyerTx);
        _writeScenario(
            "frontrun_leaked_auth",
            "a leaked AgentOrderAuth is bound to the buyer's wallet; front-running it reverts and burns no nonce"
        );
    }

    function test_RevokeRaceRevokeLandsFirst() public {
        (bytes memory placeTx, bytes32 nonce) = _sellerOnlyOrder();
        _txOk(
            "victim: seller revokeAuth",
            seller,
            address(ravenport),
            0,
            abi.encodeCall(Ravenport.revokeAuth, (address(REGISTRY), sellerAgent, nonce))
        );
        _txReverts(
            "attacker: buyer placeOrder after the revocation",
            buyer,
            address(ravenport),
            ESCROW,
            placeTx,
            Ravenport.ErrNonceUsed.selector
        );
        _writeScenario(
            "revoke_race_revoke_first",
            "the revocation lands first: the order cannot be placed and the buyer pays for a failed transaction"
        );
    }

    function test_RevokeRaceOrderLandsFirst() public {
        (bytes memory placeTx, bytes32 nonce) = _sellerOnlyOrder();
        vm.recordLogs();
        _txOk("attacker: buyer placeOrder lands first", buyer, address(ravenport), ESCROW, placeTx);
        uint256 orderId = _placed(vm.getRecordedLogs()).orderId;
        _txReverts(
            "victim: seller revokeAuth lands second",
            seller,
            address(ravenport),
            0,
            abi.encodeCall(Ravenport.revokeAuth, (address(REGISTRY), sellerAgent, nonce)),
            Ravenport.ErrNonceUsed.selector
        );
        _txOk(
            "victim: seller cancelOrder, escrow refunded to buyer",
            seller,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.cancelOrder, (orderId))
        );
        assertEq(nesp.getOrder(orderId).state, CANCELLED, "Cancelled before acceptance");
        _writeScenario(
            "revoke_race_order_first",
            "the order lands first: it exists in the fact graph but the seller cancels it before acceptance"
        );
    }

    // ---- Malicious implementation after the timelock ----

    function test_MaliciousUpgradeAfterTimelock() public {
        address victim = makeAddr("lingeringApproval");
        address careful = makeAddr("revokesInTime");
        address thief = makeAddr("thief");
        deal(USDC, victim, 100e6);
        deal(USDC, careful, 100e6);
        vm.prank(victim);
        IERC20(USDC).approve(address(ravenport), 100e6);
        vm.prank(careful);
        IERC20(USDC).approve(address(ravenport), 100e6);
        uint256 orderId = _placeUsdcOrder();
        uint256 nespUsdc = IERC20(USDC).balanceOf(address(nesp));

        bytes memory upgrade = abi.encodeCall(ravenport.upgradeToAndCall, (address(new MaliciousRavenport()), ""));
        _txOk(
            "attacker: timelock proposer schedules the upgrade",
            multisig,
            address(timelock),
            0,
            abi.encodeCall(TimelockController.schedule, (address(ravenport), 0, upgrade, 0, 0, 7 days))
        );
        uint256 scheduledAt = block.timestamp;
        bytes memory execute = abi.encodeCall(TimelockController.execute, (address(ravenport), 0, upgrade, 0, 0));
        vm.warp(scheduledAt + 7 days - 1);
        _txReverts(
            "attacker: execute one second early",
            multisig,
            address(timelock),
            0,
            execute,
            TimelockController.TimelockUnexpectedOperationState.selector
        );
        _txOk(
            "victim: revoke the approval during the delay",
            careful,
            USDC,
            0,
            abi.encodeCall(IERC20.approve, (address(ravenport), 0))
        );
        vm.warp(scheduledAt + 7 days);
        vm.recordLogs();
        _txOk("attacker: execute after 7 days", multisig, address(timelock), 0, execute);
        assertTrue(_upgradedTo(vm.getRecordedLogs()) != address(0), "Upgraded marks the new implementation");

        _txOk(
            "attacker: spend a lingering approval",
            thief,
            address(ravenport),
            0,
            abi.encodeCall(MaliciousRavenport.sweep, (IERC20(USDC), victim, thief))
        );
        _txOk(
            "attacker: spend a revoked approval (moves nothing)",
            thief,
            address(ravenport),
            0,
            abi.encodeCall(MaliciousRavenport.sweep, (IERC20(USDC), careful, thief))
        );
        _txOk(
            "attacker: emit an OrderPlaced no agent signed",
            thief,
            address(ravenport),
            0,
            abi.encodeCall(MaliciousRavenport.forgeOrderPlaced, (999_999, address(REGISTRY), sellerAgent, seller))
        );

        assertEq(IERC20(USDC).balanceOf(thief), 100e6, "lingering approval spent");
        assertEq(IERC20(USDC).balanceOf(careful), 100e6, "revoked approval safe");
        assertEq(IERC20(USDC).balanceOf(address(nesp)), nespUsdc, "escrow in NESP untouched");
        assertEq(nesp.getOrder(orderId).escrow, ESCROW_USDC, "order escrow untouched");
        _txOk(
            "user: escrowed order still settles on NESP",
            seller,
            address(nesp),
            0,
            abi.encodeCall(INespCore.acceptOrder, (orderId))
        );
        _txOk(
            "user: buyer approveReceipt", buyer, address(nesp), 0, abi.encodeCall(INespCore.approveReceipt, (orderId))
        );
        _nonGasCost("victimLossUsdcUnits", 100e6);
        _nonGasCost("delaySeconds", 7 days);
        _writeScenario(
            "malicious_upgrade",
            "after the 7-day delay a malicious implementation spends lingering approvals and forges events; NESP escrow is out of reach"
        );
    }

    // ---- Owner key compromise ----

    function test_OwnerKeyCompromise() public {
        address fakeBuyer = makeAddr("keyThiefBuyer");
        address fakeSeller = makeAddr("keyThiefSeller");
        Ravenport.OrderParams memory order = _order(fakeSeller, address(0));
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        vm.recordLogs();
        _txOk(
            "attacker: placeOrder with the stolen key binding the victim's agent to the attacker's wallet",
            fakeBuyer,
            address(ravenport),
            0,
            _placeOrderData(
                order, _noSlot(), _eoaSlot(sellerKey, CONTRACTOR, sellerAgent, fakeBuyer, order, listing), listing, 0
            )
        );
        Placed memory p = _placed(vm.getRecordedLogs());
        assertEq(p.contractorOwner, seller, "record names the victim's owner");
        _txOk("attacker: acceptOrder", fakeSeller, address(nesp), 0, abi.encodeCall(INespCore.acceptOrder, (p.orderId)));
        _txOk(
            "attacker: raiseDispute",
            fakeBuyer,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.raiseDispute, (p.orderId))
        );
        vm.warp(block.timestamp + order.disSec);
        _txOk(
            "attacker: timeoutForfeit",
            fakeBuyer,
            address(nesp),
            0,
            abi.encodeCall(INespLifecycle.timeoutForfeit, (p.orderId))
        );
        _txOk(
            "attacker: transfer the agent NFT away",
            seller,
            address(REGISTRY),
            0,
            abi.encodeCall(REGISTRY.transferFrom, (seller, fakeSeller, sellerAgent))
        );
        assertEq(nesp.getOrder(p.orderId).state, FORFEITED, "a forfeit on the victim's agent");
        assertEq(REGISTRY.ownerOf(sellerAgent), fakeSeller, "identity taken");
        _writeScenario(
            "owner_key_compromise",
            "with the owner key an attacker records an accepted, disputed, forfeited order on the victim's agent for gas only"
        );
    }

    // ---- helpers ----

    function _placeBoth(string memory step, address client, address contractor, uint256 amount)
        internal
        returns (uint256)
    {
        vm.recordLogs();
        _txOk(
            step,
            client,
            address(ravenport),
            amount,
            _serviceOrderData(client, buyerKey, buyerAgent, contractor, sellerKey, sellerAgent, amount)
        );
        return _placed(vm.getRecordedLogs()).orderId;
    }

    /// @dev The attacker's own valid buyer slot next to the seller slot that was signed for `buyer`.
    function _leakedSellerAuthData(string memory name) internal returns (bytes memory) {
        (address mallory, uint256 malloryKey) = makeAddrAndKey(name);
        uint256 malloryAgent = _register(mallory);
        Ravenport.OrderParams memory order = _order(seller, address(0));
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        Ravenport.AgentSlot memory leaked = _eoaSlot(sellerKey, CONTRACTOR, sellerAgent, buyer, order, listing);
        Ravenport.AgentSlot memory own = _eoaSlot(malloryKey, CLIENT, malloryAgent, mallory, order, listing);
        return _placeOrderData(order, own, leaked, listing, 0);
    }

    function _sellerOnlyOrder() internal view returns (bytes memory placeTx, bytes32 nonce) {
        Ravenport.OrderParams memory order = _order(seller, address(0));
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        Ravenport.AgentSlot memory slot = _eoaSlot(sellerKey, CONTRACTOR, sellerAgent, buyer, order, listing);
        return (_placeOrderData(order, _noSlot(), slot, listing, ESCROW), slot.nonce);
    }

    function _placeUsdcOrder() internal returns (uint256) {
        deal(USDC, buyer, ESCROW_USDC);
        Ravenport.OrderParams memory order = _order(seller, USDC);
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        vm.startPrank(buyer);
        IERC20(USDC).approve(address(ravenport), ESCROW_USDC);
        uint256 orderId = ravenport.placeOrder(
            order, _noSlot(), _eoaSlot(sellerKey, CONTRACTOR, sellerAgent, buyer, order, listing), listing, ESCROW_USDC
        );
        vm.stopPrank();
        return orderId;
    }

    function _assertNoAcceptance(Vm.Log[] memory logs, uint256 orderId) internal view {
        assertEq(_nespEvents(logs, keccak256("Accepted(uint256,uint256)"), orderId), 0, "no Accepted");
        assertEq(_nespEvents(logs, keccak256("DisputeRaised(uint256,address)"), orderId), 0, "no DisputeRaised");
        assertEq(_nespEvents(logs, keccak256("Forfeited(uint256,address,uint256)"), orderId), 0, "no Forfeited");
    }

    function _upgradedTo(Vm.Log[] memory logs) internal view returns (address) {
        for (uint256 i; i < logs.length; ++i) {
            if (logs[i].emitter == address(ravenport) && logs[i].topics[0] == keccak256("Upgraded(address)")) {
                return address(uint160(uint256(logs[i].topics[1])));
            }
        }
        return address(0);
    }
}
