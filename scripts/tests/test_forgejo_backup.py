"""Regression tests for the Forgejo backup safety interlocks."""

import datetime as dt
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[2] / "kubernetes/apps/forgejo-system/forgejo/backup/backup.py"
spec = importlib.util.spec_from_file_location("backup", SOURCE)
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


class TestBackup(unittest.TestCase):
    def test_zero_scale_can_be_omitted(self):
        self.assertEqual(backup.replicas({"spec": {}}), 0)

    def test_watchdog_respects_manual_shutdown(self):
        with patch.object(backup, "api", return_value={"spec": {}}), patch.object(backup, "resume") as resume:
            backup.watchdog()
            resume.assert_not_called()

    def test_only_recover_expired_pause(self):
        now = dt.datetime(2026, 1, 1, 7, 30, tzinfo=dt.timezone.utc)
        for elapsed in (30, 119, 120, 150):
            lease = {"spec": {
                "leaseDurationSeconds": 120,
                "holderIdentity": "paused",
                "renewTime": (now - dt.timedelta(seconds=elapsed)).isoformat(),
            }}
            with patch.object(backup, "now", return_value=now), patch.object(backup, "api", return_value=lease), \
                    patch.object(backup, "resume") as resume:
                backup.watchdog()
                self.assertEqual(resume.called, elapsed >= 120)

    def test_capture_failure_always_resumes(self):
        now = dt.datetime(2026, 1, 1, 7, 19, tzinfo=dt.timezone.utc)
        replies = [{"spec": {"replicas": 1}}, {"spec": {}}, {"items": []}]
        with patch.object(backup, "now", return_value=now), patch.dict("os.environ", HOSTNAME="job"), \
                patch.object(backup, "api", side_effect=replies), patch.object(backup, "update"), \
                patch.object(backup, "capture", side_effect=TimeoutError), patch.object(backup, "resume") as resume:
            with self.assertRaises(TimeoutError):
                backup.nightly()
            resume.assert_called_once_with("job")

    def test_verify_checks_stored_manifest(self):
        with patch.object(backup, "kopia", return_value='[{"id":"s","stats":{"errorCount":1}}]'):
            with self.assertRaises(RuntimeError):
                backup.verify("s")
        with patch.object(backup, "kopia", side_effect=[
            '[{"id":"s","stats":{"errorCount":0,"ignoredErrorCount":0}}]', b"",
        ]) as kopia:
            backup.verify("s")
            self.assertEqual(kopia.call_count, 2)


if __name__ == "__main__":
    unittest.main()
