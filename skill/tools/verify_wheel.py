"""Verify the exact candidate file set and source correspondence, without importing it."""

import base64
import configparser
import csv
import email
import hashlib
import io
import stat
import sys
import tomllib
import zipfile
from pathlib import Path


def need(ok, why):
    if not ok:
        raise SystemExit("Wheel rejected: " + why)


def check(path, root):
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    dist = project["name"] + "-" + project["version"] + ".dist-info/"
    data = root / "src"
    inputs = {
        f.relative_to(data).as_posix(): f
        for f in (data / "ravenport").rglob("*")
        if f.is_file() and f.suffix in {".py", ".json", ".md"}
    }
    for file in [root / "NOTICE.md", *(root / "LICENSES").glob("*.txt")]:
        inputs[dist + "licenses/" + file.relative_to(root).as_posix()] = file
    docs = Path("share/doc/ravenport")
    docs_prefix = dist.replace(".dist-info/", ".data/data/")
    guides = [
        "README.md",
        "SKILL.md",
        "READ-36.md",
        "AUDIT.md",
        "BUILD-OWS.md",
        "EXECUTION.md",
        "NOTICE.md",
    ]
    for rel in [
        *map(Path, guides),
        Path("LICENSES/MIT.txt"),
        Path("LICENSES/CC0-1.0.txt"),
        Path("examples/TEST-local.py"),
        Path("examples/TEST-find.md"),
        Path("examples/TEST-route.json"),
        Path("examples/TEST-snapshot.json"),
        Path("examples/TEST-inspect.json"),
        Path("examples/TEST-archive/TEST-profile.json"),
    ]:
        inputs[docs_prefix + (docs / rel).as_posix()] = root / rel
    known = set(inputs) | {
        dist + x
        for x in ("METADATA", "WHEEL", "top_level.txt", "entry_points.txt", "RECORD")
    }
    with zipfile.ZipFile(path) as wheel:
        names = wheel.namelist()
        need(
            set(names) == known and len(names) == len(set(x.casefold() for x in names)),
            "unexpected, missing or duplicate members",
        )
        for name, src in inputs.items():
            need(
                not src.is_symlink() and wheel.read(name) == src.read_bytes(),
                "source mismatch " + name,
            )
        rows = list(csv.reader(io.StringIO(wheel.read(dist + "RECORD").decode())))
        need(
            len(rows) == len(names) and {r[0] for r in rows} == known,
            "RECORD membership",
        )
        for name, digest, size in rows:
            need(not stat.S_ISLNK(wheel.getinfo(name).external_attr >> 16), "symlink")
            if name == dist + "RECORD":
                need(not size and not digest, "self hash")
                continue
            content = wheel.read(name)
            actual = (
                base64.urlsafe_b64encode(hashlib.sha256(content).digest())
                .rstrip(b"=")
                .decode()
            )
            need(
                digest == "sha256=" + actual and size == str(len(content)),
                "bad digest " + name,
            )
        config = configparser.ConfigParser()
        config.read_string(wheel.read(dist + "entry_points.txt").decode())
        need(
            config.sections() == ["console_scripts"]
            and dict(config["console_scripts"]) == {"ravenport": "ravenport.cli:main"},
            "entry point",
        )
        need(wheel.read(dist + "top_level.txt").strip() == b"ravenport", "package root")
        metadata = email.message_from_bytes(wheel.read(dist + "METADATA"))
        need(
            metadata.get_payload(decode=True) == (root / "PACKAGE.md").read_bytes(),
            "metadata guide",
        )
        need(
            metadata["Name"] == project["name"]
            and metadata["Version"] == project["version"],
            "version",
        )
        need(
            sorted(metadata.get_all("Requires-Dist"))
            == sorted(project["dependencies"]),
            "runtime dependencies",
        )
    print(
        f"{len(names)} members, {len(inputs)} exact source files, sha256 {hashlib.sha256(path.read_bytes()).hexdigest()}"
    )


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Provide one wheel path")
    check(Path(sys.argv[1]), Path(__file__).resolve().parents[1])
