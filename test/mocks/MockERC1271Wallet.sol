// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { IERC1271 } from "@openzeppelin/contracts/interfaces/IERC1271.sol";
import { ECDSA } from "@openzeppelin/contracts/utils/cryptography/ECDSA.sol";

contract MockERC1271Wallet is IERC1271 {
    address public immutable signer;

    constructor(address signer_) {
        signer = signer_;
    }

    function isValidSignature(bytes32 hash, bytes calldata signature) external view returns (bytes4) {
        (address recovered, ECDSA.RecoverError err,) = ECDSA.tryRecover(hash, signature);
        return err == ECDSA.RecoverError.NoError && recovered == signer ? this.isValidSignature.selector : bytes4(0);
    }
}

/// Answers every `isValidSignature` call with `answer` as its exact return data, or reverts with it when
/// `reverts` is set. It never looks at the hash or the signature.
contract ScriptedERC1271Wallet {
    bytes public answer;
    bool public reverts;

    function script(bytes calldata answer_, bool reverts_) external {
        answer = answer_;
        reverts = reverts_;
    }

    function isValidSignature(bytes32, bytes calldata) external view returns (bytes4) {
        bytes memory out = answer;
        bool fail = reverts;
        assembly {
            if fail { revert(add(out, 0x20), mload(out)) }
            return(add(out, 0x20), mload(out))
        }
    }
}
