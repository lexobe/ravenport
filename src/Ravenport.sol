// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Initializable } from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";
import { UUPSUpgradeable } from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";
import { OwnableUpgradeable } from "@openzeppelin/contracts-upgradeable/access/OwnableUpgradeable.sol";
import { EIP712Upgradeable } from "@openzeppelin/contracts-upgradeable/utils/cryptography/EIP712Upgradeable.sol";
import { IERC721 } from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import { SignatureChecker } from "@openzeppelin/contracts/utils/cryptography/SignatureChecker.sol";
import { INESP } from "./INESP.sol";

contract Ravenport is Initializable, UUPSUpgradeable, OwnableUpgradeable, EIP712Upgradeable {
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

    struct AgentBinding {
        uint8 role;
        address identityRegistry;
        uint256 agentId;
        address nesp;
        uint256 orderId;
        address wallet;
        uint8 listingKind;
        string listingUri;
        bytes32 listingHash;
        bytes32 nonce;
    }

    struct Registration {
        bytes32 listingDigest;
        address clientRegistry;
        bool contractorBound;
        uint256 clientAgentId;
    }

    /// @custom:storage-location erc7201:ravenport.storage.Ravenport
    struct RavenportStorage {
        address nesp;
        mapping(address identityRegistry => mapping(uint256 agentId => mapping(bytes32 nonce => bool))) usedNonce;
        mapping(address nesp => mapping(uint256 orderId => Registration)) registrations;
    }

    // keccak256(abi.encode(uint256(keccak256("ravenport.storage.Ravenport")) - 1)) & ~bytes32(uint256(0xff))
    bytes32 private constant STORAGE_LOCATION = 0x7dca00cf40f19622f905bacde35bde907ca43ef04c6c3a573e8e6c2d0828d300;

    bytes32 public constant AGENT_BINDING_TYPEHASH = keccak256(
        "AgentBinding(uint8 role,address identityRegistry,uint256 agentId,address nesp,uint256 orderId,address wallet,uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce)"
    );
    uint8 public constant ROLE_CLIENT = 0;
    uint8 public constant ROLE_CONTRACTOR = 1;
    uint8 public constant KIND_SERVICE = 0;
    uint8 public constant KIND_DEMAND = 1;
    uint8 private constant NESP_INITIALIZED = 0;

    event OrderRegistered(
        uint256 indexed orderId,
        address indexed nesp,
        address indexed client,
        uint8 listingKind,
        string listingUri,
        bytes32 listingHash
    );

    event AgentBound(
        uint256 indexed orderId,
        address indexed identityRegistry,
        uint256 indexed agentId,
        address nesp,
        uint8 role,
        address agentOwner,
        address wallet
    );

    event AuthRevoked(address indexed identityRegistry, uint256 indexed agentId, bytes32 nonce);

    error ErrBadListingKind();
    error ErrUnsupportedNesp();
    error ErrNotClient();
    error ErrNotContractor();
    error ErrNotInitialized();
    error ErrFeeNotZero();
    error ErrAlreadyRegistered();
    error ErrNotRegistered();
    error ErrListingMismatch();
    error ErrAlreadyBound();
    error ErrListingOwnerMissing();
    error ErrNoAgent();
    error ErrSameAgent();
    error ErrBadAuth();
    error ErrNonceUsed();
    error ErrNotAgentOwner();

    constructor() {
        _disableInitializers();
    }

    function initialize(address nesp_, address owner_) external initializer {
        __Ownable_init(owner_);
        _getStorage().nesp = nesp_;
    }

    function registerOrder(address nesp_, uint256 orderId, AgentSlot calldata clientAgent, ListingRef calldata listing)
        external
    {
        if (listing.kind > KIND_DEMAND) revert ErrBadListingKind();
        INESP.Order memory order = _readOrder(nesp_, orderId);
        if (order.client != msg.sender) revert ErrNotClient();
        if (order.state != NESP_INITIALIZED) revert ErrNotInitialized();
        if (order.feeRecipient != address(0) || order.feeBps != 0) revert ErrFeeNotZero();

        Registration storage reg = _getStorage().registrations[nesp_][orderId];
        if (reg.listingDigest != bytes32(0)) revert ErrAlreadyRegistered();
        bool hasAgent = clientAgent.identityRegistry != address(0);
        if (listing.kind == KIND_DEMAND && !hasAgent) revert ErrListingOwnerMissing();

        reg.listingDigest = _listingDigest(listing);
        emit OrderRegistered(orderId, nesp_, msg.sender, listing.kind, listing.uri, listing.contentHash);
        if (!hasAgent) return;

        reg.clientRegistry = clientAgent.identityRegistry;
        reg.clientAgentId = clientAgent.agentId;
        _bind(ROLE_CLIENT, nesp_, orderId, clientAgent, listing);
    }

    function bindContractor(
        address nesp_,
        uint256 orderId,
        AgentSlot calldata contractorAgent,
        ListingRef calldata listing
    ) external {
        if (contractorAgent.identityRegistry == address(0)) revert ErrNoAgent();
        INESP.Order memory order = _readOrder(nesp_, orderId);
        if (order.contractor != msg.sender) revert ErrNotContractor();
        if (order.state != NESP_INITIALIZED) revert ErrNotInitialized();

        Registration storage reg = _getStorage().registrations[nesp_][orderId];
        if (reg.listingDigest == bytes32(0)) revert ErrNotRegistered();
        if (reg.listingDigest != _listingDigest(listing)) revert ErrListingMismatch();
        if (reg.contractorBound) revert ErrAlreadyBound();
        if (reg.clientRegistry == contractorAgent.identityRegistry && reg.clientAgentId == contractorAgent.agentId) {
            revert ErrSameAgent();
        }

        reg.contractorBound = true;
        _bind(ROLE_CONTRACTOR, nesp_, orderId, contractorAgent, listing);
    }

    function revokeAuth(address identityRegistry, uint256 agentId, bytes32 nonce) external {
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

    function registration(address nesp_, uint256 orderId) external view returns (Registration memory) {
        return _getStorage().registrations[nesp_][orderId];
    }

    function listingDigest(ListingRef calldata listing) external pure returns (bytes32) {
        return _listingDigest(listing);
    }

    function bindingDigest(AgentBinding calldata binding) external view returns (bytes32) {
        return _digest(binding);
    }

    function _readOrder(address nesp_, uint256 orderId) private view returns (INESP.Order memory) {
        if (nesp_ != _getStorage().nesp) revert ErrUnsupportedNesp();
        return INESP(nesp_).getOrder(orderId);
    }

    function _bind(uint8 role, address nesp_, uint256 orderId, AgentSlot calldata slot, ListingRef calldata listing)
        private
    {
        address agentOwner = IERC721(slot.identityRegistry).ownerOf(slot.agentId);
        if (agentOwner != msg.sender) {
            AgentBinding memory binding = AgentBinding({
                role: role,
                identityRegistry: slot.identityRegistry,
                agentId: slot.agentId,
                nesp: nesp_,
                orderId: orderId,
                wallet: msg.sender,
                listingKind: listing.kind,
                listingUri: listing.uri,
                listingHash: listing.contentHash,
                nonce: slot.nonce
            });
            if (!SignatureChecker.isValidSignatureNow(agentOwner, _digest(binding), slot.signature)) {
                revert ErrBadAuth();
            }
            _useNonce(slot.identityRegistry, slot.agentId, slot.nonce);
        }
        emit AgentBound(orderId, slot.identityRegistry, slot.agentId, nesp_, role, agentOwner, msg.sender);
    }

    function _useNonce(address identityRegistry, uint256 agentId, bytes32 nonce) private {
        mapping(bytes32 => bool) storage used = _getStorage().usedNonce[identityRegistry][agentId];
        if (used[nonce]) revert ErrNonceUsed();
        used[nonce] = true;
    }

    function _listingDigest(ListingRef calldata listing) private pure returns (bytes32) {
        return keccak256(abi.encode(listing.kind, keccak256(bytes(listing.uri)), listing.contentHash));
    }

    function _digest(AgentBinding memory b) private view returns (bytes32) {
        return _hashTypedDataV4(
            keccak256(
                bytes.concat(
                    abi.encode(
                        AGENT_BINDING_TYPEHASH, b.role, b.identityRegistry, b.agentId, b.nesp, b.orderId, b.wallet
                    ),
                    abi.encode(b.listingKind, keccak256(bytes(b.listingUri)), b.listingHash, b.nonce)
                )
            )
        );
    }

    function _authorizeUpgrade(address) internal override onlyOwner { }

    function _EIP712Name() internal pure override returns (string memory) {
        return "Ravenport";
    }

    function _EIP712Version() internal pure override returns (string memory) {
        return "2";
    }

    function _getStorage() private pure returns (RavenportStorage storage $) {
        assembly {
            $.slot := STORAGE_LOCATION
        }
    }
}
