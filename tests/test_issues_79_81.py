"""Tests for issues #79, #80 and #81 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

A design site whose certificate this Python cannot verify is fetched with the system's certificates, or its curl; a
screen whose accessibility scan broke is named in the report; a reviewer starts only after a gate that passed, and no
run stays open on the board.
"""

import json
import os
import shutil
import ssl
import stat
import tempfile
import unittest
import urllib.error
from unittest import mock

from test_mobile import node
from test_project_gate import GateCase
from test_security import fx, write

SITE = "https://design.example.test"


# --------------------------------------------------------------------------
# #79: certificates

class CertificateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fx-cert-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for store in (fx._HTTPS, fx.CURL_HOSTS):
            self.addCleanup(store.clear)
            store.clear()

    def context(self, has=(), env=None):
        c = mock.Mock()
        c.get_ca_certs.return_value = list(has)
        paths = mock.Mock(capath=None)
        clean = {k: v for k, v in os.environ.items() if k not in ("SSL_CERT_FILE", "SSL_CERT_DIR")}
        with mock.patch.object(fx.ssl, "create_default_context", return_value=c), \
                mock.patch.object(fx.ssl, "get_default_verify_paths", return_value=paths), \
                mock.patch.dict(os.environ, dict(clean, **(env or {})), clear=True):
            fx.https_context()
        return c

    def test_a_python_without_certificates_reads_the_system_s(self):
        bundle = os.path.join(self.tmp, "cert.pem")
        write(bundle, "x")
        with mock.patch.object(fx, "CA_BUNDLES", (os.path.join(self.tmp, "none.pem"), bundle)):
            self.context().load_verify_locations.assert_called_once_with(cafile=bundle)

    def test_a_store_that_is_there_or_named_by_the_person_is_kept(self):
        bundle = os.path.join(self.tmp, "cert.pem")
        write(bundle, "x")
        with mock.patch.object(fx, "CA_BUNDLES", (bundle,)):
            self.context(has=[{"a": 1}]).load_verify_locations.assert_not_called()
            fx._HTTPS.clear()
            self.context(env={"SSL_CERT_FILE": "/mine.pem"}).load_verify_locations.assert_not_called()

    def test_verification_is_never_off(self):
        c = fx.https_context()
        self.assertEqual((c.verify_mode, c.check_hostname), (ssl.CERT_REQUIRED, True))

    def fake_curl(self, body="data", code="200", exit_=0):
        """A curl that writes `body` to --output, its arguments to args.txt."""
        path = os.path.join(self.tmp, "curl")
        write(path, "#!/bin/sh\nprintf '%%s\\n' \"$@\" >> '%s/args.txt'\n"
                    "while [ $# -gt 0 ]; do [ \"$1\" = --output ] && printf '%s' > \"$2\"; shift; done\n"
                    "printf '%s'\nexit %d\n" % (self.tmp, body, code, exit_))
        os.chmod(path, stat.S_IRWXU)
        return mock.patch.dict(os.environ, {"PATH": self.tmp + os.pathsep + os.environ["PATH"]})

    def failing(self, reason):
        opener = mock.Mock()
        opener.open.side_effect = urllib.error.URLError(reason)
        return mock.patch.object(fx.urllib.request, "build_opener", return_value=opener), opener

    def test_a_certificate_python_cannot_verify_goes_to_curl_once_per_host(self):
        patch, opener = self.failing(ssl.SSLCertVerificationError("unable to get local issuer certificate"))
        with patch, self.fake_curl():
            self.assertEqual(fx.design_site_get(SITE + "/a", 100), (b"data", None))
            self.assertEqual(fx.design_site_get(SITE + "/b", 100), (b"data", None))
            self.assertEqual(opener.open.call_count, 1, "the second file goes to curl at once")
            with open(os.path.join(self.tmp, "args.txt")) as f:
                args = f.read().split("\n")
        self.assertEqual(args[0], "-q")  # no curlrc
        self.assertIn("=https", args)
        for unsafe in ("-k", "--insecure", "-L", "--location"):
            self.assertNotIn(unsafe, args)

    def test_curl_s_own_refusals_are_told(self):
        patch, _ = self.failing(ssl.SSLCertVerificationError("no issuer"))
        for kw, limit, words in (({"code": "302"}, 100, "HTTP 302"), ({"exit_": 60}, 100, "curl exit 60"),
                                 ({"body": "x" * 50}, 10, "larger than")):
            with patch, self.fake_curl(**kw):
                data, why = fx.design_site_get(SITE + "/a", limit)
            self.assertIsNone(data)
            self.assertIn(words, why)
            self.assertFalse(fx.CURL_HOSTS)

    def test_another_problem_never_reaches_curl(self):
        patch, _ = self.failing(OSError("connection refused"))
        with patch, mock.patch.object(fx, "curl_get") as curl:
            data, why = fx.design_site_get(SITE + "/a", 100)
        curl.assert_not_called()
        self.assertIn("connection refused", why)


class CurlHistoryTest(GateCase):
    top = {"design": {"sites": [SITE]}}

    def test_the_job_s_history_says_curl_was_used(self):
        self.addCleanup(fx.CURL_HOSTS.clear)
        job = self.job_for("be")
        write(os.path.join(self.factory, "jobs", job, "issue.md"), "%s/web/features/orders/spec.md\n" % SITE)
        index = [{"slug": "orders", "dir": "features/orders", "package": "v1", "files": {"spec.md": {}}}]

        def get(url, limit):
            fx.CURL_HOSTS.add("design.example.test")
            return (json.dumps(index).encode() if url.endswith("features.json") else b"# Orders"), None
        with mock.patch.object(fx, "design_site_get", side_effect=get):
            ctx = self.ctx()
            fx.job_design_unpack(ctx, ctx.load(job))
        self.assertIn("curl", self.raw(job)["history"][-1]["note"])


# --------------------------------------------------------------------------
# #80: the accessibility scan of a phone's screen

class UnscannedScreenTest(GateCase):
    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_a_large_box_is_measured(self):
        got = node("""
const A=require('./runtime/uicheck/app.js');
const w=1600,h=1600,data=Buffer.alloc(w*h*4,255);
for(let y=100;y<1100;y++)for(let x=100;x<1100;x++){const o=(y*w+x)*4;data[o]=0;data[o+1]=0;data[o+2]=0;}
process.stdout.write(JSON.stringify(A.inkOf({width:w,height:h,data},{x:0,y:0,w:1600,h:1600},1)));""")
        self.assertEqual(got["box"], {"x": 100, "y": 100, "w": 1000, "h": 1000})

    def report(self, skipped):
        rep = {"steps": [{"name": "a", "ok": True}], "a11y_skipped": skipped}
        return fx.ui_judge(self.ctx(), rep)

    def test_every_skipped_screen_is_named_and_none_blocks(self):
        rep = self.report([{"page": "Home", "why": "it broke"}, {"page": "Cart", "why": "it broke too"}])
        md = fx.ui_markdown(rep)
        self.assertTrue(md.startswith("UI CHECK: PASS"))
        self.assertIn("## Accessibility not scanned", md)
        self.assertIn("- Home: it broke\n- Cart: it broke too", md)
        self.assertIn("2 screen(s)", fx.a11y_unscanned_note(rep))
        self.assertIn("Home, Cart", fx.a11y_unscanned_note(rep))

    def test_a_clean_report_and_an_old_one(self):
        self.assertNotIn("not scanned", fx.ui_markdown(self.report(None)))
        self.assertIsNone(fx.a11y_unscanned_note(self.report(None)))
        self.assertIsNone(fx.a11y_unscanned_note(None))
        self.assertIn("- a screen: the old sentence", fx.ui_markdown(self.report("the old sentence")))

    def test_each_phone_s_screens_are_kept(self):
        merged = {k: [] for k in ("steps", "shots", "console", "requests", "a11y", "design", "devices", "notes")}
        merged["error"] = None
        for key in ("android-small", "ios-large"):
            fx.mobile_merge(merged, {"a11y_skipped": [{"page": "Home", "why": "x"}]}, {"key": key}, {})
        self.assertEqual([s["page"] for s in merged["a11y_skipped"]], ["[android-small] Home", "[ios-large] Home"])


# --------------------------------------------------------------------------
# #81: reviewers on the board

class ReviewerRunsTest(GateCase):
    def open_runs(self, job):
        return [(r["agent"], r["round"]) for r in self.raw(job).get("runs") or [] if not r.get("ended")]

    def test_no_reviewer_before_a_gate_passed(self):
        job = self.job_for("be")
        self.commit_in(self.work(job, "be"), "a.txt", "work\n")
        ctx = self.ctx()
        j = ctx.load(job)
        j["void"] = {"round": 1, "count": 1, "why": "port 5100 already answers", "at": fx.now()}
        ctx.save(j)
        for agent in ("code", "security", "verifier"):
            code, res = self.fx("ctx", job, "--agent", agent)
            self.assertEqual((code, res.get("next")), (3, "gate"), res)
            self.assertIn("port 5100 already answers", json.dumps(res))
        self.assertEqual(self.open_runs(job), [])
        code, res = self.gate(job)
        self.assertEqual(res["gate"], "PASS", self.checks_md(job))
        self.ok("ctx", job, "--agent", "code")
        self.assertEqual(self.open_runs(job), [("code", 1)])

    def made(self, *runs, stage="review", round_=2):
        return {"id": "T-1", "stage": stage, "round": round_, "runs": [dict(
            {"agent": "code", "wp": None, "cand": None, "round": 1, "started": fx.now(), "ended": None, "result": []},
            **r) for r in runs]}

    def test_a_run_left_by_an_earlier_round_is_closed(self):
        job = self.made({}, {"agent": "ux"}, {"agent": "builder", "wp": "wp1"})
        fx.record_run(mock.Mock(**{"job_dir.return_value": self.factory}), job, "code", "opus", result=[])
        fx.record_run(mock.Mock(**{"job_dir.return_value": self.factory}), job, "builder", "opus", wp="wp2", result=[])
        self.assertEqual([r.get("status") for r in job["runs"][:3]], ["no result", None, None])
        self.assertEqual([(r["agent"], r["round"]) for r in job["runs"][3:]], [("code", 2), ("builder", 2)])

    def test_one_that_wrote_its_result_is_done(self):
        path = os.path.join(self.factory, "review-code.md")
        write(path, "VERDICT: PASS\n")
        job = self.made({"result": [path]})
        fx.record_run(mock.Mock(**{"job_dir.return_value": self.factory}), job, "code", "opus", result=[])
        self.assertEqual(job["runs"][0]["status"], "done")

    def test_the_same_spawn_prepared_twice_is_one_run(self):
        job = self.made({"round": 2})
        fx.record_run(mock.Mock(**{"job_dir.return_value": self.factory}), job, "code", "opus", result=[])
        self.assertEqual(len(job["runs"]), 1)

    def test_a_job_that_is_over_has_no_agent_at_work(self):
        job = self.job_for("be")
        ctx = self.ctx()
        j = ctx.load(job)
        fx.record_run(ctx, j, "code", "opus", result=[])
        ctx.move(j, "handed-off", force=True)
        self.assertEqual(self.open_runs(job), [])
        old = self.made({}, stage="handed-off")
        self.assertEqual(fx.job_view(self.factory, "p", old, {}, {})["running"], [])


if __name__ == "__main__":
    unittest.main()
