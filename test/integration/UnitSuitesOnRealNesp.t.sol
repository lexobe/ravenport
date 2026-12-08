// SPDX-License-Identifier: CC0-1.0
pragma solidity ^0.8.24;

import { MockNESP } from "../mocks/MockNESP.sol";
import { RealNesp } from "../helpers/RealNesp.sol";
import { RegisterOrderTest } from "../RegisterOrder.t.sol";
import { BindContractorTest } from "../BindContractor.t.sol";
import { AgentBindingAuthTest } from "../AgentBindingAuth.t.sol";
import { SignatureFormatTest } from "../SignatureFormat.t.sol";
import { UpgradeTest } from "../Upgrade.t.sol";

// Each unit suite again, with the real NESPCore in place of MockNESP. MockNESP and NESPCore share the public ABI the
// suites call (createOrder, createAndDeposit, acceptOrder, getOrder), so the cast only renames the type; onRealNesp
// sends a cancellation to NESPCore's own function, by name.

contract RegisterOrderOnRealNespTest is RegisterOrderTest {
    function _deployNesp() internal override returns (MockNESP) {
        onRealNesp = true;
        return MockNESP(RealNesp.deployForSuite());
    }
}

contract BindContractorOnRealNespTest is BindContractorTest {
    function _deployNesp() internal override returns (MockNESP) {
        onRealNesp = true;
        return MockNESP(RealNesp.deployForSuite());
    }
}

contract AgentBindingAuthOnRealNespTest is AgentBindingAuthTest {
    function _deployNesp() internal override returns (MockNESP) {
        onRealNesp = true;
        return MockNESP(RealNesp.deployForSuite());
    }
}

contract SignatureFormatOnRealNespTest is SignatureFormatTest {
    function _deployNesp() internal override returns (MockNESP) {
        onRealNesp = true;
        return MockNESP(RealNesp.deployForSuite());
    }
}

contract UpgradeOnRealNespTest is UpgradeTest {
    function _deployNesp() internal override returns (MockNESP) {
        onRealNesp = true;
        return MockNESP(RealNesp.deployForSuite());
    }
}
