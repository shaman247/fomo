"""The stale-data check must tell old from unknown."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from check_live_export import report

NOW = datetime(2027, 1, 6, 12, tzinfo=timezone.utc)


class LiveExportAgeTests(unittest.TestCase):
    def code(self, manifest):
        return report(manifest, NOW, 36)[0]

    def test_age_limit(self):
        for hours, code in [(1, 0), (36, 0), (37, 1), (24 * 23, 1)]:
            exported = (NOW - timedelta(hours=hours)).astimezone(timezone(timedelta(hours=-5)))
            self.assertEqual(self.code({'exportedAt': exported.isoformat()}), code, hours)

    def test_unknown_is_not_fresh(self):
        for manifest in ({}, {'exportedAt': None}, {'exportedAt': 'yesterday'}):
            self.assertEqual(self.code(manifest), 2)


if __name__ == '__main__':
    unittest.main()
