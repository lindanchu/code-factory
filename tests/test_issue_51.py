"""Tests for #51 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

fx ui --seed starts the apps before seed.sh, as the gate does, so the seed has something to talk to and the check then
reuses the app fx started (with 3.18.2's record of an app.up that exits after the app answers).
"""

import os
from unittest import mock

from test_security import fx, write
import test_issue_49_50

SEED = ("python3 -c 'import sys,urllib.request; urllib.request.urlopen(\"http://127.0.0.1:%d/\", timeout=5); "
        "print(\"seeded\")'\n" % test_issue_49_50.PORT)


class SeedAfterTheAppsTest(test_issue_49_50.LateExitTest):
    def setUp(self):
        super().setUp()
        write(os.path.join(self.f.jd, "ui", "seed.sh"), SEED)
        write(os.path.join(self.f.jd, "ui", "check.js"), "module.exports = async () => {};\n")

    def test_the_seed_finds_the_app_and_the_check_reuses_it(self):
        seen = {}

        def fake_ui_run(ctx, job, script, out_dir, real_app=True, turn_wait=None):
            seen["app"] = fx.app_start(ctx, job)  # what the check's own start gets
            return {"shots": [], "blocking": [], "notes": []}
        with mock.patch.object(fx, "ui_run", fake_ui_run):
            code, res = self.fx("ui", "T-1", "--seed")
        self.assertEqual(code, 0, res)
        self.assertTrue(res["pass"], res)
        self.assertIn("seeded", fx.read(os.path.join(self.f.jd, "ui", "last-run", "seed.log"), ""))
        self.assertTrue(seen["app"].get("reused"), seen)

    # the inherited tests run in their own module already
    test_the_next_start_reuses_the_app_after_app_up_ended_late = None
    test_status_says_running = None


if __name__ == "__main__":
    import unittest
    unittest.main()
