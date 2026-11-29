"""Tests for ZAP asked per job (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

security.zap_gate "ask", the default when factory.json does not set it: the person says for each job whether its gate
runs ZAP (fx new --zap yes|no, fx zap <job> on|off, kept in job.json's zap and through a rework). A gate runs or skips
ZAP by that answer, a job nobody asked runs none, and the machine counts the gate by the same decision. "auto",
"always" and "never" work as in 3.20.0 and are never asked.
"""

import json
import os
import unittest

from test_issue_53 import NO_BASELINE, ZapCase
from test_project_repos import ProjectCase
from test_security import fx, load_json, slurp, write

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(fx.__file__)), "templates", "config.json")
HIGH = {"tool": "zap", "rule": "zap-1", "message": "m", "severity": "high", "location": "u", "paths": ["/a"]}
CHOSE_NO = "ZAP not run in this gate: the person chose no for this job (fx zap T-1 on to change)"


class AskGateTest(ZapCase):
    """ZapCase's factory.json sets no zap_gate: the default, "ask"."""

    def answer(self, run):
        self.f.save_job(zap={"run": run, "by": "person", "at": "2026-11-29T10:00:00+07:00"})

    def test_a_missing_key_is_ask_and_so_is_the_template(self):
        self.assertNotIn("zap_gate", load_json(os.path.join(self.f.factory, "factory.json"))["security"])
        self.assertEqual(fx.zap_gate(self.f.ctx()), "ask")
        self.assertEqual(load_json(TEMPLATE)["security"]["zap_gate"], "ask")
        self.assertIn("security.zap_gate is ask", " | ".join(fx.security_gaps(self.f.ctx())))

    def test_no_answer_skips_zap_and_says_how_to_turn_it_on(self):
        self.assertIsNone(fx.job_zap(self.f.job()))
        res, scans, places = self.gate_app()
        self.assertEqual(scans, [])
        self.assertEqual(res["gate"], "PASS", self.checks_md())  # a required ZAP left out on purpose is not missed
        sk = [s for s in res["skipped"] if s.startswith("zap: ")]
        self.assertTrue(sk and "nobody said whether this job's gate runs ZAP" in sk[0]
                        and "fx zap T-1 on" in sk[0], res["skipped"])
        self.assertNotIn(NO_BASELINE, " ".join(res["skipped"]))
        self.assertTrue(places[fx.GATE_APP], "no ZAP memory held for a ZAP that does not run")
        self.assertFalse(fx.gate_zap_planned(self.f.ctx(), self.f.job()))
        self.assertIn("fx zap T-1 on", fx.zap_scope_words(self.f.job()["zap_scoped"]["-"]))

    def test_no_skips_zap_naming_the_persons_choice(self):
        self.answer(False)
        self.zap_baseline()  # a baseline does not overrule the person
        res, scans, places = self.gate_app()
        self.assertEqual(scans, [])
        self.assertEqual(res["gate"], "PASS", self.checks_md())
        self.assertIn("zap: " + CHOSE_NO, res["skipped"])
        self.assertIn(CHOSE_NO, self.security_md())
        self.assertTrue(places[fx.GATE_APP])
        self.assertFalse(fx.gate_zap_planned(self.f.ctx(), self.f.job()))
        body = fx.pr_body(self.f.ctx(), self.f.job())
        self.assertIn("- skipped: zap: " + CHOSE_NO, body)
        self.assertIn("- ZAP: not run: " + CHOSE_NO, body)

    def test_yes_without_a_baseline_runs_it_and_its_findings_only_report(self):
        self.answer(True)
        res, scans, places = self.gate_app([HIGH])
        self.assertEqual(scans, [1])
        self.assertEqual(res["gate"], "PASS", "reported, not blocking: no baseline")
        self.assertTrue(any(s.startswith("zap: no baseline of the base branch from these scans") for s in res["skipped"]),
                        res["skipped"])
        md = self.security_md()
        self.assertIn("zap: run in this gate: the person chose yes for this job (fx zap T-1 off to change)", md)
        self.assertIn("so its findings are reported, not blocking (fx selftest makes one)", md)
        self.assertFalse(places[fx.GATE_APP], "the gate is counted with ZAP's memory")
        self.assertTrue(fx.gate_zap_planned(self.f.ctx(), self.f.job()))

    def test_yes_with_a_baseline_can_block(self):
        self.answer(True)
        self.zap_baseline()
        res, scans, places = self.gate_app([HIGH])
        self.assertTrue(scans)
        self.assertNotEqual(res["gate"], "PASS", "a new high finding blocks once there is a baseline")
        self.assertIn("the base branch has a ZAP baseline, so what ZAP finds that is new can block", self.security_md())

    def test_the_light_lane_still_leaves_it_out(self):
        self.answer(True)
        self.f.save_job(lane={"name": "light", "skip": ["zap"], "why": "x", "forced": {}})
        self.assertFalse(fx.gate_zap_planned(self.f.ctx(), self.f.job()))


class ZapCommandTest(ZapCase):
    def test_on_off_and_what_it_says(self):
        code, res = self.fx("zap", "T-1")
        self.assertEqual(code, 0, res)
        self.assertIn("not asked", res["says"])
        self.assertIn("does not run ZAP", res["says"])
        code, res = self.fx("zap", "T-1", "on")
        self.assertEqual(code, 0, res)
        z = self.f.job()["zap"]
        self.assertEqual((z["run"], z["by"]), (True, "person"))
        self.assertTrue(z["at"])
        self.assertIsNone(res["was"])
        self.assertIn("the next gate runs ZAP", res["says"])
        self.assertIn("reported, not blocking", res["says"], "no baseline: it says what that means")
        self.assertIn("a gate already running keeps what it started with", res["says"])
        code, res = self.fx("zap", "T-1", "off")
        self.assertEqual(res["was"], "on")
        self.assertFalse(self.f.job()["zap"]["run"])
        self.assertIn("the next gate does not run ZAP", res["says"])
        code, res = self.fx("show", "T-1")
        self.assertEqual(res["zap"]["run"], False)
        self.assertIn("the person's answer for this job: no", res["zap_in_gate"])

    def test_the_answer_of_an_explicit_mode_is_kept_but_changes_nothing(self):
        self.set_security(zap_gate="always")
        code, res = self.fx("zap", "T-1", "off")
        self.assertEqual(code, 0, res)
        self.assertIn('security.zap_gate is "always": every gate runs ZAP', res["says"])
        self.assertIn('counts only when it is "ask"', res["says"])
        res, scans, places = self.gate_app()
        self.assertEqual(scans, [1], "always is always")

    def test_the_board_shows_the_choice(self):
        self.fx("zap", "T-1", "on")
        view = fx.job_view(self.f.factory, "proj", self.f.job(), {}, {})
        self.assertIs(view["zap"], True)
        self.assertIsNone(fx.job_view(self.f.factory, "proj", dict(self.f.job(), zap=None), {}, {})["zap"])
        self.assertIn("L.zapYes", fx.BOARD_HTML)


class ExplicitModesTest(ZapCase):
    """auto, always and never as in 3.20.0, whatever the job says, and never asked."""

    def test_they_ignore_the_answer(self):
        job_no, job_yes = dict(self.f.job(), zap={"run": False}), dict(self.f.job(), zap={"run": True})
        self.set_security(zap_gate="always")
        self.assertIsNone(fx.zap_gate_skip(self.f.ctx(), job_no))
        self.set_security(zap_gate="never")
        self.assertIn('security.zap_gate is "never"', fx.zap_gate_skip(self.f.ctx(), job_yes))
        self.set_security(zap_gate="auto")
        self.assertIn(NO_BASELINE, fx.zap_gate_skip(self.f.ctx(), job_yes))
        self.zap_baseline()
        self.assertIsNone(fx.zap_gate_skip(self.f.ctx(), job_no))

    def test_they_are_never_asked(self):
        for mode in ("auto", "always", "never"):
            self.set_security(zap_gate=mode)
            self.assertIsNone(fx.zap_ask(self.f.ctx()), mode)
            self.assertIsNone(fx.zap_ask(self.f.ctx(), job=self.f.job()), mode)
        self.set_security(zap_gate="ask")
        self.assertIsNotNone(fx.zap_ask(self.f.ctx(), job=self.f.job()))
        self.assertIsNone(fx.zap_ask(self.f.ctx(), job=dict(self.f.job(), zap={"run": False})), "answered")

    def test_nothing_to_ask_without_zap(self):
        self.set_security(scanners={"headers": False, "zap": False})
        self.assertIsNone(fx.zap_ask(self.f.ctx()))


class NewJobAsksTest(ProjectCase):
    names = ("be",)
    top = {"app": {"up": "true"}}

    def test_without_an_answer_fx_new_says_to_ask(self):
        res = self.new()
        ask = res["ask_zap"]
        self.assertIs(ask["baseline"], False)
        self.assertIn("no ZAP baseline of the base branch", ask["why"])
        self.assertIn("not block", ask["why"])
        self.assertIn("tens of minutes", ask["why"])
        self.assertIn("GB of memory", ask["why"])
        self.assertTrue(ask["yes"].endswith("zap %s on" % res["job"]), ask)
        self.assertTrue(ask["no"].endswith("zap %s off" % res["job"]), ask)
        self.assertNotIn("repos", ask)
        self.assertEqual(res["next"], "intake", "next stays as it is")
        self.assertNotIn("zap", self.raw(res["job"]))
        self.ok("zap", res["job"], "on")
        self.assertTrue(self.raw(res["job"])["zap"]["run"])

    def test_the_answer_on_fx_new(self):
        for answer, run in (("yes", True), ("no", False)):
            write(self.issue, "# PROJ-%s: x\n" % answer)
            res = self.ok("new", "--local", "Job " + answer, "--issue-file", self.issue, "--zap", answer)
            self.assertNotIn("ask_zap", res)
            z = self.raw(res["job"])["zap"]
            self.assertEqual((z["run"], z["by"]), (run, "person"))

    def test_branches_asks_it_with_the_base_branch(self):
        ask = self.ok("branches")["ask_zap"]
        self.assertEqual((ask["yes"], ask["no"]), ("--zap yes", "--zap no"))
        job = self.new("--zap", "no")["job"]
        self.assertNotIn("ask_zap", self.ok("branches", "--job", job), "the job answered; and it is no intake step")

    def test_a_baseline_says_findings_can_block(self):
        ctx = self.ctx()
        write(os.path.join(self.factory, "baseline.json"), json.dumps({
            "security": {"zap": []}, "security_scan": {"zap": fx.scan_signature(ctx, "zap")}}))
        ask = self.ok("branches")["ask_zap"]
        self.assertIs(ask["baseline"], True)
        self.assertIn("can block", ask["why"])

    def test_an_explicit_mode_is_never_asked(self):
        for mode in ("auto", "always", "never"):
            cfg = self.config()
            cfg["security"] = {"zap_gate": mode}
            self.write_config(cfg)
            self.assertNotIn("ask_zap", self.ok("branches"), mode)
            write(self.issue, "# PROJ-%s: x\n" % mode)
            self.assertNotIn("ask_zap", self.ok("new", "--local", mode, "--issue-file", self.issue), mode)

    def test_without_an_app_nothing_is_asked(self):
        cfg = self.config()
        cfg.pop("app")
        self.write_config(cfg)
        self.assertNotIn("ask_zap", self.new())

    def test_the_jira_step_passes_it_on(self):
        cfg = self.config()
        cfg["jira"] = {"base_url": "https://jira.example.test"}  # no token here: the skill reads the issue first
        self.write_config(cfg)
        res = self.ok("new", "PROJ-9", "--zap", "yes")
        self.assertEqual(res["next"], "fetch", res)
        self.assertTrue(res["then"].endswith(" --zap yes"), res["then"])


class SeveralReposAskTest(ProjectCase):
    top = {"app": {"up": "true"}}

    def test_asked_with_the_base_branches_after_intake(self):
        res = self.new()
        job = res["job"]
        self.assertTrue(res["repos_after_intake"])
        self.assertEqual(res["ask_zap"]["repos"], {"be": False, "fe": False})
        code, res = self.intake(job, "INTAKE: ACCEPT\nRISK: high\nSURFACES: api\nREPOS: fe, be\n")
        self.assertEqual(res["next"], "branches", res)
        self.assertEqual(res["ask_zap"]["yes"], fx.FX_CMD + " zap %s on" % job)
        br = self.ok("branches", "--job", job)
        self.assertIn("ask_zap", br)
        self.ok("zap", job, "off")
        self.assertNotIn("ask_zap", self.ok("branches", "--job", job))
        self.ok("repos", job, "--base", "be=main", "--base", "fe=main")
        self.assertFalse(self.raw(job)["zap"]["run"])

    def test_one_repository_set_otherwise_is_left_out(self):
        cfg = self.config()
        cfg["repos"][1]["security"] = {"zap_gate": "never"}
        self.write_config(cfg)
        self.assertEqual(self.new()["ask_zap"]["repos"], {"be": False})

    def test_a_rework_keeps_the_answer(self):
        job = self.new("--repos", "be,fe", "--zap", "no")["job"]
        self.ok("stage", job, "handed-off", "--force")
        self.ok("rework", job, "go on")
        raw = self.raw(job)
        self.assertEqual(raw["stage"], "build")
        self.assertIs(raw["zap"]["run"], False)
        self.assertNotIn("ask_zap", self.ok("branches", "--job", job))


if __name__ == "__main__":
    unittest.main()
