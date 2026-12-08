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

/// SPEC §2.3: the only accepted forms are a 65-byte low-s `r‖s‖v` with v in {27, 28} from a code-less owner,
/// and an ERC-1271 answer whose first 32-byte word is the encoded magic value from an owner with code.
/// Every rejection reverts ErrBadAuth and leaves the nonce unused.
contract SignatureFormatTest is RavenportTestBase {
    uint256 internal constant SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141;
    bytes4 internal constant MAGIC = 0x1626ba7e;
    bytes32 internal constant NONCE = "seller-nonce";
    uint256 internal constant WALLET_AGENT = 99;

    Ravenport.OrderParams internal order;
    Ravenport.ListingRef internal service;

    function setUp() public override {
        super.setUp();
        order = _order(address(0));
        service = _listing(SERVICE);
    }

    function _authDigest(uint256 agentId) internal view returns (bytes32) {
        return _digest(_auth(CONTRACTOR, agentId, NONCE, order, service), address(ravenport));
    }

    function _placeWith(uint256 agentId, bytes memory signature) internal {
        Ravenport.AgentSlot memory slot = Ravenport.AgentSlot({
            identityRegistry: address(registry), agentId: agentId, nonce: NONCE, signature: signature
        });
        vm.prank(buyer);
        ravenport.placeOrder(order, _noSlot(), slot, service, 0);
    }

    function _assertRejected(uint256 agentId, bytes memory signature) internal {
        vm.expectRevert(Ravenport.ErrBadAuth.selector);
        _placeWith(agentId, signature);
        assertFalse(ravenport.usedNonce(address(registry), agentId, NONCE), "rejected auth used the nonce");
    }

    function _sellerVRS() internal view returns (uint8 v, bytes32 r, bytes32 s) {
        return vm.sign(sellerOwnerKey, _authDigest(SELLER_AGENT));
    }

    // ECDSA owner (no code)

    function test_RevertWhen_SignatureHasHighS() public {
        (uint8 v, bytes32 r, bytes32 s) = _sellerVRS();
        bytes32 highS = bytes32(SECP256K1_N - uint256(s));
        uint8 flippedV = v == 27 ? 28 : 27;
        assertEq(ecrecover(_authDigest(SELLER_AGENT), flippedV, r, highS), sellerOwner, "high-s form recovers owner");

        _assertRejected(SELLER_AGENT, abi.encodePacked(r, highS, flippedV));
    }

    function test_RevertWhen_VIsRecoveryId() public {
        (uint8 v, bytes32 r, bytes32 s) = _sellerVRS();
        _assertRejected(SELLER_AGENT, abi.encodePacked(r, s, v - 27));
        _assertRejected(SELLER_AGENT, abi.encodePacked(r, s, 28 - v));
    }

    function test_RevertWhen_SignatureIsEip2098Compact() public {
        (uint8 v, bytes32 r, bytes32 s) = _sellerVRS();
        bytes32 vs = bytes32(uint256(s) | (uint256(v - 27) << 255));
        assertEq(ECDSA.recover(_authDigest(SELLER_AGENT), r, vs), sellerOwner, "compact form recovers owner");

        _assertRejected(SELLER_AGENT, abi.encodePacked(r, vs));
    }

    function test_RevertWhen_SignatureHasExtraByte() public {
        (uint8 v, bytes32 r, bytes32 s) = _sellerVRS();
        _assertRejected(SELLER_AGENT, abi.encodePacked(r, s, v, uint8(0)));
    }

    function test_RevertWhen_SignatureIsEmpty() public {
        _assertRejected(SELLER_AGENT, "");
    }

    // ERC-1271 owner (has code)

    function _scriptedWallet(bytes memory answer, bool reverts) internal returns (ScriptedERC1271Wallet wallet) {
        wallet = new ScriptedERC1271Wallet();
        wallet.script(answer, reverts);
        registry.mint(address(wallet), WALLET_AGENT);
    }

    function testFuzz_Erc1271AcceptsMagicAsFirstWord(bytes calldata tail) public {
        _scriptedWallet(bytes.concat(abi.encode(MAGIC), tail), false);
        _placeWith(WALLET_AGENT, "any");
        assertTrue(ravenport.usedNonce(address(registry), WALLET_AGENT, NONCE));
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

    // EIP-7702 owner: real Prague delegation through vm.signAndAttachDelegation

    function _delegateSellerOwner(address implementation) internal {
        vm.setEvmVersion("prague");
        vm.signAndAttachDelegation(implementation, sellerOwnerKey);
        assertEq(sellerOwner.code, abi.encodePacked(hex"ef0100", implementation), "delegation designator");
    }

    function test_RevertWhen_7702OwnerWithoutErc1271SignsWithOwnKey() public {
        _delegateSellerOwner(address(new PlainDelegate()));
        (uint8 v, bytes32 r, bytes32 s) = _sellerVRS();
        _assertRejected(SELLER_AGENT, abi.encodePacked(r, s, v));
    }

    function test_7702OwnerSignsThroughDelegateErc1271() public {
        _delegateSellerOwner(address(new MockERC1271Wallet(sellerOwner)));
        (uint8 v, bytes32 r, bytes32 s) = _sellerVRS();
        _placeWith(SELLER_AGENT, abi.encodePacked(r, s, v));
        assertTrue(ravenport.usedNonce(address(registry), SELLER_AGENT, NONCE));
    }
}
