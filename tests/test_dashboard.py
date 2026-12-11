import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication

import app


class DashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication(["rewind-tests"])
        cls.qt.setQuitOnLastWindowClosed(False)

    def test_worker_updates_dashboard_and_generates_reports(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            logs = root / "logs"
            logs.mkdir()
            day = date(date.today().year - 1, 11, 15)
            (logs / "output_log_test.txt").write_text(
                f"{day:%Y.%m.%d} 12:00:00 Log - [Behaviour] Entering Room: Test World\n"
                f"{day:%Y.%m.%d} 12:00:01 Log - [Behaviour] Joining wrld_test\n",
                encoding="utf-8",
            )
            settings = root / "settings.json"
            settings.write_text(json.dumps({"logs": str(logs), "updates": False, "startup": False}), encoding="utf-8")
            with (
                patch.multiple(app, DATA=root, CONFIG=settings, REPORTS=root / "rewinds"),
                patch.object(sys, "argv", ["app.py", "--smoke-test"]),
            ):
                window = app.App(self.qt)
                try:
                    loop = QEventLoop()
                    window.dispatch.connect(lambda action, _: loop.quit() if action == "data" else None)
                    timeout = QTimer()
                    timeout.setSingleShot(True)
                    timeout.timeout.connect(loop.quit)
                    timeout.start(3500)
                    loop.exec()
                    self.assertEqual(window.live_stats[0].text(), "1")
                    for period, stamp in app.period_starts(day).items():
                        html = root / "rewinds" / f"{period.lower()}-{stamp}.html"
                        self.assertIn("Test World", html.read_text(encoding="utf-8"))
                    self.assertFalse(hasattr(window, "timer"))
                finally:
                    window.quit()
                    window.deleteLater()

    def test_file_sync_mode_is_saved_separately(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = root / "settings.json"
            settings.write_text(json.dumps({"logs": str(root), "updates": False, "startup": False}), encoding="utf-8")
            with (
                patch.multiple(app, DATA=root, CONFIG=settings, REPORTS=root / "rewinds"),
                patch.object(sys, "argv", ["app.py", "--smoke-test"]),
                patch("app.LanSync") as engine,
            ):
                window = app.App(self.qt)
                try:
                    window.show_page(3)
                    window.lan_mode.setCurrentIndex(window.lan_mode.findData("file"))
                    journal = root / "activity.rewind-sync"
                    window.sync_file.setText(str(journal))
                    window.save_lan()
                    expected = {"mode": "file", "file": str(journal)}
                    self.assertEqual(json.loads(settings.read_text())["lan"], expected)
                    engine.return_value.configure.assert_called_with(expected)
                finally:
                    window.quit()
                    window.deleteLater()

    def test_tray_start_defers_creating_the_dashboard(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = root / "settings.json"
            settings.write_text(json.dumps({"logs": str(root), "updates": False, "startup": False}), encoding="utf-8")
            with (
                patch.multiple(app, DATA=root, CONFIG=settings, REPORTS=root / "rewinds"),
                patch.object(sys, "argv", ["app.py", "--background", "--smoke-test"]),
            ):
                window = app.App(self.qt)
                try:
                    self.assertFalse(window.ui_ready)
                    window.handle_message("lan-status", "Paired and synced")
                    window.show_page(3)
                    self.assertTrue(window.ui_ready)
                    self.assertEqual(window.lan_status.text(), "Paired and synced")
                finally:
                    window.quit()
                    window.deleteLater()

    def test_themes_apply_and_persist_without_changing_sync_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = root / "settings.json"
            original = {
                "logs": str(root), "updates": False, "startup": False,
                "lan": {"mode": "file", "file": str(root / "history.rewind-sync")},
            }
            settings.write_text(json.dumps(original), encoding="utf-8")
            with (
                patch.multiple(app, DATA=root, CONFIG=settings, REPORTS=root / "rewinds"),
                patch.object(sys, "argv", ["app.py", "--smoke-test"]),
                patch("app.LanSync") as engine,
            ):
                window = app.App(self.qt)
                try:
                    self.assertEqual(window.theme, "purple")
                    self.assertEqual(json.loads(settings.read_text()), original)
                    for key, theme in app.THEMES.items():
                        window.theme_choice.setCurrentIndex(window.theme_choice.findData(key))
                        self.assertEqual(self.qt.palette().color(QPalette.ColorRole.Window).name(), theme.surface)
                        self.assertEqual(window.bars.theme, theme)
                        if key != "purple":
                            self.assertEqual(json.loads(settings.read_text()), dict(original, theme=key))
                    engine.return_value.configure.assert_called_once_with(original["lan"])
                finally:
                    window.quit()
                    window.deleteLater()
                reopened = app.App(self.qt)
                try:
                    self.assertEqual(reopened.theme, "blinding")
                    self.assertEqual(reopened.theme_choice.currentData(), "blinding")
                finally:
                    reopened.quit()
                    reopened.deleteLater()
