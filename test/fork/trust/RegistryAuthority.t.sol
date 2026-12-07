// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { OwnableUpgradeable } from "@openzeppelin/contracts-upgradeable/access/OwnableUpgradeable.sol";
import { TrustForkBase } from "./TrustForkBase.sol";
import { PersistentEvilRegistry, IMPL_SLOT } from "./EvilRegistry.sol";

/// @dev Who can change the registry's code, and how fast. experiments/8004-trust/authority.py covers the parts a
/// fork cannot show: verified source, bytecode match, and the owner's transaction history.
contract RegistryAuthorityTest is TrustForkBase {
    bytes32 internal constant ADMIN_SLOT = 0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103;
    bytes32 internal constant BEACON_SLOT = 0xa3f0ad74e5423aebfd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50;

    function test_RegistryIsUupsProxyOwnedByAnEoa() public view {
        assertEq(_implOfRegistry(), REGISTRY_IMPL, "implementation slot");
        assertEq(vm.load(REGISTRY, ADMIN_SLOT), bytes32(0), "no ERC-1967 admin");
        assertEq(vm.load(REGISTRY, BEACON_SLOT), bytes32(0), "no beacon");
        assertEq(REGISTRY.code.length, 130, "proxy is a bare forwarder");
        assertEq(reg.owner(), REGISTRY_OWNER, "owner");
        assertEq(REGISTRY_OWNER.code.length, 0, "owner has no code: an EOA, no EIP-7702 delegation");
        assertEq(reg.getVersion(), "2.0.0", "version");
    }

    function test_OwnerUpgradesInOneCallWithNoDelay() public {
        address next = address(new PersistentEvilRegistry(REGISTRY_IMPL, VICTIM_AGENT, makeAddr("attacker")));
        uint256 t0 = block.timestamp;

        vm.prank(REGISTRY_OWNER);
        reg.upgradeToAndCall(next, "");
        _measure("registry.upgrade.gas", vm.lastCallGas().gasTotalUsed);

        assertEq(_implOfRegistry(), next, "new code is live");
        assertEq(block.timestamp, t0, "same block, no queue");
    }

    function test_RevertWhen_NonOwnerUpgrades() public {
        address next = address(new PersistentEvilRegistry(REGISTRY_IMPL, VICTIM_AGENT, makeAddr("attacker")));
        vm.expectRevert(abi.encodeWithSelector(OwnableUpgradeable.OwnableUnauthorizedAccount.selector, address(this)));
        reg.upgradeToAndCall(next, "");
    }

    /// @dev SLOAD reads only the executing contract's storage, so Ravenport could learn the registry's
    /// implementation on-chain only from a getter. The registry exposes none.
    function test_RegistryExposesNoImplementationGetter() public {
        (bool ok,) = REGISTRY.staticcall(abi.encodeWithSignature("implementation()"));
        assertFalse(ok, "implementation()");
        (ok,) = REGISTRY.staticcall(abi.encodeWithSignature("getImplementation()"));
        assertFalse(ok, "getImplementation()");
        (ok,) = REGISTRY.staticcall(abi.encodeWithSignature("proxiableUUID()"));
        assertFalse(ok, "proxiableUUID() reverts through the proxy");
        (ok,) = REGISTRY.staticcall(abi.encodeWithSignature("admin()"));
        assertFalse(ok, "admin()");
        assertEq(REGISTRY.codehash, keccak256(REGISTRY.code), "codehash is the proxy's, unchanged by upgrades");
        bytes32 before = REGISTRY.codehash;
        address next = address(new PersistentEvilRegistry(REGISTRY_IMPL, 0, address(1)));
        vm.prank(REGISTRY_OWNER);
        reg.upgradeToAndCall(next, "");
        assertEq(REGISTRY.codehash, before, "EXTCODEHASH does not see an upgrade");
        assertTrue(vm.load(REGISTRY, IMPL_SLOT) != bytes32(uint256(uint160(REGISTRY_IMPL))), "only the slot does");
    }
}
