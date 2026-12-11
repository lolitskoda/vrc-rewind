import ctypes
import base64
import hashlib
import json
import logging
import os
import queue
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import webbrowser
import winreg
from contextlib import closing
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pystray
from PIL import Image, ImageDraw

from collector import DEFAULT_LOGS, DEFAULT_VRCX, collect, live_data, open_store, vrcx_data

VERSION = (0, 2, 0)
REPO = "lolitskoda/vrc-rewind"
RELEASES = f"https://github.com/{REPO}/releases"
DATA = Path(os.getenv("VRC_REWIND_DATA") or Path(os.environ["LOCALAPPDATA"]) / "VRCRewind")
CONFIG = DATA / "settings.json"
STARTUP = r"Software\Microsoft\Windows\CurrentVersion\Run"
UPDATE_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$exe = $env:VRC_REWIND_UPDATE_EXE
$download = $env:VRC_REWIND_UPDATE_FILE
$backup = "$download.previous"
try {
    Wait-Process -Id ([int]$env:VRC_REWIND_UPDATE_PID) -Timeout 30 -ErrorAction SilentlyContinue
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        try {
            [System.IO.File]::Replace($download, $exe, $backup)
            break
        } catch [System.IO.IOException] {
            if ($attempt -eq 39) { throw }
            Start-Sleep -Milliseconds 500
        }
    }
    if ($env:VRC_REWIND_UPDATE_BACKGROUND -eq 'yes') {
        Start-Process -FilePath $exe -ArgumentList '--background'
    } else {
        Start-Process -FilePath $exe
    }
    Remove-Item -LiteralPath $backup -ErrorAction SilentlyContinue
} catch {
    $_ | Out-File -LiteralPath $env:VRC_REWIND_UPDATE_LOG -Append
    if (Test-Path -LiteralPath $backup) {
        [System.IO.File]::Replace($backup, $exe, $null)
    }
    Start-Process -FilePath $exe -ArgumentList '--skip-update'
} finally {
    Remove-Item -LiteralPath $download -ErrorAction SilentlyContinue
}
exit 0
"""


def stage_update(release, tag, executable):
    url = f"{RELEASES}/download/{tag}/VRCRewind.exe"
    asset = next((entry for entry in release.get("assets", [])
                  if entry.get("browser_download_url") == url and entry.get("name") == "VRCRewind.exe"), {})
    digest = asset.get("digest") or ""
    size = asset.get("size") or 0
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest) or not 0 < size <= 128 * 1024 * 1024:
        raise ValueError("GitHub has not provided a verifiable Windows executable.")
    staged = None
    try:
        with tempfile.NamedTemporaryFile(dir=executable.parent, prefix=".vrc-rewind-", suffix=".update",
                                         delete=False) as output:
            staged = Path(output.name)
            request = Request(url, headers={"User-Agent": "VRC-Rewind", "Accept": "application/octet-stream"})
            checksum = hashlib.sha256()
            with urlopen(request, timeout=30) as response:
                remaining = size
                while chunk := response.read(min(1024 * 1024, remaining + 1)):
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise ValueError("The update was larger than expected.")
                    checksum.update(chunk)
                    output.write(chunk)
            if remaining or f"sha256:{checksum.hexdigest()}" != digest:
                raise ValueError("The update did not match GitHub’s checksum.")
        return staged
    except Exception:
        if staged:
            staged.unlink(missing_ok=True)
        raise


def icon_image():
    image = Image.new("RGBA", (64, 64))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, 63, 63), radius=17, fill="#253454")
    draw.polygon([(12, 32), (32, 17), (32, 47)], fill="#66e9c2")
    draw.polygon([(32, 32), (52, 17), (52, 47)], fill="#66e9c2")
    return image


def autostart(enabled):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, STARTUP) as key:
        if enabled:
            command = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, str(Path(__file__).resolve())]
            winreg.SetValueEx(key, "VRCRewind", 0, winreg.REG_SZ, subprocess.list2cmdline([*command, "--background"]))
        else:
            try:
                winreg.DeleteValue(key, "VRCRewind")
            except FileNotFoundError:
                pass


class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("VRC Rewind")
        self.root.geometry("970x730")
        self.root.minsize(750, 600)
        self.root.configure(bg="#101827")
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), background="#182338", foreground="#edf3ff")
        style.configure("TButton", padding=(10, 6))
        style.configure("TNotebook", background="#101827")
        style.configure("TNotebook.Tab", padding=(15, 8))
        style.map("TNotebook.Tab", background=[("selected", "#304567")])
        style.configure("Treeview", background="#182338", fieldbackground="#182338", rowheight=27)
        style.configure("Treeview.Heading", background="#263653", foreground="#edf3ff")
        style.configure("TEntry", fieldbackground="#263653", foreground="#edf3ff")
        self.queue = queue.Queue()
        self.changed = threading.Event()
        self.stop = threading.Event()
        self.history = {}
        self.checking = False
        try:
            self.config = json.loads(CONFIG.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.config = {}
        self.root.protocol("WM_DELETE_WINDOW", self.root.withdraw)
        self.make_ui()
        self.tray = pystray.Icon("VRCRewind", icon_image(), "VRC Rewind", pystray.Menu(
            pystray.MenuItem("Open dashboard", lambda *_: self.queue.put(("show", None)), default=True),
            pystray.MenuItem("Settings", lambda *_: self.queue.put(("settings", None))),
            pystray.MenuItem("Quit", lambda *_: self.queue.put(("quit", None))),
        ))
        self.tray.run_detached()
        if not self.config:
            self.tabs.select(self.settings)
        elif "--background" in sys.argv:
            self.root.withdraw()
        threading.Thread(target=self.worker, daemon=True).start()
        self.root.after(250, self.pump)
        if "--skip-update" not in sys.argv:
            self.root.after(1800, self.periodic_update)

    def make_ui(self):
        tk.Label(self.root, text="VRC Rewind", font=("Segoe UI Semibold", 30), bg="#101827",
                 fg="#66e9c2", anchor="w").pack(fill="x", padx=22, pady=(12, 3))
        self.status = ttk.Label(self.root, text="Choose where VRChat writes its logs.", wraplength=690)
        self.status.pack(fill="x", padx=22, pady=(0, 12))
        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill="both", expand=True, padx=22, pady=(0, 20))
        live = ttk.Frame(self.tabs, padding=14)
        archive = ttk.Frame(self.tabs, padding=14)
        self.settings = ttk.Frame(self.tabs, padding=18)
        self.tabs.add(live, text="Live activity")
        self.tabs.add(archive, text="Yearly rewinds")
        self.tabs.add(self.settings, text="Settings")
        self.cards = ttk.Label(live, text="Waiting for activity", font=("Segoe UI Semibold", 13))
        self.cards.pack(anchor="w", pady=(0, 10))
        ttk.Label(live, text="Top worlds by visits").pack(anchor="w")
        self.worlds = self.table(live, (("World", 500), ("Visits", 100)), 5)
        ttk.Label(live, text="Recent activity").pack(anchor="w", pady=(10, 0))
        self.activity = self.table(live, (("Time", 170), ("Event", 120), ("World or player", 390)), 12, True)
        self.year = tk.StringVar()
        self.years = ttk.Combobox(archive, textvariable=self.year, state="readonly", width=12)
        self.years.pack(anchor="w")
        self.years.bind("<<ComboboxSelected>>", lambda _: self.render_archive())
        self.coverage = ttk.Label(archive, text="Connect a VRCX database in Settings to see its yearly rewinds.",
                                  wraplength=690, justify="left")
        self.coverage.pack(anchor="w", pady=12)
        self.year_worlds = self.table(archive, (("World", 520), ("Visits", 100)), 15, True)
        self.logs = tk.StringVar(value=self.config.get("logs", str(DEFAULT_LOGS)))
        self.vrcx = tk.StringVar(value=self.config.get("vrcx", str(DEFAULT_VRCX)))
        self.startup = tk.BooleanVar(value=self.config.get("startup", True))
        self.updates = tk.BooleanVar(value=self.config.get("updates", True))
        ttk.Label(self.settings, text="Data sources", font=("Segoe UI Semibold", 18)).pack(anchor="w")
        self.path_field("VRChat log folder", self.logs, self.pick_logs)
        self.path_field("VRCX database (optional)", self.vrcx, self.pick_vrcx)
        ttk.Label(self.settings, text="Select the folder containing output_log files and the VRCX.sqlite3 file. "
                  "Clear the VRCX field to skip it. Activity stays on this PC.", wraplength=650).pack(anchor="w", pady=8)
        ttk.Checkbutton(self.settings, text="Start in the tray when I sign in to Windows", variable=self.startup).pack(anchor="w", pady=4)
        ttk.Checkbutton(self.settings, text="Automatically install updates from GitHub", variable=self.updates).pack(anchor="w", pady=4)
        ttk.Button(self.settings, text="Save and start collecting", command=self.save).pack(anchor="w", pady=12)
        ttk.Button(self.settings, text="Check for updates", command=lambda: self.check_updates(True)).pack(anchor="w")
        self.update_label = ttk.Button(self.settings, text="Open GitHub releases", command=lambda: webbrowser.open(RELEASES))
        self.update_label.pack(anchor="w", pady=8)

    def table(self, parent, columns, height, expand=False):
        frame = ttk.Frame(parent)
        frame.pack(fill="both" if expand else "x", expand=expand)
        names = [name for name, _ in columns]
        table = ttk.Treeview(frame, columns=names, show="headings", height=height)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=table.yview)
        table.configure(yscrollcommand=scroll.set)
        for name, width in columns:
            table.heading(name, text=name)
            table.column(name, width=width)
        scroll.pack(side="right", fill="y")
        table.pack(side="left", fill="both", expand=True)
        return table

    def path_field(self, label, variable, command):
        ttk.Label(self.settings, text=label).pack(anchor="w", pady=(12, 3))
        row = ttk.Frame(self.settings)
        row.pack(fill="x")
        ttk.Entry(row, textvariable=variable).pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Browse…", command=command).pack(side="left", padx=(8, 0))

    def pick_logs(self):
        selected = filedialog.askdirectory(parent=self.root, title="Choose the VRChat log folder")
        if selected:
            self.logs.set(selected)

    def pick_vrcx(self):
        selected = filedialog.askopenfilename(parent=self.root, title="Choose VRCX.sqlite3",
                                              filetypes=[("SQLite database", "*.sqlite3"), ("All files", "*.*")])
        if selected:
            self.vrcx.set(selected)

    def save(self):
        logs = Path(self.logs.get().strip() or DEFAULT_LOGS)
        vrcx = self.vrcx.get().strip()
        if vrcx and Path(vrcx).is_dir():
            vrcx = str(Path(vrcx) / "VRCX.sqlite3")
        if not logs.is_dir() and logs != DEFAULT_LOGS:
            messagebox.showerror("VRChat logs", "Choose an existing folder containing VRChat output logs.", parent=self.root)
            return
        if vrcx and not Path(vrcx).is_file() and Path(vrcx) != DEFAULT_VRCX:
            messagebox.showerror("VRCX database", "Choose VRCX.sqlite3 or leave the field blank.", parent=self.root)
            return
        config = dict(logs=str(logs), vrcx=vrcx, startup=self.startup.get(), updates=self.updates.get())
        try:
            if not os.getenv("VRC_REWIND_DATA"):
                autostart(config["startup"])
            temp = CONFIG.with_suffix(".tmp")
            temp.write_text(json.dumps(config, indent=2), encoding="utf-8")
            temp.replace(CONFIG)
        except OSError as error:
            messagebox.showerror("Could not save settings", str(error), parent=self.root)
            return
        self.config = config
        self.changed.set()
        self.tabs.select(0)

    def worker(self):
        last_config, archive, archive_at, archive_error = None, {}, 0, ""
        try:
            with closing(open_store(DATA / "activity.sqlite3")) as db:
                while not self.stop.is_set():
                    config = self.config
                    if config:
                        if config is not last_config or time.monotonic() >= archive_at:
                            try:
                                archive = vrcx_data(Path(config["vrcx"]) if config.get("vrcx") else None)
                                archive_error = ""
                            except (OSError, sqlite3.Error):
                                if config is not last_config:
                                    archive = {}
                                archive_error = "VRCX could not be read. Check the database in Settings."
                            last_config, archive_at = config, time.monotonic() + 60
                        try:
                            count = collect(db, Path(config["logs"]))
                            status = f"Watching {count} VRChat log file(s)" if count else "Waiting for VRChat logs"
                            self.queue.put(("data", (live_data(db), archive, status, archive_error)))
                        except (OSError, sqlite3.Error) as error:
                            self.queue.put(("status", f"Could not read live activity. Retrying. {error}"))
                    self.changed.wait(4)
                    self.changed.clear()
        except sqlite3.Error as error:
            self.queue.put(("status", f"Could not open local activity storage. {error}"))

    def periodic_update(self):
        if self.config.get("updates", True):
            self.check_updates(False)
        self.root.after(6 * 60 * 60 * 1000, self.periodic_update)

    def check_updates(self, manual):
        if self.checking:
            return
        self.checking = True

        def check():
            try:
                request = Request(f"https://api.github.com/repos/{REPO}/releases/latest",
                                  headers={"Accept": "application/vnd.github+json", "User-Agent": "VRC-Rewind"})
                with urlopen(request, timeout=10) as response:
                    release = json.load(response)
                tag = release.get("tag_name", "")
                match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", tag)
                version = tuple(map(int, match.groups())) if match else ()
                if version > VERSION:
                    if getattr(sys, "frozen", False):
                        staged = stage_update(release, tag, Path(sys.executable))
                        self.queue.put(("install", (tag, staged, manual)))
                    else:
                        self.queue.put(("update", tag))
                elif manual:
                    self.queue.put(("notice", "You’re running the latest published version."))
            except HTTPError as error:
                if manual:
                    self.queue.put(("notice", "No release is published yet." if error.code == 404 else "GitHub could not be reached."))
            except (OSError, ValueError):
                logging.exception("GitHub update failed")
                if manual:
                    self.queue.put(("notice", "Could not verify or install the update. You can download it from GitHub Releases."))
            finally:
                self.queue.put(("update-done", None))
        threading.Thread(target=check, daemon=True).start()

    def install(self, tag, staged, manual):
        if not manual and not self.config.get("updates", True):
            staged.unlink(missing_ok=True)
            return
        environment = os.environ.copy()
        environment.update(
            VRC_REWIND_UPDATE_EXE=sys.executable,
            VRC_REWIND_UPDATE_FILE=str(staged),
            VRC_REWIND_UPDATE_PID=str(os.getpid()),
            VRC_REWIND_UPDATE_BACKGROUND="yes" if self.root.state() == "withdrawn" else "no",
            VRC_REWIND_UPDATE_LOG=str(DATA / "app.log"),
            PYINSTALLER_RESET_ENVIRONMENT="1",
        )
        encoded = base64.b64encode(UPDATE_SCRIPT.encode("utf-16-le")).decode("ascii")
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        try:
            subprocess.Popen([str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                             env=environment, creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError:
            staged.unlink(missing_ok=True)
            logging.exception("Could not start update installer")
            self.queue.put(("notice", f"Could not install {tag}. You can download it from GitHub Releases."))
            return
        self.queue.put(("quit", None))

    @staticmethod
    def fill(table, rows):
        if tuple(tuple(map(str, row)) for row in rows) == tuple(
            tuple(map(str, table.item(item, "values"))) for item in table.get_children()
        ):
            return
        table.delete(*table.get_children())
        for row in rows:
            table.insert("", "end", values=row)

    def render_archive(self):
        data = self.history.get(self.year.get())
        if data:
            self.coverage.configure(text="VRCX history  •  " + "   |   ".join(
                f"{value:,} {label.lower()}" for label, value in data["counts"].items()))
        else:
            self.coverage.configure(text="No VRCX history available. Add a database in Settings.")
        self.fill(self.year_worlds, data["worlds"] if data else [])

    def pump(self):
        while not self.queue.empty():
            action, value = self.queue.get_nowait()
            if action == "quit":
                self.stop.set()
                self.changed.set()
                self.tray.stop()
                self.root.destroy()
                return
            if action in {"show", "settings"}:
                self.root.deiconify()
                self.root.lift()
                if action == "settings":
                    self.tabs.select(self.settings)
            elif action == "data":
                live, history, status, archive_error = value
                visits, worlds, people, days, top, recent = live
                self.status.configure(text=f"{status}  •  Stored on this PC" + (f"  •  {archive_error}" if archive_error else ""))
                self.cards.configure(text=f"{visits:,} visits    •    {worlds:,} worlds    •    {people:,} players seen    •    {days:,} active days")
                self.fill(self.worlds, top)
                self.fill(self.activity, [(stamp.replace("T", " "), {"visit": "World visit", "joined": "Player joined", "left": "Player left"}[kind], label)
                                          for stamp, kind, label in recent])
                if self.history != history:
                    self.history = history
                    years = sorted(history, reverse=True)
                    self.years.configure(values=years)
                    if self.year.get() not in history:
                        self.year.set(years[0] if years else "")
                    self.render_archive()
            elif action == "status":
                self.status.configure(text=value)
            elif action == "update":
                self.tray.title = f"VRC Rewind — {value} available"
                self.update_label.configure(text=f"Open GitHub to download {value}")
                if self.root.state() != "withdrawn":
                    messagebox.showinfo("VRC Rewind update", f"{value} is available on GitHub Releases.", parent=self.root)
            elif action == "notice":
                messagebox.showinfo("VRC Rewind updates", value, parent=self.root)
            elif action == "install":
                self.install(*value)
            elif action == "update-done":
                self.checking = False
        self.root.after(250, self.pump)


if __name__ == "__main__":
    DATA.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=DATA / "app.log", level=logging.WARNING)
    mutex_name = "Local\\VRCRewind-" + str(DATA).replace("\\", "/")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    mutex = kernel.CreateMutexW(None, False, mutex_name)
    if ctypes.get_last_error() != 183:
        try:
            app = App()
            if "--smoke-test" in sys.argv:
                app.root.after(1200, lambda: app.queue.put(("quit", None)))
            app.root.mainloop()
        except Exception:
            logging.exception("VRC Rewind failed")
            raise
