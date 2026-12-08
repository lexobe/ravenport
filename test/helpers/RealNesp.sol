// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Vm } from "forge-std/Vm.sol";

/// @dev Deploys the NESPCore artifact that script/build-nesp.sh writes to .nesp/.
library RealNesp {
    Vm private constant VM = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
    string internal constant ARTIFACT = ".nesp/NESPCore.json";

    function available() internal view returns (bool) {
        return VM.exists(ARTIFACT);
    }

    /// getCode + create rather than deployCode, so Halmos can deploy it too.
    function deploy(address governance) internal returns (address core) {
        bytes memory initCode = abi.encodePacked(VM.getCode(ARTIFACT), abi.encode(governance));
        assembly {
            core := create(0, add(initCode, 0x20), mload(initCode))
        }
        require(core != address(0), "NESPCore deploy failed");
    }
}

/// @dev Mirrors NESP's `Order` struct; enums decode as uint8.
struct NespOrder {
    address client;
    address contractor;
    address tokenAddr;
    uint8 state;
    uint48 dueSec;
    uint48 revSec;
    uint256 escrow;
    uint48 startTime;
    uint48 readyAt;
    uint48 disputeStart;
    uint48 disSec;
    address feeRecipient;
    uint16 feeBps;
}

interface INespCore {
    function getOrder(uint256 orderId) external view returns (NespOrder memory);
    function depositEscrow(uint256 orderId, uint256 amount) external payable;
    function acceptOrder(uint256 orderId) external;
    function markReady(uint256 orderId) external;
    function approveReceipt(uint256 orderId) external;
    function withdraw(address tokenAddr) external;
    function withdrawableOf(address tokenAddr, address account) external view returns (uint256);

    function createOrder(
        address tokenAddr,
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        address feeRecipient,
        uint16 feeBps
    ) external returns (uint256);
    function createOrderFor(
        address client,
        address tokenAddr,
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        address feeRecipient,
        uint16 feeBps
    ) external returns (uint256);
    function raiseDispute(uint256 orderId) external;
    function cancelOrder(uint256 orderId) external;
    function extendDue(uint256 orderId, uint48 newDueSec) external;
    function extendReview(uint256 orderId, uint48 newRevSec) external;
    function timeoutSettle(uint256 orderId) external;
    function timeoutForfeit(uint256 orderId) external;
    function settleWithSigs(
        uint256 orderId,
        uint256 amountToSeller,
        address proposer,
        address acceptor,
        uint256 nonce,
        uint256 deadline,
        bytes calldata proposerSig,
        bytes calldata acceptorSig
    ) external;
    function nextOrderId() external view returns (uint256);
    function nonces(uint256 orderId, address signer) external view returns (uint256);
    function forfeitBalance(address tokenAddr) external view returns (uint256);
    function DOMAIN_SEPARATOR() external view returns (bytes32);
    function SETTLEMENT_TYPEHASH() external view returns (bytes32);
}

/// @dev NESPCore order states and event topics, in declaration order of NESP's Types.sol and INESPEvents.sol.
library NespState {
    uint8 internal constant INITIALIZED = 0;
    uint8 internal constant EXECUTING = 1;
    uint8 internal constant REVIEWING = 2;
    uint8 internal constant DISPUTING = 3;
    uint8 internal constant SETTLED = 4;
    uint8 internal constant FORFEITED = 5;
    uint8 internal constant CANCELLED = 6;

    uint48 internal constant DEFAULT_DUE_SEC = 86_400;
    uint48 internal constant DEFAULT_REV_SEC = 86_400;
    uint48 internal constant DEFAULT_DIS_SEC = 604_800;

    bytes32 internal constant ORDER_CREATED =
        keccak256("OrderCreated(uint256,address,address,address,uint48,uint48,uint48,address,uint16)");
    bytes32 internal constant ORDER_CREATED_FOR = keccak256("OrderCreatedFor(uint256,address)");
    bytes32 internal constant ESCROW_DEPOSITED = keccak256("EscrowDeposited(uint256,address,uint256,uint256,address)");
    bytes32 internal constant ACCEPTED = keccak256("Accepted(uint256,uint256)");
    bytes32 internal constant DISPUTE_RAISED = keccak256("DisputeRaised(uint256,address)");
    bytes32 internal constant FORFEITED_EVENT = keccak256("Forfeited(uint256,address,uint256)");
    bytes32 internal constant BALANCE_CREDITED = keccak256("BalanceCredited(uint256,address,address,uint256,uint8)");

    function isTerminal(uint8 state) internal pure returns (bool) {
        return state == SETTLED || state == FORFEITED || state == CANCELLED;
    }
}
