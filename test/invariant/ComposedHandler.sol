// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Test } from "forge-std/Test.sol";
import { Vm } from "forge-std/Vm.sol";
import { ERC1967Proxy } from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import { IERC721 } from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import { Ravenport } from "../../src/Ravenport.sol";
import { INespCore, NespOrder, NespState } from "../helpers/RealNesp.sol";
import { MockIdentityRegistry } from "../mocks/MockIdentityRegistry.sol";
import { MockERC20, FeeOnTransferERC20, ReentrantERC20 } from "../mocks/MockERC20.sol";
import { MockERC1271Wallet } from "../mocks/MockERC1271Wallet.sol";

/// @dev Target of ReentrantERC20's hook. Each hook is idempotent or swallows its failure, so a token transfer
/// inside placeOrder or depositEscrow runs arbitrary composed-system calls without forcing a revert.
contract HookRelay {
    function moveAgent(IERC721 registry, address from, address to, uint256 agentId) external {
        if (registry.ownerOf(agentId) == from) registry.transferFrom(from, to, agentId);
    }

    function tryCall(address target, bytes calldata data) external {
        (bool ok,) = target.call(data);
        ok;
    }
}

/// @dev Drives Ravenport and the real NESPCore with random principals and folds every log of every call into a
/// ghost model. ComposedInvariantsTest evaluates P1-P6 against that model after each call.
contract ComposedHandler is Test {
    string internal constant AUTH_TYPE =
        "AgentOrderAuth(uint8 role,address identityRegistry,uint256 agentId,address nesp,address client,address contractor,address tokenAddr,uint48 dueSec,uint48 revSec,uint48 disSec,uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce)";
    bytes32 internal constant DOMAIN_TYPEHASH =
        keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)");
    bytes4 internal constant ERC1271_MAGIC = 0x1626ba7e;
    uint256 internal constant SECP256K1_HALF_N = 0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF5D576E7357A4501DDFE92F46681B20A0;

    enum Action {
        None,
        Place,
        Accept,
        Other
    }

    struct Principal {
        address addr;
        uint256 key; // signs for addr; for an ERC-1271 wallet this is the wallet's signer key
    }

    struct Agent {
        MockIdentityRegistry registry;
        uint256 id;
    }

    /// Ghost facts for one NESP order, keyed by orderId.
    struct Facts {
        bool viaRavenport; // an OrderPlaced named this orderId
        bool contractorFilled;
        bool contractorSigValid; // re-verified here against ownerOf before the call, independent of Ravenport
        bool acceptedByContractor; // acceptOrder succeeded with msg.sender == order.contractor
        bool everDisputing; // a DisputeRaised log was seen
        uint256 deposited; // sum of EscrowDeposited
        uint256 credited; // sum of BalanceCredited
        uint256 forfeited; // Forfeited amount
    }

    struct Plan {
        Principal client;
        Ravenport.OrderParams order;
        Ravenport.ListingRef listing;
        Ravenport.AgentSlot[2] slots; // 0 = client, 1 = contractor
        bool[2] filled;
        uint256[2] agentIdx;
        address[2] ownerBefore;
        bool[2] sigValid;
        uint256 amount;
        uint256 value;
    }

    struct PlacedEvent {
        address nesp;
        address client;
        address contractor;
        address clientRegistry;
        address contractorRegistry;
        address clientOwner;
        address contractorOwner;
        uint8 listingKind;
        string listingUri;
        bytes32 listingHash;
    }

    struct CreatedEvent {
        address tokenAddr;
        uint48 dueSec;
        uint48 revSec;
        uint48 disSec;
        address feeRecipient;
        uint16 feeBps;
    }

    Ravenport public immutable ravenport;
    INespCore public immutable core;
    HookRelay public immutable relay;
    ReentrantERC20 public immutable reentrantToken;
    address[4] public tokens; // ETH, plain ERC-20, fee-on-transfer, reentrant

    Principal[] internal principals;
    Agent[] internal agents;
    mapping(address => uint256) internal keyOf;

    mapping(uint256 => Facts) public facts;
    uint256[] public ravenportOrders;
    uint256 public placedEvents; // OrderPlaced logs seen
    uint256 public createdForRavenportEvents; // OrderCreatedFor logs with creator == Ravenport

    mapping(bytes32 => uint256) public nonceUses; // (registry, agentId, nonce) -> successful consumes + revokes
    bytes32[] public touchedKeys;
    mapping(bytes32 => bool) internal touched;

    struct NonceRef {
        uint256 agentIdx;
        bytes32 nonce;
    }
    NonceRef[] internal spentNonces; // consumed or revoked, replayed on purpose
    uint256 internal nonceCounter;

    mapping(uint8 => uint256) public violations;
    mapping(uint8 => string) public firstViolation;

    string[] internal labels;
    mapping(string => uint256) public hits;

    Action internal ctxAction;
    address internal ctxActor;
    uint256 public currentTime = 1_750_000_000;

    constructor(address core_) {
        core = INespCore(core_);
        ravenport = Ravenport(
            address(
                new ERC1967Proxy(
                    address(new Ravenport()), abi.encodeCall(Ravenport.initialize, (core_, makeAddr("timelock")))
                )
            )
        );
        relay = new HookRelay();
        reentrantToken = new ReentrantERC20();
        tokens = [address(0), address(new MockERC20()), address(new FeeOnTransferERC20()), address(reentrantToken)];

        string[5] memory eoaNames = ["alice", "bob", "carol", "dave", "erin"];
        for (uint256 i; i < eoaNames.length; i++) {
            (address a, uint256 k) = makeAddrAndKey(eoaNames[i]);
            _addPrincipal(a, k);
        }
        string[2] memory walletNames = ["wallet1Signer", "wallet2Signer"];
        for (uint256 i; i < walletNames.length; i++) {
            (address signer, uint256 k) = makeAddrAndKey(walletNames[i]);
            _addPrincipal(address(new MockERC1271Wallet(signer)), k);
        }

        MockIdentityRegistry regA = new MockIdentityRegistry();
        MockIdentityRegistry regB = new MockIdentityRegistry();
        // Same agentIds on two registries are different agents; agentId 0 is a valid agent.
        _addAgent(regA, 0, principals[0].addr);
        _addAgent(regA, 1, principals[1].addr);
        _addAgent(regA, 2, principals[5].addr);
        _addAgent(regB, 1, principals[2].addr);
        _addAgent(regB, 2, principals[6].addr);

        for (uint256 i; i < principals.length; i++) {
            vm.startPrank(principals[i].addr);
            regA.setApprovalForAll(address(relay), true);
            regB.setApprovalForAll(address(relay), true);
            vm.stopPrank();
        }
    }

    // ---------------------------------------------------------------- Ravenport

    function placeOrder(uint256 actorSeed, uint256 shape, uint256 amountSeed, uint256 windowSeed) external {
        _sync();
        Plan memory p = _plan(_mix(actorSeed), _mix(shape), _mix(amountSeed), _mix(windowSeed));
        _fundPlacement(p);

        ctxAction = Action.Place;
        ctxActor = p.client.addr;
        vm.recordLogs();
        vm.prank(p.client.addr);
        (bool ok, bytes memory ret) = address(ravenport).call{ value: p.value }(
            abi.encodeCall(Ravenport.placeOrder, (p.order, p.slots[0], p.slots[1], p.listing, p.amount))
        );
        Vm.Log[] memory logs = vm.getRecordedLogs();
        _ingest(logs);
        _clearCtx();
        _record("placeOrder", ok, ret);

        if (ok) _checkPlacement(p, abi.decode(ret, (uint256)), logs);
    }

    function revokeAuth(uint256 actorSeed, uint256 agentSeed, uint256 nonceSeed) external {
        _sync();
        (actorSeed, nonceSeed) = (_mix(actorSeed), _mix(nonceSeed));
        uint256 agentIdx = agentSeed % agents.length;
        bytes32 nonce = _freshNonce();
        if (nonceSeed % 3 == 0 && spentNonces.length > 0) {
            NonceRef memory r = spentNonces[(nonceSeed >> 2) % spentNonces.length];
            (agentIdx, nonce) = (r.agentIdx, r.nonce);
            _hit("revokeAuth.attempt.replay");
        }
        Agent memory agent = agents[agentIdx];
        address owner = agent.registry.ownerOf(agent.id);
        address caller = actorSeed % 4 == 0 ? _principal(actorSeed >> 2).addr : owner;
        bytes32 key = _touch(address(agent.registry), agent.id, nonce);

        ctxAction = Action.Other;
        vm.recordLogs();
        vm.prank(caller);
        (bool ok, bytes memory ret) =
            address(ravenport).call(abi.encodeCall(Ravenport.revokeAuth, (address(agent.registry), agent.id, nonce)));
        _ingest(vm.getRecordedLogs());
        _clearCtx();
        _record("revokeAuth", ok, ret);

        if (ok) {
            if (caller != owner) _violate(3, "revokeAuth succeeded for a caller that is not the agent owner");
            _spend(key, agentIdx, nonce);
        }
    }

    function transferAgent(uint256 agentSeed, uint256 toSeed) external {
        _sync();
        Agent memory agent = agents[agentSeed % agents.length];
        address owner = agent.registry.ownerOf(agent.id);
        address to = _principal(toSeed).addr;
        if (to == owner) return;
        vm.prank(owner);
        agent.registry.transferFrom(owner, to, agent.id);
        _hit("transferAgent.ok");
    }

    /// Points ReentrantERC20's transferFrom hook at a composed-system call: move an agent NFT, interleave a NESP
    /// order, or try to accept an order from the token's context.
    function setHook(uint256 kind, uint256 seed) external {
        kind %= 4;
        if (kind == 0) {
            reentrantToken.setHook(address(0), "");
        } else if (kind == 1) {
            Agent memory agent = agents[seed % agents.length];
            bytes memory move = abi.encodeCall(
                HookRelay.moveAgent,
                (agent.registry, agent.registry.ownerOf(agent.id), _principal(seed >> 8).addr, agent.id)
            );
            reentrantToken.setHook(address(relay), move);
        } else if (kind == 2) {
            bytes memory create = abi.encodeCall(
                INespCore.createOrderFor,
                (_principal(seed).addr, address(0), _principal(seed >> 8).addr, 0, 0, 0, address(0), 0)
            );
            reentrantToken.setHook(address(relay), abi.encodeCall(HookRelay.tryCall, (address(core), create)));
        } else {
            bytes memory accept = abi.encodeCall(INespCore.acceptOrder, (_lastOrder()));
            reentrantToken.setHook(address(relay), abi.encodeCall(HookRelay.tryCall, (address(core), accept)));
        }
        _hit(string.concat("setHook.", vm.toString(kind)));
    }

    // ---------------------------------------------------------------- NESP lifecycle, called directly on NESP

    function acceptOrder(uint256 orderSeed, uint256 actorSeed) external {
        (uint256 id, NespOrder memory o) = _pickOrder(orderSeed, INIT);
        if (id == 0) return;
        address actor = _actor(actorSeed, o.contractor);
        if (o.state == NespState.INITIALIZED && facts[id].viaRavenport && actor != o.contractor) {
            _hit("smear.attempt.acceptByNonContractor");
        }
        _nesp(Action.Accept, actor, 0, abi.encodeCall(INespCore.acceptOrder, (id)), "acceptOrder");
    }

    function markReady(uint256 orderSeed, uint256 actorSeed) external {
        (uint256 id, NespOrder memory o) = _pickOrder(orderSeed, EXEC);
        if (id == 0) return;
        _nesp(Action.Other, _actor(actorSeed, o.contractor), 0, abi.encodeCall(INespCore.markReady, (id)), "markReady");
    }

    function approveReceipt(uint256 orderSeed, uint256 actorSeed) external {
        (uint256 id, NespOrder memory o) = _pickOrder(orderSeed, EXEC | REV);
        if (id == 0) return;
        _nesp(Action.Other, _actor(actorSeed, o.client), 0, abi.encodeCall(INespCore.approveReceipt, (id)), "approve");
    }

    function raiseDispute(uint256 orderSeed, uint256 actorSeed) external {
        (uint256 id, NespOrder memory o) = _pickOrder(orderSeed, EXEC | REV);
        if (id == 0) return;
        if (o.state == NespState.INITIALIZED && facts[id].viaRavenport) _hit("smear.attempt.disputeUnaccepted");
        actorSeed = _mix(actorSeed);
        address actor = _actor(actorSeed, (actorSeed >> 128) & 1 == 0 ? o.client : o.contractor);
        bool ok = _nesp(Action.Other, actor, 0, abi.encodeCall(INespCore.raiseDispute, (id)), "raiseDispute");
        if (ok && facts[id].viaRavenport && facts[id].contractorFilled) _hit("P1.disputeOnFilledContractorSlot");
    }

    function extendDue(uint256 orderSeed, uint256 actorSeed, uint256 by) external {
        (uint256 id, NespOrder memory o) = _pickOrder(orderSeed, EXEC);
        if (id == 0) return;
        uint48 newDue = _extended(o.dueSec, _mix(by));
        _nesp(
            Action.Other, _actor(actorSeed, o.client), 0, abi.encodeCall(INespCore.extendDue, (id, newDue)), "extendDue"
        );
    }

    function extendReview(uint256 orderSeed, uint256 actorSeed, uint256 by) external {
        (uint256 id, NespOrder memory o) = _pickOrder(orderSeed, EXEC | REV);
        if (id == 0) return;
        uint48 newRev = _extended(o.revSec, _mix(by));
        _nesp(
            Action.Other,
            _actor(actorSeed, o.contractor),
            0,
            abi.encodeCall(INespCore.extendReview, (id, newRev)),
            "extendReview"
        );
    }

    function timeoutSettle(uint256 orderSeed, uint256 actorSeed) external {
        (uint256 id,) = _pickOrder(orderSeed, REV);
        if (id == 0) return;
        _nesp(
            Action.Other, _principal(actorSeed).addr, 0, abi.encodeCall(INespCore.timeoutSettle, (id)), "timeoutSettle"
        );
    }

    function timeoutForfeit(uint256 orderSeed, uint256 actorSeed) external {
        (uint256 id,) = _pickOrder(orderSeed, DISP);
        if (id == 0) return;
        bool ok = _nesp(
            Action.Other,
            _principal(actorSeed).addr,
            0,
            abi.encodeCall(INespCore.timeoutForfeit, (id)),
            "timeoutForfeit"
        );
        if (ok && facts[id].viaRavenport && facts[id].contractorFilled) _hit("P1.forfeitOnFilledContractorSlot");
    }

    function cancelOrder(uint256 orderSeed, uint256 actorSeed) external {
        (uint256 id, NespOrder memory o) = _pickOrder(orderSeed, INIT | EXEC | REV);
        if (id == 0) return;
        actorSeed = _mix(actorSeed);
        address actor = _actor(actorSeed, (actorSeed >> 128) & 1 == 0 ? o.client : o.contractor);
        _nesp(Action.Other, actor, 0, abi.encodeCall(INespCore.cancelOrder, (id)), "cancelOrder");
    }

    function depositEscrow(uint256 orderSeed, uint256 actorSeed, uint256 amountSeed) external {
        (uint256 id, NespOrder memory o) = _pickOrder(orderSeed, INIT | EXEC | REV);
        if (id == 0) return;
        address actor = _actor(actorSeed, o.client);
        uint256 amount = bound(amountSeed, 1, 10 ether);
        uint256 value = o.tokenAddr == address(0) ? amount : 0;
        _fund(actor, o.tokenAddr, amount, address(core));
        _nesp(Action.Other, actor, value, abi.encodeCall(INespCore.depositEscrow, (id, amount)), "depositEscrow");
    }

    function withdraw(uint256 actorSeed, uint256 tokenSeed) external {
        _sync();
        address actor = _principal(actorSeed).addr;
        _nesp(Action.Other, actor, 0, abi.encodeCall(INespCore.withdraw, (tokens[tokenSeed % 4])), "withdraw");
    }

    struct Settlement {
        uint256 id;
        uint256 amountToSeller;
        address proposer;
        address acceptor;
        uint256 nonce;
        uint256 deadline;
    }

    function settleWithSigs(uint256 orderSeed, uint256 actorSeed, uint256 amountSeed, uint256 flags) external {
        (uint256 id, NespOrder memory o) = _pickOrder(orderSeed, DISP);
        if (id == 0) return;
        flags = _mix(flags);
        Settlement memory st;
        st.id = id;
        (st.proposer, st.acceptor) = flags & 1 == 0 ? (o.client, o.contractor) : (o.contractor, o.client);
        if ((flags >> 1) % 8 == 0) st.proposer = _principal(flags >> 4).addr;
        st.amountToSeller = (flags >> 12) % 16 == 0 ? o.escrow + 1 : bound(amountSeed, 0, o.escrow);
        st.nonce = core.nonces(id, st.proposer) + ((flags >> 20) % 8 == 0 ? 1 : 0);
        st.deadline = currentTime + 1 days;
        bytes32 digest = _settlementDigest(st, o.tokenAddr);
        uint256 acceptorKey = (flags >> 28) % 8 == 0 ? _principal(flags >> 32).key : keyOf[st.acceptor];
        bytes memory call = abi.encodeCall(
            INespCore.settleWithSigs,
            (
                st.id,
                st.amountToSeller,
                st.proposer,
                st.acceptor,
                st.nonce,
                st.deadline,
                _sign(keyOf[st.proposer], digest),
                _sign(acceptorKey, digest)
            )
        );
        bool ok = _nesp(Action.Other, _principal(actorSeed).addr, 0, call, "settleWithSigs");
        if (ok && (st.proposer.code.length > 0 || st.acceptor.code.length > 0)) _hit("settleWithSigs.ok.erc1271");
    }

    function _settlementDigest(Settlement memory st, address tokenAddr) internal view returns (bytes32) {
        bytes32 structHash = keccak256(
            abi.encode(
                core.SETTLEMENT_TYPEHASH(),
                st.id,
                tokenAddr,
                st.amountToSeller,
                st.proposer,
                st.acceptor,
                st.nonce,
                st.deadline
            )
        );
        return keccak256(abi.encodePacked("\x19\x01", core.DOMAIN_SEPARATOR(), structHash));
    }

    function createDirect(uint256 actorSeed, uint256 shape) external {
        _sync();
        address actor = _principal(actorSeed).addr;
        address contractor = _principal(actorSeed >> 8).addr;
        address tokenAddr = tokens[shape % 4];
        uint48 w = uint48(bound(shape >> 8, 1 hours, 10 days));
        bytes memory call = (shape >> 2) & 1 == 0
            ? abi.encodeCall(INespCore.createOrder, (tokenAddr, contractor, w, w, w, address(0), 0))
            : abi.encodeCall(
                INespCore.createOrderFor,
                (_principal(actorSeed >> 16).addr, tokenAddr, contractor, w, w, w, address(0), 0)
            );
        _nesp(Action.Other, actor, 0, call, "createDirect");
    }

    function warp(uint256 dt) external {
        currentTime += bound(dt, 1, 10 days);
        _sync();
        _hit("warp");
    }

    // ---------------------------------------------------------------- liveness probe, run after each sequence

    /// Jumps ten years ahead and drives every Ravenport order toward a terminal state through the exits NESP
    /// leaves open to its parties. Returns the number of funded orders no exit can finish.
    function drain() external returns (uint256 stuck) {
        currentTime += 3650 days;
        _sync();
        for (uint256 i; i < ravenportOrders.length; i++) {
            uint256 id = ravenportOrders[i];
            NespOrder memory o = core.getOrder(id);
            for (uint256 attempt; attempt < 3 && !NespState.isTerminal(o.state); attempt++) {
                if (o.state == NespState.INITIALIZED || o.state == NespState.EXECUTING) {
                    _nesp(Action.Other, o.contractor, 0, abi.encodeCall(INespCore.cancelOrder, (id)), "drain.cancel");
                } else if (o.state == NespState.REVIEWING) {
                    _nesp(Action.Other, o.client, 0, abi.encodeCall(INespCore.timeoutSettle, (id)), "drain.settle");
                } else {
                    _nesp(Action.Other, o.client, 0, abi.encodeCall(INespCore.timeoutForfeit, (id)), "drain.forfeit");
                }
                o = core.getOrder(id);
            }
            Facts storage f = facts[id];
            if (!NespState.isTerminal(o.state)) {
                if (o.escrow > 0) stuck++;
                _hit(string.concat("liveness.stuckInState.", vm.toString(uint256(o.state))));
            } else if (f.deposited != f.credited + f.forfeited) {
                _violate(6, "terminal Ravenport order: deposits != payouts + refunds + forfeits");
            }
        }
        if (stuck > 0) _hit("liveness.runsWithStuckFundedOrder");
    }

    // ---------------------------------------------------------------- views for the invariant contract

    function ravenportOrderCount() external view returns (uint256) {
        return ravenportOrders.length;
    }

    function touchedKeyCount() external view returns (uint256) {
        return touchedKeys.length;
    }

    function touchedKey(uint256 i) external view returns (address registry, uint256 agentId, bytes32 nonce) {
        bytes32 k = touchedKeys[i];
        (registry, agentId, nonce) = (keyRegistry[k], keyAgentId[k], keyNonce[k]);
    }

    function principalCount() external view returns (uint256) {
        return principals.length;
    }

    function principalAt(uint256 i) external view returns (address) {
        return principals[i].addr;
    }

    function coverageJson() external view returns (string memory json) {
        json = "{";
        for (uint256 i; i < labels.length; i++) {
            json = string.concat(json, i == 0 ? "" : ",", "\"", labels[i], "\":", vm.toString(hits[labels[i]]));
        }
        json = string.concat(json, "}");
    }

    // ---------------------------------------------------------------- placement planning and checks

    function _plan(uint256 actorSeed, uint256 shape, uint256 amountSeed, uint256 windowSeed)
        internal
        returns (Plan memory p)
    {
        p.client = _principal(actorSeed);
        p.order = Ravenport.OrderParams({
            contractor: _principal(actorSeed >> 8).addr,
            tokenAddr: tokens[shape % 4],
            dueSec: _window(windowSeed),
            revSec: _window(windowSeed >> 64),
            disSec: _window(windowSeed >> 128)
        });
        uint8 kind = (shape >> 2) % 32 == 0 ? 2 : uint8((shape >> 7) & 1);
        p.listing = Ravenport.ListingRef({
            kind: kind,
            uri: string.concat("https://agent.example/listing/", vm.toString((shape >> 200) % 1000)),
            contentHash: keccak256(abi.encode(shape >> 100))
        });

        bool ownerOnContractor = kind != 1;
        bool ownerFilled = (shape >> 8) % 16 != 0;
        bool otherFilled = (shape >> 12) & 1 == 1;
        p.filled[1] = ownerOnContractor ? ownerFilled : otherFilled;
        p.filled[0] = ownerOnContractor ? otherFilled : ownerFilled;
        if (kind > 1) _hit("placeOrder.attempt.badKind");
        if (!ownerFilled) _hit("placeOrder.attempt.listingOwnerMissing");

        for (uint256 i; i < 2; i++) {
            uint256 s = uint256(keccak256(abi.encode(shape, i)));
            if (p.filled[i]) _fillSlot(p, i, s);
            else p.slots[i] = _garbageSlot(s);
        }
        if (p.filled[0] && p.filled[1] && p.agentIdx[0] == p.agentIdx[1]) _hit("placeOrder.attempt.sameAgent");

        p.amount = amountSeed % 4 == 0 ? 0 : bound(amountSeed >> 2, 1, 50 ether);
        p.value = p.order.tokenAddr == address(0) ? p.amount : 0;
        if ((amountSeed >> 128) % 16 == 0) {
            p.value += 1;
            _hit("placeOrder.attempt.valueMismatch");
        }
    }

    function _fillSlot(Plan memory p, uint256 i, uint256 s) internal {
        p.agentIdx[i] = s % agents.length;
        bytes32 nonce = _freshNonce();
        if ((s >> 8) % 8 == 0 && spentNonces.length > 0) {
            NonceRef memory r = spentNonces[(s >> 10) % spentNonces.length];
            (p.agentIdx[i], nonce) = (r.agentIdx, r.nonce);
            _hit("placeOrder.attempt.replay");
        }
        Agent memory agent = agents[p.agentIdx[i]];
        p.ownerBefore[i] = agent.registry.ownerOf(agent.id);
        _touch(address(agent.registry), agent.id, nonce);

        Ravenport.AgentOrderAuth memory auth = _auth(p, uint8(i), agent, nonce);
        bytes32 digest = _digest(auth);

        uint256 key = keyOf[p.ownerBefore[i]];
        if ((s >> 32) % 16 == 0) {
            key = _principal(s >> 40).key;
            _hit("placeOrder.attempt.otherSigner");
        }
        bytes32 signed = digest;
        if ((s >> 48) % 16 == 0) {
            signed = _digest(_tamper(auth, (s >> 56) % 14));
            _hit("placeOrder.attempt.tamperedField");
        }
        p.slots[i] = Ravenport.AgentSlot({
            identityRegistry: address(agent.registry), agentId: agent.id, nonce: nonce, signature: _sign(key, signed)
        });
        p.sigValid[i] = _isValidSig(p.ownerBefore[i], digest, p.slots[i].signature);
    }

    function _checkPlacement(Plan memory p, uint256 orderId, Vm.Log[] memory logs) internal {
        if (p.listing.kind > 1) _violate(4, "placeOrder accepted listing.kind > 1");
        if (!p.filled[p.listing.kind == 1 ? 0 : 1]) _violate(4, "placeOrder accepted an unfilled listing-owner slot");
        if (p.filled[0] && p.filled[1] && p.agentIdx[0] == p.agentIdx[1]) {
            _violate(4, "placeOrder accepted the same agent in both slots");
        }

        uint256 nPlaced;
        uint256 nCreated;
        uint256 escrowLogged;
        for (uint256 i; i < logs.length; i++) {
            Vm.Log memory l = logs[i];
            if (l.emitter == address(ravenport) && l.topics[0] == Ravenport.OrderPlaced.selector) {
                nPlaced++;
                if (uint256(l.topics[1]) != orderId) _violate(4, "OrderPlaced names another orderId");
                _checkPlacedEvent(p, l);
            } else if (l.emitter == address(core) && l.topics[0] == NespState.ORDER_CREATED) {
                if (uint256(l.topics[1]) != orderId) continue;
                nCreated++;
                _checkCreatedEvent(p, l);
            } else if (l.emitter == address(core) && l.topics[0] == NespState.ESCROW_DEPOSITED) {
                if (uint256(l.topics[1]) == orderId) escrowLogged += abi.decode(l.data, (uint256));
            }
        }
        if (nPlaced != 1) _violate(4, "placeOrder emitted other than one OrderPlaced");
        if (nCreated != 1) _violate(4, "no NESP OrderCreated for the placed orderId in the same tx");
        if (escrowLogged != p.amount) _violate(4, "EscrowDeposited in the tx differs from amount");

        NespOrder memory o = core.getOrder(orderId);
        if (o.state != NespState.INITIALIZED) _violate(4, "NESP order not Initialized at end of placeOrder");
        if (o.escrow != p.amount) _violate(4, "NESP escrow differs from amount");

        Facts storage f = facts[orderId];
        f.contractorFilled = p.filled[1];
        f.contractorSigValid = p.sigValid[1];
        for (uint256 i; i < 2; i++) {
            if (!p.filled[i]) continue;
            if (!p.sigValid[i]) _violate(5, "placeOrder accepted a slot without a valid signature of its owner");
            Agent memory agent = agents[p.agentIdx[i]];
            bytes32 key = _key(address(agent.registry), agent.id, p.slots[i].nonce);
            _spend(key, p.agentIdx[i], p.slots[i].nonce);
            if (agent.registry.ownerOf(agent.id) != p.ownerBefore[i]) _hit("P5.ownerMovedLaterInSameTx");
            if (agent.registry.ownerOf(agent.id).code.length > 0) _hit("placeOrder.ok.erc1271Owner");
        }

        _hit("placeOrder.ok");
        if (p.filled[1]) _hit("placeOrder.ok.contractorFilled");
        if (p.filled[0]) _hit("placeOrder.ok.clientFilled");
        if (p.amount == 0) _hit("placeOrder.ok.unfunded");
        else if (p.order.tokenAddr == address(0)) _hit("placeOrder.ok.eth");
        else _hit("placeOrder.ok.erc20");
    }

    function _checkPlacedEvent(Plan memory p, Vm.Log memory l) internal {
        PlacedEvent memory e = abi.decode(bytes.concat(bytes32(uint256(32)), l.data), (PlacedEvent));
        if (e.nesp != address(core)) _violate(4, "OrderPlaced.nesp is not the NESP that created the order");
        if (e.client != p.client.addr) _violate(4, "OrderPlaced.client is not the caller");
        if (e.contractor != p.order.contractor) _violate(4, "OrderPlaced.contractor differs");
        if (e.listingKind != p.listing.kind || e.listingHash != p.listing.contentHash) {
            _violate(4, "OrderPlaced listing differs");
        }
        if (keccak256(bytes(e.listingUri)) != keccak256(bytes(p.listing.uri))) _violate(4, "OrderPlaced uri differs");

        uint256[2] memory ids = [uint256(l.topics[2]), uint256(l.topics[3])];
        address[2] memory regs = [e.clientRegistry, e.contractorRegistry];
        address[2] memory owners = [e.clientOwner, e.contractorOwner];
        for (uint256 i; i < 2; i++) {
            if (p.filled[i]) {
                if (regs[i] != p.slots[i].identityRegistry || ids[i] != p.slots[i].agentId) {
                    _violate(5, "OrderPlaced names another agent than the slot");
                }
                if (owners[i] != p.ownerBefore[i]) _violate(5, "OrderPlaced owner is not ownerOf at placement");
            } else if (regs[i] != address(0) || ids[i] != 0 || owners[i] != address(0)) {
                _violate(5, "unfilled slot not recorded as zero");
            }
        }
    }

    function _checkCreatedEvent(Plan memory p, Vm.Log memory l) internal {
        CreatedEvent memory c = abi.decode(l.data, (CreatedEvent));
        if (address(uint160(uint256(l.topics[2]))) != p.client.addr) _violate(4, "NESP client is not the caller");
        if (address(uint160(uint256(l.topics[3]))) != p.order.contractor) _violate(4, "NESP contractor differs");
        if (c.tokenAddr != p.order.tokenAddr) _violate(4, "NESP token differs");
        if (
            c.dueSec != _orDefault(p.order.dueSec, NespState.DEFAULT_DUE_SEC)
                || c.revSec != _orDefault(p.order.revSec, NespState.DEFAULT_REV_SEC)
                || c.disSec != _orDefault(p.order.disSec, NespState.DEFAULT_DIS_SEC)
        ) _violate(4, "NESP windows differ from the signed windows");
        if (c.feeRecipient != address(0) || c.feeBps != 0) _violate(4, "NESP order carries a fee");
    }

    // ---------------------------------------------------------------- log ingestion

    /// Folds one call's logs into the ghost model and checks P4's same-tx pairing: every OrderCreatedFor with
    /// creator == Ravenport has an OrderPlaced with the same orderId in the same call, and the reverse.
    function _ingest(Vm.Log[] memory logs) internal {
        uint256[] memory createdFor = new uint256[](logs.length);
        uint256[] memory placed = new uint256[](logs.length);
        uint256 nFor;
        uint256 nPlaced;
        for (uint256 i; i < logs.length; i++) {
            Vm.Log memory l = logs[i];
            if (l.topics.length == 0) continue;
            bytes32 t0 = l.topics[0];
            if (l.emitter == address(ravenport)) {
                if (t0 == Ravenport.OrderPlaced.selector) placed[nPlaced++] = uint256(l.topics[1]);
                continue;
            }
            if (l.emitter != address(core) || l.topics.length < 2) continue;
            uint256 id = uint256(l.topics[1]);
            if (t0 == NespState.ORDER_CREATED_FOR) {
                if (address(uint160(uint256(l.topics[2]))) == address(ravenport)) createdFor[nFor++] = id;
            } else if (t0 == NespState.ESCROW_DEPOSITED) {
                (uint256 amount,,) = abi.decode(l.data, (uint256, uint256, address));
                facts[id].deposited += amount;
            } else if (t0 == NespState.ACCEPTED) {
                if (ctxAction != Action.Accept || ctxActor != core.getOrder(id).contractor) {
                    _violate(1, "Accepted logged without acceptOrder from the contractor");
                }
                facts[id].acceptedByContractor = true;
            } else if (t0 == NespState.DISPUTE_RAISED) {
                facts[id].everDisputing = true;
            } else if (t0 == NespState.FORFEITED_EVENT) {
                (, uint256 amount) = abi.decode(l.data, (address, uint256));
                facts[id].forfeited += amount;
            } else if (t0 == NespState.BALANCE_CREDITED) {
                (, uint256 amount, uint8 kind) = abi.decode(l.data, (address, uint256, uint8));
                facts[id].credited += amount;
                if (kind == 2 && facts[id].viaRavenport) _violate(4, "fee credited on a Ravenport order");
            }
        }

        for (uint256 i; i < nPlaced; i++) {
            if (!_contains(createdFor, nFor, placed[i])) _violate(4, "OrderPlaced without OrderCreatedFor in the tx");
            facts[placed[i]].viaRavenport = true;
            ravenportOrders.push(placed[i]);
        }
        for (uint256 i; i < nFor; i++) {
            if (!_contains(placed, nPlaced, createdFor[i])) {
                _violate(4, "NESP order created via Ravenport lacks OrderPlaced");
            }
        }
        placedEvents += nPlaced;
        createdForRavenportEvents += nFor;
    }

    // ---------------------------------------------------------------- helpers

    function _nesp(Action action, address actor, uint256 value, bytes memory data, string memory label)
        internal
        returns (bool ok)
    {
        _sync();
        ctxAction = action;
        ctxActor = actor;
        if (value > 0) vm.deal(actor, value);
        vm.recordLogs();
        vm.prank(actor);
        bytes memory ret;
        (ok, ret) = address(core).call{ value: value }(data);
        _ingest(vm.getRecordedLogs());
        _clearCtx();
        _record(label, ok, ret);
    }

    function _fundPlacement(Plan memory p) internal {
        if (p.order.tokenAddr == address(0)) vm.deal(p.client.addr, p.value);
        else _fund(p.client.addr, p.order.tokenAddr, p.amount, address(ravenport));
        if (p.order.tokenAddr != address(0) && p.value > 0) vm.deal(p.client.addr, p.value);
    }

    function _fund(address who, address tokenAddr, uint256 amount, address spender) internal {
        if (tokenAddr == address(0)) return;
        MockERC20(tokenAddr).mint(who, amount);
        vm.prank(who);
        MockERC20(tokenAddr).approve(spender, amount);
    }

    function _auth(Plan memory p, uint8 role, Agent memory agent, bytes32 nonce)
        internal
        view
        returns (Ravenport.AgentOrderAuth memory a)
    {
        a.role = role;
        a.identityRegistry = address(agent.registry);
        a.agentId = agent.id;
        a.nesp = address(core);
        a.client = p.client.addr;
        a.contractor = p.order.contractor;
        a.tokenAddr = p.order.tokenAddr;
        a.dueSec = p.order.dueSec;
        a.revSec = p.order.revSec;
        a.disSec = p.order.disSec;
        a.listingKind = p.listing.kind;
        a.listingUri = p.listing.uri;
        a.listingHash = p.listing.contentHash;
        a.nonce = nonce;
    }

    /// Returns a copy of `a` with one of its 14 fields changed.
    function _tamper(Ravenport.AgentOrderAuth memory a, uint256 field)
        internal
        pure
        returns (Ravenport.AgentOrderAuth memory t)
    {
        t = Ravenport.AgentOrderAuth(
            a.role,
            a.identityRegistry,
            a.agentId,
            a.nesp,
            a.client,
            a.contractor,
            a.tokenAddr,
            a.dueSec,
            a.revSec,
            a.disSec,
            a.listingKind,
            a.listingUri,
            a.listingHash,
            a.nonce
        );
        if (field == 0) t.role ^= 1;
        else if (field == 1) t.identityRegistry = address(uint160(a.identityRegistry) ^ 1);
        else if (field == 2) t.agentId ^= 1;
        else if (field == 3) t.nesp = address(uint160(a.nesp) ^ 1);
        else if (field == 4) t.client = address(uint160(a.client) ^ 1);
        else if (field == 5) t.contractor = address(uint160(a.contractor) ^ 1);
        else if (field == 6) t.tokenAddr = address(uint160(a.tokenAddr) ^ 1);
        else if (field == 7) t.dueSec ^= 1;
        else if (field == 8) t.revSec ^= 1;
        else if (field == 9) t.disSec ^= 1;
        else if (field == 10) t.listingKind ^= 1;
        else if (field == 11) t.listingUri = string.concat(a.listingUri, "#");
        else if (field == 12) t.listingHash ^= bytes32(uint256(1));
        else t.nonce ^= bytes32(uint256(1));
    }

    /// EIP-712 digest computed by Foundry's eip712HashStruct, independent of Ravenport's own encoder.
    function _digest(Ravenport.AgentOrderAuth memory auth) internal view returns (bytes32) {
        bytes32 domainSeparator = keccak256(
            abi.encode(DOMAIN_TYPEHASH, keccak256("Ravenport"), keccak256("1"), block.chainid, address(ravenport))
        );
        return
            keccak256(abi.encodePacked("\x19\x01", domainSeparator, vm.eip712HashStruct(AUTH_TYPE, abi.encode(auth))));
    }

    /// ECDSA with low-s for accounts without code, ERC-1271 for accounts with code. Written out here so the check
    /// does not reuse the SignatureChecker library that Ravenport calls.
    function _isValidSig(address owner, bytes32 digest, bytes memory sig) internal view returns (bool) {
        if (owner.code.length > 0) {
            (bool ok, bytes memory ret) = owner.staticcall(abi.encodeWithSelector(ERC1271_MAGIC, digest, sig));
            return ok && ret.length >= 32 && bytes4(abi.decode(ret, (bytes32))) == ERC1271_MAGIC;
        }
        if (sig.length != 65) return false;
        bytes32 r;
        bytes32 s;
        uint8 v;
        assembly {
            r := mload(add(sig, 32))
            s := mload(add(sig, 64))
            v := byte(0, mload(add(sig, 96)))
        }
        if (uint256(s) > SECP256K1_HALF_N) return false;
        address recovered = ecrecover(digest, v, r, s);
        return recovered != address(0) && recovered == owner;
    }

    function _sign(uint256 key, bytes32 digest) internal pure returns (bytes memory) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, digest);
        return abi.encodePacked(r, s, v);
    }

    function _garbageSlot(uint256 s) internal pure returns (Ravenport.AgentSlot memory) {
        return Ravenport.AgentSlot({
            identityRegistry: address(0),
            agentId: s % 4 == 0 ? 0 : s >> 2,
            nonce: bytes32(s >> 1),
            signature: abi.encodePacked(bytes32(s), bytes32(s >> 3), uint8(27))
        });
    }

    function _window(uint256 seed) internal pure returns (uint48) {
        uint256 pick = seed % 16;
        if (pick == 0) return 0; // NESP default
        if (pick == 1) return type(uint48).max - uint48((seed >> 4) % 1000); // overflow edge
        return uint48(bound(seed >> 4, 1 minutes, 10 days));
    }

    function _extended(uint48 current, uint256 by) internal pure returns (uint48) {
        if (by % 16 == 0) return type(uint48).max - uint48((by >> 4) % 1000);
        uint256 next = uint256(current) + bound(by >> 4, 1, 30 days);
        return next > type(uint48).max ? type(uint48).max : uint48(next);
    }

    function _orDefault(uint48 value, uint48 fallbackValue) internal pure returns (uint48) {
        return value == 0 ? fallbackValue : value;
    }

    uint256 internal constant INIT = 1 << NespState.INITIALIZED;
    uint256 internal constant EXEC = 1 << NespState.EXECUTING;
    uint256 internal constant REV = 1 << NespState.REVIEWING;
    uint256 internal constant DISP = 1 << NespState.DISPUTING;

    /// Picks an order for a lifecycle call. Seven times in ten it scans for a Ravenport order whose state is in
    /// `want`, so the call can succeed; otherwise, or when none matches, it picks any order, Ravenport ones first.
    function _pickOrder(uint256 seed, uint256 want) internal returns (uint256 id, NespOrder memory o) {
        _sync();
        seed = _mix(seed);
        uint256 n = core.nextOrderId() - 1;
        if (n == 0) return (0, o);
        uint256 m = ravenportOrders.length;
        if (seed % 10 < 7) {
            for (uint256 k; k < m; k++) {
                id = ravenportOrders[((seed >> 8) + k) % m];
                o = core.getOrder(id);
                if (want & (1 << o.state) != 0) return (id, o);
            }
        }
        if (m > 0 && (seed >> 4) % 4 != 0) id = ravenportOrders[(seed >> 16) % m];
        else id = 1 + (seed >> 16) % n;
        o = core.getOrder(id);
    }

    function _lastOrder() internal view returns (uint256) {
        return ravenportOrders.length == 0 ? 1 : ravenportOrders[ravenportOrders.length - 1];
    }

    function _actor(uint256 seed, address preferred) internal view returns (address) {
        return seed % 10 < 7 ? preferred : _principal(seed >> 8).addr;
    }

    function _principal(uint256 seed) internal view returns (Principal memory) {
        return principals[seed % principals.length];
    }

    /// Foundry's fuzzer favours small and boundary values; hashing spreads every bit range used as a choice.
    function _mix(uint256 seed) internal pure returns (uint256) {
        return uint256(keccak256(abi.encode(seed)));
    }

    function _freshNonce() internal returns (bytes32) {
        return keccak256(abi.encode("nonce", nonceCounter++));
    }

    mapping(bytes32 => address) internal keyRegistry;
    mapping(bytes32 => uint256) internal keyAgentId;
    mapping(bytes32 => bytes32) internal keyNonce;

    function _key(address registry, uint256 agentId, bytes32 nonce) internal pure returns (bytes32) {
        return keccak256(abi.encode(registry, agentId, nonce));
    }

    function _touch(address registry, uint256 agentId, bytes32 nonce) internal returns (bytes32 k) {
        k = _key(registry, agentId, nonce);
        if (touched[k]) return k;
        touched[k] = true;
        touchedKeys.push(k);
        (keyRegistry[k], keyAgentId[k], keyNonce[k]) = (registry, agentId, nonce);
    }

    function _spend(bytes32 key, uint256 agentIdx, bytes32 nonce) internal {
        if (++nonceUses[key] > 1) _violate(3, "a (registry, agentId, nonce) was consumed or revoked twice");
        spentNonces.push(NonceRef(agentIdx, nonce));
    }

    function _contains(uint256[] memory xs, uint256 n, uint256 x) internal pure returns (bool) {
        for (uint256 i; i < n; i++) {
            if (xs[i] == x) return true;
        }
        return false;
    }

    function _addPrincipal(address a, uint256 k) internal {
        principals.push(Principal(a, k));
        keyOf[a] = k;
    }

    function _addAgent(MockIdentityRegistry registry, uint256 id, address owner) internal {
        registry.mint(owner, id);
        agents.push(Agent(registry, id));
    }

    function _sync() internal {
        vm.warp(currentTime);
    }

    function _clearCtx() internal {
        ctxAction = Action.None;
        ctxActor = address(0);
    }

    function _record(string memory label, bool ok, bytes memory ret) internal {
        if (ok) {
            _hit(string.concat(label, ".ok"));
        } else {
            _hit(
                string.concat(label, ".revert.", ret.length >= 4 ? vm.toString(abi.encodePacked(bytes4(ret))) : "empty")
            );
        }
    }

    function _hit(string memory label) internal {
        if (hits[label]++ == 0) labels.push(label);
    }

    function _violate(uint8 property, string memory why) internal {
        if (violations[property]++ == 0) firstViolation[property] = why;
    }
}
