import ctypes
from datetime import date, datetime, time as local_time, timedelta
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
import webbrowser
import winreg
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap, QPolygonF
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFrame,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox,
    QPushButton, QScrollArea, QStackedWidget, QSystemTrayIcon, QTableWidget,
    QTableWidgetItem, QTextBrowser, QVBoxLayout, QWidget,
)
from collector import DEFAULT_LOGS, LogCollector, live_data, open_store
from history_sources import HISTORY_SOURCES, HistoryCache, default_source_paths, history_paths
from recap_schedule import period_starts, scheduled_periods
from lan_sync import FILE_SUFFIX, PORT, LanSync, local_addresses, make_code, read_code, shared_file_path
from report import activity_bins, save_report
from report_image import image_sections, rewind_markup, save_rewind_image
from themes import THEMES, apply_theme, theme_key

VERSION = (1, 0, 9)
REPO = "lolitskoda/vrc-rewind"
RELEASES = f"https://github.com/{REPO}/releases"
UPDATE_MANIFEST = f"https://raw.githubusercontent.com/{REPO}/release-updates/rewind-update.json"
RELEASE_API = f"https://api.github.com/repos/{REPO}/releases"
VERSION_TAG = "v" + ".".join(map(str, VERSION))
DATA = Path(os.getenv("VRC_REWIND_DATA") or Path(os.environ["LOCALAPPDATA"]) / "VRCRewind")
CONFIG = DATA / "settings.json"
REPORTS = DATA / "rewinds"
STARTUP = r"Software\Microsoft\Windows\CurrentVersion\Run"
SETUP_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\VRCRewind.lolitskoda_is1"
APP_CHANNEL = "VRCRewind-" + hashlib.sha256(os.path.normcase(str(DATA)).encode()).hexdigest()[:24]
UPDATE_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$exe = $env:VRC_REWIND_UPDATE_EXE
$download = $env:VRC_REWIND_UPDATE_FILE
$restart = @()
if ($env:VRC_REWIND_UPDATE_BACKGROUND -eq 'yes') { $restart += '--background' }
try {
    Wait-Process -Id ([int]$env:VRC_REWIND_UPDATE_PID) -Timeout 30 -ErrorAction SilentlyContinue
    if ($env:VRC_REWIND_UPDATE_PARENT) {
        $bootloader = Get-Process -Id ([int]$env:VRC_REWIND_UPDATE_PARENT) -ErrorAction SilentlyContinue
        if ($bootloader -and $bootloader.Path -eq $exe) {
            Wait-Process -InputObject $bootloader -Timeout 30 -ErrorAction SilentlyContinue
        }
    }
    $directory = [System.IO.Path]::GetDirectoryName($exe)
    $commonArgs = '/CURRENTUSER', '/NORESTART', ('/DIR="' + $directory + '"')
    if ($env:VRC_REWIND_SETUP_LOG) { $commonArgs += ('/LOG="' + $env:VRC_REWIND_SETUP_LOG + '"') }
    try {
        $installer = Start-Process -FilePath $download -ArgumentList ($commonArgs + '/VERYSILENT' + '/SUPPRESSMSGBOXES') -Wait -PassThru
        if ($installer.ExitCode -ne 0) { throw "Background Setup exited with code $($installer.ExitCode)" }
    } catch {
        $_ | Out-File -LiteralPath $env:VRC_REWIND_UPDATE_LOG -Append
        $installer = Start-Process -FilePath $download -ArgumentList $commonArgs -Wait -PassThru
        if ($installer.ExitCode -eq 2) {
            $restart += '--skip-update'
        } elseif ($installer.ExitCode -eq 0) {
            exit 0
        } else {
            throw "Interactive Setup exited with code $($installer.ExitCode)"
        }
    }
} catch {
    $_ | Out-File -LiteralPath $env:VRC_REWIND_UPDATE_LOG -Append
    $restart += '--skip-update', '--update-failed'
} finally {
    Remove-Item -LiteralPath $download -ErrorAction SilentlyContinue
}
if ($restart.Count -gt 0) {
    Start-Process -FilePath $exe -ArgumentList $restart
} else {
    Start-Process -FilePath $exe
}
exit 0
"""


def installation_paths(root):
    paths = set()
    for registry_view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(root, SETUP_KEY, 0, winreg.KEY_READ | registry_view) as key:
                folder, _ = winreg.QueryValueEx(key, "InstallLocation")
            if isinstance(folder, str) and folder:
                executable = Path(folder) / "VRCRewind.exe"
                if executable.is_file():
                    paths.add(executable)
        except OSError:
            continue
    return sorted(paths)


def installed_executable():
    paths = installation_paths(winreg.HKEY_CURRENT_USER) + installation_paths(winreg.HKEY_LOCAL_MACHINE)
    running = Path(sys.executable)
    return running if running in paths else next(iter(paths), None)


def machine_install():
    return Path(sys.executable) in installation_paths(winreg.HKEY_LOCAL_MACHINE)


def read_manifest(url, tag):
    request = Request(url, headers={"User-Agent": "VRC-Rewind", "Cache-Control": "no-cache",
                                    "Accept": "application/vnd.github+json, application/json;q=0.9"})
    maximum = 262144 if url.startswith(RELEASE_API + "/") else 16384
    with urlopen(request, timeout=8) as response:
        raw = response.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError("The release manifest exceeded its size limit.")
    manifest = json.loads(raw)
    if not isinstance(manifest, dict):
        raise ValueError("The release manifest must contain an object.")
    published_tag = manifest.get("tag_name", "")
    if (not isinstance(published_tag, str) or not re.fullmatch(r"v\d+\.\d+\.\d+", published_tag)
            or (tag and published_tag != tag)):
        raise ValueError("The release manifest has an unexpected version.")
    assets = manifest.get("assets")
    if not isinstance(assets, list) or not all(isinstance(asset, dict) for asset in assets):
        raise ValueError("The release manifest has an invalid download list.")
    asset_details(manifest, published_tag, "VRCRewind-Setup.exe")
    return manifest


def release_manifest(tag=None, fresh=False):
    api = f"{RELEASE_API}/tags/{tag}" if tag else f"{RELEASE_API}/latest"
    urls = (api, UPDATE_MANIFEST) if fresh else (UPDATE_MANIFEST, api)
    failures = []
    for url in urls:
        try:
            return read_manifest(url, tag)
        except (OSError, ValueError) as error:
            failures.append(error)
    raise failures[-1] from failures[0]


def asset_details(release, tag, name):
    url = f"{RELEASES}/download/{tag}/{name}"
    asset = next((entry for entry in release.get("assets", [])
                  if entry.get("browser_download_url") == url and entry.get("name") == name), {})
    digest = asset.get("digest") or ""
    size = asset.get("size") or 0
    if (not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
            or type(size) is not int or not 0 < size <= 128 * 1024 * 1024):
        raise ValueError("GitHub has not provided a verifiable Windows executable.")
    return url, digest, size


def stage_download(release, tag, name, directory, suffix):
    url, digest, size = asset_details(release, tag, name)
    staged = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".vrc-rewind-", suffix=suffix,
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


def stage_setup(manifest, tag):
    directory = DATA / "setup"
    directory.mkdir(parents=True, exist_ok=True)
    return stage_download(manifest, tag, "VRCRewind-Setup.exe", directory, ".exe")


def icon_image():
    image = QImage(64, 64, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#253454"))
    painter.drawRoundedRect(QRectF(0, 0, 64, 64), 17, 17)
    painter.setBrush(QColor("#66e9c2"))
    for x in (12, 32):
        painter.drawPolygon(QPolygonF([QPointF(x, 32), QPointF(x + 20, 17), QPointF(x + 20, 47)]))
    painter.end()
    return image


def autostart(enabled):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, STARTUP) as key:
        if enabled:
            installed = installed_executable()
            if installed:
                command = [str(installed)]
            elif getattr(sys, "frozen", False):
                command = [sys.executable]
            else:
                command = [sys.executable, str(Path(__file__).resolve())]
            winreg.SetValueEx(key, "VRCRewind", 0, winreg.REG_SZ, subprocess.list2cmdline([*command, "--background"]))
        else:
            try:
                winreg.DeleteValue(key, "VRCRewind")
            except FileNotFoundError:
                pass


def label(text, style=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(style)
    return widget


def button(text, callback, style=""):
    widget = QPushButton(text)
    widget.setObjectName(style)
    widget.clicked.connect(callback)
    return widget


def section(title, description):
    view = QWidget()
    view.setObjectName("page")
    layout = QVBoxLayout(view)
    layout.setContentsMargins(28, 23, 28, 23)
    layout.setSpacing(13)
    hero = QFrame()
    hero.setObjectName("hero")
    hero_layout = QVBoxLayout(hero)
    hero_layout.setContentsMargins(23, 16, 23, 17)
    hero_layout.addWidget(label(title, "title"))
    caption = label(description, "muted")
    caption.setWordWrap(True)
    hero_layout.addWidget(caption)
    layout.addWidget(hero)
    return view, layout


def scroll_view(widget):
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setWidget(widget)
    return scroll


def panel(layout, title):
    frame = QFrame()
    frame.setObjectName("panel")
    inner = QVBoxLayout(frame)
    inner.setContentsMargins(14, 11, 14, 12)
    inner.addWidget(label(title, "heading"))
    layout.addWidget(frame)
    return inner


def make_table(headers, maximum):
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setAlternatingRowColors(True)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(29)
    for column in range(len(headers)):
        table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setSectionResizeMode(0 if len(headers) == 2 else 2, QHeaderView.ResizeMode.Stretch)
    table.setMaximumHeight(maximum)
    table.setMinimumHeight(min(140, maximum))
    return table


class ActivityBars(QWidget):
    def __init__(self, theme):
        super().__init__()
        self.values = []
        self.theme = theme
        self.setFixedHeight(60)

    def set_theme(self, theme):
        self.theme = theme
        self.update()

    def set_values(self, values):
        self.values = values
        self.update()

    def paintEvent(self, _):
        if not self.values:
            return
        painter = QPainter(self)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width = self.width() / len(self.values)
        gap = min(3, width * 0.28)
        maximum = max(self.values) or 1
        for index, value in enumerate(self.values):
            height = 3 + value / maximum * 50
            painter.setBrush(QColor(self.theme.emphasis if value else self.theme.chart_empty))
            painter.drawRoundedRect(QRectF(index * width, 58 - height, max(1, width - gap), height), 2, 2)


class App(QMainWindow):
    dispatch = Signal(str, object)

    def __init__(self, qt_app):
        super().__init__()
        self.qt_app = qt_app
        self.setWindowTitle("VRC Rewind")
        self.resize(1110, 780)
        self.setMinimumSize(820, 600)
        self.dispatch.connect(self.handle_message, Qt.ConnectionType.QueuedConnection)
        self.changed = threading.Event()
        self.rebuild = threading.Event()
        self.report_requests = queue.Queue()
        self.stop = threading.Event()
        self.history = {}
        self.recaps = {}
        self.generated = set()
        for path in REPORTS.glob("*.html"):
            period, _, stamp = path.stem.partition("-")
            if period in {"weekly", "monthly", "yearly"} and re.fullmatch(r"\d{4}-\d{2}-\d{2}", stamp):
                try:
                    date.fromisoformat(stamp)
                except ValueError:
                    continue
                self.generated.add((period.title(), stamp))
        self.scheduled = frozenset()
        self.checking = False
        self.setup_prompted = False
        self.setup_downloading = False
        self.setup_update = None
        self.period = "Weekly"
        self.rewind_selections = {}
        self.rewind_source = None
        self.rewind_sources = {}
        self.ui_ready = False
        self.pending_view = {}
        try:
            self.config = json.loads(CONFIG.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.config = {}
        self.history_defaults = default_source_paths()
        self.theme = theme_key(self.config.get("theme"))
        apply_theme(self.qt_app, THEMES[self.theme])
        if not self.config or "--background" not in sys.argv:
            self.ensure_ui()
        self.listener = QLocalServer(self)
        self.listener.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.listener.newConnection.connect(self.reveal_from_shortcut)
        self.listener.listen(APP_CHANNEL)
        icon = QIcon(QPixmap.fromImage(icon_image()))
        self.setWindowIcon(icon)
        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip("VRC Rewind")
        menu = QMenu(self)
        menu.addAction("Open dashboard", lambda: self.show_page(0, True))
        menu.addAction("Rewinds", lambda: self.show_page(1, True))
        menu.addAction("Settings", lambda: self.show_page(2, True))
        menu.addAction("LAN sync", lambda: self.show_page(3, True))
        menu.addSeparator()
        menu.addAction("Quit", self.quit)
        self.tray.setContextMenu(menu)
        self.tray.messageClicked.connect(lambda: self.show_page(2, True))
        self.tray.activated.connect(self.tray_activated)
        self.tray.show()
        if "--update-failed" in sys.argv:
            self.tray.showMessage("Rewind update did not finish",
                                  "Quit Rewind from the tray before retrying Setup. The installer log is in the setup folder.")
        if not self.config:
            self.show_page(2)
        elif self.config.get("startup") and not os.getenv("VRC_REWIND_DATA"):
            try:
                autostart(True)
            except OSError:
                logging.exception("Could not refresh Windows startup entry")
        if not self.config or "--background" not in sys.argv:
            self.show()
        self.worker_thread = threading.Thread(target=self.worker, name="Rewind activity", daemon=True)
        self.worker_thread.start()
        self.sync = LanSync(DATA / "activity.sqlite3", lambda status: self.dispatch.emit("lan-status", status))
        self.sync.configure(self.config.get("lan", {}))
        if "--skip-update" not in sys.argv and "--smoke-test" not in sys.argv:
            QTimer.singleShot(1800, self.periodic_update)
        if "--smoke-test" not in sys.argv and getattr(sys, "frozen", False):
            QTimer.singleShot(900, self.offer_setup)

    def make_ui(self):
        surface = QWidget()
        surface.setObjectName("surface")
        self.setCentralWidget(surface)
        layout = QHBoxLayout(surface)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        rail = QWidget()
        rail.setObjectName("rail")
        rail.setFixedWidth(180)
        navigation = QVBoxLayout(rail)
        navigation.setContentsMargins(13, 25, 13, 18)
        navigation.addWidget(label("VRC Rewind", "brand"))
        navigation.addWidget(label(VERSION_TAG, "muted"))
        navigation.addSpacing(22)
        self.navigation = []
        nav_group = QButtonGroup(self)
        for index, title in enumerate(("Live activity", "Rewinds", "Settings", "LAN sync")):
            item = button(title, lambda checked=False, page=index: self.show_page(page), "nav")
            item.setCheckable(True)
            nav_group.addButton(item)
            navigation.addWidget(item)
            self.navigation.append(item)
        navigation.addStretch()
        privacy = label("Local storage\nOptional LAN sync", "muted")
        navigation.addWidget(privacy)
        self.pages = QStackedWidget()
        layout.addWidget(rail)
        layout.addWidget(self.pages, 1)
        self.make_live()
        self.make_recaps()
        self.make_settings()
        self.make_lan()
        self.show_page(0)

    def ensure_ui(self):
        if self.ui_ready:
            return
        self.ui_ready = True
        self.make_ui()
        if self.setup_update:
            self.update_label.setText(f"Install {self.setup_update[0]} with Setup")
        for action, value in self.pending_view.values():
            self.handle_message(action, value)
        self.pending_view.clear()

    def make_live(self):
        view, content = section("Live activity", "World visits and players seen in your VRChat logs.")
        self.status = label("Choose your VRChat log folder in Settings.", "muted")
        self.status.setWordWrap(True)
        content.addWidget(self.status)
        self.live_stats = self.metrics(content)
        world_panel = panel(content, "Most visited worlds")
        self.worlds = make_table(("World", "Visits"), 170)
        world_panel.addWidget(self.worlds)
        activity_panel = panel(content, "Activity timeline")
        self.activity = make_table(("Local time", "Event", "World or player"), 355)
        activity_panel.addWidget(self.activity)
        content.addStretch()
        self.pages.addWidget(scroll_view(view))

    def metrics(self, content):
        row = QHBoxLayout()
        fields = []
        for name in ("Visits", "Worlds", "Players seen", "Active days"):
            frame = QFrame()
            frame.setObjectName("panel")
            tile = QVBoxLayout(frame)
            tile.setContentsMargins(13, 8, 13, 9)
            value = label("—", "metric")
            tile.addWidget(value)
            tile.addWidget(label(name, "muted"))
            row.addWidget(frame, 1)
            fields.append(value)
        content.addLayout(row)
        return fields

    def make_recaps(self):
        view, content = section("Rewinds", "Generated at local midnight on Sundays, the first of the month, and December 2.")
        controls = QHBoxLayout()
        group = QButtonGroup(self)
        for period in ("Weekly", "Monthly", "Yearly"):
            item = button(period, lambda checked=False, value=period: self.select_period(value))
            item.setCheckable(True)
            item.setChecked(period == self.period)
            group.addButton(item)
            controls.addWidget(item)
        controls.addStretch()
        self.recap_date = QComboBox()
        self.recap_date.setMinimumWidth(205)
        self.recap_date.currentIndexChanged.connect(self.render_archive)
        self.recap_date.activated.connect(self.remember_rewind_date)
        controls.addWidget(self.recap_date)
        content.addLayout(controls)
        self.history_status = label("", "muted")
        self.history_status.setWordWrap(True)
        self.history_status.hide()
        content.addWidget(self.history_status)
        self.empty = QFrame()
        self.empty.setObjectName("panel")
        empty_layout = QVBoxLayout(self.empty)
        empty_layout.setContentsMargins(15, 13, 15, 13)
        self.empty_text = label("No activity recorded for this period.", "muted")
        self.empty_text.setWordWrap(True)
        empty_layout.addWidget(self.empty_text)
        empty_layout.addWidget(button("Generate rewind", self.generate_rewind, "accent"), alignment=Qt.AlignmentFlag.AlignLeft)
        content.addWidget(self.empty)
        self.download_rewind = QPushButton("Download PNG")
        self.download_menu = QMenu(self.download_rewind)
        self.download_rewind.setMenu(self.download_menu)
        self.view_rewind = QPushButton("View full rewind")
        self.view_rewind.setCheckable(True)
        self.view_rewind.setChecked(True)
        self.view_rewind.toggled.connect(self.render_archive)
        report_controls = QHBoxLayout()
        report_controls.addWidget(self.view_rewind)
        report_controls.addWidget(self.download_rewind)
        report_controls.addStretch()
        content.addLayout(report_controls)
        self.recap_live = QWidget()
        recap_layout = QVBoxLayout(self.recap_live)
        recap_layout.setContentsMargins(0, 0, 0, 0)
        self.recap_stats = self.metrics(recap_layout)
        activity_panel = panel(recap_layout, "Recorded activity by day")
        self.bars = ActivityBars(THEMES[self.theme])
        activity_panel.addWidget(self.bars)
        world_panel = panel(recap_layout, "Worlds from VRChat logs")
        self.recap_worlds = make_table(("World", "Visits"), 175)
        world_panel.addWidget(self.recap_worlds)
        self.recap_vrcx = QWidget()
        vh = QVBoxLayout(self.recap_vrcx)
        vh.setContentsMargins(0, 0, 0, 0)
        history_panel = panel(vh, "Companion history")
        self.archive_source = QComboBox()
        self.archive_source.currentIndexChanged.connect(self.render_history_source)
        self.archive_source.activated.connect(self.select_history_source)
        history_controls = QHBoxLayout()
        history_controls.addWidget(self.archive_source)
        history_controls.addWidget(button("Refresh history", self.refresh_history))
        history_controls.addStretch()
        history_panel.addLayout(history_controls)
        self.coverage = label("", "muted")
        self.coverage.setWordWrap(True)
        history_panel.addWidget(self.coverage)
        self.archive_worlds = make_table(("World", "Visits"), 175)
        history_panel.addWidget(self.archive_worlds)
        content.addWidget(self.recap_vrcx)
        content.addWidget(self.recap_live)
        self.saved_rewind = QTextBrowser()
        self.saved_rewind.setOpenLinks(False)
        self.saved_rewind.setMinimumHeight(460)
        content.addWidget(self.saved_rewind)
        content.addStretch()
        self.pages.addWidget(scroll_view(view))
        self.refresh_dates()

    def make_settings(self):
        view, content = section("Settings", "Choose local data sources and how Rewind runs.")
        sources = panel(content, "Data sources")
        self.logs = QLineEdit(self.config.get("logs", str(DEFAULT_LOGS)))
        sources.addWidget(label("VRChat log folder", "muted"))
        logs_row = QHBoxLayout()
        logs_row.addWidget(self.logs, 1)
        logs_row.addWidget(button("Browse…", self.pick_logs))
        sources.addLayout(logs_row)
        companions = panel(content, "Companion databases")
        active = history_paths(self.config, self.history_defaults)
        self.history_fields = {}
        for key, source in HISTORY_SOURCES.items():
            row = QHBoxLayout()
            name = label(source.name, "muted")
            name.setMinimumWidth(151)
            row.addWidget(name)
            field = QLineEdit(str(active[key]) if active.get(key) else "")
            field.setPlaceholderText(source.filename if key != "nexus" else "Decrypted SQLite export")
            self.history_fields[key] = field
            row.addWidget(field, 1)
            row.addWidget(button("Browse…", lambda _=False, source_key=key: self.pick_database(source_key)))
            companions.addLayout(row)
        hint = label("Use the default locations or enter the database path or its folder. Clear a field to disable that source. "
                     "Nexus requires a decrypted export from its Privacy settings.", "muted")
        hint.setWordWrap(True)
        companions.addWidget(hint)
        behavior = panel(content, "Startup and updates")
        self.startup = QCheckBox("Start in the tray when I sign in to Windows")
        self.startup.setChecked(self.config.get("startup", True))
        self.updates = QCheckBox("Automatically install updates from GitHub")
        self.updates.setChecked(self.config.get("updates", True))
        behavior.addWidget(self.startup)
        behavior.addWidget(self.updates)
        appearance = panel(content, "Appearance")
        self.theme_choice = QComboBox()
        for key, theme in THEMES.items():
            self.theme_choice.addItem(theme.name, key)
        self.theme_choice.setCurrentIndex(self.theme_choice.findData(self.theme))
        self.theme_choice.currentIndexChanged.connect(self.select_theme)
        appearance.addWidget(self.theme_choice)
        actions = QHBoxLayout()
        actions.addWidget(button("Save settings", self.save, "accent"))
        actions.addWidget(button("Check for updates", lambda: self.check_updates(True)))
        self.update_label = button("GitHub releases", self.open_update)
        actions.addWidget(self.update_label)
        if getattr(sys, "frozen", False) and not installed_executable():
            actions.addWidget(button("Windows Setup", lambda: self.offer_setup(manual=True)))
        actions.addStretch()
        content.addLayout(actions)
        content.addStretch()
        self.pages.addWidget(scroll_view(view))

    def select_theme(self, *_):
        selected = theme_key(self.theme_choice.currentData())
        if selected == self.theme:
            return
        self.theme = selected
        apply_theme(self.qt_app, THEMES[selected])
        self.bars.set_theme(THEMES[selected])
        if self.config:
            try:
                self.write_config(dict(self.config, theme=selected))
            except OSError as error:
                QMessageBox.warning(self, "Could not save theme", str(error))

    def make_lan(self):
        view, content = section("LAN sync", "Combine activity and rewinds across your PCs by pairing them or choosing a shared activity file.")
        connection = panel(content, "Connection")
        self.lan_status = label("LAN sync is off", "muted")
        self.lan_status.setWordWrap(True)
        connection.addWidget(self.lan_status)
        self.lan_mode = QComboBox()
        self.lan_mode.addItem("Off", "off")
        self.lan_mode.addItem("Share from this PC", "host")
        self.lan_mode.addItem("Join another PC", "join")
        self.lan_mode.addItem("Use a shared file", "file")
        connection.addWidget(self.lan_mode)
        lan = self.config.get("lan", {})
        self.lan_mode.setCurrentIndex(max(0, self.lan_mode.findData(lan.get("mode", "off"))))
        self.host_box = QWidget()
        host = QVBoxLayout(self.host_box)
        host.setContentsMargins(0, 4, 0, 0)
        host.addWidget(label("This PC’s LAN address", "muted"))
        self.lan_address = QComboBox()
        host.addWidget(self.lan_address)
        host.addWidget(label("Pairing code", "muted"))
        self.host_code = QLineEdit()
        self.host_code.setReadOnly(True)
        self.host_code.setEchoMode(QLineEdit.EchoMode.Password)
        self.host_code.setPlaceholderText("Save LAN settings to create a code")
        host_actions = QHBoxLayout()
        host_actions.addWidget(self.host_code, 1)
        self.copy_code = button("Copy code", lambda: self.qt_app.clipboard().setText(self.host_code.text()))
        host_actions.addWidget(self.copy_code)
        self.reset_code = button("Reset code", self.reset_pairing)
        host_actions.addWidget(self.reset_code)
        host.addLayout(host_actions)
        host_info = label(f"Use the recommended address for PCs on your home network. Keep this PC online and copy "
                          f"the new code after changing its address. If Windows Firewall asks, allow access on "
                          f"Private networks (TCP {PORT}). Anyone with the code can join.", "muted")
        host_info.setWordWrap(True)
        host.addWidget(host_info)
        connection.addWidget(self.host_box)
        self.join_box = QWidget()
        joined = QVBoxLayout(self.join_box)
        joined.setContentsMargins(0, 4, 0, 0)
        joined.addWidget(label("Pairing code from the host PC. Pairing exchanges activity over the network.", "muted"))
        self.join_code = QLineEdit(lan.get("code", ""))
        self.join_code.setEchoMode(QLineEdit.EchoMode.Password)
        self.join_code.setPlaceholderText("Paste the code copied on the host")
        joined.addWidget(self.join_code)
        connection.addWidget(self.join_box)
        self.file_box = QWidget()
        files = QVBoxLayout(self.file_box)
        files.setContentsMargins(0, 4, 0, 0)
        files.addWidget(label("Shared Rewind activity file", "muted"))
        file_row = QHBoxLayout()
        self.sync_file = QLineEdit(lan.get("file", ""))
        self.sync_file.setPlaceholderText(r"\\computer\share\activity.rewind-sync")
        file_row.addWidget(self.sync_file, 1)
        file_row.addWidget(button("Browse…", self.pick_sync_file))
        files.addLayout(file_row)
        hint = label("Select the same writable file on each PC. A new file is created automatically. Anyone who can "
                     "read the file can see the shared activity, so use a folder with the Windows permissions you want.", "muted")
        hint.setWordWrap(True)
        files.addWidget(hint)
        connection.addWidget(self.file_box)
        connection.addWidget(button("Save LAN settings", self.save_lan, "accent"), alignment=Qt.AlignmentFlag.AlignLeft)
        local_data = panel(content, "What gets shared")
        description = label("Sync shares world visits and player activity. Pairing encrypts the network exchange. "
                            "Each PC keeps a local copy and rebuilds its reports. Raw VRChat logs, companion databases, "
                            "account data, and settings stay on their original PC.", "muted")
        description.setWordWrap(True)
        local_data.addWidget(description)
        content.addStretch()
        self.pages.addWidget(scroll_view(view))
        self.lan_mode.currentIndexChanged.connect(self.show_lan_controls)
        self.lan_address.currentIndexChanged.connect(self.show_lan_controls)
        self.refresh_addresses()

    def refresh_addresses(self):
        saved = self.lan_address.currentData() or self.config.get("lan", {}).get("address", "")
        self.lan_address.blockSignals(True)
        self.lan_address.clear()
        for index, address in enumerate(local_addresses()):
            note = " · link-local" if address.startswith("169.254.") else " · recommended" if index == 0 else ""
            self.lan_address.addItem(address + note, address)
        if (index := self.lan_address.findData(saved)) >= 0:
            self.lan_address.setCurrentIndex(index)
        self.lan_address.blockSignals(False)
        self.show_lan_controls()

    def show_lan_controls(self, *_):
        mode = self.lan_mode.currentData()
        self.host_box.setVisible(mode == "host")
        self.join_box.setVisible(mode == "join")
        self.file_box.setVisible(mode == "file")
        lan = self.config.get("lan", {})
        address = self.lan_address.currentData()
        ready = lan.get("mode") == "host" and lan.get("address") == address and bool(lan.get("secret"))
        self.host_code.setText(make_code(address, bytes.fromhex(lan["secret"])) if ready else "")
        self.copy_code.setEnabled(ready)
        self.reset_code.setEnabled(ready)

    def save_lan(self):
        if not self.config:
            QMessageBox.information(self, "LAN sync", "Save your data sources in Settings first.")
            self.show_page(2)
            return
        lan = dict(self.config.get("lan", {}), mode=self.lan_mode.currentData())
        try:
            if lan["mode"] == "host":
                address = self.lan_address.currentData()
                if not address:
                    raise ValueError("Connect this PC to a private IPv4 network, then reopen LAN sync.")
                lan.update(address=address, secret=lan.get("secret") or os.urandom(32).hex())
            elif lan["mode"] == "join":
                code = self.join_code.text().strip()
                read_code(code)
                lan["code"] = code
            elif lan["mode"] == "file":
                lan["file"] = str(shared_file_path(self.sync_file.text().strip()))
            self.apply_lan(lan)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Could not save LAN settings", str(error))

    def apply_lan(self, lan):
        self.write_config(dict(self.config, lan=lan))
        self.sync.configure(lan)
        self.show_lan_controls()

    def pick_sync_file(self):
        selected, _ = QFileDialog.getSaveFileName(
            self, "Choose or create the shared Rewind file", self.sync_file.text(),
            f"Rewind activity (*{FILE_SUFFIX})", options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if selected:
            if not Path(selected).suffix:
                selected += FILE_SUFFIX
            self.sync_file.setText(selected)

    def reset_pairing(self):
        response = QMessageBox.question(self, "Reset pairing code",
            "Other PCs will need the new code to sync with this host. Their saved activity will remain available.")
        if response == QMessageBox.StandardButton.Yes:
            try:
                self.apply_lan(dict(self.config["lan"], secret=os.urandom(32).hex()))
            except OSError as error:
                QMessageBox.warning(self, "Could not reset pairing", str(error))

    def show_page(self, index, reveal=False):
        self.ensure_ui()
        self.pages.setCurrentIndex(index)
        self.navigation[index].setChecked(True)
        if index == 3:
            self.refresh_addresses()
        if reveal:
            self.showNormal()
            self.raise_()
            self.activateWindow()
            if getattr(sys, "frozen", False):
                self.offer_setup()

    def offer_setup(self, manual=False):
        if installed_executable() or self.setup_downloading:
            return
        if not manual and (not self.config or self.config.get("keep_portable") or self.setup_prompted):
            return
        if not self.isVisible():
            self.tray.showMessage("Windows Setup is available",
                                  "Open VRC Rewind to install it for your Windows account or stay portable.")
            return
        self.setup_prompted = True
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Install VRC Rewind")
        dialog.setText("VRC Rewind is running as a portable app.")
        dialog.setInformativeText("Windows Setup adds a Start menu shortcut and keeps your current data, reports, and settings.")
        install = dialog.addButton("Download and run Setup", QMessageBox.ButtonRole.AcceptRole)
        keep = dialog.addButton("Keep portable", QMessageBox.ButtonRole.DestructiveRole)
        later = dialog.addButton("Later", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(later)
        dialog.exec()
        if dialog.clickedButton() == keep:
            if self.config:
                try:
                    self.write_config(dict(self.config, keep_portable=True))
                except OSError as error:
                    QMessageBox.warning(self, "Could not save preference", str(error))
        elif dialog.clickedButton() == install:
            self.download_setup()

    def open_update(self):
        if self.setup_update:
            tag, release, all_users = self.setup_update
            prompt = f"{tag} is ready. Continue to Windows Setup?"
            if all_users:
                prompt = f"{tag} is ready. Updating for all users requires administrator approval. Continue to Windows Setup?"
            response = QMessageBox.question(self, "Update VRC Rewind", prompt)
            if response == QMessageBox.StandardButton.Yes:
                self.download_setup(tag, release, all_users=all_users)
        else:
            webbrowser.open(RELEASES)

    def download_setup(self, tag=None, release=None, all_users=False):
        if self.setup_downloading:
            return
        self.setup_downloading = True
        self.status.setText("Downloading and verifying Windows Setup…")
        self.tray.showMessage("VRC Rewind", "Downloading and verifying Windows Setup.")

        def download():
            try:
                manifest = release if release is not None else release_manifest(tag)
                staged = stage_setup(manifest, manifest["tag_name"])
                path = staged.with_name("VRCRewind-Setup.exe")
                try:
                    staged.replace(path)
                finally:
                    staged.unlink(missing_ok=True)
                self.dispatch.emit("setup-ready", (path, all_users))
            except (OSError, ValueError):
                logging.exception("Windows Setup download failed")
                self.dispatch.emit("setup-failed", tag)
        threading.Thread(target=download, daemon=True).start()

    def tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_page(self.pages.currentIndex() if self.ui_ready else 0, True)

    def reveal_from_shortcut(self):
        connection = self.listener.nextPendingConnection()
        if connection:
            connection.disconnectFromServer()
            connection.deleteLater()
        self.show_page(self.pages.currentIndex() if self.ui_ready else 0, True)

    def closeEvent(self, event):
        if self.tray.isVisible():
            self.hide()
            event.ignore()
        else:
            self.quit()
            event.accept()

    def quit(self):
        self.stop.set()
        self.changed.set()
        self.sync.close()
        self.tray.hide()
        self.worker_thread.join(timeout=5)
        self.qt_app.quit()

    def pick_logs(self):
        selected = QFileDialog.getExistingDirectory(self, "Choose the VRChat log folder", self.logs.text())
        if selected:
            self.logs.setText(selected)

    def pick_database(self, key):
        field = self.history_fields[key]
        selected, _ = QFileDialog.getOpenFileName(self, f"Choose {HISTORY_SOURCES[key].name} database", field.text(),
                                                  "SQLite databases (*.sqlite3 *.sqlite *.db);;All files (*)")
        if selected:
            field.setText(selected)

    def save(self):
        logs = Path(self.logs.text().strip() or DEFAULT_LOGS)
        if not logs.is_dir() and logs != DEFAULT_LOGS:
            QMessageBox.warning(self, "VRChat logs", "Choose an existing folder for VRChat logs.")
            return
        databases = {}
        for key, field in self.history_fields.items():
            value = field.text().strip()
            if value:
                path = Path(value)
                if path.is_dir():
                    path /= HISTORY_SOURCES[key].filename
                if not path.is_file() and path != self.history_defaults.get(key):
                    QMessageBox.warning(self, HISTORY_SOURCES[key].name, "Choose an existing database file or clear the field.")
                    return
                value = str(path)
            databases[key] = value
        config = dict(self.config, logs=str(logs), vrcx=databases["vrcx"], history_sources=databases, startup=self.startup.isChecked(),
                      updates=self.updates.isChecked(), theme=self.theme)
        try:
            if not os.getenv("VRC_REWIND_DATA"):
                autostart(config["startup"])
            self.write_config(config)
        except OSError as error:
            QMessageBox.warning(self, "Could not save settings", str(error))
            return
        self.changed.set()
        self.show_page(0)

    def write_config(self, config):
        temp = CONFIG.with_suffix(".tmp")
        temp.write_text(json.dumps(config, indent=2), encoding="utf-8")
        temp.replace(CONFIG)
        self.config = config

    def worker(self):
        if self.stop.is_set():
            return
        scanner = LogCollector()
        history = HistoryCache()
        archive, archive_paths, archive_check = {}, None, 0
        previous_display, last_event = None, None
        published, scheduled, report_retry, last_report_day = {}, frozenset(), None, None
        try:
            with closing(open_store(DATA / "activity.sqlite3")) as db:
                while not self.stop.is_set():
                    self.changed.clear()
                    config = self.config
                    if not config:
                        self.changed.wait()
                        continue
                    now = time.monotonic()
                    today = date.today()
                    rebuild = self.rebuild.is_set()
                    if rebuild:
                        self.rebuild.clear()
                    paths = history_paths(config, self.history_defaults)
                    archive_changed = False
                    if rebuild or paths != archive_paths or now >= archive_check:
                        configured = config.get("history_sources")
                        missing_sources = {"vrcx"}
                        if isinstance(configured, dict):
                            missing_sources.update(key for key, value in configured.items()
                                                   if value and paths.get(key) != self.history_defaults.get(key))
                        fresh = history.refresh(paths, now, force=rebuild, missing_sources=missing_sources)
                        archive_changed = fresh != archive
                        if archive_changed:
                            archive = fresh
                        archive_paths, archive_check = paths, now + 30
                    if self.stop.is_set():
                        return
                    delay = 12
                    try:
                        before = db.total_changes
                        count = scanner.collect(db, Path(config["logs"]))
                        if db.total_changes != before:
                            delay = 4
                        newest = db.execute("SELECT coalesce(max(seq),0) FROM shared_events").fetchone()[0]
                        live_changed = newest != last_event
                        if live_changed:
                            summary, recaps = live_data(db, include_recaps=True)
                            last_event = newest
                            delay = 4
                        if (live_changed or archive_changed or today != last_report_day
                                or (report_retry is not None and now >= report_retry)):
                            report_retry = None
                            due = scheduled_periods(today, recaps.keys() | archive.keys())
                            for key in due:
                                data = recaps.get(key), archive.get(key)
                                if published.get(key) != data:
                                    try:
                                        save_report(REPORTS, *key, *data)
                                        published[key] = data
                                    except OSError:
                                        report_retry = now + 60
                                        logging.warning("Could not refresh local HTML reports.")
                                        break
                            last_report_day = today
                            scheduled = frozenset(published)
                        while not self.report_requests.empty():
                            key = self.report_requests.get_nowait()
                            try:
                                path = save_report(REPORTS, *key, recaps.get(key), archive.get(key))
                                self.dispatch.emit("report", (key, path))
                            except OSError as error:
                                self.dispatch.emit("notice", f"Could not write the HTML report. {error}")
                        status = f"Watching {count} VRChat log file(s)" if count else "Waiting for VRChat logs"
                        display = (status, history.errors, today, scheduled)
                        if live_changed or archive_changed or display != previous_display:
                            self.dispatch.emit("data", (summary, recaps, archive, status, history.errors, display[3]))
                        previous_display = display
                    except (OSError, sqlite3.Error) as error:
                        status = f"Could not read live activity. Retrying. {error}"
                        if status != previous_display:
                            self.dispatch.emit("status", status)
                        previous_display = status
                    midnight = datetime.combine(today + timedelta(days=1), local_time.min).timestamp()
                    self.changed.wait(min(delay, max(0.05, midnight - time.time())))
        except sqlite3.Error as error:
            self.dispatch.emit("status", f"Could not open local activity storage. {error}")

    @staticmethod
    def fill(table, rows):
        snapshot = tuple(tuple(row) for row in rows)
        if getattr(table, "snapshot", None) == snapshot:
            return
        table.setRowCount(len(snapshot))
        for row, values in enumerate(snapshot):
            for column, value in enumerate(values):
                table.setItem(row, column, QTableWidgetItem(str(value)))
        table.snapshot = snapshot

    def select_period(self, period):
        self.period = period
        self.view_rewind.blockSignals(True)
        self.view_rewind.setChecked(True)
        self.view_rewind.blockSignals(False)
        self.refresh_dates()

    def remember_rewind_date(self, *_):
        self.rewind_selections[self.period] = self.recap_date.currentData()

    def refresh_history(self):
        self.rebuild.set()
        self.changed.set()

    def select_history_source(self, *_):
        self.rewind_source = self.archive_source.currentData()
        dates = self.rewind_sources.get(self.rewind_source, ())
        if dates and self.recap_date.currentData() not in dates:
            self.rewind_selections[self.period] = max(dates)
            self.refresh_dates()
        else:
            self.render_history_source()

    def refresh_dates(self):
        current = period_starts(date.today())[self.period]
        self.rewind_sources = {}
        for (period, stamp), sources in self.history.items():
            if period == self.period:
                for source in sources:
                    self.rewind_sources.setdefault(source, set()).add(stamp)
        recorded = {stamp for period, stamp in self.recaps.keys() | self.history.keys() if period == self.period}
        available = recorded | {stamp for period, stamp in self.scheduled | self.generated
                                if period == self.period} | {current}
        selection = self.rewind_selections.get(self.period)
        self.recap_date.blockSignals(True)
        self.recap_date.clear()
        for stamp in sorted(available, reverse=True):
            start = date.fromisoformat(stamp)
            if self.period == "Weekly":
                end = start + timedelta(days=6)
                formatted = f"{start:%b %d} – {end:%b %d, %Y}"
            elif self.period == "Monthly":
                formatted = start.strftime("%B %Y")
            else:
                formatted = str(start.year)
            self.recap_date.addItem(formatted + ("  ·  Current" if stamp == current else ""), stamp)
        if selection not in available:
            companion_dates = self.rewind_sources.get(self.rewind_source)
            if not companion_dates and self.rewind_sources:
                companion_dates = set().union(*self.rewind_sources.values())
            selection = max(companion_dates or recorded, default=current)
        self.recap_date.setCurrentIndex(self.recap_date.findData(selection))
        self.recap_date.blockSignals(False)
        self.render_archive()

    def generate_rewind(self):
        if not self.config:
            self.show_page(2)
            return
        key = self.period, self.recap_date.currentData()
        self.report_requests.put(key)
        if key not in self.recaps and key not in self.history:
            self.rebuild.set()
        self.changed.set()

    def render_archive(self, *_):
        stamp = self.recap_date.currentData()
        key = self.period, stamp
        recap = self.recaps.get(key)
        history = self.history.get(key)
        generated = key in self.generated or key in self.scheduled
        show_full = self.view_rewind.isChecked() and bool(recap or history)
        self.empty.setVisible(not recap and not history and not generated)
        self.download_rewind.setVisible(bool(recap or history or generated))
        self.view_rewind.setVisible(bool(recap or history))
        self.view_rewind.setText("Back to summary" if show_full else "View full rewind")
        self.recap_live.setVisible(bool(recap) and not show_full)
        self.recap_vrcx.setVisible(bool(self.rewind_sources) and not show_full)
        archived = ""
        if generated and not recap and not history and stamp:
            try:
                saved_html = (REPORTS / f"{self.period.lower()}-{stamp}.html").read_text(encoding="utf-8")
                archived = saved_html.partition("<main>")[2].partition("</main>")[0]
            except (OSError, UnicodeError):
                pass
        self.saved_rewind.setVisible(bool(archived or (show_full and (recap or history))))
        if not stamp:
            return
        sections = image_sections(*key, recap, history)
        if archived or show_full:
            self.saved_rewind.setHtml(rewind_markup(*key, sections.values(), archived))
        self.download_menu.clear()
        self.download_menu.addAction("Full rewind", lambda: self.export_rewind(key, sections, archived))
        if sections:
            individual = self.download_menu.addMenu("Individual sections")
            individual.addAction("Save all sections", lambda: self.export_rewind(key, sections, separate=True))
            for name, (title, _, _) in sections.items():
                individual.addAction(title, lambda checked=False, name=name:
                                     self.export_rewind(key, {name: sections[name]}, suffix=name))
        if recap:
            for field, value in zip(self.recap_stats, recap[:4]):
                field.setText(f"{value:,}")
            self.fill(self.recap_worlds, recap[4])
            bins = activity_bins(self.period, date.fromisoformat(stamp), recap[5])
            self.bars.set_values([count for _, count in bins])
            self.bars.setToolTip("Events by week" if self.period == "Yearly" else "Events by day")
        if self.rewind_sources:
            selected = self.rewind_source
            if selected not in self.rewind_sources:
                selected = next(iter(history or self.rewind_sources))
            self.archive_source.blockSignals(True)
            self.archive_source.clear()
            for source, metadata in HISTORY_SOURCES.items():
                if source in self.rewind_sources:
                    self.archive_source.addItem(metadata.name, source)
            self.archive_source.setCurrentIndex(self.archive_source.findData(selected))
            self.archive_source.blockSignals(False)
            self.render_history_source()

    def export_rewind(self, key, sections, archived="", *, suffix="", separate=False):
        basename = f"VRC-Rewind-{key[0].lower()}-{key[1]}"
        try:
            if separate:
                folder = QFileDialog.getExistingDirectory(self, "Choose a folder for rewind sections")
                if folder:
                    for name, section in sections.items():
                        path = Path(folder) / f"{basename}-{name}.png"
                        if path.exists() and QMessageBox.question(self, "Replace image", f"Replace {path.name}?") != QMessageBox.StandardButton.Yes:
                            continue
                        save_rewind_image(path, *key, [section])
            else:
                filename = f"{basename}-{suffix}.png" if suffix else f"{basename}.png"
                selected, _ = QFileDialog.getSaveFileName(self, "Save rewind image", filename, "PNG image (*.png)")
                if selected:
                    path = Path(selected)
                    if path.suffix.lower() != ".png":
                        path = path.with_suffix(".png")
                    save_rewind_image(path, *key, sections.values(), archived)
        except OSError as error:
            QMessageBox.warning(self, "Could not save rewind image", str(error))

    def render_history_source(self, *_):
        period = self.period, self.recap_date.currentData()
        source = self.history.get(period, {}).get(self.archive_source.currentData())
        if source:
            self.coverage.setText("   ·   ".join(f"{value:,} {name.lower()}" for name, value in source["counts"].items()))
            self.fill(self.archive_worlds, source["worlds"])
            self.archive_worlds.setVisible(bool(source["worlds"]))
        else:
            self.coverage.setText("No activity from this source in the selected period. Choose another date or source.")
            self.archive_worlds.hide()

    def handle_message(self, action, value):
        if not self.ui_ready and action in {"data", "status", "lan-status", "update"}:
            self.pending_view.pop(action, None)
            self.pending_view[action] = action, value
            return
        if action == "quit":
            self.quit()
            return
        if action == "data":
            live, recaps, history, status, archive_error, scheduled = value
            self.status.setText(status + (f"   ·   {archive_error}" if archive_error else ""))
            self.history_status.setText(archive_error)
            self.history_status.setVisible(bool(archive_error))
            for field, number in zip(self.live_stats, live[:4]):
                field.setText(f"{number:,}")
            self.fill(self.worlds, live[4])
            labels = {"visit": "World visit", "joined": "Player joined", "left": "Player left"}
            self.fill(self.activity, [(stamp.replace("T", " "), labels[kind], title)
                                      for stamp, kind, title in live[5]])
            today = date.today()
            if (recaps is not self.recaps or history != self.history or self.scheduled != scheduled
                    or today != getattr(self, "today", None)):
                self.recaps, self.history, self.today, self.scheduled = recaps, history, today, scheduled
                self.refresh_dates()
        elif action == "status":
            self.status.setText(value)
        elif action == "lan-status":
            self.lan_status.setText(value)
        elif action == "update":
            self.tray.setToolTip(f"VRC Rewind — {value} available")
            self.update_label.setText(f"Download {value} on GitHub")
        elif action == "setup-update":
            tag, manifest, manual, all_users = value
            already_available = self.setup_update and self.setup_update[0] == tag
            self.setup_update = tag, manifest, all_users
            if self.ui_ready:
                self.update_label.setText(f"Install {tag} with Setup")
            if manual:
                self.open_update()
            elif not already_available:
                self.tray.showMessage("VRC Rewind update available", f"Open Settings to install {tag} with Windows Setup.")
        elif action == "notice":
            QMessageBox.information(self, "VRC Rewind", value)
        elif action == "update-failed":
            response = QMessageBox.question(self, "VRC Rewind update", f"{value}\n\nOpen GitHub Releases?")
            if response == QMessageBox.StandardButton.Yes:
                webbrowser.open(RELEASES)
        elif action == "report":
            key, _ = value
            self.generated.add(key)
            self.render_archive()
        elif action == "setup-ready":
            self.launch_setup(*value)
        elif action == "setup-failed":
            self.setup_downloading = False
            response = QMessageBox.question(self, "Windows Setup",
                "Setup could not be downloaded or verified. Open the GitHub release page?")
            if response == QMessageBox.StandardButton.Yes:
                webbrowser.open(f"{RELEASES}/tag/{value}" if value else RELEASES)
        elif action == "install":
            self.install(*value)
        elif action == "update-done":
            self.checking = False


    def periodic_update(self):
        if self.config.get("updates", True):
            self.check_updates(False)
        QTimer.singleShot(6 * 60 * 60 * 1000, self.periodic_update)

    def check_updates(self, manual):
        if self.checking or self.setup_downloading:
            return
        self.checking = True

        def check():
            try:
                release = release_manifest(fresh=manual)
                tag = release.get("tag_name", "")
                match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", tag)
                version = tuple(map(int, match.groups())) if match else ()
                if version > VERSION:
                    if not getattr(sys, "frozen", False):
                        self.dispatch.emit("update", tag)
                    else:
                        all_users = machine_install()
                        registered_for_user = Path(sys.executable) in installation_paths(winreg.HKEY_CURRENT_USER)
                        if registered_for_user and not all_users:
                            staged = stage_setup(release, tag)
                            self.dispatch.emit("install", (tag, staged, manual))
                        else:
                            self.dispatch.emit("setup-update", (tag, release, manual, all_users))
                elif manual:
                    self.dispatch.emit("notice", "You’re running the latest published version.")
            except HTTPError as error:
                logging.warning("GitHub update request returned HTTP %s", error.code)
                if manual:
                    self.dispatch.emit("update-failed", f"GitHub returned HTTP {error.code} during the update check.")
            except (OSError, ValueError):
                logging.exception("GitHub update failed")
                if manual:
                    self.dispatch.emit("update-failed", "Rewind could not download or verify the update.")
            finally:
                self.dispatch.emit("update-done", None)
        threading.Thread(target=check, daemon=True).start()

    def launch_setup(self, path, all_users=False):
        try:
            command = [str(path), "/ALLUSERS"] if all_users else [str(path)]
            subprocess.Popen(command, env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))
        except OSError as error:
            self.setup_downloading = False
            QMessageBox.warning(self, "Could not run Windows Setup", str(error))
            return
        self.quit()

    def install(self, tag, staged, manual):
        if not manual and not self.config.get("updates", True):
            staged.unlink(missing_ok=True)
            return
        environment = os.environ.copy()
        environment.update(
            VRC_REWIND_UPDATE_EXE=sys.executable,
            VRC_REWIND_UPDATE_FILE=str(staged),
            VRC_REWIND_UPDATE_PID=str(os.getpid()),
            VRC_REWIND_UPDATE_PARENT=str(os.getppid()),
            VRC_REWIND_UPDATE_BACKGROUND="yes" if not self.isVisible() else "no",
            VRC_REWIND_UPDATE_LOG=str(DATA / "app.log"),
            VRC_REWIND_SETUP_LOG=str(staged.parent / "last-install.log"),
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
            self.dispatch.emit("notice", f"Could not install {tag}. You can download it from GitHub Releases.")
            return
        self.dispatch.emit("quit", None)

if __name__ == "__main__":
    DATA.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=DATA / "app.log", level=logging.WARNING)
    mutex_name = "Local\\" + APP_CHANNEL
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    mutex = kernel.CreateMutexW(None, False, mutex_name)
    if ctypes.get_last_error() == 183:
        if "--background" not in sys.argv:
            qt_app = QApplication(sys.argv)
            client = QLocalSocket()
            client.connectToServer(APP_CHANNEL)
            client.waitForConnected(2500)
    else:
        try:
            qt_app = QApplication(sys.argv)
            qt_app.setQuitOnLastWindowClosed(False)
            app = App(qt_app)
            if "--smoke-test" in sys.argv:
                QTimer.singleShot(1200, app.quit)
            sys.exit(qt_app.exec())
        except Exception:
            logging.exception("VRC Rewind failed")
            raise
