// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Test } from "forge-std/Test.sol";
import { Vm } from "forge-std/Vm.sol";
import { TimelockController } from "@openzeppelin/contracts/governance/TimelockController.sol";
import { Ravenport } from "../../src/Ravenport.sol";
import { Deploy } from "../../script/Deploy.s.sol";
import { RealNesp, INespCore } from "../helpers/RealNesp.sol";

interface IIdentityRegistry {
    function register(string calldata agentURI) external returns (uint256 agentId);
    function ownerOf(uint256 agentId) external view returns (address);
    function transferFrom(address from, address to, uint256 tokenId) external;
}

interface IGasPriceOracle {
    function getL1Fee(bytes memory unsignedTx) external view returns (uint256);
}

interface INespLifecycle {
    function raiseDispute(uint256 orderId) external;
    function timeoutForfeit(uint256 orderId) external;
    function cancelOrder(uint256 orderId) external;
    function createOrder(
        address tokenAddr,
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        address feeRecipient,
        uint16 feeBps
    ) external returns (uint256);
}

/// @dev Forks Base at a pinned block, deploys the real NESPCore and a Ravenport proxy owned by the
/// 7-day timelock from script/Deploy.s.sol, and records every measured transaction for
/// experiments/attack-cost. Skips when BASE_RPC_URL is unset or .nesp/ has no artifact.
abstract contract ForkBase is Test {
    uint256 internal constant FORK_BLOCK = 67_112_655;
    IIdentityRegistry internal constant REGISTRY = IIdentityRegistry(0x8004A169FB4a3325136EB29fA0ceB6D2e539a432);
    IGasPriceOracle internal constant GAS_PRICE_ORACLE = IGasPriceOracle(0x420000000000000000000000000000000000000F);
    string internal constant AUTH_TYPE =
        "AgentOrderAuth(uint8 role,address identityRegistry,uint256 agentId,address nesp,address client,address contractor,address tokenAddr,uint48 dueSec,uint48 revSec,uint48 disSec,uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce)";
    string internal constant RAW_DIR = "experiments/attack-cost/raw/";
    uint8 internal constant CLIENT = 0;
    uint8 internal constant CONTRACTOR = 1;
    uint8 internal constant SERVICE = 0;
    uint8 internal constant DEMAND = 1;
    uint8 internal constant SETTLED = 4;
    uint8 internal constant FORFEITED = 5;
    uint8 internal constant CANCELLED = 6;

    Ravenport internal ravenport;
    TimelockController internal timelock;
    INespCore internal nesp;
    address internal multisig = makeAddr("multisig");

    string private _steps;
    string private _nonGas;

    function setUp() public virtual {
        string memory url = vm.envOr("BASE_RPC_URL", string(""));
        if (bytes(url).length == 0 || !RealNesp.available()) vm.skip(true);
        vm.createSelectFork(url, FORK_BLOCK);
        vm.setEvmVersion("prague");
        nesp = INespCore(RealNesp.deploy(makeAddr("nespGovernance")));
        (ravenport, timelock) = new Deploy().deploy(address(nesp), multisig);
    }

    // ---- 8004 and AgentOrderAuth ----

    function _register(address owner) internal returns (uint256 agentId) {
        vm.prank(owner);
        agentId = REGISTRY.register("https://agent.example/.well-known/registration.json");
    }

    function _order(address contractor, address tokenAddr) internal pure returns (Ravenport.OrderParams memory) {
        return Ravenport.OrderParams({
            contractor: contractor, tokenAddr: tokenAddr, dueSec: 3 days, revSec: 2 days, disSec: 5 days
        });
    }

    function _listing(uint8 kind) internal pure returns (Ravenport.ListingRef memory) {
        return Ravenport.ListingRef({
            kind: kind, uri: "https://agent.example/svc-translate.json", contentHash: keccak256("listing bytes v1")
        });
    }

    function _auth(
        uint8 role,
        uint256 agentId,
        address client,
        Ravenport.OrderParams memory order,
        Ravenport.ListingRef memory listing
    ) internal view returns (Ravenport.AgentOrderAuth memory auth) {
        auth.role = role;
        auth.identityRegistry = address(REGISTRY);
        auth.agentId = agentId;
        auth.nesp = address(nesp);
        auth.client = client;
        auth.contractor = order.contractor;
        auth.tokenAddr = order.tokenAddr;
        auth.dueSec = order.dueSec;
        auth.revSec = order.revSec;
        auth.disSec = order.disSec;
        auth.listingKind = listing.kind;
        auth.listingUri = listing.uri;
        auth.listingHash = listing.contentHash;
        auth.nonce = keccak256(abi.encode(role, agentId, client, order.contractor));
    }

    function _digest(Ravenport.AgentOrderAuth memory auth, address verifyingContract) internal view returns (bytes32) {
        bytes32 domainSeparator = keccak256(
            abi.encode(
                keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
                keccak256("Ravenport"),
                keccak256("1"),
                block.chainid,
                verifyingContract
            )
        );
        return
            keccak256(abi.encodePacked("\x19\x01", domainSeparator, vm.eip712HashStruct(AUTH_TYPE, abi.encode(auth))));
    }

    function _digest(Ravenport.AgentOrderAuth memory auth) internal view returns (bytes32) {
        return _digest(auth, address(ravenport));
    }

    function _ecdsa(uint256 key, bytes32 digest) internal pure returns (bytes memory) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, digest);
        return abi.encodePacked(r, s, v);
    }

    function _slot(Ravenport.AgentOrderAuth memory auth, bytes memory signature)
        internal
        pure
        returns (Ravenport.AgentSlot memory)
    {
        return Ravenport.AgentSlot({
            identityRegistry: auth.identityRegistry, agentId: auth.agentId, nonce: auth.nonce, signature: signature
        });
    }

    function _eoaSlot(
        uint256 ownerKey,
        uint8 role,
        uint256 agentId,
        address client,
        Ravenport.OrderParams memory order,
        Ravenport.ListingRef memory listing
    ) internal view returns (Ravenport.AgentSlot memory) {
        Ravenport.AgentOrderAuth memory auth = _auth(role, agentId, client, order, listing);
        return _slot(auth, _ecdsa(ownerKey, _digest(auth)));
    }

    function _noSlot() internal pure returns (Ravenport.AgentSlot memory empty) { }

    /// @dev placeOrder calldata for an ETH service order between EOA-owned agents; a zero key
    /// leaves that agent slot empty.
    function _serviceOrderData(
        address client,
        uint256 clientKey,
        uint256 clientAgentId,
        address contractor,
        uint256 contractorKey,
        uint256 contractorAgentId,
        uint256 amount
    ) internal view returns (bytes memory) {
        Ravenport.OrderParams memory order = _order(contractor, address(0));
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        Ravenport.AgentSlot memory clientSlot;
        Ravenport.AgentSlot memory contractorSlot;
        if (clientKey != 0) clientSlot = _eoaSlot(clientKey, CLIENT, clientAgentId, client, order, listing);
        if (contractorKey != 0) {
            contractorSlot = _eoaSlot(contractorKey, CONTRACTOR, contractorAgentId, client, order, listing);
        }
        return _placeOrderData(order, clientSlot, contractorSlot, listing, amount);
    }

    function _placeOrderData(
        Ravenport.OrderParams memory order,
        Ravenport.AgentSlot memory clientSlot,
        Ravenport.AgentSlot memory contractorSlot,
        Ravenport.ListingRef memory listing,
        uint256 amount
    ) internal pure returns (bytes memory) {
        return abi.encodeCall(Ravenport.placeOrder, (order, clientSlot, contractorSlot, listing, amount));
    }

    // ---- Logs ----

    struct Placed {
        uint256 orderId;
        address client;
        address contractor;
        address clientRegistry;
        address contractorRegistry;
        address clientOwner;
        address contractorOwner;
    }

    function _placed(Vm.Log[] memory logs) internal view returns (Placed memory p) {
        for (uint256 i; i < logs.length; ++i) {
            if (logs[i].emitter != address(ravenport) || logs[i].topics[0] != Ravenport.OrderPlaced.selector) continue;
            p.orderId = uint256(logs[i].topics[1]);
            (, p.client, p.contractor, p.clientRegistry, p.contractorRegistry, p.clientOwner, p.contractorOwner) =
                abi.decode(logs[i].data, (address, address, address, address, address, address, address));
            return p;
        }
        revert("no OrderPlaced");
    }

    /// @dev Counts logs NESP emitted with `topic0` for `orderId` (every NESP order event indexes it).
    function _nespEvents(Vm.Log[] memory logs, bytes32 topic0, uint256 orderId) internal view returns (uint256 n) {
        for (uint256 i; i < logs.length; ++i) {
            if (
                logs[i].emitter == address(nesp) && logs[i].topics[0] == topic0 && uint256(logs[i].topics[1]) == orderId
            ) {
                ++n;
            }
        }
    }

    function _ravenportEvents(Vm.Log[] memory logs) internal view returns (uint256 n) {
        for (uint256 i; i < logs.length; ++i) {
            if (logs[i].emitter == address(ravenport) && logs[i].topics[0] == Ravenport.OrderPlaced.selector) ++n;
        }
    }

    // ---- Measured transactions ----

    /// @dev Sends one top-level call as `from` and records its transaction gas (intrinsic and
    /// calldata included, refund capped at 1/5, EIP-7623 floor applied) and its L1 data fee from
    /// the GasPriceOracle predeploy at the pinned block.
    function _tx(string memory step, address from, address to, uint256 value, bytes memory data)
        internal
        returns (bool ok, bytes memory ret)
    {
        vm.prank(from, from);
        (ok, ret) = to.call{ value: value }(data);
        uint256 txGas = _txGas(vm.lastCallGas(), data);
        _logStep(step, from, to, ok, ret, txGas, GAS_PRICE_ORACLE.getL1Fee(_unsignedTx(to, value, data, txGas)));
    }

    function _txGas(Vm.Gas memory gas, bytes memory data) private pure returns (uint256 txGas) {
        uint256 used = gas.gasTotalUsed;
        uint256 refund = gas.gasRefunded > 0 ? uint256(int256(gas.gasRefunded)) : 0;
        txGas = used - (refund < used / 5 ? refund : used / 5);
        uint256 floor = 21_000 + 10 * _calldataTokens(data);
        if (txGas < floor) txGas = floor;
    }

    function _txOk(string memory step, address from, address to, uint256 value, bytes memory data)
        internal
        returns (bytes memory ret)
    {
        bool ok;
        (ok, ret) = _tx(step, from, to, value, data);
        if (!ok) {
            assembly ("memory-safe") {
                revert(add(ret, 32), mload(ret))
            }
        }
    }

    function _txReverts(string memory step, address from, address to, uint256 value, bytes memory data, bytes4 err)
        internal
    {
        (bool ok, bytes memory ret) = _tx(step, from, to, value, data);
        assertFalse(ok, step);
        assertEq(bytes4(ret), err, step);
    }

    function _nonGasCost(string memory key, uint256 value) internal {
        _nonGas = string.concat(_nonGas, bytes(_nonGas).length == 0 ? "" : ",", '"', key, '":', vm.toString(value));
    }

    function _writeScenario(string memory scenario, string memory claim) internal {
        string memory json = string.concat(
            '{"scenario":"',
            scenario,
            '","claim":"',
            claim,
            '","forkBlock":',
            vm.toString(FORK_BLOCK),
            ',"l2BaseFeeWei":',
            vm.toString(block.basefee),
            ',"evm":"',
            vm.getEvmVersion(),
            '","steps":[',
            _steps,
            '],"nonGas":{',
            _nonGas,
            "}}\n"
        );
        vm.writeFile(string.concat(RAW_DIR, scenario, ".json"), json);
    }

    function _logStep(
        string memory step,
        address from,
        address to,
        bool ok,
        bytes memory ret,
        uint256 txGas,
        uint256 l1Fee
    ) private {
        string memory row = string.concat(
            '{"step":"',
            step,
            '","from":"',
            vm.toString(from),
            '","to":"',
            vm.toString(to),
            '","ok":',
            ok ? "true" : "false",
            ',"error":"',
            ok ? "" : vm.toString(abi.encodePacked(bytes4(ret))),
            '","l2Gas":',
            vm.toString(txGas),
            ',"l1FeeWei":',
            vm.toString(l1Fee),
            "}"
        );
        _steps = string.concat(_steps, bytes(_steps).length == 0 ? "" : ",", row);
    }

    function _calldataTokens(bytes memory data) private pure returns (uint256 tokens) {
        for (uint256 i; i < data.length; ++i) {
            tokens += data[i] == 0 ? 1 : 4;
        }
    }

    // ---- Unsigned EIP-1559 transaction, RLP-encoded, as GasPriceOracle.getL1Fee expects ----

    function _unsignedTx(address to, uint256 value, bytes memory data, uint256 gasLimit)
        private
        view
        returns (bytes memory)
    {
        uint256 priorityFee = 1_000_000;
        bytes memory payload = bytes.concat(
            _rlpUint(block.chainid),
            _rlpUint(42),
            _rlpUint(priorityFee),
            _rlpUint(2 * block.basefee + priorityFee),
            _rlpUint(gasLimit),
            _rlpBytes(abi.encodePacked(to)),
            _rlpUint(value),
            _rlpBytes(data),
            hex"c0"
        );
        return bytes.concat(hex"02", _rlpHeader(0xc0, payload.length), payload);
    }

    function _rlpUint(uint256 x) private pure returns (bytes memory) {
        return _rlpBytes(_bigEndian(x));
    }

    function _rlpBytes(bytes memory b) private pure returns (bytes memory) {
        if (b.length == 1 && uint8(b[0]) < 0x80) return b;
        return bytes.concat(_rlpHeader(0x80, b.length), b);
    }

    function _rlpHeader(uint8 offset, uint256 len) private pure returns (bytes memory) {
        if (len <= 55) return abi.encodePacked(uint8(offset + len));
        bytes memory lenBytes = _bigEndian(len);
        return bytes.concat(abi.encodePacked(uint8(offset + 55 + lenBytes.length)), lenBytes);
    }

    function _bigEndian(uint256 x) private pure returns (bytes memory b) {
        while (x != 0) {
            b = bytes.concat(abi.encodePacked(uint8(x & 0xff)), b);
            x >>= 8;
        }
    }
}
