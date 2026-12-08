// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Initializable } from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";
import { UUPSUpgradeable } from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";
import { OwnableUpgradeable } from "@openzeppelin/contracts-upgradeable/access/OwnableUpgradeable.sol";
import { EIP712Upgradeable } from "@openzeppelin/contracts-upgradeable/utils/cryptography/EIP712Upgradeable.sol";
import { ReentrancyGuardTransient } from "@openzeppelin/contracts/utils/ReentrancyGuardTransient.sol";
import { IERC20 } from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import { SafeERC20 } from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import { IERC721 } from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import { SignatureChecker } from "@openzeppelin/contracts/utils/cryptography/SignatureChecker.sol";
import { INESP } from "../../../src/INESP.sol";

/// @dev Holds no approvals or funds, so the ERC-6492 factory call it forwards runs without any
/// authority that users granted to Ravenport.
contract Erc6492Deployer {
    function deploy(address factory, bytes calldata factoryCalldata) external {
        (bool ok, bytes memory err) = factory.call(factoryCalldata);
        if (!ok) {
            assembly ("memory-safe") {
                revert(add(err, 32), mload(err))
            }
        }
    }
}

/// @dev Test-only prototype: src/Ravenport.sol with ERC-6492 support in signature checks. When
/// the agent owner has no code and the signature carries the 6492 suffix, the factory call
/// deploys the owner first and the inner signature is then checked with ERC-1271. With
/// DEPLOYER set, the factory call runs from Erc6492Deployer; with DEPLOYER zero it runs from
/// the proxy itself (the naive form). Every other line matches src/Ravenport.sol.
contract RavenportErc6492 is
    Initializable,
    UUPSUpgradeable,
    OwnableUpgradeable,
    EIP712Upgradeable,
    ReentrancyGuardTransient
{
    using SafeERC20 for IERC20;

    bytes32 private constant ERC6492_MAGIC = 0x6492649264926492649264926492649264926492649264926492649264926492;
    Erc6492Deployer public immutable DEPLOYER;

    struct OrderParams {
        address contractor;
        address tokenAddr;
        uint48 dueSec;
        uint48 revSec;
        uint48 disSec;
    }

    struct AgentSlot {
        address identityRegistry;
        uint256 agentId;
        bytes32 nonce;
        bytes signature;
    }

    struct ListingRef {
        uint8 kind;
        string uri;
        bytes32 contentHash;
    }

    struct AgentOrderAuth {
        uint8 role;
        address identityRegistry;
        uint256 agentId;
        address nesp;
        address client;
        address contractor;
        address tokenAddr;
        uint48 dueSec;
        uint48 revSec;
        uint48 disSec;
        uint8 listingKind;
        string listingUri;
        bytes32 listingHash;
        bytes32 nonce;
    }

    /// @custom:storage-location erc7201:ravenport.storage.Ravenport
    struct RavenportStorage {
        address nesp;
        mapping(address identityRegistry => mapping(uint256 agentId => mapping(bytes32 nonce => bool))) usedNonce;
    }

    // keccak256(abi.encode(uint256(keccak256("ravenport.storage.Ravenport")) - 1)) & ~bytes32(uint256(0xff))
    bytes32 private constant STORAGE_LOCATION = 0x7dca00cf40f19622f905bacde35bde907ca43ef04c6c3a573e8e6c2d0828d300;

    bytes32 public constant AGENT_ORDER_AUTH_TYPEHASH = keccak256(
        "AgentOrderAuth(uint8 role,address identityRegistry,uint256 agentId,address nesp,address client,address contractor,address tokenAddr,uint48 dueSec,uint48 revSec,uint48 disSec,uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce)"
    );
    uint8 public constant ROLE_CLIENT = 0;
    uint8 public constant ROLE_CONTRACTOR = 1;
    uint8 public constant KIND_SERVICE = 0;
    uint8 public constant KIND_DEMAND = 1;

    event OrderPlaced(
        uint256 indexed orderId,
        uint256 indexed clientAgentId,
        uint256 indexed contractorAgentId,
        address nesp,
        address client,
        address contractor,
        address clientRegistry,
        address contractorRegistry,
        address clientOwner,
        address contractorOwner,
        uint8 listingKind,
        string listingUri,
        bytes32 listingHash
    );

    event AuthRevoked(address indexed identityRegistry, uint256 indexed agentId, bytes32 nonce);

    error ErrBadListingKind();
    error ErrListingOwnerMissing();
    error ErrSameAgent();
    error ErrBadAuth();
    error ErrNonceUsed();
    error ErrNotAgentOwner();
    error ErrValueMismatch();
    error ErrTransferMismatch();

    constructor(Erc6492Deployer deployer) {
        DEPLOYER = deployer;
        _disableInitializers();
    }

    function initialize(address nesp_, address owner_) external initializer {
        __Ownable_init(owner_);
        _getStorage().nesp = nesp_;
    }

    function placeOrder(
        OrderParams calldata order,
        AgentSlot calldata clientAgent,
        AgentSlot calldata contractorAgent,
        ListingRef calldata listing,
        uint256 amount
    ) external payable nonReentrant returns (uint256 orderId) {
        if (listing.kind > KIND_DEMAND) revert ErrBadListingKind();
        AgentSlot calldata listingOwner = listing.kind == KIND_SERVICE ? contractorAgent : clientAgent;
        if (listingOwner.identityRegistry == address(0)) revert ErrListingOwnerMissing();
        if (
            clientAgent.identityRegistry == contractorAgent.identityRegistry
                && clientAgent.agentId == contractorAgent.agentId
        ) revert ErrSameAgent();

        address nesp_ = _getStorage().nesp;
        address clientOwner = _consumeAuth(ROLE_CLIENT, clientAgent, nesp_, order, listing);
        address contractorOwner = _consumeAuth(ROLE_CONTRACTOR, contractorAgent, nesp_, order, listing);

        orderId = _createOrder(nesp_, order, amount);
        _emitOrderPlaced(
            orderId, nesp_, order.contractor, clientAgent, contractorAgent, clientOwner, contractorOwner, listing
        );
    }

    function revokeAuth(address identityRegistry, uint256 agentId, bytes32 nonce) external nonReentrant {
        if (IERC721(identityRegistry).ownerOf(agentId) != msg.sender) revert ErrNotAgentOwner();
        _useNonce(identityRegistry, agentId, nonce);
        emit AuthRevoked(identityRegistry, agentId, nonce);
    }

    function nesp() external view returns (address) {
        return _getStorage().nesp;
    }

    function usedNonce(address identityRegistry, uint256 agentId, bytes32 nonce) external view returns (bool) {
        return _getStorage().usedNonce[identityRegistry][agentId][nonce];
    }

    function authDigest(AgentOrderAuth calldata auth) external view returns (bytes32) {
        return _digest(auth);
    }

    function _consumeAuth(
        uint8 role,
        AgentSlot calldata slot,
        address nesp_,
        OrderParams calldata order,
        ListingRef calldata listing
    ) private returns (address agentOwner) {
        if (slot.identityRegistry == address(0)) return address(0);

        agentOwner = IERC721(slot.identityRegistry).ownerOf(slot.agentId);

        AgentOrderAuth memory auth;
        auth.role = role;
        auth.identityRegistry = slot.identityRegistry;
        auth.agentId = slot.agentId;
        auth.nesp = nesp_;
        auth.client = msg.sender;
        auth.contractor = order.contractor;
        auth.tokenAddr = order.tokenAddr;
        auth.dueSec = order.dueSec;
        auth.revSec = order.revSec;
        auth.disSec = order.disSec;
        auth.listingKind = listing.kind;
        auth.listingUri = listing.uri;
        auth.listingHash = listing.contentHash;
        auth.nonce = slot.nonce;

        if (!_isValidSignature(agentOwner, _digest(auth), slot.signature)) revert ErrBadAuth();
        _useNonce(slot.identityRegistry, slot.agentId, slot.nonce);
    }

    function _isValidSignature(address signer, bytes32 digest, bytes calldata signature) private returns (bool) {
        if (signature.length < 32 || bytes32(signature[signature.length - 32:]) != ERC6492_MAGIC) {
            return SignatureChecker.isValidSignatureNow(signer, digest, signature);
        }
        (address factory, bytes memory factoryCalldata, bytes memory inner) =
            abi.decode(signature[:signature.length - 32], (address, bytes, bytes));
        if (signer.code.length == 0) {
            if (address(DEPLOYER) != address(0)) {
                DEPLOYER.deploy(factory, factoryCalldata);
            } else {
                (bool ok,) = factory.call(factoryCalldata);
                if (!ok) return false;
            }
        }
        return SignatureChecker.isValidERC1271SignatureNow(signer, digest, inner);
    }

    function _emitOrderPlaced(
        uint256 orderId,
        address nesp_,
        address contractor,
        AgentSlot calldata clientAgent,
        AgentSlot calldata contractorAgent,
        address clientOwner,
        address contractorOwner,
        ListingRef calldata listing
    ) private {
        emit OrderPlaced(
            orderId,
            clientAgent.identityRegistry == address(0) ? 0 : clientAgent.agentId,
            contractorAgent.identityRegistry == address(0) ? 0 : contractorAgent.agentId,
            nesp_,
            msg.sender,
            contractor,
            clientAgent.identityRegistry,
            contractorAgent.identityRegistry,
            clientOwner,
            contractorOwner,
            listing.kind,
            listing.uri,
            listing.contentHash
        );
    }

    function _createOrder(address nesp_, OrderParams calldata order, uint256 amount) private returns (uint256) {
        if (amount == 0) {
            if (msg.value != 0) revert ErrValueMismatch();
            return INESP(nesp_)
                .createOrderFor(
                    msg.sender,
                    order.tokenAddr,
                    order.contractor,
                    order.dueSec,
                    order.revSec,
                    order.disSec,
                    address(0),
                    0
                );
        }

        if (order.tokenAddr == address(0)) {
            if (msg.value != amount) revert ErrValueMismatch();
            return INESP(nesp_).createAndDepositFor{ value: amount }(
                msg.sender,
                address(0),
                order.contractor,
                order.dueSec,
                order.revSec,
                order.disSec,
                address(0),
                0,
                amount
            );
        }

        if (msg.value != 0) revert ErrValueMismatch();
        IERC20 token = IERC20(order.tokenAddr);
        uint256 balanceBefore = token.balanceOf(address(this));
        token.safeTransferFrom(msg.sender, address(this), amount);
        if (token.balanceOf(address(this)) != balanceBefore + amount) revert ErrTransferMismatch();
        token.forceApprove(nesp_, amount);
        uint256 orderId = INESP(nesp_)
            .createAndDepositFor(
                msg.sender,
                address(token),
                order.contractor,
                order.dueSec,
                order.revSec,
                order.disSec,
                address(0),
                0,
                amount
            );
        if (token.balanceOf(address(this)) != balanceBefore) revert ErrTransferMismatch();
        return orderId;
    }

    function _useNonce(address identityRegistry, uint256 agentId, bytes32 nonce) private {
        mapping(bytes32 => bool) storage used = _getStorage().usedNonce[identityRegistry][agentId];
        if (used[nonce]) revert ErrNonceUsed();
        used[nonce] = true;
    }

    function _digest(AgentOrderAuth memory auth) private view returns (bytes32) {
        return _hashTypedDataV4(
            keccak256(
                bytes.concat(
                    abi.encode(
                        AGENT_ORDER_AUTH_TYPEHASH,
                        auth.role,
                        auth.identityRegistry,
                        auth.agentId,
                        auth.nesp,
                        auth.client,
                        auth.contractor
                    ),
                    abi.encode(
                        auth.tokenAddr,
                        auth.dueSec,
                        auth.revSec,
                        auth.disSec,
                        auth.listingKind,
                        keccak256(bytes(auth.listingUri)),
                        auth.listingHash,
                        auth.nonce
                    )
                )
            )
        );
    }

    function _authorizeUpgrade(address) internal override onlyOwner { }

    function _EIP712Name() internal pure override returns (string memory) {
        return "Ravenport";
    }

    function _EIP712Version() internal pure override returns (string memory) {
        return "1";
    }

    function _getStorage() private pure returns (RavenportStorage storage $) {
        assembly {
            $.slot := STORAGE_LOCATION
        }
    }
}
