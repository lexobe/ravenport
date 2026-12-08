// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Test } from "forge-std/Test.sol";
import { TimelockController } from "@openzeppelin/contracts/governance/TimelockController.sol";
import { Initializable } from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";
import { ERC1967Utils } from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Utils.sol";
import { Deploy } from "../script/Deploy.s.sol";
import { Ravenport } from "../src/Ravenport.sol";
import { MockNESP } from "./mocks/MockNESP.sol";
import { MockIdentityRegistry } from "./mocks/MockIdentityRegistry.sol";
import { RavenportV2 } from "./mocks/RavenportV2.sol";

contract DeployTest is Test {
    MockNESP internal nesp = new MockNESP();
    address internal multisig = makeAddr("multisig");
    Ravenport internal ravenport;
    TimelockController internal timelock;

    function setUp() public {
        vm.setEnv("NESP_ADDRESS", vm.toString(address(nesp)));
        vm.setEnv("MULTISIG_ADDRESS", vm.toString(multisig));
        (ravenport, timelock) = new Deploy().run();
    }

    function test_ProxyIsOwnedBySevenDayTimelock() public {
        assertEq(ravenport.nesp(), address(nesp));
        assertEq(ravenport.owner(), address(timelock));
        assertGe(timelock.getMinDelay(), 7 days);
        assertTrue(timelock.hasRole(timelock.PROPOSER_ROLE(), multisig));
        assertTrue(timelock.hasRole(timelock.EXECUTOR_ROLE(), multisig));
        assertFalse(timelock.hasRole(timelock.EXECUTOR_ROLE(), address(0)));
        assertTrue(timelock.hasRole(timelock.DEFAULT_ADMIN_ROLE(), address(timelock)));
        assertFalse(timelock.hasRole(timelock.DEFAULT_ADMIN_ROLE(), msg.sender));

        address implementation =
            address(uint160(uint256(vm.load(address(ravenport), ERC1967Utils.IMPLEMENTATION_SLOT))));
        vm.expectRevert(Initializable.InvalidInitialization.selector);
        Ravenport(implementation).initialize(address(nesp), multisig);
    }

    function test_DeployedProxyRegistersAndBinds() public {
        address client = makeAddr("client");
        address contractor = makeAddr("contractor");
        MockIdentityRegistry registry = new MockIdentityRegistry();
        registry.mint(contractor, 1);
        vm.prank(client);
        uint256 orderId = nesp.createOrder(address(0), contractor, 0, 0, 0, address(0), 0, 0);
        Ravenport.ListingRef memory listing = Ravenport.ListingRef(0, "ipfs://listing", keccak256("listing"));
        Ravenport.AgentSlot memory none;
        Ravenport.AgentSlot memory own = Ravenport.AgentSlot(address(registry), 1, 0, "");

        vm.prank(client);
        ravenport.registerOrder(address(nesp), orderId, none, listing);
        vm.prank(contractor);
        ravenport.bindContractor(address(nesp), orderId, own, listing);

        assertTrue(ravenport.registration(address(nesp), orderId).contractorBound);
        (, string memory name, string memory version,,,,) = ravenport.eip712Domain();
        assertEq(name, "Ravenport");
        assertEq(version, "2");
    }

    function test_UpgradeWaitsForTimelockDelay() public {
        bytes memory upgrade = abi.encodeCall(ravenport.upgradeToAndCall, (address(new RavenportV2()), ""));
        uint256 scheduledAt = vm.getBlockTimestamp();
        vm.startPrank(multisig);
        timelock.schedule(address(ravenport), 0, upgrade, 0, 0, 7 days);

        vm.warp(scheduledAt + 7 days - 1);
        vm.expectRevert();
        timelock.execute(address(ravenport), 0, upgrade, 0, 0);

        vm.warp(scheduledAt + 7 days);
        timelock.execute(address(ravenport), 0, upgrade, 0, 0);
        vm.stopPrank();

        assertEq(RavenportV2(address(ravenport)).version(), 2);
    }

    function test_RevertWhen_ScheduleIsShorterThanSevenDays() public {
        bytes memory upgrade = abi.encodeCall(ravenport.upgradeToAndCall, (address(new RavenportV2()), ""));
        vm.expectRevert(
            abi.encodeWithSelector(TimelockController.TimelockInsufficientDelay.selector, 7 days - 1, 7 days)
        );
        vm.prank(multisig);
        timelock.schedule(address(ravenport), 0, upgrade, 0, 0, 7 days - 1);
    }
}
