"""Exercise the Windows updater on a disposable release-runner installation."""

import argparse
import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from app import UPDATE_SCRIPT


def verify(setup, executable):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        copied_setup = root / "Rewind update.exe"
        shutil.copyfile(setup, copied_setup)
        profile = root / "profile"
        profile.mkdir()
        settings = profile / "settings.json"
        original = json.dumps({"logs": str(root / "logs"), "updates": False, "startup": False,
                               "lan": {"mode": "off"}, "theme": "frosty"}).encode()
        settings.write_bytes(original)
        reports = profile / "rewinds"
        reports.mkdir()
        archive = reports / "older-rewind.html"
        archive.write_bytes(b"existing rewind")
        log = root / "installer.log"
        environment = dict(os.environ, VRC_REWIND_DATA=str(profile), PYINSTALLER_RESET_ENVIRONMENT="1",
                           VRC_REWIND_UPDATE_EXE=str(executable), VRC_REWIND_UPDATE_FILE=str(copied_setup),
                           VRC_REWIND_UPDATE_PID="2147483646", VRC_REWIND_UPDATE_BACKGROUND="yes",
                           VRC_REWIND_UPDATE_LOG=str(log))
        # The updater uses its real silent Setup flags. Only its restart gains a test exit.
        script = UPDATE_SCRIPT.replace("$restart = @()", "$restart = @('--smoke-test')")
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        power_shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        subprocess.run([str(power_shell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                       env=environment, timeout=100, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if log.exists():
            raise RuntimeError(log.read_text(encoding="utf-16"))
        deadline = time.monotonic() + 20
        while not (profile / "activity.sqlite3").exists() and time.monotonic() < deadline:
            time.sleep(0.2)
        assert (profile / "activity.sqlite3").is_file(), "Setup did not restart the app"
        assert settings.read_bytes() == original
        assert archive.read_bytes() == b"existing rewind"
        time.sleep(2)
        assert not (profile / "app.log").read_bytes()
        print("Silent Setup update restarted Rewind and preserved its profile.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("setup", type=Path)
    parser.add_argument("executable", type=Path)
    args = parser.parse_args()
    verify(args.setup.resolve(), args.executable.resolve())
