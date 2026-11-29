"""Tests for issues #41 and #42 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

#41: two runs of one job (the UI and the UX reviewer) never drive a browser against the job's app at the same moment:
     the second waits for the first's turn, saying whom it waits for, or answers `next: wait`.
#42: requests the UI check answered itself (route.fulfill / route.abort, setOffline, t.expectFailure) are notes of the
     report, not blocking request failures.
"""

import contextlib
import http.server
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from test_security import FX_PATH, fx, load_json, slurp, write
from test_desktop import CODE, NODE, Ctx, node_modules

try:
    import fcntl
except ImportError:  # no flock on Windows, where fx itself needs WSL
    fcntl = None


class FakeCtx(Ctx):
    def __init__(self, factory, cfg=None):
        super().__init__(cfg or {})
        self.factory = factory


class StateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="fx-turn-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.dict(os.environ, {"FACTORY_STATE_DIR": os.path.join(self.tmp, "state")})
        p.start()
        self.addCleanup(p.stop)
        self.ctx = FakeCtx(os.path.join(self.tmp, "factory"))
        self.job = {"id": "T-1"}

    @contextlib.contextmanager
    def held_by(self, job, app, what):
        """Another fx holding the job's browser turn: the lock taken on a file of its own, its holder written."""
        with open(fx.browser_turn_file(fx.browser_turn_key(self.ctx, job, app)), "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            f.seek(0)
            f.truncate()
            f.write(json.dumps({"what": what, "since": "2026-11-29T10:00:00Z", "pid": 4242}))
            f.flush()
            yield f


@unittest.skipIf(fcntl is None, "no flock here")
class BrowserTurnTest(StateCase):
    def test_a_second_run_of_the_job_waits_and_says_for_whom(self):
        said = io.StringIO()
        with self.held_by(self.job, "web", "fx ui T-1 (ux-walk.js, report in round-1/ux)"):
            with contextlib.redirect_stderr(said), self.assertRaises(fx.FxError) as e:
                with fx.browser_turn(self.ctx, self.job, "web", "fx ui T-1 (check.js)", wait=0.3):
                    self.fail("the turn is held by another run")
        self.assertEqual(e.exception.code, fx.EXIT_WAIT)
        self.assertEqual(e.exception.extra["next"], "wait")
        self.assertIn("ux-walk.js", str(e.exception))
        self.assertIn("end each other's session", str(e.exception))
        self.assertEqual(e.exception.extra["browser_turn"]["pid"], 4242)
        self.assertIn("waits for its turn", said.getvalue())
        self.assertIn("ux-walk.js", said.getvalue())

    def test_it_goes_on_once_the_other_run_ends(self):
        f = open(fx.browser_turn_file(fx.browser_turn_key(self.ctx, self.job, "web")), "a+")
        fcntl.flock(f, fcntl.LOCK_EX)
        threading.Timer(0.6, f.close).start()
        t0 = time.time()
        with contextlib.redirect_stderr(io.StringIO()):
            with fx.browser_turn(self.ctx, self.job, "web", "fx ui T-1 (check.js)"):   # the gate: waits as long as it takes
                waited = time.time() - t0
                holder = json.loads(slurp(fx.browser_turn_file(fx.browser_turn_key(self.ctx, self.job, "web"))))
        self.assertGreaterEqual(waited, 0.5)
        self.assertEqual(holder["what"], "fx ui T-1 (check.js)")
        self.assertEqual(holder["pid"], os.getpid())

    def test_another_job_another_app_or_another_factory_does_not_wait(self):
        with self.held_by(self.job, "web", "fx ui T-1"):
            for ctx, job, app in ((self.ctx, {"id": "T-2"}, "web"), (self.ctx, {"id": "T-1-c1"}, "web"),
                                  (self.ctx, self.job, "admin"), (FakeCtx(os.path.join(self.tmp, "other")), self.job, "web")):
                with fx.browser_turn(ctx, job, app, "fx ui", wait=0):
                    pass

    def test_the_same_fx_does_not_wait_for_itself(self):
        with fx.browser_turn(self.ctx, self.job, "web", "fx ui T-1 (gate)", wait=0):
            with fx.browser_turn(self.ctx, self.job, "web", "fx ui T-1 (again)", wait=0):
                pass
            # still held for others while the outer one runs
            with open(fx.browser_turn_file(fx.browser_turn_key(self.ctx, self.job, "web")), "a+") as f:
                with self.assertRaises(OSError):
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with self.held_by(self.job, "web", "free again"):
            pass

    def test_ui_run_holds_the_turn_while_the_check_runs(self):
        seen = {}

        def in_turn(ctx, job, script, out_dir, real_app, name):
            with open(fx.browser_turn_file(fx.browser_turn_key(ctx, job, name)), "a+") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    seen["free"] = True
                except OSError:
                    seen["free"] = False
            return {"steps": []}

        with mock.patch.object(fx, "ui_repo", lambda ctx, job: "web"), \
                mock.patch.object(fx, "is_whole_job", lambda job: True), \
                mock.patch.object(fx, "ui_run_in_turn", in_turn):
            fx.ui_run(self.ctx, self.job, "/x/check.js", "/x/out")
            self.assertFalse(seen["free"])
            with self.held_by(self.job, "web", "fx ui T-1 (ux)"), self.assertRaises(fx.FxError) as e:
                fx.ui_run(self.ctx, self.job, "/x/check.js", "/x/out", turn_wait=0)
        self.assertEqual(e.exception.code, fx.EXIT_WAIT)

    def test_an_agents_run_waits_as_long_as_fx_run_or_max_wait(self):
        self.assertEqual(fx.agent_turn_wait(), fx.ledger_settings()["agent_wait_sec"])
        with mock.patch.object(fx, "_MAX_WAIT", [12]):
            self.assertEqual(fx.agent_turn_wait(), 12.0)

    def test_fx_ui_and_review_ui_wait_like_an_agent(self):
        src = slurp(FX_PATH)
        self.assertEqual(src.count("turn_wait=agent_turn_wait()"), 2)


class ReviewerInstructionsTest(unittest.TestCase):
    def test_ui_and_ux_reviewers_run_a_401_again_before_reporting_it(self):
        for name in ("factory-reviewer-ui.md", "factory-reviewer-ux.md"):
            text = slurp(os.path.join(CODE, "..", "..", "agents", name))
            self.assertIn("401", text, name)
            self.assertIn("run it again", text, name)


class JudgeInjectedTest(unittest.TestCase):
    def judge(self, requests):
        return fx.ui_judge(Ctx({}), {"steps": [{"name": "AC1", "ok": True}], "requests": requests, "console": []})

    def test_what_the_check_answered_itself_is_a_note(self):
        rep = self.judge([
            {"url": "http://a/api/list", "method": "GET", "status": 500, "blocking": False, "injected": "route"},
            {"url": "http://a/api/create", "method": "POST", "failure": "net::ERR_INTERNET_DISCONNECTED",
             "injected": "route"},
            {"url": "http://a/api/x", "method": "GET", "failure": "net::ERR_INTERNET_DISCONNECTED", "injected": "offline"},
            {"url": "http://a/api/boom", "method": "GET", "status": 503, "blocking": False, "injected": "expected"},
        ])
        self.assertEqual(rep["blocking"], [])
        self.assertEqual(len(rep["notes"]), 4)
        self.assertIn("route handler", rep["notes"][0])
        self.assertIn("offline", rep["notes"][2])
        self.assertIn("t.expectFailure", rep["notes"][3])

    def test_the_apps_own_failures_still_block(self):
        rep = self.judge([
            {"url": "http://a/api/list", "method": "GET", "status": 500, "blocking": True},
            {"url": "http://a/api/save", "method": "POST", "failure": "net::ERR_CONNECTION_REFUSED"},
            {"url": "http://a/api/none", "method": "GET", "status": 404, "blocking": False},
        ])
        self.assertEqual(len(rep["blocking"]), 2)
        self.assertEqual(rep["notes"], ["request GET http://a/api/none -> 404"])


class Api(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            body, kind, status = PAGE.encode(), "text/html", 200
        elif self.path.startswith("/api/real500") or self.path.startswith("/api/boom"):
            body, kind, status = b"{}", "application/json", 500
        else:
            body, kind, status = b"[]", "application/json", 200
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET

    def log_message(self, *a):
        pass


PAGE = """<!doctype html><html lang="en"><head><title>t</title></head><body><main><h1>List</h1>
<script>window.call = (p, m) => fetch(p, { method: m || 'GET' }).then((r) => r.status, () => 'failed');</script>
</main></body></html>"""

CHECK_JS = r"""
const ui = require(process.env.FACTORY_UI);
ui.run(async (t) => {
  await t.goto('/');
  await t.step('server error', async () => {
    const h = (r) => r.fulfill({ status: 500, body: '{}' });
    await t.page.route('**/api/list', h);
    if (await t.page.evaluate(() => call('/api/list')) !== 500) throw new Error('not answered');
    await t.page.unroute('**/api/list', h);
    if (await t.page.evaluate(() => call('/api/list')) !== 200) throw new Error('unroute did not reach the route');
  });
  await t.step('network lost on create', async () => {
    await t.context.route('**/api/create', (r) => r.abort('internetdisconnected'));
    if (await t.page.evaluate(() => call('/api/create', 'POST')) !== 'failed') throw new Error('not aborted');
  });
  await t.step('offline', async () => {
    await t.page.context().setOffline(true);
    if (await t.page.evaluate(() => call('/api/offline')) !== 'failed') throw new Error('not offline');
    await t.context.setOffline(false);
  });
  await t.step('expected', async () => {
    await t.expectFailure(/\/api\/boom/, () => t.page.evaluate(() => call('/api/boom')));
  });
  await t.page.evaluate(() => call('/api/real500'));
});
"""


@unittest.skipUnless(NODE and node_modules(), "needs Node and Playwright for the factory")
class InTheBrowserTest(unittest.TestCase):
    """factory-ui.js in Chromium: what the check answers itself is recorded as injected, the app's own 500 is not."""

    def test_injected_failures_are_notes(self):
        tmp = tempfile.mkdtemp(prefix="fx-inject-")
        self.addCleanup(shutil.rmtree, tmp, True)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Api)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        out = os.path.join(tmp, "out")
        write(os.path.join(tmp, "check.js"), CHECK_JS)
        env = dict(os.environ, NODE_PATH=node_modules(), BASE_URL="http://127.0.0.1:%d" % srv.server_address[1],
                   PATH=os.path.dirname(NODE) + os.pathsep + os.environ.get("PATH", ""),
                   FACTORY_UI=os.path.join(CODE, "factory-ui.js"), FACTORY_UI_REPORT=os.path.join(out, "ui-report.json"),
                   FACTORY_UI_SHOTS=os.path.join(out, "shots"), FACTORY_UI_VIEWPORTS="[[1280,800]]",
                   HOME=os.path.expanduser("~"))
        p = subprocess.run([NODE, os.path.join(tmp, "check.js")], cwd=tmp, env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, timeout=300)
        rep = load_json(os.path.join(out, "ui-report.json"))
        if rep.get("browser_missing"):
            self.skipTest("Playwright could not launch Chromium: %s" % rep["browser_missing"])
        self.assertIsNone(rep.get("error"), p.stdout)
        self.assertEqual([(s["name"], s.get("error")) for s in rep["steps"] if not s["ok"]], [])
        by = {(r["url"].split("/api/")[-1], r.get("injected")) for r in rep["requests"]}
        self.assertEqual(by, {("list", "route"), ("create", "route"), ("offline", "offline"), ("boom", "expected"),
                              ("real500", None)}, rep["requests"])
        judged = fx.ui_judge(Ctx({}), rep)
        self.assertEqual(len(judged["blocking"]), 1, judged["blocking"])
        self.assertIn("real500", judged["blocking"][0])
        self.assertEqual(sum("api/" in n for n in judged["notes"]), 4, judged["notes"])


if __name__ == "__main__":
    unittest.main()
