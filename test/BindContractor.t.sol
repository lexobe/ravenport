// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Vm } from "forge-std/Vm.sol";
import { RavenportTestBase, Ravenport } from "./RavenportTestBase.sol";
import { MockNESP } from "./mocks/MockNESP.sol";
import { MockIdentityRegistry } from "./mocks/MockIdentityRegistry.sol";
import { MockERC1271Wallet } from "./mocks/MockERC1271Wallet.sol";

/// bindContractor: the NESP contractor of a registered, still Initialized order binds one agent, once, against the
/// registered listing. Design brief bindContractor rules 1-7.
contract BindContractorTest is RavenportTestBase {
    uint256 internal orderId;
    Ravenport.ListingRef internal service;

    function setUp() public override {
        super.setUp();
        orderId = _createOrder();
        service = _listing(SERVICE);
        _register(orderId, _clientSlot(orderId, service), service);
    }

    // Accepted bindings

    function test_SelfOwnedAgentBindsWithoutSignatureOrNonce() public {
        vm.prank(contractorOwner);
        registry.transferFrom(contractorOwner, contractor, CONTRACTOR_AGENT);
        Ravenport.AgentSlot memory slot = _selfSlot(CONTRACTOR_AGENT);
        slot.nonce = CONTRACTOR_NONCE;
        slot.signature = hex"01";

        vm.recordLogs();
        _bind(orderId, slot, service);
        Vm.Log[] memory logs = _ravenportLogs(vm.getRecordedLogs());

        assertEq(logs.length, 1);
        _assertAgentBoundLog(logs[0], orderId, address(registry), CONTRACTOR_AGENT, CONTRACTOR, contractor, contractor);
        assertTrue(ravenport.registration(address(nesp), orderId).contractorBound);
        assertFalse(ravenport.usedNonce(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE), "self-call nonce");
    }

    function test_SignedAgentBindsAndSpendsNonce() public {
        Ravenport.Registration memory before = ravenport.registration(address(nesp), orderId);
        vm.recordLogs();
        _bind(orderId, _contractorSlot(orderId, service), service);
        Vm.Log[] memory logs = _ravenportLogs(vm.getRecordedLogs());

        assertEq(logs.length, 1);
        _assertAgentBoundLog(
            logs[0], orderId, address(registry), CONTRACTOR_AGENT, CONTRACTOR, contractorOwner, contractor
        );
        assertTrue(ravenport.usedNonce(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE));
        Ravenport.Registration memory reg = ravenport.registration(address(nesp), orderId);
        assertTrue(reg.contractorBound);
        assertEq(reg.listingDigest, before.listingDigest, "binding leaves the listing");
        assertEq(reg.clientRegistry, before.clientRegistry, "binding leaves the client agent");
        assertEq(reg.clientAgentId, before.clientAgentId, "binding leaves the client agent");
    }

    function test_Erc1271OwnerSignsThroughItsWallet() public {
        (address signer, uint256 signerKey) = makeAddrAndKey("walletSigner");
        address wallet = address(new MockERC1271Wallet(signer));
        registry.mint(wallet, 41);
        Ravenport.AgentSlot memory slot =
            _signedSlot(signerKey, _binding(CONTRACTOR, 41, orderId, contractor, service, CONTRACTOR_NONCE));
        vm.recordLogs();
        _bind(orderId, slot, service);
        _assertAgentBoundLog(
            _ravenportLogs(vm.getRecordedLogs())[0], orderId, address(registry), 41, CONTRACTOR, wallet, contractor
        );
    }

    function test_ContractorBindsADemandOrder() public {
        uint256 id = _createOrder();
        Ravenport.ListingRef memory demand = _listing(DEMAND);
        _register(id, _signedSlot(clientOwnerKey, _binding(CLIENT, CLIENT_AGENT, id, client, demand, "c2")), demand);
        _bind(id, _contractorSlot(id, demand), demand);
        assertTrue(ravenport.registration(address(nesp), id).contractorBound);
    }

    function test_BindsWhenClientHasNoAgent() public {
        uint256 id = _createOrder();
        _register(id, _noSlot(), service);
        registry.mint(contractorOwner, 0);
        _bind(id, _signedSlot(contractorOwnerKey, _binding(CONTRACTOR, 0, id, contractor, service, "n0")), service);
        assertTrue(ravenport.registration(address(nesp), id).contractorBound);
    }

    function test_SameAgentIdOnAnotherRegistryIsAnotherAgent() public {
        MockIdentityRegistry otherRegistry = new MockIdentityRegistry();
        otherRegistry.mint(contractor, CLIENT_AGENT);
        Ravenport.AgentSlot memory slot = Ravenport.AgentSlot({
            identityRegistry: address(otherRegistry), agentId: CLIENT_AGENT, nonce: 0, signature: ""
        });
        _bind(orderId, slot, service);
        assertTrue(ravenport.registration(address(nesp), orderId).contractorBound);
    }

    function test_ContractorAcceptsOnNespAfterBinding() public {
        _bind(orderId, _contractorSlot(orderId, service), service);
        _accept(orderId);
        assertEq(nesp.getOrder(orderId).state, 1);
        assertTrue(ravenport.registration(address(nesp), orderId).contractorBound);
    }

    // Rejected bindings: each leaves contractorBound false and the nonce unspent

    function _assertRejected(bytes4 err, address caller, uint256 id, Ravenport.ListingRef memory listing) internal {
        Ravenport.AgentSlot memory slot = _contractorSlot(id, listing);
        vm.expectRevert(err);
        vm.prank(caller);
        ravenport.bindContractor(address(nesp), id, slot, listing);
        assertFalse(ravenport.registration(address(nesp), id).contractorBound, "rejected call bound");
        assertFalse(ravenport.usedNonce(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE), "rejected call nonce");
    }

    function test_RevertWhen_SlotHasNoAgent() public {
        vm.expectRevert(Ravenport.ErrNoAgent.selector);
        _bind(orderId, _noSlot(), service);
        assertFalse(ravenport.registration(address(nesp), orderId).contractorBound);
    }

    function test_RevertWhen_NespIsNotTheSupportedOne() public {
        MockNESP other = new MockNESP();
        uint256 otherId = _createOrderOn(other, client, contractor);
        Ravenport.AgentSlot memory slot = _contractorSlot(otherId, service);
        vm.expectRevert(Ravenport.ErrUnsupportedNesp.selector);
        vm.prank(contractor);
        ravenport.bindContractor(address(other), otherId, slot, service);
    }

    function test_RevertWhen_ClientBinds() public {
        _assertRejected(Ravenport.ErrNotContractor.selector, client, orderId, service);
    }

    function testFuzz_RevertWhen_CallerIsNotContractor(address caller) public {
        vm.assume(caller != contractor);
        _assertRejected(Ravenport.ErrNotContractor.selector, caller, orderId, service);
    }

    function testFuzz_RevertWhen_OrderIdUnknown(uint256 id) public {
        vm.assume(id != orderId);
        _assertRejected(Ravenport.ErrNotContractor.selector, contractor, id, service);
    }

    function test_RevertWhen_OrderNotRegistered() public {
        uint256 id = _createOrder();
        _assertRejected(Ravenport.ErrNotRegistered.selector, contractor, id, service);
    }

    function test_RevertWhen_OrderAccepted() public {
        _accept(orderId);
        _assertRejected(Ravenport.ErrNotInitialized.selector, contractor, orderId, service);
    }

    function test_RevertWhen_OrderCancelled() public {
        _cancel(orderId);
        _assertRejected(Ravenport.ErrNotInitialized.selector, contractor, orderId, service);
    }

    function test_RevertWhen_AcceptedBeforeRegistration() public {
        uint256 id = _createOrder();
        _accept(id);
        _assertRejected(Ravenport.ErrNotInitialized.selector, contractor, id, service);
        vm.expectRevert(Ravenport.ErrNotInitialized.selector);
        _register(id, _noSlot(), service);
    }

    function test_RevertWhen_ListingDiffersInAnyField() public {
        Ravenport.ListingRef[3] memory variants = [service, service, service];
        variants[0].kind = DEMAND;
        variants[1].uri = "https://agent.example/svc-translate.json#2";
        variants[2].contentHash = keccak256("listing bytes v2");
        for (uint256 i; i < variants.length; ++i) {
            _assertRejected(Ravenport.ErrListingMismatch.selector, contractor, orderId, variants[i]);
        }
    }

    function test_RevertWhen_SameAgentAsClient() public {
        vm.prank(clientOwner);
        registry.transferFrom(clientOwner, contractor, CLIENT_AGENT);
        vm.expectRevert(Ravenport.ErrSameAgent.selector);
        _bind(orderId, _selfSlot(CLIENT_AGENT), service);
        assertFalse(ravenport.registration(address(nesp), orderId).contractorBound);
    }

    function test_RevertWhen_SignatureIsFromAnotherKey() public {
        Ravenport.AgentSlot memory slot = _signedSlot(
            clientOwnerKey, _binding(CONTRACTOR, CONTRACTOR_AGENT, orderId, contractor, service, CONTRACTOR_NONCE)
        );
        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        _bind(orderId, slot, service);
        assertFalse(ravenport.registration(address(nesp), orderId).contractorBound);
        assertFalse(ravenport.usedNonce(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE));
    }

    // One binding per order

    function test_RevertWhen_BoundTwice() public {
        _bind(orderId, _contractorSlot(orderId, service), service);
        registry.mint(contractor, 23);

        vm.expectRevert(Ravenport.ErrAlreadyBound.selector);
        _bind(orderId, _selfSlot(23), service);
        Ravenport.AgentSlot memory again = _signedSlot(
            contractorOwnerKey, _binding(CONTRACTOR, CONTRACTOR_AGENT, orderId, contractor, service, "second")
        );
        vm.expectRevert(Ravenport.ErrAlreadyBound.selector);
        _bind(orderId, again, service);
        assertFalse(ravenport.usedNonce(address(registry), CONTRACTOR_AGENT, "second"));
    }

    function test_RevertWhen_NonceReusedOnAnotherOrder() public {
        _bind(orderId, _contractorSlot(orderId, service), service);
        uint256 id = _createOrder();
        _register(id, _noSlot(), service);

        vm.expectRevert(Ravenport.ErrNonceUsed.selector);
        _bind(id, _contractorSlot(id, service), service);
    }

    function test_RevertWhen_NonceRevokedBeforeUse() public {
        Ravenport.AgentSlot memory slot = _contractorSlot(orderId, service);
        vm.prank(contractorOwner);
        ravenport.revokeAuth(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE);

        vm.expectRevert(Ravenport.ErrNonceUsed.selector);
        _bind(orderId, slot, service);
        assertFalse(ravenport.registration(address(nesp), orderId).contractorBound);
    }

    function test_RevertWhen_EthAttached() public {
        Ravenport.AgentSlot memory slot = _contractorSlot(orderId, service);
        vm.deal(contractor, 1 ether);
        vm.prank(contractor);
        (bool ok,) = address(ravenport).call{ value: 1 }(
            abi.encodeCall(Ravenport.bindContractor, (address(nesp), orderId, slot, service))
        );
        assertFalse(ok);
        assertEq(address(ravenport).balance, 0);

        _bind(orderId, slot, service);
        assertTrue(ravenport.registration(address(nesp), orderId).contractorBound);
    }
}
