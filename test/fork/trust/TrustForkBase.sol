// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { console } from "forge-std/console.sol";
import { Vm } from "forge-std/Vm.sol";
import { ERC1967Proxy } from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import { RavenportTestBase } from "../../RavenportTestBase.sol";
import { Ravenport } from "../../../src/Ravenport.sol";
import { RealNesp, INespCore } from "../../helpers/RealNesp.sol";
import { RavenportVariant } from "./variants/RavenportVariant.sol";
import { IMPL_SLOT } from "./EvilRegistry.sol";

/// @dev The functions of the official ERC-8004 IdentityRegistryUpgradeable 2.0.0 that these tests use.
interface IIdentityRegistry {
    function ownerOf(uint256 agentId) external view returns (address);
    function balanceOf(address owner) external view returns (uint256);
    function getApproved(uint256 agentId) external view returns (address);
    function isApprovedForAll(address owner, address operator) external view returns (bool);
    function approve(address to, uint256 agentId) external;
    function setApprovalForAll(address operator, bool approved) external;
    function transferFrom(address from, address to, uint256 agentId) external;
    function register() external returns (uint256 agentId);
    function setAgentURI(uint256 agentId, string calldata newURI) external;
    function getAgentWallet(uint256 agentId) external view returns (address);
    function setAgentWallet(uint256 agentId, address newWallet, uint256 deadline, bytes calldata signature) external;
    function unsetAgentWallet(uint256 agentId) external;
    function owner() external view returns (address);
    function upgradeToAndCall(address newImplementation, bytes calldata data) external payable;
    function getVersion() external pure returns (string memory);
    function eip712Domain()
        external
        view
        returns (bytes1, string memory, string memory, uint256, address, bytes32, uint256[] memory);
}

/// @dev NESPCore functions the attack tests need beyond test/helpers/RealNesp.sol.
interface INespDispute {
    function raiseDispute(uint256 orderId) external;
    function timeoutForfeit(uint256 orderId) external;
}

/// @dev Forks Base at a pinned block against the official ERC-8004 Identity Registry. Skips when BASE_RPC_URL is
/// unset, so CI stays green; tests that place orders also skip without the .nesp/ artifact.
abstract contract TrustForkBase is RavenportTestBase {
    uint256 internal constant PINNED_BLOCK = 67_112_655;
    address internal constant REGISTRY = 0x8004A169FB4a3325136EB29fA0ceB6D2e539a432;
    address internal constant REGISTRY_IMPL = 0x7274e874CA62410a93Bd8bf61c69d8045E399c02;
    address internal constant REGISTRY_OWNER = 0x547289319C3e6aedB179C0b8e8aF0B5ACd062603;
    /// @dev agentId 1: owned by an EOA at the pinned block, agentWallet equal to that owner.
    uint256 internal constant VICTIM_AGENT = 1;
    address internal constant VICTIM_OWNER = 0x89E9E1ab11dD1B138b1dcE6d6A4a0926aaFD5029;
    uint8 internal constant FORFEITED = 5;
    bytes32 internal constant UPGRADED_TOPIC = keccak256("Upgraded(address)");
    bytes32 internal constant TRANSFER_TOPIC = keccak256("Transfer(address,address,uint256)");
    bytes32 internal constant ORDER_PLACED_TOPIC = keccak256(
        "OrderPlaced(uint256,uint256,uint256,address,address,address,address,address,address,address,uint8,string,bytes32)"
    );

    /// @dev The non-indexed fields of Ravenport's OrderPlaced.
    struct OrderPlacedData {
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

    IIdentityRegistry internal reg = IIdentityRegistry(REGISTRY);
    INespCore internal core;
    INespDispute internal dispute;

    function setUp() public virtual override {
        string memory rpc = vm.envOr("BASE_RPC_URL", string(""));
        if (bytes(rpc).length == 0) vm.skip(true);
        vm.createSelectFork(rpc, PINNED_BLOCK);
        super.setUp();
    }

    function _useRealNesp() internal {
        if (!RealNesp.available()) vm.skip(true);
        core = INespCore(RealNesp.deploy(makeAddr("governance")));
        dispute = INespDispute(address(core));
        ravenport = _deployProxy(address(core));
    }

    function _deployVariant(RavenportVariant.Scope scope, bool allowlist) internal returns (Ravenport) {
        ERC1967Proxy proxy = new ERC1967Proxy(
            address(new RavenportVariant(scope, allowlist)),
            abi.encodeCall(RavenportVariant.initialize, (address(core), admin))
        );
        // RavenportVariant keeps Ravenport's ABI, so the tests drive it through the same interface.
        return Ravenport(address(proxy));
    }

    /// @dev An AgentOrderAuth for an agent of the official registry, for an order placed by `client`.
    function _regAuth(
        uint8 role,
        uint256 agentId,
        bytes32 nonce,
        address client,
        Ravenport.OrderParams memory order,
        Ravenport.ListingRef memory listing
    ) internal view returns (Ravenport.AgentOrderAuth memory auth) {
        auth = _auth(role, agentId, nonce, order, listing);
        auth.identityRegistry = REGISTRY;
        auth.nesp = address(core);
        auth.client = client;
    }

    /// @dev A key whose address has no code on the fork. Well-known labels are not safe on Base: the addresses of
    /// makeAddr("attacker") and makeAddr("admin") carry EIP-7702 delegations at the pinned block.
    function _freshKey(string memory label) internal returns (address addr, uint256 key) {
        (addr, key) = makeAddrAndKey(label);
        assertEq(addr.code.length, 0, string.concat(label, " has code on the fork"));
    }

    function _implOfRegistry() internal view returns (address) {
        return address(uint160(uint256(vm.load(REGISTRY, IMPL_SLOT))));
    }

    /// @dev Event data is the ABI tuple of the non-indexed fields; prefixing the head offset makes it the
    /// encoding of one OrderPlacedData argument.
    function _decodeOrderPlaced(bytes memory data) internal pure returns (OrderPlacedData memory) {
        return abi.decode(bytes.concat(abi.encode(uint256(32)), data), (OrderPlacedData));
    }

    function _countLogsIn(Vm.Log[] memory logs, address emitter, bytes32 topic0) internal pure returns (uint256 n) {
        for (uint256 i; i < logs.length; i++) {
            if (logs[i].emitter == emitter && logs[i].topics.length > 0 && logs[i].topics[0] == topic0) n++;
        }
    }

    /// @dev One machine-readable measurement per line; experiments/8004-trust/run.py collects them.
    function _measure(string memory key, uint256 value) internal pure {
        console.log(string.concat("MEASURE ", key, " ", vm.toString(value)));
    }

    function _observe(string memory key, string memory value) internal pure {
        console.log(string.concat("OBSERVE ", key, " ", value));
    }
}
