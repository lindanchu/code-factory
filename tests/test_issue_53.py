"""Tests for issue #53 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

ZAP in a job's gate only when it can block (security.zap_gate: auto, always, never), a gate without ZAP counted
without ZAP's memory, fx selftest scanning whatever zap_gate says, and an API scan cut to the job's routes when
the OpenAPI description cannot be read.
"""

import http.server
import json
import os
import threading
import time
import unittest
from unittest import mock

from test_security import FxTestCase, fx, load_json, slurp, write

NO_BASELINE = "no ZAP baseline of the base branch: run fx selftest to make one; ZAP did not run in this gate"


class ZapCase(FxTestCase):
    cfg = {"app": {"up": "true"}, "security": {"required": ["zap"], "scanners": {"headers": False}}}

    def set_security(self, **security):
        cfg = load_json(os.path.join(self.f.factory, "factory.json"))
        cfg["security"].update(security)
        write(os.path.join(self.f.factory, "factory.json"), json.dumps(cfg))

    def zap_baseline(self):
        write(os.path.join(self.f.factory, "baseline.json"), json.dumps({
            "security": {"zap": []}, "security_scan": {"zap": fx.scan_signature(self.f.ctx(), "zap")}}))

    def gate_app(self, found=()):
        """A gate of a change to the app's code, with ZAP (finding found) and the places it asks for recorded."""
        self.f.commit({"page.py": "x = 1\n"})
        scans, places = [], []
        take = fx.place_take

        def place_take(kind, *a, **k):
            places.append((kind, bool(k.get("no_zap"))))
            return take(kind, *a, **k)
        with mock.patch.object(fx, "app_start", return_value={"url": "http://127.0.0.1:5100/"}), \
                mock.patch.object(fx, "app_stop"), mock.patch.object(fx, "docker_running", return_value=True), \
                mock.patch.object(fx, "scan_zap", lambda *a, **k: scans.append(1) or ([dict(x) for x in found], None)), \
                mock.patch.object(fx, "place_take", place_take):
            res = self.gate()[1]
        return res, scans, dict(places)

    def security_md(self):
        return slurp(os.path.join(self.f.jd, "round-1", "security.md"))


class AutoTest(ZapCase):
    # zap_gate auto set on purpose: since 3.21 a missing zap_gate is "ask" (tests/test_zap_ask.py)
    cfg = {"app": {"up": "true"}, "security": {"required": ["zap"], "scanners": {"headers": False}, "zap_gate": "auto"}}

    def test_without_a_baseline_the_gate_skips_zap_says_so_and_holds_no_room_for_it(self):
        self.assertEqual(fx.zap_gate(self.f.ctx()), "auto")
        res, scans, places = self.gate_app()
        self.assertEqual(scans, [], "nothing ZAP found could block: it did not run")
        self.assertEqual(res["gate"], "PASS", self.checks_md())  # a required ZAP left out on purpose is not missed
        self.assertTrue(any(s.startswith("zap: " + NO_BASELINE) for s in res["skipped"]), res["skipped"])
        self.assertIn(NO_BASELINE, self.security_md())
        zs = self.f.job()["zap_scoped"]["-"]
        self.assertEqual(zs["kind"], "off")
        self.assertTrue(fx.zap_scope_words(zs).startswith("not run: " + NO_BASELINE))  # in the pull request
        self.assertTrue(places[fx.GATE_APP], "the app phase is counted without ZAP's memory")
        self.assertFalse(places.get(fx.GATE_CHECKS, False))
        self.assertFalse(fx.gate_zap_planned(self.f.ctx(), self.f.job()))

    def test_with_a_baseline_the_gate_runs_it(self):
        self.zap_baseline()
        self.assertIsNone(fx.zap_gate_skip(self.f.ctx()))
        res, scans, places = self.gate_app()
        self.assertEqual(scans, [1])
        self.assertFalse(any(NO_BASELINE in s for s in res["skipped"]), res["skipped"])
        self.assertFalse(places[fx.GATE_APP])
        self.assertTrue(fx.gate_zap_planned(self.f.ctx(), self.f.job()))

    def test_a_baseline_of_other_scans_is_none(self):
        self.zap_baseline()
        self.set_security(zap_mode="full")  # other scans: its findings cannot be told from the base's
        why = fx.zap_gate_skip(self.f.ctx())
        self.assertIn("from these scan settings", why)
        self.assertIn("run fx selftest to make one", why)

    def test_a_word_fx_does_not_know_is_the_default(self):
        self.set_security(zap_gate="sometimes")
        self.assertEqual(fx.zap_gate(self.f.ctx()), "ask")  # the default since 3.21

    def test_fx_security_still_runs_zap(self):
        self.f.commit({"page.py": "x = 1\n"})
        scans = []
        with mock.patch.object(fx, "docker_running", return_value=True), \
                mock.patch.object(fx, "scan_zap", lambda *a, **k: scans.append(1) or ([], None)):
            res = fx.run_security(self.f.ctx(), self.f.job(), os.path.join(self.tmp, "r"), "http://127.0.0.1:5100/")
        self.assertEqual(scans, [1])
        self.assertFalse(res["required_failed"], res["required_failed"])

    def test_gaps_say_it(self):
        self.assertIn("no job's gate runs ZAP until fx selftest makes one", " | ".join(fx.security_gaps(self.f.ctx())))


class AlwaysAndNeverTest(ZapCase):
    def test_always_runs_it_without_a_baseline(self):
        self.set_security(zap_gate="always")
        res, scans, places = self.gate_app([{"tool": "zap", "rule": "zap-1", "message": "m", "severity": "high",
                                             "location": "u", "paths": ["/a"]}])
        self.assertEqual(scans, [1])
        self.assertTrue(any(s.startswith("zap: no baseline of the base branch from these scans") for s in res["skipped"]),
                        res["skipped"])
        self.assertFalse(places[fx.GATE_APP])
        self.assertEqual(res["gate"], "PASS", "reported, not blocking")

    def test_never_runs_it_in_no_gate_even_with_a_baseline(self):
        self.zap_baseline()
        self.set_security(zap_gate="never")
        res, scans, places = self.gate_app()
        self.assertEqual(scans, [])
        self.assertEqual(res["gate"], "PASS", self.checks_md())
        sk = [s for s in res["skipped"] if s.startswith("zap: ")]
        self.assertTrue(sk and "security.zap_gate is \"never\"" in sk[0] and "fx selftest" in sk[0]
                        and "fx audit-scan" in sk[0], res["skipped"])
        self.assertTrue(places[fx.GATE_APP])
        self.assertIn("security.zap_gate is never", " | ".join(fx.security_gaps(self.f.ctx())))

    def test_never_does_not_ask_for_docker(self):
        self.set_security(zap_gate="never")
        self.f.commit({"page.py": "x = 1\n"})
        with mock.patch.object(fx, "docker_running", return_value=False), \
                mock.patch.object(fx, "scan_zap", side_effect=AssertionError("no ZAP in this gate")):
            res = fx.run_security(self.f.ctx(), self.f.job(), os.path.join(self.tmp, "r"), "http://127.0.0.1:5100/",
                                  gate=True)
        self.assertFalse(res["required_failed"], res["required_failed"])
        self.assertFalse(any("Docker" in s for s in res["skipped"]), res["skipped"])


class SelftestRunsZapTest(ZapCase):
    def selftest(self):
        scans = []

        def zap(ctx, job, url, rdir, notes=None, image=None, only=None, on_pass=None, api_at=None):
            scans.append(sorted(only))
            for r in only:
                on_pass(r, [])
            return [], None
        with mock.patch.object(fx, "app_start", return_value={"url": "http://127.0.0.1:5100/"}), \
                mock.patch.object(fx, "app_stop"), mock.patch.object(fx, "scan_zap", zap):
            self.fx("selftest")
        return scans

    def test_never_still_scans_in_selftest_and_makes_the_baseline(self):
        self.set_security(zap_gate="never", required=[])
        self.assertEqual(self.selftest(), [["zap"]])
        self.assertEqual(fx.baseline_state(self.f.ctx(), "zap")[0], "ok")

    def test_auto_blocks_after_one_selftest(self):
        self.set_security(required=[], zap_gate="auto")  # set on purpose: the default is "ask" since 3.21
        self.assertIsNotNone(fx.zap_gate_skip(self.f.ctx()))
        self.assertEqual(self.selftest(), [["zap"]])
        self.assertIsNone(fx.zap_gate_skip(self.f.ctx()), "the baseline is there: the gates scan")


class GateCostWithoutZapTest(FxTestCase):
    def test_a_gate_without_zap_is_not_counted_at_zaps_memory(self):
        cfg, f, kind = fx.ledger_settings(), self.f.factory, fx.GATE_APP
        fx.cost_learn(f, kind, {"docker_mb": 20000, "host_mb": 2000, "cpu": 4}, 600)
        with_zap, _ = fx.cost_expected(cfg, f, kind)
        self.assertAlmostEqual(with_zap["docker_mb"], 20000 * cfg["safety"])
        need, source = fx.cost_expected(cfg, f, kind, no_zap=True)
        self.assertIn("without ZAP", source)
        cap = {"docker_mb": 400000.0, "host_mb": 400000.0, "cpu": 64.0}
        got = fx.need_abs(need, cap)
        self.assertLessEqual(got["docker_mb"], with_zap["docker_mb"], "never more than a gate with ZAP")
        small = fx.need_abs(need, {"docker_mb": 8000.0, "host_mb": 8000.0, "cpu": 8.0})
        self.assertAlmostEqual(small["docker_mb"], 8000.0 * cfg["first_guess"]["docker_mb"])
        fx.cost_learn(f, kind, {"docker_mb": 3000, "host_mb": 1000, "cpu": 2}, 300, no_zap=True)
        self.assertAlmostEqual(fx.cost_expected(cfg, f, kind, no_zap=True)[0]["docker_mb"], 3000 * cfg["safety"])
        self.assertAlmostEqual(fx.cost_expected(cfg, f, kind)[0]["docker_mb"], 20000 * cfg["safety"],
                               "a gate with ZAP is still counted by those that ran it")

    def test_what_a_gate_learns_is_what_it_ran(self):
        f, kind = self.f.factory, fx.GATE_APP
        peak = {"docker_mb": 100, "host_mb": 100}
        fx.place_learn({"kind": kind, "factory": f, "no_zap": True, "started": time.time()}, peak, 1, 1)
        fx.place_learn({"kind": kind, "factory": f, "no_zap": True, "zap_ran": True, "started": time.time()}, peak, 1, 1)
        fx.place_learn({"kind": kind, "factory": f, "started": time.time()}, peak, 1, 1)
        rows = fx.costs_load()["%s|%s" % (f, kind)]
        self.assertEqual([bool(r.get("no_zap")) for r in rows], [True, False, False])

    def test_scan_zap_marks_its_place(self):
        lease = {"kind": fx.GATE_APP, "no_zap": True}
        place = mock.MagicMock(lease=lease)
        with mock.patch.object(fx, "_PLACES", [place]), \
                mock.patch.object(fx, "scan_zap_in", return_value=([], None)):
            fx.scan_zap(self.f.ctx(), self.f.job(), "http://127.0.0.1:5100/", os.path.join(self.tmp, "z"))
        self.assertTrue(lease["zap_ran"])


class Answer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/openapi.json"):
            body, ctype, code = b"<!DOCTYPE html>\n<html><title>Log in</title>", "text/html; charset=UTF-8", 200
        elif self.path.startswith("/gone.json"):
            body, ctype, code = b'{"message": "Not Found"}', "application/json", 404
        elif self.path.startswith("/nopaths.json"):
            body, ctype, code = b'{"message": "Unauthenticated."}', "application/json", 200
        else:
            body, ctype, code = b"", "text/plain", 500
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class OpenApiUnreadableTest(ZapCase):
    def setUp(self):
        super().setUp()
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = "http://127.0.0.1:%d/" % self.srv.server_address[1]

    def test_why_it_could_not_be_read(self):
        spec, why = fx.openapi_fetch(self.url + "openapi.json")
        self.assertIsNone(spec)
        for words in (self.url + "openapi.json", "HTTP 200", "text/html; charset=UTF-8", "no JSON",
                      'begins "<!DOCTYPE html> <html><title>Log in</title>"'):
            self.assertIn(words, why)
        spec, why = fx.openapi_fetch(self.url + "gone.json")
        self.assertIn("HTTP 404", why)
        self.assertIn("application/json", why)
        self.assertIn("Not Found", why)
        spec, why = fx.openapi_fetch(self.url + "nopaths.json")
        self.assertIn("no OpenAPI description (no paths)", why)
        spec, why = fx.openapi_fetch("http://127.0.0.1:9/openapi.json", timeout=5)
        self.assertIn("could not be fetched", why)

    def test_the_api_scan_falls_back_to_the_jobs_routes(self):
        self.set_security(zap_openapi="/openapi.json")
        write(fx.perm_file(self.f.ctx()), json.dumps({"requests": {
            "GET /api/projects/{project}": {"own": {"project": 7}},
            "POST /api/projects/{project}/notes": {"other": {"project": 9}, "body": {"text": "hi"}}}}))
        rdir = os.path.join(self.tmp, "zap")
        notes = []
        found, err = fx.scan_zap(self.f.ctx(), self.f.job(), self.url, rdir, notes=notes,
                                 api_routes={"GET /api/projects/{project}", "POST /api/projects/{project}/notes"})
        self.assertIsNone(err)
        note = next(n for n in notes if "could not read the OpenAPI description" in n)
        for words in (self.url + "openapi.json", "HTTP 200", "text/html", "<!DOCTYPE html>",
                      "covered the 2 operation(s) of the routes the job's change reaches", "permission scope"):
            self.assertIn(words, note)
        self.assertNotIn("covers every route", " ".join(notes))
        built = load_json(os.path.join(rdir, "openapi-routes.json"))
        self.assertEqual(sorted(built["paths"]), ["/api/projects/{project}", "/api/projects/{project}/notes"])
        get = built["paths"]["/api/projects/{project}"]["get"]
        self.assertEqual(get["parameters"][0]["example"], "7")
        post = built["paths"]["/api/projects/{project}/notes"]["post"]
        self.assertEqual(post["requestBody"]["content"]["application/json"]["example"], {"text": "hi"})
        api = [c["argv"] for c in self.f.calls("docker") if "zap-api-scan.py" in " ".join(c["argv"])]
        self.assertTrue(api and "/zap/wrk/openapi-routes.json" in api[-1], api)

    def test_without_a_scope_the_whole_app_with_a_note(self):
        self.set_security(zap_openapi="/openapi.json", zap_gate="always")
        self.f.commit({"page.py": "x = 1\n"})
        asked = []
        with mock.patch.object(fx, "docker_running", return_value=True), \
                mock.patch.object(fx, "scan_zap", lambda *a, **k: asked.append(k.get("api_routes")) or ([], None)):
            res = fx.run_security(self.f.ctx(), self.f.job(), os.path.join(self.tmp, "r"), self.url, gate=True,
                                  scope={"kind": "full", "why": "the permission scan called the whole table"})
        self.assertEqual(asked, [None], "nothing to cut it to")
        self.assertTrue(any("covers every route of the app: no permission scope" in n and "whole table" in n
                            for n in res["notes"]), res["notes"])

    def test_routes_fx_cannot_describe_scan_everything_and_say_so(self):
        built, n = fx.openapi_of_routes({"/no-method", "BREW /coffee"})
        self.assertEqual(n, 0)
        self.set_security(zap_openapi="/openapi.json")
        notes = []
        fx.scan_zap(self.f.ctx(), self.f.job(), self.url, os.path.join(self.tmp, "zap"), notes=notes,
                    api_routes={"/no-method"})
        self.assertTrue(any("covers every route" in n and "HTTP 200" in n for n in notes), notes)


if __name__ == "__main__":
    unittest.main()
