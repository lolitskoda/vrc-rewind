import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from datetime import date, timedelta
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEventLoop, QPoint, Qt, QTimer
from PySide6.QtGui import QImage, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import app


class DashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication(["rewind-tests"])
        cls.qt.setQuitOnLastWindowClosed(False)

    def test_cloud_backup_stays_off_until_chosen_and_worker_saves_one_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = root / "settings.json"
            settings.write_text(json.dumps({"logs": str(root), "updates": False, "startup": False}))
            cloud = root / "OneDrive fixture"
            cloud.mkdir()
            with (
                patch.multiple(app, DATA=root, CONFIG=settings, REPORTS=root / "rewinds"),
                patch.object(sys, "argv", ["app.py", "--smoke-test"]),
                patch("app.LanSync"),
            ):
                window = app.App(self.qt)
                try:
                    self.assertFalse(window.backup_button.isEnabled())
                    self.assertEqual(list(cloud.iterdir()), [])
                    loop = QEventLoop()
                    window.dispatch.connect(lambda action, _: loop.quit() if action == "backup-status" else None)
                    window.set_cloud_folder(cloud)
                    QTimer.singleShot(3500, loop.quit)
                    loop.exec()
                    copies = list((cloud / "VRC Rewind").glob("activity-*.sqlite3"))
                    self.assertEqual(len(copies), 1)
                    self.assertIn("Backup saved", window.cloud_status.text())
                    self.assertEqual(json.loads((root / "cloud-backup.json").read_text())["folder"], str(cloud))
                    window.set_cloud_folder(None)
                    self.assertFalse(window.backup_button.isEnabled())
                    self.assertTrue(copies[0].is_file())
                finally:
                    window.quit()
                    window.deleteLater()

    def test_worker_updates_dashboard_and_generates_reports(self):
        class RewindDate(date):
            @classmethod
            def today(cls):
                return cls(2024, 12, 2)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            logs = root / "logs"
            logs.mkdir()
            day = date(2024, 11, 30)
            (logs / "output_log_test.txt").write_text(
                f"{day:%Y.%m.%d} 12:00:00 Log - [Behaviour] Entering Room: Test World\n"
                f"{day:%Y.%m.%d} 12:00:01 Log - [Behaviour] Joining wrld_test\n",
                encoding="utf-8",
            )
            settings = root / "settings.json"
            settings.write_text(json.dumps({"logs": str(logs), "updates": False, "startup": False,
                                            "rewind_notifications": {"Monthly": False}}), encoding="utf-8")
            with (
                patch.multiple(app, DATA=root, CONFIG=settings, REPORTS=root / "rewinds", date=RewindDate),
                patch.object(sys, "argv", ["app.py", "--smoke-test"]),
                patch.object(app.App, "show_tray_message") as notify,
            ):
                window = app.App(self.qt)
                try:
                    loop = QEventLoop()
                    window.dispatch.connect(lambda action, _: loop.quit() if action == "rewinds-ready" else None)
                    timeout = QTimer()
                    timeout.setSingleShot(True)
                    timeout.timeout.connect(loop.quit)
                    timeout.start(3500)
                    loop.exec()
                    self.assertEqual(window.live_stats[0].text(), "1")
                    for period, stamp in app.period_starts(day).items():
                        html = root / "rewinds" / f"{period.lower()}-{stamp}.html"
                        self.assertIn("Test World", html.read_text(encoding="utf-8"))
                    self.assertFalse(window.rewind_notification_checks["Monthly"].isChecked())
                    self.assertTrue(window.rewind_notification_checks["Yearly"].isChecked())
                    notify.assert_called_once_with("Your rewinds are ready",
                                                   "Weekly · Yearly · Click to open Rewinds.",
                                                   ("Weekly", "2024-11-24"))
                    with closing(sqlite3.connect(root / "activity.sqlite3")) as db:
                        saved = dict(db.execute("SELECT name, value FROM sync_state WHERE name LIKE 'last_ready_%'"))
                    self.assertEqual(saved, {"last_ready_weekly": "2024-11-24",
                                             "last_ready_monthly": "2024-11-01",
                                             "last_ready_yearly": "2024-01-01"})
                    self.assertFalse(hasattr(window, "timer"))
                finally:
                    window.quit()
                    window.deleteLater()

    def test_quit_waits_for_the_database_worker_to_finish_opening(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            started = threading.Event()
            open_store = app.open_store

            def slower_open(path):
                db = open_store(path)
                started.set()
                time.sleep(0.5)
                return db

            with (
                patch.multiple(app, DATA=root, CONFIG=root / "settings.json", REPORTS=root / "rewinds"),
                patch.object(sys, "argv", ["app.py", "--smoke-test"]),
                patch("app.open_store", side_effect=slower_open),
                patch("app.LanSync"),
            ):
                window = app.App(self.qt)
                try:
                    self.assertTrue(started.wait(4))
                finally:
                    window.quit()
                    window.deleteLater()
                self.assertFalse(window.worker_thread.is_alive())

    def test_historical_vrcx_activity_is_selected_and_saved_without_vrchat_logs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            day = date(date.today().year - 1, 11, 15)
            database = root / "VRCX.sqlite3"
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("CREATE TABLE gamelog_location(created_at TEXT, world_name TEXT)")
                db.execute("INSERT INTO gamelog_location VALUES (?, 'VRCX Test World')", (f"{day}T18:00:00Z",))
            other_day = day.replace(month=10)
            other_database = root / "VRCX-0.sqlite3"
            with closing(sqlite3.connect(other_database)) as db, db:
                db.execute("CREATE TABLE gamelog_location(created_at TEXT, world_name TEXT)")
                db.execute("INSERT INTO gamelog_location VALUES (?, 'VRCX-0 Test World')",
                           (f"{other_day}T18:00:00Z",))
            original = database.read_bytes()
            settings = root / "settings.json"
            settings.write_text(json.dumps({"logs": str(root / "missing-logs"), "vrcx": str(root),
                                            "history_sources": {"vrcx0": str(other_database)},
                                            "updates": False, "startup": False}), encoding="utf-8")
            reports = root / "rewinds"
            with (
                patch.multiple(app, DATA=root, CONFIG=settings, REPORTS=reports),
                patch.object(sys, "argv", ["app.py", "--smoke-test"]),
                patch("app.LanSync"),
            ):
                window = app.App(self.qt)
                try:
                    loop = QEventLoop()
                    window.dispatch.connect(lambda action, _: loop.quit() if action == "data" else None)
                    QTimer.singleShot(3500, loop.quit)
                    loop.exec()
                    window.show_page(1)
                    preview_label = window.saved_rewind

                    def click_calendar_day(chosen):
                        bounds, count = preview_label.day_regions[chosen]
                        center = bounds.center()
                        pixmap = preview_label.pixmap()
                        point = QPoint(round(center.x() * preview_label.width() / pixmap.width()),
                                       round(center.y() * preview_label.height() / pixmap.height()))
                        QTest.mouseClick(preview_label, Qt.MouseButton.LeftButton, pos=point)
                        self.assertEqual(window.explore.currentData(), "calendar")
                        self.assertEqual(window.explore_day.currentData(), chosen)
                        return count

                    for period, stamp in app.period_starts(day).items():
                        window.select_period(period)
                        window.explore.setCurrentIndex(0)
                        self.assertEqual(window.recap_date.currentData(), stamp)
                        self.assertFalse(window.saved_rewind.isHidden())
                        self.assertFalse(window.saved_rewind.pixmap().isNull())
                        self.assertEqual(click_calendar_day(day.isoformat()), 1)
                        quiet_day = day + timedelta(days=1 if day.isoformat() == stamp else -1)
                        self.assertEqual(click_calendar_day(quiet_day.isoformat()), 0)
                        report = reports / f"{period.lower()}-{stamp}.html"
                        self.assertIn("VRCX Test World", report.read_text(encoding="utf-8"))
                        app.save_report(reports, period, stamp, None, None)
                        self.assertIn("VRCX Test World", report.read_text(encoding="utf-8"))
                    for period, stamp in app.period_starts(other_day).items():
                        report = reports / f"{period.lower()}-{stamp}.html"
                        content = report.read_text(encoding="utf-8")
                        self.assertIn("VRCX-0 Test World", content)
                    key = "Yearly", app.period_starts(day)["Yearly"]
                    window.theme_choice.setCurrentIndex(window.theme_choice.findData("ocean"))
                    preview = window.saved_rewind.pixmap().toImage()
                    self.assertEqual(preview.pixelColor(0, 0).name(), app.THEMES["ocean"].surface)
                    window.write_config(dict(window.config, png_styles={"worlds": {"surface": "#123456"}}))
                    self.assertEqual(window.history[key]["combined"]["counts"]["World visits"], 2)
                    sections = app.image_sections(*key, None, window.history[key])
                    with patch.object(app.QFileDialog, "getSaveFileName", return_value=(str(root / "full.png"), "")):
                        window.download_menu.actions()[0].trigger()
                    with patch.object(app.QFileDialog, "getExistingDirectory", return_value=str(root)):
                        window.download_menu.actions()[1].menu().actions()[0].trigger()
                    full = QImage(str(root / "full.png"))
                    self.assertFalse(full.isNull())
                    self.assertEqual(full.pixelColor(0, 0).name(), app.THEMES["ocean"].surface)
                    for source in ("activity", "worlds"):
                        image = QImage(str(root / f"VRC-Rewind-yearly-{key[1]}-{source}.png"))
                        self.assertFalse(image.isNull())
                        self.assertNotEqual(image, full)
                        self.assertEqual(image.pixelColor(0, 0).name(),
                                         "#123456" if source == "worlds" else app.THEMES["ocean"].surface)
                    self.assertEqual(set(sections), {"highlights", "activity", "calendar", "worlds", "sessions"})
                    window.explore.setCurrentIndex(window.explore.findData("sessions"))
                    self.assertFalse(window.explore_day.isHidden())
                    with patch.object(app.QFileDialog, "getSaveFileName", return_value=(str(root / "activity.csv"), "")):
                        window.download_menu.actions()[-1].trigger()
                    csv = (root / "activity.csv").read_text(encoding="utf-8-sig")
                    self.assertIn(day.isoformat(), csv)
                    self.assertNotIn("VRCX Test World", csv)
                    counts = [("World visits", 823), ("Player events", 7559), ("Video events", 2119)]
                    cards = [("Activity", counts, ""), ("Top worlds", (), "")]
                    narrow = app.render_rewind_image(*key, cards, scale=1, width=480)
                    wide = app.render_rewind_image(*key, cards, scale=1, width=1040)
                    self.assertEqual(narrow.width(), 480)
                    self.assertGreater(narrow.height(), wide.height())
                    window.surprise_day()
                    self.assertEqual(window.explore.currentData(), "activity")
                    self.assertIn(window.explore_day.currentData(), window.history[key]["combined"]["days"])
                    window.handle_message("update", "v99.0.0")
                    self.assertFalse(window.version_status.isHidden())
                    window.version_button.click()
                    self.assertEqual(window.pages.currentIndex(), 2)
                    self.assertEqual(database.read_bytes(), original)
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
                    window.sync_lan_now()
                    engine.return_value.sync_now.assert_called_once()
                finally:
                    window.quit()
                    window.deleteLater()

    def test_companion_sources_merge_duplicate_visits_in_dashboard_and_export(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            year = date.today().year - 1
            paths = {"vrcx0": root / "VRCX-0.sqlite3", "vrcs": root / "VRCS.sqlite3"}
            for key, path in paths.items():
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("CREATE TABLE gamelog_location(created_at, world_name)")
                    db.execute("INSERT INTO gamelog_location VALUES (?,?)", (f"{year}-11-16T18:00:00Z", "Shared World"))
            settings = root / "settings.json"
            settings.write_text(json.dumps({
                "logs": str(root), "updates": False, "startup": False,
                "history_sources": {key: str(path) for key, path in paths.items()},
            }), encoding="utf-8")
            with (
                patch.multiple(app, DATA=root, CONFIG=settings, REPORTS=root / "rewinds"),
                patch.object(sys, "argv", ["app.py", "--smoke-test"]),
            ):
                window = app.App(self.qt)
                try:
                    loop = QEventLoop()
                    window.dispatch.connect(lambda action, _: loop.quit() if action == "data" else None)
                    QTimer.singleShot(3500, loop.quit)
                    loop.exec()
                    window.show_page(1)
                    window.select_period("Yearly")
                    window.recap_date.setCurrentIndex(window.recap_date.findData(f"{year}-01-01"))
                    result = window.history[("Yearly", f"{year}-01-01")]["combined"]
                    self.assertEqual(result["counts"]["World visits"], 1)
                    self.assertEqual(result["worlds"], [("Shared World", 1)])
                    text = (root / "rewinds" / f"yearly-{year}-01-01.html").read_text(encoding="utf-8")
                    self.assertIn("Combined activity", text)
                    self.assertIn("Shared World", text)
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
                        if key != "purple":
                            self.assertEqual(json.loads(settings.read_text()), dict(original, theme=key))
                    engine.return_value.configure.assert_called_once_with(original["lan"])
                finally:
                    window.quit()
                    window.deleteLater()
                reopened = app.App(self.qt)
                try:
                    self.assertEqual(reopened.theme, next(reversed(app.THEMES)))
                    self.assertEqual(reopened.theme_choice.currentData(), reopened.theme)
                finally:
                    reopened.quit()
                    reopened.deleteLater()
