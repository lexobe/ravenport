// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { RavenportTestBase, Ravenport } from "./RavenportTestBase.sol";
import { MockNESP } from "./mocks/MockNESP.sol";
import { MockERC1271Wallet } from "./mocks/MockERC1271Wallet.sol";
import { RealNesp } from "./helpers/RealNesp.sol";

/// Gas of each registerOrder and bindContractor shape, read with vm.lastCallGas() after the measured call.
/// Each test sets up its order (and its registration, for a bind), then measures from that same state:
///  - `cold`: after vm.cool on every contract the call touches (proxy, implementation, NESP, registry, ERC-1271
///    owner), so every account and slot is cold, as in a transaction of its own;
///  - `batched` (registerOrder only): with NESP and the order still warm from createOrder earlier in the same
///    transaction and everything else cooled, as when a client wallet creates and registers in one transaction.
///    A contractor wallet that binds and accepts in one transaction binds first, so its bind costs `cold`.
/// `intrinsic` is 21000 plus 4 per zero and 16 per non-zero calldata byte (cancun). What lastCallGas reports depends
/// on forge's isolation, so experiments/two-step/gas.sh runs this twice:
///  - FOUNDRY_ISOLATE=false: the test is one transaction, and both numbers are the call frame's gas;
///  - FOUNDRY_ISOLATE=true (forge 1.10's default): each call is its own transaction and `cold` is its gasUsed, which
///    must equal the other run's `cold` + `intrinsic`; gas.sh checks this.
/// Gas is deterministic here: the same inputs give the same numbers on every run.
contract GasTest is RavenportTestBase {
    string internal constant URI = "ipfs://bafybeigdyrzt5sfp7udm7hu76uh7y26nf3efuylqabf3oclgtqy55fbzdi/listing.json";
    bytes32 internal constant IMPLEMENTATION_SLOT = 0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc;

    Ravenport.ListingRef internal service;
    Ravenport.ListingRef internal demand;
    address internal extraCold;

    function setUp() public override {
        super.setUp();
        service = Ravenport.ListingRef(SERVICE, URI, keccak256("listing bytes"));
        demand = Ravenport.ListingRef(DEMAND, URI, keccak256("listing bytes"));
    }

    function _nespLabel() internal pure virtual returns (string memory) {
        return "mock";
    }

    function _call(address from, bytes memory data) internal returns (uint256) {
        vm.prank(from);
        (bool ok,) = address(ravenport).call(data);
        assertTrue(ok, "measured call reverted");
        assertEq(vm.lastCallGas().gasRefunded, 0, "a refund would change the transaction gas");
        return vm.lastCallGas().gasTotalUsed;
    }

    function _coolAllButNesp() internal {
        // vm.load warms the slot it reads, so read the implementation before cooling the proxy.
        address implementation = address(uint160(uint256(vm.load(address(ravenport), IMPLEMENTATION_SLOT))));
        vm.cool(address(ravenport));
        vm.cool(implementation);
        vm.cool(address(registry));
        if (extraCold != address(0)) vm.cool(extraCold);
    }

    function _measureRegister(string memory name, bytes memory data) internal {
        uint256 snapshot = vm.snapshotState();
        _coolAllButNesp();
        uint256 batched = _call(client, data);
        vm.revertToState(snapshot);
        _write(name, vm.toString(batched), _cold(client, data), _intrinsic(data));
    }

    function _measureBind(string memory name, bytes memory data) internal {
        _write(name, "null", _cold(contractor, data), _intrinsic(data));
    }

    function _cold(address from, bytes memory data) internal returns (uint256) {
        _coolAllButNesp();
        vm.cool(address(nesp));
        return _call(from, data);
    }

    function _intrinsic(bytes memory data) internal pure returns (uint256 gas) {
        gas = 21_000;
        for (uint256 i; i < data.length; ++i) {
            gas += data[i] == 0 ? 4 : 16;
        }
    }

    function _write(string memory name, string memory batched, uint256 cold, uint256 intrinsic) internal {
        string memory line = string.concat("{\"nesp\":\"", _nespLabel(), "\",\"case\":\"", name, "\"");
        line = string.concat(line, ",\"batched\":", batched, ",\"cold\":", vm.toString(cold));
        line = string.concat(line, ",\"intrinsic\":", vm.toString(intrinsic), "}");
        vm.createDir("cache/two-step-gas", true);
        vm.writeLine(string.concat("cache/two-step-gas/", vm.envOr("GAS_MODE", string("adhoc")), ".jsonl"), line);
    }

    function _registerCall(uint256 orderId, Ravenport.AgentSlot memory slot, Ravenport.ListingRef memory listing)
        internal
        view
        returns (bytes memory)
    {
        return abi.encodeCall(Ravenport.registerOrder, (address(nesp), orderId, slot, listing));
    }

    function _bindCall(uint256 orderId, Ravenport.AgentSlot memory slot) internal view returns (bytes memory) {
        return abi.encodeCall(Ravenport.bindContractor, (address(nesp), orderId, slot, service));
    }

    function test_gas_RegisterWithoutClientAgent() public {
        uint256 orderId = _createOrder();
        _measureRegister("registerOrder, no client agent", _registerCall(orderId, _noSlot(), service));
    }

    function test_gas_RegisterWithSelfOwnedClientAgent() public {
        uint256 orderId = _createOrder();
        registry.mint(client, 1);
        _measureRegister("registerOrder, client agent, self-call", _registerCall(orderId, _selfSlot(1), demand));
    }

    function test_gas_RegisterWithSignedClientAgent() public {
        uint256 orderId = _createOrder();
        _measureRegister(
            "registerOrder, client agent, EOA owner signature",
            _registerCall(orderId, _clientSlot(orderId, demand), demand)
        );
    }

    function test_gas_BindSelfCall() public {
        uint256 orderId = _createOrder();
        _register(orderId, _noSlot(), service);
        registry.mint(contractor, 2);
        _measureBind("bindContractor, self-call", _bindCall(orderId, _selfSlot(2)));
    }

    function test_gas_BindSignedByEoaOwner() public {
        uint256 orderId = _createOrder();
        _register(orderId, _noSlot(), service);
        _measureBind("bindContractor, EOA owner signature", _bindCall(orderId, _contractorSlot(orderId, service)));
    }

    function test_gas_BindSignedByErc1271Owner() public {
        uint256 orderId = _createOrder();
        _register(orderId, _noSlot(), service);
        (address signer, uint256 signerKey) = makeAddrAndKey("walletSigner");
        extraCold = address(new MockERC1271Wallet(signer));
        registry.mint(extraCold, 3);
        Ravenport.AgentSlot memory slot =
            _signedSlot(signerKey, _binding(CONTRACTOR, 3, orderId, contractor, service, CONTRACTOR_NONCE));
        _measureBind("bindContractor, ERC-1271 owner signature", _bindCall(orderId, slot));
    }
}

/// The same cases against the real NESPCore, whose getOrder reads more storage than MockNESP's. Skips without .nesp/.
contract GasOnRealNespTest is GasTest {
    function _deployNesp() internal override returns (MockNESP) {
        onRealNesp = true;
        return MockNESP(RealNesp.deployForSuite());
    }

    function _nespLabel() internal pure override returns (string memory) {
        return "NESPCore";
    }
}
