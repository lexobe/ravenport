// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Test } from "forge-std/Test.sol";
import { RealNesp, INespCore, NespOrder, NespState } from "../helpers/RealNesp.sol";

/// @dev Halmos checks of the NESPCore bytecode that P1 (anti-smear) rests on. Each check creates one ETH order
/// with symbolic windows and escrow, then makes one symbolic call to any of NESP's 24 entry points, from any
/// sender, with any value, at any later time. Together they give the induction behind P1:
///   - every order starts Initialized (check_createdOrderStartsInitialized);
///   - from Initialized the only way out other than Cancelled is acceptOrder by the order's contractor;
///   - Cancelled is terminal.
/// So any order in Executing, Reviewing, Disputing, Settled or Forfeited had acceptOrder called by its contractor.
/// Run with `halmos --match-contract NespStateMachineSymbolic`. Needs .nesp/.
contract NespStateMachineSymbolicTest is Test {
    uint256 internal constant FN_COUNT = 24;
    uint256 internal constant FN_ACCEPT = 5;
    address internal constant CLIENT = address(0xC11E);
    address internal constant CONTRACTOR = address(0xC0A7);

    INespCore internal core;

    function setUp() public {
        core = INespCore(RealNesp.deploy(address(0xA11CE)));
        vm.warp(1_750_000_000);
    }

    /// One symbolic call: entry point `fn`, its arguments, sender, value and the time elapsed before it.
    struct SymCall {
        uint256 fn;
        address sender;
        uint256 a0;
        uint256 a1;
        uint256 a2;
        uint48 w;
        uint256 value;
        uint256 dt;
    }

    /// The order under test: symbolic windows and escrow.
    struct SymOrder {
        uint48 due;
        uint48 rev;
        uint48 dis;
        uint256 escrow;
    }

    function check_createdOrderStartsInitialized(SymCall memory c) public {
        vm.assume(c.fn < 4);
        c.value = 0;
        uint256 id = core.nextOrderId();
        _symbolicCall(c);
        vm.assume(core.nextOrderId() == id + 1);
        NespOrder memory o = core.getOrder(id);
        assert(o.state == NespState.INITIALIZED);
        assert(o.client != address(0) && o.contractor != address(0) && o.client != o.contractor);
    }

    function check_initializedLeavesOnlyByContractorAccept(SymOrder memory order, SymCall memory c) public {
        uint256 id = _createOrder(order);
        bool ok = _symbolicCall(c);

        NespOrder memory o = core.getOrder(id);
        bool contractorAccepted = ok && c.fn == FN_ACCEPT && c.a0 == id && c.sender == CONTRACTOR;
        assert(o.state == NespState.INITIALIZED || o.state == NespState.CANCELLED || contractorAccepted);
        if (contractorAccepted) assert(o.state == NespState.EXECUTING);
    }

    function check_cancelledIsTerminal(SymOrder memory order, bool byClient, SymCall memory c) public {
        uint256 id = _createOrder(order);
        vm.prank(byClient ? CLIENT : CONTRACTOR);
        core.cancelOrder(id);
        _symbolicCall(c);

        NespOrder memory o = core.getOrder(id);
        assert(o.state == NespState.CANCELLED);
        assert(o.escrow == 0);
    }

    /// Creates an ETH order with the given escrow; escrow 0 makes an unfunded order.
    function _createOrder(SymOrder memory order) internal returns (uint256 id) {
        vm.assume(order.escrow < 2 ** 128);
        if (order.escrow == 0) {
            vm.prank(CLIENT);
            return core.createOrder(address(0), CONTRACTOR, order.due, order.rev, order.dis, address(0), 0);
        }
        vm.deal(CLIENT, order.escrow);
        vm.prank(CLIENT);
        (bool ok, bytes memory ret) = address(core).call{ value: order.escrow }(
            abi.encodeWithSignature(
                "createAndDeposit(address,address,uint48,uint48,uint48,address,uint16,uint256)",
                address(0),
                CONTRACTOR,
                order.due,
                order.rev,
                order.dis,
                address(0),
                uint16(0),
                order.escrow
            )
        );
        require(ok);
        id = abi.decode(ret, (uint256));
    }

    function _symbolicCall(SymCall memory c) internal returns (bool ok) {
        vm.assume(c.fn < FN_COUNT && c.value < 2 ** 128);
        vm.warp(block.timestamp + (c.dt % 2 ** 40));
        vm.deal(c.sender, c.value);
        bytes memory data = _calldata(c.fn, c.a0, c.a1, c.a2, c.w, c.sender);
        vm.prank(c.sender);
        (ok,) = address(core).call{ value: c.value }(data);
    }

    /// One calldata per NESPCore entry point that is not a view. fn 23 is receive().
    function _calldata(uint256 fn, uint256 a0, uint256 a1, uint256 a2, uint48 w, address other)
        internal
        pure
        returns (bytes memory)
    {
        address x0 = address(uint160(a0));
        address x1 = address(uint160(a1));
        address x2 = address(uint160(a2));
        if (fn == 0) {
            return abi.encodeWithSignature(
                "createOrder(address,address,uint48,uint48,uint48,address,uint16)", x1, x2, w, w, w, x0, uint16(a0)
            );
        }
        if (fn == 1) {
            return abi.encodeWithSignature(
                "createOrderFor(address,address,address,uint48,uint48,uint48,address,uint16)",
                x0,
                x1,
                x2,
                w,
                w,
                w,
                other,
                uint16(a2)
            );
        }
        if (fn == 2) {
            return abi.encodeWithSignature(
                "createAndDeposit(address,address,uint48,uint48,uint48,address,uint16,uint256)",
                x1,
                x2,
                w,
                w,
                w,
                x0,
                uint16(a0),
                a2
            );
        }
        if (fn == 3) {
            return abi.encodeWithSignature(
                "createAndDepositFor(address,address,address,uint48,uint48,uint48,address,uint16,uint256)",
                x0,
                x1,
                x2,
                w,
                w,
                w,
                other,
                uint16(a0),
                a2
            );
        }
        if (fn == 4) return abi.encodeWithSignature("depositEscrow(uint256,uint256)", a0, a1);
        if (fn == 5) return abi.encodeWithSignature("acceptOrder(uint256)", a0);
        if (fn == 6) return abi.encodeWithSignature("cancelOrder(uint256)", a0);
        if (fn == 7) return abi.encodeWithSignature("markReady(uint256)", a0);
        if (fn == 8) return abi.encodeWithSignature("approveReceipt(uint256)", a0);
        if (fn == 9) return abi.encodeWithSignature("raiseDispute(uint256)", a0);
        if (fn == 10) return abi.encodeWithSignature("timeoutSettle(uint256)", a0);
        if (fn == 11) return _settleCalldata(a0, a1, a2, w, other);
        if (fn == 12) return abi.encodeWithSignature("timeoutForfeit(uint256)", a0);
        if (fn == 13) return abi.encodeWithSignature("extendDue(uint256,uint48)", a0, w);
        if (fn == 14) return abi.encodeWithSignature("extendReview(uint256,uint48)", a0, w);
        if (fn == 15) return abi.encodeWithSignature("withdraw(address)", x0);
        if (fn == 16) return abi.encodeWithSignature("setGovernance(address)", x0);
        if (fn == 17) return abi.encodeWithSignature("acceptGovernance()");
        if (fn == 18) return abi.encodeWithSignature("schedulePause(bool)", a0 & 1 == 1);
        if (fn == 19) return abi.encodeWithSignature("executePause()");
        if (fn == 20) return abi.encodeWithSignature("cancelPause()");
        if (fn == 21) return abi.encodeWithSignature("setFeeValidator(address)", x0);
        if (fn == 22) return abi.encodeWithSignature("withdrawForfeit(address,address,uint256)", x0, x1, a2);
        return "";
    }

    function _settleCalldata(uint256 a0, uint256 a1, uint256 a2, uint48 w, address acceptor)
        internal
        pure
        returns (bytes memory)
    {
        bytes memory proposerSig = abi.encodePacked(bytes32(a1), bytes32(a2), uint8(w));
        bytes memory acceptorSig = abi.encodePacked(bytes32(a2), bytes32(a0), uint8(a1));
        return abi.encodeWithSignature(
            "settleWithSigs(uint256,uint256,address,address,uint256,uint256,bytes,bytes)",
            a0,
            a1,
            address(uint160(a2)),
            acceptor,
            a2,
            uint256(w),
            proposerSig,
            acceptorSig
        );
    }
}
