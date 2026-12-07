// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Test } from "forge-std/Test.sol";
import { ERC1967Proxy } from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import { Ravenport } from "../../src/Ravenport.sol";
import { RealNesp, INespCore, NespState } from "../helpers/RealNesp.sol";
import { MockIdentityRegistry } from "../mocks/MockIdentityRegistry.sol";
import { MockERC20 } from "../mocks/MockERC20.sol";

/// ERC-1271 owner that accepts every signature, so custody checks do not depend on signing.
contract AcceptAllWallet {
    function isValidSignature(bytes32, bytes calldata) external pure returns (bytes4) {
        return 0x1626ba7e;
    }
}

/// @dev Halmos checks (check_*) of Ravenport on the real NESPCore. Run with
/// `halmos --match-contract RavenportSymbolic`; forge does not run check_ functions. Needs .nesp/.
contract RavenportSymbolicTest is Test {
    bytes32 internal constant AUTH_TYPEHASH = keccak256(
        "AgentOrderAuth(uint8 role,address identityRegistry,uint256 agentId,address nesp,address client,address contractor,address tokenAddr,uint48 dueSec,uint48 revSec,uint48 disSec,uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce)"
    );
    bytes32 internal constant DOMAIN_TYPEHASH =
        keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)");
    address internal constant CLIENT = address(0xC11E);
    address internal constant OWNER_EOA = address(0x0E0A);
    uint256 internal constant WALLET_AGENT = 22;
    uint256 internal constant EOA_AGENT = 23;

    Ravenport internal ravenport;
    Ravenport internal otherProxy;
    INespCore internal core;
    MockIdentityRegistry internal registry;
    MockERC20 internal token;

    function setUp() public {
        core = INespCore(RealNesp.deploy(address(0xA11CE)));
        ravenport = _proxy(address(core));
        otherProxy = _proxy(address(core));
        registry = new MockIdentityRegistry();
        registry.mint(address(new AcceptAllWallet()), WALLET_AGENT);
        registry.mint(OWNER_EOA, EOA_AGENT);
        token = new MockERC20();
    }

    // ---------------------------------------------------------------- digest binding (SPEC §2.2)

    /// Equal digests imply equal AgentOrderAuth values, field by field (keccak256 taken as collision-free).
    function check_digestBindsEveryField(Ravenport.AgentOrderAuth memory a, Ravenport.AgentOrderAuth memory b)
        public
        view
    {
        vm.assume(ravenport.authDigest(a) == ravenport.authDigest(b));
        assert(a.role == b.role);
        assert(a.identityRegistry == b.identityRegistry);
        assert(a.agentId == b.agentId);
        assert(a.nesp == b.nesp);
        assert(a.client == b.client);
        assert(a.contractor == b.contractor);
        assert(a.tokenAddr == b.tokenAddr);
        assert(a.dueSec == b.dueSec);
        assert(a.revSec == b.revSec);
        assert(a.disSec == b.disSec);
        assert(a.listingKind == b.listingKind);
        assert(keccak256(bytes(a.listingUri)) == keccak256(bytes(b.listingUri)));
        assert(a.listingHash == b.listingHash);
        assert(a.nonce == b.nonce);
    }

    /// The same auth yields different digests on two proxies: a signature cannot move between deployments.
    function check_digestBindsProxy(Ravenport.AgentOrderAuth memory a) public view {
        assert(ravenport.authDigest(a) != otherProxy.authDigest(a));
    }

    /// placeOrder with an EOA-owned slot succeeds only if ecrecover over the SPEC §2.2 digest of the call's own
    /// parameters (client = msg.sender, the bound nesp) yields ownerOf(agentId). The digest is restated here from
    /// the SPEC, not taken from Ravenport.
    function check_placeOrderNeedsOwnerSignatureOverCallParams(
        Ravenport.OrderParams memory order,
        bytes32 listingHash,
        bytes32 nonce,
        bytes32 r,
        bytes32 s,
        uint8 v
    ) public {
        Ravenport.ListingRef memory listing = Ravenport.ListingRef(0, "", listingHash);
        Ravenport.AgentSlot memory slot =
            Ravenport.AgentSlot(address(registry), EOA_AGENT, nonce, abi.encodePacked(r, s, v));
        Ravenport.AgentSlot memory empty;
        vm.prank(CLIENT);
        ravenport.placeOrder(order, empty, slot, listing, 0);

        bytes32 digest = _specDigest(ravenport, 1, EOA_AGENT, order, listing, nonce);
        assert(ecrecover(digest, v, r, s) == OWNER_EOA);
        assert(ravenport.usedNonce(address(registry), EOA_AGENT, nonce));
    }

    // ---------------------------------------------------------------- no custody (SPEC §5.1, P2)

    function check_placeOrderEthLeavesHoldingsUnchanged(
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        uint256 amount,
        uint256 value,
        uint256 ethDonation,
        uint256 tokenDonation
    ) public {
        _assumeBounded(amount, value, ethDonation, tokenDonation);
        _placeAndAssertHoldings(
            address(0), contractor, dueSec, revSec, disSec, amount, value, ethDonation, tokenDonation
        );
    }

    function check_placeOrderErc20LeavesHoldingsUnchanged(
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        uint256 amount,
        uint256 value,
        uint256 ethDonation,
        uint256 tokenDonation
    ) public {
        _assumeBounded(amount, value, ethDonation, tokenDonation);
        _placeAndAssertHoldings(
            address(token), contractor, dueSec, revSec, disSec, amount, value, ethDonation, tokenDonation
        );
    }

    // ---------------------------------------------------------------- nonce (SPEC §5.5, P3)

    /// After the owner revokes a nonce, no placeOrder with that nonce succeeds, whatever else the call carries.
    /// The slot's owner accepts every signature, so the nonce is the only thing that can stop the call.
    function check_revokedNonceIsNeverUsable(Ravenport.OrderParams memory order, bytes32 nonce, uint256 amount) public {
        vm.assume(amount < 2 ** 128);
        vm.prank(registry.ownerOf(WALLET_AGENT));
        ravenport.revokeAuth(address(registry), WALLET_AGENT, nonce);
        assert(!_tryPlaceWithWalletAgent(order, nonce, amount));
    }

    /// Witness for the check above: the same call with any other nonce can succeed, so its revert comes from the
    /// revoked nonce. Halmos reports an error, not a pass, when every path reverts.
    function check_unrevokedNonceIsUsable(Ravenport.OrderParams memory order, bytes32 revoked, bytes32 nonce) public {
        vm.assume(nonce != revoked);
        vm.prank(registry.ownerOf(WALLET_AGENT));
        ravenport.revokeAuth(address(registry), WALLET_AGENT, revoked);
        order.tokenAddr = address(0);
        Ravenport.AgentSlot memory slot = Ravenport.AgentSlot(address(registry), WALLET_AGENT, nonce, "");
        Ravenport.AgentSlot memory empty;
        vm.prank(CLIENT);
        ravenport.placeOrder(order, empty, slot, Ravenport.ListingRef(0, "", 0), 0);
        assert(ravenport.usedNonce(address(registry), WALLET_AGENT, nonce));
    }

    function _tryPlaceWithWalletAgent(Ravenport.OrderParams memory order, bytes32 nonce, uint256 amount)
        internal
        returns (bool ok)
    {
        if (order.tokenAddr != address(0)) order.tokenAddr = address(token);
        token.mint(CLIENT, amount);
        vm.prank(CLIENT);
        token.approve(address(ravenport), amount);
        uint256 value = order.tokenAddr == address(0) ? amount : 0;
        vm.deal(CLIENT, value);
        Ravenport.AgentSlot memory slot = Ravenport.AgentSlot(address(registry), WALLET_AGENT, nonce, "");
        Ravenport.AgentSlot memory empty;
        vm.prank(CLIENT);
        (ok,) = address(ravenport).call{ value: value }(
            abi.encodeCall(Ravenport.placeOrder, (order, empty, slot, Ravenport.ListingRef(0, "", 0), amount))
        );
    }

    // ---------------------------------------------------------------- helpers

    function _placeAndAssertHoldings(
        address tokenAddr,
        address contractor,
        uint48 dueSec,
        uint48 revSec,
        uint48 disSec,
        uint256 amount,
        uint256 value,
        uint256 ethDonation,
        uint256 tokenDonation
    ) internal {
        token.mint(address(ravenport), tokenDonation);
        vm.deal(address(ravenport), ethDonation);
        token.mint(CLIENT, amount);
        vm.prank(CLIENT);
        token.approve(address(ravenport), amount);
        vm.deal(CLIENT, value);

        Ravenport.OrderParams memory order = Ravenport.OrderParams(contractor, tokenAddr, dueSec, revSec, disSec);
        Ravenport.AgentSlot memory slot = Ravenport.AgentSlot(address(registry), WALLET_AGENT, bytes32(0), "");
        Ravenport.AgentSlot memory empty;
        vm.prank(CLIENT);
        uint256 id = ravenport.placeOrder{ value: value }(order, empty, slot, Ravenport.ListingRef(0, "", 0), amount);

        assert(address(ravenport).balance == ethDonation);
        assert(token.balanceOf(address(ravenport)) == tokenDonation);
        assert(token.allowance(address(ravenport), address(core)) == 0);
        assert(core.getOrder(id).escrow == amount);
        assert(core.getOrder(id).state == NespState.INITIALIZED);
        assert(core.getOrder(id).client == CLIENT);
    }

    function _assumeBounded(uint256 amount, uint256 value, uint256 ethDonation, uint256 tokenDonation) internal pure {
        vm.assume(amount < 2 ** 128 && value < 2 ** 128 && ethDonation < 2 ** 128 && tokenDonation < 2 ** 128);
    }

    function _specDigest(
        Ravenport proxy,
        uint8 role,
        uint256 agentId,
        Ravenport.OrderParams memory order,
        Ravenport.ListingRef memory listing,
        bytes32 nonce
    ) internal view returns (bytes32) {
        bytes32 structHash = keccak256(
            bytes.concat(
                abi.encode(AUTH_TYPEHASH, role, address(registry), agentId, address(core), CLIENT, order.contractor),
                abi.encode(
                    order.tokenAddr,
                    order.dueSec,
                    order.revSec,
                    order.disSec,
                    listing.kind,
                    keccak256(bytes(listing.uri)),
                    listing.contentHash,
                    nonce
                )
            )
        );
        bytes32 domain = keccak256(
            abi.encode(DOMAIN_TYPEHASH, keccak256("Ravenport"), keccak256("1"), block.chainid, address(proxy))
        );
        return keccak256(abi.encodePacked("\x19\x01", domain, structHash));
    }

    function _proxy(address nesp_) internal returns (Ravenport) {
        return Ravenport(
            address(
                new ERC1967Proxy(
                    address(new Ravenport()), abi.encodeCall(Ravenport.initialize, (nesp_, address(0xD0D)))
                )
            )
        );
    }
}
