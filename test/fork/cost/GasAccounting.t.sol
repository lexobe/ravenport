// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { IERC20 } from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import { ForkBase } from "../ForkBase.sol";

/// @dev The same four transactions experiments/attack-cost/crosscheck-anvil.sh sends to a local
/// anvil fork, so the forge gas accounting can be compared with real receipts (refund included).
contract GasAccountingTest is ForkBase {
    address internal constant USDC = 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913;
    address internal constant SPENDER = 0x000000000000000000000000000000000000cafE;

    function test_ReferenceTransactions() public {
        address sender = makeAddr("crosscheck");
        vm.deal(sender, 1 ether);
        _txOk("ETH transfer to a fresh address", sender, address(0xbEEF), 0.0001 ether, "");
        _txOk(
            "register an 8004 identity",
            sender,
            address(REGISTRY),
            0,
            abi.encodeCall(REGISTRY.register, ("https://agent.example/.well-known/registration.json"))
        );
        _txOk("USDC approve", sender, USDC, 0, abi.encodeCall(IERC20.approve, (SPENDER, 100e6)));
        _txOk("USDC approve to zero (storage refund)", sender, USDC, 0, abi.encodeCall(IERC20.approve, (SPENDER, 0)));
        _writeScenario("gas_accounting", "reference transactions for crosscheck-anvil.sh");
    }
}
