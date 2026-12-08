// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Test, Vm, StdStorage, stdStorage } from "forge-std/Test.sol";
import { ERC1967Proxy } from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import { IERC1967 } from "@openzeppelin/contracts/interfaces/IERC1967.sol";
import { IERC1271 } from "@openzeppelin/contracts/interfaces/IERC1271.sol";
import { IERC5267 } from "@openzeppelin/contracts/interfaces/IERC5267.sol";
import { IERC721 } from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import { ECDSA } from "@openzeppelin/contracts/utils/cryptography/ECDSA.sol";
import { OwnableUpgradeable } from "@openzeppelin/contracts-upgradeable/access/OwnableUpgradeable.sol";
import { Ravenport } from "../../src/Ravenport.sol";
import { MockNESP } from "../mocks/MockNESP.sol";
import { MockIdentityRegistry } from "../mocks/MockIdentityRegistry.sol";
import { MockERC20 } from "../mocks/MockERC20.sol";
import { MockERC1271Approver } from "../mocks/MockERC1271Approver.sol";

/// Replays experiments/blind/vectors.json (written from the spec alone) against src/Ravenport.sol and writes
/// experiments/blind/compare.json. Each check holds three columns: the real contract, the blind vector, and an
/// independent reference built here from the spec text. "n/a" marks a column that does not exist for that field.
contract BlindVectorsTest is Test {
    using stdStorage for StdStorage;

    string internal constant VECTORS = "experiments/blind/vectors.json";
    string internal constant OUTPUT = "experiments/blind/compare.json";
    string internal constant AMBIGUITIES = "experiments/blind/ambiguities.json";
    string internal constant NA = "n/a";

    // Type strings copied from SPEC §2.2, SPEC §3 and negotiation §4.
    string internal constant AUTH_TYPE =
        "AgentOrderAuth(uint8 role,address identityRegistry,uint256 agentId,address nesp,address client,address contractor,address tokenAddr,uint48 dueSec,uint48 revSec,uint48 disSec,uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce)";
    string internal constant LISTING_TYPE =
        "RavenportListing(uint8 kind,string agentRegistry,uint256 agentId,string uri,bytes32 contentHash)";
    string internal constant DEAL_TYPE =
        "RavenportDeal(bytes32 offerId,uint8 listingKind,string listingUri,bytes32 listingHash,uint256 chainId,address nesp,address tokenAddr,uint256 price,uint48 dueSec,uint48 revSec,uint48 disSec,address client,address contractor,string clientAgentRegistry,uint256 clientAgentId,string contractorAgentRegistry,uint256 contractorAgentId,bytes32 taskHash,uint64 expiresAt)";
    bytes32 internal constant DOMAIN_TYPEHASH =
        keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)");
    bytes32 internal constant OFFCHAIN_DOMAIN_TYPEHASH = keccak256("EIP712Domain(string name,string version)");

    struct Listing {
        uint8 kind;
        string agentRegistry;
        uint256 agentId;
        string uri;
        bytes32 contentHash;
    }

    struct Deal {
        bytes32 offerId;
        uint8 listingKind;
        string listingUri;
        bytes32 listingHash;
        uint256 chainId;
        address nesp;
        address tokenAddr;
        uint256 price;
        uint48 dueSec;
        uint48 revSec;
        uint48 disSec;
        address client;
        address contractor;
        string clientAgentRegistry;
        uint256 clientAgentId;
        string contractorAgentRegistry;
        uint256 contractorAgentId;
        bytes32 taskHash;
        uint64 expiresAt;
    }

    struct OrderPlacedData {
        address nesp;
        address client;
        address contractor;
        address clientRegistry;
        address contractorRegistry;
        address clientOwner;
        address contractorOwner;
        uint8 listingKind;
        string listingUri;
        bytes32 listingHash;
    }

    struct Slot {
        address registry;
        uint256 agentId;
        bytes32 nonce;
        bool usedBefore;
    }

    struct AuthObs {
        string domainName;
        string domainVersion;
        bytes32 domainSeparator;
        bytes32 digest;
        string digestOfBlindCalldata;
    }

    struct OrderObs {
        string outcome;
        string nespClient;
        string consumed;
        uint256 placedLogs;
        Vm.Log placed;
        string returnedOrderId;
        MockNESP.Order nespOrder;
    }

    enum Status {
        NotReplayed,
        Matched,
        Diverged
    }

    string internal _kind;
    string internal _id;
    string[] internal _fields;
    string[] internal _divergentFields;
    string[] internal _vectorRecords;
    string[] internal _divergenceRecords;
    string[] internal _kinds;
    mapping(string kind => uint256[4] counts) internal _counts; // vectors, vectorsMatched, checks, checksMatched
    mapping(string id => Status) internal _status;
    string[][3] internal _byStatus;

    /// A divergence fails this test. Classify it (contract bug, blind bug, spec ambiguity) from compare.json, then fix
    /// the side that is wrong or settle the spec text.
    function test_replayBlindVectors() public {
        vm.pauseGasMetering();
        string memory j = vm.readFile(VECTORS);
        _constants(j);
        _agentOrderAuths(j);
        _listings(j);
        _deals(j);
        _placeOrders(j);
        _calls(j);
        _write(j);
        assertEq(
            _divergenceRecords.length, 0, "blind vectors diverge from the contract; see experiments/blind/compare.json"
        );
    }

    // ---------------------------------------------------------------- constants

    function _constants(string memory j) internal {
        Ravenport impl = new Ravenport();
        _begin("constants", "typehashes-and-domain");
        _check(
            "AGENT_ORDER_AUTH_TYPEHASH",
            _s(impl.AGENT_ORDER_AUTH_TYPEHASH()),
            _s(_b32(j, ".constants.AGENT_ORDER_AUTH_TYPEHASH")),
            _s(vm.eip712HashType(AUTH_TYPE))
        );
        _check("agentOrderAuthEncodeType", NA, _str(j, ".constants.agentOrderAuthEncodeType"), AUTH_TYPE);
        _check("ravenportListingEncodeType", NA, _str(j, ".constants.ravenportListingEncodeType"), LISTING_TYPE);
        _check(
            "ravenportListingTypeHash",
            NA,
            _s(_b32(j, ".constants.ravenportListingTypeHash")),
            _s(vm.eip712HashType(LISTING_TYPE))
        );
        _check("ravenportDealEncodeType", NA, _str(j, ".constants.ravenportDealEncodeType"), DEAL_TYPE);
        _check(
            "ravenportDealTypeHash",
            NA,
            _s(_b32(j, ".constants.ravenportDealTypeHash")),
            _s(vm.eip712HashType(DEAL_TYPE))
        );
        _check("listingDomainSeparator", NA, _s(_b32(j, ".constants.listingDomainSeparator")), _s(_offchainDomain()));
        _check(
            "ROLE_CLIENT/ROLE_CONTRACTOR/KIND_SERVICE/KIND_DEMAND",
            string.concat(
                vm.toString(impl.ROLE_CLIENT()),
                vm.toString(impl.ROLE_CONTRACTOR()),
                vm.toString(impl.KIND_SERVICE()),
                vm.toString(impl.KIND_DEMAND())
            ),
            NA,
            "0101"
        );
        _end();

        (string[] memory names, bytes4[] memory sels) = _selectors();
        _begin("constants", "selectors");
        for (uint256 i; i < names.length; i++) {
            string memory path = string.concat(".constants.selectors.", names[i], ".selector");
            _check(names[i], _sel(sels[i]), _sel(bytes4(vm.parseJsonBytes(j, path))), NA);
        }
        _check(
            "erc1271MagicValue", _sel(IERC1271.isValidSignature.selector), _str(j, ".constants.erc1271MagicValue"), NA
        );
        _end();

        (names, sels) = _errors();
        _begin("constants", "errors");
        for (uint256 i; i < names.length; i++) {
            string memory path = string.concat(".constants.errors.", names[i], ".selector");
            _check(names[i], _sel(sels[i]), _sel(bytes4(vm.parseJsonBytes(j, path))), NA);
        }
        _end();

        _begin("constants", "events");
        _check(
            "OrderPlaced", _s(Ravenport.OrderPlaced.selector), _s(_b32(j, ".constants.events.OrderPlaced.topic0")), NA
        );
        _check(
            "AuthRevoked", _s(Ravenport.AuthRevoked.selector), _s(_b32(j, ".constants.events.AuthRevoked.topic0")), NA
        );
        _check("Upgraded", _s(IERC1967.Upgraded.selector), _s(_b32(j, ".constants.events.Upgraded.topic0")), NA);
        _check(
            "OwnershipTransferred",
            _s(OwnableUpgradeable.OwnershipTransferred.selector),
            _s(_b32(j, ".constants.events.OwnershipTransferred.topic0")),
            NA
        );
        _end();

        _begin("constants", "erc7201");
        string memory namespace = "ravenport.storage.Ravenport";
        bytes32 slot = keccak256(abi.encode(uint256(keccak256(bytes(namespace))) - 1)) & ~bytes32(uint256(0xff));
        uint256 snap = vm.snapshotState();
        address nesp = makeAddr("nesp");
        address proxy = _deployRavenport(makeAddr("proxy"), nesp);
        string memory held = vm.load(proxy, slot) == bytes32(uint256(uint160(nesp))) ? _s(slot) : "nesp is not there";
        vm.revertToStateAndDelete(snap);
        _check("namespace", NA, _str(j, ".constants.erc7201.namespace"), namespace);
        _check("slot (holds nesp in the proxy)", held, _s(_b32(j, ".constants.erc7201.slot")), _s(slot));
        _end();
    }

    function _selectors() internal pure returns (string[] memory names, bytes4[] memory sels) {
        names = new string[](8);
        sels = new bytes4[](8);
        (names[0], sels[0]) = ("placeOrder", Ravenport.placeOrder.selector);
        (names[1], sels[1]) = ("revokeAuth", Ravenport.revokeAuth.selector);
        (names[2], sels[2]) = ("nesp", Ravenport.nesp.selector);
        (names[3], sels[3]) = ("owner", OwnableUpgradeable.owner.selector);
        (names[4], sels[4]) = ("usedNonce", Ravenport.usedNonce.selector);
        (names[5], sels[5]) = ("authDigest", Ravenport.authDigest.selector);
        (names[6], sels[6]) = ("eip712Domain", IERC5267.eip712Domain.selector);
        (names[7], sels[7]) = ("isValidSignature", IERC1271.isValidSignature.selector);
    }

    function _errors() internal pure returns (string[] memory names, bytes4[] memory sels) {
        names = new string[](8);
        sels = new bytes4[](8);
        (names[0], sels[0]) = ("ErrBadListingKind", Ravenport.ErrBadListingKind.selector);
        (names[1], sels[1]) = ("ErrListingOwnerMissing", Ravenport.ErrListingOwnerMissing.selector);
        (names[2], sels[2]) = ("ErrSameAgent", Ravenport.ErrSameAgent.selector);
        (names[3], sels[3]) = ("ErrBadAuth", Ravenport.ErrBadAuth.selector);
        (names[4], sels[4]) = ("ErrNonceUsed", Ravenport.ErrNonceUsed.selector);
        (names[5], sels[5]) = ("ErrNotAgentOwner", Ravenport.ErrNotAgentOwner.selector);
        (names[6], sels[6]) = ("ErrValueMismatch", Ravenport.ErrValueMismatch.selector);
        (names[7], sels[7]) = ("ErrTransferMismatch", Ravenport.ErrTransferMismatch.selector);
    }

    // ---------------------------------------------------------------- AgentOrderAuth

    function _agentOrderAuths(string memory j) internal {
        for (uint256 i; vm.keyExistsJson(j, _at(".agentOrderAuth", i)); i++) {
            string memory b = _at(".agentOrderAuth", i);
            _begin("agentOrderAuth", _str(j, _p(b, "name")));
            Ravenport.AgentOrderAuth memory auth = _parseAuth(j, _p(b, "message"));
            uint256 chainId = _uint(j, _p(b, "domain.chainId"));
            address verifying = _addr(j, _p(b, "domain.verifyingContract"));
            AuthObs memory obs = _observeAuth(chainId, verifying, auth, _bytes(j, _p(b, "authDigestCalldata")));

            bytes32 refDomain =
                keccak256(abi.encode(DOMAIN_TYPEHASH, keccak256("Ravenport"), keccak256("1"), chainId, verifying));
            bytes32 refStruct = vm.eip712HashStruct(AUTH_TYPE, abi.encode(auth));
            bytes32 refDigest = keccak256(abi.encodePacked("\x19\x01", refDomain, refStruct));

            _check("domain.name", obs.domainName, _str(j, _p(b, "domain.name")), "Ravenport");
            _check("domain.version", obs.domainVersion, _str(j, _p(b, "domain.version")), "1");
            _check("domainSeparator", _s(obs.domainSeparator), _s(_b32(j, _p(b, "domainSeparator"))), _s(refDomain));
            _check("structHash", NA, _s(_b32(j, _p(b, "structHash"))), _s(refStruct));
            _check("digest (authDigest)", _s(obs.digest), _s(_b32(j, _p(b, "digest"))), _s(refDigest));
            _check("authDigestCalldata (replayed)", obs.digestOfBlindCalldata, _s(_b32(j, _p(b, "digest"))), NA);
            _checkAuthSignature(j, b, obs.digest);
            _end();
        }
    }

    function _observeAuth(uint256 chainId, address verifying, Ravenport.AgentOrderAuth memory auth, bytes memory raw)
        internal
        returns (AuthObs memory obs)
    {
        uint256 snap = vm.snapshotState();
        vm.chainId(chainId);
        _deployRavenport(verifying, makeAddr("nesp"));
        obs.digest = Ravenport(verifying).authDigest(auth);
        (bool ok, bytes memory ret) = verifying.staticcall(raw);
        obs.digestOfBlindCalldata = ok && ret.length == 32 ? _s(abi.decode(ret, (bytes32))) : "call failed";
        uint256 cid;
        address v;
        (, obs.domainName, obs.domainVersion, cid, v,,) = IERC5267(verifying).eip712Domain();
        obs.domainSeparator = keccak256(
            abi.encode(DOMAIN_TYPEHASH, keccak256(bytes(obs.domainName)), keccak256(bytes(obs.domainVersion)), cid, v)
        );
        vm.revertToStateAndDelete(snap);
    }

    function _checkAuthSignature(string memory j, string memory b, bytes32 digest) internal {
        bytes memory signature = _bytes(j, _p(b, "signature"));
        if (vm.keyExistsJson(j, _p(b, "erc1271.calldata"))) {
            _check(
                "erc1271.calldata (what the contract asks the owner)",
                _s(abi.encodeCall(IERC1271.isValidSignature, (digest, signature))),
                _s(_bytes(j, _p(b, "erc1271.calldata"))),
                NA
            );
            _check(
                "erc1271.expectedReturn",
                _s(abi.encode(IERC1271.isValidSignature.selector)),
                _s(_bytes(j, _p(b, "erc1271.expectedReturn"))),
                NA
            );
        } else {
            _check(
                "signer (ECDSA over the contract digest)",
                _s(_recover(digest, signature)),
                _s(_addr(j, _p(b, "signer"))),
                NA
            );
        }
    }

    function _parseAuth(string memory j, string memory m) internal pure returns (Ravenport.AgentOrderAuth memory a) {
        a.role = uint8(_uint(j, _p(m, "role")));
        a.identityRegistry = _addr(j, _p(m, "identityRegistry"));
        a.agentId = _uint(j, _p(m, "agentId"));
        a.nesp = _addr(j, _p(m, "nesp"));
        a.client = _addr(j, _p(m, "client"));
        a.contractor = _addr(j, _p(m, "contractor"));
        a.tokenAddr = _addr(j, _p(m, "tokenAddr"));
        a.dueSec = uint48(_uint(j, _p(m, "dueSec")));
        a.revSec = uint48(_uint(j, _p(m, "revSec")));
        a.disSec = uint48(_uint(j, _p(m, "disSec")));
        a.listingKind = uint8(_uint(j, _p(m, "listingKind")));
        a.listingUri = _str(j, _p(m, "listingUri"));
        a.listingHash = _b32(j, _p(m, "listingHash"));
        a.nonce = _b32(j, _p(m, "nonce"));
    }

    // ---------------------------------------------------------------- RavenportListing

    function _listings(string memory j) internal {
        for (uint256 i; vm.keyExistsJson(j, _at(".ravenportListing", i)); i++) {
            string memory b = _at(".ravenportListing", i);
            _begin("ravenportListing", _str(j, _p(b, "name")));
            string memory m = _p(b, "message");
            Listing memory l = Listing({
                kind: uint8(_uint(j, _p(m, "kind"))),
                agentRegistry: _str(j, _p(m, "agentRegistry")),
                agentId: _uint(j, _p(m, "agentId")),
                uri: _str(j, _p(m, "uri")),
                contentHash: _b32(j, _p(m, "contentHash"))
            });
            bytes32 refStruct = vm.eip712HashStruct(LISTING_TYPE, abi.encode(l));
            bytes32 refDigest = keccak256(abi.encodePacked("\x19\x01", _offchainDomain(), refStruct));
            _check("domain keys", NA, _join(vm.parseJsonKeys(j, _p(b, "domain"))), "name,version");
            _check("domain.name", NA, _str(j, _p(b, "domain.name")), "Ravenport");
            _check("domain.version", NA, _str(j, _p(b, "domain.version")), "1");
            _check("structHash", NA, _s(_b32(j, _p(b, "structHash"))), _s(refStruct));
            _check("digest", NA, _s(_b32(j, _p(b, "digest"))), _s(refDigest));
            _check(
                "signer (ECDSA over the reference digest)",
                NA,
                _s(_addr(j, _p(b, "signer"))),
                _s(_recover(refDigest, _bytes(j, _p(b, "signature"))))
            );
            _end();
        }
    }

    // ---------------------------------------------------------------- RavenportDeal

    function _deals(string memory j) internal {
        for (uint256 i; vm.keyExistsJson(j, _at(".ravenportDeal", i)); i++) {
            string memory b = _at(".ravenportDeal", i);
            _begin("ravenportDeal", _str(j, _p(b, "name")));
            Deal memory blind = _parseDeal(j, _p(b, "deal"));
            _checkDealFields(blind, _dealFromOffer(j, _p(b, "offer")));
            bytes32 refStruct = vm.eip712HashStruct(DEAL_TYPE, abi.encode(blind));
            bytes32 refDigest = keccak256(abi.encodePacked("\x19\x01", _offchainDomain(), refStruct));
            _check("structHash", NA, _s(_b32(j, _p(b, "structHash"))), _s(refStruct));
            _check("digest", NA, _s(_b32(j, _p(b, "digest"))), _s(refDigest));
            string[] memory signers = vm.parseJsonKeys(j, _p(b, "signatures"));
            for (uint256 k; k < signers.length; k++) {
                _check(
                    string.concat("signatures.", signers[k], " (ECDSA over the reference digest)"),
                    NA,
                    _s(_addr(j, string.concat(".meta.testAddresses.", signers[k]))),
                    _s(_recover(refDigest, _bytes(j, string.concat(b, ".signatures.", signers[k]))))
                );
            }
            _end();
        }
    }

    function _parseDeal(string memory j, string memory d) internal pure returns (Deal memory x) {
        x.offerId = _b32(j, _p(d, "offerId"));
        x.listingKind = uint8(_uint(j, _p(d, "listingKind")));
        x.listingUri = _str(j, _p(d, "listingUri"));
        x.listingHash = _b32(j, _p(d, "listingHash"));
        x.chainId = _uint(j, _p(d, "chainId"));
        x.nesp = _addr(j, _p(d, "nesp"));
        x.tokenAddr = _addr(j, _p(d, "tokenAddr"));
        x.price = _uint(j, _p(d, "price"));
        x.dueSec = uint48(_uint(j, _p(d, "dueSec")));
        x.revSec = uint48(_uint(j, _p(d, "revSec")));
        x.disSec = uint48(_uint(j, _p(d, "disSec")));
        x.client = _addr(j, _p(d, "client"));
        x.contractor = _addr(j, _p(d, "contractor"));
        x.clientAgentRegistry = _str(j, _p(d, "clientAgentRegistry"));
        x.clientAgentId = _uint(j, _p(d, "clientAgentId"));
        x.contractorAgentRegistry = _str(j, _p(d, "contractorAgentRegistry"));
        x.contractorAgentId = _uint(j, _p(d, "contractorAgentId"));
        x.taskHash = _b32(j, _p(d, "taskHash"));
        x.expiresAt = uint64(_uint(j, _p(d, "expiresAt")));
    }

    /// Negotiation §4: fields come from the offer; terms.nesp splits into chainId and nesp; a side without an agent
    /// gets "" and 0; an offer without taskHash gets zero.
    function _dealFromOffer(string memory j, string memory o) internal view returns (Deal memory x) {
        string[] memory nesp = vm.split(_str(j, _p(o, "terms.nesp")), ":");
        x.offerId = _b32(j, _p(o, "id"));
        x.listingKind = uint8(_uint(j, _p(o, "listing.kind")));
        x.listingUri = _str(j, _p(o, "listing.uri"));
        x.listingHash = _b32(j, _p(o, "listing.contentHash"));
        x.chainId = vm.parseUint(nesp[1]);
        x.nesp = vm.parseAddress(nesp[2]);
        x.tokenAddr = _addr(j, _p(o, "terms.token"));
        x.price = _uint(j, _p(o, "terms.price"));
        x.dueSec = uint48(_uint(j, _p(o, "terms.dueSec")));
        x.revSec = uint48(_uint(j, _p(o, "terms.revSec")));
        x.disSec = uint48(_uint(j, _p(o, "terms.disSec")));
        x.client = _addr(j, _p(o, "terms.client"));
        x.contractor = _addr(j, _p(o, "terms.contractor"));
        (x.clientAgentRegistry, x.clientAgentId) = _agentOf(j, _p(o, "terms.clientAgent"));
        (x.contractorAgentRegistry, x.contractorAgentId) = _agentOf(j, _p(o, "terms.contractorAgent"));
        if (vm.keyExistsJson(j, _p(o, "taskHash"))) x.taskHash = _b32(j, _p(o, "taskHash"));
        x.expiresAt = uint64(_uint(j, _p(o, "expiresAt")));
    }

    function _agentOf(string memory j, string memory a) internal view returns (string memory registry, uint256 id) {
        if (!vm.keyExistsJson(j, _p(a, "agentRegistry"))) return ("", 0);
        return (_str(j, _p(a, "agentRegistry")), _uint(j, _p(a, "agentId")));
    }

    function _checkDealFields(Deal memory b, Deal memory r) internal {
        _check("deal.offerId", NA, _s(b.offerId), _s(r.offerId));
        _check("deal.listingKind", NA, vm.toString(b.listingKind), vm.toString(r.listingKind));
        _check("deal.listingUri", NA, b.listingUri, r.listingUri);
        _check("deal.listingHash", NA, _s(b.listingHash), _s(r.listingHash));
        _check("deal.chainId", NA, vm.toString(b.chainId), vm.toString(r.chainId));
        _check("deal.nesp", NA, _s(b.nesp), _s(r.nesp));
        _check("deal.tokenAddr", NA, _s(b.tokenAddr), _s(r.tokenAddr));
        _check("deal.price", NA, vm.toString(b.price), vm.toString(r.price));
        _check("deal.dueSec", NA, vm.toString(b.dueSec), vm.toString(r.dueSec));
        _check("deal.revSec", NA, vm.toString(b.revSec), vm.toString(r.revSec));
        _check("deal.disSec", NA, vm.toString(b.disSec), vm.toString(r.disSec));
        _check("deal.client", NA, _s(b.client), _s(r.client));
        _check("deal.contractor", NA, _s(b.contractor), _s(r.contractor));
        _check("deal.clientAgentRegistry", NA, b.clientAgentRegistry, r.clientAgentRegistry);
        _check("deal.clientAgentId", NA, vm.toString(b.clientAgentId), vm.toString(r.clientAgentId));
        _check("deal.contractorAgentRegistry", NA, b.contractorAgentRegistry, r.contractorAgentRegistry);
        _check("deal.contractorAgentId", NA, vm.toString(b.contractorAgentId), vm.toString(r.contractorAgentId));
        _check("deal.taskHash", NA, _s(b.taskHash), _s(r.taskHash));
        _check("deal.expiresAt", NA, vm.toString(b.expiresAt), vm.toString(r.expiresAt));
    }

    // ---------------------------------------------------------------- placeOrder

    function _placeOrders(string memory j) internal {
        for (uint256 i; vm.keyExistsJson(j, _at(".placeOrder", i)); i++) {
            string memory b = _at(".placeOrder", i);
            _begin("placeOrder", _str(j, _p(b, "name")));
            uint256 snap = vm.snapshotState();
            OrderObs memory obs = _observeOrder(j, b);
            vm.revertToStateAndDelete(snap);
            _compareOrder(j, b, obs);
            _end();
        }
    }

    function _observeOrder(string memory j, string memory b) internal returns (OrderObs memory obs) {
        address proxy = _setupChain(j, _p(b, "chain"));
        stdstore.target(_addr(j, _p(b, "chain.nesp")))
            .sig("nextOrderId()")
            .checked_write(_uint(j, _p(b, "nextOrderId")));
        address sender = _addr(j, _p(b, "msgSender"));
        uint256 value = _uint(j, _p(b, "msgValue"));
        _fund(sender, proxy, _addr(j, _p(b, "args.order.tokenAddr")), _uint(j, _p(b, "args.amount")));
        vm.deal(sender, value);
        Slot[2] memory slots =
            [_slot(j, proxy, _p(b, "args.clientAgent")), _slot(j, proxy, _p(b, "args.contractorAgent"))];

        vm.recordLogs();
        vm.prank(sender);
        (bool ok, bytes memory ret) = proxy.call{ value: value }(_bytes(j, _p(b, "calldata")));
        Vm.Log[] memory logs = vm.getRecordedLogs();

        if (!ok) {
            obs.outcome = _revertName(ret, slots);
            return obs;
        }
        obs.returnedOrderId = vm.toString(abi.decode(ret, (uint256)));
        obs.consumed = _consumed(proxy, slots);
        address nesp = _addr(j, _p(b, "chain.nesp"));
        obs.nespOrder = MockNESP(nesp).getOrder(abi.decode(ret, (uint256)));
        _readLogs(obs, logs, proxy, nesp);
    }

    function _readLogs(OrderObs memory obs, Vm.Log[] memory logs, address proxy, address nesp) internal pure {
        bool deposited;
        for (uint256 k; k < logs.length; k++) {
            Vm.Log memory log = logs[k];
            if (log.emitter == proxy && log.topics[0] == Ravenport.OrderPlaced.selector) {
                obs.placed = log;
                obs.placedLogs++;
            }
            if (log.emitter == nesp && log.topics[0] == MockNESP.OrderCreated.selector) {
                obs.nespClient = vm.toString(address(uint160(uint256(log.topics[2]))));
            }
            if (log.emitter == nesp && log.topics[0] == MockNESP.EscrowDeposited.selector) deposited = true;
        }
        if (!deposited) obs.outcome = "createOrderFor";
        else if (obs.nespOrder.tokenAddr == address(0)) obs.outcome = "createAndDepositFor{value: amount}";
        else obs.outcome = "createAndDepositFor";
    }

    function _compareOrder(string memory j, string memory b, OrderObs memory obs) internal {
        string memory r = _p(b, "result");
        string memory blindOutcome =
            vm.keyExistsJson(j, _p(r, "revert")) ? _str(j, _p(r, "revert")) : _str(j, _p(r, "nespCall"));
        string memory e = _p(b, "expect");
        string memory expected =
            vm.keyExistsJson(j, _p(e, "revert")) ? _str(j, _p(e, "revert")) : _str(j, _p(e, "nespCall"));
        _check("outcome (revert or NESP call)", obs.outcome, blindOutcome, expected);
        if (vm.keyExistsJson(j, _p(r, "revert")) || bytes(obs.returnedOrderId).length == 0) return;

        _check("nespClient", obs.nespClient, _s(_addr(j, _p(r, "nespClient"))), _s(_addr(j, _p(b, "msgSender"))));
        _check("consumedNonces", obs.consumed, _join(vm.parseJsonStringArray(j, _p(r, "consumedNonces"))), NA);
        _check("returned orderId", obs.returnedOrderId, NA, vm.toString(_uint(j, _p(b, "nextOrderId"))));
        _check("nesp order.contractor", _s(obs.nespOrder.contractor), NA, _s(_addr(j, _p(b, "args.order.contractor"))));
        _check("nesp order.tokenAddr", _s(obs.nespOrder.tokenAddr), NA, _s(_addr(j, _p(b, "args.order.tokenAddr"))));
        _check(
            "nesp order.feeRecipient,feeBps",
            string.concat(_s(obs.nespOrder.feeRecipient), ",", vm.toString(obs.nespOrder.feeBps)),
            NA,
            string.concat(_s(address(0)), ",0")
        );
        _check("nesp order.escrow", vm.toString(obs.nespOrder.escrow), NA, vm.toString(_uint(j, _p(b, "args.amount"))));
        _compareOrderPlaced(j, _p(r, "orderPlaced"), obs);
    }

    function _compareOrderPlaced(string memory j, string memory p, OrderObs memory obs) internal {
        _check("OrderPlaced count", vm.toString(obs.placedLogs), NA, "1");
        if (obs.placedLogs == 0) return;
        Vm.Log memory c = obs.placed;
        bytes32[] memory topics = vm.parseJsonBytes32Array(j, _p(p, "topics"));
        bytes memory data = _bytes(j, _p(p, "data"));
        _check("OrderPlaced.address", _s(c.emitter), _s(_addr(j, _p(p, "address"))), NA);
        _check("OrderPlaced.topic0", _s(c.topics[0]), _s(topics[0]), NA);
        _check("OrderPlaced.orderId", vm.toString(uint256(c.topics[1])), vm.toString(uint256(topics[1])), NA);
        _check("OrderPlaced.clientAgentId", vm.toString(uint256(c.topics[2])), vm.toString(uint256(topics[2])), NA);
        _check("OrderPlaced.contractorAgentId", vm.toString(uint256(c.topics[3])), vm.toString(uint256(topics[3])), NA);
        OrderPlacedData memory x = _decodePlaced(c.data);
        OrderPlacedData memory y = _decodePlaced(data);
        _check("OrderPlaced.nesp", _s(x.nesp), _s(y.nesp), NA);
        _check("OrderPlaced.client", _s(x.client), _s(y.client), NA);
        _check("OrderPlaced.contractor", _s(x.contractor), _s(y.contractor), NA);
        _check("OrderPlaced.clientRegistry", _s(x.clientRegistry), _s(y.clientRegistry), NA);
        _check("OrderPlaced.contractorRegistry", _s(x.contractorRegistry), _s(y.contractorRegistry), NA);
        _check("OrderPlaced.clientOwner", _s(x.clientOwner), _s(y.clientOwner), NA);
        _check("OrderPlaced.contractorOwner", _s(x.contractorOwner), _s(y.contractorOwner), NA);
        _check("OrderPlaced.listingKind", vm.toString(x.listingKind), vm.toString(y.listingKind), NA);
        _check("OrderPlaced.listingUri", x.listingUri, y.listingUri, NA);
        _check("OrderPlaced.listingHash", _s(x.listingHash), _s(y.listingHash), NA);
        _check("OrderPlaced.data (raw bytes)", _s(c.data), _s(data), NA);
    }

    function _decodePlaced(bytes memory data) internal pure returns (OrderPlacedData memory) {
        return abi.decode(bytes.concat(bytes32(uint256(0x20)), data), (OrderPlacedData));
    }

    function _slot(string memory j, address proxy, string memory s) internal view returns (Slot memory slot) {
        slot.registry = _addr(j, _p(s, "identityRegistry"));
        slot.agentId = _uint(j, _p(s, "agentId"));
        slot.nonce = _b32(j, _p(s, "nonce"));
        slot.usedBefore = Ravenport(proxy).usedNonce(slot.registry, slot.agentId, slot.nonce);
    }

    function _consumed(address proxy, Slot[2] memory slots) internal view returns (string memory out) {
        for (uint256 k; k < 2; k++) {
            Slot memory s = slots[k];
            if (s.registry == address(0) || s.usedBefore) continue;
            if (!Ravenport(proxy).usedNonce(s.registry, s.agentId, s.nonce)) continue;
            string memory key = string.concat(
                vm.toLowercase(vm.toString(s.registry)), ":", vm.toString(s.agentId), ":", vm.toString(s.nonce)
            );
            out = bytes(out).length == 0 ? key : string.concat(out, ",", key);
        }
    }

    /// Names a revert by the contract's own error selectors; a revert that is byte-for-byte the registry's own
    /// ownerOf revert is the spec's "调用失败时回滚" (blind label "ownerOf call failed").
    function _revertName(bytes memory ret, Slot[2] memory slots) internal view returns (string memory) {
        (string[] memory names, bytes4[] memory sels) = _errors();
        if (ret.length == 4) {
            for (uint256 k; k < sels.length; k++) {
                if (bytes4(ret) == sels[k]) return names[k];
            }
        }
        for (uint256 k; k < 2; k++) {
            if (slots[k].registry == address(0)) continue;
            (bool ok, bytes memory r) =
                slots[k].registry.staticcall(abi.encodeCall(IERC721.ownerOf, (slots[k].agentId)));
            if (!ok && keccak256(r) == keccak256(ret)) return "ownerOf call failed";
        }
        return string.concat("revert ", vm.toString(ret));
    }

    // ---------------------------------------------------------------- calls

    function _calls(string memory j) internal {
        _begin("calls", "revokeAuth");
        uint256 snap = vm.snapshotState();
        (bool ok, Vm.Log memory log, uint256 n, bool used) = _observeRevoke(j);
        vm.revertToStateAndDelete(snap);
        string memory p = ".calls.revokeAuth.authRevokedLog";
        bytes32[] memory topics = vm.parseJsonBytes32Array(j, _p(p, "topics"));
        _check("call succeeds", ok ? "ok" : "reverted", NA, "ok");
        _check("AuthRevoked count", vm.toString(n), NA, "1");
        if (n == 1) {
            _check("AuthRevoked.address", _s(log.emitter), _s(_addr(j, _p(p, "address"))), NA);
            _check("AuthRevoked.topics", _join(log.topics), _join(topics), NA);
            _check("AuthRevoked.data", _s(log.data), _s(_bytes(j, _p(p, "data"))), NA);
        }
        _check("usedNonce after revoke", used ? "true" : "false", NA, "true");
        _end();

        _begin("calls", "usedNonce");
        snap = vm.snapshotState();
        address proxy = _setupChain(j, ".placeOrder[0].chain");
        (ok,) = proxy.staticcall(_bytes(j, ".calls.usedNonce.calldata"));
        vm.revertToStateAndDelete(snap);
        _check("call decodes", ok ? "ok" : "reverted", NA, "ok");
        _end();

        _begin("calls", "eip712Domain");
        snap = vm.snapshotState();
        vm.chainId(_uint(j, ".calls.eip712Domain.chainId"));
        proxy = _deployRavenport(_addr(j, ".calls.eip712Domain.proxy"), makeAddr("nesp"));
        bytes memory ret;
        (ok, ret) = proxy.staticcall(abi.encodeCall(IERC5267.eip712Domain, ()));
        vm.revertToStateAndDelete(snap);
        _check("returndata", _s(ret), _s(_bytes(j, ".calls.eip712Domain.returndata")), NA);
        _end();
    }

    function _observeRevoke(string memory j) internal returns (bool ok, Vm.Log memory log, uint256 n, bool used) {
        address proxy = _setupChain(j, ".placeOrder[0].chain");
        address registry = _addr(j, ".calls.revokeAuth.args.identityRegistry");
        uint256 agentId = _uint(j, ".calls.revokeAuth.args.agentId");
        bytes32 nonce = _b32(j, ".calls.revokeAuth.args.nonce");
        vm.recordLogs();
        vm.prank(IERC721(registry).ownerOf(agentId));
        (ok,) = proxy.call(_bytes(j, ".calls.revokeAuth.calldata"));
        Vm.Log[] memory logs = vm.getRecordedLogs();
        for (uint256 k; k < logs.length; k++) {
            if (logs[k].emitter == proxy && logs[k].topics[0] == Ravenport.AuthRevoked.selector) {
                log = logs[k];
                n++;
            }
        }
        used = Ravenport(proxy).usedNonce(registry, agentId, nonce);
    }

    // ---------------------------------------------------------------- chain state

    /// Puts the vector's chain in place: Ravenport proxy, MockNESP, registries with owners, ERC-1271 accounts that
    /// approve the listed digests (an empty list is a contract that approves nothing), and used nonces.
    function _setupChain(string memory j, string memory c) internal returns (address proxy) {
        vm.chainId(_uint(j, _p(c, "chainId")));
        address nesp = _addr(j, _p(c, "nesp"));
        deployCodeTo("MockNESP.sol:MockNESP", nesp);
        proxy = _deployRavenport(_addr(j, _p(c, "ravenportProxy")), nesp);

        string[] memory keys = vm.parseJsonKeys(j, _p(c, "owners"));
        for (uint256 k; k < keys.length; k++) {
            string[] memory parts = vm.split(keys[k], ":");
            address registry = vm.parseAddress(parts[0]);
            if (registry.code.length == 0) deployCodeTo("MockIdentityRegistry.sol:MockIdentityRegistry", registry);
            address owner = _addr(j, string.concat(c, ".owners['", keys[k], "']"));
            MockIdentityRegistry(registry).mint(owner, vm.parseUint(parts[1]));
        }

        keys = vm.parseJsonKeys(j, _p(c, "contracts"));
        for (uint256 k; k < keys.length; k++) {
            address account = vm.parseAddress(keys[k]);
            deployCodeTo("MockERC1271Approver.sol:MockERC1271Approver", account);
            bytes32[] memory digests = vm.parseJsonBytes32Array(j, string.concat(c, ".contracts['", keys[k], "']"));
            for (uint256 d; d < digests.length; d++) {
                MockERC1271Approver(account).approve(digests[d]);
            }
        }

        string[] memory used = vm.parseJsonStringArray(j, _p(c, "usedNonces"));
        for (uint256 k; k < used.length; k++) {
            string[] memory parts = vm.split(used[k], ":");
            address registry = vm.parseAddress(parts[0]);
            uint256 agentId = vm.parseUint(parts[1]);
            vm.prank(IERC721(registry).ownerOf(agentId));
            Ravenport(proxy).revokeAuth(registry, agentId, vm.parseBytes32(parts[2]));
        }
    }

    function _deployRavenport(address at, address nesp) internal returns (address) {
        bytes memory init = abi.encodeCall(Ravenport.initialize, (nesp, makeAddr("timelock")));
        deployCodeTo("ERC1967Proxy.sol:ERC1967Proxy", abi.encode(address(new Ravenport()), init), at);
        return at;
    }

    function _fund(address sender, address proxy, address token, uint256 amount) internal {
        if (token == address(0)) return;
        deployCodeTo("MockERC20.sol:MockERC20", token);
        MockERC20(token).mint(sender, amount);
        vm.prank(sender);
        MockERC20(token).approve(proxy, amount);
    }

    // ---------------------------------------------------------------- bookkeeping

    function _begin(string memory kind, string memory id) internal {
        _kind = kind;
        _id = id;
        delete _fields;
        delete _divergentFields;
        if (_counts[kind][0] == 0) _kinds.push(kind);
    }

    function _check(string memory field, string memory c, string memory b, string memory e) internal {
        _fields.push(field);
        uint256[4] storage counts = _counts[_kind];
        counts[2]++;
        if (_agree(c, b) && _agree(c, e) && _agree(b, e)) {
            counts[3]++;
            return;
        }
        _divergentFields.push(field);
        string memory key = string.concat("div:", _kind, ":", _id, ":", field);
        vm.serializeString(key, "kind", _kind);
        vm.serializeString(key, "id", _id);
        vm.serializeString(key, "field", field);
        vm.serializeString(key, "contract", c);
        vm.serializeString(key, "blind", b);
        _divergenceRecords.push(vm.serializeString(key, "expected", e));
    }

    function _end() internal {
        uint256[4] storage counts = _counts[_kind];
        counts[0]++;
        if (_divergentFields.length == 0) counts[1]++;
        if (_divergentFields.length > 0) _status[_id] = Status.Diverged;
        else if (_status[_id] == Status.NotReplayed) _status[_id] = Status.Matched;
        string memory key = string.concat("vec:", _kind, ":", _id);
        vm.serializeString(key, "kind", _kind);
        vm.serializeString(key, "id", _id);
        vm.serializeBool(key, "match", _divergentFields.length == 0);
        vm.serializeString(key, "divergentFields", _divergentFields);
        _vectorRecords.push(vm.serializeString(key, "fieldsChecked", _fields));
    }

    function _write(string memory j) internal {
        vm.serializeString("meta", "vectors", VECTORS);
        vm.serializeString("meta", "contract", "src/Ravenport.sol");
        vm.serializeString("meta", "harness", "test/blind/BlindVectors.t.sol");
        string memory meta = vm.serializeString(
            "meta",
            "columns",
            "contract = the real contract (authDigest, eip712Domain, placeOrder replayed on a proxy at the vector's address); blind = the vector; expected = the vector's hand-written expect block, or a reference computed from the spec text with vm.eip712HashStruct/eip712HashType; n/a = no such column. Addresses are printed EIP-55."
        );
        meta = vm.serializeString(
            "meta",
            "vectorsSpecSha256",
            string.concat(
                "SPEC.md ",
                _str(j, ".meta.specSha256['SPEC.md']"),
                ", specs/spec-negotiation.md ",
                _str(j, ".meta.specSha256['specs/spec-negotiation.md']")
            )
        );

        string memory summary;
        for (uint256 k; k < _kinds.length; k++) {
            uint256[4] storage counts = _counts[_kinds[k]];
            string memory key = string.concat("sum:", _kinds[k]);
            vm.serializeUint(key, "vectors", counts[0]);
            vm.serializeUint(key, "vectorsMatched", counts[1]);
            vm.serializeUint(key, "checks", counts[2]);
            summary = vm.serializeString("summary", _kinds[k], vm.serializeUint(key, "checksMatched", counts[3]));
        }

        vm.serializeString("root", "meta", meta);
        vm.serializeString("root", "summary", summary);
        vm.serializeString("root", "divergences", _divergenceRecords);
        vm.serializeString("root", "ambiguities", _ambiguityRecords());
        vm.writeJson(vm.serializeString("root", "vectors", _vectorRecords), OUTPUT);
    }

    /// For each item of ambiguities.json with a vector replayed here: which of its vectors matched and which diverged.
    function _ambiguityRecords() internal returns (string[] memory records) {
        string memory a = vm.readFile(AMBIGUITIES);
        string[] memory all = new string[](64);
        uint256 n;
        for (uint256 i; vm.keyExistsJson(a, _at(".items", i)); i++) {
            string memory item = _at(".items", i);
            string[] memory names = vm.parseJsonStringArray(a, _p(item, "vectors"));
            for (uint256 s; s < 3; s++) {
                delete _byStatus[s];
            }
            for (uint256 k; k < names.length; k++) {
                _byStatus[uint256(_status[names[k]])].push(names[k]);
            }
            if (_byStatus[uint256(Status.Matched)].length + _byStatus[uint256(Status.Diverged)].length == 0) continue;
            string memory key = string.concat("amb:", _str(a, _p(item, "id")));
            vm.serializeString(key, "id", _str(a, _p(item, "id")));
            vm.serializeString(key, "blindDivergence", _str(a, _p(item, "divergence")));
            vm.serializeString(key, "replayedAndMatched", _byStatus[uint256(Status.Matched)]);
            vm.serializeString(key, "replayedAndDiverged", _byStatus[uint256(Status.Diverged)]);
            all[n++] = vm.serializeString(key, "notReplayedHere", _byStatus[uint256(Status.NotReplayed)]);
        }
        records = new string[](n);
        for (uint256 k; k < n; k++) {
            records[k] = all[k];
        }
    }

    // ---------------------------------------------------------------- small helpers

    function _offchainDomain() internal pure returns (bytes32) {
        return keccak256(abi.encode(OFFCHAIN_DOMAIN_TYPEHASH, keccak256("Ravenport"), keccak256("1")));
    }

    function _recover(bytes32 digest, bytes memory signature) internal pure returns (address recovered) {
        (recovered,,) = ECDSA.tryRecover(digest, signature);
    }

    function _agree(string memory x, string memory y) internal pure returns (bool) {
        return _eq(x, NA) || _eq(y, NA) || _eq(x, y);
    }

    function _eq(string memory x, string memory y) internal pure returns (bool) {
        return keccak256(bytes(x)) == keccak256(bytes(y));
    }

    function _join(string[] memory xs) internal pure returns (string memory out) {
        for (uint256 k; k < xs.length; k++) {
            out = k == 0 ? xs[k] : string.concat(out, ",", xs[k]);
        }
    }

    function _join(bytes32[] memory xs) internal pure returns (string memory out) {
        for (uint256 k; k < xs.length; k++) {
            out = k == 0 ? _s(xs[k]) : string.concat(out, ",", _s(xs[k]));
        }
    }

    function _at(string memory list, uint256 i) internal pure returns (string memory) {
        return string.concat(list, "[", vm.toString(i), "]");
    }

    function _p(string memory base, string memory key) internal pure returns (string memory) {
        return string.concat(base, ".", key);
    }

    function _s(address x) internal pure returns (string memory) {
        return vm.toString(x);
    }

    function _s(bytes32 x) internal pure returns (string memory) {
        return vm.toString(x);
    }

    function _sel(bytes4 x) internal pure returns (string memory) {
        return vm.toString(abi.encodePacked(x));
    }

    function _s(bytes memory x) internal pure returns (string memory) {
        return vm.toString(x);
    }

    function _str(string memory j, string memory path) internal pure returns (string memory) {
        return vm.parseJsonString(j, path);
    }

    function _uint(string memory j, string memory path) internal pure returns (uint256) {
        return vm.parseJsonUint(j, path);
    }

    function _addr(string memory j, string memory path) internal pure returns (address) {
        return vm.parseJsonAddress(j, path);
    }

    function _b32(string memory j, string memory path) internal pure returns (bytes32) {
        return vm.parseJsonBytes32(j, path);
    }

    function _bytes(string memory j, string memory path) internal pure returns (bytes memory) {
        return vm.parseJsonBytes(j, path);
    }
}
