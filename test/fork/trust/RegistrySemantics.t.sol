// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { IERC721Errors } from "@openzeppelin/contracts/interfaces/draft-IERC6093.sol";
import { Vm } from "forge-std/Vm.sol";
import { Ravenport } from "../../../src/Ravenport.sol";
import { TrustForkBase } from "./TrustForkBase.sol";

/// @dev The official registry's behavior that decides Ravenport's signer scope (SPEC §10.2), observed on a fork.
contract RegistrySemanticsTest is TrustForkBase {
    bytes32 internal constant AGENT_WALLET_SET_TYPEHASH =
        keccak256("AgentWalletSet(uint256 agentId,address newWallet,address owner,uint256 deadline)");
    bytes32 internal constant ID_COUNTER_SLOT = 0xa040f782729de4970518741823ec1276cbcd41a0c7493f62d173341566a04e00;

    address internal alice;
    uint256 internal aliceKey;
    address internal bob;
    uint256 internal bobKey;
    address internal carol;
    address internal hotWallet;
    uint256 internal hotWalletKey;

    function setUp() public override {
        super.setUp();
        (alice, aliceKey) = _freshKey("trust.alice");
        (bob, bobKey) = _freshKey("trust.bob");
        (carol,) = _freshKey("trust.carol");
        (hotWallet, hotWalletKey) = _freshKey("trust.hotWallet");
    }

    function _register(address who) internal returns (uint256 agentId) {
        vm.prank(who);
        agentId = reg.register();
    }

    function _walletSig(uint256 key, uint256 agentId, address newWallet, address agentOwner, uint256 deadline)
        internal
        view
        returns (bytes memory)
    {
        bytes32 domain = keccak256(
            abi.encode(DOMAIN_TYPEHASH, keccak256("ERC8004IdentityRegistry"), keccak256("1"), block.chainid, REGISTRY)
        );
        bytes32 structHash = keccak256(abi.encode(AGENT_WALLET_SET_TYPEHASH, agentId, newWallet, agentOwner, deadline));
        return _sign(key, keccak256(abi.encodePacked("\x19\x01", domain, structHash)));
    }

    function _setWallet(address caller, uint256 agentId, address newWallet, uint256 newWalletKey) internal {
        uint256 deadline = block.timestamp + 5 minutes;
        bytes memory sig = _walletSig(newWalletKey, agentId, newWallet, reg.ownerOf(agentId), deadline);
        vm.prank(caller);
        reg.setAgentWallet(agentId, newWallet, deadline, sig);
    }

    // ownerOf for ids that do not exist, and no burn

    function test_OwnerOfRevertsForUnmintedIds() public {
        uint256 next = uint256(vm.load(REGISTRY, ID_COUNTER_SLOT));
        _measure("registry.agentsMinted", next);
        assertTrue(reg.ownerOf(next - 1) != address(0), "last minted id exists");
        vm.expectRevert(abi.encodeWithSelector(IERC721Errors.ERC721NonexistentToken.selector, next));
        reg.ownerOf(next);
        vm.expectRevert(abi.encodeWithSelector(IERC721Errors.ERC721NonexistentToken.selector, type(uint256).max));
        reg.ownerOf(type(uint256).max);
    }

    /// @dev The verified code has no burn path: no burn function, and transfers to address(0) revert. A burned id
    /// can only appear through an upgrade; ownerOf would then revert like an unminted id.
    function test_NoBurnPath() public {
        uint256 id = _register(alice);
        vm.prank(alice);
        (bool ok,) = REGISTRY.call(abi.encodeWithSignature("burn(uint256)", id));
        assertFalse(ok, "burn(uint256) does not exist");
        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(IERC721Errors.ERC721InvalidReceiver.selector, address(0)));
        reg.transferFrom(alice, address(0), id);
        assertEq(reg.ownerOf(id), alice, "still owned");
    }

    /// @dev Ids start at 0 and agent 0 is real, while OrderPlaced writes agentId 0 for an empty slot. The registry
    /// field (address(0) for an empty slot) is the only thing that tells them apart.
    function test_AgentZeroExistsAndSharesTheEmptySlotTopic() public {
        _useRealNesp();
        assertTrue(reg.ownerOf(0) != address(0), "agent 0 is minted");

        (address sellerKeyOwner, uint256 sellerKey) = _freshKey("trust.sellerOwner");
        uint256 sellerAgent = _register(sellerKeyOwner);
        Ravenport.OrderParams memory order = _order(address(0));
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        Ravenport.AgentSlot memory sellerSlot =
            _slot(sellerKey, _regAuth(CONTRACTOR, sellerAgent, "n", buyer, order, listing));

        vm.recordLogs();
        vm.prank(buyer);
        ravenport.placeOrder(order, _noSlot(), sellerSlot, listing, 0);
        Vm.Log[] memory logs = vm.getRecordedLogs();
        Vm.Log memory placed = logs[logs.length - 1];
        assertEq(placed.topics[0], ORDER_PLACED_TOPIC, "OrderPlaced");
        assertEq(uint256(placed.topics[2]), 0, "empty client slot is clientAgentId 0, the same topic as agent 0");
        assertEq(_decodeOrderPlaced(placed.data).clientRegistry, address(0), "only clientRegistry disambiguates");
    }

    // ERC-721 approvals can move the agent

    function test_ApprovedAddressCanTakeTheAgent() public {
        uint256 id = _register(alice);
        vm.prank(alice);
        reg.approve(bob, id);
        vm.prank(bob);
        reg.transferFrom(alice, bob, id);
        assertEq(reg.ownerOf(id), bob, "approved address took the agent");
        assertEq(reg.getApproved(id), address(0), "approval cleared on transfer");
    }

    function test_OperatorCanTakeTheAgentAndLosesPowerAfter() public {
        uint256 id = _register(alice);
        vm.prank(alice);
        reg.setApprovalForAll(bob, true);
        vm.prank(bob);
        reg.transferFrom(alice, carol, id);
        assertEq(reg.ownerOf(id), carol, "operator moved the agent");
        assertFalse(reg.isApprovedForAll(carol, bob), "operator approval belongs to the old owner");
        vm.prank(bob);
        vm.expectRevert(abi.encodeWithSelector(IERC721Errors.ERC721InsufficientApproval.selector, bob, id));
        reg.transferFrom(carol, bob, id);
    }

    // agentWallet

    function test_AgentWalletDefaultsToTheRegistrant() public {
        uint256 id = _register(alice);
        assertEq(reg.getAgentWallet(id), alice, "registrant");
        assertEq(reg.getAgentWallet(VICTIM_AGENT), VICTIM_OWNER, "agent 1 at the pinned block: wallet = owner");
    }

    function test_SetAgentWalletRequiresTheNewWalletsSignature() public {
        uint256 id = _register(alice);
        uint256 deadline = block.timestamp + 5 minutes;
        bytes memory ownerSig = _walletSig(aliceKey, id, hotWallet, alice, deadline);
        vm.prank(alice);
        vm.expectRevert(bytes("invalid wallet sig"));
        reg.setAgentWallet(id, hotWallet, deadline, ownerSig);

        bytes memory farSig = _walletSig(hotWalletKey, id, hotWallet, alice, deadline + 1);
        vm.prank(alice);
        vm.expectRevert(bytes("deadline too far"));
        reg.setAgentWallet(id, hotWallet, deadline + 1, farSig);

        _setWallet(alice, id, hotWallet, hotWalletKey);
        assertEq(reg.getAgentWallet(id), hotWallet, "set with the wallet's signature");
    }

    function test_AgentWalletHasNoPowerOverTheAgent() public {
        uint256 id = _register(alice);
        _setWallet(alice, id, hotWallet, hotWalletKey);

        vm.startPrank(hotWallet);
        vm.expectRevert(abi.encodeWithSelector(IERC721Errors.ERC721InsufficientApproval.selector, hotWallet, id));
        reg.transferFrom(alice, hotWallet, id);
        vm.expectRevert(bytes("Not authorized"));
        reg.setAgentURI(id, "ipfs://hijack");
        vm.expectRevert(bytes("Not authorized"));
        reg.unsetAgentWallet(id);
        vm.stopPrank();
        uint256 deadline = block.timestamp + 5 minutes;
        bytes memory sig = _walletSig(bobKey, id, bob, alice, deadline);
        vm.prank(hotWallet);
        vm.expectRevert(bytes("Not authorized"));
        reg.setAgentWallet(id, bob, deadline, sig);
    }

    function test_ApprovedAddressCanPointTheAgentWalletAtItself() public {
        uint256 id = _register(alice);
        vm.prank(alice);
        reg.approve(bob, id);
        _setWallet(bob, id, bob, bobKey);
        assertEq(reg.getAgentWallet(id), bob, "approved address set the wallet to itself");
        assertEq(reg.ownerOf(id), alice, "without moving the agent");
    }

    function test_TransferClearsTheAgentWallet() public {
        uint256 id = _register(alice);
        _setWallet(alice, id, hotWallet, hotWalletKey);
        vm.prank(alice);
        reg.transferFrom(alice, carol, id);
        assertEq(reg.getAgentWallet(id), address(0), "cleared on transfer");
    }

    function test_OwnerCanUnsetTheAgentWallet() public {
        uint256 id = _register(alice);
        _setWallet(alice, id, hotWallet, hotWalletKey);
        vm.prank(alice);
        reg.unsetAgentWallet(id);
        assertEq(reg.getAgentWallet(id), address(0), "unset");
    }

    function test_SetAgentWalletDomainIsTheRegistrys() public view {
        (, string memory name, string memory version, uint256 chainId, address verifying,,) = reg.eip712Domain();
        assertEq(name, "ERC8004IdentityRegistry", "name");
        assertEq(version, "1", "version");
        assertEq(chainId, 8453, "Base");
        assertEq(verifying, REGISTRY, "proxy");
    }
}
