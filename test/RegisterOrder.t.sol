// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Vm } from "forge-std/Vm.sol";
import { RavenportTestBase, Ravenport } from "./RavenportTestBase.sol";
import { MockNESP } from "./mocks/MockNESP.sol";
import { RealNesp } from "./helpers/RealNesp.sol";
import { MockERC1271Wallet } from "./mocks/MockERC1271Wallet.sol";

/// registerOrder: the NESP client of an Initialized, fee-free order on the supported NESP records the ListingRef
/// once, with an optional client agent (required for a demand listing). Design brief rules 1-8.
contract RegisterOrderTest is RavenportTestBase {
    uint256 internal orderId;
    Ravenport.ListingRef internal service;
    Ravenport.ListingRef internal demand;

    function setUp() public override {
        super.setUp();
        orderId = _createOrder();
        service = _listing(SERVICE);
        demand = _listing(DEMAND);
    }

    // Accepted registrations

    function test_ServiceWithoutAgentRecordsListingOnly() public {
        vm.recordLogs();
        _register(orderId, _noSlot(), service);
        Vm.Log[] memory logs = _ravenportLogs(vm.getRecordedLogs());

        assertEq(logs.length, 1, "only OrderRegistered");
        _assertOrderRegisteredLog(logs[0], orderId, service);
        Ravenport.Registration memory reg = ravenport.registration(address(nesp), orderId);
        assertEq(reg.listingDigest, _listingDigest(service));
        assertEq(reg.clientRegistry, address(0));
        assertEq(reg.clientAgentId, 0);
        assertFalse(reg.contractorBound);
    }

    function test_EmptySlotIgnoresAgentIdNonceAndSignature() public {
        Ravenport.AgentSlot memory junk =
            Ravenport.AgentSlot({ identityRegistry: address(0), agentId: 99, nonce: "n", signature: hex"deadbeef" });
        vm.recordLogs();
        _register(orderId, junk, service);

        assertEq(_ravenportLogs(vm.getRecordedLogs()).length, 1, "no AgentBound for an empty slot");
        assertEq(ravenport.registration(address(nesp), orderId).clientAgentId, 0);
        assertFalse(ravenport.usedNonce(address(0), 99, "n"));
    }

    function test_SignedClientAgentBindsAndSpendsNonce() public {
        vm.recordLogs();
        _register(orderId, _clientSlot(orderId, service), service);
        Vm.Log[] memory logs = _ravenportLogs(vm.getRecordedLogs());

        assertEq(logs.length, 2);
        _assertOrderRegisteredLog(logs[0], orderId, service);
        _assertAgentBoundLog(logs[1], orderId, address(registry), CLIENT_AGENT, CLIENT, clientOwner, client);
        Ravenport.Registration memory reg = ravenport.registration(address(nesp), orderId);
        assertEq(reg.clientRegistry, address(registry));
        assertEq(reg.clientAgentId, CLIENT_AGENT);
        assertTrue(ravenport.usedNonce(address(registry), CLIENT_AGENT, CLIENT_NONCE));
    }

    function test_DemandWithSelfOwnedAgentNeedsNoSignatureAndKeepsNonce() public {
        vm.prank(clientOwner);
        registry.transferFrom(clientOwner, client, CLIENT_AGENT);
        Ravenport.AgentSlot memory slot = _selfSlot(CLIENT_AGENT);
        slot.nonce = CLIENT_NONCE;
        slot.signature = hex"00";

        vm.recordLogs();
        _register(orderId, slot, demand);
        Vm.Log[] memory logs = _ravenportLogs(vm.getRecordedLogs());

        _assertAgentBoundLog(logs[1], orderId, address(registry), CLIENT_AGENT, CLIENT, client, client);
        assertFalse(ravenport.usedNonce(address(registry), CLIENT_AGENT, CLIENT_NONCE), "self-call spent a nonce");
    }

    function test_SelfCallIgnoresAnAlreadySpentNonce() public {
        vm.prank(clientOwner);
        registry.transferFrom(clientOwner, client, CLIENT_AGENT);
        vm.prank(client);
        ravenport.revokeAuth(address(registry), CLIENT_AGENT, CLIENT_NONCE);

        Ravenport.AgentSlot memory slot = _selfSlot(CLIENT_AGENT);
        slot.nonce = CLIENT_NONCE;
        _register(orderId, slot, demand);
        assertEq(ravenport.registration(address(nesp), orderId).clientAgentId, CLIENT_AGENT);
    }

    function test_AgentIdZeroIsAnAgent() public {
        registry.mint(clientOwner, 0);
        Ravenport.AgentSlot memory slot =
            _signedSlot(clientOwnerKey, _binding(CLIENT, 0, orderId, client, demand, CLIENT_NONCE));
        _register(orderId, slot, demand);

        Ravenport.Registration memory reg = ravenport.registration(address(nesp), orderId);
        assertEq(reg.clientRegistry, address(registry));
        assertEq(reg.clientAgentId, 0);
        assertTrue(ravenport.usedNonce(address(registry), 0, CLIENT_NONCE));
    }

    function test_Erc1271OwnerSignsThroughItsWallet() public {
        (address signer, uint256 signerKey) = makeAddrAndKey("walletSigner");
        address wallet = address(new MockERC1271Wallet(signer));
        registry.mint(wallet, 40);
        Ravenport.AgentSlot memory slot =
            _signedSlot(signerKey, _binding(CLIENT, 40, orderId, client, demand, CLIENT_NONCE));

        vm.recordLogs();
        _register(orderId, slot, demand);
        _assertAgentBoundLog(
            _ravenportLogs(vm.getRecordedLogs())[1], orderId, address(registry), 40, CLIENT, wallet, client
        );
        assertTrue(ravenport.usedNonce(address(registry), 40, CLIENT_NONCE));
    }

    function test_RecordedOwnerIsOwnerAtRegistrationNotLater() public {
        (address newOwner, uint256 newOwnerKey) = makeAddrAndKey("newOwner");
        Ravenport.AgentBinding memory b = _binding(CLIENT, CLIENT_AGENT, orderId, client, demand, CLIENT_NONCE);
        Ravenport.AgentSlot memory oldOwnerSlot = _signedSlot(clientOwnerKey, b);
        vm.prank(clientOwner);
        registry.transferFrom(clientOwner, newOwner, CLIENT_AGENT);

        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        _register(orderId, oldOwnerSlot, demand);

        vm.recordLogs();
        _register(orderId, _signedSlot(newOwnerKey, b), demand);
        _assertAgentBoundLog(
            _ravenportLogs(vm.getRecordedLogs())[1], orderId, address(registry), CLIENT_AGENT, CLIENT, newOwner, client
        );

        vm.prank(newOwner);
        registry.transferFrom(newOwner, stranger, CLIENT_AGENT);
        Ravenport.Registration memory reg = ravenport.registration(address(nesp), orderId);
        assertEq(reg.clientAgentId, CLIENT_AGENT, "a later transfer leaves the registration alone");
    }

    // Rejected registrations: each leaves no registration and no spent nonce

    function _assertRejected(bytes4 err, address caller, uint256 id, Ravenport.ListingRef memory listing) internal {
        Ravenport.AgentSlot memory slot = _clientSlot(id, listing);
        vm.expectRevert(err);
        vm.prank(caller);
        ravenport.registerOrder(address(nesp), id, slot, listing);
        _assertUnregistered(id);
        assertFalse(ravenport.usedNonce(address(registry), CLIENT_AGENT, CLIENT_NONCE), "rejected call spent nonce");
    }

    function testFuzz_RevertWhen_ListingKindUnknown(uint8 kind) public {
        kind = uint8(bound(kind, 2, type(uint8).max));
        Ravenport.ListingRef memory bad = _listing(kind);
        _assertRejected(Ravenport.ErrBadListingKind.selector, client, orderId, bad);
    }

    function test_RevertWhen_NespIsNotTheSupportedOne() public {
        MockNESP other = new MockNESP();
        uint256 otherId = _createOrderOn(other, client, contractor);
        assertEq(otherId, orderId, "same id on both NESPs");

        vm.expectRevert(Ravenport.ErrUnsupportedNesp.selector);
        vm.prank(client);
        ravenport.registerOrder(address(other), otherId, _noSlot(), service);
        assertEq(ravenport.registration(address(other), otherId).listingDigest, bytes32(0));
        _assertUnregistered(orderId);
    }

    function test_RevertWhen_ContractorRegisters() public {
        _assertRejected(Ravenport.ErrNotClient.selector, contractor, orderId, service);
    }

    function testFuzz_RevertWhen_CallerIsNotClient(address caller) public {
        vm.assume(caller != client);
        _assertRejected(Ravenport.ErrNotClient.selector, caller, orderId, service);
    }

    function testFuzz_RevertWhen_OrderIdUnknown(uint256 id) public {
        vm.assume(id != orderId);
        _assertRejected(Ravenport.ErrNotClient.selector, client, id, service);
    }

    function test_RevertWhen_OrderAccepted() public {
        _accept(orderId);
        _assertRejected(Ravenport.ErrNotInitialized.selector, client, orderId, service);
    }

    function test_RevertWhen_OrderCancelled() public {
        _cancel(orderId);
        _assertRejected(Ravenport.ErrNotInitialized.selector, client, orderId, service);
    }

    function test_RevertWhen_FeeIsSet() public {
        vm.skip(onRealNesp, RealNesp.FEE_CASES_SKIPPED);
        address feeRecipient = makeAddr("feeRecipient");
        uint256[3] memory ids;
        vm.startPrank(client);
        ids[0] = nesp.createOrder(address(0), contractor, 0, 0, 0, feeRecipient, 100, 0);
        ids[1] = nesp.createOrder(address(0), contractor, 0, 0, 0, feeRecipient, 0, 0);
        ids[2] = nesp.createOrder(address(0), contractor, 0, 0, 0, address(0), 1, 0);
        vm.stopPrank();
        for (uint256 i; i < ids.length; ++i) {
            _assertRejected(Ravenport.ErrFeeNotZero.selector, client, ids[i], service);
        }
    }

    function test_RevertWhen_DemandHasNoClientAgent() public {
        vm.expectRevert(Ravenport.ErrListingOwnerMissing.selector);
        _register(orderId, _noSlot(), demand);
        _assertUnregistered(orderId);
    }

    function test_RevertWhen_SignatureIsFromAnotherKey() public {
        Ravenport.AgentSlot memory slot =
            _signedSlot(contractorOwnerKey, _binding(CLIENT, CLIENT_AGENT, orderId, client, service, CLIENT_NONCE));
        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        _register(orderId, slot, service);
        _assertUnregistered(orderId);
        assertFalse(ravenport.usedNonce(address(registry), CLIENT_AGENT, CLIENT_NONCE));
    }

    function test_RevertWhen_AgentDoesNotExist() public {
        Ravenport.AgentSlot memory slot =
            _signedSlot(clientOwnerKey, _binding(CLIENT, 404, orderId, client, service, CLIENT_NONCE));
        vm.expectRevert();
        _register(orderId, slot, service);
        _assertUnregistered(orderId);
    }

    // Once registered, nothing changes the registration

    function test_RevertWhen_SameRegistrationRepeats() public {
        _register(orderId, _noSlot(), service);
        vm.expectRevert(Ravenport.ErrAlreadyRegistered.selector);
        _register(orderId, _noSlot(), service);
    }

    function test_RevertWhen_ConflictingRegistrationFollows() public {
        _register(orderId, _clientSlot(orderId, service), service);
        Ravenport.Registration memory before = ravenport.registration(address(nesp), orderId);

        Ravenport.ListingRef memory other = service;
        other.uri = "https://agent.example/other.json";
        registry.mint(client, 8);
        Ravenport.AgentSlot[3] memory slots = [_noSlot(), _selfSlot(8), _selfSlot(8)];
        Ravenport.ListingRef[3] memory listings = [service, service, other];
        for (uint256 i; i < slots.length; ++i) {
            vm.expectRevert(Ravenport.ErrAlreadyRegistered.selector);
            _register(orderId, slots[i], listings[i]);
        }

        Ravenport.Registration memory reg = ravenport.registration(address(nesp), orderId);
        assertEq(reg.listingDigest, before.listingDigest);
        assertEq(reg.clientRegistry, before.clientRegistry);
        assertEq(reg.clientAgentId, before.clientAgentId);
    }

    function test_RegistrationIsPerOrder() public {
        uint256 second = _createOrder();
        _register(orderId, _noSlot(), service);
        _assertUnregistered(second);
        _register(second, _clientSlot(second, demand), demand);
        assertEq(ravenport.registration(address(nesp), second).listingDigest, _listingDigest(demand));
        assertEq(ravenport.registration(address(nesp), orderId).listingDigest, _listingDigest(service));
    }

    // No funds, no writes outside Ravenport

    function test_RevertWhen_EthAttached() public {
        vm.deal(client, 1 ether);
        vm.prank(client);
        (bool ok,) = address(ravenport).call{ value: 1 }(
            abi.encodeCall(Ravenport.registerOrder, (address(nesp), orderId, _noSlot(), service))
        );
        assertFalse(ok);
        assertEq(address(ravenport).balance, 0);
        _assertUnregistered(orderId);

        _register(orderId, _noSlot(), service);
        assertEq(ravenport.registration(address(nesp), orderId).listingDigest, _listingDigest(service));
    }
}
