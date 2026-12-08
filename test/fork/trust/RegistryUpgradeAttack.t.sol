// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Vm } from "forge-std/Vm.sol";
import { Ravenport } from "../../../src/Ravenport.sol";
import { NespOrder } from "../../helpers/RealNesp.sol";
import { TrustForkBase } from "./TrustForkBase.sol";
import { PersistentEvilRegistry, StealthEvilRegistry, AtomicEvilRegistry, ownerSlot } from "./EvilRegistry.sol";

/// @dev SPEC §7.4 under the assumption "the registry's upgrade key is honest". Whoever holds that key forges a
/// victim agent's AgentOrderAuth and drives the order to a forfeit, with real Ravenport and real NESP code.
contract RegistryUpgradeAttackTest is TrustForkBase {
    address internal attacker;
    uint256 internal attackerKey;
    address internal attackerClient = makeAddr("attackerClient");
    address internal attackerContractor = makeAddr("attackerContractor");

    Ravenport.OrderParams internal order;
    Ravenport.ListingRef internal listing;

    function setUp() public override {
        super.setUp();
        _useRealNesp();
        (attacker, attackerKey) = _freshKey("trust.attacker");
        order = _order(address(0));
        order.contractor = attackerContractor;
        listing = _listing(SERVICE);
    }

    /// @dev The victim agent as contractor, "authorized" by the attacker's key.
    function _forgedSlot(address client) internal view returns (Ravenport.AgentSlot memory) {
        return _slot(attackerKey, _regAuth(CONTRACTOR, VICTIM_AGENT, "forged", client, order, listing));
    }

    function _placeForged() internal returns (uint256 orderId) {
        Ravenport.AgentSlot memory forged = _forgedSlot(attackerClient);
        vm.prank(attackerClient);
        orderId = ravenport.placeOrder(order, _noSlot(), forged, listing, 0);
        _measure("attack.placeOrder.gas", vm.lastCallGas().gasTotalUsed);
    }

    /// @dev The single OrderPlaced in `logs` binds the victim agent to the attacker's wallets; returns its orderId.
    function _victimBinding(Vm.Log[] memory logs, address client) internal view returns (uint256 orderId) {
        uint256 found;
        for (uint256 i; i < logs.length; i++) {
            if (logs[i].emitter != address(ravenport) || logs[i].topics[0] != ORDER_PLACED_TOPIC) continue;
            found++;
            orderId = uint256(logs[i].topics[1]);
            assertEq(uint256(logs[i].topics[3]), VICTIM_AGENT, "contractorAgentId is the victim");
            OrderPlacedData memory d = _decodeOrderPlaced(logs[i].data);
            assertEq(d.client, client, "client wallet");
            assertEq(d.contractor, attackerContractor, "contractor wallet is the attacker's");
            assertEq(d.contractorRegistry, REGISTRY, "official registry");
            assertEq(d.contractorOwner, attacker, "recorded owner is the attacker");
        }
        assertEq(found, 1, "one OrderPlaced");
        NespOrder memory o = core.getOrder(orderId);
        assertEq(o.client, client, "NESP client");
        assertEq(o.contractor, attackerContractor, "NESP contractor");
    }

    /// @dev Both consents of SPEC §7.4 anti-smear come from the attacker: the forged auth and acceptOrder by the
    /// contractor wallet the attacker named. Zero escrow: the forfeit record costs only gas.
    function _driveToForfeit(uint256 orderId, address client) internal {
        vm.prank(attackerContractor);
        core.acceptOrder(orderId);
        _measure("attack.acceptOrder.gas", vm.lastCallGas().gasTotalUsed);
        vm.prank(client);
        dispute.raiseDispute(orderId);
        _measure("attack.raiseDispute.gas", vm.lastCallGas().gasTotalUsed);
        vm.warp(block.timestamp + order.disSec);
        dispute.timeoutForfeit(orderId);
        _measure("attack.timeoutForfeit.gas", vm.lastCallGas().gasTotalUsed);
        NespOrder memory o = core.getOrder(orderId);
        assertEq(o.state, FORFEITED, "forfeited");
        assertEq(o.escrow, 0, "no escrow was at stake");
    }

    function test_Control_ForgedAuthRevertsWhileRegistryIsHonest() public {
        assertEq(reg.ownerOf(VICTIM_AGENT), VICTIM_OWNER, "victim owner at the pinned block");
        Ravenport.AgentSlot memory forged = _forgedSlot(attackerClient);
        vm.prank(attackerClient);
        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        ravenport.placeOrder(order, _noSlot(), forged, listing, 0);
    }

    /// @dev Malicious implementation stays installed; the implementation slot shows it.
    function test_PersistentUpgrade_ForgedAuthBindsVictimAndReachesForfeit() public {
        address evil = address(new PersistentEvilRegistry(REGISTRY_IMPL, VICTIM_AGENT, attacker));
        vm.prank(REGISTRY_OWNER);
        reg.upgradeToAndCall(evil, "");
        _measure("attack.persistent.upgrade.gas", vm.lastCallGas().gasTotalUsed);

        assertEq(reg.ownerOf(VICTIM_AGENT), attacker, "ownerOf lies");
        assertEq(reg.ownerOf(2), 0x6F0FaBeBc27a866be65336cB64DEeF9880B5C1AC, "other agents unchanged");
        assertEq(_implOfRegistry(), evil, "slot shows the new implementation");

        vm.recordLogs();
        uint256 orderId = _placeForged();
        assertEq(_victimBinding(vm.getRecordedLogs(), attackerClient), orderId, "orderId");
        _driveToForfeit(orderId, attackerClient);
        _measure("fork.basefee.wei", block.basefee);
    }

    /// @dev One upgradeToAndCall rewrites the victim's owner and puts the honest implementation back. From then
    /// on the implementation slot holds the verified code; only the single Upgraded event remains.
    function test_StealthUpgrade_ForgedAuthBindsVictimWhileSlotShowsHonestCode() public {
        address evil = address(new StealthEvilRegistry(REGISTRY_IMPL));
        vm.recordLogs();
        vm.prank(REGISTRY_OWNER);
        reg.upgradeToAndCall(evil, abi.encodeCall(StealthEvilRegistry.seize, (VICTIM_AGENT, attacker)));
        _measure("attack.stealth.upgrade.gas", vm.lastCallGas().gasTotalUsed);
        Vm.Log[] memory upgradeLogs = vm.getRecordedLogs();

        assertEq(_countLogsIn(upgradeLogs, REGISTRY, UPGRADED_TOPIC), 1, "exactly one Upgraded event");
        assertEq(_countLogsIn(upgradeLogs, REGISTRY, TRANSFER_TOPIC), 0, "no Transfer event");
        assertEq(_implOfRegistry(), REGISTRY_IMPL, "slot holds the verified implementation again");
        assertEq(reg.ownerOf(VICTIM_AGENT), attacker, "owner rewritten");
        assertEq(reg.balanceOf(attacker), 0, "balances untouched: the only state trace besides ownerOf");

        vm.recordLogs();
        uint256 orderId = _placeForged();
        assertEq(_victimBinding(vm.getRecordedLogs(), attackerClient), orderId, "orderId");
        _driveToForfeit(orderId, attackerClient);

        // Hand the agent back; the forged fact stays in the log forever.
        vm.prank(REGISTRY_OWNER);
        reg.upgradeToAndCall(evil, abi.encodeCall(StealthEvilRegistry.seize, (VICTIM_AGENT, VICTIM_OWNER)));
        assertEq(reg.ownerOf(VICTIM_AGENT), VICTIM_OWNER, "victim owns the agent again");
        assertEq(_implOfRegistry(), REGISTRY_IMPL, "verified implementation");
    }

    /// @dev Upgrade, forged placeOrder and restore in one transaction from the upgrade key. Every registry slot
    /// holds its honest value before and after; block-boundary reads of the registry see nothing. The order's
    /// client is the registry proxy itself, because the call comes from inside it.
    function test_AtomicUpgrade_LeavesNoStateTraceInTheRegistry() public {
        address evil = address(new AtomicEvilRegistry(REGISTRY_IMPL));
        Ravenport.AgentSlot memory forged = _forgedSlot(REGISTRY);
        bytes memory place = abi.encodeCall(Ravenport.placeOrder, (order, _noSlot(), forged, listing, 0));
        bytes32 ownerBefore = vm.load(REGISTRY, ownerSlot(VICTIM_AGENT));

        vm.recordLogs();
        vm.prank(REGISTRY_OWNER);
        reg.upgradeToAndCall(
            evil, abi.encodeCall(AtomicEvilRegistry.act, (VICTIM_AGENT, attacker, address(ravenport), place))
        );
        _measure("attack.atomic.tx.gas", vm.lastCallGas().gasTotalUsed);
        Vm.Log[] memory logs = vm.getRecordedLogs();

        assertEq(_implOfRegistry(), REGISTRY_IMPL, "implementation slot unchanged across the tx");
        assertEq(vm.load(REGISTRY, ownerSlot(VICTIM_AGENT)), ownerBefore, "owner slot unchanged across the tx");
        assertEq(reg.ownerOf(VICTIM_AGENT), VICTIM_OWNER, "ownerOf honest after the tx");
        assertEq(_countLogsIn(logs, REGISTRY, UPGRADED_TOPIC), 1, "the Upgraded event is the only registry trace");
        assertEq(_countLogsIn(logs, REGISTRY, TRANSFER_TOPIC), 0, "no Transfer event");
        _victimBinding(logs, REGISTRY);
    }
}
