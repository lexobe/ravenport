// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Vm } from "forge-std/Vm.sol";

// Coinbase Smart Wallet v1.1 (github.com/coinbase/smart-wallet README, "Deployments").
address constant CSW_FACTORY = 0xBA5ED110eFDBa3D005bfC882d75358ACBbB85842;
// Safe v1.4.1 canonical deployments (github.com/safe-global/safe-deployments, src/assets/v1.4.1).
address constant SAFE_PROXY_FACTORY = 0x4e1DCf7AD4e460CfD30791CCC4F9c8a4f820ec67;
address constant SAFE_L2_SINGLETON = 0x29fcB43b46531BcA003ddC8FCB67FFE91900C762;
address constant SAFE_FALLBACK_HANDLER = 0xfd0732Dc9E303f09fCEf3a7388Ad10A83459Ec99;
// ERC-6492 detection suffix.
bytes32 constant ERC6492_MAGIC = 0x6492649264926492649264926492649264926492649264926492649264926492;

interface ICoinbaseSmartWalletFactory {
    function createAccount(bytes[] calldata owners, uint256 nonce) external payable returns (address account);
    function getAddress(bytes[] calldata owners, uint256 nonce) external view returns (address);
}

interface ICoinbaseSmartWallet {
    function execute(address target, uint256 value, bytes calldata data) external payable;
    function replaySafeHash(bytes32 hash) external view returns (bytes32);
}

interface ISafeProxyFactory {
    function createProxyWithNonce(address singleton, bytes memory initializer, uint256 saltNonce)
        external
        returns (address proxy);
}

interface ISafe {
    function setup(
        address[] calldata owners,
        uint256 threshold,
        address to,
        bytes calldata data,
        address fallbackHandler,
        address paymentToken,
        uint256 payment,
        address payable paymentReceiver
    ) external;
    function execTransaction(
        address to,
        uint256 value,
        bytes calldata data,
        uint8 operation,
        uint256 safeTxGas,
        uint256 baseGas,
        uint256 gasPrice,
        address gasToken,
        address payable refundReceiver,
        bytes memory signatures
    ) external payable returns (bool success);
    function getTransactionHash(
        address to,
        uint256 value,
        bytes calldata data,
        uint8 operation,
        uint256 safeTxGas,
        uint256 baseGas,
        uint256 gasPrice,
        address gasToken,
        address refundReceiver,
        uint256 nonce
    ) external view returns (bytes32);
    function nonce() external view returns (uint256);
    function domainSeparator() external view returns (bytes32);
}

/// @dev Builds Coinbase Smart Wallet and Safe accounts on the fork and produces the signatures
/// each one's isValidSignature accepts.
library WalletKit {
    Vm private constant VM = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    struct SignatureWrapper {
        uint8 ownerIndex;
        bytes signatureData;
    }

    function cswOwners(address owner) internal pure returns (bytes[] memory owners) {
        owners = new bytes[](1);
        owners[0] = abi.encode(owner);
    }

    /// @dev CoinbaseSmartWallet ERC1271.replaySafeHash, computed without calling the wallet so it
    /// also works for a counterfactual address.
    function cswReplaySafeHash(address wallet, bytes32 hash) internal view returns (bytes32) {
        bytes32 domainSeparator = keccak256(
            abi.encode(
                keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
                keccak256("Coinbase Smart Wallet"),
                keccak256("1"),
                block.chainid,
                wallet
            )
        );
        bytes32 structHash = keccak256(abi.encode(keccak256("CoinbaseSmartWalletMessage(bytes32 hash)"), hash));
        return keccak256(abi.encodePacked("\x19\x01", domainSeparator, structHash));
    }

    function cswSignature(address wallet, uint256 ownerKey, bytes32 hash) internal view returns (bytes memory) {
        (uint8 v, bytes32 r, bytes32 s) = VM.sign(ownerKey, cswReplaySafeHash(wallet, hash));
        return abi.encode(SignatureWrapper({ ownerIndex: 0, signatureData: abi.encodePacked(r, s, v) }));
    }

    function erc6492Wrap(address factory, bytes memory factoryCalldata, bytes memory signature)
        internal
        pure
        returns (bytes memory)
    {
        return abi.encodePacked(abi.encode(factory, factoryCalldata, signature), ERC6492_MAGIC);
    }

    function safeInitializer(address[] memory owners, uint256 threshold) internal pure returns (bytes memory) {
        return abi.encodeCall(
            ISafe.setup, (owners, threshold, address(0), "", SAFE_FALLBACK_HANDLER, address(0), 0, payable(address(0)))
        );
    }

    /// @dev Hash a Safe owner signs so that CompatibilityFallbackHandler.isValidSignature(bytes32,bytes)
    /// accepts it: EIP-712 SafeMessage over abi.encode(hash).
    function safeMessageHash(address safe, bytes32 hash) internal view returns (bytes32) {
        bytes32 safeMessage =
            keccak256(abi.encode(keccak256("SafeMessage(bytes message)"), keccak256(abi.encode(hash))));
        return keccak256(abi.encodePacked("\x19\x01", ISafe(safe).domainSeparator(), safeMessage));
    }

    /// @dev Concatenates owner ECDSA signatures in ascending owner-address order, as Safe requires.
    function safeSignatures(uint256[] memory keys, bytes32 hash) internal pure returns (bytes memory sigs) {
        for (uint256 i; i < keys.length; ++i) {
            for (uint256 j = i + 1; j < keys.length; ++j) {
                if (VM.addr(keys[j]) < VM.addr(keys[i])) (keys[i], keys[j]) = (keys[j], keys[i]);
            }
        }
        for (uint256 i; i < keys.length; ++i) {
            (uint8 v, bytes32 r, bytes32 s) = VM.sign(keys[i], hash);
            sigs = bytes.concat(sigs, abi.encodePacked(r, s, v));
        }
    }

    function safeTxHash(address safe, address to, uint256 value, bytes memory data) internal view returns (bytes32) {
        uint256 nonce = ISafe(safe).nonce();
        return ISafe(safe).getTransactionHash(to, value, data, 0, 0, 0, 0, address(0), address(0), nonce);
    }

    function safeExecData(address safe, uint256[] memory keys, address to, uint256 value, bytes memory data)
        internal
        view
        returns (bytes memory)
    {
        bytes memory signatures = safeSignatures(keys, safeTxHash(safe, to, value, data));
        return abi.encodeCall(
            ISafe.execTransaction, (to, value, data, 0, 0, 0, 0, address(0), payable(address(0)), signatures)
        );
    }
}
