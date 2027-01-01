"""Optional OWS discovery. No wallet selection, signing, RPC or forwarding of user arguments."""

import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
from .market.listings import require
from .profiles import OFFICIAL, PIPE_PINS, describe
from .wallet import _CLI as _CLI

VERSION = ("--version",)
HELP = ("sign", "--help")
TX = ("sign", "tx", "--help")
SEND = ("sign", "send-tx", "--help")
AUTH = ("sign", "authorization", "--help")


def _identity(path):
    require(
        path.is_absolute() and path.resolve(strict=True) == path,
        "Choose the canonical absolute path to a reviewed binary",
    )
    for entry in path.parents:
        st = entry.stat()
        require(
            not st.st_mode & 0o022 or st.st_mode & stat.S_ISVTX,
            "Executable has an untrusted directory",
        )
    st = path.lstat()
    require(
        stat.S_ISREG(st.st_mode)
        and not st.st_mode & 0o6022
        and st.st_uid in (0, os.getuid())
        and os.access(path, os.X_OK),
        "Choose a trusted executable, not a link or writable shared file",
    )
    with open(
        path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW)
    ) as stream:
        require(os.path.samestat(st, os.fstat(stream.fileno())), "Binary changed")
        fingerprint = hashlib.file_digest(stream, "sha256").hexdigest()
    require(
        fingerprint in PIPE_PINS or fingerprint == OFFICIAL,
        "Unknown OWS binary. Nothing was started",
    )
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, fingerprint


def probe(value):
    path = Path(value)
    identity = _identity(path)

    def help_only(args):
        require(
            args in (VERSION, HELP, TX, SEND, AUTH),
            "Only fixed help queries are supported",
        )
        with tempfile.TemporaryDirectory(prefix="TEST-ows-info-") as home:
            env = {
                key: home
                for key in (
                    "HOME",
                    "TMPDIR",
                    "XDG_CONFIG_HOME",
                    "XDG_CACHE_HOME",
                    "XDG_DATA_HOME",
                    "XDG_STATE_HOME",
                )
            }
            env.update(PATH="", LC_ALL="C", NO_COLOR="1")
            require(_identity(path) == identity, "Binary changed")
            output = subprocess.run(
                [str(path), *args],
                cwd=home,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                timeout=5,
                check=False,
                shell=False,
            )
            require(
                output.returncode == 0 and _identity(path) == identity,
                "OWS help probe failed",
            )
            return output.stdout.decode("utf-8", "strict")

    version = help_only(VERSION).strip()
    require(
        re.fullmatch(r"ows 1\.4\.6(?: \([0-9a-f]+\))?", version),
        "Unexpected OWS version",
    )
    commands = help_only(HELP)
    has_auth = bool(re.search(r"(?m)^\s*authorization\s+", commands))
    tx, send = help_only(TX), help_only(SEND)
    pipe = all("piped hex" in x and "--tx" in x for x in (tx, send))
    if has_auth:
        text = help_only(AUTH)
        require(
            all(x in text for x in ("--chain", "--address", "--nonce", "--wallet")),
            "Incomplete authorization help",
        )
    profile = describe(dict(providerSha256=identity[-1]))
    require(
        has_auth == profile["authorization7702"] and pipe == profile["pipe"],
        "Help and capability catalogue disagree",
    )
    profile.update(
        source="explicit executable hash and isolated help",
        versionOutput=version,
        helpOnly=True,
        helpAdvertisesAuthorization=has_auth,
        helpAdvertisesPipe=pipe,
        transactionTested=False,
        signingEnabled=False,
    )
    return profile
