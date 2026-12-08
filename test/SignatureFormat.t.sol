// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { ECDSA } from "@openzeppelin/contracts/utils/cryptography/ECDSA.sol";
import { RavenportTestBase, Ravenport } from "./RavenportTestBase.sol";
import { MockERC1271Wallet, ScriptedERC1271Wallet } from "./mocks/MockERC1271Wallet.sol";

/// A 7702 delegate with no `isValidSignature`.
contract PlainDelegate {
    function ping() external pure returns (bool) {
        return true;
    }
}

/// The AgentBinding signature forms OZ SignatureChecker accepts: a 65-byte low-s `r‖s‖v` with v in {27, 28} from a
/// code-less owner, and an ERC-1271 answer whose first 32-byte word is the magic value from an owner with code
/// (EIP-7702 delegated EOAs included). Every other form reverts ErrBadAuth and leaves the nonce unused.
contract SignatureFormatTest is RavenportTestBase {
    uint256 internal constant SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141;
    bytes4 internal constant MAGIC = 0x1626ba7e;
    uint256 internal constant WALLET_AGENT = 99;

    uint256 internal orderId;
    Ravenport.ListingRef internal service;

    function setUp() public override {
        super.setUp();
        orderId = _createOrder();
        service = _listing(SERVICE);
        _register(orderId, _noSlot(), service);
    }

    function _digestFor(uint256 agentId) internal view returns (bytes32) {
        return _bindingDigest(_binding(CONTRACTOR, agentId, orderId, contractor, service, CONTRACTOR_NONCE));
    }

    function _bindWith(uint256 agentId, bytes memory signature) internal {
        _bind(
            orderId,
            Ravenport.AgentSlot({
                identityRegistry: address(registry), agentId: agentId, nonce: CONTRACTOR_NONCE, signature: signature
            }),
            service
        );
    }

    function _assertRejected(uint256 agentId, bytes memory signature) internal {
        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        _bindWith(agentId, signature);
        assertFalse(ravenport.usedNonce(address(registry), agentId, CONTRACTOR_NONCE), "rejected auth used the nonce");
        assertFalse(ravenport.registration(address(nesp), orderId).contractorBound, "rejected auth bound");
    }

    function _ownerVRS() internal view returns (uint8 v, bytes32 r, bytes32 s) {
        return vm.sign(contractorOwnerKey, _digestFor(CONTRACTOR_AGENT));
    }

    // ECDSA owner (no code)

    function test_CanonicalSignatureBinds() public {
        (uint8 v, bytes32 r, bytes32 s) = _ownerVRS();
        _bindWith(CONTRACTOR_AGENT, abi.encodePacked(r, s, v));
        assertTrue(ravenport.usedNonce(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE));
    }

    function test_RevertWhen_SignatureHasHighS() public {
        (uint8 v, bytes32 r, bytes32 s) = _ownerVRS();
        bytes32 highS = bytes32(SECP256K1_N - uint256(s));
        uint8 flippedV = v == 27 ? 28 : 27;
        assertEq(ecrecover(_digestFor(CONTRACTOR_AGENT), flippedV, r, highS), contractorOwner, "high-s recovers");

        _assertRejected(CONTRACTOR_AGENT, abi.encodePacked(r, highS, flippedV));
    }

    function test_RevertWhen_VIsRecoveryId() public {
        (uint8 v, bytes32 r, bytes32 s) = _ownerVRS();
        _assertRejected(CONTRACTOR_AGENT, abi.encodePacked(r, s, v - 27));
        _assertRejected(CONTRACTOR_AGENT, abi.encodePacked(r, s, 28 - v));
    }

    function testFuzz_RevertWhen_VIsAnyOtherByte(uint8 badV) public {
        vm.assume(badV != 27 && badV != 28);
        (, bytes32 r, bytes32 s) = _ownerVRS();
        _assertRejected(CONTRACTOR_AGENT, abi.encodePacked(r, s, badV));
    }

    function test_RevertWhen_SignatureIsEip2098Compact() public {
        (uint8 v, bytes32 r, bytes32 s) = _ownerVRS();
        bytes32 vs = bytes32(uint256(s) | (uint256(v - 27) << 255));
        assertEq(ECDSA.recover(_digestFor(CONTRACTOR_AGENT), r, vs), contractorOwner, "compact form recovers owner");

        _assertRejected(CONTRACTOR_AGENT, abi.encodePacked(r, vs));
    }

    function test_RevertWhen_SignatureHasExtraByte() public {
        (uint8 v, bytes32 r, bytes32 s) = _ownerVRS();
        _assertRejected(CONTRACTOR_AGENT, abi.encodePacked(r, s, v, uint8(0)));
    }

    function test_RevertWhen_SignatureIsEmpty() public {
        _assertRejected(CONTRACTOR_AGENT, "");
    }

    // ERC-1271 owner (has code)

    function _scriptedWallet(bytes memory answer, bool reverts) internal {
        ScriptedERC1271Wallet wallet = new ScriptedERC1271Wallet();
        wallet.script(answer, reverts);
        registry.mint(address(wallet), WALLET_AGENT);
    }

    function testFuzz_Erc1271AcceptsMagicAsFirstWord(bytes calldata tail) public {
        _scriptedWallet(bytes.concat(abi.encode(MAGIC), tail), false);
        _bindWith(WALLET_AGENT, "any");
        assertTrue(ravenport.usedNonce(address(registry), WALLET_AGENT, CONTRACTOR_NONCE));
    }

    function testFuzz_RevertWhen_Erc1271ReturnsAnotherWord(bytes32 word) public {
        vm.assume(word != bytes32(MAGIC));
        _scriptedWallet(abi.encode(word), false);
        _assertRejected(WALLET_AGENT, "any");
    }

    function test_RevertWhen_Erc1271MagicHasDirtyLowBytes() public {
        _scriptedWallet(abi.encodePacked(MAGIC, bytes28(uint224(1))), false);
        _assertRejected(WALLET_AGENT, "any");
    }

    function testFuzz_RevertWhen_Erc1271ReturnsShortData(uint8 length) public {
        length = uint8(bound(length, 0, 31));
        bytes memory full = abi.encode(MAGIC);
        bytes memory short = new bytes(length);
        for (uint256 i; i < length; ++i) {
            short[i] = full[i];
        }
        _scriptedWallet(short, false);
        _assertRejected(WALLET_AGENT, "any");
    }

    function test_RevertWhen_Erc1271RevertsWithMagic() public {
        _scriptedWallet(abi.encode(MAGIC), true);
        _assertRejected(WALLET_AGENT, "any");
    }

    function test_RevertWhen_Erc1271WalletSignerIsNotTheKey() public {
        (address signer,) = makeAddrAndKey("walletSigner");
        registry.mint(address(new MockERC1271Wallet(signer)), WALLET_AGENT);
        _assertRejected(WALLET_AGENT, _sign(contractorOwnerKey, _digestFor(WALLET_AGENT)));
    }

    // EIP-7702 owner: real Prague delegation through vm.signAndAttachDelegation

    function _delegateOwner(address implementation) internal {
        vm.setEvmVersion("prague");
        vm.signAndAttachDelegation(implementation, contractorOwnerKey);
        assertEq(contractorOwner.code, abi.encodePacked(hex"ef0100", implementation), "delegation designator");
    }

    function test_RevertWhen_7702OwnerWithoutErc1271SignsWithOwnKey() public {
        _delegateOwner(address(new PlainDelegate()));
        (uint8 v, bytes32 r, bytes32 s) = _ownerVRS();
        _assertRejected(CONTRACTOR_AGENT, abi.encodePacked(r, s, v));
    }

    function test_7702OwnerSignsThroughDelegateErc1271() public {
        _delegateOwner(address(new MockERC1271Wallet(contractorOwner)));
        (uint8 v, bytes32 r, bytes32 s) = _ownerVRS();
        _bindWith(CONTRACTOR_AGENT, abi.encodePacked(r, s, v));
        assertTrue(ravenport.usedNonce(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE));
    }

    function test_7702WalletOwningTheAgentBindsByCalling() public {
        (address wallet, uint256 walletKey) = makeAddrAndKey("contractor");
        assertEq(wallet, contractor);
        vm.setEvmVersion("prague");
        vm.signAndAttachDelegation(address(new PlainDelegate()), walletKey);
        assertGt(contractor.code.length, 0);
        vm.prank(contractorOwner);
        registry.transferFrom(contractorOwner, contractor, CONTRACTOR_AGENT);

        _bindWith(CONTRACTOR_AGENT, "");
        assertTrue(ravenport.registration(address(nesp), orderId).contractorBound);
        assertFalse(ravenport.usedNonce(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE));
    }
}
