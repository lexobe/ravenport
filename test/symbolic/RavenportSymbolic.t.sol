// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Test } from "forge-std/Test.sol";
import { ERC1967Proxy } from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import { Ravenport } from "../../src/Ravenport.sol";
import { INESP } from "../../src/INESP.sol";
import { MockIdentityRegistry } from "../mocks/MockIdentityRegistry.sol";

/// A NESP whose getOrder returns whatever order the check stores: every field, state included, is symbolic.
contract SymbolicNESP is INESP {
    mapping(uint256 => Order) internal orders;

    function setOrder(uint256 orderId, Order memory o) external {
        orders[orderId] = o;
    }

    function setState(uint256 orderId, uint8 state) external {
        orders[orderId].state = state;
    }

    function getOrder(uint256 orderId) external view returns (Order memory) {
        return orders[orderId];
    }
}

/// ERC-1271 owner that accepts every signature, so only the nonce can stop a signed binding.
contract AcceptAllWallet {
    function isValidSignature(bytes32, bytes calldata) external pure returns (bytes4) {
        return 0x1626ba7e;
    }
}

/// @dev Halmos checks (check_*) of the registerOrder and bindContractor guards against a NESP that may answer any
/// order. Run with `halmos --match-contract RavenportSymbolicTest`; forge does not run check_ functions. A check
/// passes when no path that returns normally violates its assertions; Halmos reports a check whose every path reverts
/// as an error, so a pass also shows the asserted call can succeed. "Never succeeds" checks assert on a low-level
/// call's result instead, and a check_witness_ shows the same call succeeds once the one blocking condition is gone.
contract RavenportSymbolicTest is Test {
    bytes32 internal constant BINDING_TYPEHASH = keccak256(
        "AgentBinding(uint8 role,address identityRegistry,uint256 agentId,address nesp,uint256 orderId,address wallet,uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce)"
    );
    bytes32 internal constant DOMAIN_TYPEHASH =
        keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)");
    address internal constant OWNER_EOA = address(0x0E0A);
    uint256 internal constant EOA_AGENT = 23;
    uint256 internal constant WALLET_AGENT = 24;
    uint256 internal constant ORDER = 7;

    Ravenport internal ravenport;
    Ravenport internal otherProxy;
    SymbolicNESP internal nesp;
    MockIdentityRegistry internal registry;

    function setUp() public {
        nesp = new SymbolicNESP();
        ravenport = _proxy(address(nesp));
        otherProxy = _proxy(address(nesp));
        registry = new MockIdentityRegistry();
        registry.mint(OWNER_EOA, EOA_AGENT);
        registry.mint(address(new AcceptAllWallet()), WALLET_AGENT);
    }

    function _proxy(address nesp_) internal returns (Ravenport) {
        return Ravenport(
            address(
                new ERC1967Proxy(
                    address(new Ravenport()), abi.encodeCall(Ravenport.initialize, (nesp_, address(0xA11CE)))
                )
            )
        );
    }

    function _listing(uint8 kind, bytes32 hash) internal pure returns (Ravenport.ListingRef memory) {
        return Ravenport.ListingRef(kind, "ipfs://l", hash);
    }

    function _noAgent() internal pure returns (Ravenport.AgentSlot memory empty) { }

    function _ownAgent(address wallet, uint256 agentId) internal returns (Ravenport.AgentSlot memory) {
        registry.mint(wallet, agentId);
        return Ravenport.AgentSlot(address(registry), agentId, bytes32(0), "");
    }

    /// An Initialized, fee-free order between two distinct non-zero wallets, registered by its client without agent.
    function _registered(address client, address contractor, bytes32 hash) internal {
        vm.assume(client != address(0) && contractor != address(0) && client != contractor);
        INESP.Order memory o;
        (o.client, o.contractor) = (client, contractor);
        nesp.setOrder(ORDER, o);
        vm.prank(client);
        ravenport.registerOrder(address(nesp), ORDER, _noAgent(), _listing(0, hash));
    }

    // ---------------------------------------------------------------- registerOrder guards

    /// registerOrder returns only for the order's client, an Initialized order, a zero fee, a known kind and a
    /// supported NESP, whatever NESP answers.
    function check_registerNeedsClientInitializedNoFee(
        INESP.Order memory o,
        address caller,
        address nesp_,
        uint256 orderId,
        uint8 kind,
        bytes32 hash
    ) public {
        nesp.setOrder(orderId, o);
        vm.prank(caller);
        ravenport.registerOrder(nesp_, orderId, _noAgent(), _listing(kind, hash));

        assert(nesp_ == address(nesp));
        assert(caller == o.client);
        assert(o.state == 0);
        assert(o.feeRecipient == address(0) && o.feeBps == 0);
        assert(kind == 0);
        assert(ravenport.registration(nesp_, orderId).listingDigest != bytes32(0));
    }

    function check_witness_registerCanSucceed(address client, bytes32 hash) public {
        vm.assume(client != address(0));
        INESP.Order memory o;
        o.client = client;
        nesp.setOrder(ORDER, o);
        vm.prank(client);
        ravenport.registerOrder(address(nesp), ORDER, _noAgent(), _listing(0, hash));
        assert(ravenport.registration(address(nesp), ORDER).listingDigest != bytes32(0));
    }

    /// A second registerOrder on a registered order never returns, whoever calls and whatever it carries.
    function check_registerOnlyOnce(address client, address contractor, address caller, uint8 kind, bytes32 hash)
        public
    {
        _registered(client, contractor, bytes32(0));
        Ravenport.AgentSlot memory slot = kind == 1 ? _ownAgent(caller, 99) : _noAgent();
        vm.prank(caller);
        (bool ok,) = address(ravenport)
            .call(abi.encodeCall(Ravenport.registerOrder, (address(nesp), ORDER, slot, _listing(kind, hash))));
        assert(!ok);
    }

    // ---------------------------------------------------------------- bindContractor guards

    /// bindContractor returns only for the order's contractor while NESP reports it Initialized, against the
    /// registered listing, with an agent that is not the client's.
    function check_bindNeedsContractorInitialized(
        address client,
        address contractor,
        address caller,
        uint8 stateAtBind,
        uint8 kind,
        bytes32 hash
    ) public {
        _registered(client, contractor, bytes32(0));
        nesp.setState(ORDER, stateAtBind);
        Ravenport.AgentSlot memory slot = _ownAgent(caller, 99);
        vm.prank(caller);
        ravenport.bindContractor(address(nesp), ORDER, slot, _listing(kind, hash));

        assert(caller == contractor);
        assert(stateAtBind == 0);
        assert(kind == 0 && hash == bytes32(0));
        assert(ravenport.registration(address(nesp), ORDER).contractorBound);
    }

    function check_witness_bindCanSucceed(address client, address contractor) public {
        _registered(client, contractor, bytes32(0));
        Ravenport.AgentSlot memory slot = _ownAgent(contractor, 99);
        vm.prank(contractor);
        ravenport.bindContractor(address(nesp), ORDER, slot, _listing(0, bytes32(0)));
        assert(ravenport.registration(address(nesp), ORDER).contractorBound);
    }

    /// bindContractor never returns on an order that was not registered.
    function check_bindNeedsRegistration(address client, address contractor, uint8 kind, bytes32 hash) public {
        vm.assume(client != address(0) && contractor != address(0) && client != contractor);
        INESP.Order memory o;
        (o.client, o.contractor) = (client, contractor);
        nesp.setOrder(ORDER, o);
        Ravenport.AgentSlot memory slot = _ownAgent(contractor, 99);
        vm.prank(contractor);
        (bool ok,) = address(ravenport)
            .call(abi.encodeCall(Ravenport.bindContractor, (address(nesp), ORDER, slot, _listing(kind, hash))));
        assert(!ok);
    }

    /// A second bindContractor never returns, whatever agent it names.
    function check_bindOnlyOnce(address client, address contractor, uint256 secondAgent) public {
        vm.assume(secondAgent != 99);
        _registered(client, contractor, bytes32(0));
        Ravenport.AgentSlot memory first = _ownAgent(contractor, 99);
        vm.prank(contractor);
        ravenport.bindContractor(address(nesp), ORDER, first, _listing(0, bytes32(0)));

        Ravenport.AgentSlot memory second = _ownAgent(contractor, secondAgent);
        vm.prank(contractor);
        (bool ok,) = address(ravenport)
            .call(abi.encodeCall(Ravenport.bindContractor, (address(nesp), ORDER, second, _listing(0, bytes32(0)))));
        assert(!ok);
    }

    // ---------------------------------------------------------------- authorization

    /// A wallet that is not the agent owner binds only if ecrecover over the brief's AgentBinding digest of this
    /// very call (role 1, this NESP, order, wallet = caller, listing, nonce) yields the owner. The digest is restated
    /// here from the brief, not taken from Ravenport.
    function check_nonOwnerBindNeedsOwnerSignatureOverTheCall(
        address client,
        address contractor,
        bytes32 nonce,
        bytes32 r,
        bytes32 s,
        uint8 v
    ) public {
        vm.assume(contractor != OWNER_EOA);
        _registered(client, contractor, bytes32(0));
        Ravenport.AgentSlot memory slot =
            Ravenport.AgentSlot(address(registry), EOA_AGENT, nonce, abi.encodePacked(r, s, v));
        vm.prank(contractor);
        ravenport.bindContractor(address(nesp), ORDER, slot, _listing(0, bytes32(0)));

        assert(ecrecover(_briefDigest(1, EOA_AGENT, ORDER, contractor, 0, bytes32(0), nonce), v, r, s) == OWNER_EOA);
        assert(ravenport.usedNonce(address(registry), EOA_AGENT, nonce));
    }

    /// When the calling wallet owns the agent, binding spends no nonce, whatever nonce and signature the slot holds.
    function check_selfCallSpendsNoNonce(address client, address contractor, bytes32 nonce, bytes32 junk) public {
        _registered(client, contractor, bytes32(0));
        registry.mint(contractor, 99);
        Ravenport.AgentSlot memory slot = Ravenport.AgentSlot(address(registry), 99, nonce, abi.encode(junk));
        vm.prank(contractor);
        ravenport.bindContractor(address(nesp), ORDER, slot, _listing(0, bytes32(0)));
        assert(!ravenport.usedNonce(address(registry), 99, nonce));
    }

    /// After the owner revokes a nonce, no binding with that nonce returns, though the owner accepts any signature.
    function check_revokedNonceIsNeverUsable(address client, address contractor, bytes32 nonce) public {
        vm.assume(contractor != registry.ownerOf(WALLET_AGENT));
        _registered(client, contractor, bytes32(0));
        vm.prank(registry.ownerOf(WALLET_AGENT));
        ravenport.revokeAuth(address(registry), WALLET_AGENT, nonce);
        Ravenport.AgentSlot memory slot = Ravenport.AgentSlot(address(registry), WALLET_AGENT, nonce, "");
        vm.prank(contractor);
        (bool ok,) = address(ravenport)
            .call(abi.encodeCall(Ravenport.bindContractor, (address(nesp), ORDER, slot, _listing(0, 0))));
        assert(!ok);
    }

    function check_witness_unrevokedNonceIsUsable(address client, address contractor, bytes32 revoked, bytes32 nonce)
        public
    {
        vm.assume(nonce != revoked);
        vm.assume(contractor != registry.ownerOf(WALLET_AGENT));
        _registered(client, contractor, bytes32(0));
        vm.prank(registry.ownerOf(WALLET_AGENT));
        ravenport.revokeAuth(address(registry), WALLET_AGENT, revoked);
        vm.prank(contractor);
        ravenport.bindContractor(
            address(nesp), ORDER, Ravenport.AgentSlot(address(registry), WALLET_AGENT, nonce, ""), _listing(0, 0)
        );
        assert(ravenport.usedNonce(address(registry), WALLET_AGENT, nonce));
    }

    // ---------------------------------------------------------------- digest

    /// Equal binding digests imply equal AgentBinding values, field by field (keccak256 taken as collision-free).
    function check_digestBindsEveryField(Ravenport.AgentBinding memory a, Ravenport.AgentBinding memory b) public view {
        vm.assume(ravenport.bindingDigest(a) == ravenport.bindingDigest(b));
        assert(a.role == b.role);
        assert(a.identityRegistry == b.identityRegistry);
        assert(a.agentId == b.agentId);
        assert(a.nesp == b.nesp);
        assert(a.orderId == b.orderId);
        assert(a.wallet == b.wallet);
        assert(a.listingKind == b.listingKind);
        assert(keccak256(bytes(a.listingUri)) == keccak256(bytes(b.listingUri)));
        assert(a.listingHash == b.listingHash);
        assert(a.nonce == b.nonce);
    }

    /// The same binding yields different digests on two proxies.
    function check_digestBindsProxy(Ravenport.AgentBinding memory a) public view {
        assert(ravenport.bindingDigest(a) != otherProxy.bindingDigest(a));
    }

    function _briefDigest(
        uint8 role,
        uint256 agentId,
        uint256 orderId,
        address wallet,
        uint8 kind,
        bytes32 listingHash,
        bytes32 nonce
    ) internal view returns (bytes32) {
        bytes32 domain = keccak256(
            abi.encode(DOMAIN_TYPEHASH, keccak256("Ravenport"), keccak256("2"), block.chainid, address(ravenport))
        );
        bytes32 structHash = keccak256(
            bytes.concat(
                abi.encode(BINDING_TYPEHASH, role, address(registry), agentId, address(nesp), orderId, wallet),
                abi.encode(kind, keccak256("ipfs://l"), listingHash, nonce)
            )
        );
        return keccak256(abi.encodePacked("\x19\x01", domain, structHash));
    }
}
