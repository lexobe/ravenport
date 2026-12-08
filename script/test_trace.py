"""Self-test for script/trace.py: python3 script/test_trace.py"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trace as t  # noqa: E402

SPEC = """# Spec

文中 MUST、MUST NOT、SHOULD、MAY 按 RFC 2119 解释。

## 1. Rules

- 调用者 MUST 是 owner，否则回滚 `ErrNotOwner`。
- 每次升级 MUST 保持：
  - 已有存储的含义；
  - `version` 递增。
"""

MAP = """
["spec/1/must-owner-errnotowner"]
evidence = [{ ref = "test/A.t.sol:test_RevertWhen_NotOwner", strength = "full" }]

["spec/1/must-03c74e"]
status = "missing"

["spec/1/must-version"]
evidence = [{ ref = "exp/blind-impl:x.json#y", strength = "partial", gap = "only in CI mode" }]
"""

IN_REPO_MAP = MAP.replace(
    '{ ref = "exp/blind-impl:x.json#y", strength = "partial", gap = "only in CI mode" }',
    '{ ref = "cli/tests/test_c.py:test_VersionRises", strength = "partial", gap = "one case" },\n'
    '  { ref = "indexer/results.json#/mutations/role_unchecked", strength = "full" },',
)


class TraceTest(unittest.TestCase):
    def run_trace(self, spec=SPEC, mapping=MAP):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for rel in t.DOCS:
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text("# Sub\n")
            (root / "SPEC.md").write_text(spec)
            (root / "test").mkdir()
            (root / "test/A.t.sol").write_text("function test_RevertWhen_NotOwner() public {}\n")
            (root / "cli/tests").mkdir(parents=True)
            (root / "cli/tests/test_c.py").write_text("def test_VersionRises():\n    pass\n")
            (root / "indexer").mkdir()
            (root / "indexer/results.json").write_text('{"mutations": {"role_unchecked": {"caught": true}}}')
            (root / "script").mkdir()
            (root / "script/trace.toml").write_text(mapping)
            return t.run(root, in_repo_only=True)

    def test_mapped_spec_passes_and_list_items_inherit_the_keyword(self):
        report = self.run_trace()
        self.assertEqual(report["errors"], [])
        self.assertEqual([s["id"] for s in report["statements"]][1:], ["spec/1/must-03c74e", "spec/1/must-version"])
        self.assertEqual(report["counts"]["byStatus"]["missing"], 1)

    def test_ids_do_not_depend_on_line_numbers(self):
        self.assertEqual(self.run_trace(spec=SPEC.replace("## 1.", "\n\n## 1."))["errors"], [])

    def test_fails_when_a_test_does_not_exist(self):
        errors = self.run_trace(mapping=MAP.replace("test_RevertWhen_NotOwner", "test_Gone"))["errors"]
        expected = "spec/1/must-owner-errnotowner: test/A.t.sol:test_Gone: test/A.t.sol defines no test_Gone"
        self.assertEqual(errors, [expected])

    def test_fails_when_a_statement_has_no_entry(self):
        errors = self.run_trace(spec=SPEC + "- 调用者 SHOULD 先读文档。\n")["errors"]
        self.assertEqual(len(errors), 1)
        self.assertIn("no map entry", errors[0])

    def test_in_repo_python_and_json_refs_resolve(self):
        report = self.run_trace(mapping=IN_REPO_MAP)
        self.assertEqual(report["errors"], [])
        statement = next(s for s in report["statements"] if s["id"] == "spec/1/must-version")
        self.assertEqual([e["resolved"] for e in statement["evidence"]], [True, True])
        self.assertEqual(statement["status"], "backed")

    def test_fails_when_an_in_repo_python_test_is_gone(self):
        errors = self.run_trace(mapping=IN_REPO_MAP.replace("test_VersionRises", "test_Gone"))["errors"]
        expected = "spec/1/must-version: cli/tests/test_c.py:test_Gone: cli/tests/test_c.py defines no test_Gone"
        self.assertEqual(errors, [expected])

    def test_fails_when_an_in_repo_json_claim_is_gone(self):
        errors = self.run_trace(mapping=IN_REPO_MAP.replace("role_unchecked", "gone"))["errors"]
        expected = ("spec/1/must-version: indexer/results.json#/mutations/gone: "
                    "indexer/results.json has no claim '/mutations/gone'")
        self.assertEqual(errors, [expected])

    def test_fails_when_an_entry_points_to_a_removed_statement(self):
        errors = self.run_trace(spec=SPEC.replace("  - `version` 递增。\n", ""))["errors"]
        self.assertEqual(errors, ["spec/1/must-version: map entry points to a statement that no longer exists"])


if __name__ == "__main__":
    unittest.main()
