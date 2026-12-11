import hashlib
import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import app
from report import activity_bins, render_report, save_report
from recap_schedule import period_deadline, recap_periods, scheduled_periods


class ReportTests(unittest.TestCase):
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
    def manifest(self, name="VRCRewind-Setup.exe", content=b"fixture"):
        tag = app.VERSION_TAG
        return {"tag_name": tag, "assets": [{
            "name": name, "size": len(content), "digest": "sha256:" + hashlib.sha256(content).hexdigest(),
            "browser_download_url": f"{app.RELEASES}/download/{tag}/{name}",
        }]}

    def test_manifest_uses_the_update_branch_and_rejects_wrong_version(self):
        payload = json.dumps(self.manifest()).encode()
        with patch("app.urlopen", return_value=io.BytesIO(payload)) as request:
            self.assertEqual(app.release_manifest()["tag_name"], app.VERSION_TAG)
            self.assertTrue(request.call_args.args[0].full_url.endswith("/release-updates/rewind-update.json"))
        with patch("app.urlopen", return_value=io.BytesIO(payload)):
            with self.assertRaises(ValueError):
                app.release_manifest("v0.0.1")
        with patch("app.urlopen", return_value=io.BytesIO(b" " * 17000)):
            with self.assertRaises(ValueError):
                app.release_manifest()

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
