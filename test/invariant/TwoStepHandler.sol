// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Test } from "forge-std/Test.sol";
import { Vm } from "forge-std/Vm.sol";
import { ERC1967Proxy } from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import { Ravenport } from "../../src/Ravenport.sol";
import { INespCore, NespOrder } from "../helpers/RealNesp.sol";
import { TestSmartWallet } from "../helpers/TestSmartWallet.sol";
import { MockIdentityRegistry } from "../mocks/MockIdentityRegistry.sol";
import { MockNESP } from "../mocks/MockNESP.sol";
import { MockERC20 } from "../mocks/MockERC20.sol";

/// @dev Drives Ravenport and a NESP (NESPCore or MockNESP, same public ABI) with random parties, agents, listings and
/// signatures. Before each Ravenport call it predicts the outcome from NESP's getOrder, the registries' ownerOf and
/// its own ghost of past successes, never from Ravenport; after the call it compares outcome, events and storage
/// with the prediction and counts each mismatch against the property it breaks.
contract TwoStepHandler is Test {
    string internal constant BINDING_TYPE =
        "AgentBinding(uint8 role,address identityRegistry,uint256 agentId,address nesp,uint256 orderId,address wallet,uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce)";
    bytes32 internal constant DOMAIN_TYPEHASH =
        keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)");
    bytes32 internal constant ORDER_REGISTERED =
        keccak256("OrderRegistered(uint256,address,address,uint8,string,bytes32)");
    bytes32 internal constant AGENT_BOUND =
        keccak256("AgentBound(uint256,address,uint256,address,uint8,address,address)");

    // Property ids; violations[id] counts mismatches.
    uint8 public constant P_INITIALIZED = 1; // every success happened while the order was Initialized
    uint8 public constant P_ONCE = 2; // at most one registration and one contractor binding per (nesp, orderId)
    uint8 public constant P_PARTIES = 3; // only the NESP client registers, only the NESP contractor binds
    uint8 public constant P_OWNER = 5; // AgentBound records ownerOf at the call, the caller as wallet, the right role
    uint8 public constant P_AUTH = 6; // a non-owner wallet binds only with a fresh nonce and a valid owner signature
    uint8 public constant P_ORACLE = 7; // the call succeeds exactly when every rule of the brief allows it
    uint8 public constant P_STORAGE = 8; // registration() and usedNonce() equal the ghost after every call

    // Slot modes
    uint256 internal constant NO_AGENT = 0;
    uint256 internal constant SELF = 1;
    uint256 internal constant SIGNED = 2;
    uint256 internal constant WRONG_KEY = 3;
    uint256 internal constant TAMPERED = 4;
    uint256 internal constant SPENT_NONCE = 5;
    uint256 internal constant MODES = 6;

    struct Agent {
        address registry;
        uint256 id;
    }

    struct Ghost {
        bool registered;
        bool bound;
        bytes32 digest;
        address clientRegistry;
        uint256 clientAgentId;
        uint256 listingVariant;
    }

    /// One Ravenport call, planned before it is sent.
    struct Plan {
        uint8 role;
        address nesp;
        uint256 orderId;
        address caller;
        Ravenport.ListingRef listing;
        uint256 listingVariant;
        Ravenport.AgentSlot slot;
        uint256 mode;
        address ownerBefore;
        bool nonceSpentBefore;
        bool expectOk;
        NespOrder order;
    }

    Ravenport public immutable ravenport;
    INespCore public immutable core;
    /// The selector a party cancels an Initialized order with: NESPCore's own, found by name in the artifact (it is
    /// outside NESP's public ABI), or MockNESP's stand-in.
    bytes4 public immutable cancelSelector;
    /// Whether createOrder makes fee-bearing orders. Only MockNESP takes them: NESPCore needs a governance call
    /// outside its public ABI to allow a fee, so on it the fee rule is not exercised (RealNesp.FEE_CASES_SKIPPED).
    bool public immutable feeOrders;
    MockNESP public immutable otherNesp;
    MockERC20 public immutable token;

    address[] public actors;
    mapping(address => uint256) internal keyOf; // signing key; for a contract wallet, its owner's key
    Agent[] internal agents;
    uint256[] public orders;
    uint256[] internal registered;
    mapping(uint256 => Ghost) public ghost;
    mapping(bytes32 => bool) public spent; // keccak(registry, agentId, nonce)
    bytes32[] internal touched;
    Agent[] internal spentAgent;
    bytes32[] internal spentNonce;
    uint256 internal nonceCounter;

    mapping(uint8 => uint256) public violations;
    mapping(uint8 => string) public firstViolation;
    string[] public labels;
    mapping(string => uint256) public hits;

    constructor(INespCore core_, bytes4 cancelSelector_, bool feeOrders_) {
        core = core_;
        cancelSelector = cancelSelector_;
        feeOrders = feeOrders_;
        otherNesp = new MockNESP();
        token = new MockERC20();
        ravenport = Ravenport(
            address(
                new ERC1967Proxy(
                    address(new Ravenport()), abi.encodeCall(Ravenport.initialize, (address(core_), address(1)))
                )
            )
        );

        string[4] memory names = ["alice", "bob", "carol", "dave"];
        for (uint256 i; i < names.length; ++i) {
            (address a, uint256 k) = makeAddrAndKey(names[i]);
            actors.push(a);
            keyOf[a] = k;
        }
        (address signer, uint256 signerKey) = makeAddrAndKey("walletSigner");
        address wallet = address(new TestSmartWallet(signer));
        actors.push(wallet);
        keyOf[wallet] = signerKey;

        MockIdentityRegistry regA = new MockIdentityRegistry();
        MockIdentityRegistry regB = new MockIdentityRegistry();
        _addAgent(regA, 0, actors[0]);
        _addAgent(regA, 1, actors[1]);
        _addAgent(regA, 2, wallet);
        _addAgent(regB, 1, actors[2]);
        _addAgent(regB, 2, actors[3]);
    }

    function _addAgent(MockIdentityRegistry registry, uint256 id, address owner) internal {
        registry.mint(owner, id);
        agents.push(Agent(address(registry), id));
    }

    // ------------------------------------------------------------------ NESP, called directly by the parties

    function createOrder(uint256 clientSeed, uint256 contractorSeed, uint256 shape) external {
        address client = _actor(clientSeed);
        address contractor = _actor(contractorSeed);
        if (contractor == client) contractor = _actor(contractorSeed % actors.length + 1);
        bool fee = feeOrders && shape % 8 == 0;
        address feeRecipient = fee ? actors[3] : address(0);
        uint16 feeBps = fee ? 100 : 0;
        uint256 funding = (shape >> 3) % 3; // 0 none, 1 ETH, 2 ERC-20
        uint256 orderId;
        if (funding == 0) {
            vm.prank(client);
            orderId = core.createOrder(address(0), contractor, 0, 0, 0, feeRecipient, feeBps, 0);
        } else if (funding == 1) {
            vm.deal(client, 1 ether);
            vm.prank(client);
            orderId = core.createAndDeposit{ value: 1 ether }(
                address(0), contractor, 0, 0, 0, feeRecipient, feeBps, 0, 1 ether
            );
        } else {
            token.mint(client, 1 ether);
            vm.startPrank(client);
            token.approve(address(core), 1 ether);
            orderId = core.createAndDeposit(address(token), contractor, 0, 0, 0, feeRecipient, feeBps, 0, 1 ether);
            vm.stopPrank();
        }
        orders.push(orderId);
        _hit(fee ? "nesp.create.fee" : "nesp.create");
    }

    function acceptOrder(uint256 orderSeed, uint256 actorSeed) external {
        (uint256 id, NespOrder memory o) = _pickOrder(orderSeed);
        _nesp(
            actorSeed % 4 == 0 ? _actor(actorSeed) : o.contractor, abi.encodeCall(INespCore.acceptOrder, (id)), "accept"
        );
    }

    function cancelOnNesp(uint256 orderSeed, uint256 actorSeed) external {
        (uint256 id, NespOrder memory o) = _pickOrder(orderSeed);
        address party = actorSeed % 4 == 0 ? _actor(actorSeed >> 2) : actorSeed % 2 == 0 ? o.client : o.contractor;
        _nesp(party, abi.encodePacked(cancelSelector, abi.encode(id)), "cancel");
    }

    function warp(uint256 dt) external {
        vm.warp(block.timestamp + bound(dt, 1 hours, 10 days));
    }

    function transferAgent(uint256 agentSeed, uint256 toSeed) external {
        Agent memory a = agents[agentSeed % agents.length];
        address owner = MockIdentityRegistry(a.registry).ownerOf(a.id);
        address to = _actor(toSeed);
        if (to == owner) return;
        vm.prank(owner);
        MockIdentityRegistry(a.registry).transferFrom(owner, to, a.id);
        _hit("agent.transfer");
    }

    // ------------------------------------------------------------------ Ravenport

    function registerOrder(uint256 callSeed, uint256 slotSeed, uint256 listingSeed) external {
        Plan memory p = _plan(0, callSeed, slotSeed, listingSeed);
        _run(p);
    }

    function bindContractor(uint256 callSeed, uint256 slotSeed, uint256 listingSeed) external {
        Plan memory p = _plan(1, callSeed, slotSeed, listingSeed);
        _run(p);
    }

    function revokeAuth(uint256 agentSeed, uint256 actorSeed, uint256 nonceSeed) external {
        Agent memory a = agents[agentSeed % agents.length];
        bytes32 nonce = _freshNonce();
        if (nonceSeed % 3 == 0 && spentNonce.length > 0) {
            uint256 i = (nonceSeed >> 2) % spentNonce.length;
            (a, nonce) = (spentAgent[i], spentNonce[i]);
        }
        address owner = MockIdentityRegistry(a.registry).ownerOf(a.id);
        address caller = actorSeed % 4 == 0 ? _actor(actorSeed >> 2) : owner;
        bytes32 key = _nonceKey(a.registry, a.id, nonce);
        bool expectOk = caller == owner && !spent[key];

        vm.prank(caller);
        (bool ok,) = address(ravenport).call(abi.encodeCall(Ravenport.revokeAuth, (a.registry, a.id, nonce)));
        if (ok != expectOk) _violate(P_ORACLE, "revokeAuth outcome differs from the owner and nonce rules");
        if (ok) _spend(a, nonce);
        _hit(ok ? "revoke.ok" : "revoke.revert");
        _checkNonce(key);
    }

    function _revokeAsOwner(Agent memory a, bytes32 nonce) internal {
        vm.prank(MockIdentityRegistry(a.registry).ownerOf(a.id));
        (bool ok,) = address(ravenport).call(abi.encodeCall(Ravenport.revokeAuth, (a.registry, a.id, nonce)));
        if (!ok) _violate(P_ORACLE, "the owner could not revoke a fresh nonce");
        else _spend(a, nonce);
        _hit(ok ? "revoke.ok" : "revoke.revert");
        _checkNonce(_nonceKey(a.registry, a.id, nonce));
    }

    // ------------------------------------------------------------------ planning

    function _plan(uint8 role, uint256 callSeed, uint256 slotSeed, uint256 listingSeed)
        internal
        returns (Plan memory p)
    {
        callSeed = uint256(keccak256(abi.encode(callSeed, "call")));
        p.role = role;
        p.nesp = address(core);
        if (orders.length == 0 || callSeed % 16 == 0) {
            p.orderId = orders.length + 1 + callSeed % 3; // an id NESP never created
        } else if (role == 1 && registered.length > 0 && (callSeed >> 6) % 2 == 0) {
            p.orderId = registered[(callSeed >> 8) % registered.length]; // most bindings target registered orders
        } else {
            p.orderId = orders[(callSeed >> 8) % orders.length];
        }
        if (callSeed % 32 == 1) p.nesp = address(otherNesp);
        p.order = core.getOrder(p.orderId);
        address party = role == 0 ? p.order.client : p.order.contractor;
        p.caller = (callSeed >> 4) % 5 == 0 || party == address(0) ? _actor(callSeed >> 16) : party;

        Ghost storage g = ghost[p.orderId];
        p.listingVariant = role == 1 && g.registered && listingSeed % 4 != 0 ? g.listingVariant : listingSeed % 5;
        p.listing = _listing(p.listingVariant);
        p.mode = slotSeed % MODES;
        _fillSlot(p, slotSeed >> 8);
        p.expectOk = _expect(p);
    }

    function _listing(uint256 variant) internal pure returns (Ravenport.ListingRef memory l) {
        l.kind = variant == 4 ? 2 : uint8(variant % 2); // variant 4 is an unknown kind
        l.uri = variant < 2 ? "ipfs://listing-a" : "ipfs://listing-b";
        l.contentHash = keccak256(abi.encode("content", variant / 2));
    }

    function _fillSlot(Plan memory p, uint256 seed) internal {
        if (p.mode == NO_AGENT) {
            p.slot.agentId = seed % 3; // junk the contract must ignore
            return;
        }
        Agent memory a = agents[seed % agents.length];
        bytes32 nonce = _freshNonce();
        if (p.mode == SELF) {
            for (uint256 i; i < agents.length; ++i) {
                Agent memory c = agents[(seed + i) % agents.length];
                if (MockIdentityRegistry(c.registry).ownerOf(c.id) == p.caller) {
                    a = c;
                    break;
                }
            }
        }
        if (p.mode == SPENT_NONCE) {
            // Nothing spent yet in this sequence: the owner revokes a fresh nonce first, so this mode always
            // carries a spent nonce rather than quietly falling back to a fresh one.
            if (spentNonce.length == 0) _revokeAsOwner(a, nonce);
            if (spentNonce.length > 0) {
                uint256 i = (seed >> 8) % spentNonce.length;
                (a, nonce) = (spentAgent[i], spentNonce[i]);
            }
        }
        p.slot.identityRegistry = a.registry;
        p.slot.agentId = a.id;
        p.slot.nonce = nonce;
        p.ownerBefore = MockIdentityRegistry(a.registry).ownerOf(a.id);
        p.nonceSpentBefore = spent[_nonceKey(a.registry, a.id, nonce)];

        Ravenport.AgentBinding memory b = Ravenport.AgentBinding(
            p.role,
            a.registry,
            a.id,
            p.nesp,
            p.orderId,
            p.caller,
            p.listing.kind,
            p.listing.uri,
            p.listing.contentHash,
            nonce
        );
        uint256 key = keyOf[p.ownerBefore];
        if (p.mode == WRONG_KEY) {
            uint256 start = uint256(keccak256(abi.encode(seed)));
            for (uint256 i; i < actors.length; ++i) {
                uint256 other = keyOf[_actor(start + i)];
                if (other != key) {
                    key = other;
                    break;
                }
            }
        }
        if (p.mode == TAMPERED) {
            if ((seed >> 16) % 2 == 0) b.orderId += 1;
            else b.role = 1 - b.role;
        }
        p.slot.signature = _sign(key, _digest(b));
    }

    /// What the brief says the call must do, from NESP's order, ownerOf and the ghost.
    function _expect(Plan memory p) internal view returns (bool) {
        Ghost storage g = ghost[p.orderId];
        bool hasAgent = p.mode != NO_AGENT;
        if (p.role == 0) {
            if (p.listing.kind > 1) return false;
        } else if (!hasAgent) {
            return false;
        }
        if (p.nesp != address(core)) return false;
        if (p.caller != (p.role == 0 ? p.order.client : p.order.contractor)) return false;
        if (p.order.state != 0) return false;
        if (p.role == 0) {
            if (p.order.feeRecipient != address(0) || p.order.feeBps != 0) return false;
            if (g.registered) return false;
            if (p.listing.kind == 1 && !hasAgent) return false;
        } else {
            if (!g.registered) return false;
            if (_listingDigest(p.listing) != g.digest) return false;
            if (g.bound) return false;
            if (g.clientRegistry == p.slot.identityRegistry && g.clientAgentId == p.slot.agentId) return false;
        }
        if (!hasAgent || p.ownerBefore == p.caller) return true;
        return _ownerSigned(p) && !p.nonceSpentBefore;
    }

    /// Whether the slot carries the owner's signature over the exact AgentBinding this call needs, rebuilt from the
    /// brief's type string. vm.sign is deterministic, so any other signature differs byte for byte. For the contract
    /// wallet owner, keyOf holds the key its ERC-1271 check accepts.
    function _ownerSigned(Plan memory p) internal view returns (bool) {
        Ravenport.AgentBinding memory b = Ravenport.AgentBinding(
            p.role,
            p.slot.identityRegistry,
            p.slot.agentId,
            p.nesp,
            p.orderId,
            p.caller,
            p.listing.kind,
            p.listing.uri,
            p.listing.contentHash,
            p.slot.nonce
        );
        return keccak256(p.slot.signature) == keccak256(_sign(keyOf[p.ownerBefore], _digest(b)));
    }

    // ------------------------------------------------------------------ running and checking

    function _run(Plan memory p) internal {
        bytes memory data = p.role == 0
            ? abi.encodeCall(Ravenport.registerOrder, (p.nesp, p.orderId, p.slot, p.listing))
            : abi.encodeCall(Ravenport.bindContractor, (p.nesp, p.orderId, p.slot, p.listing));
        vm.recordLogs();
        vm.prank(p.caller);
        (bool ok,) = address(ravenport).call(data);
        Vm.Log[] memory logs = vm.getRecordedLogs();
        uint8 stateAfter = core.getOrder(p.orderId).state;

        string memory name = p.role == 0 ? "register" : "bind";
        _hit(string.concat(name, ok ? ".ok." : ".revert.", vm.toString(p.mode)));
        if (ok != p.expectOk) {
            _violate(
                P_ORACLE,
                string.concat(name, ok ? " succeeded where the brief forbids it" : " failed where the brief allows it")
            );
        }
        if (ok) _checkSuccess(p, logs, stateAfter);
        else if (_ravenportLogCount(logs) != 0) _violate(P_STORAGE, "a reverted call left Ravenport events");
        _checkRegistration(p.orderId);
        if (p.mode != NO_AGENT) _checkNonce(_nonceKey(p.slot.identityRegistry, p.slot.agentId, p.slot.nonce));
    }

    function _checkSuccess(Plan memory p, Vm.Log[] memory logs, uint8 stateAfter) internal {
        Ghost storage g = ghost[p.orderId];
        if (p.order.state != 0 || stateAfter != 0) _violate(P_INITIALIZED, "success on an order not Initialized");
        if (p.nesp != address(core)) _violate(P_PARTIES, "success against an unsupported NESP");
        if (p.role == 0 && p.caller != p.order.client) {
            _violate(P_PARTIES, "registered by a wallet that is not the client");
        }
        if (p.role == 1 && p.caller != p.order.contractor) {
            _violate(P_PARTIES, "bound by a wallet that is not the contractor");
        }
        if (p.role == 0 ? g.registered : g.bound) _violate(P_ONCE, "second registration or binding for one order");

        bool agent = p.mode != NO_AGENT;
        uint256 registeredLogs;
        uint256 boundLogs;
        for (uint256 i; i < logs.length; ++i) {
            if (logs[i].emitter != address(ravenport)) continue;
            if (logs[i].topics[0] == ORDER_REGISTERED) {
                ++registeredLogs;
                if (logs[i].topics[3] != bytes32(uint256(uint160(p.caller)))) {
                    _violate(P_PARTIES, "OrderRegistered client");
                }
            } else if (logs[i].topics[0] == AGENT_BOUND) {
                ++boundLogs;
                _checkBound(p, logs[i]);
            }
        }
        if (registeredLogs != (p.role == 0 ? 1 : 0) || boundLogs != (agent ? 1 : 0)) {
            _violate(P_ONCE, "wrong number of OrderRegistered or AgentBound events");
        }

        // A slot built with a wrong key, a tampered binding or a spent nonce succeeds only when the caller owns the
        // agent, since Ravenport ignores the signature and nonce of an owner's call; this split shows which path ran.
        if (agent) {
            string memory path = p.ownerBefore == p.caller ? ".self" : ".signed";
            _hit(string.concat(p.role == 0 ? "register.ok." : "bind.ok.", vm.toString(p.mode), path));
        }
        if (agent && p.ownerBefore != p.caller) {
            if (p.nonceSpentBefore) _violate(P_AUTH, "a spent nonce bound again");
            if (!_ownerSigned(p)) _violate(P_AUTH, "a non-owner wallet bound without the owner's signature");
            _spend(Agent(p.slot.identityRegistry, p.slot.agentId), p.slot.nonce);
        }

        if (p.role == 0) {
            g.registered = true;
            registered.push(p.orderId);
            g.digest = _listingDigest(p.listing);
            g.listingVariant = p.listingVariant;
            if (agent) (g.clientRegistry, g.clientAgentId) = (p.slot.identityRegistry, p.slot.agentId);
        } else {
            g.bound = true;
        }
    }

    function _checkBound(Plan memory p, Vm.Log memory log) internal {
        (address nesp_, uint8 role, address agentOwner, address wallet) =
            abi.decode(log.data, (address, uint8, address, address));
        if (
            log.topics[1] != bytes32(p.orderId) || log.topics[2] != bytes32(uint256(uint160(p.slot.identityRegistry)))
                || log.topics[3] != bytes32(p.slot.agentId) || nesp_ != p.nesp || role != p.role
        ) _violate(P_OWNER, "AgentBound names another order, agent, NESP or role");
        if (agentOwner != p.ownerBefore) _violate(P_OWNER, "AgentBound agentOwner is not ownerOf at the call");
        if (wallet != p.caller) _violate(P_OWNER, "AgentBound wallet is not the caller");
    }

    function _checkRegistration(uint256 orderId) internal {
        Ghost storage g = ghost[orderId];
        Ravenport.Registration memory reg = ravenport.registration(address(core), orderId);
        if (
            reg.listingDigest != g.digest || reg.clientRegistry != g.clientRegistry
                || reg.clientAgentId != g.clientAgentId || reg.contractorBound != g.bound
        ) _violate(P_STORAGE, "registration() differs from the ghost");
        if (ravenport.registration(address(otherNesp), orderId).listingDigest != 0) {
            _violate(P_STORAGE, "a registration exists for an unsupported NESP");
        }
    }

    function _checkNonce(bytes32 key) internal {
        (address registry, uint256 agentId, bytes32 nonce) = _unkey(key);
        if (ravenport.usedNonce(registry, agentId, nonce) != spent[key]) _violate(P_STORAGE, "usedNonce differs");
    }

    // ------------------------------------------------------------------ views for the invariant contract

    function orderCount() external view returns (uint256) {
        return orders.length;
    }

    function actorCount() external view returns (uint256) {
        return actors.length;
    }

    function touchedCount() external view returns (uint256) {
        return touched.length;
    }

    function touchedAt(uint256 i) external view returns (address registry, uint256 agentId, bytes32 nonce) {
        return _unkey(touched[i]);
    }

    function coverageJson() external view returns (string memory json) {
        json = "{";
        for (uint256 i; i < labels.length; ++i) {
            json = string.concat(json, i == 0 ? "" : ",", "\"", labels[i], "\":", vm.toString(hits[labels[i]]));
        }
        json = string.concat(json, "}");
    }

    // ------------------------------------------------------------------ helpers

    function _nesp(address caller, bytes memory data, string memory label) internal {
        vm.prank(caller);
        (bool ok,) = address(core).call(data);
        _hit(string.concat("nesp.", label, ok ? ".ok" : ".revert"));
    }

    function _pickOrder(uint256 seed) internal view returns (uint256 id, NespOrder memory o) {
        if (orders.length == 0) return (0, o);
        id = orders[seed % orders.length];
        o = core.getOrder(id);
    }

    function _actor(uint256 seed) internal view returns (address) {
        return actors[seed % actors.length];
    }

    function _freshNonce() internal returns (bytes32) {
        return keccak256(abi.encode("nonce", ++nonceCounter));
    }

    mapping(bytes32 => Agent) internal keyAgent;
    mapping(bytes32 => bytes32) internal keyNonce;

    function _nonceKey(address registry, uint256 agentId, bytes32 nonce) internal returns (bytes32 key) {
        key = keccak256(abi.encode(registry, agentId, nonce));
        if (keyAgent[key].registry == address(0)) {
            keyAgent[key] = Agent(registry, agentId);
            keyNonce[key] = nonce;
            touched.push(key);
        }
    }

    function _unkey(bytes32 key) internal view returns (address, uint256, bytes32) {
        return (keyAgent[key].registry, keyAgent[key].id, keyNonce[key]);
    }

    function _spend(Agent memory a, bytes32 nonce) internal {
        bytes32 key = _nonceKey(a.registry, a.id, nonce);
        if (spent[key]) _violate(P_AUTH, "a nonce was spent twice");
        spent[key] = true;
        spentAgent.push(a);
        spentNonce.push(nonce);
    }

    function _listingDigest(Ravenport.ListingRef memory l) internal pure returns (bytes32) {
        return keccak256(abi.encode(l.kind, keccak256(bytes(l.uri)), l.contentHash));
    }

    function _digest(Ravenport.AgentBinding memory b) internal view returns (bytes32) {
        bytes32 domain = keccak256(
            abi.encode(DOMAIN_TYPEHASH, keccak256("Ravenport"), keccak256("2"), block.chainid, address(ravenport))
        );
        return keccak256(abi.encodePacked("\x19\x01", domain, vm.eip712HashStruct(BINDING_TYPE, abi.encode(b))));
    }

    function _sign(uint256 key, bytes32 digest) internal pure returns (bytes memory) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, digest);
        return abi.encodePacked(r, s, v);
    }

    function _ravenportLogCount(Vm.Log[] memory logs) internal view returns (uint256 n) {
        for (uint256 i; i < logs.length; ++i) {
            if (logs[i].emitter == address(ravenport)) ++n;
        }
    }

    function _violate(uint8 property, string memory what) internal {
        if (violations[property]++ == 0) firstViolation[property] = what;
    }

    function _hit(string memory label) internal {
        if (hits[label]++ == 0) labels.push(label);
    }
}
