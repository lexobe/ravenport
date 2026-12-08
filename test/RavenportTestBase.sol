// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Test } from "forge-std/Test.sol";
import { Vm } from "forge-std/Vm.sol";
import { ERC1967Proxy } from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import { Ravenport } from "../src/Ravenport.sol";
import { MockNESP } from "./mocks/MockNESP.sol";
import { MockIdentityRegistry } from "./mocks/MockIdentityRegistry.sol";
import { RealNesp } from "./helpers/RealNesp.sol";

/// Shared fixture for the unit suites. Expected EIP-712 digests are built here from the type string in the design
/// brief (lexobe/ravenport#25), never read back from Ravenport, so a contract that hashes the wrong fields fails.
abstract contract RavenportTestBase is Test {
    string internal constant BINDING_TYPE =
        "AgentBinding(uint8 role,address identityRegistry,uint256 agentId,address nesp,uint256 orderId,address wallet,uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce)";
    bytes32 internal constant DOMAIN_TYPEHASH =
        keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)");
    bytes32 internal constant ORDER_REGISTERED_TOPIC =
        keccak256("OrderRegistered(uint256,address,address,uint8,string,bytes32)");
    bytes32 internal constant AGENT_BOUND_TOPIC =
        keccak256("AgentBound(uint256,address,uint256,address,uint8,address,address)");
    bytes32 internal constant AUTH_REVOKED_TOPIC = keccak256("AuthRevoked(address,uint256,bytes32)");

    uint8 internal constant CLIENT = 0;
    uint8 internal constant CONTRACTOR = 1;
    uint8 internal constant SERVICE = 0;
    uint8 internal constant DEMAND = 1;
    uint256 internal constant CLIENT_AGENT = 7;
    uint256 internal constant CONTRACTOR_AGENT = 22;
    bytes32 internal constant CLIENT_NONCE = "client-nonce";
    bytes32 internal constant CONTRACTOR_NONCE = "contractor-nonce";

    Ravenport internal ravenport;
    MockNESP internal nesp;
    MockIdentityRegistry internal registry;
    /// Set by a suite whose _deployNesp returns the real NESPCore: a party then cancels through NESP's own function,
    /// found by name in the artifact, instead of the mock's stand-in.
    bool internal onRealNesp;

    address internal admin = makeAddr("admin");
    address internal client = makeAddr("client");
    address internal contractor = makeAddr("contractor");
    address internal stranger = makeAddr("stranger");
    address internal clientOwner;
    uint256 internal clientOwnerKey;
    address internal contractorOwner;
    uint256 internal contractorOwnerKey;

    function setUp() public virtual {
        nesp = _deployNesp();
        registry = new MockIdentityRegistry();
        ravenport = _deployProxy(address(nesp));
        (clientOwner, clientOwnerKey) = makeAddrAndKey("clientOwner");
        (contractorOwner, contractorOwnerKey) = makeAddrAndKey("contractorOwner");
        registry.mint(clientOwner, CLIENT_AGENT);
        registry.mint(contractorOwner, CONTRACTOR_AGENT);
    }

    /// The NESP every suite runs against. MockNESP has NESP's public ABI (nesp#9), so test/integration reruns each
    /// suite on the real NESPCore by overriding this (and setting onRealNesp).
    function _deployNesp() internal virtual returns (MockNESP) {
        return new MockNESP();
    }

    function _deployProxy(address nesp_) internal returns (Ravenport) {
        ERC1967Proxy proxy =
            new ERC1967Proxy(address(new Ravenport()), abi.encodeCall(Ravenport.initialize, (nesp_, admin)));
        return Ravenport(address(proxy));
    }

    // NESP side

    function _createOrder() internal returns (uint256) {
        return _createOrderOn(nesp, client, contractor);
    }

    function _createOrderOn(MockNESP on, address client_, address contractor_) internal returns (uint256) {
        vm.prank(client_);
        return on.createOrder(address(0), contractor_, 0, 0, 0, address(0), 0, 0);
    }

    function _accept(uint256 orderId) internal {
        vm.prank(contractor);
        nesp.acceptOrder(orderId);
    }

    function _cancel(uint256 orderId) internal {
        _cancelAs(client, orderId);
    }

    /// A party ends an Initialized order on NESP. Cancellation is outside NESP's public ABI, so on the real NESPCore it
    /// is called by name (RealNesp.encode) and on the mock through its own stand-in.
    function _cancelAs(address party, uint256 orderId) internal {
        bytes memory data = onRealNesp
            ? RealNesp.encode("cancelOrder", abi.encode(orderId))
            : abi.encodeCall(MockNESP.mockCancel, (orderId));
        vm.prank(party);
        (bool ok,) = address(nesp).call(data);
        assertTrue(ok, "cancel failed");
    }

    // Listing and binding data

    function _listing(uint8 kind) internal pure returns (Ravenport.ListingRef memory) {
        return Ravenport.ListingRef({
            kind: kind, uri: "https://agent.example/svc-translate.json", contentHash: keccak256("listing bytes v1")
        });
    }

    function _listingDigest(Ravenport.ListingRef memory listing) internal pure returns (bytes32) {
        return keccak256(abi.encode(listing.kind, keccak256(bytes(listing.uri)), listing.contentHash));
    }

    function _binding(
        uint8 role,
        uint256 agentId,
        uint256 orderId,
        address wallet,
        Ravenport.ListingRef memory listing,
        bytes32 nonce
    ) internal view returns (Ravenport.AgentBinding memory) {
        return Ravenport.AgentBinding({
            role: role,
            identityRegistry: address(registry),
            agentId: agentId,
            nesp: address(nesp),
            orderId: orderId,
            wallet: wallet,
            listingKind: listing.kind,
            listingUri: listing.uri,
            listingHash: listing.contentHash,
            nonce: nonce
        });
    }

    function _domainSeparator(string memory name, string memory version, uint256 chainId, address verifyingContract)
        internal
        pure
        returns (bytes32)
    {
        return keccak256(
            abi.encode(DOMAIN_TYPEHASH, keccak256(bytes(name)), keccak256(bytes(version)), chainId, verifyingContract)
        );
    }

    function _bindingDigest(Ravenport.AgentBinding memory b, bytes32 domainSeparator) internal pure returns (bytes32) {
        return
            keccak256(abi.encodePacked("\x19\x01", domainSeparator, vm.eip712HashStruct(BINDING_TYPE, abi.encode(b))));
    }

    function _bindingDigest(Ravenport.AgentBinding memory b) internal view returns (bytes32) {
        return _bindingDigest(b, _domainSeparator("Ravenport", "2", block.chainid, address(ravenport)));
    }

    function _sign(uint256 key, bytes32 digest) internal pure returns (bytes memory) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, digest);
        return abi.encodePacked(r, s, v);
    }

    function _slotFor(Ravenport.AgentBinding memory b, bytes memory signature)
        internal
        pure
        returns (Ravenport.AgentSlot memory)
    {
        return Ravenport.AgentSlot({
            identityRegistry: b.identityRegistry, agentId: b.agentId, nonce: b.nonce, signature: signature
        });
    }

    function _signedSlot(uint256 key, Ravenport.AgentBinding memory b)
        internal
        view
        returns (Ravenport.AgentSlot memory)
    {
        return _slotFor(b, _sign(key, _bindingDigest(b)));
    }

    /// The client agent slot clientOwner signs for `client` on `orderId`.
    function _clientSlot(uint256 orderId, Ravenport.ListingRef memory listing)
        internal
        view
        returns (Ravenport.AgentSlot memory)
    {
        return _signedSlot(clientOwnerKey, _binding(CLIENT, CLIENT_AGENT, orderId, client, listing, CLIENT_NONCE));
    }

    /// The contractor agent slot contractorOwner signs for `contractor` on `orderId`.
    function _contractorSlot(uint256 orderId, Ravenport.ListingRef memory listing)
        internal
        view
        returns (Ravenport.AgentSlot memory)
    {
        return _signedSlot(
            contractorOwnerKey, _binding(CONTRACTOR, CONTRACTOR_AGENT, orderId, contractor, listing, CONTRACTOR_NONCE)
        );
    }

    /// A slot for an agent the calling wallet owns: no nonce, no signature.
    function _selfSlot(uint256 agentId) internal view returns (Ravenport.AgentSlot memory) {
        return Ravenport.AgentSlot({ identityRegistry: address(registry), agentId: agentId, nonce: 0, signature: "" });
    }

    function _noSlot() internal pure returns (Ravenport.AgentSlot memory empty) { }

    // Ravenport calls

    function _register(uint256 orderId, Ravenport.AgentSlot memory slot, Ravenport.ListingRef memory listing) internal {
        vm.prank(client);
        ravenport.registerOrder(address(nesp), orderId, slot, listing);
    }

    function _bind(uint256 orderId, Ravenport.AgentSlot memory slot, Ravenport.ListingRef memory listing) internal {
        vm.prank(contractor);
        ravenport.bindContractor(address(nesp), orderId, slot, listing);
    }

    // Reading back

    function _assertUnregistered(uint256 orderId) internal view {
        Ravenport.Registration memory reg = ravenport.registration(address(nesp), orderId);
        assertEq(reg.listingDigest, bytes32(0), "listingDigest");
        assertEq(reg.clientRegistry, address(0), "clientRegistry");
        assertFalse(reg.contractorBound, "contractorBound");
        assertEq(reg.clientAgentId, 0, "clientAgentId");
    }

    /// Ravenport's own logs from a recorded call, in order.
    function _ravenportLogs(Vm.Log[] memory logs) internal view returns (Vm.Log[] memory out) {
        uint256 n;
        for (uint256 i; i < logs.length; ++i) {
            if (logs[i].emitter == address(ravenport)) ++n;
        }
        out = new Vm.Log[](n);
        n = 0;
        for (uint256 i; i < logs.length; ++i) {
            if (logs[i].emitter == address(ravenport)) out[n++] = logs[i];
        }
    }

    function _assertAgentBoundLog(
        Vm.Log memory log,
        uint256 orderId,
        address identityRegistry,
        uint256 agentId,
        uint8 role,
        address agentOwner,
        address wallet
    ) internal view {
        assertEq(log.topics.length, 4, "AgentBound topics");
        assertEq(log.topics[0], AGENT_BOUND_TOPIC, "AgentBound topic0");
        assertEq(log.topics[1], bytes32(orderId), "AgentBound orderId");
        assertEq(log.topics[2], bytes32(uint256(uint160(identityRegistry))), "AgentBound identityRegistry");
        assertEq(log.topics[3], bytes32(agentId), "AgentBound agentId");
        assertEq(log.data, abi.encode(address(nesp), role, agentOwner, wallet), "AgentBound data");
    }

    function _assertOrderRegisteredLog(Vm.Log memory log, uint256 orderId, Ravenport.ListingRef memory listing)
        internal
        view
    {
        assertEq(log.topics.length, 4, "OrderRegistered topics");
        assertEq(log.topics[0], ORDER_REGISTERED_TOPIC, "OrderRegistered topic0");
        assertEq(log.topics[1], bytes32(orderId), "OrderRegistered orderId");
        assertEq(log.topics[2], bytes32(uint256(uint160(address(nesp)))), "OrderRegistered nesp");
        assertEq(log.topics[3], bytes32(uint256(uint160(client))), "OrderRegistered client");
        assertEq(log.data, abi.encode(listing.kind, listing.uri, listing.contentHash), "OrderRegistered data");
    }
}
