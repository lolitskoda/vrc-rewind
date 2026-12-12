import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from base64 import b64encode
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

import app
from report import activity_bins, render_report, save_report
from recap_schedule import comparison_period, period_deadline, recap_periods, scheduled_periods
from png_style import export_style, read_styles
from report_image import hidden_names, render_rewind_image
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication
from themes import THEMES


class ReportTests(unittest.TestCase):
    def test_png_background_and_per_section_inheritance(self):
        qt = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            background = Path(folder) / "background.png"
            sample = QImage(40, 50, QImage.Format.Format_RGB32)
            sample.fill(QColor("#ffffff"))
            self.assertTrue(sample.save(str(background)))
            styles = read_styles({"default": {"surface": "#123456", "background_image": str(background)},
                                  "worlds": {"background_image": "", "emphasis": "#fedcba"}})
            full_theme, photo = export_style(THEMES["purple"], styles, "full")
            world_theme, no_photo = export_style(THEMES["purple"], styles, "worlds")
            self.assertEqual(world_theme.surface, "#123456")
            self.assertEqual(world_theme.emphasis, "#fedcba")
            self.assertEqual(no_photo, "")
            key = "Weekly", "2026-12-06"
            sections = [("Top worlds", (), "")]
            plain = render_rewind_image(*key, sections, theme=world_theme, scale=1)
            with_photo = render_rewind_image(*key, sections, theme=full_theme, background_image=photo, scale=1)
            self.assertEqual(plain.pixelColor(0, 0).name(), "#123456")
            self.assertNotEqual(with_photo.pixelColor(0, 0), plain.pixelColor(0, 0))

    def test_hide_names_replaces_person_world_video_avatar_and_session_labels(self):
        report = {"combined": {
            "worlds": [("Secret world", 5)], "world_time": [("Secret world", 1234)],
            "people": [("Secret person", 1)], "videos": [("Secret title", 1)],
            "own_avatars": [("Secret avatar", 1)], "longest_visit": (1234, "Secret world"),
            "sessions": [{"day": "2026-11-10", "world": "Secret world"}],
        }}
        masked = hidden_names(report)["combined"]
        self.assertNotIn("Secret", str(masked))
        self.assertEqual(masked["worlds"], [("World 1", 5)])
        self.assertEqual(masked["sessions"][0]["world"], "World 1")
        self.assertEqual(report["combined"]["worlds"][0][0], "Secret world")

    def test_leap_day_and_year_bins_include_all_days(self):
        self.assertEqual(len(activity_bins("Monthly", date(2024, 2, 1), {})), 29)
        self.assertEqual(sum(count for _, count in activity_bins("Yearly", date(2024, 1, 1),
                                                                {"2024-12-01": 3, "2024-12-02": 7})), 3)

    def test_report_is_escaped_offline_and_skips_rewriting(self):
        live = (1, 1, 0, 1, [("<script>& World", 1)], {"2026-12-09": 1})
        history = {
            "vrcx": {"counts": {"World visits": 2}, "worlds": [("A & B", 2)]},
            "vrcx_ng": {"counts": {"Feed events": 2}, "worlds": []},
        }
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = save_report(root, "Weekly", "2026-12-07", live, history)
            content = output.read_text(encoding="utf-8")
            self.assertIn("&lt;script&gt;&amp; World", content)
            self.assertIn("A &amp; B", content)
            self.assertIn("VRCX history", content)
            self.assertIn("VRCX-NG history", content)
            self.assertNotIn("<script", content)
            self.assertNotIn("https://", content)
            with patch.object(Path, "write_text", side_effect=AssertionError("Unchanged report was rewritten")):
                self.assertEqual(save_report(root, "Weekly", "2026-12-07", live, history), output)

    def test_empty_period_has_clear_coverage(self):
        html = render_report("Yearly", "2026-01-01", None, None)
        self.assertIn("No activity was recorded", html)
        self.assertIn("Dec 01, 2026", html)


class ScheduleTests(unittest.TestCase):
    def test_open_period_comparison_uses_same_elapsed_days(self):
        history = {
            ("Monthly", "2026-12-01"): {"combined": {"days": {"2026-12-01": {"World visits": 2}}}},
            ("Monthly", "2026-11-01"): {"combined": {"days": {
                "2026-11-01": {"World visits": 1}, "2026-11-13": {"World visits": 9},
            }}},
        }
        previous, elapsed, rows = comparison_period("Monthly", "2026-12-01", history, date(2026, 12, 2))
        self.assertEqual(previous, date(2026, 11, 1))
        self.assertEqual(elapsed, 2)
        self.assertIn(("World visits", 2, 1), rows)
        _, elapsed, rows = comparison_period("Monthly", "2026-12-01", history, date(2027, 1, 1))
        self.assertIsNone(elapsed)
        self.assertIn(("World visits", 2, 10), rows)

    def test_sunday_and_monthly_rollovers_and_catchup(self):
        weekly = ("Weekly", "2026-10-25")
        monthly = ("Monthly", "2026-10-01")
        recorded = {weekly, monthly}
        self.assertEqual(period_deadline("Weekly", date(2026, 10, 25)), date(2026, 11, 1))
        self.assertNotIn(weekly, scheduled_periods(date(2026, 10, 31), recorded))
        self.assertNotIn(monthly, scheduled_periods(date(2026, 10, 31), recorded))
        self.assertTrue(recorded <= scheduled_periods(date(2026, 11, 1), recorded))
        self.assertTrue(recorded <= scheduled_periods(date(2026, 11, 20), recorded))

    def test_december_second_cutoff_does_not_hide_late_december_activity_elsewhere(self):
        key = ("Yearly", "2026-01-01")
        self.assertIn(key, recap_periods(date(2026, 12, 1)))
        self.assertNotIn(key, recap_periods(date(2026, 12, 2)))
        self.assertIn(("Monthly", "2026-12-01"), recap_periods(date(2026, 12, 2)))
        self.assertNotIn(key, scheduled_periods(date(2026, 12, 1), {key}))
        self.assertIn(key, scheduled_periods(date(2026, 12, 2), {key}))
        self.assertIn(key, scheduled_periods(date(2027, 1, 8), {key}))


class UpdateTests(unittest.TestCase):
    def future_tag(self, offset=1):
        return "v" + ".".join(map(str, (*app.VERSION[:-1], app.VERSION[-1] + offset)))

    def test_four_part_version_comparison_rejects_legacy_tags(self):
        self.assertEqual(app.release_version(app.VERSION_TAG), app.VERSION)
        self.assertFalse(app.release_version("v1.6.1"))
        self.assertGreater(app.release_version("v1.1.5.16"), app.release_version("v1.1.5.15"))

    def test_poll_checks_every_ten_minutes_and_auto_install_runs_once_per_day(self):
        dispatch = unittest.mock.Mock()
        window = SimpleNamespace(checking=False, setup_downloading=False, config={"updates": True}, dispatch=dispatch)
        release = {"tag_name": self.future_tag()}
        run_inline = lambda *, target, daemon: SimpleNamespace(start=target)
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(app, "DATA", Path(folder)),
            patch.object(app.sys, "frozen", True, create=True),
            patch.object(app, "machine_install", return_value=False),
            patch.object(app, "installation_paths", return_value=[Path(app.sys.executable)]),
            patch.object(app, "release_manifest", return_value=release) as fetch,
            patch.object(app, "stage_setup", return_value=Path("verified.exe")) as stage,
            patch.object(app.threading, "Thread", side_effect=run_inline),
        ):
            app.App.check_updates(window, False)
            window.checking = False
            app.App.check_updates(window, False)
            self.assertEqual(fetch.call_count, 2)
            stage.assert_called_once()
            dispatch.emit.assert_any_call("update", self.future_tag())
            dispatch.emit.assert_any_call("setup-update", (self.future_tag(), release, False, False))
            window.checking = False
            app.App.check_updates(window, True)
            self.assertEqual(stage.call_count, 2)
        with patch.object(app.QTimer, "singleShot") as schedule:
            check = unittest.mock.Mock()
            window = SimpleNamespace(check_updates=check, periodic_update=object())
            app.App.periodic_update(window)
            check.assert_called_once_with(False)
            schedule.assert_called_once_with(600000, window.periodic_update)

    def manifest(self, name="VRCRewind-Setup.exe", content=b"fixture", tag=app.VERSION_TAG):
        return {"tag_name": tag, "assets": [{
            "name": name, "size": len(content), "digest": "sha256:" + hashlib.sha256(content).hexdigest(),
            "browser_download_url": f"{app.RELEASES}/download/{tag}/{name}",
        }]}

    def test_manifest_uses_the_update_branch_and_rejects_wrong_version(self):
        payload = json.dumps(self.manifest()).encode()
        with patch("app.urlopen", return_value=io.BytesIO(payload)) as request:
            self.assertEqual(app.release_manifest()["tag_name"], app.VERSION_TAG)
            self.assertTrue(request.call_args.args[0].full_url.endswith("/version-updates/rewind-update.json"))
        with patch("app.urlopen", side_effect=[io.BytesIO(payload), io.BytesIO(payload)]):
            with self.assertRaises(ValueError):
                app.release_manifest("v0.0.1")
        with patch("app.urlopen", side_effect=[io.BytesIO(b" " * 17000), io.BytesIO(b" " * 524289)]):
            with self.assertRaises(ValueError):
                app.release_manifest()

    def test_missing_feed_uses_newest_valid_four_part_github_release(self):
        current = self.manifest()
        next_release = self.manifest(tag=self.future_tag())
        bridge = self.manifest(tag="v1.6.1")
        prerelease = dict(self.manifest(tag=self.future_tag(2)), prerelease=True)
        invalid = self.manifest(name="unexpected.exe", tag=self.future_tag(3))
        payload = json.dumps([bridge, prerelease, next_release, current, invalid]).encode()
        missing = HTTPError(app.UPDATE_MANIFEST, 404, "not found", None, None)
        with patch("app.urlopen", side_effect=[missing, io.BytesIO(payload)]) as request:
            self.assertEqual(app.release_manifest()["tag_name"], next_release["tag_name"])
            self.assertEqual([call.args[0].full_url for call in request.call_args_list],
                             [app.UPDATE_MANIFEST, app.RELEASE_LIST])

    def test_optimization_channel_only_accepts_optimization_releases(self):
        optimized = self.manifest(tag="v1.3.0.0")
        feature = self.manifest(tag="v1.3.1.0")
        fix = self.manifest(tag="v1.3.1.1")
        payload = json.dumps([fix, feature, optimized]).encode()
        with patch("app.urlopen", side_effect=[io.BytesIO(json.dumps(feature).encode()),
                                               io.BytesIO(payload)]) as request:
            self.assertEqual(app.release_manifest(channel="optimized")["tag_name"], "v1.3.0.0")
            self.assertEqual([call.args[0].full_url for call in request.call_args_list],
                             [app.OPTIMIZATION_MANIFEST, app.RELEASE_LIST])
        with patch("app.urlopen", return_value=io.BytesIO(payload)):
            self.assertEqual(app.release_manifest(fresh=True)["tag_name"], "v1.3.1.1")

    def test_manual_check_falls_back_to_feed_when_github_api_is_rate_limited(self):
        payload = json.dumps(self.manifest()).encode()
        limit = HTTPError(app.RELEASE_LIST, 403, "rate limited", None, None)
        with patch("app.urlopen", side_effect=[limit, io.BytesIO(payload)]) as request:
            self.assertEqual(app.release_manifest(fresh=True)["tag_name"], app.VERSION_TAG)
            self.assertEqual([call.args[0].full_url for call in request.call_args_list],
                             [app.RELEASE_LIST, app.UPDATE_MANIFEST])

    def test_background_install_failure_opens_visible_setup_in_same_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            downloaded = root / "Setup.exe"
            downloaded.touch()
            setup_args = root / "setup-args.txt"
            error_log = root / "errors.log"
            environment = dict(
                os.environ, VRC_REWIND_UPDATE_EXE=str(root / "existing app" / "VRCRewind.exe"),
                VRC_REWIND_UPDATE_FILE=str(downloaded), VRC_REWIND_UPDATE_PID="2147483646",
                VRC_REWIND_UPDATE_PARENT="", VRC_REWIND_UPDATE_LOG=str(error_log),
                REWIND_TEST_TRACE=str(setup_args),
            )
            fake_setup = (
                "function Start-Process {\n"
                " param($FilePath,$ArgumentList,[switch]$Wait,[switch]$PassThru)\n"
                " Add-Content -LiteralPath $env:REWIND_TEST_TRACE -Value ($ArgumentList -join '|')\n"
                " if ($ArgumentList -contains '/VERYSILENT') { return [pscustomobject]@{ExitCode=5} }\n"
                " return [pscustomobject]@{ExitCode=0}\n"
                "}\n"
            )
            script = b64encode((fake_setup + app.UPDATE_SCRIPT).encode("utf-16-le")).decode()
            shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-EncodedCommand", script],
                           env=environment, timeout=15, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
            attempts = setup_args.read_text().splitlines()
            self.assertEqual(len(attempts), 2)
            self.assertIn("/VERYSILENT", attempts[0])
            self.assertNotIn("/VERYSILENT", attempts[1])
            self.assertIn('/DIR="' + str(root / "existing app") + '"', attempts[1])
            self.assertIn("/CURRENTUSER", attempts[1])
            self.assertIn("code 5", error_log.read_text(encoding="utf-16"))

    def test_only_expected_urls_and_verified_bytes_are_staged(self):
        manifest = self.manifest()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch("app.urlopen", return_value=io.BytesIO(b"invalid")):
                with self.assertRaises(ValueError):
                    app.stage_download(manifest, app.VERSION_TAG, "VRCRewind-Setup.exe", root, ".exe")
            self.assertEqual(list(root.iterdir()), [])
            with patch("app.urlopen", return_value=io.BytesIO(b"fixture")):
                staged = app.stage_download(manifest, app.VERSION_TAG, "VRCRewind-Setup.exe", root, ".exe")
            self.assertEqual(staged.read_bytes(), b"fixture")
            manifest["assets"][0]["browser_download_url"] = "https://example.invalid/file.exe"
            with patch("app.urlopen") as request, self.assertRaises(ValueError):
                app.stage_download(manifest, app.VERSION_TAG, "VRCRewind-Setup.exe", root, ".exe")
            request.assert_not_called()
