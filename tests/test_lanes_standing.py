#!/usr/bin/env python3
"""Offline tests for standing merge grants (`paths: all`) in tools/lanes.py. Standard library only."""
import sys
import unittest
from datetime import date
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import lanes  # noqa: E402

TODAY = date(2026, 11, 29)


RISK = "- risk_default: R1\n- review:\n  - R0: checks\n  - R1: agent\n  - R2: owner\n"


def doc(scope="- scope: own-prs\n", risk=RISK, revoked="- revoked_by:\n  - date: 2026-12-31\n  - label: standing-merge-off\n",
        paths="- paths: all\n"):
    return ("## Merge grants\n\n### merge: standing\n" + paths + scope + risk + revoked +
            "- granted_by: owner\n- date: 2026-11-29\n- link: https://example.test/grant\n")


EXACT = ("## Merge grants\n\n### merge: exact\n- paths:\n  - docs/a.md\n- granted_by: owner\n"
         "- date: 2026-11-29\n- link: https://example.test/grant\n")


def covered(text, paths, today=TODAY):
    return lanes.covering_grants(text, paths, today=today)


class Standing(unittest.TestCase):
    def test_valid_block_accepted(self):
        self.assertEqual(lanes.check(doc()), [])
        self.assertEqual(covered(doc(), ["src/x.py", "docs/a.md"])[0], ["standing"])

    def test_missing_scope_invalid(self):
        self.assertTrue(any("scope" in p for p in lanes.check(doc(scope=""))))
        self.assertEqual(covered(doc(scope=""), ["src/x.py"])[0], [])

    def test_missing_revoked_by_invalid(self):
        self.assertTrue(any("revoked_by" in p for p in lanes.check(doc(revoked=""))))
        self.assertEqual(covered(doc(revoked=""), ["src/x.py"])[0], [])

    def test_bad_date_invalid(self):
        for bad in ("2026-13-45", "tomorrow", "2026-1-1"):
            text = doc(revoked=f"- revoked_by:\n  - date: {bad}\n")
            self.assertTrue(any("YYYY-MM-DD" in p for p in lanes.check(text)), bad)
            self.assertEqual(covered(text, ["src/x.py"])[0], [])

    def test_unknown_trigger_invalid(self):
        text = doc(revoked="- revoked_by:\n  - whenever: now\n")
        self.assertTrue(any("unknown revoked_by trigger" in p for p in lanes.check(text)))
        self.assertEqual(covered(text, ["src/x.py"])[0], [])

    def test_missing_risk_default_invalid(self):
        text = doc(risk="- review:\n  - R2: owner\n")
        self.assertTrue(any("risk_default" in p for p in lanes.check(text)))
        self.assertEqual(covered(text, ["src/x.py"])[0], [])
        self.assertTrue(any("risk_default" in p for p in lanes.check(doc(risk="- risk_default: R9\n"))))

    def test_r2_not_owner_invalid(self):
        for how in ("agent", "checks"):
            text = doc(risk=f"- risk_default: R1\n- review:\n  - R2: {how}\n")
            self.assertTrue(any("R2 must be reviewed by owner" in p for p in lanes.check(text)), how)
            self.assertEqual(covered(text, ["src/x.py"])[0], [])

    def test_unknown_review_value_invalid(self):
        text = doc(risk="- risk_default: R1\n- review:\n  - R1: robot\n")
        self.assertTrue(any("robot" in p for p in lanes.check(text)))
        text = doc(risk="- risk_default: R1\n- review:\n  - R5: agent\n")
        self.assertTrue(lanes.check(text))

    def test_missing_level_needs_owner_and_is_valid(self):
        self.assertEqual(lanes.check(doc(risk="- risk_default: R0\n")), [])

    def test_wrong_scope_invalid(self):
        self.assertTrue(lanes.check(doc(scope="- scope: anyone\n")))

    def test_github_file_refused(self):
        names, why = covered(doc(), [".github/CODEOWNERS"])
        self.assertEqual(names, [])
        self.assertTrue(any(".github/" in w for w in why))
        self.assertEqual(covered(doc(), ["src/x.py", ".github/workflows/ci.yml"])[0], [])

    def test_local_board_file_refused(self):
        self.assertEqual(covered(doc(), [".gtd/BOARD.local.md"])[0], [])
        self.assertEqual(covered(doc(), [".gtd/other.md"])[0], [])

    def test_kit_pointer_alone_accepted(self):
        self.assertEqual(covered(doc(), [".gtd/kit"])[0], ["standing"])

    def test_kit_pointer_with_other_file_refused(self):
        self.assertEqual(covered(doc(), [".gtd/kit", "src/x.py"])[0], [])

    def test_expired_date_refused(self):
        names, why = covered(doc(), ["src/x.py"], today=date(2027, 1, 1))
        self.assertEqual(names, [])
        self.assertTrue(any("expired" in w for w in why))
        self.assertEqual(covered(doc(), ["src/x.py"], today=date(2026, 12, 31))[0], ["standing"])

    def test_exact_grants_unchanged(self):
        self.assertEqual(lanes.check(EXACT), [])
        self.assertEqual(covered(EXACT, ["docs/a.md"])[0], ["exact"])
        self.assertEqual(covered(EXACT, ["docs/a.md", "src/x.py"])[0], [])
        self.assertEqual(covered(EXACT, [".gtd/kit"])[0], [])
        bad = EXACT.replace("docs/a.md", ".gtd/BOARD.local.md")
        self.assertTrue(lanes.check(bad))
        self.assertEqual(covered(bad, [".gtd/BOARD.local.md"])[0], [])


if __name__ == "__main__":
    unittest.main()
