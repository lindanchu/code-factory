"""Tests for #58 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests -p 'test_issue_58.py'

1. The jobs store's scan took fx's own hashes in job.json for keys: gitleaks' generic-api-key rule matched
   secret_reset_to (a commit), gate_rounds' inputs and commit of a repository called api-... ("api-c2p:<sha256>") and
   logic_base's file names (user-password.md) next to git hashes, so nothing of the job went to S3. A token a person
   pasted into job.json is still found.
2. The reviewers of a round share the job's app: one of them stopping it took it from the others, and fx app up then
   started it on a fresh database. fx app down|restart is refused while a reviewer of the round has no review yet.
3. fx logic ctx --split of two files of one module wrote one prompt file, the second over the first.
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from test_security import FxTestCase, fx, slurp, write
from test_jobs_store import PushCase
from test_review_fixes import FEATURE, LogicCase

REAL_GITLEAKS = shutil.which("gitleaks")  # before a test puts the stub first on PATH
AGENTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "plugins", "auto-factory", "agents")

SHA1 = "575292126100cc4a8b4a4306fc8bdeeeeac829a3"
SHA2 = "c3b3812d710c8f050798512c7b88962254aa5499"
SHA256 = "f5811c8c3716b7ff3069d610ce0f259cda48720044eb9bd54e3a973ad1835b16"
SHA256B = "ee975365f1d2407b0316cce89da289528fcfee1affadbfc419e9db75a05be85e"
UUID = "64d1eb49-d3ce-486f-a5ea-a29e07acabcc"
HEX_TOKEN = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"


def realistic_job(**extra):
    """job.json as fx writes it for a job of two repositories, one of them called api-c2p, after a secret bounce."""
    job = {
        "id": "C2P3-1", "issue_key": "C2P3-1", "summary": "Rename an administrative level", "stage": "pr", "round": 2,
        "port": 5120, "slot": 2, "reviewers": ["code", "security", "ux", "ui"],
        "repos": {
            "api-c2p": {"role": "change", "branch": "factory/C2P3-1", "base_ref": "origin/main",
                        "worktree": "/w/C2P3-1-api-c2p", "pushed_head": SHA1, "checks_passed_at": SHA1,
                        "secret_reset_to": SHA2, "secret_bounces": 1, "baselines_start": SHA2,
                        "learn": {"edits_seen": SHA1, "comments": []},
                        "logic_base": {"user/user-password.md": SHA1, "auth/token-refresh.md": SHA2,
                                       "account/open.md": None}},
            "admin-c2p": {"role": "change", "pushed_head": SHA2, "checks_passed_at": SHA2}},
        "gate_rounds": [{"round": 1, "commit": "api-c2p:%s,admin-c2p:%s" % (SHA1, SHA2), "work": "7ed02e49629e90bc",
                         "clean": True, "gate": "PASS", "at": "2026-11-22T20:29:14+07:00",
                         "inputs": "admin-c2p:%s,api-c2p:%s" % (SHA256, SHA256B), "accepted": "4f53cda18c2baa0c",
                         "zap": {"settings": "1a705ec7818c0fca"}}],
        "checks_runs": [{"commit": SHA1, "fingerprint": SHA256, "env_marks": {"API_TOKEN_TTL": "4c4bb488", "PATH": "5b7a18eb"},
                         "parts": {"settings": "692e920d7ba00fb8", "secret_files": "785a546cbd840058"}}],
        "held_by": {"session": UUID, "token_session": "x"},
        "runs": [{"agent_id": "a77501c39c82324cf", "role": "auth-reviewer"}],
        "builder_agent_id": "af7664edb27c2c8f3",
        "merge_base": SHA2, "head": SHA1,
        "history": [{"at": "2026-11-22T20:29:14+07:00", "note": "sandbox up at dcbbdcbf06"}],
    }
    job.update(extra)
    return json.dumps(job, indent=2).encode()


def gitleaks_rules(files):
    """{file: [rule]} of what the real gitleaks finds in these files, as fx runs it (its built-in rules, redacted)."""
    tmp = tempfile.mkdtemp(prefix="fx-58-")
    try:
        for name, data in files.items():
            write(os.path.join(tmp, "scan", name, "job.json"), data.decode())
        rpt = os.path.join(tmp, "report.json")
        subprocess.run([REAL_GITLEAKS, "dir", "scan", "--report-format", "json", "--report-path", rpt, "--no-banner",
                        "--exit-code", "0", "--redact"], cwd=tmp, capture_output=True, check=True, timeout=120)
        found = {}
        for f in json.loads(slurp(rpt) or "[]"):
            found.setdefault(f["File"].split(os.sep)[1], []).append(f["RuleID"])
        return found
    finally:
        shutil.rmtree(tmp, True)


# --------------------------------------------------------------------------
# 1. fx's own fields of job.json are not secrets; what a person pasted in is

# A made-up Stripe-shaped key, put together at run time so the source holds no key a push scanner would stop.
FAKE_STRIPE = "sk_" + "live_" + "51HqA2bC3dE4fG5hI6jK7lM8nO9pQ0rS"


class ScanCopyTest(unittest.TestCase):
    def test_every_hash_of_fx_reads_as_the_mark(self):
        copy = fx.jobs_scan_copy(realistic_job()).decode()
        for h in (SHA1, SHA2, SHA256, SHA256B, UUID, "7ed02e49629e90bc", "4c4bb488", "a77501c39c82324cf"):
            self.assertNotIn(h, copy)
        job = json.loads(copy)
        self.assertEqual(job["repos"]["api-c2p"]["secret_reset_to"], fx.JOBS_SCAN_HASH_MARK)
        self.assertEqual(job["gate_rounds"][0]["inputs"], fx.JOBS_SCAN_HASH_MARK)
        self.assertNotIn("logic_base", job["repos"]["api-c2p"])
        # what is not a hash stays as it is
        self.assertEqual(job["summary"], "Rename an administrative level")
        self.assertEqual(job["history"][0]["note"], "sandbox up at dcbbdcbf06")
        self.assertEqual(job["held_by"]["token_session"], "x")
        self.assertEqual(job["repos"]["api-c2p"]["secret_bounces"], 1)

    def test_a_token_a_person_pasted_in_stays(self):
        for extra in ({"notes": HEX_TOKEN}, {"notes": "api token: %s" % HEX_TOKEN}, {"api_key": HEX_TOKEN},
                      {"summary": "deploy key %s" % SHA1}):
            copy = fx.jobs_scan_copy(realistic_job(**extra)).decode()
            self.assertIn(HEX_TOKEN if HEX_TOKEN in json.dumps(extra) else SHA1, copy, extra)

    def test_a_field_of_fx_holding_more_than_a_hash_stays(self):
        bad = FAKE_STRIPE
        for extra in ({"head": bad}, {"merge_base": "%s and %s" % (SHA1, bad)}, {"commit": "api-c2p:%s" % bad}):
            self.assertIn(bad, fx.jobs_scan_copy(realistic_job(**extra)).decode(), extra)
        job = json.loads(fx.jobs_scan_copy(realistic_job(repos={"api-c2p": {"logic_base": {"a/b.md": bad}}})))
        self.assertEqual(job["repos"]["api-c2p"]["logic_base"], {"a/b.md": bad})

    def test_the_hash_forms(self):
        for v in (SHA1, SHA2[:12], UUID, "api-c2p:%s" % SHA256, "a:%s,b:None" % SHA1, "None"):
            self.assertTrue(fx.JOBS_SCAN_HASH_RE.fullmatch(v), v)
        for v in ("", "abc", SHA1.upper(), SHA1 + ",", "token=" + SHA1, SHA1 + "g", "a" * 65, "API:" + SHA1):
            self.assertFalse(fx.JOBS_SCAN_HASH_RE.fullmatch(v), v)


@unittest.skipUnless(REAL_GITLEAKS, "gitleaks is not on this machine")
class RealGitleaksTest(unittest.TestCase):
    def test_what_flagged_a_job_before_does_not_now(self):
        raw = realistic_job()
        before = gitleaks_rules({"raw": raw})
        self.assertIn("generic-api-key", before.get("raw", []), "gitleaks no longer flags fx's own fields: %s" % before)
        self.assertEqual(gitleaks_rules({"copy": fx.jobs_scan_copy(raw)}), {})

    def test_a_pasted_token_is_still_found(self):
        found = gitleaks_rules({
            "hex": fx.jobs_scan_copy(realistic_job(notes="token=%s" % HEX_TOKEN)),
            "stripe": fx.jobs_scan_copy(realistic_job(notes=FAKE_STRIPE)),
            "field": fx.jobs_scan_copy(realistic_job(api_token=HEX_TOKEN))})
        self.assertEqual(sorted(found), ["field", "hex", "stripe"], found)


class PushWithFxHashesTest(PushCase):
    def test_a_job_after_a_secret_bounce_goes_up_as_it_is(self):
        self.f.save_job(secret_reset_to=SHA1, gate_rounds=[{"round": 1, "inputs": "api-c2p:%s" % SHA256}])
        os.environ["STUB_GITLEAKS_FIND"] = SHA1  # the stub flags the file that holds this text
        code, res = self.push("T-1")
        self.assertEqual(code, 0, res)
        with open(os.path.join(self.f.jd, "job.json"), "rb") as f:
            data = f.read()
        self.assertIn(SHA1.encode(), data)
        self.assertIn(data, self.s3.objects.values())

    def test_the_same_hex_in_notes_stops_the_job(self):
        self.f.save_job(secret_reset_to=SHA1, notes="token: %s" % SHA1)
        os.environ["STUB_GITLEAKS_FIND"] = SHA1
        code, res = self.push("T-1")
        self.assertEqual(code, 3, res)
        self.assertIn("job.json", res["error"])
        self.assertEqual(self.s3.objects, {})


class ReviewFolderScanCopyTest(PushCase):
    settings = {"include_reviews": True}

    def test_a_review_s_job_json_goes_up_with_its_hashes(self):
        name = "%s/T-5-mr7" % fx.REVIEW_DIR
        self.write_job(name, {"job.json": json.dumps({"id": "T-5-mr7", "stage": "review",
                                                      "repos": {"api": {"pushed_head": SHA1}}}),
                              "issue.md": "x\n"})
        os.environ["STUB_GITLEAKS_FIND"] = SHA1
        code, res = self.push(name)
        self.assertEqual(code, 0, res)
        snap = json.loads(self.s3.objects[sorted(k for k in self.s3.objects if "/snapshots/" in k)[-1]])
        self.assertIn("job.json", [f["path"] for f in snap["files"]])


# --------------------------------------------------------------------------
# 2. the reviewers of a round keep the job's app

class SharedAppTest(FxTestCase):
    def setUp(self):
        super().setUp()
        self.f.save_job(stage="review", round=2, reviewers=["ux", "ui"], reviews={"ux": "pending", "ui": "pending"})
        self.stops, self.starts = [], []
        for name, calls in (("app_stop", self.stops), ("app_start", self.starts)):
            p = mock.patch.object(fx, name, lambda ctx, job, _c=calls: _c.append(job["id"]) or {"url": "http://x"})
            p.start()
            self.addCleanup(p.stop)

    def review(self, role, text="VERDICT: PASS\n"):
        write(os.path.join(self.f.jd, "round-2", "review-%s.md" % role), text)

    def test_a_reviewer_cannot_stop_it_while_another_still_reviews(self):
        self.review("ux")
        code, res = self.fx("app", "down", "T-1")
        self.assertEqual(code, 3, res)
        self.assertEqual(res["used_by"], ["ui"])
        self.assertIn("stays up", res["error"])
        self.assertIn("--force", res["error"])
        self.assertEqual(self.stops, [])

    def test_nor_restart_it(self):
        code, res = self.fx("app", "restart", "T-1")
        self.assertEqual(code, 3, res)
        self.assertEqual(res["used_by"], ["ux", "ui"])
        self.assertEqual((self.stops, self.starts), ([], []))

    def test_up_and_status_are_never_refused(self):
        code, res = self.fx("app", "up", "T-1")
        self.assertEqual(code, 0, res)
        self.assertEqual(self.starts, ["T-1"])

    def test_once_every_review_is_in_it_stops(self):
        self.review("ux")
        self.review("ui")
        self.assertEqual(self.fx("app", "down", "T-1")[0], 0)
        self.assertEqual(self.stops, ["T-1"])

    def test_the_verifier_holds_it_too(self):
        self.f.save_job(stage="review", round=2, reviewers=["security"], reviews={"security": "verifying"})
        self.review("security", "VERDICT: CHANGES\n\n1. [blocking] x\n")
        code, res = self.fx("app", "down", "T-1")
        self.assertEqual((code, res.get("used_by")), (3, ["verifier"]))
        write(os.path.join(self.f.jd, "round-2", "verify-security.md"), "VERDICT: PASS\n")
        self.assertEqual(self.fx("app", "down", "T-1")[0], 0)

    def test_force_stops_it(self):
        self.assertEqual(self.fx("app", "down", "T-1", "--force")[0], 0)
        self.assertEqual(self.stops, ["T-1"])

    def test_outside_a_review_round_it_stops_as_always(self):
        self.f.save_job(stage="build", round=2, reviewers=["ux", "ui"])
        self.assertEqual(self.fx("app", "down", "T-1")[0], 0)
        self.assertEqual(self.stops, ["T-1"])


class SharedAppPromptTest(unittest.TestCase):
    def test_reviewers_are_told_to_leave_it_and_the_builder_to_restart(self):
        job = {"id": "T-1"}
        self.assertIn("app restart T-1", fx.app_keep_words("builder", job))
        for role in ("ux", "ui", "code", "security", "verifier", "approver"):
            words = fx.app_keep_words(role, job)
            self.assertIn("never stop or restart it", words)
            self.assertNotIn("app restart T-1", words)

    def test_no_reviewer_prompt_names_fx_app_down_as_its_way_to_stop(self):
        for name in ("factory-reviewer-code.md", "factory-reviewer-ui.md", "factory-reviewer-ux.md",
                     "factory-reviewer-security.md", "factory-security-verifier.md"):
            text = " ".join(slurp(os.path.join(AGENTS, name)).split())
            self.assertNotIn("the way your prompt names (`fx app down`", text, name)
            self.assertIn("Never stop or restart the job's app", text, name)


# --------------------------------------------------------------------------
# 3. a split prompt per file

class SplitPromptPerFileTest(LogicCase):
    def setUp(self):
        super().setUp()
        write(os.path.join(self.factory, "logic", "billing", "refunds.md"), FEATURE % ("Refunds", 2, "x"))

    def test_two_files_of_one_module_keep_two_prompts(self):
        one = self.ok("logic", "ctx", "--split", "logic/billing/invoices.md")
        two = self.ok("logic", "ctx", "--split", "logic/billing/refunds.md")
        readme = self.ok("logic", "ctx", "--split", "logic/billing/README.md")
        files = [r["prompt_file"] for r in (one, two, readme)]
        self.assertEqual([os.path.basename(p) for p in files],
                         ["logic-writer-billing.split-invoices.md", "logic-writer-billing.split-refunds.md",
                          "logic-writer-billing.split-README.md"])
        self.assertIn("Split billing/invoices.md into sub-features.", slurp(files[0]))
        self.assertIn("Split billing/refunds.md into sub-features.", slurp(files[1]))
        self.assertIn("Shorten billing/README.md.", slurp(files[2]))

    def test_the_whole_module_keeps_its_name(self):
        res = self.ok("logic", "ctx", "--module", "billing")
        self.assertEqual(os.path.basename(res["prompt_file"]), "logic-writer-billing.md")


if __name__ == "__main__":
    unittest.main()
