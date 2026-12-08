// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Vm } from "forge-std/Vm.sol";
import { RavenportTestBase, Ravenport } from "../RavenportTestBase.sol";
import { MockNESP } from "../mocks/MockNESP.sol";
import { MockERC20 } from "../mocks/MockERC20.sol";
import { INESP } from "../../src/INESP.sol";
import { RealNesp, INespCore, NespState } from "../helpers/RealNesp.sol";
import { TestSmartWallet } from "../helpers/TestSmartWallet.sol";

/// The two-step flow on the real NESPCore (script/nesp.commit), up to acceptance: the client creates and funds on
/// NESP, then registers; the contractor binds, then accepts on NESP, and acceptance never touches Ravenport. ETH and
/// ERC-20, EOA and contract-wallet parties. NESP's lifecycle after acceptance is outside this repository's tests.
/// Skips without .nesp/.
contract TwoStepOnRealNespTest is RavenportTestBase {
    uint256 internal constant ESCROW = 1 ether;

    INespCore internal core;
    MockERC20 internal token;
    Ravenport.ListingRef internal service;

    function _deployNesp() internal override returns (MockNESP) {
        onRealNesp = true;
        return MockNESP(RealNesp.deployForSuite());
    }

    function setUp() public override {
        super.setUp();
        core = INespCore(address(nesp));
        token = new MockERC20();
        service = _listing(SERVICE);
    }

    // Helpers

    function _createEth(address client_, address contractor_) internal returns (uint256 orderId) {
        vm.deal(client_, ESCROW);
        vm.prank(client_);
        orderId = core.createAndDeposit{ value: ESCROW }(address(0), contractor_, 0, 0, 0, address(0), 0, 0, ESCROW);
    }

    function _createErc20() internal returns (uint256 orderId) {
        token.mint(client, ESCROW);
        vm.startPrank(client);
        token.approve(address(core), ESCROW);
        orderId = core.createAndDeposit(address(token), contractor, 0, 0, 0, address(0), 0, 0, ESCROW);
        vm.stopPrank();
    }

    function _ownAgent(address wallet, uint256 agentId) internal {
        registry.mint(wallet, agentId);
    }

    /// Starts recording every account access; `_assertRavenportUntouched` checks none reached Ravenport.
    function _watchRavenport() internal {
        vm.startStateDiffRecording();
    }

    function _assertRavenportUntouched() internal {
        Vm.AccountAccess[] memory accesses = vm.stopAndReturnStateDiff();
        for (uint256 i; i < accesses.length; ++i) {
            assertTrue(accesses[i].account != address(ravenport), "acceptance touched Ravenport");
        }
        assertGt(accesses.length, 0, "nothing recorded");
    }

    function _assertAcceptedAndHeldNothing(uint256 orderId) internal view {
        assertEq(core.getOrder(orderId).state, NespState.EXECUTING);
        assertEq(core.getOrder(orderId).escrow, ESCROW, "escrow stays on NESP");
        assertEq(address(ravenport).balance, 0, "Ravenport holds ETH");
        assertEq(token.balanceOf(address(ravenport)), 0, "Ravenport holds tokens");
        assertEq(token.allowance(address(ravenport), address(core)), 0, "Ravenport allowance");
        assertEq(token.allowance(client, address(ravenport)), 0, "client approved Ravenport");
    }

    function _assertRegistration(uint256 orderId, bool clientAgent, bool contractorBound) internal view {
        Ravenport.Registration memory reg = ravenport.registration(address(core), orderId);
        assertEq(reg.listingDigest, _listingDigest(service), "listing");
        assertEq(reg.clientRegistry, clientAgent ? address(registry) : address(0), "client agent");
        assertEq(reg.contractorBound, contractorBound, "contractor bound");
    }

    // NESP's read and events as the brief publishes them

    function test_GetOrderDecodesTheFourteenPublishedFields() public {
        vm.recordLogs();
        vm.prank(client);
        uint256 orderId = core.createOrder(address(token), contractor, 3 days, 2 days, 5 days, address(0), 0, 2);
        Vm.Log[] memory logs = vm.getRecordedLogs();

        INESP.Order memory o = INESP(address(core)).getOrder(orderId);
        assertEq(o.client, client);
        assertEq(o.contractor, contractor);
        assertEq(o.tokenAddr, address(token));
        assertEq(o.state, NespState.INITIALIZED);
        assertEq(o.dueSec, 3 days);
        assertEq(o.revSec, 2 days);
        assertEq(o.escrow, 0);
        assertEq(o.disSec, 5 days);
        assertEq(o.feeRecipient, address(0));
        assertEq(o.feeBps, 0);
        assertEq(o.forfeitPolicy, 2);
        assertEq(abi.encode(o), abi.encode(core.getOrder(orderId)), "src INESP and the brief's struct agree");

        bool created;
        for (uint256 i; i < logs.length; ++i) {
            if (logs[i].emitter != address(core) || logs[i].topics[0] != NespState.ORDER_CREATED) continue;
            created = true;
            assertEq(logs[i].topics[1], bytes32(orderId));
            assertEq(logs[i].topics[2], bytes32(uint256(uint160(client))));
            assertEq(logs[i].topics[3], bytes32(uint256(uint160(contractor))));
        }
        assertTrue(created, "OrderCreated");

        vm.prank(client);
        uint256 defaulted = core.createOrder(address(0), contractor, 0, 0, 0, address(0), 0, 0);
        assertEq(core.getOrder(defaulted).forfeitPolicy, 1, "policy 0 is stored as Donate");
        assertEq(abi.encode(core.getOrder(defaulted + 1)), new bytes(14 * 32), "unknown id reads as all zero");
    }

    // Happy paths: register, bind, then NESP's acceptance alone

    function test_EthEoaPartiesRegisterBindAndAccept() public {
        uint256 orderId = _createEth(client, contractor);
        _register(orderId, _clientSlot(orderId, service), service);
        _ownAgent(contractor, 30);
        _bind(orderId, _selfSlot(30), service);
        _assertRegistration(orderId, true, true);

        _watchRavenport();
        vm.prank(contractor);
        core.acceptOrder(orderId);
        _assertRavenportUntouched();

        _assertAcceptedAndHeldNothing(orderId);
        _assertRegistration(orderId, true, true);
    }

    function test_Erc20EoaPartiesRegisterBindAndAcceptWithSignedAgents() public {
        uint256 orderId = _createErc20();
        _register(orderId, _clientSlot(orderId, service), service);
        _bind(orderId, _contractorSlot(orderId, service), service);
        assertTrue(ravenport.usedNonce(address(registry), CONTRACTOR_AGENT, CONTRACTOR_NONCE));

        _watchRavenport();
        vm.prank(contractor);
        core.acceptOrder(orderId);
        _assertRavenportUntouched();

        assertEq(token.balanceOf(address(core)), ESCROW, "tokens stay on NESP");
        _assertAcceptedAndHeldNothing(orderId);
    }

    function test_SmartWalletClientCreatesAndRegistersInOneTransaction() public {
        (address walletOwner,) = makeAddrAndKey("walletOwner");
        TestSmartWallet wallet = new TestSmartWallet(walletOwner);
        bytes memory create =
            abi.encodeCall(INespCore.createAndDeposit, (address(0), contractor, 0, 0, 0, address(0), 0, 0, ESCROW));
        vm.deal(walletOwner, ESCROW);

        vm.recordLogs();
        vm.prank(walletOwner);
        uint256 orderId =
            wallet.createAndRegister{ value: ESCROW }(address(core), ESCROW, create, ravenport, _noSlot(), service);
        Vm.Log[] memory logs = vm.getRecordedLogs();

        assertEq(core.getOrder(orderId).client, address(wallet));
        assertEq(core.getOrder(orderId).escrow, ESCROW);
        bool created;
        bool registered;
        for (uint256 i; i < logs.length; ++i) {
            if (logs[i].emitter == address(core) && logs[i].topics[0] == NespState.ORDER_CREATED) {
                created = logs[i].topics[1] == bytes32(orderId)
                    && logs[i].topics[2] == bytes32(uint256(uint160(address(wallet))));
            }
            if (logs[i].emitter == address(ravenport) && logs[i].topics[0] == ORDER_REGISTERED_TOPIC) {
                registered = logs[i].topics[1] == bytes32(orderId)
                    && logs[i].topics[3] == bytes32(uint256(uint160(address(wallet))));
            }
        }
        assertTrue(created && registered, "OrderCreated and OrderRegistered for the wallet in one transaction");

        _ownAgent(contractor, 31);
        _bind(orderId, _selfSlot(31), service);
        _watchRavenport();
        vm.prank(contractor);
        core.acceptOrder(orderId);
        _assertRavenportUntouched();
        _assertAcceptedAndHeldNothing(orderId);
    }

    function test_SmartWalletContractorWithErc1271AgentOwner() public {
        (address contractorSigner,) = makeAddrAndKey("contractorSigner");
        TestSmartWallet contractorWallet = new TestSmartWallet(contractorSigner);
        (address agentSigner, uint256 agentSignerKey) = makeAddrAndKey("agentSigner");
        TestSmartWallet agentOwner = new TestSmartWallet(agentSigner);
        _ownAgent(address(agentOwner), 32);

        uint256 orderId = _createEth(client, address(contractorWallet));
        _register(orderId, _noSlot(), service);
        Ravenport.AgentSlot memory slot =
            _signedSlot(agentSignerKey, _binding(CONTRACTOR, 32, orderId, address(contractorWallet), service, "w"));

        vm.recordLogs();
        vm.startPrank(contractorSigner);
        contractorWallet.execute(
            address(ravenport), 0, abi.encodeCall(Ravenport.bindContractor, (address(core), orderId, slot, service))
        );
        Vm.Log[] memory logs = _ravenportLogs(vm.getRecordedLogs());
        _watchRavenport();
        contractorWallet.execute(address(core), 0, abi.encodeCall(INespCore.acceptOrder, (orderId)));
        vm.stopPrank();
        _assertRavenportUntouched();

        _assertAgentBoundLog(
            logs[0], orderId, address(registry), 32, CONTRACTOR, address(agentOwner), address(contractorWallet)
        );
        assertEq(core.getOrder(orderId).contractor, address(contractorWallet));
        _assertAcceptedAndHeldNothing(orderId);
        assertTrue(ravenport.usedNonce(address(registry), 32, "w"));
    }

    // Pending and abandoned states

    function test_CancelAfterRegistrationEndsBindingAndKeepsHistory() public {
        uint256 orderId = _createEth(client, contractor);
        _register(orderId, _clientSlot(orderId, service), service);
        _cancelAs(client, orderId);
        assertEq(core.getOrder(orderId).state, NespState.CANCELLED);

        Ravenport.AgentSlot memory slot = _contractorSlot(orderId, service);
        vm.expectRevert(Ravenport.ErrNotInitialized.selector);
        _bind(orderId, slot, service);
        vm.expectRevert(Ravenport.ErrNotInitialized.selector);
        _register(orderId, _noSlot(), service);
        _assertRegistration(orderId, true, false);
        assertEq(address(ravenport).balance, 0, "the refund is NESP's business");
    }

    function test_CancelAfterBindingLeavesABoundUnacceptedOrder() public {
        uint256 orderId = _createEth(client, contractor);
        _register(orderId, _noSlot(), service);
        _bind(orderId, _contractorSlot(orderId, service), service);
        _cancelAs(contractor, orderId);

        vm.expectRevert();
        vm.prank(contractor);
        core.acceptOrder(orderId);
        assertEq(core.getOrder(orderId).state, NespState.CANCELLED);
        _assertRegistration(orderId, false, true);
    }

    function test_AcceptedBeforeRegistrationCanNeverBeRegistered() public {
        uint256 orderId = _createEth(client, contractor);
        vm.prank(contractor);
        core.acceptOrder(orderId);

        vm.expectRevert(Ravenport.ErrNotInitialized.selector);
        _register(orderId, _clientSlot(orderId, service), service);
        vm.expectRevert(Ravenport.ErrNotInitialized.selector);
        _register(orderId, _noSlot(), service);
        Ravenport.AgentSlot memory slot = _contractorSlot(orderId, service);
        vm.expectRevert(Ravenport.ErrNotInitialized.selector);
        _bind(orderId, slot, service);
        _assertUnregistered(orderId);
    }

    function test_AcceptedWithoutBindingCanNeverBind() public {
        uint256 orderId = _createEth(client, contractor);
        _register(orderId, _noSlot(), service);
        vm.prank(contractor);
        core.acceptOrder(orderId);

        vm.expectRevert(Ravenport.ErrNotInitialized.selector);
        _bind(orderId, _contractorSlot(orderId, service), service);
        _assertRegistration(orderId, false, false);
    }

    function test_FailedAcceptAfterBindingCanBeRetried() public {
        uint256 orderId = _createEth(client, contractor);
        _register(orderId, _noSlot(), service);
        vm.recordLogs();
        _bind(orderId, _contractorSlot(orderId, service), service);
        assertEq(_ravenportLogs(vm.getRecordedLogs()).length, 1);

        vm.expectRevert();
        vm.prank(stranger);
        core.acceptOrder(orderId);
        assertEq(core.getOrder(orderId).state, NespState.INITIALIZED, "binding alone is not acceptance");

        vm.prank(contractor);
        core.acceptOrder(orderId);
        assertEq(core.getOrder(orderId).state, NespState.EXECUTING);
        vm.expectRevert(Ravenport.ErrNotInitialized.selector);
        _bind(orderId, _contractorSlot(orderId, service), service);
    }
}
