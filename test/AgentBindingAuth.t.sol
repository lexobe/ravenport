// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Vm, VmSafe } from "forge-std/Vm.sol";
import { RavenportTestBase, Ravenport } from "./RavenportTestBase.sol";
import { MockNESP } from "./mocks/MockNESP.sol";
import { MockIdentityRegistry } from "./mocks/MockIdentityRegistry.sol";
import { RavenportV2 } from "./mocks/RavenportV2.sol";

/// The AgentBinding authorization: an owner's signature binds role, registry, agent, NESP, order, wallet, listing and
/// nonce under the "Ravenport" "2" domain of this chain and proxy. Changing any one of them, or replaying the
/// signature anywhere else, fails ErrBadAuth and spends nothing.
contract AgentBindingAuthTest is RavenportTestBase {
    uint256 internal constant FIELDS = 10;
    uint256 internal constant DOMAIN_FIELDS = 4;

    uint256 internal orderId;
    Ravenport.ListingRef internal service;

    function setUp() public override {
        super.setUp();
        orderId = _createOrder();
        service = _listing(SERVICE);
    }

    function test_DomainIsRavenportVersion2OnThisChainAndProxy() public view {
        (, string memory name, string memory version, uint256 chainId, address verifyingContract,,) =
            ravenport.eip712Domain();
        assertEq(name, "Ravenport");
        assertEq(version, "2");
        assertEq(chainId, block.chainid);
        assertEq(verifyingContract, address(ravenport));
        assertEq(ravenport.AGENT_BINDING_TYPEHASH(), keccak256(bytes(BINDING_TYPE)));
    }

    function testFuzz_BindingDigestMatchesTheBriefTypedData(
        uint8 role,
        uint256 agentId,
        uint256 id,
        address wallet,
        uint8 kind,
        string calldata uri,
        bytes32 hash,
        bytes32 nonce
    ) public view {
        Ravenport.ListingRef memory listing = Ravenport.ListingRef({ kind: kind, uri: uri, contentHash: hash });
        Ravenport.AgentBinding memory b = _binding(role, agentId, id, wallet, listing, nonce);
        assertEq(ravenport.bindingDigest(b), _bindingDigest(b));
        assertEq(ravenport.listingDigest(listing), _listingDigest(listing));
    }

    // One field at a time

    /// Returns `b` with field `field` changed; the values stay plausible (a real agent, a real order, a real wallet).
    function _tamper(Ravenport.AgentBinding memory b, uint256 field)
        internal
        returns (Ravenport.AgentBinding memory t)
    {
        t = Ravenport.AgentBinding(
            b.role,
            b.identityRegistry,
            b.agentId,
            b.nesp,
            b.orderId,
            b.wallet,
            b.listingKind,
            b.listingUri,
            b.listingHash,
            b.nonce
        );
        if (field == 0) t.role = 1 - b.role;
        if (field == 1) t.identityRegistry = address(new MockIdentityRegistry());
        if (field == 2) t.agentId = b.agentId == CLIENT_AGENT ? CONTRACTOR_AGENT : CLIENT_AGENT;
        if (field == 3) t.nesp = address(new MockNESP());
        if (field == 4) t.orderId = b.orderId + 1;
        if (field == 5) t.wallet = b.wallet == client ? contractor : client;
        if (field == 6) t.listingKind = 1 - b.listingKind;
        if (field == 7) t.listingUri = string.concat(b.listingUri, "#x");
        if (field == 8) t.listingHash = keccak256(abi.encode(b.listingHash));
        if (field == 9) t.nonce = keccak256(abi.encode(b.nonce));
    }

    function _tamperedDomain(uint256 field) internal returns (bytes32) {
        if (field == 0) return _domainSeparator("Ravenport ", "2", block.chainid, address(ravenport));
        if (field == 1) return _domainSeparator("Ravenport", "1", block.chainid, address(ravenport));
        if (field == 2) return _domainSeparator("Ravenport", "2", block.chainid + 1, address(ravenport));
        return _domainSeparator("Ravenport", "2", block.chainid, address(_deployProxy(address(nesp))));
    }

    function _call(uint8 role, Ravenport.AgentSlot memory slot) internal {
        if (role == CLIENT) {
            _register(orderId, slot, service);
        } else {
            _bind(orderId, slot, service);
        }
    }

    function _honest(uint8 role) internal returns (Ravenport.AgentBinding memory b, uint256 key) {
        if (role == CONTRACTOR) _register(orderId, _noSlot(), service);
        return role == CLIENT
            ? (_binding(CLIENT, CLIENT_AGENT, orderId, client, service, CLIENT_NONCE), clientOwnerKey)
            : (
                _binding(CONTRACTOR, CONTRACTOR_AGENT, orderId, contractor, service, CONTRACTOR_NONCE),
                contractorOwnerKey
            );
    }

    function _assertNothingBound(uint8 role, Ravenport.AgentBinding memory b) internal view {
        assertFalse(ravenport.usedNonce(b.identityRegistry, b.agentId, b.nonce), "nonce spent");
        Ravenport.Registration memory reg = ravenport.registration(address(nesp), orderId);
        if (role == CLIENT) assertEq(reg.listingDigest, bytes32(0), "registered");
        else assertFalse(reg.contractorBound, "bound");
    }

    function _assertEveryFieldIsSigned(uint8 role) internal {
        (Ravenport.AgentBinding memory b, uint256 key) = _honest(role);
        for (uint256 field; field < FIELDS + DOMAIN_FIELDS; ++field) {
            bytes32 digest =
                field < FIELDS ? _bindingDigest(_tamper(b, field)) : _bindingDigest(b, _tamperedDomain(field - FIELDS));
            vm.expectRevert(Ravenport.ErrBadAuth.selector);
            _call(role, _slotFor(b, _sign(key, digest)));
            _assertNothingBound(role, b);
        }
        _call(role, _signedSlot(key, b));
        assertTrue(ravenport.usedNonce(b.identityRegistry, b.agentId, b.nonce), "honest signature binds");
    }

    function test_ClientSignatureCoversEveryFieldAndTheDomain() public {
        _assertEveryFieldIsSigned(CLIENT);
    }

    function test_ContractorSignatureCoversEveryFieldAndTheDomain() public {
        _assertEveryFieldIsSigned(CONTRACTOR);
    }

    // Replays of a real signature somewhere else

    function test_RevertWhen_ReplayedOnAnotherChain() public {
        Ravenport.AgentSlot memory slot = _clientSlot(orderId, service);
        uint256 home = vm.getChainId();
        vm.chainId(home + 1);
        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        _register(orderId, slot, service);

        vm.chainId(home);
        _register(orderId, slot, service);
    }

    function test_RevertWhen_ReplayedOnAnotherProxy() public {
        Ravenport other = _deployProxy(address(nesp));
        Ravenport.AgentSlot memory slot = _clientSlot(orderId, service);
        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        vm.prank(client);
        other.registerOrder(address(nesp), orderId, slot, service);

        _register(orderId, slot, service);
    }

    function test_RevertWhen_ReplayedAgainstAnotherNesp() public {
        _register(orderId, _noSlot(), service);
        Ravenport.AgentSlot memory slot = _contractorSlot(orderId, service);

        MockNESP newNesp = new MockNESP();
        address v2 = address(new RavenportV2());
        vm.prank(admin);
        ravenport.upgradeToAndCall(v2, abi.encodeCall(RavenportV2.rebindNesp, (address(newNesp))));
        uint256 sameId = _createOrderOn(newNesp, client, contractor);
        assertEq(sameId, orderId);
        vm.prank(client);
        ravenport.registerOrder(address(newNesp), sameId, _noSlot(), service);

        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        vm.prank(contractor);
        ravenport.bindContractor(address(newNesp), sameId, slot, service);
    }

    function test_RevertWhen_ReplayedOnAnotherOrder() public {
        uint256 second = _createOrder();
        _register(orderId, _noSlot(), service);
        _register(second, _noSlot(), service);
        Ravenport.AgentSlot memory slot = _contractorSlot(orderId, service);

        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        _bind(second, slot, service);
        _bind(orderId, slot, service);
    }

    function test_RevertWhen_ClientSignatureUsedForContractorRole() public {
        _register(orderId, _noSlot(), service);
        vm.prank(clientOwner);
        registry.transferFrom(clientOwner, contractorOwner, CLIENT_AGENT);
        Ravenport.AgentBinding memory asClient =
            _binding(CLIENT, CLIENT_AGENT, orderId, contractor, service, CONTRACTOR_NONCE);

        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        _bind(orderId, _signedSlot(contractorOwnerKey, asClient), service);
    }

    function test_RevertWhen_SignatureNamesAnotherWallet() public {
        _register(orderId, _noSlot(), service);
        Ravenport.AgentBinding memory b =
            _binding(CONTRACTOR, CONTRACTOR_AGENT, orderId, stranger, service, CONTRACTOR_NONCE);
        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        _bind(orderId, _signedSlot(contractorOwnerKey, b), service);
    }

    // Nonces and revocation

    function test_RevokeAuthSpendsNonceAndEmits() public {
        vm.recordLogs();
        vm.prank(contractorOwner);
        ravenport.revokeAuth(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE);
        Vm.Log[] memory logs = _ravenportLogs(vm.getRecordedLogs());

        assertEq(logs.length, 1);
        assertEq(logs[0].topics[0], AUTH_REVOKED_TOPIC);
        assertEq(logs[0].topics[1], bytes32(uint256(uint160(address(registry)))));
        assertEq(logs[0].topics[2], bytes32(CONTRACTOR_AGENT));
        assertEq(logs[0].data, abi.encode(CONTRACTOR_NONCE));
        assertTrue(ravenport.usedNonce(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE));

        vm.expectRevert(Ravenport.ErrNonceUsed.selector);
        vm.prank(contractorOwner);
        ravenport.revokeAuth(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE);
    }

    function test_RevertWhen_RevokerIsNotCurrentOwner() public {
        vm.expectRevert(Ravenport.ErrNotAgentOwner.selector);
        vm.prank(stranger);
        ravenport.revokeAuth(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE);

        vm.prank(contractorOwner);
        registry.transferFrom(contractorOwner, stranger, CONTRACTOR_AGENT);
        vm.expectRevert(Ravenport.ErrNotAgentOwner.selector);
        vm.prank(contractorOwner);
        ravenport.revokeAuth(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE);
        assertFalse(ravenport.usedNonce(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE));

        vm.prank(stranger);
        ravenport.revokeAuth(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE);
        assertTrue(ravenport.usedNonce(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE));
    }

    function test_NonceIsScopedToRegistryAndAgent() public {
        MockIdentityRegistry otherRegistry = new MockIdentityRegistry();
        otherRegistry.mint(contractorOwner, CONTRACTOR_AGENT);
        registry.mint(contractorOwner, 23);
        vm.startPrank(contractorOwner);
        ravenport.revokeAuth(address(otherRegistry), CONTRACTOR_AGENT, CONTRACTOR_NONCE);
        ravenport.revokeAuth(address(registry), 23, CONTRACTOR_NONCE);
        vm.stopPrank();

        _register(orderId, _noSlot(), service);
        _bind(orderId, _contractorSlot(orderId, service), service);
        assertTrue(ravenport.registration(address(nesp), orderId).contractorBound);
    }

    function test_SignatureFromPreviousOwnerFailsAfterTransfer() public {
        _register(orderId, _noSlot(), service);
        Ravenport.AgentSlot memory slot = _contractorSlot(orderId, service);
        vm.prank(contractorOwner);
        registry.transferFrom(contractorOwner, stranger, CONTRACTOR_AGENT);

        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        _bind(orderId, slot, service);
    }

    // Every external call Ravenport makes is a static call; nothing outside Ravenport changes

    function _assertOnlyStaticCalls(Vm.AccountAccess[] memory accesses) internal view {
        uint256 staticCalls;
        for (uint256 i; i < accesses.length; ++i) {
            Vm.AccountAccess memory a = accesses[i];
            assertEq(a.value, 0, "value moved");
            for (uint256 j; j < a.storageAccesses.length; ++j) {
                if (a.storageAccesses[j].isWrite) {
                    assertEq(a.storageAccesses[j].account, address(ravenport), "write outside Ravenport");
                }
            }
            if (a.accessor != address(ravenport)) continue;
            bool isCall = a.kind == VmSafe.AccountAccessKind.Call || a.kind == VmSafe.AccountAccessKind.CallCode
                || a.kind == VmSafe.AccountAccessKind.Create || a.kind == VmSafe.AccountAccessKind.SelfDestruct;
            assertFalse(isCall, "Ravenport made a non-static call");
            if (a.kind == VmSafe.AccountAccessKind.StaticCall) ++staticCalls;
        }
        assertGt(staticCalls, 0, "no static call observed");
    }

    function test_RegisterAndBindMakeOnlyStaticCalls() public {
        Ravenport.AgentSlot memory clientSlot = _clientSlot(orderId, service);
        Ravenport.AgentSlot memory contractorSlot = _contractorSlot(orderId, service);

        vm.startStateDiffRecording();
        _register(orderId, clientSlot, service);
        _assertOnlyStaticCalls(vm.stopAndReturnStateDiff());

        vm.startStateDiffRecording();
        _bind(orderId, contractorSlot, service);
        _assertOnlyStaticCalls(vm.stopAndReturnStateDiff());
    }
}
