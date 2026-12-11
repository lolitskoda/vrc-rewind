"""Exercise the shipped legacy download checks and Windows replacement script."""

import ast
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request


def shipped_app(tag):
    source = subprocess.check_output(["git", "show", f"{tag}:app.py"], encoding="utf-8")
    tree = ast.parse(source)
    assignments = {"REPO", "RELEASES", "UPDATE_SCRIPT"}
    functions = {"stage_update", "stage_download", "release_manifest"}
    tree.body = [
        node for node in tree.body
        if (isinstance(node, ast.FunctionDef) and node.name in functions)
        or (isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in assignments)
    ]
    namespace = {"Path": Path, "Request": Request, "hashlib": hashlib, "json": json,
                 "re": re, "tempfile": tempfile, "urlopen": None}
    exec(compile(tree, f"{tag}:app.py", "exec"), namespace)
    return namespace


def verify(manifest_path):
    manifest = json.loads(manifest_path.read_bytes())
    tag = manifest["tag_name"]
    assets = manifest_path.parent.parent
    modern = assets / "VRCRewind.exe"
    setup = assets / "VRCRewind-Setup.exe"
    links = {asset["browser_download_url"]: assets / asset["name"] for asset in manifest["assets"]}
    manifest_url = "https://github.com/lolitskoda/vrc-rewind/releases/latest/download/rewind-update.json"
    links[manifest_url] = manifest_path

    def published_file(request, *, timeout):
        return links[request.full_url].open("rb")

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        executable = root / modern.name
        executable.write_bytes(b"previous application")
        api_client = shipped_app("v0.3.0")
        with patch.dict(api_client, urlopen=published_file):
            stage = api_client["stage_update"](manifest, tag, executable)
            stage.unlink()

        legacy = shipped_app("v1.0.1")
        with patch.dict(legacy, urlopen=published_file):
            release = legacy["release_manifest"]()
            staged_setup = legacy["stage_download"](release, tag, setup.name, root, ".exe")
            assert staged_setup.stat().st_size == setup.stat().st_size
            staged_setup.unlink()
            stage = legacy["stage_download"](release, tag, modern.name, root, ".update")

        log = root / "legacy-update.log"
        env = dict(os.environ, VRC_REWIND_UPDATE_EXE=str(executable), VRC_REWIND_UPDATE_FILE=str(stage),
                   VRC_REWIND_UPDATE_PID="2147483646", VRC_REWIND_UPDATE_LOG=str(log),
                   VRC_REWIND_UPDATE_BACKGROUND="yes")
        # Leave restart to the release workflow's separate executable smoke test.
        script = "\n".join(line for line in legacy["UPDATE_SCRIPT"].splitlines() if "Start-Process" not in line)
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                       env=env, timeout=45, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if log.exists():
            raise RuntimeError(log.read_text(encoding="utf-16"))
        assert executable.read_bytes() == modern.read_bytes()
        assert not stage.exists()
    print("Legacy GitHub API and manifest clients verified their downloads and upgraded the executable.")


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
