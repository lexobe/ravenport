// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Vm } from "forge-std/Vm.sol";
import { IERC721 } from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import { RavenportTestBase } from "../RavenportTestBase.sol";
import { Ravenport } from "../../src/Ravenport.sol";
import { RealNesp, INespCore, NespState } from "../helpers/RealNesp.sol";

interface IOwnedUups {
    function owner() external view returns (address);
    function upgradeToAndCall(address newImplementation, bytes calldata data) external payable;
}

/// Implementation a registry owner could upgrade to: ownerOf reports one fixed address for every agent.
contract LyingIdentityRegistry {
    bytes32 internal constant IMPLEMENTATION_SLOT = 0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc;
    address internal immutable reportedOwner;

    constructor(address reportedOwner_) {
        reportedOwner = reportedOwner_;
    }

    function ownerOf(uint256) external view returns (address) {
        return reportedOwner;
    }

    function proxiableUUID() external pure returns (bytes32) {
        return IMPLEMENTATION_SLOT;
    }
}

/// @dev P1 and P5 trust the identity registry's ownerOf. This fork of Base at block 67112655 measures who controls
/// that answer for the registry SPEC §8 names. Skipped unless BASE_RPC_URL is set and .nesp/ has an artifact.
/// Nothing is sent to the chain: the upgrade below happens only in the local fork.
contract ComposedRegistryForkTest is RavenportTestBase {
    address internal constant REGISTRY_8004 = 0x8004A169FB4a3325136EB29fA0ceB6D2e539a432;
    uint256 internal constant FORK_BLOCK = 67_112_655;
    uint256 internal constant REAL_AGENT = 1;
    bytes32 internal constant IMPLEMENTATION_SLOT = 0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc;

    INespCore internal core;

    function setUp() public override {
        string memory rpc = vm.envOr("BASE_RPC_URL", string(""));
        if (bytes(rpc).length == 0 || !RealNesp.available()) vm.skip(true);
        vm.createSelectFork(rpc, FORK_BLOCK);
        super.setUp();
        core = INespCore(RealNesp.deploy(makeAddr("governance")));
        ravenport = _deployProxy(address(core));
    }

    function test_RegistryTrust_UpgradeableByOneEoa() public view {
        assertTrue(vm.load(REGISTRY_8004, IMPLEMENTATION_SLOT) != bytes32(0), "ERC-1967 proxy");
        address owner = IOwnedUups(REGISTRY_8004).owner();
        assertTrue(owner != address(0), "upgrades are open");
        assertEq(owner.code.length, 0, "the upgrade key is an EOA: no timelock, no multisig");
    }

    /// With the real registry an outsider cannot sign for a real agent. After one upgrade by the registry owner
    /// the same outsider binds that agent to an order, takes it to Forfeited as its contractor, and OrderPlaced
    /// names the real (registry, agentId).
    function test_RegistryTrust_OwnerUpgradeDefeatsAntiSmear() public {
        // Well-known labels such as "attacker" have public keys and live code on Base; use a fresh one.
        (address attacker, uint256 attackerKey) = makeAddrAndKey("ravenport-composed-fork-outsider");
        address realOwner = IERC721(REGISTRY_8004).ownerOf(REAL_AGENT);
        assertTrue(realOwner != attacker && attacker.code.length == 0, "precondition");

        Ravenport.OrderParams memory order = _order(address(0));
        order.contractor = attacker;
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        Ravenport.AgentOrderAuth memory auth = _auth(CONTRACTOR, REAL_AGENT, "fork", order, listing);
        auth.identityRegistry = REGISTRY_8004;
        auth.nesp = address(core);
        Ravenport.AgentSlot memory slot = _slot(attackerKey, auth);

        vm.deal(buyer, 1 ether);
        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        vm.prank(buyer);
        ravenport.placeOrder{ value: 1 ether }(order, _noSlot(), slot, listing, 1 ether);

        address lying = address(new LyingIdentityRegistry(attacker));
        vm.prank(IOwnedUups(REGISTRY_8004).owner());
        IOwnedUups(REGISTRY_8004).upgradeToAndCall(lying, "");

        vm.recordLogs();
        vm.prank(buyer);
        uint256 id = ravenport.placeOrder{ value: 1 ether }(order, _noSlot(), slot, listing, 1 ether);
        Vm.Log[] memory logs = vm.getRecordedLogs();
        vm.prank(attacker);
        core.acceptOrder(id);
        vm.prank(buyer);
        core.raiseDispute(id);
        vm.warp(block.timestamp + 7 days + 1);
        core.timeoutForfeit(id);

        (address contractorRegistry, address contractorOwner, uint256 contractorAgentId) = _placedContractor(logs);
        assertEq(contractorRegistry, REGISTRY_8004, "the real registry");
        assertEq(contractorAgentId, REAL_AGENT, "the real agent");
        assertEq(contractorOwner, attacker, "recorded owner differs from the owner before the upgrade");
        assertEq(core.getOrder(id).state, NespState.FORFEITED, "forfeit record on the real agent");
    }

    function _placedContractor(Vm.Log[] memory logs) internal view returns (address, address, uint256) {
        for (uint256 i; i < logs.length; i++) {
            Vm.Log memory l = logs[i];
            if (l.emitter != address(ravenport) || l.topics[0] != Ravenport.OrderPlaced.selector) continue;
            (,,,, address contractorRegistry,, address contractorOwner) =
                abi.decode(l.data, (address, address, address, address, address, address, address));
            return (contractorRegistry, contractorOwner, uint256(l.topics[3]));
        }
        revert("no OrderPlaced");
    }
}
