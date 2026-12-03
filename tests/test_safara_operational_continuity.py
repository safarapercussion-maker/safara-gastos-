from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
OLD_WORKFLOW = (ROOT / ".github" / "workflows" / "safara-daily-health.yml").read_text(encoding="utf-8")
WORKFLOW = (ROOT / ".github" / "workflows" / "safara-production-health.yml").read_text(encoding="utf-8")


class OperationalContinuityTests(unittest.TestCase):
    def test_test_app_has_no_scheduled_check(self):
        self.assertNotIn("cron:", OLD_WORKFLOW)

    def test_production_check_runs_daily(self):
        self.assertIn('cron: "23 7 * * *"', WORKFLOW)
        self.assertIn("id-token: write", WORKFLOW)

    def test_production_check_retries_and_requires_the_database_result(self):
        self.assertIn("--retry 2", WORKFLOW)
        self.assertIn("--retry-all-errors", WORKFLOW)
        self.assertIn("/functions/v1/safara-prod-health", WORKFLOW)
        self.assertIn("jq -e '.ok == true'", WORKFLOW)
