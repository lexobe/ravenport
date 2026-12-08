import pytest

from chainenv import Env, build, nesp_commit
from rpcproxy import Proxy


def pytest_report_header(config):
    commit = nesp_commit()
    if commit is None:
        return "NESP: .nesp/NESPCore.json missing, every chain test skips (not a real-NESP result)"
    return f"NESP: real NESPCore built from commit {commit}"


@pytest.fixture(scope="session")
def built():
    if nesp_commit() is None:
        pytest.skip("real NESPCore missing: run script/build-nesp.sh <nesp checkout> <commit>")
    build()


@pytest.fixture
def env(built, tmp_path):
    e = Env(tmp_path)
    yield e
    e.close()


@pytest.fixture
def proxy(env):
    p = Proxy(env.url)
    yield p
    p.close()
