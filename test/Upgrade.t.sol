// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Initializable } from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";
import { OwnableUpgradeable } from "@openzeppelin/contracts-upgradeable/access/OwnableUpgradeable.sol";
import { ERC1967Proxy } from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import { ERC1967Utils } from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Utils.sol";
import { RavenportTestBase, Ravenport } from "./RavenportTestBase.sol";
import { MockNESP } from "./mocks/MockNESP.sol";
import { MockNESPV1 } from "./mocks/MockNESPV1.sol";
import { RavenportV1 } from "./mocks/RavenportV1.sol";
import { RavenportV2 } from "./mocks/RavenportV2.sol";

contract UpgradeTest is RavenportTestBase {
    bytes32 internal constant ROOT =
        keccak256(abi.encode(uint256(keccak256("ravenport.storage.Ravenport")) - 1)) & ~bytes32(uint256(0xff));
    string internal constant AUTH_TYPE_V1 =
        "AgentOrderAuth(uint8 role,address identityRegistry,uint256 agentId,address nesp,address client,address contractor,address tokenAddr,uint48 dueSec,uint48 revSec,uint48 disSec,uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce)";

    function _implementation(address proxy) internal view returns (address) {
        return address(uint160(uint256(vm.load(proxy, ERC1967Utils.IMPLEMENTATION_SLOT))));
    }

    function _registrationSlot(address nesp_, uint256 orderId) internal pure returns (uint256) {
        bytes32 byNesp = keccak256(abi.encode(nesp_, uint256(ROOT) + 2));
        return uint256(keccak256(abi.encode(orderId, byNesp)));
    }

    function _usedNonceSlot(address identityRegistry, uint256 agentId, bytes32 nonce) internal pure returns (bytes32) {
        bytes32 byRegistry = keccak256(abi.encode(identityRegistry, uint256(ROOT) + 1));
        return keccak256(abi.encode(nonce, keccak256(abi.encode(agentId, byRegistry))));
    }

    // Proxy and ownership

    function test_InitializeBindsNespAndOwner() public view {
        assertEq(ravenport.nesp(), address(nesp));
        assertEq(ravenport.owner(), admin);
    }

    function test_RevertWhen_ProxyIsInitializedAgain() public {
        vm.expectRevert(Initializable.InvalidInitialization.selector);
        ravenport.initialize(makeAddr("otherNesp"), makeAddr("attacker"));
    }

    function test_RevertWhen_ImplementationIsInitialized() public {
        Ravenport implementation = Ravenport(_implementation(address(ravenport)));
        vm.expectRevert(Initializable.InvalidInitialization.selector);
        implementation.initialize(address(nesp), makeAddr("attacker"));
    }

    function test_RevertWhen_NonOwnerUpgrades() public {
        address newImplementation = address(new RavenportV2());
        vm.expectRevert(abi.encodeWithSelector(OwnableUpgradeable.OwnableUnauthorizedAccount.selector, stranger));
        vm.prank(stranger);
        ravenport.upgradeToAndCall(newImplementation, "");
    }

    function test_RenounceOwnershipEndsUpgrades() public {
        address newImplementation = address(new RavenportV2());
        vm.prank(admin);
        ravenport.renounceOwnership();
        assertEq(ravenport.owner(), address(0));

        vm.expectRevert(abi.encodeWithSelector(OwnableUpgradeable.OwnableUnauthorizedAccount.selector, admin));
        vm.prank(admin);
        ravenport.upgradeToAndCall(newImplementation, "");
    }

    function test_RevertWhen_EthSentDirectly() public {
        vm.deal(client, 2 ether);
        vm.startPrank(client);
        (bool plain,) = address(ravenport).call{ value: 1 ether }("");
        (bool unknown,) = address(ravenport).call{ value: 1 ether }(hex"12345678");
        vm.stopPrank();
        assertFalse(plain, "receive accepted ETH");
        assertFalse(unknown, "fallback accepted ETH");
        assertEq(address(ravenport).balance, 0);
    }

    function _assertSetEquals(string[] memory actual, string[] memory expected) internal pure {
        assertEq(actual.length, expected.length, "count");
        for (uint256 i; i < actual.length; ++i) {
            bool listed;
            for (uint256 j; j < expected.length; ++j) {
                listed = listed || keccak256(bytes(actual[i])) == keccak256(bytes(expected[j]));
            }
            assertTrue(listed, actual[i]);
        }
    }

    function _artifact() internal view returns (string memory) {
        return vm.readFile(string.concat(vm.projectRoot(), "/out/Ravenport.sol/Ravenport.json"));
    }

    function test_PublicFunctionsAreExactlyTheTwoStepSurface() public view {
        string[] memory expected = new string[](21);
        expected[0] = "AGENT_BINDING_TYPEHASH()";
        expected[1] = "KIND_DEMAND()";
        expected[2] = "KIND_SERVICE()";
        expected[3] = "ROLE_CLIENT()";
        expected[4] = "ROLE_CONTRACTOR()";
        expected[5] = "UPGRADE_INTERFACE_VERSION()";
        expected[6] = "bindContractor(address,uint256,(address,uint256,bytes32,bytes),(uint8,string,bytes32))";
        expected[7] = "bindingDigest((uint8,address,uint256,address,uint256,address,uint8,string,bytes32,bytes32))";
        expected[8] = "eip712Domain()";
        expected[9] = "initialize(address,address)";
        expected[10] = "listingDigest((uint8,string,bytes32))";
        expected[11] = "nesp()";
        expected[12] = "owner()";
        expected[13] = "proxiableUUID()";
        expected[14] = "registerOrder(address,uint256,(address,uint256,bytes32,bytes),(uint8,string,bytes32))";
        expected[15] = "registration(address,uint256)";
        expected[16] = "renounceOwnership()";
        expected[17] = "revokeAuth(address,uint256,bytes32)";
        expected[18] = "transferOwnership(address)";
        expected[19] = "upgradeToAndCall(address,bytes)";
        expected[20] = "usedNonce(address,uint256,bytes32)";
        _assertSetEquals(vm.parseJsonKeys(_artifact(), ".methodIdentifiers"), expected);
    }

    /// Names of the ABI entries of `kind`, only those with `mutability` unless it is empty.
    function _abiNames(string memory kind, string memory mutability) internal view returns (string[] memory names) {
        string memory json = _artifact();
        string[] memory found = new string[](64);
        uint256 n;
        for (uint256 i; vm.keyExistsJson(json, string.concat(".abi[", vm.toString(i), "]")); ++i) {
            string memory entry = string.concat(".abi[", vm.toString(i), "]");
            if (keccak256(bytes(vm.parseJsonString(json, string.concat(entry, ".type")))) != keccak256(bytes(kind))) {
                continue;
            }
            if (
                bytes(mutability).length != 0
                    && keccak256(bytes(vm.parseJsonString(json, string.concat(entry, ".stateMutability"))))
                        != keccak256(bytes(mutability))
            ) continue;
            found[n++] = vm.parseJsonString(json, string.concat(entry, ".name"));
        }
        names = new string[](n);
        for (uint256 i; i < n; ++i) {
            names[i] = found[i];
        }
    }

    /// The brief says no function is payable. OZ's upgradeToAndCall is, and only the owner can reach it.
    function test_OnlyPayableFunctionIsTheOwnerUpgrade() public view {
        string[] memory payable_ = _abiNames("function", "payable");
        assertEq(payable_.length, 1);
        assertEq(payable_[0], "upgradeToAndCall");
    }

    /// upgradeToAndCall is payable only because OpenZeppelin's UUPS entry is. ETH sent with it still cannot stay:
    /// with no init call OpenZeppelin rejects it, and with one the delegatecalled Ravenport function is not payable.
    function test_RevertWhen_UpgradeCarriesEth() public {
        address next = address(new Ravenport());
        vm.deal(admin, 2 ether);

        vm.prank(admin);
        vm.expectRevert(ERC1967Utils.ERC1967NonPayable.selector);
        ravenport.upgradeToAndCall{ value: 1 ether }(next, "");

        vm.prank(admin);
        vm.expectRevert();
        ravenport.upgradeToAndCall{ value: 1 ether }(next, abi.encodeCall(Ravenport.nesp, ()));

        assertEq(address(ravenport).balance, 0);
        vm.prank(admin);
        ravenport.upgradeToAndCall(next, "");
    }

    function test_EventsAreRegisteredBoundRevokedAndOzAdmin() public view {
        string[] memory expected = new string[](7);
        expected[0] = "OrderRegistered";
        expected[1] = "AgentBound";
        expected[2] = "AuthRevoked";
        expected[3] = "Initialized";
        expected[4] = "OwnershipTransferred";
        expected[5] = "Upgraded";
        expected[6] = "EIP712DomainChanged";
        _assertSetEquals(_abiNames("event", ""), expected);
    }

    // Storage: ERC-7201 root holds nesp, usedNonce, registrations, in that order

    function test_StorageFollowsErc7201Namespace() public {
        assertEq(ROOT, bytes32(0x7dca00cf40f19622f905bacde35bde907ca43ef04c6c3a573e8e6c2d0828d300));
        assertEq(address(uint160(uint256(vm.load(address(ravenport), ROOT)))), address(nesp));

        uint256 orderId = _createOrder();
        Ravenport.ListingRef memory service = _listing(SERVICE);
        _register(orderId, _clientSlot(orderId, service), service);
        _bind(orderId, _contractorSlot(orderId, service), service);

        uint256 base = _registrationSlot(address(nesp), orderId);
        assertEq(vm.load(address(ravenport), bytes32(base)), _listingDigest(service), "listingDigest");
        assertEq(
            vm.load(address(ravenport), bytes32(base + 1)),
            bytes32(uint256(uint160(address(registry))) | (uint256(1) << 160)),
            "clientRegistry | contractorBound << 160"
        );
        assertEq(vm.load(address(ravenport), bytes32(base + 2)), bytes32(CLIENT_AGENT), "clientAgentId");
        assertEq(
            vm.load(address(ravenport), _usedNonceSlot(address(registry), CLIENT_AGENT, CLIENT_NONCE)),
            bytes32(uint256(1))
        );
        assertEq(
            vm.load(address(ravenport), _usedNonceSlot(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE)),
            bytes32(uint256(1))
        );
    }

    function _writes() internal view returns (bytes32[] memory writes) {
        (, writes) = vm.accesses(address(ravenport));
    }

    function test_CallsWriteOnlyTheirRegistrationAndNonce() public {
        uint256 orderId = _createOrder();
        uint256 base = _registrationSlot(address(nesp), orderId);
        Ravenport.ListingRef memory service = _listing(SERVICE);
        Ravenport.AgentSlot memory clientSlot = _clientSlot(orderId, service);
        Ravenport.AgentSlot memory contractorSlot = _contractorSlot(orderId, service);

        vm.record();
        _register(orderId, clientSlot, service);
        bytes32[] memory writes = _writes();
        assertEq(writes.length, 4, "register writes");
        assertEq(writes[0], bytes32(base));
        assertEq(writes[1], bytes32(base + 1));
        assertEq(writes[2], bytes32(base + 2));
        assertEq(writes[3], _usedNonceSlot(address(registry), CLIENT_AGENT, CLIENT_NONCE));

        vm.record();
        _bind(orderId, contractorSlot, service);
        writes = _writes();
        assertEq(writes.length, 2, "bind writes");
        assertEq(writes[0], bytes32(base + 1));
        assertEq(writes[1], _usedNonceSlot(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE));
    }

    function test_SelfCallsWriteNoNonce() public {
        uint256 orderId = _createOrder();
        uint256 base = _registrationSlot(address(nesp), orderId);
        Ravenport.ListingRef memory service = _listing(SERVICE);
        registry.mint(client, 1);
        registry.mint(contractor, 2);

        vm.record();
        _register(orderId, _selfSlot(1), service);
        bytes32[] memory writes = _writes();
        assertEq(writes.length, 3, "register writes");
        assertEq(writes[0], bytes32(base));
        assertEq(writes[1], bytes32(base + 1));
        assertEq(writes[2], bytes32(base + 2));

        vm.record();
        _bind(orderId, _selfSlot(2), service);
        writes = _writes();
        assertEq(writes.length, 1, "bind writes");
        assertEq(writes[0], bytes32(base + 1));
    }

    // Upgrade of a proxy that ran the main-branch implementation (54b02f7)

    struct V1Proxy {
        RavenportV1 proxy;
        MockNESPV1 nesp;
        RavenportV1.AgentSlot unusedSlot;
    }

    function _v1Digest(RavenportV1.AgentOrderAuth memory auth, string memory version, address proxy)
        internal
        view
        returns (bytes32)
    {
        bytes32 domain = _domainSeparator("Ravenport", version, block.chainid, proxy);
        return keccak256(abi.encodePacked("\x19\x01", domain, vm.eip712HashStruct(AUTH_TYPE_V1, abi.encode(auth))));
    }

    function _v1Auth(address nesp_, bytes32 nonce) internal view returns (RavenportV1.AgentOrderAuth memory auth) {
        Ravenport.ListingRef memory service = _listing(SERVICE);
        auth.role = CONTRACTOR;
        auth.identityRegistry = address(registry);
        auth.agentId = CONTRACTOR_AGENT;
        auth.nesp = nesp_;
        auth.client = client;
        auth.contractor = contractor;
        auth.listingKind = service.kind;
        auth.listingUri = service.uri;
        auth.listingHash = service.contentHash;
        auth.nonce = nonce;
    }

    function _v1Slot(RavenportV1.AgentOrderAuth memory auth, address proxy)
        internal
        view
        returns (RavenportV1.AgentSlot memory)
    {
        return RavenportV1.AgentSlot({
            identityRegistry: auth.identityRegistry,
            agentId: auth.agentId,
            nonce: auth.nonce,
            signature: _sign(contractorOwnerKey, _v1Digest(auth, "1", proxy))
        });
    }

    /// A V1 proxy where "v1-used" was spent by placeOrder, "v1-revoked" by revokeAuth, and "v1-unused" is signed
    /// but never sent.
    function _runV1() internal returns (V1Proxy memory v1) {
        v1.nesp = new MockNESPV1();
        v1.proxy = RavenportV1(
            address(
                new ERC1967Proxy(
                    address(new RavenportV1()), abi.encodeCall(RavenportV1.initialize, (address(v1.nesp), admin))
                )
            )
        );
        RavenportV1.OrderParams memory params = RavenportV1.OrderParams(contractor, address(0), 0, 0, 0);
        RavenportV1.ListingRef memory service =
            RavenportV1.ListingRef(SERVICE, _listing(SERVICE).uri, _listing(SERVICE).contentHash);
        RavenportV1.AgentSlot memory noSlot;

        vm.prank(client);
        uint256 placed = v1.proxy
            .placeOrder(params, noSlot, _v1Slot(_v1Auth(address(v1.nesp), "v1-used"), address(v1.proxy)), service, 0);
        assertEq(placed, 1);
        vm.prank(contractorOwner);
        v1.proxy.revokeAuth(address(registry), CONTRACTOR_AGENT, "v1-revoked");
        v1.unusedSlot = _v1Slot(_v1Auth(address(v1.nesp), "v1-unused"), address(v1.proxy));
    }

    function test_UpgradeFromV1KeepsNespAndNoncesAndStartsEmpty() public {
        V1Proxy memory v1 = _runV1();
        Ravenport upgraded = Ravenport(address(v1.proxy));
        address newImplementation = address(new Ravenport());

        vm.prank(admin);
        v1.proxy.upgradeToAndCall(newImplementation, "");

        assertEq(_implementation(address(upgraded)), newImplementation);
        assertEq(upgraded.owner(), admin);
        assertEq(upgraded.nesp(), address(v1.nesp), "nesp survives");
        assertTrue(upgraded.usedNonce(address(registry), CONTRACTOR_AGENT, "v1-used"), "spent nonce survives");
        assertTrue(upgraded.usedNonce(address(registry), CONTRACTOR_AGENT, "v1-revoked"), "revoked nonce survives");
        assertFalse(upgraded.usedNonce(address(registry), CONTRACTOR_AGENT, "v1-unused"));
        (, string memory name, string memory version,, address verifyingContract,,) = upgraded.eip712Domain();
        assertEq(name, "Ravenport");
        assertEq(version, "2");
        assertEq(verifyingContract, address(upgraded));

        Ravenport.Registration memory reg = upgraded.registration(address(v1.nesp), 1);
        assertEq(reg.listingDigest, bytes32(0), "V1 order has no registration");
        assertEq(reg.clientRegistry, address(0));
        assertFalse(reg.contractorBound);

        vm.startPrank(contractorOwner);
        vm.expectRevert(Ravenport.ErrNonceUsed.selector);
        upgraded.revokeAuth(address(registry), CONTRACTOR_AGENT, "v1-used");
        vm.expectRevert(Ravenport.ErrNonceUsed.selector);
        upgraded.revokeAuth(address(registry), CONTRACTOR_AGENT, "v1-revoked");
        vm.stopPrank();
    }

    /// The upgraded proxy still points at the pre-two-step NESP, whose 13-field getOrder the new implementation
    /// cannot decode, and the new implementation has no way to point it elsewhere.
    function test_InPlaceUpgradeCannotRegisterOnTheOldNesp() public {
        V1Proxy memory v1 = _runV1();
        Ravenport upgraded = Ravenport(address(v1.proxy));
        address newImplementation = address(new Ravenport());
        vm.prank(admin);
        v1.proxy.upgradeToAndCall(newImplementation, "");

        uint256 id = v1.nesp.createOrderFor(client, address(0), contractor, 0, 0, 0, address(0), 0);
        vm.expectRevert();
        vm.prank(client);
        upgraded.registerOrder(address(v1.nesp), id, _noSlot(), _listing(SERVICE));

        uint256 twoStepId = _createOrder();
        vm.expectRevert(Ravenport.ErrUnsupportedNesp.selector);
        vm.prank(client);
        upgraded.registerOrder(address(nesp), twoStepId, _noSlot(), _listing(SERVICE));
    }

    function _contractorSlotWithNonce(uint256 orderId, bytes32 nonce)
        internal
        view
        returns (Ravenport.AgentSlot memory)
    {
        return _signedSlot(
            contractorOwnerKey, _binding(CONTRACTOR, CONTRACTOR_AGENT, orderId, contractor, _listing(SERVICE), nonce)
        );
    }

    function _upgradeV1ToTwoStepNesp() internal returns (V1Proxy memory v1) {
        v1 = _runV1();
        address v2 = address(new RavenportV2());
        vm.prank(admin);
        v1.proxy.upgradeToAndCall(v2, abi.encodeCall(RavenportV2.rebindNesp, (address(nesp))));
        ravenport = Ravenport(address(v1.proxy));
        assertEq(ravenport.nesp(), address(nesp));
    }

    function test_OldAuthNeverVerifiesAfterUpgrade() public {
        V1Proxy memory v1 = _upgradeV1ToTwoStepNesp();
        uint256 orderId = _createOrder();
        _register(orderId, _noSlot(), _listing(SERVICE));

        Ravenport.AgentSlot memory oldSlot = Ravenport.AgentSlot({
            identityRegistry: v1.unusedSlot.identityRegistry,
            agentId: v1.unusedSlot.agentId,
            nonce: v1.unusedSlot.nonce,
            signature: v1.unusedSlot.signature
        });
        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        _bind(orderId, oldSlot, _listing(SERVICE));
        assertFalse(ravenport.usedNonce(address(registry), CONTRACTOR_AGENT, "v1-unused"));
    }

    function test_DomainVersion2AloneBreaksAV1Signature() public view {
        RavenportV1.AgentOrderAuth memory auth = _v1Auth(address(nesp), "v1-unused");
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(contractorOwnerKey, _v1Digest(auth, "1", address(ravenport)));
        assertEq(ecrecover(_v1Digest(auth, "1", address(ravenport)), v, r, s), contractorOwner);
        assertNotEq(ecrecover(_v1Digest(auth, "2", address(ravenport)), v, r, s), contractorOwner);
    }

    function test_NoncesSpentUnderV1StaySpentForAgentBinding() public {
        _upgradeV1ToTwoStepNesp();
        uint256 orderId = _createOrder();
        _register(orderId, _noSlot(), _listing(SERVICE));

        Ravenport.AgentSlot memory used = _contractorSlotWithNonce(orderId, "v1-used");
        vm.expectRevert(Ravenport.ErrNonceUsed.selector);
        _bind(orderId, used, _listing(SERVICE));
        Ravenport.AgentSlot memory revoked = _contractorSlotWithNonce(orderId, "v1-revoked");
        vm.expectRevert(Ravenport.ErrNonceUsed.selector);
        _bind(orderId, revoked, _listing(SERVICE));

        _bind(orderId, _contractorSlotWithNonce(orderId, "v1-unused"), _listing(SERVICE));
        assertTrue(ravenport.registration(address(nesp), orderId).contractorBound);
        assertTrue(ravenport.usedNonce(address(registry), CONTRACTOR_AGENT, "v1-unused"));
    }
}
