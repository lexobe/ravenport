// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { IERC721Errors } from "@openzeppelin/contracts/interfaces/draft-IERC6093.sol";
import { IERC1271 } from "@openzeppelin/contracts/interfaces/IERC1271.sol";
import { ECDSA } from "@openzeppelin/contracts/utils/cryptography/ECDSA.sol";
import { Vm } from "forge-std/Vm.sol";
import { Ravenport } from "../../../src/Ravenport.sol";
import { MockERC1271Wallet } from "../../mocks/MockERC1271Wallet.sol";
import { TrustForkBase } from "./TrustForkBase.sol";
import { RavenportVariant } from "./variants/RavenportVariant.sol";

/// @dev An EIP-7702 delegate with no ERC-1271 support, like a plain batch executor.
contract NoSignatureDelegate {
    function ping() external pure returns (bool) {
        return true;
    }
}

/// @dev An EIP-7702 delegate that answers ERC-1271 with the account's own ECDSA key.
contract SelfSignedDelegate is IERC1271 {
    function isValidSignature(bytes32 hash, bytes calldata signature) external view returns (bytes4) {
        (address signer, ECDSA.RecoverError err,) = ECDSA.tryRecover(hash, signature);
        return err == ECDSA.RecoverError.NoError && signer == address(this) ? this.isValidSignature.selector : bytes4(0);
    }
}

/// @dev SPEC §10.2. Who besides the NFT owner may sign an AgentOrderAuth, tried on three test-only variants
/// against the official registry: Owner (today), OwnerOrWallet (8004 agentWallet), OwnerOrOperator (ERC-721
/// getApproved / isApprovedForAll). Each test is one attacker or lifecycle scenario; the expected row is what
/// each variant must do, in that order.
contract SignerScopeTest is TrustForkBase {
    string[3] internal NAMES = ["owner", "ownerOrWallet", "ownerOrOperator"];
    Ravenport[3] internal variants;

    address internal alice;
    uint256 internal aliceKey;
    address internal bob;
    uint256 internal bobKey;
    address internal carol;
    address internal hot;
    uint256 internal hotKey;
    uint256 internal agent;

    Ravenport.OrderParams internal order;
    Ravenport.ListingRef internal listing;

    function setUp() public override {
        super.setUp();
        _useRealNesp();
        for (uint256 s; s < 3; s++) {
            variants[s] = _deployVariant(RavenportVariant.Scope(s), false);
        }
        (alice, aliceKey) = _freshKey("trust.alice");
        (bob, bobKey) = _freshKey("trust.bob");
        (carol,) = _freshKey("trust.carol");
        (hot, hotKey) = _freshKey("trust.hot");
        vm.prank(alice);
        agent = reg.register();
        order = _order(address(0));
        listing = _listing(SERVICE);
    }

    // helpers

    function _signAll(uint256 key, bytes32 nonce) internal returns (Ravenport.AgentSlot[3] memory slots) {
        for (uint256 s; s < 3; s++) {
            ravenport = variants[s];
            slots[s] = _slot(key, _regAuth(CONTRACTOR, agent, nonce, buyer, order, listing));
        }
    }

    /// @dev Places the order on each variant; true where it bound the agent. A bound order must name `signer`
    /// in AuthSigner.
    function _submitAll(Ravenport.AgentSlot[3] memory slots, address signer, string memory gasKey)
        internal
        returns (bool[3] memory bound)
    {
        for (uint256 s; s < 3; s++) {
            vm.recordLogs();
            vm.prank(buyer);
            try variants[s].placeOrder(order, _noSlot(), slots[s], listing, 0) {
                bound[s] = true;
                if (bytes(gasKey).length > 0) {
                    _measure(string.concat(gasKey, ".", NAMES[s]), vm.lastCallGas().gasTotalUsed);
                }
                assertEq(_authSigner(vm.getRecordedLogs()), signer, "AuthSigner");
            } catch (bytes memory err) {
                assertEq(bytes4(err), Ravenport.ErrBadAuth.selector, "only ErrBadAuth");
            }
        }
    }

    function _bindsAll(uint256 key, bytes32 nonce) internal returns (bool[3] memory) {
        return _submitAll(_signAll(key, nonce), vm.addr(key), "");
    }

    function _authSigner(Vm.Log[] memory logs) internal pure returns (address signer) {
        bytes32 topic = keccak256("AuthSigner(address,uint256,address)");
        for (uint256 i; i < logs.length; i++) {
            if (logs[i].topics[0] == topic) signer = abi.decode(logs[i].data, (address));
        }
    }

    function _expect(string memory scenario, bool[3] memory got, bool[3] memory want) internal {
        for (uint256 s; s < 3; s++) {
            _observe(string.concat("scope.", scenario, ".", NAMES[s]), got[s] ? "binds" : "rejected");
            assertEq(got[s], want[s], string.concat(scenario, " / ", NAMES[s]));
        }
    }

    function _setWallet(address caller, address newWallet, uint256 newWalletKey) internal {
        uint256 deadline = block.timestamp + 5 minutes;
        bytes32 domain = keccak256(
            abi.encode(DOMAIN_TYPEHASH, keccak256("ERC8004IdentityRegistry"), keccak256("1"), block.chainid, REGISTRY)
        );
        bytes32 structHash = keccak256(
            abi.encode(
                keccak256("AgentWalletSet(uint256 agentId,address newWallet,address owner,uint256 deadline)"),
                agent,
                newWallet,
                reg.ownerOf(agent),
                deadline
            )
        );
        bytes memory sig = _sign(newWalletKey, keccak256(abi.encodePacked("\x19\x01", domain, structHash)));
        vm.prank(caller);
        reg.setAgentWallet(agent, newWallet, deadline, sig);
    }

    function _transfer(address from, address to) internal {
        vm.prank(from);
        reg.transferFrom(from, to, agent);
    }

    // scenarios

    function test_OwnerSigns() public {
        _expect(
            "ownerSigns", _submitAll(_signAll(aliceKey, "n"), alice, "gas.placeOrder.ownerSigned"), [true, true, true]
        );
    }

    /// @dev The owner keeps its key offline and sets a hot agentWallet; the hot key leaks.
    function test_HotWalletKeyCompromised() public {
        _setWallet(alice, hot, hotKey);
        _expect(
            "hotWalletLeaked",
            _submitAll(_signAll(hotKey, "n"), hot, "gas.placeOrder.walletSigned"),
            [false, true, false]
        );
    }

    function test_StaleWalletAfterTransfer() public {
        _setWallet(alice, hot, hotKey);
        _transfer(alice, carol);
        _expect("staleWalletAfterTransfer", _bindsAll(hotKey, "n"), [false, false, false]);
    }

    /// @dev agentWallet defaults to the registrant; the registry clears it when the agent changes hands.
    function test_RegistrantAfterTransfer() public {
        _transfer(alice, carol);
        _expect("registrantAfterTransfer", _bindsAll(aliceKey, "n"), [false, false, false]);
    }

    function test_AuthSignedBeforeTransferIsDeadAfter() public {
        Ravenport.AgentSlot[3] memory slots = _signAll(aliceKey, "n");
        _transfer(alice, carol);
        _expect("authSignedBeforeTransfer", _submitAll(slots, alice, ""), [false, false, false]);
    }

    /// @dev E.g. a marketplace or helper the owner approved for one agent.
    function test_ApprovedAddressSigns() public {
        vm.prank(alice);
        reg.approve(bob, agent);
        _expect("approvedSigns", _bindsAll(bobKey, "n"), [false, false, true]);
    }

    function test_OperatorSigns() public {
        vm.prank(alice);
        reg.setApprovalForAll(bob, true);
        _expect(
            "operatorSigns",
            _submitAll(_signAll(bobKey, "n"), bob, "gas.placeOrder.operatorSigned"),
            [false, false, true]
        );
    }

    /// @dev setAgentWallet accepts an approved caller, so an approved address can make itself the agentWallet
    /// (one MetadataSet event, agent not moved) and then sign under the wallet scope too.
    function test_ApprovedAddressMakesItselfTheWallet() public {
        vm.prank(alice);
        reg.approve(bob, agent);
        _setWallet(bob, bob, bobKey);
        _expect("approvedBecomesWallet", _bindsAll(bobKey, "n"), [false, true, true]);
    }

    /// @dev Under every scope an approval is already full power: the approved address takes the agent and signs
    /// as its owner. The Transfer event and the cleared agentWallet are the visible traces.
    function test_OperatorTakesTheAgentThenSigns() public {
        vm.prank(alice);
        reg.setApprovalForAll(bob, true);
        vm.prank(bob);
        reg.transferFrom(alice, bob, agent);
        _expect("operatorTakesAgent", _bindsAll(bobKey, "n"), [true, true, true]);
    }

    function test_OldOperatorAfterTransfer() public {
        vm.prank(alice);
        reg.setApprovalForAll(bob, true);
        _transfer(alice, carol);
        _expect("oldOperatorAfterTransfer", _bindsAll(bobKey, "n"), [false, false, false]);
    }

    /// @dev Revoking the delegate kills every auth it signed and has not used, with no revokeAuth per nonce.
    function test_RevokingTheDelegateKillsItsOutstandingAuths() public {
        _setWallet(alice, hot, hotKey);
        Ravenport.AgentSlot[3] memory walletSlots = _signAll(hotKey, "w");
        vm.prank(alice);
        reg.unsetAgentWallet(agent);
        _expect("walletUnsetBeforeUse", _submitAll(walletSlots, hot, ""), [false, false, false]);

        vm.prank(alice);
        reg.approve(bob, agent);
        Ravenport.AgentSlot[3] memory approvedSlots = _signAll(bobKey, "a");
        vm.prank(alice);
        reg.approve(address(0), agent);
        _expect("approvalRevokedBeforeUse", _submitAll(approvedSlots, bob, ""), [false, false, false]);
    }

    /// @dev The offline-owner use case with no Ravenport change: the agent's owner is an ERC-1271 account whose
    /// hot key signs. The hot key binds the agent under every scope but cannot move it.
    function test_SmartAccountOwnerWithHotSigningKey() public {
        address account = address(new MockERC1271Wallet(hot));
        _transfer(alice, account);
        _expect("smartAccountOwner", _submitAll(_signAll(hotKey, "n"), account, ""), [true, true, true]);
        vm.prank(hot);
        vm.expectRevert(abi.encodeWithSelector(IERC721Errors.ERC721InsufficientApproval.selector, hot, agent));
        reg.transferFrom(account, hot, agent);
    }

    /// @dev SignatureChecker sends any owner with code to ERC-1271, EIP-7702 accounts included. An owner whose
    /// delegate lacks isValidSignature cannot sign with its own key; the registry's setAgentWallet tries ECDSA
    /// first and accepts the same key.
    function test_Eip7702OwnerNeedsAnErc1271Delegate() public {
        vm.setEvmVersion("prague");
        vm.signAndAttachDelegation(address(new NoSignatureDelegate()), aliceKey);
        assertEq(alice.code.length, 23, "alice is a delegated EOA");
        _expect("eip7702OwnerNo1271", _bindsAll(aliceKey, "a"), [false, false, false]);

        vm.signAndAttachDelegation(address(new SelfSignedDelegate()), aliceKey);
        _expect("eip7702OwnerWith1271", _bindsAll(aliceKey, "b"), [true, true, true]);

        vm.signAndAttachDelegation(address(new NoSignatureDelegate()), hotKey);
        _setWallet(alice, hot, hotKey);
        assertEq(reg.getAgentWallet(agent), hot, "registry accepts the delegated EOA's ECDSA signature");
    }
}
