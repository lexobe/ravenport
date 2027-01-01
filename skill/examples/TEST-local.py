"""An offline local digest and review. No network, payment, keys, or account access."""

from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time


def main():
    with tempfile.TemporaryDirectory(prefix="TEST-notes-") as scratch:
        root = Path(scratch).resolve()
        config = root / "reader.json"
        config.write_text(
            json.dumps(
                dict(
                    protocol=36,
                    local=True,
                    offlineRecords=True,
                    chainId=31337,
                    stateDir=str(root / "state"),
                    proxy="0x" + "12" * 20,
                    nesp="0x" + "34" * 20,
                )
            )
        )

        def run(*args, request=None):
            cmd = [
                sys.executable,
                "-IB",
                "-m",
                "ravenport",
                "--config",
                str(config),
                *args,
            ]
            proc = subprocess.run(
                cmd,
                cwd=root,
                input=json.dumps(request).encode() if request else b"",
                capture_output=True,
                timeout=10,
                env=dict(os.environ, HOME=str(root)),
            )
            result = json.loads(proc.stdout)
            if proc.returncode:
                raise ValueError(result["error"])
            return result

        expires = int(time.time()) + 180
        fields = dict(
            orderId=17,
            expiresAt=expires,
            evidenceDigest="0x"
            + hashlib.sha256(b"TEST synthetic delivery").hexdigest(),
        )
        plans = [
            run("plan", "deliver", request=dict(fields, requestId="TEST-report")),
            run(
                "plan",
                "review",
                request=dict(fields, requestId="TEST-check", decision="revise"),
            ),
        ]
        refs = [p["planRef"] for p in plans]
        # This explicit sample decision covers only these two disposable notes.
        approval = root / "local-consent.json"
        approval.write_text(
            json.dumps(dict(approved=True, expiresAt=expires, planRefs=refs))
        )
        for ref in refs:
            result = run("execute", ref, "--approval", str(approval))
            if result["sent"] or result["state"] != "local":
                raise ValueError("Expected local notes only")
        result = run("status", "--request", "TEST-check")
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
