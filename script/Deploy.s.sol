// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Script } from "forge-std/Script.sol";
import { ERC1967Proxy } from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import { TimelockController } from "@openzeppelin/contracts/governance/TimelockController.sol";
import { Ravenport } from "../src/Ravenport.sol";

/// Usage: NESP_ADDRESS=0x... MULTISIG_ADDRESS=0x... forge script script/Deploy.s.sol --rpc-url <rpc> --broadcast
contract Deploy is Script {
    uint256 public constant MIN_DELAY = 7 days;

    function run() external returns (Ravenport ravenport, TimelockController timelock) {
        address nesp = vm.envAddress("NESP_ADDRESS");
        address multisig = vm.envAddress("MULTISIG_ADDRESS");
        vm.startBroadcast();
        (ravenport, timelock) = deploy(nesp, multisig);
        vm.stopBroadcast();
    }

    function deploy(address nesp, address multisig) public returns (Ravenport, TimelockController) {
        address[] memory members = new address[](1);
        members[0] = multisig;
        TimelockController timelock = new TimelockController(MIN_DELAY, members, members, address(0));
        Ravenport implementation = new Ravenport();
        ERC1967Proxy proxy = new ERC1967Proxy(
            address(implementation), abi.encodeCall(Ravenport.initialize, (nesp, address(timelock)))
        );
        return (Ravenport(address(proxy)), timelock);
    }
}
