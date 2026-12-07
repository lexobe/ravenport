// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { ERC20 } from "@openzeppelin/contracts/token/ERC20/ERC20.sol";

contract MockERC20 is ERC20("Mock", "MOCK") {
    function mint(address to, uint256 amount) external {
        _mint(to, amount);
    }
}

/// Burns `FEE_BPS` of every transfer, so the receiver gets less than the sent amount.
contract FeeOnTransferERC20 is MockERC20 {
    uint256 public constant FEE_BPS = 100;

    function _update(address from, address to, uint256 value) internal override {
        if (from == address(0) || to == address(0)) return super._update(from, to, value);
        uint256 fee = value * FEE_BPS / 10_000;
        super._update(from, address(0), fee);
        super._update(from, to, value - fee);
    }
}

/// Calls `hookTarget` with `hookData` inside every `transferFrom`, records the return data, and bubbles a revert.
contract ReentrantERC20 is MockERC20 {
    address public hookTarget;
    bytes public hookData;
    bytes public lastHookResult;

    function setHook(address target, bytes calldata data) external {
        hookTarget = target;
        hookData = data;
    }

    function transferFrom(address from, address to, uint256 value) public override returns (bool) {
        if (hookTarget != address(0)) {
            (bool ok, bytes memory result) = hookTarget.call(hookData);
            if (!ok) {
                assembly {
                    revert(add(result, 0x20), mload(result))
                }
            }
            lastHookResult = result;
        }
        return super.transferFrom(from, to, value);
    }
}
