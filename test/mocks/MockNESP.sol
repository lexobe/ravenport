// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { IERC20 } from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import { SafeERC20 } from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";

/// Reproduces the NESPCore paths Ravenport calls: `_createOrder` validation and default windows,
/// `OrderCreated` and `OrderCreatedFor`, and `_depositEscrow` funding checks.
contract MockNESP {
    using SafeERC20 for IERC20;

    struct Order {
        address client;
        address contractor;
        address tokenAddr;
        uint48 dueSec;
        uint48 revSec;
        uint48 disSec;
        address feeRecipient;
        uint16 feeBps;
        uint256 escrow;
    }

    error ErrZeroAddress();
    error ErrSelfDealing();
    error ErrUnauthorized();
    error ErrZeroAmount();

    event OrderCreated(
        uint256 indexed orderId,
        address indexed client,
        address indexed contractor,
        address tokenAddr,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        address feeRecipient,
        uint16 feeBps
    );
    event OrderCreatedFor(uint256 indexed orderId, address indexed creator);
    event EscrowDeposited(
        uint256 indexed orderId, address indexed from, uint256 amount, uint256 newEscrow, address via
    );

    uint48 public constant DEFAULT_DUE_SEC = 86_400;
    uint48 public constant DEFAULT_REV_SEC = 86_400;
    uint48 public constant DEFAULT_DIS_SEC = 604_800;

    uint256 public nextOrderId = 1;
    uint256 public pullShortfall;
    mapping(uint256 => Order) internal _orders;

    address public hookTarget;
    bytes public hookData;

    function setPullShortfall(uint256 shortfall) external {
        pullShortfall = shortfall;
    }

    /// Calls `target` with `data` on entry to `createAndDepositFor`, after any ETH sent with it has arrived.
    function setHook(address target, bytes calldata data) external {
        hookTarget = target;
        hookData = data;
    }

    function getOrder(uint256 orderId) external view returns (Order memory) {
        return _orders[orderId];
    }

    function createOrderFor(
        address client,
        address tokenAddr,
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        address feeRecipient,
        uint16 feeBps
    ) external returns (uint256 orderId) {
        orderId = _createOrder(client, tokenAddr, contractor, dueSec, revSec, disSec, feeRecipient, feeBps);
        emit OrderCreatedFor(orderId, msg.sender);
    }

    function createAndDepositFor(
        address client,
        address tokenAddr,
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        address feeRecipient,
        uint16 feeBps,
        uint256 amount
    ) external payable returns (uint256 orderId) {
        if (hookTarget != address(0)) {
            (bool ok,) = hookTarget.call(hookData);
            require(ok, "hook failed");
        }
        orderId = _createOrder(client, tokenAddr, contractor, dueSec, revSec, disSec, feeRecipient, feeBps);
        emit OrderCreatedFor(orderId, msg.sender);
        _depositEscrow(orderId, amount);
    }

    function _createOrder(
        address client,
        address tokenAddr,
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        address feeRecipient,
        uint16 feeBps
    ) internal returns (uint256 orderId) {
        if (client == address(0) || contractor == address(0)) revert ErrZeroAddress();
        if (contractor == client) revert ErrSelfDealing();
        if (feeRecipient != address(0) && feeBps > 0) revert ErrUnauthorized();

        if (dueSec == 0) dueSec = DEFAULT_DUE_SEC;
        if (revSec == 0) revSec = DEFAULT_REV_SEC;
        if (disSec == 0) disSec = DEFAULT_DIS_SEC;

        orderId = nextOrderId++;
        _orders[orderId] = Order(client, contractor, tokenAddr, dueSec, revSec, disSec, feeRecipient, feeBps, 0);
        emit OrderCreated(orderId, client, contractor, tokenAddr, dueSec, revSec, disSec, feeRecipient, feeBps);
    }

    function _depositEscrow(uint256 orderId, uint256 amount) internal {
        if (amount == 0) revert ErrZeroAmount();
        Order storage order = _orders[orderId];
        if (order.tokenAddr == address(0)) {
            require(msg.value == amount, "ETH mismatch");
        } else {
            require(msg.value == 0, "No ETH for ERC20");
            amount -= pullShortfall;
            IERC20 token = IERC20(order.tokenAddr);
            uint256 beforeBal = token.balanceOf(address(this));
            token.safeTransferFrom(msg.sender, address(this), amount);
            require(token.balanceOf(address(this)) - beforeBal == amount, "Transfer amount mismatch");
        }
        order.escrow += amount;
        emit EscrowDeposited(orderId, msg.sender, amount, order.escrow, address(0));
    }
}
