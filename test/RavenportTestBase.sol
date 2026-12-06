// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Test } from "forge-std/Test.sol";
import { ERC1967Proxy } from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import { IERC20 } from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import { Ravenport } from "../src/Ravenport.sol";
import { MockNESP } from "./mocks/MockNESP.sol";
import { MockIdentityRegistry } from "./mocks/MockIdentityRegistry.sol";
import { MockERC20 } from "./mocks/MockERC20.sol";

abstract contract RavenportTestBase is Test {
    string internal constant AUTH_TYPE =
        "AgentOrderAuth(uint8 role,address identityRegistry,uint256 agentId,address nesp,address client,address contractor,address tokenAddr,uint48 dueSec,uint48 revSec,uint48 disSec,uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce)";
    bytes32 internal constant DOMAIN_TYPEHASH =
        keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)");

    uint8 internal constant CLIENT = 0;
    uint8 internal constant CONTRACTOR = 1;
    uint8 internal constant SERVICE = 0;
    uint8 internal constant DEMAND = 1;
    uint256 internal constant SELLER_AGENT = 22;
    uint256 internal constant BUYER_AGENT = 7;

    Ravenport internal ravenport;
    MockNESP internal nesp;
    MockIdentityRegistry internal registry;
    MockERC20 internal token;

    address internal admin = makeAddr("admin");
    address internal buyer = makeAddr("buyer");
    address internal seller = makeAddr("seller");
    address internal sellerOwner;
    uint256 internal sellerOwnerKey;
    address internal buyerOwner;
    uint256 internal buyerOwnerKey;

    function setUp() public virtual {
        nesp = new MockNESP();
        registry = new MockIdentityRegistry();
        token = new MockERC20();
        ravenport = _deployProxy(address(nesp));
        (sellerOwner, sellerOwnerKey) = makeAddrAndKey("sellerOwner");
        (buyerOwner, buyerOwnerKey) = makeAddrAndKey("buyerOwner");
        registry.mint(sellerOwner, SELLER_AGENT);
        registry.mint(buyerOwner, BUYER_AGENT);
    }

    function _deployProxy(address nesp_) internal returns (Ravenport) {
        ERC1967Proxy proxy =
            new ERC1967Proxy(address(new Ravenport()), abi.encodeCall(Ravenport.initialize, (nesp_, admin)));
        return Ravenport(address(proxy));
    }

    function _order(address tokenAddr) internal view returns (Ravenport.OrderParams memory) {
        return Ravenport.OrderParams({
            contractor: seller, tokenAddr: tokenAddr, dueSec: 3 days, revSec: 2 days, disSec: 5 days
        });
    }

    function _listing(uint8 kind) internal pure returns (Ravenport.ListingRef memory) {
        return Ravenport.ListingRef({
            kind: kind, uri: "https://agent.example/svc-translate.json", contentHash: keccak256("listing bytes v1")
        });
    }

    function _auth(
        uint8 role,
        uint256 agentId,
        bytes32 nonce,
        Ravenport.OrderParams memory order,
        Ravenport.ListingRef memory listing
    ) internal view returns (Ravenport.AgentOrderAuth memory auth) {
        auth.role = role;
        auth.identityRegistry = address(registry);
        auth.agentId = agentId;
        auth.nesp = address(nesp);
        auth.client = buyer;
        auth.contractor = order.contractor;
        auth.tokenAddr = order.tokenAddr;
        auth.dueSec = order.dueSec;
        auth.revSec = order.revSec;
        auth.disSec = order.disSec;
        auth.listingKind = listing.kind;
        auth.listingUri = listing.uri;
        auth.listingHash = listing.contentHash;
        auth.nonce = nonce;
    }

    function _digest(Ravenport.AgentOrderAuth memory auth, address verifyingContract) internal view returns (bytes32) {
        bytes32 domainSeparator = keccak256(
            abi.encode(DOMAIN_TYPEHASH, keccak256("Ravenport"), keccak256("1"), block.chainid, verifyingContract)
        );
        bytes32 structHash = vm.eip712HashStruct(AUTH_TYPE, abi.encode(auth));
        return keccak256(abi.encodePacked("\x19\x01", domainSeparator, structHash));
    }

    function _sign(uint256 key, bytes32 digest) internal pure returns (bytes memory) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, digest);
        return abi.encodePacked(r, s, v);
    }

    function _slot(uint256 key, Ravenport.AgentOrderAuth memory auth)
        internal
        view
        returns (Ravenport.AgentSlot memory)
    {
        return Ravenport.AgentSlot({
            identityRegistry: auth.identityRegistry,
            agentId: auth.agentId,
            nonce: auth.nonce,
            signature: _sign(key, _digest(auth, address(ravenport)))
        });
    }

    function _sellerSlot(Ravenport.OrderParams memory order, Ravenport.ListingRef memory listing)
        internal
        view
        returns (Ravenport.AgentSlot memory)
    {
        return _slot(sellerOwnerKey, _auth(CONTRACTOR, SELLER_AGENT, "seller-nonce", order, listing));
    }

    function _buyerSlot(Ravenport.OrderParams memory order, Ravenport.ListingRef memory listing)
        internal
        view
        returns (Ravenport.AgentSlot memory)
    {
        return _slot(buyerOwnerKey, _auth(CLIENT, BUYER_AGENT, "buyer-nonce", order, listing));
    }

    function _noSlot() internal pure returns (Ravenport.AgentSlot memory empty) { }

    function _assertNespOrder(uint256 orderId, address tokenAddr, uint256 escrow) internal view {
        MockNESP.Order memory created = nesp.getOrder(orderId);
        assertEq(created.client, buyer, "client");
        assertEq(created.contractor, seller, "contractor");
        assertEq(created.tokenAddr, tokenAddr, "tokenAddr");
        assertEq(created.feeRecipient, address(0), "feeRecipient");
        assertEq(created.feeBps, 0, "feeBps");
        assertEq(created.escrow, escrow, "escrow");
    }

    function _assertHoldsNothing(address tokenAddr) internal view {
        assertEq(address(ravenport).balance, 0, "ETH left in Ravenport");
        if (tokenAddr != address(0)) {
            assertEq(IERC20(tokenAddr).balanceOf(address(ravenport)), 0, "tokens left in Ravenport");
            assertEq(IERC20(tokenAddr).allowance(address(ravenport), address(nesp)), 0, "allowance left to NESP");
        }
    }
}
