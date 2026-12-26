import tempfile
import unittest
from pathlib import Path

from sciric.contracts import (
    SCHEMA, artifact_ref, host_capabilities, module_manifest, task_request, task_result,
)
from sciric.registry import Registry, discover

REQUEST = dict(schema=SCHEMA, id="task", goal="Review report", module=None,
               capability="review", inputs=[], acceptance=["consistent"], permissions=[], limits={})
MANIFEST = dict(schema=SCHEMA, id="mod", version="1.0.0", capabilities=["review"],
                entrypoints={"review":"mod:review"}, dependencies=[], visibility="local", host_requires=[])


class ContractsTest(unittest.TestCase):
    def test_all_contracts(self):
        artifact = dict(schema=SCHEMA, id="fig", kind="chart", path="fig.png", sha256="a" * 64,
                        version="1.0.0", source="synthetic data", visibility="local")
        host = dict(schema=SCHEMA, host="codex-cli", topics=False, tools=True,
                    model_selection=False, install=False, usage=False, workers=False, limits=[])
        result = dict(schema=SCHEMA, id="task", status="routed", outputs=[artifact],
                      evidence=[], open_findings=[], usage={"tokens": None}, resume=None)
        checks = [(artifact_ref, artifact), (host_capabilities, host), (module_manifest, MANIFEST),
                  (task_request, REQUEST), (task_result, result)]
        for check, sample in checks:
            with self.subTest(contract=check.__name__):
                self.assertEqual(check(sample), sample)
                with self.assertRaises(ValueError):
                    check(dict(sample, schema="2.0"))
                with self.assertRaises(ValueError):
                    check(dict(sample, extra="unexpected"))

    def test_direct_route_and_duplicates(self):
        other = dict(MANIFEST, id="other")
        registry = Registry([MANIFEST, other])
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            registry.route(REQUEST, set(), {"mod", "other"})
        selected = registry.route(dict(REQUEST,module="mod"), set(), {"mod", "other"})
        self.assertEqual(selected[1], "mod:review")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            Registry([MANIFEST, MANIFEST])
        with self.assertRaisesRegex(ValueError, "cycle"):
            Registry([dict(MANIFEST, dependencies=["mod"])])

    def test_root_and_nested_discovery(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "plugin.json").write_text('{"name":"root","version":"1.0.0"}')
            child = root / "plugins/nested/.codex-plugin"
            child.mkdir(parents=True)
            manifest = child / "plugin.json"
            manifest.write_text('{"name":"nested","version":"1.0.0"}')
            self.assertEqual(set(discover(root)), {"root", "nested"})
            manifest.write_text('{"name":"root","version":"1.0.0"}')
            with self.assertRaisesRegex(ValueError, "duplicate"):
                discover(root)

    def test_dependency_host_requirements_and_manifest_ownership(self):
        child = dict(MANIFEST, id="child", host_requires=["workers"])
        parent = dict(MANIFEST, id="parent", dependencies=["child"],
                      entrypoints={"review":"parent:review"})
        registry = Registry([parent, child])
        parent["entrypoints"]["review"] = 42
        request = dict(REQUEST, module="parent")
        with self.assertRaises(ValueError):
            registry.route(request, set(), {"parent", "child"})
        manifest, entrypoint = registry.route(request, {"workers"}, {"parent", "child"})
        self.assertEqual(entrypoint, "parent:review")
        manifest["entrypoints"]["review"] = 42
        self.assertEqual(registry.route(request, {"workers"}, {"parent", "child"})[1], entrypoint)

    def test_numeric_prerelease_does_not_allow_leading_zero(self):
        from sciric.contracts import version
        self.assertFalse(version("1.0.0-01"))
        self.assertTrue(version("1.0.0-rc.0+01"))

    def test_supporting_plugin_tree_must_match_pin(self):
        from hashlib import sha256
        from sciric.codex import Codex
        from sciric.contracts import digest
        with tempfile.TemporaryDirectory() as folder:
            host = Codex(folder)
            root = Path(folder) / "plugins/cache/local/cee/1.0.0"
            root.mkdir(parents=True)
            tool = root / "support.py"
            tool.write_text("expected")
            tree = sha256(f"support.py\0{digest(tool)}\n".encode()).hexdigest()
            host.lock = {"cee": {"plugin": "cee", "version": "1.0.0", "installed_tree_sha256": tree}}
            host.config = {"plugins": {"cee@local": {"enabled": True}}}
            host.verify_tree("cee")
            tool.write_text("drifted")
            with self.assertRaisesRegex(ValueError, "native plugin tree differs"):
                host.verify_tree("cee")
