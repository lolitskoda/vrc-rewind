import ctypes
from datetime import date, datetime, time as local_time, timedelta
import base64
import hashlib
import json
import logging
import os
import queue
import random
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
    QSizePolicy, QTableWidgetItem, QToolTip, QVBoxLayout, QWidget,
)
from collector import DEFAULT_LOGS, LogCollector, live_data, open_store
from cloud_backup import STORAGE_ESTIMATE, backup_files, backup_target, detected_folders, import_cloud_backups, save_backup
from history_sources import HISTORY_SOURCES, combined_history, default_source_paths, history_paths, import_history
from recap_schedule import comparison_period, period_deadline, period_starts, scheduled_periods
from lan_sync import FILE_SUFFIX, PORT, LanSync, local_addresses, make_code, read_code, shared_file_path
from png_style import PngAppearanceDialog, export_style, read_styles
from report import save_daily_csv, save_report
from report_image import hidden_names, image_sections, render_rewind_image, save_rewind_image, sessions_card
from themes import THEMES, apply_theme, theme_key

VERSION = (2, 0, 2, 0)
REWIND_PERIODS = ("Weekly", "Monthly", "Yearly")
REPO = "lolitskoda/vrc-rewind"
RELEASES = f"https://github.com/{REPO}/releases"
UPDATE_MANIFEST = f"https://raw.githubusercontent.com/{REPO}/version-updates/rewind-update.json"
OPTIMIZATION_MANIFEST = f"https://raw.githubusercontent.com/{REPO}/optimization-updates/rewind-update.json"
RELEASE_API = f"https://api.github.com/repos/{REPO}/releases"
VERSION_TAG = "v" + ".".join(map(str, VERSION))
RELEASE_LIST = f"{RELEASE_API}?per_page=20"
VERSION_PATTERN = re.compile(r"v\d{1,9}\.\d{1,9}\.\d{1,9}\.\d{1,9}")
DATA = Path(os.getenv("VRC_REWIND_DATA") or Path(os.environ["LOCALAPPDATA"]) / "VRCRewind")
CONFIG = DATA / "settings.json"
REPORTS = DATA / "rewinds"
UPDATE_CHECK_INTERVAL = 10 * 60 * 1000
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


def read_release_json(url):
    request = Request(url, headers={"User-Agent": "VRC-Rewind", "Cache-Control": "no-cache",
                                    "Accept": "application/vnd.github+json, application/json;q=0.9"})
    maximum = 524288 if url.startswith(RELEASE_API) else 16384
    with urlopen(request, timeout=8) as response:
        raw = response.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError("The release manifest exceeded its size limit.")
    return json.loads(raw)


def release_version(tag):
    if isinstance(tag, str) and VERSION_PATTERN.fullmatch(tag):
        return tuple(map(int, tag[1:].split(".")))
    return ()


def validate_manifest(manifest, tag, channel):
    if not isinstance(manifest, dict):
        raise ValueError("The release manifest must contain an object.")
    published_tag = manifest.get("tag_name", "")
    version = release_version(published_tag)
    if (not version or (tag and published_tag != tag)
            or (not tag and channel == "optimized" and version[2:] != (0, 0))):
        raise ValueError("The release manifest has an unexpected version.")
    assets = manifest.get("assets")
    if not isinstance(assets, list) or not all(isinstance(asset, dict) for asset in assets):
        raise ValueError("The release manifest has an invalid download list.")
    asset_details(manifest, published_tag, "VRCRewind-Setup.exe")
    return manifest


def read_manifest(url, tag, channel="all"):
    result = read_release_json(url)
    if url != RELEASE_LIST:
        return validate_manifest(result, tag, channel)
    if not isinstance(result, list):
        raise ValueError("GitHub did not return a release list.")
    releases = [entry for entry in result if isinstance(entry, dict)
                and not entry.get("draft") and not entry.get("prerelease")]
    for entry in sorted(releases, key=lambda item: release_version(item.get("tag_name")), reverse=True):
        try:
            return validate_manifest(entry, tag, channel)
        except ValueError:
            continue
    raise ValueError("No supported release was found.")


def release_manifest(tag=None, fresh=False, channel="all"):
    api = f"{RELEASE_API}/tags/{tag}" if tag else RELEASE_LIST
    feed = OPTIMIZATION_MANIFEST if channel == "optimized" and not tag else UPDATE_MANIFEST
    urls = (api, feed) if fresh else (feed, api)
    failures = []
    for url in urls:
        try:
            return read_manifest(url, tag, channel)
        except (OSError, ValueError) as error:
            failures.append(error)
    raise failures[-1] from failures[0]


def update_channel(config):
    return "optimized" if config.get("update_channel") == "optimized" else "all"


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


def claim_daily_update(marker, today):
    try:
        if marker.is_file() and marker.read_text(encoding="ascii").strip() >= today.isoformat():
            return False
        temporary = marker.with_suffix(".tmp")
        temporary.write_text(today.isoformat(), encoding="ascii")
        temporary.replace(marker)
        return True
    except (OSError, UnicodeError):
        logging.warning("Could not save the daily update schedule.", exc_info=True)
        return False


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


class RewindPreview(QLabel):
    width_changed = Signal()
    day_clicked = Signal(str)

    def __init__(self):
        super().__init__()
        self.setScaledContents(True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.aspect = 1.0
        self.day_regions = {}
        self.hovered_day = None
        self.setMouseTracking(True)
        self.setAccessibleName("Combined rewind report")

    def set_image(self, image, day_regions):
        self.aspect = image.height() / image.width()
        self.day_regions = day_regions
        self.hovered_day = None
        self.unsetCursor()
        self.setPixmap(QPixmap.fromImage(image))
        self.setFixedHeight(round(self.width() * self.aspect))

    def day_at(self, position):
        if not self.day_regions or not self.width() or not self.height():
            return None
        pixmap = self.pixmap()
        point = QPointF(position.x() * pixmap.width() / self.width(),
                        position.y() * pixmap.height() / self.height())
        return next(((day, count) for day, (rect, count) in self.day_regions.items()
                     if rect.contains(point)), None)

    def mousePressEvent(self, event):
        hit = self.day_at(event.position())
        if event.button() == Qt.MouseButton.LeftButton and hit:
            QToolTip.hideText()
            self.day_clicked.emit(hit[0])
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        hit = self.day_at(event.position())
        if hit != self.hovered_day:
            self.hovered_day = hit
            if hit:
                day, count = hit
                self.setCursor(Qt.CursorShape.PointingHandCursor)
                QToolTip.showText(event.globalPosition().toPoint(),
                                  f"{date.fromisoformat(day):%b %d, %Y} · {count:,} recorded events", self)
            else:
                QToolTip.hideText()
                self.unsetCursor()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self.hovered_day = None
        self.unsetCursor()
        QToolTip.hideText()
        super().leaveEvent(event)

    def resizeEvent(self, event):
        if event.size().width() != event.oldSize().width():
            self.setFixedHeight(round(event.size().width() * self.aspect))
            self.width_changed.emit()
        super().resizeEvent(event)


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
        self.rewind_refresh = threading.Event()
        self.backup_requested = threading.Event()
        self.cloud_prompted = False
        self.rebuild = threading.Event()
        self.report_requests = queue.Queue()
        self.stop = threading.Event()
        self.history = {}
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
        self.check_channel_after_update = False
        self.setup_prompted = False
        self.setup_downloading = False
        self.setup_update = None
        self.available_version = ""
        self.period = "Weekly"
        self.rewind_selections = {}
        self.preview_data = None
        self.ui_ready = False
        self.pending_view = {}
        self.tray_rewind = None
        try:
            self.config = json.loads(CONFIG.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.config = {}
        try:
            selected_backup = json.loads((DATA / "cloud-backup.json").read_bytes())["folder"]
            self.cloud_folder = Path(selected_backup) if selected_backup else None
            self.cloud_prompted = True
        except (OSError, ValueError, TypeError, KeyError):
            self.cloud_folder = None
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
        self.tray.messageClicked.connect(self.open_tray_message)
        self.tray.activated.connect(self.tray_activated)
        self.tray.show()
        if "--update-failed" in sys.argv:
            self.show_tray_message("Rewind update did not finish",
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
        self.sync = LanSync(DATA / "activity.sqlite3", self.publish_lan_status)
        self.sync.configure(self.config.get("lan", {}))
        if "--smoke-test" not in sys.argv:
            QTimer.singleShot(UPDATE_CHECK_INTERVAL if "--skip-update" in sys.argv else 1800, self.periodic_update)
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
        self.version_button = button(VERSION_TAG, self.focus_update_settings)
        self.version_button.setToolTip("Open update settings")
        navigation.addWidget(self.version_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.version_status = label("Outdated", "muted")
        self.version_status.setVisible(bool(self.available_version))
        navigation.addWidget(self.version_status)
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
        self.download_rewind = QPushButton("Export")
        self.download_menu = QMenu(self.download_rewind)
        self.download_rewind.setMenu(self.download_menu)
        report_controls = QHBoxLayout()
        report_controls.addWidget(self.download_rewind)
        report_controls.addWidget(button("Sync history now", self.refresh_history))
        self.explore = QComboBox()
        self.explore.setAccessibleName("Explore rewind section")
        self.explore.currentIndexChanged.connect(self.render_archive)
        report_controls.addWidget(self.explore)
        self.explore_day = QComboBox()
        self.explore_day.setAccessibleName("Explore a date")
        self.explore_day.currentIndexChanged.connect(self.render_archive)
        report_controls.addWidget(self.explore_day)
        self.surprise = button("Surprise me", self.surprise_day)
        report_controls.addWidget(self.surprise)
        report_controls.addStretch()
        content.addLayout(report_controls)
        self.hide_export_names = QCheckBox("Hide names and titles in PNG exports")
        content.addWidget(self.hide_export_names)
        self.saved_rewind = RewindPreview()
        self.saved_rewind.day_clicked.connect(self.focus_calendar_day)
        self.preview_resize = QTimer(self)
        self.preview_resize.setSingleShot(True)
        self.preview_resize.setInterval(90)
        self.preview_resize.timeout.connect(self.render_archive)
        self.saved_rewind.width_changed.connect(self.preview_resize.start)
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
        sources.addWidget(label("Your VRChat display name (optional)", "muted"))
        self.own_name = QLineEdit(self.config.get("own_display_name", ""))
        self.own_name.setPlaceholderText("Used to exclude you from Most-seen person")
        sources.addWidget(self.own_name)
        companions = panel(content, "Companion databases")
        active = history_paths(self.config, self.history_defaults)
        self.history_fields = {}
        for key, source in HISTORY_SOURCES.items():
            row = QHBoxLayout()
            name = label(source.name, "muted")
            name.setMinimumWidth(151)
            row.addWidget(name)
            if key not in {"vrcx", "vrcx0"}:
                note = label("Not tested", "muted")
                note.setToolTip("This companion has not been verified with a real database.")
                row.addWidget(note)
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
        cloud = panel(content, "Cloud database backup")
        cloud_info = label(STORAGE_ESTIMATE, "muted")
        cloud_info.setWordWrap(True)
        cloud.addWidget(cloud_info)
        self.cloud_destination = label("", "muted")
        self.cloud_destination.setWordWrap(True)
        cloud.addWidget(self.cloud_destination)
        self.cloud_status = label("", "muted")
        self.cloud_status.setWordWrap(True)
        cloud.addWidget(self.cloud_status)
        self.cloud_sync_status = label("", "muted")
        self.cloud_sync_status.setWordWrap(True)
        cloud.addWidget(self.cloud_sync_status)
        cloud_actions = QHBoxLayout()
        cloud_actions.addWidget(button("Choose backup folder…", self.choose_cloud_folder))
        self.backup_button = button("Sync and back up now", self.request_cloud_backup)
        cloud_actions.addWidget(self.backup_button)
        self.disable_backup_button = button("Turn off backup", lambda: self.set_cloud_folder(None))
        cloud_actions.addWidget(self.disable_backup_button)
        cloud_actions.addStretch()
        cloud.addLayout(cloud_actions)
        self.show_cloud_destination()
        behavior = panel(content, "Startup and updates")
        self.startup = QCheckBox("Start in the tray when I sign in to Windows")
        self.startup.setChecked(self.config.get("startup", True))
        self.updates = QCheckBox("Automatically install updates once a day")
        self.updates.setChecked(self.config.get("updates", True))
        behavior.addWidget(self.startup)
        behavior.addWidget(self.updates)
        behavior.addWidget(label("Update releases", "muted"))
        self.update_channel_choice = QComboBox()
        self.update_channel_choice.addItem("All updates", "all")
        self.update_channel_choice.addItem("Optimization releases only", "optimized")
        self.update_channel_choice.setCurrentIndex(self.update_channel_choice.findData(update_channel(self.config)))
        behavior.addWidget(self.update_channel_choice)
        update_hint = label("Optimization-only receives the next optimization build, including the changes it bundles.", "muted")
        update_hint.setWordWrap(True)
        behavior.addWidget(update_hint)
        notifications = panel(content, "Rewind notifications")
        self.rewind_notification_checks = {}
        enabled = self.config.get("rewind_notifications", {})
        for period in REWIND_PERIODS:
            checkbox = QCheckBox(f"Notify me when my {period.lower()} rewind is ready")
            checkbox.setChecked(enabled.get(period, True))
            notifications.addWidget(checkbox)
            self.rewind_notification_checks[period] = checkbox
        appearance = panel(content, "Appearance")
        self.theme_choice = QComboBox()
        for key, theme in THEMES.items():
            self.theme_choice.addItem(theme.name, key)
        self.theme_choice.setCurrentIndex(self.theme_choice.findData(self.theme))
        self.theme_choice.currentIndexChanged.connect(self.select_theme)
        appearance.addWidget(self.theme_choice)
        actions = QHBoxLayout()
        actions.addWidget(button("Save settings", self.save, "accent"))
        self.check_update_button = button("Check for updates", lambda: self.check_updates(True))
        actions.addWidget(self.check_update_button)
        self.update_label = button("GitHub releases", self.open_update)
        actions.addWidget(self.update_label)
        if getattr(sys, "frozen", False) and not installed_executable():
            actions.addWidget(button("Windows Setup", lambda: self.offer_setup(manual=True)))
        actions.addStretch()
        content.addLayout(actions)
        content.addStretch()
        self.pages.addWidget(scroll_view(view))

    def focus_update_settings(self):
        self.show_page(2)
        target = self.update_label if self.setup_update else self.check_update_button
        self.pages.widget(2).ensureWidgetVisible(target)
        target.setFocus(Qt.FocusReason.OtherFocusReason)

    def select_theme(self, *_):
        selected = theme_key(self.theme_choice.currentData())
        if selected == self.theme:
            return
        self.theme = selected
        apply_theme(self.qt_app, THEMES[selected])
        self.render_archive()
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
        self.lan_history = QCheckBox("Share imported rewind history")
        self.lan_history.setChecked(bool(lan.get("history")))
        connection.addWidget(self.lan_history)
        lan_actions = QHBoxLayout()
        lan_actions.addWidget(button("Save LAN settings", self.save_lan, "accent"))
        lan_actions.addWidget(button("Sync now", self.sync_lan_now))
        lan_actions.addStretch()
        connection.addLayout(lan_actions)
        local_data = panel(content, "What gets shared")
        description = label("Sync shares world visits and player activity. Enable history sharing on both PCs for imported "
                            "activity, avatar history, and recorded media and invite events. Pairing encrypts the exchange. "
                            "Raw logs, original companion files, and settings stay on their original PC.", "muted")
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
        self.lan_history.setEnabled(mode != "off")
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
        if self.lan_history.isChecked() and lan["mode"] != "off":
            lan["history"] = True
        else:
            lan.pop("history", None)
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
        if index == 1:
            self.rewind_refresh.set()
            self.changed.set()
        if index == 3:
            self.refresh_addresses()
        if reveal:
            self.showNormal()
            self.raise_()
            self.activateWindow()
            if getattr(sys, "frozen", False):
                self.offer_setup()

    def offer_setup(self, manual=False):
        installed = installed_executable()
        if installed == Path(sys.executable):
            self.offer_cloud_backup()
        if installed or self.setup_downloading:
            return
        if not manual and (not self.config or self.config.get("keep_portable") or self.setup_prompted):
            return
        if not self.isVisible():
            self.show_tray_message("Windows Setup is available",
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

    def offer_cloud_backup(self):
        if self.cloud_prompted or not self.isVisible():
            return
        self.cloud_prompted = True
        folders = detected_folders()
        existing = len(backup_files(folders[0][1])) if folders else 0
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Cloud database backup")
        dialog.setText("Would you like to back up your Rewind database to cloud storage?")
        dialog.setInformativeText(
            ("Rewind found existing database backups in your cloud folder. "
             if existing else "Rewind can keep a separate cloud backup for each PC. ")
            + "It reads the backups in the chosen folder and combines their history with this PC's rewind. "
            + STORAGE_ESTIMATE
        )
        detected = None
        if folders:
            verb = "Use backups in" if existing else "Back up to"
            detected = dialog.addButton(f"{verb} {folders[0][0]}", QMessageBox.ButtonRole.AcceptRole)
        browse = dialog.addButton("Choose a folder…", QMessageBox.ButtonRole.ActionRole)
        local = dialog.addButton("Keep local only", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(local)
        dialog.exec()
        selected = dialog.clickedButton()
        if detected is not None and selected == detected:
            self.set_cloud_folder(folders[0][1])
        elif selected == browse:
            self.choose_cloud_folder()
        elif selected == local:
            self.set_cloud_folder(None)

    def choose_cloud_folder(self):
        folders = detected_folders()
        suggested = self.cloud_folder or (folders[0][1] if folders else Path.home())
        selected = QFileDialog.getExistingDirectory(self, "Choose a cloud backup folder", str(suggested))
        if selected:
            self.set_cloud_folder(Path(selected))

    def set_cloud_folder(self, folder):
        state = DATA / "cloud-backup.json"
        temporary = state.with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps({"folder": str(folder) if folder else None}), encoding="utf-8")
            temporary.replace(state)
        except OSError as error:
            QMessageBox.warning(self, "Could not save backup settings", str(error))
            return
        self.cloud_folder = folder
        self.cloud_prompted = True
        self.show_cloud_destination()
        if folder:
            self.request_cloud_backup()
        else:
            self.cloud_status.clear()
            self.cloud_sync_status.clear()

    def show_cloud_destination(self):
        folder = self.cloud_folder
        self.cloud_destination.setText(f"Backup and history sync folder · {folder}" if folder else "Cloud backup is off.")
        self.backup_button.setEnabled(bool(folder))
        self.disable_backup_button.setEnabled(bool(folder))

    def request_cloud_backup(self):
        self.cloud_status.setText("Cloud sync and backup queued…")
        self.backup_requested.set()
        self.changed.set()

    def open_update(self):
        if self.setup_update:
            tag, release, all_users = self.setup_update
            if not all_users and Path(sys.executable) in installation_paths(winreg.HKEY_CURRENT_USER):
                self.check_updates(True)
                return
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
        self.show_tray_message("VRC Rewind", "Downloading and verifying Windows Setup.")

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

    def show_tray_message(self, title, body, rewind=None):
        self.tray_rewind = rewind
        self.tray.showMessage(title, body)

    def open_tray_message(self):
        if self.tray_rewind is None:
            self.show_page(2, True)
            return
        period, stamp = self.tray_rewind
        self.show_page(1, True)
        self.rewind_selections[period] = stamp
        self.select_period(period)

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
        prior_channel = update_channel(self.config)
        config = dict(self.config, logs=str(logs), vrcx=databases["vrcx"], history_sources=databases, startup=self.startup.isChecked(),
                      updates=self.updates.isChecked(), update_channel=self.update_channel_choice.currentData(),
                      rewind_notifications={period: check.isChecked()
                                            for period, check in self.rewind_notification_checks.items()},
                      theme=self.theme, own_display_name=self.own_name.text().strip())
        try:
            if not os.getenv("VRC_REWIND_DATA"):
                autostart(config["startup"])
            self.write_config(config)
        except OSError as error:
            QMessageBox.warning(self, "Could not save settings", str(error))
            return
        self.changed.set()
        if update_channel(config) != prior_channel:
            self.setup_update = None
            self.available_version = ""
            self.version_status.hide()
            self.update_label.setText("GitHub releases")
            self.tray.setToolTip("VRC Rewind")
            if self.checking:
                self.check_channel_after_update = True
            elif "--smoke-test" not in sys.argv:
                self.check_updates(False, allow_auto=False)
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
        archive, archive_paths, archive_check, last_config = {}, None, 0, None
        import_status = ""
        own_name = None
        previous_display, last_live, last_private = None, None, None
        archive_dirty, next_archive_refresh = True, 0
        published, scheduled, report_retry, last_report_day = {}, frozenset(), None, None
        backup_check = 0
        cloud_status = ""
        try:
            with closing(open_store(DATA / "activity.sqlite3")) as db:
                while not self.stop.is_set():
                    self.changed.clear()
                    config = self.config
                    if not config:
                        if not self.cloud_folder:
                            self.changed.wait()
                            continue
                        config = {"logs": str(DEFAULT_LOGS)}
                    now = time.monotonic()
                    today = date.today()
                    rebuild = self.rebuild.is_set()
                    if rebuild:
                        self.rebuild.clear()
                    if self.stop.is_set():
                        return
                    delay = 12
                    try:
                        folder = self.cloud_folder
                        requested_backup = self.backup_requested.is_set()
                        check_cloud = bool(folder and (requested_backup or rebuild or now >= backup_check))
                        if check_cloud:
                            self.backup_requested.clear()
                            backup_check = now + 60
                            imported_files, unreadable = import_cloud_backups(
                                db, folder, cancelled=lambda: self.stop.is_set() or self.cloud_folder != folder
                            )
                            if imported_files or unreadable or requested_backup:
                                cloud_status = (f"Read rewind history from {imported_files} other PC backup(s)."
                                                if imported_files else "Cloud folder checked for PC backups.")
                                if unreadable:
                                    cloud_status += f" {unreadable} backup(s) could not be read. Rewind will retry."
                                self.dispatch.emit("cloud-sync-status", (folder, cloud_status))
                        paths = archive_paths
                        if rebuild or config is not last_config or now >= archive_check:
                            paths = history_paths(config, self.history_defaults)
                            last_config = config
                        check_sources = rebuild or paths != archive_paths or now >= archive_check
                        imported = False
                        if check_sources:
                            before_import = db.total_changes
                            import_status = import_history(db, paths, time.time(), force=rebuild)
                            imported = db.total_changes != before_import
                            if rebuild and imported and config.get("lan", {}).get("history"):
                                self.sync.sync_now()
                            if rebuild and not import_status:
                                import_status = "Companion history sync complete."
                            archive_paths, archive_check = paths, now + 3600
                        count = scanner.collect(db, Path(config.get("logs") or DEFAULT_LOGS))
                        newest, context, private, synced, cloud_synced = db.execute("""
                            SELECT (SELECT max(seq) FROM shared_events),
                                   (SELECT max(rowid) FROM rewind_visit_context),
                                   (SELECT max(seq) FROM history_sync),
                                   EXISTS (SELECT 1 FROM sync_state WHERE name='synced_rewind_history'),
                                   EXISTS (SELECT 1 FROM sync_state WHERE name='cloud_rewind_history')
                        """).fetchone()
                        live_revision = newest, context
                        live_changed = live_revision != last_live
                        if live_changed:
                            summary, live_events = live_data(db, include_events=True)
                            last_live = live_revision
                            delay = 4
                        archive_changed = False
                        configured_name = config.get("own_display_name") or ""
                        name_changed = configured_name != own_name
                        archive_dirty |= live_changed or imported or private != last_private or name_changed
                        last_private = private
                        requested = self.rewind_refresh.is_set() or not self.report_requests.empty()
                        self.rewind_refresh.clear()
                        if archive_dirty and (requested or rebuild or name_changed or today != last_report_day
                                              or now >= next_archive_refresh):
                            own_name = configured_name
                            fresh = combined_history(db, live_events, own_name)
                            archive_changed = fresh != archive
                            archive = fresh
                            archive_dirty = False
                            next_archive_refresh = now + 25
                        ready = []
                        if (live_changed or archive_changed or today != last_report_day
                                or (report_retry is not None and now >= report_retry)):
                            report_retry = None
                            due = scheduled_periods(today, archive.keys())
                            latest_due = scheduled_periods(today, ())
                            for key in sorted(due):
                                data = None, archive.get(key)
                                if published.get(key) != data:
                                    try:
                                        save_report(REPORTS, *key, *data)
                                        if key in latest_due and data[1]:
                                            period, stamp = key
                                            with db:
                                                saved = db.execute("""
                                                    INSERT INTO sync_state (name, value) VALUES (?, ?)
                                                    ON CONFLICT(name) DO UPDATE SET value=excluded.value
                                                    WHERE sync_state.value < excluded.value
                                                """, (f"last_ready_{period.lower()}", stamp))
                                            if saved.rowcount and config.get("rewind_notifications", {}).get(period, True):
                                                ready.append(key)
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
                                path = save_report(REPORTS, *key, None, archive.get(key))
                                self.dispatch.emit("report", (key, path))
                            except OSError as error:
                                self.dispatch.emit("notice", f"Could not write the HTML report. {error}")
                        status = f"Watching {count} VRChat log file(s)" if count else "Waiting for VRChat logs"
                        history_status = import_status
                        if import_status.startswith("No companion databases found"):
                            if cloud_synced:
                                history_status = "Using rewind history from your cloud backups."
                            elif synced:
                                history_status = "Using rewind history synced from your other PCs."
                            elif config.get("lan", {}).get("history"):
                                history_status = "Waiting for shared rewind history. Enable history sharing on both PCs."
                            elif config.get("lan", {}).get("mode") in {"host", "join", "file"}:
                                history_status = "No local companion database. Turn on history sharing in LAN sync on both PCs."
                        display = (status, history_status, today, scheduled)
                        if rebuild or live_changed or archive_changed or display != previous_display:
                            self.dispatch.emit("data", (summary, archive, status, history_status, scheduled))
                        if ready:
                            self.dispatch.emit("rewinds-ready", ready)
                        previous_display = display
                        if check_cloud and self.cloud_folder == folder and not self.stop.is_set():
                            self.back_up_database(db, folder, requested_backup)
                    except (OSError, sqlite3.Error) as error:
                        status = f"Could not read live activity. Retrying. {error}"
                        if status != previous_display:
                            self.dispatch.emit("status", status)
                        previous_display = status
                    midnight = datetime.combine(today + timedelta(days=1), local_time.min).timestamp()
                    if archive_dirty:
                        delay = min(delay, max(0.05, next_archive_refresh - time.monotonic()))
                    self.changed.wait(min(delay, max(0.05, midnight - time.time())))
        except sqlite3.Error as error:
            self.dispatch.emit("status", f"Could not open local activity storage. {error}")

    def back_up_database(self, db, folder, requested):
        try:
            target = backup_target(db, folder)
            if requested or not target.is_file() or time.time() - target.stat().st_mtime >= 86400:
                save_backup(db, target, cancelled=lambda: self.stop.is_set() or self.cloud_folder != folder)
            size = target.stat().st_size / (1024 * 1024)
            stamp = datetime.fromtimestamp(target.stat().st_mtime).strftime("%b %d, %Y at %H:%M")
            self.dispatch.emit("backup-status", (folder, f"Backup saved {stamp} · {size:,.1f} MiB"))
        except InterruptedError:
            return
        except (OSError, sqlite3.Error, ValueError) as error:
            logging.warning("Cloud database backup failed.", exc_info=True)
            self.dispatch.emit("backup-status", (folder, f"Backup could not be saved. {error}"))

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
        self.explore.blockSignals(True)
        self.explore.setCurrentIndex(0)
        self.explore.blockSignals(False)
        self.refresh_dates()

    def remember_rewind_date(self, *_):
        self.rewind_selections[self.period] = self.recap_date.currentData()

    def refresh_history(self):
        lan = self.config.get("lan", {})
        self.history_status.setText("Checking history on this PC and your synced PCs…" if lan.get("mode") in {"host", "join", "file"}
                                    else "Importing companion history…")
        self.history_status.show()
        self.rebuild.set()
        self.changed.set()
        if lan.get("mode") in {"host", "join", "file"}:
            self.sync.sync_now()

    def publish_lan_status(self, status):
        self.dispatch.emit("lan-status", status)
        if self.config.get("lan", {}).get("history"):
            self.rewind_refresh.set()
            self.changed.set()

    def sync_lan_now(self):
        self.lan_status.setText("Checking the saved LAN connection…")
        self.sync.sync_now()

    def surprise_day(self):
        self.explore.setCurrentIndex(self.explore.findData("activity"))
        if self.explore_day.count() > 1:
            self.explore_day.setCurrentIndex(random.randrange(1, self.explore_day.count()))

    def focus_calendar_day(self, day):
        opened_calendar = self.explore.currentData() != "calendar"
        self.explore.setCurrentIndex(self.explore.findData("calendar"))
        index = self.explore_day.findData(day)
        if index >= 0:
            self.explore_day.setCurrentIndex(index)
            if opened_calendar:
                self.pages.widget(1).ensureWidgetVisible(self.explore_day, 0, 12)

    def refresh_dates(self):
        current = period_starts(date.today())[self.period]
        recorded = {stamp for period, stamp in self.history if period == self.period}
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
            selection = max(recorded, default=current)
        self.recap_date.setCurrentIndex(self.recap_date.findData(selection))
        self.recap_date.blockSignals(False)
        self.render_archive()

    def generate_rewind(self):
        if not self.config and not self.cloud_folder:
            self.show_page(2)
            return
        key = self.period, self.recap_date.currentData()
        self.report_requests.put(key)
        self.changed.set()

    def render_archive(self, *_):
        stamp = self.recap_date.currentData()
        key = self.period, stamp
        history = self.history.get(key)
        generated = key in self.generated or key in self.scheduled
        self.empty.setVisible(not history and not generated)
        self.download_rewind.setVisible(bool(history or generated))
        self.saved_rewind.setVisible(bool(stamp and (history or generated)))
        if not stamp:
            return
        archived = ""
        if generated and not history:
            try:
                saved_html = (REPORTS / f"{self.period.lower()}-{stamp}.html").read_text(encoding="utf-8")
                archived = saved_html.partition("<main>")[2].partition("</main>")[0]
            except (OSError, UnicodeError):
                pass
        theme = THEMES[self.theme]
        comparison = comparison_period(*key, self.history, date.today())
        sections = image_sections(*key, None, history, theme, comparison=comparison)
        self.hide_export_names.setVisible(bool(history))
        selected = self.explore.currentData()
        self.explore.blockSignals(True)
        self.explore.clear()
        self.explore.addItem("Full rewind", "")
        for name, (title, _, _) in sections.items():
            self.explore.addItem(title, name)
        self.explore.setCurrentIndex(max(0, self.explore.findData(selected)))
        selected = self.explore.currentData()
        self.explore.blockSignals(False)
        self.explore.setVisible(bool(sections))
        combined = (history or {}).get("combined", {})
        details = combined.get("days", {})
        calendar = combined.get("calendar", {})
        picked_day = self.explore_day.currentData()
        self.explore_day.blockSignals(True)
        self.explore_day.clear()
        if selected == "calendar":
            start = date.fromisoformat(stamp)
            days = [(start + timedelta(days=offset)).isoformat()
                    for offset in range((period_deadline(self.period, start) - start).days)]
            self.explore_day.addItem("Whole period", "")
        else:
            days = sorted(details, reverse=True)
            self.explore_day.addItem("All active days", "")
        for day in days:
            self.explore_day.addItem(date.fromisoformat(day).strftime("%b %d, %Y"), day)
        self.explore_day.setCurrentIndex(max(0, self.explore_day.findData(picked_day)))
        picked_day = self.explore_day.currentData()
        self.explore_day.blockSignals(False)
        self.explore_day.setVisible(selected == "calendar" or
                                    (bool(details) and selected in {"activity", "sessions"}))
        self.surprise.setVisible(bool(details))
        shown = sections.values() if not selected else [sections[selected]]
        if selected == "activity" and picked_day in details:
            shown = [(date.fromisoformat(picked_day).strftime("Activity on %b %d"), details[picked_day].items(), "")]
        if selected == "calendar" and picked_day:
            shown = [sections["calendar"], (date.fromisoformat(picked_day).strftime("Activity on %b %d"),
                                            details.get(picked_day, {}).items(),
                                            "<p>No activity recorded on this day.</p>" if picked_day not in details else "")]
        if selected == "sessions" and picked_day in details:
            shown = [sessions_card(history["combined"]["sessions"], picked_day)]
        if history or generated:
            width = max(440, (self.saved_rewind.width() // 16) * 16)
            preview = key, history, archived, selected, picked_day, width, self.theme, comparison
            if preview != self.preview_data:
                try:
                    day_regions = {}
                    image = render_rewind_image(*key, shown, archived, scale=1, width=width, theme=theme,
                                                calendar=calendar, calendar_hits=day_regions,
                                                selected_day=picked_day if selected == "calendar" else None)
                    self.saved_rewind.set_image(image, day_regions)
                    self.preview_data = preview
                except OSError:
                    self.saved_rewind.hide()
        self.download_menu.clear()
        self.download_menu.addAction("Full rewind (PNG)",
                                     lambda: self.export_rewind(key, sections, archived, history=history, comparison=comparison))
        if sections:
            individual = self.download_menu.addMenu("Individual sections")
            individual.addAction("Save all sections", lambda: self.export_rewind(
                key, sections, separate=True, history=history, comparison=comparison))
            for name, (title, _, _) in sections.items():
                individual.addAction(title, lambda checked=False, name=name:
                                     self.export_rewind(key, {name: sections[name]}, suffix=name,
                                                        history=history, comparison=comparison))
        self.download_menu.addAction("PNG appearance…",
                                     lambda: self.edit_png_appearance(key, sections, archived, history, comparison))
        if details:
            self.download_menu.addAction("Daily activity (CSV)", lambda: self.export_daily(key, details))

    def export_daily(self, key, days):
        basename = f"VRC-Rewind-{key[0].lower()}-{key[1]}-activity.csv"
        selected, _ = QFileDialog.getSaveFileName(self, "Save daily activity", basename, "CSV file (*.csv)")
        if selected:
            path = Path(selected)
            try:
                save_daily_csv(path if path.suffix.lower() == ".csv" else path.with_suffix(".csv"), days)
            except OSError as error:
                QMessageBox.warning(self, "Could not save daily activity", str(error))

    def styled_export(self, key, sections, history, comparison, styles, scope, cache=None):
        base_theme = THEMES[self.theme]
        theme, background = export_style(base_theme, styles, scope)
        if history and (self.hide_export_names.isChecked() or theme != base_theme):
            styled = cache.get(theme) if cache is not None else None
            if styled is None:
                data = hidden_names(history) if self.hide_export_names.isChecked() else history
                styled = image_sections(*key, None, data, theme, comparison=comparison)
                if cache is not None:
                    cache[theme] = styled
            sections = {name: styled[name] for name in sections}
        return sections, theme, background

    def edit_png_appearance(self, key, sections, archived, history, comparison):
        def preview(scope, styles):
            sample = {scope: sections[scope]} if scope in sections else dict(list(sections.items())[:2])
            chosen, theme, background = self.styled_export(key, sample, history, comparison, styles, scope)
            return render_rewind_image(*key, chosen.values(), archived, width=480, scale=1,
                                       theme=theme, background_image=background)

        dialog = PngAppearanceDialog(self, self.config.get("png_styles"),
                                     [(name, section[0]) for name, section in sections.items()],
                                     THEMES[self.theme], preview)
        if dialog.exec() == dialog.DialogCode.Accepted:
            try:
                self.write_config(dict(self.config, png_styles=dialog.styles))
            except OSError as error:
                QMessageBox.warning(self, "Could not save PNG appearance", str(error))

    def export_rewind(self, key, sections, archived="", *, suffix="", separate=False, history=None, comparison=None):
        styles = read_styles(self.config.get("png_styles"))
        basename = f"VRC-Rewind-{key[0].lower()}-{key[1]}"
        try:
            if separate:
                folder = QFileDialog.getExistingDirectory(self, "Choose a folder for rewind sections")
                if folder:
                    cache = {}
                    for name, section in sections.items():
                        path = Path(folder) / f"{basename}-{name}.png"
                        if path.exists() and QMessageBox.question(self, "Replace image", f"Replace {path.name}?") != QMessageBox.StandardButton.Yes:
                            continue
                        styled, theme, background = self.styled_export(
                            key, {name: section}, history, comparison, styles, name, cache
                        )
                        save_rewind_image(path, *key, styled.values(), theme=theme, background_image=background)
            else:
                filename = f"{basename}-{suffix}.png" if suffix else f"{basename}.png"
                selected, _ = QFileDialog.getSaveFileName(self, "Save rewind image", filename, "PNG image (*.png)")
                if selected:
                    path = Path(selected)
                    if path.suffix.lower() != ".png":
                        path = path.with_suffix(".png")
                    styled, theme, background = self.styled_export(key, sections, history, comparison, styles, suffix or "full")
                    save_rewind_image(path, *key, styled.values(), archived, theme=theme, background_image=background)
        except OSError as error:
            QMessageBox.warning(self, "Could not save rewind image", str(error))

    def handle_message(self, action, value):
        if not self.ui_ready and action in {"data", "status", "lan-status", "backup-status", "cloud-sync-status"}:
            self.pending_view.pop(action, None)
            self.pending_view[action] = action, value
            return
        if action == "quit":
            self.quit()
            return
        if action == "data":
            live, history, status, archive_error, scheduled = value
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
            if (history != self.history or self.scheduled != scheduled
                    or today != getattr(self, "today", None)):
                self.history, self.today, self.scheduled = history, today, scheduled
                self.refresh_dates()
        elif action == "rewinds-ready":
            ordered = sorted(value, key=lambda key: REWIND_PERIODS.index(key[0]))
            if len(ordered) == 1:
                title = f"Your {ordered[0][0].lower()} rewind is ready"
                body = "Click to open it in VRC Rewind."
            else:
                title = "Your rewinds are ready"
                body = " · ".join(period for period, _ in ordered) + " · Click to open Rewinds."
            self.show_tray_message(title, body, ordered[0])
        elif action == "status":
            self.status.setText(value)
        elif action == "lan-status":
            self.lan_status.setText(value)
        elif action == "backup-status":
            folder, message = value
            if self.cloud_folder == folder:
                self.cloud_status.setText(message)
        elif action == "cloud-sync-status":
            folder, message = value
            if self.cloud_folder == folder:
                self.cloud_sync_status.setText(message)
        elif action == "update":
            if update_channel(self.config) == "optimized" and release_version(value)[2:] != (0, 0):
                return
            self.available_version = value
            self.tray.setToolTip(f"VRC Rewind — {value} available")
            if self.ui_ready:
                self.version_status.show()
                if not self.setup_update:
                    self.update_label.setText(f"Download {value} on GitHub")
        elif action == "setup-update":
            tag, manifest, manual, all_users = value
            if update_channel(self.config) == "optimized" and release_version(tag)[2:] != (0, 0):
                return
            already_available = self.setup_update and self.setup_update[0] == tag
            self.setup_update = tag, manifest, all_users
            if self.ui_ready:
                self.update_label.setText(f"Install {tag} with Setup")
            if manual:
                self.open_update()
            elif not already_available:
                self.show_tray_message("VRC Rewind update available", f"Open Settings to install {tag} with Windows Setup.")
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
            if self.check_channel_after_update:
                self.check_channel_after_update = False
                self.check_updates(False, allow_auto=False)


    def periodic_update(self):
        self.check_updates(False)
        QTimer.singleShot(UPDATE_CHECK_INTERVAL, self.periodic_update)

    def check_updates(self, manual, *, allow_auto=True):
        if self.checking or self.setup_downloading:
            return
        self.checking = True
        auto_enabled = allow_auto and bool(self.config) and self.config.get("updates", True)
        channel = update_channel(self.config)

        def check():
            try:
                release = release_manifest(fresh=manual, channel=channel)
                if channel != update_channel(self.config):
                    return
                tag = release.get("tag_name", "")
                version = release_version(tag)
                if version > VERSION:
                    self.dispatch.emit("update", tag)
                    if getattr(sys, "frozen", False):
                        all_users = machine_install()
                        registered_for_user = Path(sys.executable) in installation_paths(winreg.HKEY_CURRENT_USER)
                        auto_install = (not manual and auto_enabled and registered_for_user and not all_users
                                        and claim_daily_update(DATA / "last-auto-update", date.today()))
                        if registered_for_user and not all_users and (manual or auto_install):
                            staged = stage_setup(release, tag)
                            self.dispatch.emit("install", (tag, staged, manual, channel))
                        else:
                            self.dispatch.emit("setup-update", (tag, release, manual, all_users))
                elif manual:
                    self.dispatch.emit("notice", "No newer version is available for your update selection.")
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

    def install(self, tag, staged, manual, channel=None):
        if (channel and channel != update_channel(self.config)) or (not manual and not self.config.get("updates", True)):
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
