// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { IERC721Errors } from "@openzeppelin/contracts/interfaces/draft-IERC6093.sol";
import { RavenportTestBase, Ravenport } from "./RavenportTestBase.sol";
import { MockIdentityRegistry } from "./mocks/MockIdentityRegistry.sol";
import { MockERC1271Wallet } from "./mocks/MockERC1271Wallet.sol";
import { MockNESP } from "./mocks/MockNESP.sol";

contract PlaceOrderTest is RavenportTestBase {
    event OrderPlaced(
        uint256 indexed orderId,
        uint256 indexed clientAgentId,
        uint256 indexed contractorAgentId,
        address nesp,
        address client,
        address contractor,
        address clientRegistry,
        address contractorRegistry,
        address clientOwner,
        address contractorOwner,
        uint8 listingKind,
        string listingUri,
        bytes32 listingHash
    );
    event AuthRevoked(address indexed identityRegistry, uint256 indexed agentId, bytes32 nonce);

    Ravenport.OrderParams internal order;
    Ravenport.ListingRef internal service;
    Ravenport.ListingRef internal demand;

    function setUp() public override {
        super.setUp();
        order = _order(address(0));
        service = _listing(SERVICE);
        demand = _listing(DEMAND);
    }

    function _place(
        Ravenport.AgentSlot memory clientAgent,
        Ravenport.AgentSlot memory contractorAgent,
        Ravenport.ListingRef memory listing
    ) internal returns (uint256) {
        vm.prank(buyer);
        return ravenport.placeOrder(order, clientAgent, contractorAgent, listing, 0);
    }

    function _expectPlaceRevert(
        bytes4 err,
        Ravenport.AgentSlot memory clientAgent,
        Ravenport.AgentSlot memory contractorAgent,
        Ravenport.ListingRef memory listing
    ) internal {
        vm.expectRevert(err);
        _place(clientAgent, contractorAgent, listing);
    }

    // spec-contract §4 step 1: listing kind and listing owner slot

    function testFuzz_RevertWhen_ListingKindIsNotServiceOrDemand(uint8 kind) public {
        kind = uint8(bound(kind, 2, type(uint8).max));
        Ravenport.ListingRef memory listing = _listing(kind);
        _expectPlaceRevert(
            Ravenport.ErrBadListingKind.selector, _buyerSlot(order, listing), _sellerSlot(order, listing), listing
        );
    }

    function test_RevertWhen_ServiceListingHasNoContractorAgent() public {
        _expectPlaceRevert(Ravenport.ErrListingOwnerMissing.selector, _buyerSlot(order, service), _noSlot(), service);
    }

    function test_RevertWhen_DemandListingHasNoClientAgent() public {
        _expectPlaceRevert(Ravenport.ErrListingOwnerMissing.selector, _noSlot(), _sellerSlot(order, demand), demand);
    }

    function test_ServiceListingAllowsEmptyClientSlot() public {
        vm.expectEmit(address(ravenport));
        emit OrderPlaced(
            1,
            0,
            SELLER_AGENT,
            address(nesp),
            buyer,
            seller,
            address(0),
            address(registry),
            address(0),
            sellerOwner,
            SERVICE,
            service.uri,
            service.contentHash
        );
        _place(_noSlot(), _sellerSlot(order, service), service);
    }

    function test_DemandListingAllowsEmptyContractorSlot() public {
        vm.expectEmit(address(ravenport));
        emit OrderPlaced(
            1,
            BUYER_AGENT,
            0,
            address(nesp),
            buyer,
            seller,
            address(registry),
            address(0),
            buyerOwner,
            address(0),
            DEMAND,
            demand.uri,
            demand.contentHash
        );
        _place(_buyerSlot(order, demand), _noSlot(), demand);
    }

    function test_UnfilledClientSlotRecordsNoAgent() public {
        Ravenport.AgentSlot memory unfilled = _buyerSlot(order, service);
        unfilled.identityRegistry = address(0);

        vm.expectEmit(true, true, true, true, address(ravenport));
        emit OrderPlaced(
            1,
            0,
            SELLER_AGENT,
            address(nesp),
            buyer,
            seller,
            address(0),
            address(registry),
            address(0),
            sellerOwner,
            SERVICE,
            service.uri,
            service.contentHash
        );
        _place(unfilled, _sellerSlot(order, service), service);

        assertFalse(ravenport.usedNonce(address(0), BUYER_AGENT, "buyer-nonce"));
        assertFalse(ravenport.usedNonce(address(registry), BUYER_AGENT, "buyer-nonce"));
    }

    function test_UnfilledContractorSlotRecordsNoAgent() public {
        Ravenport.AgentSlot memory unfilled = _sellerSlot(order, demand);
        unfilled.identityRegistry = address(0);

        vm.expectEmit(true, true, true, true, address(ravenport));
        emit OrderPlaced(
            1,
            BUYER_AGENT,
            0,
            address(nesp),
            buyer,
            seller,
            address(registry),
            address(0),
            buyerOwner,
            address(0),
            DEMAND,
            demand.uri,
            demand.contentHash
        );
        _place(_buyerSlot(order, demand), unfilled, demand);

        assertFalse(ravenport.usedNonce(address(0), SELLER_AGENT, "seller-nonce"));
        assertFalse(ravenport.usedNonce(address(registry), SELLER_AGENT, "seller-nonce"));
    }

    // spec-contract §4 step 2: same agent

    function test_RevertWhen_BothSlotsHoldSameAgent() public {
        Ravenport.AgentSlot memory asClient =
            _slot(sellerOwnerKey, _auth(CLIENT, SELLER_AGENT, "client-side", order, service));
        _expectPlaceRevert(Ravenport.ErrSameAgent.selector, asClient, _sellerSlot(order, service), service);
    }

    function test_SameAgentIdInAnotherRegistryIsAnotherAgent() public {
        MockIdentityRegistry otherRegistry = new MockIdentityRegistry();
        otherRegistry.mint(buyerOwner, SELLER_AGENT);
        Ravenport.AgentOrderAuth memory auth = _auth(CLIENT, SELLER_AGENT, "n", order, service);
        auth.identityRegistry = address(otherRegistry);

        assertEq(_place(_slot(buyerOwnerKey, auth), _sellerSlot(order, service), service), 1);
    }

    // spec-contract §4 step 3 and SPEC §2.2: who signs

    function test_RevertWhen_SignerIsNotAgentOwner() public {
        Ravenport.AgentSlot memory forged =
            _slot(buyerOwnerKey, _auth(CONTRACTOR, SELLER_AGENT, "seller-nonce", order, service));
        _expectPlaceRevert(Ravenport.ErrBadAuth.selector, _noSlot(), forged, service);
    }

    function test_OnlyCurrentOwnerSignsAfterAgentTransfer() public {
        Ravenport.AgentSlot memory oldOwnerSlot = _sellerSlot(order, service);
        (address newOwner, uint256 newOwnerKey) = makeAddrAndKey("newOwner");
        vm.prank(sellerOwner);
        registry.transferFrom(sellerOwner, newOwner, SELLER_AGENT);

        _expectPlaceRevert(Ravenport.ErrBadAuth.selector, _noSlot(), oldOwnerSlot, service);

        Ravenport.AgentSlot memory newOwnerSlot =
            _slot(newOwnerKey, _auth(CONTRACTOR, SELLER_AGENT, "seller-nonce", order, service));
        vm.expectEmit(address(ravenport));
        emit OrderPlaced(
            1,
            0,
            SELLER_AGENT,
            address(nesp),
            buyer,
            seller,
            address(0),
            address(registry),
            address(0),
            newOwner,
            SERVICE,
            service.uri,
            service.contentHash
        );
        _place(_noSlot(), newOwnerSlot, service);
    }

    function test_Erc1271OwnerAuthorizesOrder() public {
        (address walletSigner, uint256 walletSignerKey) = makeAddrAndKey("walletSigner");
        MockERC1271Wallet wallet = new MockERC1271Wallet(walletSigner);
        registry.mint(address(wallet), 99);
        Ravenport.AgentSlot memory slot = _slot(walletSignerKey, _auth(CONTRACTOR, 99, "n", order, service));

        vm.expectEmit(address(ravenport));
        emit OrderPlaced(
            1,
            0,
            99,
            address(nesp),
            buyer,
            seller,
            address(0),
            address(registry),
            address(0),
            address(wallet),
            SERVICE,
            service.uri,
            service.contentHash
        );
        _place(_noSlot(), slot, service);
    }

    function test_RevertWhen_Erc1271OwnerRejectsSignature() public {
        MockERC1271Wallet wallet = new MockERC1271Wallet(makeAddr("walletSigner"));
        registry.mint(address(wallet), 99);
        Ravenport.AgentSlot memory slot = _slot(sellerOwnerKey, _auth(CONTRACTOR, 99, "n", order, service));
        _expectPlaceRevert(Ravenport.ErrBadAuth.selector, _noSlot(), slot, service);
    }

    function test_RevertWhen_AgentIsNotRegistered() public {
        Ravenport.AgentSlot memory slot = _slot(sellerOwnerKey, _auth(CONTRACTOR, 404, "n", order, service));
        vm.expectRevert(abi.encodeWithSelector(IERC721Errors.ERC721NonexistentToken.selector, 404));
        _place(_noSlot(), slot, service);
    }

    function test_RevertWhen_RegistryIsNotAContract() public {
        Ravenport.AgentOrderAuth memory auth = _auth(CONTRACTOR, SELLER_AGENT, "n", order, service);
        auth.identityRegistry = makeAddr("eoa");
        Ravenport.AgentSlot memory slot = _slot(sellerOwnerKey, auth);
        vm.expectRevert();
        _place(_noSlot(), slot, service);
    }

    function test_AgentIdZeroIsAFilledSlot() public {
        registry.mint(sellerOwner, 0);
        Ravenport.AgentSlot memory slot = _slot(sellerOwnerKey, _auth(CONTRACTOR, 0, "n", order, service));
        vm.expectEmit(address(ravenport));
        emit OrderPlaced(
            1,
            0,
            0,
            address(nesp),
            buyer,
            seller,
            address(0),
            address(registry),
            address(0),
            sellerOwner,
            SERVICE,
            service.uri,
            service.contentHash
        );
        _place(_noSlot(), slot, service);
        assertTrue(ravenport.usedNonce(address(registry), 0, "n"));
    }

    // SPEC §2.2: what the signature binds

    function test_RevertWhen_AnotherCallerUsesAuth() public {
        Ravenport.AgentSlot memory slot = _sellerSlot(order, service);
        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        vm.prank(makeAddr("mallory"));
        ravenport.placeOrder(order, _noSlot(), slot, service, 0);
    }

    function test_RevertWhen_ClientAuthFillsContractorSlot() public {
        Ravenport.AgentSlot memory slot =
            _slot(sellerOwnerKey, _auth(CLIENT, SELLER_AGENT, "seller-nonce", order, service));
        _expectPlaceRevert(Ravenport.ErrBadAuth.selector, _noSlot(), slot, service);
    }

    function test_RevertWhen_AuthNamesAnotherNesp() public {
        Ravenport.AgentOrderAuth memory auth = _auth(CONTRACTOR, SELLER_AGENT, "n", order, service);
        auth.nesp = address(new MockNESP());
        _expectPlaceRevert(Ravenport.ErrBadAuth.selector, _noSlot(), _slot(sellerOwnerKey, auth), service);
    }

    function test_RevertWhen_AuthSignedForAnotherChain() public {
        Ravenport.AgentSlot memory clientSlot = _buyerSlot(order, service);
        Ravenport.AgentSlot memory contractorSlot = _sellerSlot(order, service);
        vm.chainId(8453);
        _expectPlaceRevert(Ravenport.ErrBadAuth.selector, clientSlot, contractorSlot, service);
    }

    function test_RevertWhen_AuthSignedForAnotherRavenport() public {
        Ravenport other = _deployProxy(address(nesp));
        Ravenport.AgentOrderAuth memory auth = _auth(CONTRACTOR, SELLER_AGENT, "n", order, service);
        Ravenport.AgentSlot memory slot = _slot(sellerOwnerKey, auth);
        slot.signature = _sign(sellerOwnerKey, _digest(auth, address(other)));
        _expectPlaceRevert(Ravenport.ErrBadAuth.selector, _noSlot(), slot, service);
    }

    function test_RevertWhen_PlacedOrderDiffersFromSignedOrder() public {
        Ravenport.AgentSlot memory clientSlot = _buyerSlot(order, service);
        Ravenport.AgentSlot memory contractorSlot = _sellerSlot(order, service);
        for (uint256 i; i < 8; ++i) {
            Ravenport.OrderParams memory o = order;
            Ravenport.ListingRef memory l = _listing(SERVICE);
            if (i == 0) o.contractor = makeAddr("otherSeller");
            if (i == 1) o.tokenAddr = address(token);
            if (i == 2) o.dueSec += 1;
            if (i == 3) o.revSec += 1;
            if (i == 4) o.disSec += 1;
            if (i == 5) l.kind = DEMAND;
            if (i == 6) l.uri = "https://agent.example/svc-translate-v2.json";
            if (i == 7) l.contentHash = keccak256("listing bytes v2");
            vm.expectRevert(Ravenport.ErrBadAuth.selector);
            vm.prank(buyer);
            ravenport.placeOrder(o, clientSlot, contractorSlot, l, 0);
        }
    }

    function testFuzz_RevertWhen_SignedAuthDiffersInAnyField(uint8 field, bytes32 value) public {
        Ravenport.AgentOrderAuth memory signed = _auth(CONTRACTOR, SELLER_AGENT, "seller-nonce", order, service);
        address valueAddr = address(uint160(uint256(value)));
        field = field % 14;
        if (field == 0) signed.role = uint8(uint256(value));
        if (field == 1) signed.identityRegistry = valueAddr;
        if (field == 2) signed.agentId = uint256(value);
        if (field == 3) signed.nesp = valueAddr;
        if (field == 4) signed.client = valueAddr;
        if (field == 5) signed.contractor = valueAddr;
        if (field == 6) signed.tokenAddr = valueAddr;
        if (field == 7) signed.dueSec = uint48(uint256(value));
        if (field == 8) signed.revSec = uint48(uint256(value));
        if (field == 9) signed.disSec = uint48(uint256(value));
        if (field == 10) signed.listingKind = uint8(uint256(value));
        if (field == 11) signed.listingUri = vm.toString(value);
        if (field == 12) signed.listingHash = value;
        if (field == 13) signed.nonce = value;
        Ravenport.AgentOrderAuth memory placed = _auth(CONTRACTOR, SELLER_AGENT, "seller-nonce", order, service);
        vm.assume(keccak256(abi.encode(signed)) != keccak256(abi.encode(placed)));

        Ravenport.AgentSlot memory slot = _slot(sellerOwnerKey, placed);
        slot.signature = _sign(sellerOwnerKey, _digest(signed, address(ravenport)));
        _expectPlaceRevert(Ravenport.ErrBadAuth.selector, _noSlot(), slot, service);
    }

    function test_ZeroWindowsAreSignedAsZero() public {
        order.dueSec = 0;
        order.revSec = 0;
        order.disSec = 0;
        uint256 orderId = _place(_noSlot(), _sellerSlot(order, service), service);

        MockNESP.Order memory created = nesp.getOrder(orderId);
        assertEq(created.dueSec, nesp.DEFAULT_DUE_SEC());
        assertEq(created.revSec, nesp.DEFAULT_REV_SEC());
        assertEq(created.disSec, nesp.DEFAULT_DIS_SEC());
    }

    // spec-contract §4 step 3: nonces

    function test_PlaceOrderUsesBothNonces() public {
        assertFalse(ravenport.usedNonce(address(registry), BUYER_AGENT, "buyer-nonce"));
        assertFalse(ravenport.usedNonce(address(registry), SELLER_AGENT, "seller-nonce"));
        _place(_buyerSlot(order, service), _sellerSlot(order, service), service);
        assertTrue(ravenport.usedNonce(address(registry), BUYER_AGENT, "buyer-nonce"));
        assertTrue(ravenport.usedNonce(address(registry), SELLER_AGENT, "seller-nonce"));
    }

    function test_SameNonceForTwoAgentsIsTwoAuths() public {
        Ravenport.AgentSlot memory clientSlot = _slot(buyerOwnerKey, _auth(CLIENT, BUYER_AGENT, "n", order, service));
        Ravenport.AgentSlot memory contractorSlot =
            _slot(sellerOwnerKey, _auth(CONTRACTOR, SELLER_AGENT, "n", order, service));
        assertEq(_place(clientSlot, contractorSlot, service), 1);
    }

    function test_RevertWhen_AuthIsReplayed() public {
        Ravenport.AgentSlot memory slot = _sellerSlot(order, service);
        _place(_noSlot(), slot, service);
        _expectPlaceRevert(Ravenport.ErrNonceUsed.selector, _noSlot(), slot, service);
    }

    function test_RevertWhen_ClientAuthIsReplayedWithFreshContractorAuth() public {
        Ravenport.AgentSlot memory clientSlot = _buyerSlot(order, service);
        _place(clientSlot, _sellerSlot(order, service), service);
        Ravenport.AgentSlot memory freshSeller =
            _slot(sellerOwnerKey, _auth(CONTRACTOR, SELLER_AGENT, "fresh", order, service));
        _expectPlaceRevert(Ravenport.ErrNonceUsed.selector, clientSlot, freshSeller, service);
    }

    // spec-contract §5 revokeAuth

    function test_RevokeAuthBlocksPlaceOrder() public {
        Ravenport.AgentSlot memory slot = _sellerSlot(order, service);
        vm.expectEmit(address(ravenport));
        emit AuthRevoked(address(registry), SELLER_AGENT, "seller-nonce");
        vm.prank(sellerOwner);
        ravenport.revokeAuth(address(registry), SELLER_AGENT, "seller-nonce");

        assertTrue(ravenport.usedNonce(address(registry), SELLER_AGENT, "seller-nonce"));
        _expectPlaceRevert(Ravenport.ErrNonceUsed.selector, _noSlot(), slot, service);
    }

    function test_RevertWhen_RevokerIsNotAgentOwner() public {
        vm.expectRevert(Ravenport.ErrNotAgentOwner.selector);
        vm.prank(buyerOwner);
        ravenport.revokeAuth(address(registry), SELLER_AGENT, "seller-nonce");
    }

    function test_RevertWhen_PreviousOwnerRevokes() public {
        address newOwner = makeAddr("newOwner");
        vm.prank(sellerOwner);
        registry.transferFrom(sellerOwner, newOwner, SELLER_AGENT);

        vm.expectRevert(Ravenport.ErrNotAgentOwner.selector);
        vm.prank(sellerOwner);
        ravenport.revokeAuth(address(registry), SELLER_AGENT, "seller-nonce");

        vm.prank(newOwner);
        ravenport.revokeAuth(address(registry), SELLER_AGENT, "seller-nonce");
    }

    function test_RevertWhen_RevokingUsedAuth() public {
        _place(_noSlot(), _sellerSlot(order, service), service);
        vm.expectRevert(Ravenport.ErrNonceUsed.selector);
        vm.prank(sellerOwner);
        ravenport.revokeAuth(address(registry), SELLER_AGENT, "seller-nonce");
    }

    function test_RevertWhen_RevokingTwice() public {
        vm.startPrank(sellerOwner);
        ravenport.revokeAuth(address(registry), SELLER_AGENT, "seller-nonce");
        vm.expectRevert(Ravenport.ErrNonceUsed.selector);
        ravenport.revokeAuth(address(registry), SELLER_AGENT, "seller-nonce");
        vm.stopPrank();
    }

    // spec-contract §4 steps 4 and 5, spec-contract §7

    function test_OrderPlacedRecordsBothAgentsAndOwners() public {
        nesp.createOrderFor(makeAddr("x"), address(0), makeAddr("y"), 0, 0, 0, address(0), 0);
        Ravenport.AgentSlot memory clientSlot = _buyerSlot(order, service);
        Ravenport.AgentSlot memory contractorSlot = _sellerSlot(order, service);

        vm.expectEmit(address(ravenport));
        emit OrderPlaced(
            2,
            BUYER_AGENT,
            SELLER_AGENT,
            address(nesp),
            buyer,
            seller,
            address(registry),
            address(registry),
            buyerOwner,
            sellerOwner,
            SERVICE,
            service.uri,
            service.contentHash
        );
        uint256 orderId = _place(clientSlot, contractorSlot, service);

        assertEq(orderId, 2);
        MockNESP.Order memory created = nesp.getOrder(orderId);
        assertEq(created.client, buyer);
        assertEq(created.contractor, seller);
        assertEq(created.tokenAddr, address(0));
        assertEq(created.dueSec, order.dueSec);
        assertEq(created.revSec, order.revSec);
        assertEq(created.disSec, order.disSec);
        assertEq(created.feeRecipient, address(0));
        assertEq(created.feeBps, 0);
    }

    function test_ChecksRunInSpecOrder() public {
        Ravenport.ListingRef memory badKind = _listing(2);
        _expectPlaceRevert(Ravenport.ErrBadListingKind.selector, _noSlot(), _noSlot(), badKind);

        Ravenport.AgentSlot memory forged =
            _slot(buyerOwnerKey, _auth(CONTRACTOR, SELLER_AGENT, "seller-nonce", order, service));
        Ravenport.AgentSlot memory sameAsForged = forged;
        _expectPlaceRevert(Ravenport.ErrSameAgent.selector, sameAsForged, forged, service);

        vm.prank(sellerOwner);
        ravenport.revokeAuth(address(registry), SELLER_AGENT, "seller-nonce");
        _expectPlaceRevert(Ravenport.ErrBadAuth.selector, _noSlot(), forged, service);
    }

    // spec-contract §6 views and SPEC §2.2 digest

    function test_ConstantsMatchSpec() public view {
        assertEq(ravenport.AGENT_ORDER_AUTH_TYPEHASH(), keccak256(bytes(AUTH_TYPE)));
        assertEq(ravenport.ROLE_CLIENT(), 0);
        assertEq(ravenport.ROLE_CONTRACTOR(), 1);
        assertEq(ravenport.KIND_SERVICE(), 0);
        assertEq(ravenport.KIND_DEMAND(), 1);
    }

    function test_Eip712DomainNamesThisProxy() public view {
        (
            bytes1 fields,
            string memory name,
            string memory version,
            uint256 chainId,
            address verifyingContract,
            bytes32 salt,
            uint256[] memory extensions
        ) = ravenport.eip712Domain();
        assertEq(fields, hex"0f");
        assertEq(name, "Ravenport");
        assertEq(version, "1");
        assertEq(chainId, block.chainid);
        assertEq(verifyingContract, address(ravenport));
        assertEq(salt, bytes32(0));
        assertEq(extensions.length, 0);
    }

    function test_AuthDigestMatchesWalletTypedData() public view {
        Ravenport.OrderParams memory o = _order(address(token));
        Ravenport.AgentOrderAuth memory auth = _auth(CONTRACTOR, SELLER_AGENT, keccak256("nonce"), o, service);
        string memory types = string.concat(
            '"types":{"EIP712Domain":[{"name":"name","type":"string"},{"name":"version","type":"string"},',
            '{"name":"chainId","type":"uint256"},{"name":"verifyingContract","type":"address"}],',
            '"AgentOrderAuth":[{"name":"role","type":"uint8"},{"name":"identityRegistry","type":"address"},',
            '{"name":"agentId","type":"uint256"},{"name":"nesp","type":"address"},{"name":"client","type":"address"},',
            '{"name":"contractor","type":"address"},{"name":"tokenAddr","type":"address"},',
            '{"name":"dueSec","type":"uint48"},{"name":"revSec","type":"uint48"},{"name":"disSec","type":"uint48"},',
            '{"name":"listingKind","type":"uint8"},{"name":"listingUri","type":"string"},',
            '{"name":"listingHash","type":"bytes32"},{"name":"nonce","type":"bytes32"}]}'
        );
        string memory domain = string.concat(
            '"domain":{"name":"Ravenport","version":"1","chainId":',
            vm.toString(block.chainid),
            ',"verifyingContract":"',
            vm.toString(address(ravenport)),
            '"}'
        );
        string memory message = string.concat(
            '"message":{"role":1,"identityRegistry":"',
            vm.toString(address(registry)),
            '","agentId":22,"nesp":"',
            vm.toString(address(nesp)),
            '","client":"',
            vm.toString(buyer),
            '","contractor":"',
            vm.toString(seller),
            '","tokenAddr":"',
            vm.toString(address(token))
        );
        message = string.concat(
            message,
            '","dueSec":259200,"revSec":172800,"disSec":432000,"listingKind":0,',
            '"listingUri":"https://agent.example/svc-translate.json","listingHash":"',
            vm.toString(keccak256("listing bytes v1")),
            '","nonce":"',
            vm.toString(keccak256("nonce")),
            '"}'
        );
        string memory json = string.concat("{", types, ',"primaryType":"AgentOrderAuth",', domain, ",", message, "}");

        assertEq(ravenport.authDigest(auth), vm.eip712HashTypedData(json));
    }

    function testFuzz_AuthDigestIsTheDigestPlaceOrderVerifies(bytes32 nonce, uint48 dueSec, string calldata uri)
        public
    {
        order.dueSec = dueSec;
        service.uri = uri;
        Ravenport.AgentOrderAuth memory auth = _auth(CONTRACTOR, SELLER_AGENT, nonce, order, service);
        bytes32 digest = ravenport.authDigest(auth);
        assertEq(digest, _digest(auth, address(ravenport)));

        Ravenport.AgentSlot memory slot = Ravenport.AgentSlot({
            identityRegistry: address(registry),
            agentId: SELLER_AGENT,
            nonce: nonce,
            signature: _sign(sellerOwnerKey, digest)
        });
        assertEq(_place(_noSlot(), slot, service), 1);
    }
}
