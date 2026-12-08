// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { IERC1271 } from "@openzeppelin/contracts/interfaces/IERC1271.sol";
import { ECDSA } from "@openzeppelin/contracts/utils/cryptography/ECDSA.sol";
import { Ravenport } from "../../src/Ravenport.sol";

/// A minimal contract wallet: its owner key executes calls through it and signs for it under ERC-1271.
/// `createAndRegister` chains the order id createOrder/createAndDeposit returns into registerOrder in one transaction.
contract TestSmartWallet is IERC1271 {
    address public immutable owner;

    error NotOwner();

    constructor(address owner_) {
        owner = owner_;
    }

    receive() external payable { }

    function execute(address target, uint256 value, bytes calldata data) external payable returns (bytes memory) {
        if (msg.sender != owner) revert NotOwner();
        return _call(target, value, data);
    }

    function createAndRegister(
        address nesp,
        uint256 value,
        bytes calldata createCall,
        Ravenport ravenport,
        Ravenport.AgentSlot calldata clientAgent,
        Ravenport.ListingRef calldata listing
    ) external payable returns (uint256 orderId) {
        if (msg.sender != owner) revert NotOwner();
        orderId = abi.decode(_call(nesp, value, createCall), (uint256));
        ravenport.registerOrder(nesp, orderId, clientAgent, listing);
    }

    function isValidSignature(bytes32 hash, bytes calldata signature) external view returns (bytes4) {
        (address recovered, ECDSA.RecoverError err,) = ECDSA.tryRecover(hash, signature);
        return err == ECDSA.RecoverError.NoError && recovered == owner ? this.isValidSignature.selector : bytes4(0);
    }

    function _call(address target, uint256 value, bytes memory data) private returns (bytes memory ret) {
        bool ok;
        (ok, ret) = target.call{ value: value }(data);
        if (!ok) {
            assembly {
                revert(add(ret, 0x20), mload(ret))
            }
        }
    }
}
