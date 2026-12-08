// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { Vm } from "forge-std/Vm.sol";
import { ERC1967Proxy } from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import { IERC20 } from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import { Ravenport } from "../../../src/Ravenport.sol";
import { INespCore } from "../../helpers/RealNesp.sol";
import { ForkBase } from "../ForkBase.sol";
import {
    WalletKit,
    CSW_FACTORY,
    SAFE_PROXY_FACTORY,
    SAFE_L2_SINGLETON,
    ICoinbaseSmartWalletFactory,
    ICoinbaseSmartWallet,
    ISafeProxyFactory
} from "./WalletKit.sol";
import { RavenportErc6492, Erc6492Deployer } from "./RavenportErc6492.sol";
import { HookToken, HookAttacker } from "./Erc6492Attack.sol";

/// @dev An EIP-7702 delegate without ERC-1271, like a plain batch executor.
contract BatchDelegate {
    function execute(address target, bytes calldata data) external {
        (bool ok,) = target.call(data);
        require(ok);
    }
}

/// @dev An EIP-7702 delegate that accepts the account's own ECDSA signatures through ERC-1271.
contract SelfSigningDelegate {
    function isValidSignature(bytes32 hash, bytes calldata signature) external view returns (bytes4) {
        (bytes32 r, bytes32 s) = abi.decode(signature[:64], (bytes32, bytes32));
        return ecrecover(hash, uint8(signature[64]), r, s) == address(this) ? bytes4(0x1626ba7e) : bytes4(0);
    }
}

/// @dev Real Coinbase Smart Wallet and Safe deployments on Base own agents in the real 8004
/// registry and authorize orders through ERC-1271 against the real NESPCore.
contract SmartWalletOwnersTest is ForkBase {
    address internal constant USDC = 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913;
    uint256 internal constant ESCROW = 0.01 ether;

    address internal buyer = makeAddr("buyer");
    address internal sellerWallet = makeAddr("sellerWallet");
    address internal relayer = makeAddr("relayer");

    function setUp() public override {
        super.setUp();
        vm.deal(buyer, 1 ether);
        vm.deal(relayer, 1 ether);
    }

    // ---- Deployed wallets own the seller agent ----

    function test_EoaOwnerBaseline() public {
        (address owner, uint256 key) = makeAddrAndKey("eoaOwner");
        uint256 agentId = _register(owner);
        (Ravenport.OrderParams memory order, Ravenport.ListingRef memory listing) = _sellerOrder();
        Ravenport.AgentSlot memory slot = _eoaSlot(key, CONTRACTOR, agentId, buyer, order, listing);

        Placed memory p = _place("placeOrder (seller owner = EOA)", order, slot, listing);
        assertEq(p.contractorOwner, owner, "contractorOwner");
        _writeScenario("wallet_eoa_seller", "an EOA-owned seller agent authorizes an order (baseline)");
    }

    function test_CoinbaseSmartWalletOwnsSellerAgent() public {
        (address owner, uint256 key) = makeAddrAndKey("cswOwner");
        address wallet = _createCsw(owner, 0);
        uint256 agentId = _cswRegister(owner, wallet);
        assertEq(REGISTRY.ownerOf(agentId), wallet, "wallet owns the agent");

        (Ravenport.OrderParams memory order, Ravenport.ListingRef memory listing) = _sellerOrder();
        Ravenport.AgentOrderAuth memory auth = _auth(CONTRACTOR, agentId, buyer, order, listing);
        assertEq(
            ICoinbaseSmartWallet(wallet).replaySafeHash(_digest(auth)),
            WalletKit.cswReplaySafeHash(wallet, _digest(auth)),
            "replay-safe hash"
        );
        Ravenport.AgentSlot memory slot = _slot(auth, WalletKit.cswSignature(wallet, key, _digest(auth)));

        Placed memory p = _place("placeOrder (seller owner = Coinbase Smart Wallet)", order, slot, listing);
        assertEq(p.contractorOwner, wallet, "contractorOwner is the smart wallet");
        _writeScenario("wallet_csw_seller", "a Coinbase Smart Wallet v1.1 owns the seller agent and signs via ERC-1271");
    }

    function test_SafeOwnsSellerAgent() public {
        (address safe, uint256[] memory keys) = _createSafe(2, 3);
        uint256 agentId = _safeRegister(safe, keys);
        assertEq(REGISTRY.ownerOf(agentId), safe, "Safe owns the agent");

        (Ravenport.OrderParams memory order, Ravenport.ListingRef memory listing) = _sellerOrder();
        Ravenport.AgentOrderAuth memory auth = _auth(CONTRACTOR, agentId, buyer, order, listing);
        bytes32 safeHash = WalletKit.safeMessageHash(safe, _digest(auth));

        uint256[] memory oneKey = new uint256[](1);
        oneKey[0] = keys[0];
        _txReverts(
            "placeOrder with one of two required Safe signatures",
            buyer,
            address(ravenport),
            ESCROW,
            _placeOrderData(order, _noSlot(), _slot(auth, WalletKit.safeSignatures(oneKey, safeHash)), listing, ESCROW),
            Ravenport.ErrBadAuth.selector
        );

        uint256[] memory twoKeys = new uint256[](2);
        (twoKeys[0], twoKeys[1]) = (keys[0], keys[2]);
        Ravenport.AgentSlot memory slot = _slot(auth, WalletKit.safeSignatures(twoKeys, safeHash));
        Placed memory p = _place("placeOrder (seller owner = Safe 2-of-3)", order, slot, listing);
        assertEq(p.contractorOwner, safe, "contractorOwner is the Safe");
        _writeScenario("wallet_safe_seller", "a Safe v1.4.1 2-of-3 owns the seller agent and signs via ERC-1271");
    }

    function test_SmartWalletsRunFullLifecycle() public {
        (address cswOwner, uint256 cswKey) = makeAddrAndKey("cswOwner");
        address csw = _createCsw(cswOwner, 0);
        (address safe, uint256[] memory keys) = _createSafe(2, 3);
        uint256 buyerAgent = _cswRegister(cswOwner, csw);
        uint256 sellerAgent = _safeRegister(safe, keys);
        vm.deal(csw, 1 ether);
        uint256[] memory signers = new uint256[](2);
        (signers[0], signers[1]) = (keys[0], keys[1]);
        bytes memory place = _smartPlaceData(SmartPair(csw, cswKey, buyerAgent, safe, signers, sellerAgent));

        vm.recordLogs();
        _txOk("placeOrder via Coinbase Smart Wallet", cswOwner, csw, 0, _cswCall(address(ravenport), ESCROW, place));
        Placed memory p = _placed(vm.getRecordedLogs());
        assertEq(p.client, csw, "client");
        assertEq(p.clientOwner, csw, "clientOwner");
        assertEq(p.contractorOwner, safe, "contractorOwner");

        _safeCall("acceptOrder via Safe", safe, signers, abi.encodeCall(INespCore.acceptOrder, (p.orderId)));
        _safeCall("markReady via Safe", safe, signers, abi.encodeCall(INespCore.markReady, (p.orderId)));
        _txOk(
            "approveReceipt via Coinbase Smart Wallet",
            cswOwner,
            csw,
            0,
            _cswCall(address(nesp), 0, abi.encodeCall(INespCore.approveReceipt, (p.orderId)))
        );
        uint256 before = safe.balance;
        _safeCall("withdraw via Safe", safe, signers, abi.encodeCall(INespCore.withdraw, (address(0))));

        assertEq(nesp.getOrder(p.orderId).state, SETTLED, "Settled");
        assertEq(safe.balance - before, ESCROW, "Safe paid");
        _writeScenario(
            "wallet_smart_lifecycle",
            "Coinbase Smart Wallet buyer and Safe seller run a full order through Ravenport and NESP"
        );
    }

    // ---- Counterfactual Coinbase Smart Wallet (ERC-6492) ----

    function test_CounterfactualCoinbaseWalletNeedsDeployFirst() public {
        (address owner, uint256 key) = makeAddrAndKey("cfOwner");
        (address wallet, bytes memory factoryCall) = _counterfactualCsw(owner);
        uint256 agentId = _registerFor(wallet);
        (Ravenport.OrderParams memory order, Ravenport.ListingRef memory listing) = _sellerOrder();
        Ravenport.AgentOrderAuth memory auth = _auth(CONTRACTOR, agentId, buyer, order, listing);
        bytes memory inner = WalletKit.cswSignature(wallet, key, _digest(auth));
        bytes memory wrapped = WalletKit.erc6492Wrap(CSW_FACTORY, factoryCall, inner);

        _txReverts(
            "placeOrder with ERC-6492 signature, wallet not deployed",
            buyer,
            address(ravenport),
            ESCROW,
            _placeOrderData(order, _noSlot(), _slot(auth, wrapped), listing, ESCROW),
            Ravenport.ErrBadAuth.selector
        );
        _txReverts(
            "placeOrder with unwrapped signature, wallet not deployed",
            buyer,
            address(ravenport),
            ESCROW,
            _placeOrderData(order, _noSlot(), _slot(auth, inner), listing, ESCROW),
            Ravenport.ErrBadAuth.selector
        );
        assertEq(wallet.code.length, 0, "still counterfactual");
        assertFalse(ravenport.usedNonce(address(REGISTRY), agentId, auth.nonce), "nonce untouched");

        _txOk("anyone deploys the wallet through the factory", relayer, CSW_FACTORY, 0, factoryCall);
        _txReverts(
            "placeOrder with ERC-6492 signature, wallet deployed",
            buyer,
            address(ravenport),
            ESCROW,
            _placeOrderData(order, _noSlot(), _slot(auth, wrapped), listing, ESCROW),
            Ravenport.ErrBadAuth.selector
        );
        Placed memory p =
            _place("placeOrder with unwrapped signature, wallet deployed", order, _slot(auth, inner), listing);
        assertEq(p.contractorOwner, wallet, "contractorOwner");
        _writeScenario(
            "wallet_csw_counterfactual",
            "Ravenport rejects ERC-6492 signatures; deploying the wallet first and sending the inner signature works"
        );
    }

    function test_Erc6492VariantAcceptsCounterfactualWallet() public {
        Ravenport variant = _deployVariant(new Erc6492Deployer());
        (address owner, uint256 key) = makeAddrAndKey("cfOwner");
        (address wallet, bytes memory factoryCall) = _counterfactualCsw(owner);
        uint256 agentId = _registerFor(wallet);
        CswSigner memory s = CswSigner(variant, wallet, key, factoryCall, agentId);

        _txOk(
            "variant placeOrder with ERC-6492 signature, deploys wallet",
            buyer,
            address(variant),
            ESCROW,
            _variantPlaceData(s, "first order", true)
        );
        assertGt(wallet.code.length, 0, "wallet deployed as a side effect");
        _txOk(
            "variant placeOrder with ERC-6492 signature, wallet already deployed",
            buyer,
            address(variant),
            ESCROW,
            _variantPlaceData(s, "second order", true)
        );
        _txOk(
            "variant placeOrder with plain ERC-1271 signature",
            buyer,
            address(variant),
            ESCROW,
            _variantPlaceData(s, "third order", false)
        );
        _writeScenario(
            "wallet_csw_6492_variant",
            "test-only Ravenport variant with an isolated 6492 deployer accepts a counterfactual Coinbase Smart Wallet"
        );
    }

    function test_NaiveErc6492LetsHookTokenApprovalsBeSpent() public {
        Ravenport naive = _deployVariant(Erc6492Deployer(address(0)));
        Ravenport isolated = _deployVariant(new Erc6492Deployer());
        HookToken hook = new HookToken();
        HookAttacker thief = new HookAttacker();
        address victim = makeAddr("victim");
        address attacker = makeAddr("attacker");
        hook.mint(victim, 100e18);
        deal(USDC, victim, 100e6);
        vm.startPrank(victim);
        hook.approve(address(naive), 100e18);
        hook.approve(address(isolated), 100e18);
        IERC20(USDC).approve(address(naive), 100e6);
        vm.stopPrank();
        uint256 agentId = _registerFor(thief.signerAddress());

        _txReverts(
            "naive variant, plain ERC-20 (USDC) as 6492 factory",
            attacker,
            address(naive),
            0,
            _theftData(agentId, USDC, abi.encodeCall(IERC20.transferFrom, (victim, address(thief), 100e6))),
            Ravenport.ErrBadAuth.selector
        );
        bytes memory stealHook =
            _theftData(agentId, address(hook), abi.encodeCall(IERC20.transferFrom, (victim, address(thief), 100e18)));
        (bool ok,) = _tx("isolated variant, hook token as 6492 factory", attacker, address(isolated), 0, stealHook);
        assertFalse(ok, "isolated deployer has no allowance");
        assertEq(IERC20(USDC).balanceOf(victim), 100e6, "USDC kept");
        assertEq(hook.balanceOf(victim), 100e18, "hook token kept");

        _txOk("naive variant, hook token as 6492 factory", attacker, address(naive), 0, stealHook);
        assertEq(hook.balanceOf(victim), 0, "victim drained");
        assertEq(hook.balanceOf(address(thief)), 100e18, "thief paid");
        _nonGasCost("victimLossTokenUnits", 100e18);
        _writeScenario(
            "wallet_6492_naive_exploit",
            "a 6492 factory call made from the proxy spends users' approvals to it when the token calls back"
        );
    }

    // ---- EIP-7702 delegated EOA as owner ----

    function test_Eip7702DelegatedOwnerIsCheckedWithErc1271() public {
        (address owner, uint256 key) = makeAddrAndKey("delegatedOwner");
        uint256 agentId = _register(owner);
        (Ravenport.OrderParams memory order, Ravenport.ListingRef memory listing) = _sellerOrder();
        Ravenport.AgentSlot memory slot = _eoaSlot(key, CONTRACTOR, agentId, buyer, order, listing);

        vm.etch(owner, abi.encodePacked(hex"ef0100", address(new BatchDelegate())));
        _txReverts(
            "placeOrder, owner delegated to a contract without ERC-1271",
            buyer,
            address(ravenport),
            ESCROW,
            _placeOrderData(order, _noSlot(), slot, listing, ESCROW),
            Ravenport.ErrBadAuth.selector
        );

        vm.etch(owner, abi.encodePacked(hex"ef0100", address(new SelfSigningDelegate())));
        Placed memory p =
            _place("placeOrder, owner delegated to a self-signing ERC-1271 delegate", order, slot, listing);
        assertEq(p.contractorOwner, owner, "contractorOwner");
        _writeScenario(
            "wallet_eip7702_owner",
            "an EIP-7702 delegated owner's ECDSA signature passes only if its delegate implements ERC-1271"
        );
    }

    // ---- helpers ----

    struct CswSigner {
        Ravenport variant;
        address wallet;
        uint256 key;
        bytes factoryCall;
        uint256 agentId;
    }

    function _variantPlaceData(CswSigner memory s, string memory nonce, bool wrap)
        internal
        view
        returns (bytes memory)
    {
        (Ravenport.OrderParams memory order, Ravenport.ListingRef memory listing) = _sellerOrder();
        Ravenport.AgentOrderAuth memory auth = _auth(CONTRACTOR, s.agentId, buyer, order, listing);
        auth.nonce = keccak256(bytes(nonce));
        bytes memory signature = WalletKit.cswSignature(s.wallet, s.key, _digest(auth, address(s.variant)));
        if (wrap) signature = WalletKit.erc6492Wrap(CSW_FACTORY, s.factoryCall, signature);
        return _placeOrderData(order, _noSlot(), _slot(auth, signature), listing, ESCROW);
    }

    struct SmartPair {
        address csw;
        uint256 cswKey;
        uint256 buyerAgent;
        address safe;
        uint256[] signers;
        uint256 sellerAgent;
    }

    function _smartPlaceData(SmartPair memory w) internal view returns (bytes memory) {
        Ravenport.OrderParams memory order = _order(w.safe, address(0));
        Ravenport.ListingRef memory listing = _listing(SERVICE);
        Ravenport.AgentSlot memory buyerSlot =
            _cswSlot(w.csw, w.cswKey, _auth(CLIENT, w.buyerAgent, w.csw, order, listing));
        Ravenport.AgentSlot memory sellerSlot =
            _safeSlot(w.safe, w.signers, _auth(CONTRACTOR, w.sellerAgent, w.csw, order, listing));
        return _placeOrderData(order, buyerSlot, sellerSlot, listing, ESCROW);
    }

    function _cswSlot(address wallet, uint256 key, Ravenport.AgentOrderAuth memory auth)
        internal
        view
        returns (Ravenport.AgentSlot memory)
    {
        return _slot(auth, WalletKit.cswSignature(wallet, key, _digest(auth)));
    }

    function _safeSlot(address safe, uint256[] memory signers, Ravenport.AgentOrderAuth memory auth)
        internal
        view
        returns (Ravenport.AgentSlot memory)
    {
        return _slot(auth, WalletKit.safeSignatures(signers, WalletKit.safeMessageHash(safe, _digest(auth))));
    }

    function _sellerOrder() internal view returns (Ravenport.OrderParams memory, Ravenport.ListingRef memory) {
        return (_order(sellerWallet, address(0)), _listing(SERVICE));
    }

    function _place(
        string memory step,
        Ravenport.OrderParams memory order,
        Ravenport.AgentSlot memory sellerSlot,
        Ravenport.ListingRef memory listing
    ) internal returns (Placed memory) {
        vm.recordLogs();
        _txOk(step, buyer, address(ravenport), ESCROW, _placeOrderData(order, _noSlot(), sellerSlot, listing, ESCROW));
        return _placed(vm.getRecordedLogs());
    }

    function _createCsw(address owner, uint256 nonce) internal returns (address) {
        bytes memory ret = _txOk(
            "Coinbase Smart Wallet createAccount",
            owner,
            CSW_FACTORY,
            0,
            abi.encodeCall(ICoinbaseSmartWalletFactory.createAccount, (WalletKit.cswOwners(owner), nonce))
        );
        return abi.decode(ret, (address));
    }

    function _counterfactualCsw(address owner) internal view returns (address wallet, bytes memory factoryCall) {
        bytes[] memory owners = WalletKit.cswOwners(owner);
        wallet = ICoinbaseSmartWalletFactory(CSW_FACTORY).getAddress(owners, 0);
        factoryCall = abi.encodeCall(ICoinbaseSmartWalletFactory.createAccount, (owners, 0));
        assertEq(wallet.code.length, 0, "counterfactual");
    }

    function _cswCall(address target, uint256 value, bytes memory data) internal pure returns (bytes memory) {
        return abi.encodeCall(ICoinbaseSmartWallet.execute, (target, value, data));
    }

    function _cswRegister(address owner, address wallet) internal returns (uint256) {
        bytes memory register =
            abi.encodeCall(REGISTRY.register, ("https://agent.example/.well-known/registration.json"));
        vm.recordLogs();
        _txOk("register via Coinbase Smart Wallet", owner, wallet, 0, _cswCall(address(REGISTRY), 0, register));
        return _mintedAgent(vm.getRecordedLogs(), wallet);
    }

    function _createSafe(uint256 threshold, uint256 n) internal returns (address safe, uint256[] memory keys) {
        address[] memory owners = new address[](n);
        keys = new uint256[](n);
        for (uint256 i; i < n; ++i) {
            (owners[i], keys[i]) = makeAddrAndKey(string.concat("safeOwner", vm.toString(i)));
        }
        bytes memory ret = _txOk(
            "Safe createProxyWithNonce",
            owners[0],
            SAFE_PROXY_FACTORY,
            0,
            abi.encodeCall(
                ISafeProxyFactory.createProxyWithNonce,
                (SAFE_L2_SINGLETON, WalletKit.safeInitializer(owners, threshold), 0)
            )
        );
        safe = abi.decode(ret, (address));
    }

    function _safeCall(string memory step, address safe, uint256[] memory keys, bytes memory data) internal {
        bytes memory exec = WalletKit.safeExecData(safe, keys, address(nesp), 0, data);
        _txOk(step, vm.addr(keys[0]), safe, 0, exec);
    }

    function _safeRegister(address safe, uint256[] memory keys) internal returns (uint256) {
        uint256[] memory signers = new uint256[](2);
        (signers[0], signers[1]) = (keys[0], keys[1]);
        bytes memory register =
            abi.encodeCall(REGISTRY.register, ("https://agent.example/.well-known/registration.json"));
        vm.recordLogs();
        _txOk(
            "register via Safe",
            vm.addr(keys[0]),
            safe,
            0,
            WalletKit.safeExecData(safe, signers, address(REGISTRY), 0, register)
        );
        return _mintedAgent(vm.getRecordedLogs(), safe);
    }

    /// @dev Registers from a throwaway EOA and transfers the agent to `owner`, which may have no code.
    function _registerFor(address owner) internal returns (uint256 agentId) {
        address minter = makeAddr("minter");
        agentId = _register(minter);
        vm.prank(minter);
        REGISTRY.transferFrom(minter, owner, agentId);
        assertEq(REGISTRY.ownerOf(agentId), owner, "owner");
    }

    function _mintedAgent(Vm.Log[] memory logs, address to) internal pure returns (uint256) {
        bytes32 transfer = keccak256("Transfer(address,address,uint256)");
        for (uint256 i; i < logs.length; ++i) {
            if (
                logs[i].emitter == address(REGISTRY) && logs[i].topics[0] == transfer && logs[i].topics[1] == bytes32(0)
                    && address(uint160(uint256(logs[i].topics[2]))) == to
            ) return uint256(logs[i].topics[3]);
        }
        revert("no mint");
    }

    function _deployVariant(Erc6492Deployer deployer) internal returns (Ravenport) {
        ERC1967Proxy proxy = new ERC1967Proxy(
            address(new RavenportErc6492(deployer)),
            abi.encodeCall(RavenportErc6492.initialize, (address(nesp), address(timelock)))
        );
        return Ravenport(address(proxy));
    }

    /// @dev placeOrder calldata whose client slot carries a 6492 "signature" with an arbitrary factory call.
    function _theftData(uint256 agentId, address factory, bytes memory factoryCall) internal returns (bytes memory) {
        Ravenport.AgentSlot memory slot = Ravenport.AgentSlot({
            identityRegistry: address(REGISTRY),
            agentId: agentId,
            nonce: keccak256("theft"),
            signature: WalletKit.erc6492Wrap(factory, factoryCall, "")
        });
        return _placeOrderData(_order(makeAddr("attackerSeller"), address(0)), slot, _noSlot(), _listing(DEMAND), 0);
    }
}
