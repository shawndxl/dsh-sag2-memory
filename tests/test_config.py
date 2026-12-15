from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from dsh_sag2_memory.cli import main
from dsh_sag2_memory.config import ConfigError, MemoryConfig


class ConfigTests(unittest.TestCase):
    def test_environment_configuration_is_normalized(self) -> None:
        config = MemoryConfig.from_env(
            {
                "DSH_HOME": "/tmp/dsh",
                "DSH_SAG2_MEMORY_SCOPES": " project:one,team:two,project:one ",
                "DSH_SAG2_MEMORY_ADMIN_SCOPES": "project:one",
                "DSH_SAG2_MEMORY_NAMESPACE": "project:one",
                "DSH_SAG2_MEMORY_OWNER": " user-1 ",
                "DSH_SAG2_MEMORY_PYTHON": "python-custom",
                "DSH_SAG2_MEMORY_TIMEOUT_MS": "12000",
            }
        )
        self.assertEqual(Path("/tmp/dsh/data/dsh-sag2-memory.sqlite"), config.db)
        self.assertEqual(("project:one", "team:two"), config.scopes)
        self.assertEqual("user-1", config.owner)
        self.assertEqual(12000, config.timeout_ms)

    def test_scope_is_required_only_when_requested(self) -> None:
        config = MemoryConfig.from_env({})
        self.assertEqual((), config.scopes)
        self.assertIsNone(config.namespace)
        self.assertIsNone(config.owner)
        with self.assertRaisesRegex(ConfigError, "at least one scope"):
            config.authorized_scopes()
        with self.assertRaisesRegex(ConfigError, "scope"):
            config.authorized_scopes([" "])
        self.assertEqual(["team"], config.authorized_scopes([" team ", "team"]))

    def test_admin_defaults_are_separate_from_ordinary_scopes(self) -> None:
        config = MemoryConfig.from_env({
            "DSH_SAG2_MEMORY_SCOPE": "ordinary",
            "DSH_SAG2_MEMORY_ADMIN_SCOPES": "admin",
        })
        self.assertEqual(["ordinary"], config.authorized_scopes())
        self.assertEqual(["admin"], config.authorized_scopes(admin=True))
        self.assertEqual(["explicit"], config.authorized_scopes(["explicit"], admin=True))

    def test_invalid_timeout_and_scope_are_rejected(self) -> None:
        with self.assertRaisesRegex(ConfigError, "timeout"):
            MemoryConfig.from_env({"DSH_SAG2_MEMORY_TIMEOUT_MS": "10"})
        with self.assertRaisesRegex(ConfigError, "scope"):
            MemoryConfig.from_env({"DSH_SAG2_MEMORY_SCOPES": "project:\nname"})

    def test_explicit_db_needs_no_user_profile(self) -> None:
        with patch.object(Path, "home", side_effect=RuntimeError("no home directory")):
            self.assertEqual(Path("local.sqlite"), MemoryConfig.from_env({}, db="local.sqlite").db)

    def test_cli_authorization_does_not_implicitly_share_new_memories(self) -> None:
        def run(*args, expected=0):
            output, errors = io.StringIO(), io.StringIO()
            with redirect_stdout(output), redirect_stderr(errors):
                code = main(list(args))
            self.assertEqual(expected, code, errors.getvalue())
            return json.loads((errors if expected else output).getvalue())

        with tempfile.TemporaryDirectory() as root, patch.dict("os.environ", {
            "DSH_HOME": root,
            "DSH_SAG2_MEMORY_SCOPES": "workspace:one,workspace:two",
            "DSH_SAG2_MEMORY_NAMESPACE": "workspace:one",
            "DSH_SAG2_MEMORY_OWNER": "alice",
        }, clear=True):
            item = run("propose", "--text", "private note")
            self.assertEqual(["workspace:one"], item["scope"])
            self.assertEqual("alice", item["source"]["owner"])
            run("commit", item["id"], "--admin")
            hidden = run("search", "--query", "private", "--allow-scope", "workspace:two")
            self.assertEqual([], hidden["hits"])
            self.assertEqual(0, hidden["trace"]["candidateCount"])
            denied = run("propose", "--text", "denied", "--allow-scope", "workspace:two", expected=2)
            self.assertIn("scope denied", denied["error"])
            explicit = run("propose", "--text", "explicit", "--allow-scope", "workspace:three",
                           "--namespace", "workspace:three", "--owner", "bob")
            self.assertEqual(["workspace:three"], explicit["scope"])
            self.assertEqual("bob", explicit["source"]["owner"])


if __name__ == "__main__":
    unittest.main()
