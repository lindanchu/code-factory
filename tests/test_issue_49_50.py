"""Tests for #49 and #50 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

An app.up that starts the app in the background, waits for it itself and exits a moment after the app answers: fx
still knows it started that app, so the next start reuses it instead of refusing the port.
"""

import os
import signal
import time
import unittest

from test_security import FxTestCase, fx, write

PORT = 25480

# app.up: a server in the background (its pid kept for app.down), then app.up's own wait, then a late exit
UP = ("python3 -c 'import http.server,sys; http.server.HTTPServer((\"127.0.0.1\", int(sys.argv[1])), "
      "http.server.SimpleHTTPRequestHandler).serve_forever()' {port} >/dev/null 2>&1 & echo $! > server.pid; "
      "sleep 4; exit 0")
DOWN = "kill $(cat server.pid) 2>/dev/null; rm -f server.pid; true"


class LateExitTest(FxTestCase):
    cfg = {"app": {"up": UP, "down": DOWN, "health": "/", "start_timeout_sec": 30, "detach_wait_sec": 1},
           "ports": {"base": PORT, "step": 10}}

    def setUp(self):
        super().setUp()
        write(os.path.join(self.f.factory, "checks.sh"), "exit 0\n")
        self.f.save_job(port=PORT)
        self.addCleanup(self.stop_server)

    def stop_server(self):
        try:
            self.fx("app", "down", "T-1")
        finally:
            pid_file = os.path.join(self.f.wt, "server.pid")
            if os.path.exists(pid_file):
                try:
                    os.kill(int(open(pid_file).read().strip()), signal.SIGTERM)
                except (OSError, ValueError):
                    pass

    def state(self):
        return fx.json.loads(fx.read(fx.app_state_path(self.f.ctx(), self.job()), "{}"))

    def job(self):
        return self.f.ctx().load("T-1")

    def wait_for_app_up_to_end(self):
        f = self.state()["exit_file"]
        t0 = time.time()
        while not os.path.exists(f) and time.time() - t0 < 20:
            time.sleep(0.2)
        self.assertTrue(os.path.exists(f))

    def test_the_next_start_reuses_the_app_after_app_up_ended_late(self):
        code, res = self.fx("app", "up", "T-1")
        self.assertEqual(code, 0, res)
        self.assertNotIn("detached", self.state())  # app.up was still waiting when fx stopped watching it
        self.wait_for_app_up_to_end()
        self.assertEqual(fx.read(self.state()["exit_file"], "").strip(), "0")
        self.assertTrue(fx.app_detached(self.state()))
        code, res = self.fx("app", "up", "T-1")
        self.assertEqual(code, 0, res)  # not "port ... already answers, and fx did not start that"
        self.assertTrue(res.get("reused") or res.get("apps"), res)

    def test_status_says_running(self):
        code, res = self.fx("app", "up", "T-1")
        self.assertEqual(code, 0, res)
        self.wait_for_app_up_to_end()
        rows = fx.app_status_rows(self.f.ctx(), self.job()) if hasattr(fx, "app_status_rows") else None
        if rows is None:
            code, res = self.fx("app", "status", "T-1")
            self.assertEqual(code, 0, res)
            self.assertIn('"running": true', fx.json.dumps(res))
        else:
            self.assertTrue(all(r["running"] for r in rows.values()), rows)


class DetachedRuleTest(unittest.TestCase):
    def test_what_counts_as_fx_s_app(self):
        tmp = os.path.realpath(fx.tempfile.mkdtemp(prefix="fx-49-"))
        self.addCleanup(fx.shutil.rmtree, tmp, True)
        f = os.path.join(tmp, "app.exit")
        dead = 2 ** 22 + 12345  # no such process
        self.assertTrue(fx.app_detached({"detached": True}))
        self.assertFalse(fx.app_detached({"pid": dead, "exit_file": f}))  # no record: not fx's
        write(f, "1")
        self.assertFalse(fx.app_detached({"pid": dead, "exit_file": f}))  # app.up failed
        write(f, "0")
        self.assertTrue(fx.app_detached({"pid": dead, "exit_file": f}))
        os.remove(f)
        self.assertFalse(fx.app_detached({"pid": os.getpid(), "exit_file": f}))  # still running: tracked by its pid
        self.assertFalse(fx.app_detached({"pid": dead}))

    def test_the_wrapper_keeps_app_up_s_exit_code(self):
        tmp = os.path.realpath(fx.tempfile.mkdtemp(prefix="fx-49w-"))
        self.addCleanup(fx.shutil.rmtree, tmp, True)
        for cmd, rc in (("true", 0), ("exit 3", 3), ("echo hi; exit 0", 0)):
            f = os.path.join(tmp, "exit-%d" % rc)
            p = fx.subprocess.run(["bash", "-c", fx.app_up_recording_exit(cmd, f)], capture_output=True)
            self.assertEqual(p.returncode, rc)
            self.assertEqual(fx.read(f, "").strip(), str(rc))


if __name__ == "__main__":
    unittest.main()
