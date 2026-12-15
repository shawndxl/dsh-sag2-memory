"""Exercise a built wheel and npm tarball offline with Python 3.11+ and Node 22+."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


SCOPE = "project:smoke"
REGULAR = {"memory_search", "memory_propose", "memory_get"}
ADMIN = REGULAR | {"memory_commit", "memory_forget", "memory_rebuild"}


def artifact(directory: Path, pattern: str) -> Path:
    files = list(directory.glob(pattern))
    if len(files) != 1:
        raise SystemExit(f"Expected exactly one {pattern} in {directory}, found {len(files)}")
    return files[0].resolve()


def run(directory: Path, *command: str | Path, stdin: str | None = None, **settings: str) -> str:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("DSH_", "PYTHON", "NODE_")) and key != "VIRTUAL_ENV"
    }
    env.update(
        DSH_HOME=str(directory),
        DSH_SAG2_MEMORY_DB=str(directory / "memory.sqlite"),
        DSH_SAG2_MEMORY_OWNER="smoke-user",
        PYTHONUTF8="1",
        **settings,
    )
    return subprocess.run(
        command, cwd=directory, env=env, input=stdin, stdout=subprocess.PIPE,
        encoding="utf-8", check=True, timeout=60,
    ).stdout


def check_wheel(directory: Path, wheel: Path) -> None:
    run(directory, sys.executable, "-m", "venv", "venv")
    scripts = directory / "venv" / ("Scripts" if os.name == "nt" else "bin")
    suffix = ".exe" if os.name == "nt" else ""
    run(directory, scripts / f"python{suffix}", "-m", "pip", "--isolated", "install", "--no-index", wheel)
    cli = scripts / f"dsh-sag2-memory{suffix}"
    server = scripts / f"dsh-sag2-memory-mcp{suffix}"
    assert json.loads(run(directory, cli, "init"))["status"] == "ok"

    def command(*args):
        return json.loads(run(directory, cli, *args, "--allow-scope", SCOPE))

    candidate = command("propose", "--namespace", SCOPE, "--scope", SCOPE, "--text", "cli smoke")
    assert candidate["status"] == "candidate"
    assert command("commit", candidate["id"], "--admin")["status"] == "active"
    assert command("search", "--query", "cli")["hits"][0]["memId"] == candidate["id"]
    assert command("forget", "--id", candidate["id"], "--admin")["status"] == "forgotten"
    assert not command("search", "--query", "cli")["hits"]

    export = directory / "mem0.json"
    record = {"id": "mem0-1", "memory": "Prefers oolong", "source": {"verified": True}}
    export.write_text(json.dumps({"results": [record]}), encoding="utf-8")
    import_args = ("import", "--input", export, "--namespace", SCOPE)
    preview = command(*import_args, "--dry-run")
    assert preview["dryRun"] is True and preview["wouldImport"] == 1, preview
    assert preview["imported"] == 0 and preview["candidateIds"] == [], preview
    imported = command(*import_args)
    assert imported["imported"] == 1 and len(imported["candidateIds"]) == 1, imported
    restored = command("get", imported["candidateIds"][0], "--admin")
    assert restored["status"] == "candidate" and restored["text"] == record["memory"]
    assert restored["source"]["verified"] is False and restored["source"]["plugin"] == "mem0"
    retry = command(*import_args)
    assert retry["imported"] == 0 and retry["skipped"] == 1 and retry["candidateIds"] == [], retry

    bundle = directory / "memory.json"
    command("export", "--output", bundle, "--admin", "--include-forgotten")
    exported = json.loads(bundle.read_text(encoding="utf-8"))
    assert exported["tombstones"][0]["target_id"] == candidate["id"]
    assert any(entry["action"] == "forget" for entry in exported["audit"])
    other_db = directory / "migrated.sqlite"
    migrated = command("--db", other_db, "import", "--input", bundle)
    assert migrated["inactive"] == 1 and migrated["candidateIds"] == imported["candidateIds"]
    assert not command("--db", other_db, "search", "--query", "oolong")["hits"]
    command("--db", other_db, "commit", migrated["candidateIds"][0], "--admin")
    assert command("--db", other_db, "search", "--query", "oolong")["hits"][0]["text"] == record["memory"]

    def call(name, *, admin=False, denied=False, **arguments):
        # Each invocation starts a fresh stdio process against the same database.
        messages = [
            {"id": 1, "method": "initialize", "params": {
                "protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": "smoke", "version": "1"},
            }},
            {"method": "notifications/initialized"},
            {"id": 2, "method": "tools/list"},
            {"id": 3, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        ]
        payload = "".join(json.dumps({"jsonrpc": "2.0", **msg}) + "\n" for msg in messages)
        args = ["--scope", SCOPE]
        if admin:
            args.append("--admin")
        output = run(directory, server, *args, stdin=payload)
        initialized, listed, response = map(json.loads, output.splitlines())
        assert initialized["result"]["serverInfo"]["name"] == "dsh-sag2-memory"
        tools = {tool["name"] for tool in listed["result"]["tools"]}
        assert tools == (ADMIN if admin else REGULAR), tools
        assert response["id"] == 3, response
        if denied:
            assert response["error"]["code"] == -32000, response
            return
        assert "result" in response, response
        return response["result"]["structuredContent"]

    item = call(
        "memory_propose", namespace=SCOPE, scope=[SCOPE], kind="fact",
        text="offline 记忆", source={"type": "user"},
    )
    assert item["status"] == "candidate" and item["source"]["owner"] == "smoke-user"
    memory_id = item["id"]
    call("memory_commit", memoryId=memory_id, denied=True)
    assert not call("memory_search", query="offline")["hits"]
    assert call("memory_commit", memoryId=memory_id, admin=True)["status"] == "active"
    assert call("memory_search", query="offline")["hits"][0]["memId"] == memory_id
    assert command("get", memory_id)["text"] == item["text"]
    call("memory_forget", memoryId=memory_id, denied=True)
    assert call("memory_forget", memoryId=memory_id, admin=True)["status"] == "forgotten"
    assert not call("memory_search", query="offline")["hits"]
    print("Wheel CLI and MCP passed")


def check_npm(directory: Path, tarball: Path) -> None:
    # Use only the Python modules shipped in the npm tarball.
    run(directory, sys.executable, "-m", "venv", "--without-pip", "host")
    python = directory / "host" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    run(directory, python, "-c", "import importlib.util; assert not importlib.util.find_spec('dsh_sag2_memory')")
    (directory / "package.json").write_text('{"private":true}', encoding="utf-8")
    shutil.copyfile(tarball, directory / "plugin.tgz")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        raise SystemExit("npm is required to test the plugin")
    run(
        directory, npm, "install", "--offline", "--no-audit", "--no-fund", "--ignore-scripts",
        "--no-update-notifier", "--cache", ".npm-cache", "./plugin.tgz",
    )
    # Resolve the package by name from the consumer directory, outside the checkout.
    script = Path(__file__).with_suffix(".mjs")
    shutil.copyfile(script, directory / script.name)
    run(directory, "node", script.name, DSH_SAG2_MEMORY_PYTHON=str(python), DSH_SAG2_MEMORY_SCOPES=SCOPE)
    print("npm plugin passed")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path, help="directory containing one wheel and one npm tarball")
    args = parser.parse_args()
    wheel = artifact(args.dist, "dsh_sag2_memory-*.whl")
    tarball = artifact(args.dist, "dsh-sag2-memory-*.tgz")
    with tempfile.TemporaryDirectory(prefix="memory-wheel-") as directory:
        check_wheel(Path(directory).resolve(), wheel)
    with tempfile.TemporaryDirectory(prefix="memory-npm-") as directory:
        check_npm(Path(directory).resolve(), tarball)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run this check with Python assertions enabled")
    main()
