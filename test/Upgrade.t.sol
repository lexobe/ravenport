// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Initializable } from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";
import { OwnableUpgradeable } from "@openzeppelin/contracts-upgradeable/access/OwnableUpgradeable.sol";
import { ERC1967Utils } from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Utils.sol";
import { RavenportTestBase, Ravenport } from "./RavenportTestBase.sol";
import { MockNESP } from "./mocks/MockNESP.sol";
import { RavenportV2 } from "./mocks/RavenportV2.sol";

contract UpgradeTest is RavenportTestBase {
    bytes32 internal constant STORAGE_SLOT =
        keccak256(abi.encode(uint256(keccak256("ravenport.storage.Ravenport")) - 1)) & ~bytes32(uint256(0xff));

    Ravenport.OrderParams internal order;
    Ravenport.ListingRef internal service;

    function setUp() public override {
        super.setUp();
        order = _order(address(0));
        service = _listing(SERVICE);
    }

    function _place(Ravenport.AgentSlot memory contractorAgent) internal returns (uint256) {
        vm.prank(buyer);
        return ravenport.placeOrder(order, _noSlot(), contractorAgent, service, 0);
    }

    function _implementation() internal view returns (address) {
        return address(uint160(uint256(vm.load(address(ravenport), ERC1967Utils.IMPLEMENTATION_SLOT))));
    }

    function _usedNonceSlot(address identityRegistry, uint256 agentId, bytes32 nonce) internal pure returns (bytes32) {
        bytes32 byRegistry = keccak256(abi.encode(identityRegistry, uint256(STORAGE_SLOT) + 1));
        return keccak256(abi.encode(nonce, keccak256(abi.encode(agentId, byRegistry))));
    }

    function test_InitializeBindsNespAndOwner() public view {
        assertEq(ravenport.nesp(), address(nesp));
        assertEq(ravenport.owner(), admin);
    }

    function test_RevertWhen_ProxyIsInitializedAgain() public {
        vm.expectRevert(Initializable.InvalidInitialization.selector);
        ravenport.initialize(makeAddr("otherNesp"), makeAddr("attacker"));
    }

    function test_RevertWhen_ImplementationIsInitialized() public {
        Ravenport implementation = Ravenport(_implementation());
        vm.expectRevert(Initializable.InvalidInitialization.selector);
        implementation.initialize(address(nesp), makeAddr("attacker"));
    }

    function test_RevertWhen_NonOwnerUpgrades() public {
        address newImplementation = address(new RavenportV2());
        address mallory = makeAddr("mallory");
        vm.expectRevert(abi.encodeWithSelector(OwnableUpgradeable.OwnableUnauthorizedAccount.selector, mallory));
        vm.prank(mallory);
        ravenport.upgradeToAndCall(newImplementation, "");
    }

    function test_UpgradeKeepsNespAndUsedNonce() public {
        Ravenport.AgentSlot memory used = _sellerSlot(order, service);
        _place(used);
        vm.prank(sellerOwner);
        ravenport.revokeAuth(address(registry), SELLER_AGENT, "revoked");
        Ravenport.AgentSlot memory unused =
            _slot(sellerOwnerKey, _auth(CONTRACTOR, SELLER_AGENT, "unused", order, service));

        address newImplementation = address(new RavenportV2());
        vm.prank(admin);
        ravenport.upgradeToAndCall(newImplementation, "");

        assertEq(_implementation(), newImplementation);
        assertEq(RavenportV2(address(ravenport)).version(), 2);
        assertEq(ravenport.nesp(), address(nesp));
        assertTrue(ravenport.usedNonce(address(registry), SELLER_AGENT, "seller-nonce"));
        assertTrue(ravenport.usedNonce(address(registry), SELLER_AGENT, "revoked"));
        vm.expectRevert(Ravenport.ErrNonceUsed.selector);
        _place(used);
        assertEq(_place(unused), 2);
    }

    function test_RevertWhen_AuthSignedBeforeNespRebind() public {
        Ravenport.AgentSlot memory oldAuth = _sellerSlot(order, service);
        MockNESP newNesp = new MockNESP();
        address newImplementation = address(new RavenportV2());
        vm.prank(admin);
        ravenport.upgradeToAndCall(newImplementation, abi.encodeCall(RavenportV2.rebindNesp, (address(newNesp))));
        assertEq(ravenport.nesp(), address(newNesp));

        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        _place(oldAuth);

        Ravenport.AgentOrderAuth memory auth = _auth(CONTRACTOR, SELLER_AGENT, "seller-nonce", order, service);
        auth.nesp = address(newNesp);
        uint256 orderId = _place(_slot(sellerOwnerKey, auth));
        assertEq(newNesp.getOrder(orderId).client, buyer);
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

    function test_StorageFollowsErc7201Namespace() public {
        assertEq(address(uint160(uint256(vm.load(address(ravenport), STORAGE_SLOT)))), address(nesp));
        _place(_sellerSlot(order, service));
        assertEq(
            vm.load(address(ravenport), _usedNonceSlot(address(registry), SELLER_AGENT, "seller-nonce")),
            bytes32(uint256(1))
        );
    }

    function test_PlaceOrderWritesOnlyUsedNonce() public {
        Ravenport.AgentSlot memory clientSlot = _buyerSlot(order, service);
        Ravenport.AgentSlot memory contractorSlot = _sellerSlot(order, service);
        vm.record();
        vm.prank(buyer);
        ravenport.placeOrder(order, clientSlot, contractorSlot, service, 0);
        (, bytes32[] memory writes) = vm.accesses(address(ravenport));

        assertEq(writes.length, 2);
        assertEq(writes[0], _usedNonceSlot(address(registry), BUYER_AGENT, "buyer-nonce"));
        assertEq(writes[1], _usedNonceSlot(address(registry), SELLER_AGENT, "seller-nonce"));
    }

    function test_RevertWhen_EthSentDirectly() public {
        vm.deal(buyer, 1 ether);
        vm.prank(buyer);
        (bool ok,) = address(ravenport).call{ value: 1 ether }("");
        assertFalse(ok);
        assertEq(address(ravenport).balance, 0);
    }

    function test_PublicFunctionsAreExactlyTheSpecSurface() public view {
        string[18] memory expected = [
            "AGENT_ORDER_AUTH_TYPEHASH()",
            "KIND_DEMAND()",
            "KIND_SERVICE()",
            "ROLE_CLIENT()",
            "ROLE_CONTRACTOR()",
            "UPGRADE_INTERFACE_VERSION()",
            "authDigest((uint8,address,uint256,address,address,address,address,uint48,uint48,uint48,uint8,string,bytes32,bytes32))",
            "eip712Domain()",
            "initialize(address,address)",
            "nesp()",
            "owner()",
            "placeOrder((address,address,uint48,uint48,uint48),(address,uint256,bytes32,bytes),(address,uint256,bytes32,bytes),(uint8,string,bytes32),uint256)",
            "proxiableUUID()",
            "renounceOwnership()",
            "revokeAuth(address,uint256,bytes32)",
            "transferOwnership(address)",
            "upgradeToAndCall(address,bytes)",
            "usedNonce(address,uint256,bytes32)"
        ];
        string memory artifact = vm.readFile(string.concat(vm.projectRoot(), "/out/Ravenport.sol/Ravenport.json"));
        string[] memory actual = vm.parseJsonKeys(artifact, ".methodIdentifiers");

        assertEq(actual.length, expected.length);
        for (uint256 i; i < actual.length; ++i) {
            bool listed;
            for (uint256 j; j < expected.length; ++j) {
                listed = listed || keccak256(bytes(actual[i])) == keccak256(bytes(expected[j]));
            }
            assertTrue(listed, actual[i]);
        }
    }
}
