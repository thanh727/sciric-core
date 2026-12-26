"""Exercise installation with real reproducible ZIP artifacts."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from sciric import VERSION
from sciric.contracts import SCHEMA, digest
from sciric import installer, native
from sciric.codex import configuration

REPO = Path(__file__).resolve().parents[1]


def launcher_revision(base, target, delta):
    with ZipFile(base) as original, ZipFile(target, "w") as update:
        payload = {name: original.read(name) for name in original.namelist()}
        payload["bin/sciric"] += delta
        manifest = json.loads(payload["release-manifest.json"])
        manifest["bin/sciric"] = sha256(payload["bin/sciric"]).hexdigest()
        payload["release-manifest.json"] = json.dumps(manifest).encode()
        for name, value in payload.items():
            update.writestr(name, value)


class InstallTest(unittest.TestCase):
    def test_loaded_release_is_rechecked_after_transition(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state = root / "state"
            initial, next_zip = root / "initial.zip", root / "next.zip"
            subprocess.run([sys.executable, str(REPO / "packaging/build.py"), str(initial)],
                           check=True, capture_output=True)
            launcher_revision(initial, next_zip, b"\n# Alternate release fixture\n")
            first, next_release = digest(initial), digest(next_zip)
            self.assertNotEqual(first, next_release)
            installer.install(initial, first, state, expect_active="none")
            with installer.locked(state / "runs"):
                with self.assertRaises(BlockingIOError):
                    installer.install(next_zip, next_release, state, expect_active=first)
            aliased = root / "aliased"
            aliased.mkdir()
            (aliased / "runs").symlink_to(aliased, target_is_directory=True)
            with self.assertRaises(OSError):
                installer.install(initial, first, aliased)
            request = root / "task.json"
            request.write_text(json.dumps(dict(schema=SCHEMA, id="fixture-task", goal="Check the test data",
                                              module="eb", capability="editorial-editor", inputs=[],
                                              acceptance=["Describe the data"], permissions=[], limits={})))
            ready = root / "loaded"
            child = """
import sys
from pathlib import Path
source, ready, request = sys.argv[1:]
sys.path.insert(0, source)
from sciric.cli import main
Path(ready).touch()
sys.stdin.read(1)
raise SystemExit(main(["run", request]))
"""
            env = os.environ | {"SCIRIC_STATE": str(state), "CODEX_HOME": str(root / "codex")}
            with subprocess.Popen([sys.executable, "-I", "-B", "-c", child,
                                   str(state / "releases" / first), str(ready), str(request)],
                                  cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) as process:
                try:
                    deadline = time.monotonic() + 10
                    while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(ready.exists(), "the old release did not finish loading")
                    with self.assertRaisesRegex(ValueError, "active SciRIC release changed"):
                        installer.install(next_zip, next_release, state, expect_active="none")
                    installer.install(next_zip, next_release, state, expect_active=first)
                    rollback = subprocess.run([str(state / "bin/sciric"), "rollback", "--expect-active",
                                               next_release, "--expect-previous", next_release],
                                              env=env, check=False, capture_output=True, text=True, timeout=15)
                    self.assertNotEqual(rollback.returncode, 0)
                    self.assertIn("rollback target changed", rollback.stderr)
                    self.assertEqual(installer.release_pointer(state)["active"], next_release)
                    _, error = process.communicate("x", timeout=15)
                    self.assertEqual(process.returncode, 1, error)
                    self.assertIn("SciRIC release changed", error)
                    self.assertFalse((state / "runs" / "fixture-task.json").exists())
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.communicate()

    def test_clean_install_update_rollback_and_failure_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            env = os.environ | {"SCIRIC_STATE":str(state),"CODEX_HOME":str(root / "empty-codex")}
            launcher = state / "bin/sciric"
            initial, second, corrupt = (root / name for name in ("first.zip", "second.zip", "corrupt.zip"))

            def run(*argv, succeeds=True):
                result = subprocess.run(argv, cwd=root, env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, succeeds, result.stderr)
                return result.stdout

            build = REPO / "packaging/build.py"
            run(sys.executable, str(build), str(initial))
            run(sys.executable, str(build), str(second))
            self.assertEqual(digest(initial), digest(second))
            run(sys.executable, str(initial), "install", "--skip-public-deps", "--sha256", digest(initial))
            self.assertEqual(run(str(launcher), "--version").strip(), VERSION)
            self.assertFalse(json.loads(run(str(launcher), "status"))["seb_client_enabled"])
            self.assertNotIn("seb", {row["id"] for row in json.loads(run(str(launcher), "modules"))})
            sentinel = state / "personal-skill.txt"
            sentinel.write_text("owner material")
            launcher_revision(initial, second, b"\n# Fixture launcher revision\n")
            run(str(launcher), "update", "--skip-public-deps", str(second), "--sha256", digest(second))
            self.assertEqual(json.loads((state / "release.json").read_text())["active"], digest(second))
            with ZipFile(initial) as original, ZipFile(corrupt, "w") as archive:
                for name in original.namelist():
                    archive.writestr(name, b"wrong" if name == "sciric/state.py" else original.read(name))
            pointer = (state / "release.json").read_bytes()
            run(str(launcher), "update", "--skip-public-deps", str(corrupt), "--sha256", digest(corrupt), succeeds=False)
            self.assertEqual(pointer, (state / "release.json").read_bytes())
            third = root / "interrupted.zip"
            launcher_revision(second, third, b"\n# Interrupted fixture revision\n")
            pending = digest(third)
            original_put = installer.put_json

            def interrupt(path, value):
                if value.get("active") == pending:
                    raise OSError("simulated interruption before active pointer commit")
                original_put(path, value)

            with patch.object(installer, "put_json", side_effect=interrupt):
                with self.assertRaisesRegex(OSError, "simulated interruption"):
                    installer.install(third, pending, state)
            journal = json.loads((state / "release.json").read_text())
            self.assertEqual(journal["active"], digest(second))
            self.assertEqual(journal["pending"], pending)
            self.assertIn("Interrupted fixture revision", launcher.read_text())
            run(str(launcher), "rollback")
            self.assertEqual(json.loads((state / "release.json").read_text())["active"], digest(initial))
            run(str(launcher), "uninstall")
            run(str(launcher), "--version", succeeds=False)
            run(str(launcher), "update", "--skip-public-deps", str(second), "--sha256", digest(second))
            self.assertEqual(run(str(launcher), "--version").strip(), VERSION)
            self.assertEqual(sentinel.read_text(), "owner material")


    def test_orphan_registration_does_not_bind_or_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home, state = root / "codex", root / "state"
            home.mkdir()
            config = home / "config.toml"
            before = '[plugins."editorial-board@sciric-unified-local"]\nenabled = true\n'
            config.write_text(before)
            archive = root / "release.zip"
            subprocess.run([sys.executable, str(REPO / "packaging/build.py"), str(archive)],
                           check=True, capture_output=True)
            with patch.object(native, "command") as command:
                with self.assertRaisesRegex(ValueError, "no owned marketplace"):
                    installer.install(archive, digest(archive), state, home)
                command.assert_not_called()
            self.assertFalse((state / "native-home.json").exists())
            self.assertFalse((state / "native-transition.json").exists())
            self.assertEqual(config.read_text(), before)

    @unittest.skipUnless(shutil.which("codex") and sys.platform == "darwin", "requires macOS Codex CLI")
    def test_bound_codex_lifecycle_and_failed_native_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            self.enterContext(patch.dict(os.environ, {"HOME": str(root)}))
            home, state = root / "codex", root / "state"
            home.mkdir()
            config = home / "config.toml"
            config.write_text('# owner setting\nproject_doc_max_bytes = 65536\n')
            hooks = home / "hooks.json"
            owner_hook = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/usr/bin/true"}]}]}}
            hooks.write_text(json.dumps(owner_hook))
            home_sessions = home / "sessions"
            home_sessions.mkdir()
            session = home_sessions / "owner.jsonl"
            session.write_text("owner session")
            initial, second = root / "first.zip", root / "second.zip"
            subprocess.run([sys.executable, str(REPO / "packaging/build.py"), str(initial)],
                           check=True, capture_output=True)
            launcher_revision(initial, second, b"\n# Native update fixture\n")
            first, next_release = digest(initial), digest(second)

            def marketplace():
                return configuration(home).get("marketplaces", {}).get(native.MARKET, {}).get("source")

            installed = installer.install(initial, first, state, home)
            original = marketplace()
            self.assertEqual(original, str(state / "releases" / first / "native"))
            self.assertEqual(installed["codex"]["lifecycle"]["managed"], ["cee", "cro"])
            registered = json.loads(hooks.read_text())["hooks"]
            self.assertEqual({event: len(entries) for event, entries in registered.items()},
                             {"SessionStart": 1, "SubagentStart": 1, "UserPromptSubmit": 1,
                              "Stop": 2, "Interrupt": 1})
            self.assertTrue((state / "lifecycle/cee/runtime.sqlite").is_file())
            real_command = native.command

            def fail(home, *args):
                if args[:2] == ("marketplace", "add") and next_release in args[2]:
                    raise ValueError("injected marketplace failure after removal")
                real_command(home, *args)

            with patch.object(native, "command", side_effect=fail):
                with self.assertRaisesRegex(ValueError, "injected marketplace failure"):
                    installer.install(second, next_release, state)
            self.assertEqual(marketplace(), original)
            self.assertEqual(installer.release_pointer(state)["active"], first)
            self.assertEqual(json.loads(hooks.read_text())["hooks"], registered)

            with patch.object(installer, "verify_host", side_effect=ValueError("injected host check failure")):
                with self.assertRaisesRegex(ValueError, "injected host check failure"):
                    installer.install(second, next_release, state)
            self.assertEqual(installer.release_pointer(state)["active"], first)
            self.assertEqual(marketplace(), original)
            self.assertFalse((state / "native-transition.json").exists())

            def interrupt_after_removal(home, *args):
                if args[:2] == ("marketplace", "add") and next_release in args[2]:
                    raise KeyboardInterrupt
                real_command(home, *args)

            with patch.object(native, "command", side_effect=interrupt_after_removal):
                with self.assertRaises(KeyboardInterrupt):
                    installer.install(second, next_release, state)
            self.assertIsNone(marketplace())
            self.assertTrue((state / "native-transition.json").is_file())
            with installer.locked(state):
                installer.recover_native(state)
            self.assertEqual(marketplace(), original)
            self.assertFalse((state / "native-transition.json").exists())

            installer.install(second, next_release, state)
            self.assertEqual(marketplace(), str(state / "releases" / next_release / "native"))
            self.assertEqual(json.loads(hooks.read_text())["hooks"], registered)
            env = os.environ | {"SCIRIC_STATE": str(state), "CODEX_HOME": str(home)}
            launcher = state / "bin/sciric"
            with patch.object(installer, "verify_host", side_effect=ValueError("injected rollback health failure")):
                with self.assertRaisesRegex(ValueError, "injected rollback health failure"):
                    installer.manage(SimpleNamespace(command="rollback", expect_active=next_release,
                                                     expect_previous=first), state)
            self.assertEqual(installer.release_pointer(state)["active"], next_release)
            self.assertEqual(marketplace(), str(state / "releases" / next_release / "native"))
            subprocess.run([str(launcher), "rollback"], env=env, check=True, capture_output=True)
            self.assertEqual(marketplace(), original)
            with config.open("a") as stream:
                stream.write('\n[plugins."editorial-board@other-source"]\nenabled = true\n')
            with self.assertRaisesRegex(ValueError, "already owns the Editorial Board"):
                installer.install(second, next_release, state)
            self.assertFalse((state / "native-transition.json").exists())
            subprocess.run([str(launcher), "uninstall"], env=env, check=True, capture_output=True)
            self.assertIsNone(marketplace())
            self.assertTrue(configuration(home)["plugins"]["editorial-board@other-source"]["enabled"])
            self.assertEqual(configuration(home)["project_doc_max_bytes"], 65536)
            self.assertEqual(session.read_text(), "owner session")
            self.assertEqual(json.loads(hooks.read_text()), owner_hook)
            self.assertTrue((state / "lifecycle/cee/runtime.sqlite").is_file())
