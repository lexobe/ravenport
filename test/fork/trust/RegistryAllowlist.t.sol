// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Ravenport } from "../../../src/Ravenport.sol";
import { MockIdentityRegistry } from "../../mocks/MockIdentityRegistry.sol";
import { TrustForkBase } from "./TrustForkBase.sol";
import { PersistentEvilRegistry } from "./EvilRegistry.sol";
import { RavenportVariant } from "./variants/RavenportVariant.sol";

/// @dev Mitigation candidate: an owner-managed allowlist of identity registries in Ravenport. It decides which
/// registry contract Ravenport reads, not what code that contract runs.
contract RegistryAllowlistTest is TrustForkBase {
    Ravenport internal plain;
    Ravenport internal listed;
    address internal sellerKeyOwner;
    uint256 internal sellerKey;
    uint256 internal sellerAgent;
    Ravenport.OrderParams internal order;
    Ravenport.ListingRef internal listing;

    function setUp() public override {
        super.setUp();
        _useRealNesp();
        plain = _deployVariant(RavenportVariant.Scope.Owner, false);
        listed = _deployVariant(RavenportVariant.Scope.Owner, true);
        vm.prank(admin);
        RavenportVariant(address(listed)).setRegistryAllowed(REGISTRY, true);
        (sellerKeyOwner, sellerKey) = _freshKey("trust.sellerOwner");
        vm.prank(sellerKeyOwner);
        sellerAgent = reg.register();
        order = _order(address(0));
        listing = _listing(SERVICE);
    }

    function _place(Ravenport target, uint256 key, uint256 agentId, bytes32 nonce) internal returns (uint256 gas) {
        ravenport = target;
        Ravenport.AgentSlot memory slot = _slot(key, _regAuth(CONTRACTOR, agentId, nonce, buyer, order, listing));
        vm.prank(buyer);
        target.placeOrder(order, _noSlot(), slot, listing, 0);
        return vm.lastCallGas().gasTotalUsed;
    }

    function test_AllowlistCostPerOrder() public {
        uint256 withoutList = _place(plain, sellerKey, sellerAgent, "a");
        uint256 withList = _place(listed, sellerKey, sellerAgent, "a");
        _measure("allowlist.placeOrder.gas.without", withoutList);
        _measure("allowlist.placeOrder.gas.with", withList);
        assertGt(withList, withoutList, "the allowlist read costs gas");
    }

    /// @dev Same pair in the other order, to rule out warm-storage effects from the first call.
    function test_AllowlistCostPerOrder_ReverseOrder() public {
        uint256 withList = _place(listed, sellerKey, sellerAgent, "a");
        uint256 withoutList = _place(plain, sellerKey, sellerAgent, "a");
        _measure("allowlist.placeOrder.gas.with.first", withList);
        _measure("allowlist.placeOrder.gas.without.second", withoutList);
        assertGt(withList, withoutList, "the allowlist read costs gas");
    }

    /// @dev The allowlisted official registry is upgraded; the allowlist still accepts it and the forged auth binds.
    function test_AllowlistDoesNotStopAnUpgradedRegistry() public {
        (address attacker, uint256 attackerKey) = _freshKey("trust.attacker");
        address evil = address(new PersistentEvilRegistry(REGISTRY_IMPL, VICTIM_AGENT, attacker));
        vm.prank(REGISTRY_OWNER);
        reg.upgradeToAndCall(evil, "");
        _place(listed, attackerKey, VICTIM_AGENT, "forged");
        _observe("allowlist.upgradedRegistry", "forged auth binds");
    }

    /// @dev Permissionless cost: any other registry, even an honest one, is refused until the owner (a 7-day
    /// timelock under SPEC §5.1) lists it.
    function test_AllowlistRefusesUnlistedRegistries() public {
        MockIdentityRegistry other = new MockIdentityRegistry();
        other.mint(sellerKeyOwner, 1);
        Ravenport.AgentOrderAuth memory auth = _regAuth(CONTRACTOR, 1, "n", buyer, order, listing);
        auth.identityRegistry = address(other);
        ravenport = listed;
        Ravenport.AgentSlot memory slot = _slot(sellerKey, auth);
        vm.prank(buyer);
        vm.expectRevert(RavenportVariant.ErrRegistryNotAllowed.selector);
        listed.placeOrder(order, _noSlot(), slot, listing, 0);
    }
}
