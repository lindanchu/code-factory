"""Tests for issue #36 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

The selftest's result (baseline.json) survives the machine: with a jobs store it goes to selftest/ on S3 after every
selftest, scanned like a job, and comes back with fx selftest pull, or by itself in fx new. What comes back counts only
for the base commit it was made on; timings, logs, local paths and tools stay behind. And fx new asks for the permission
table's base run only of the repositories the job changes and the apps they need.
"""

import argparse
import json
import os
import unittest
from unittest import mock

from test_baselines import PREFIX, sha
from test_jobs_store import JobsStoreCase
from test_security import FxTestCase, fx, load_json, sh, slurp, write

TECH = {"routes": "true", "snapshot": "true", "restore": "true", "fingerprint": "true",
        "who": {"guest": {"login": None, "deny": {"status": [302]}}}}
SCHEMA = "CREATE TABLE projects (id int);\n"


def base_run(**kw):
    return dict({"at": "2026-11-01T00:00:00Z", "routes": {"GET /me": {}}, "mismatches": [], "unrowed": [], "stale": [],
                 "cells": 3, "seconds": 12}, **kw)


# --------------------------------------------------------------------------
# 1. fx new asks for the base run of what the job touches

class PermScopeTest(FxTestCase):
    def setUp(self):
        super().setUp()
        cfg = load_json(os.path.join(self.f.factory, "factory.json"))
        url = lambda n: "https://git.example.com/team/%s.git" % n  # never reached: nothing here clones
        cfg["repos"] = [{"name": "api", "url": url("api"), "app": {"up": "true"}},
                        {"name": "web", "url": url("web"), "app": {"up": "true", "needs": ["api"]}},
                        {"name": "docs", "url": url("docs"), "app": {"up": "true"}},
                        {"name": "lib", "url": url("lib")}]
        write(os.path.join(self.f.factory, "factory.json"), json.dumps(cfg))
        write(os.path.join(self.f.factory, "logic", "README.md"), "# Logic\n")
        write(os.path.join(self.f.factory, "logic", fx.PERMS_MARK), "{}")
        for n in ("api", "web", "docs"):
            write(os.path.join(self.f.factory, "stack", "permissions-%s.json" % n), json.dumps(TECH))
        # only docs was ever run through the table on this machine
        write(os.path.join(self.f.factory, "baseline.json"), json.dumps({"repos": {"docs": {"permissions": base_run()}}}))
        self.ctx = self.f.ctx()

    def test_the_scope_is_the_changed_repositories_and_the_apps_they_need(self):
        self.assertEqual(fx.perm_repos_of(self.ctx, ["web"]), ["api", "web"])
        self.assertEqual(fx.perm_repos_of(self.ctx, ["docs"]), ["docs"])
        self.assertEqual(fx.perm_repos_of(self.ctx, ["lib"]), ["lib"])
        self.assertIsNone(fx.perm_repos_of(self.ctx, None))

    def test_another_repository_s_missing_run_stops_no_job(self):
        self.assertTrue(fx.perm_state(self.ctx, ["docs"])["ok"])
        self.assertTrue(fx.perm_state(self.ctx, ["lib"])["ok"])  # no app: nothing to run the table on
        st = fx.perm_state(self.ctx, fx.perm_repos_of(self.ctx, ["web"]))
        self.assertFalse(st["ok"])
        self.assertEqual(sorted(st["repos"]), ["api", "web"])
        self.assertTrue(any(w.startswith("api: the base branch was never run") for w in st["words"]), st["words"])
        self.assertFalse(fx.perm_state(self.ctx)["ok"])  # every repository, as before, when none is named

    def test_the_gate_of_fx_new(self):
        a = argparse.Namespace()
        self.assertFalse(fx.perms_gate_new(self.ctx, a, ["docs"]))
        with self.assertRaises(fx.FxError) as e:
            fx.perms_gate_new(self.ctx, a, ["api", "web"], "a note of the restore")
        self.assertEqual(e.exception.extra["next"], "permissions")
        self.assertIn("a note of the restore", str(e.exception))
        self.assertNotIn("docs", str(e.exception))
        with self.assertRaises(fx.FxError):
            fx.perms_gate_new(self.ctx, a)  # repositories not known yet (intake names them): every one

    def test_fx_new_gates_on_the_repositories_it_was_given(self):
        seen = {}

        def gate(ctx, a, names=None, note=None):
            seen.update(names=names, note=note)
            raise fx.FxError("stop here")
        with mock.patch.object(fx, "limits_gate_new", return_value=None), \
                mock.patch.object(fx, "selftest_restore_missing", return_value="restored"), \
                mock.patch.object(fx, "perms_gate_new", gate):
            code, res = self.fx("new", "KEY-1", "--repos", "web")
        self.assertEqual(seen, {"names": ["api", "web"], "note": "restored"}, res)


# --------------------------------------------------------------------------
# 2. the result on S3

class SelftestStoreCase(JobsStoreCase):
    def setUp(self):
        super().setUp()
        self.commit = sh(["git", "rev-parse", "main"], self.f.origin).strip()
        self.write_baseline()

    def write_baseline(self, **part):
        schema = fx.schema_path(self.f.ctx())
        write(schema, SCHEMA)
        b = dict({"at": "2026-11-01T00:00:00Z", "ok": True, "base": "origin/main", "commit": self.commit,
                  "steps": {"checks": {"ok": True, "seconds": 40, "log": "/home/someone/factory/jobs/_selftest/checks.log",
                                       "stages": [{"name": "unit", "seconds": 30}]}},
                  "permissions": base_run(), "security": {"headers": [{"rule": "x-frame", "message": "missing"}]},
                  "security_scan": {"headers": "1/headers"}, "schema": schema, "leftover_files": ["a.tmp"],
                  "tools": {"gitleaks": {"ok": True, "detail": "/usr/local/bin/gitleaks"}}, "factory_commit": "f" * 40},
                 **part)
        write(self.baseline_path(), json.dumps(b))
        return b

    def baseline_path(self):
        return os.path.join(self.f.factory, "baseline.json")

    def snapshots(self):
        return sorted(k for k in self.s3.objects if k.startswith("%s/jobs/selftest/" % PREFIX))

    def snapshot(self, index=-1):
        return json.loads(self.s3.objects[self.snapshots()[index]])

    def lose_the_machine(self):
        os.remove(self.baseline_path())
        os.remove(fx.schema_path(self.f.ctx()))


class SelftestPushTest(SelftestStoreCase):
    def test_what_is_true_of_the_base_commit_goes_and_this_machine_s_parts_stay(self):
        code, res = self.fx("selftest", "push")
        self.assertEqual(code, 0, res)
        self.assertEqual(res["state"], "pushed")
        snap = self.snapshot()
        self.assertEqual((snap["version"], snap["kind"]), (1, "selftest"))
        part = snap["doc"]["repos"]["proj"]
        self.assertEqual(part["permissions"], base_run())
        self.assertEqual(part["commit"], self.commit)
        self.assertEqual(part["schema"], "schema-proj.txt")
        for mine in ("steps", "tools", "leftover_files"):
            self.assertNotIn(mine, part)
        self.assertNotIn("/home/someone", json.dumps(snap))
        self.assertNotIn(self.f.factory, json.dumps(snap))
        self.assertEqual(snap["files"], [{"path": "schema-proj.txt", "sha256": sha(SCHEMA.encode()),
                                          "size": len(SCHEMA)}])
        self.assertIn("%s/jobs/sha256/%s/%s" % (PREFIX, sha(SCHEMA.encode())[:2], sha(SCHEMA.encode())), self.s3.objects)
        self.assertTrue(self.f.calls("gitleaks"))

    def test_a_second_push_of_the_same_result_writes_nothing(self):
        self.fx("selftest", "push")
        self.s3.log.clear()
        code, res = self.fx("selftest", "push")
        self.assertEqual((code, res["state"]), (0, "unchanged"))
        self.assertFalse(self.s3.calls("PUT"))
        self.write_baseline(at="2026-11-02T00:00:00Z")
        code, res = self.fx("selftest", "push")
        self.assertEqual(res["state"], "pushed")
        self.assertEqual(len(self.snapshots()), 2)

    def test_a_secret_in_the_result_pushes_nothing(self):
        self.write_baseline(permissions=base_run(mismatches=[{"route": "GET /me", "who": "guest", "data": "own",
                                                              "why": "answered with leaked-token-0001"}]))
        os.environ["STUB_GITLEAKS_FIND"] = "leaked-token-0001"
        code, res = self.fx("selftest", "push")
        self.assertEqual(code, 3)
        self.assertIn("secret", res["error"])
        self.assertNotIn("leaked-token-0001", json.dumps(res))
        self.assertEqual(self.s3.objects, {})

    def test_a_schema_with_a_secret_stays_here(self):
        write(fx.schema_path(self.f.ctx()), "CREATE USER x IDENTIFIED BY 'leaked-token-0002';\n")
        os.environ["STUB_GITLEAKS_FIND"] = "leaked-token-0002"
        code, res = self.fx("selftest", "push")
        self.assertEqual(code, 0, res)
        self.assertEqual(res["held_back"], [{"path": "schema-proj.txt", "reason": "secret: stub-rule"}])
        self.assertEqual(self.snapshot()["files"], [])
        for data in self.s3.objects.values():
            self.assertNotIn(b"leaked-token-0002", data)

    def test_without_a_jobs_store(self):
        cfg = load_json(os.path.join(self.f.factory, "factory.json"))
        del cfg["jobs_store"]
        write(os.path.join(self.f.factory, "factory.json"), json.dumps(cfg))
        code, res = self.fx("selftest", "pull")
        self.assertEqual(code, 3)
        self.assertIn("jobs_store", res["error"])

    def test_after_a_selftest_with_auto_on(self):
        res = {"ok": True}
        fx.selftest_after_run(self.f.ctx(), res)
        self.assertEqual(res["selftest_store"]["state"], "pushed")
        self.assertEqual(len(self.snapshots()), 1)

    def test_after_a_selftest_with_auto_off(self):
        self.configure(jobs_store={"auto": False})
        res = {"ok": True}
        fx.selftest_after_run(self.f.ctx(), res)
        self.assertEqual(res, {"ok": True})
        self.assertEqual(self.snapshots(), [])

    def test_a_failing_push_never_fails_the_selftest(self):
        os.remove(self.key_path("write"))
        res = {"ok": True}
        fx.selftest_after_run(self.f.ctx(), res)
        self.assertTrue(res["ok"])
        self.assertTrue(res["warnings"][0].startswith("selftest store: "), res)
        self.assertIn("fx selftest push tries again", res["warnings"][0])


class SelftestPullTest(SelftestStoreCase):
    def setUp(self):
        super().setUp()
        code, res = self.fx("selftest", "push")
        self.assertEqual(code, 0, res)

    def test_a_machine_that_lost_it_gets_it_back(self):
        self.lose_the_machine()
        code, res = self.fx("selftest", "pull")
        self.assertEqual(code, 0, res)
        self.assertEqual(res["restored"], ["proj"])
        b = load_json(self.baseline_path())  # an old factory.json: the flat form it always had
        self.assertEqual(b["permissions"], base_run())
        self.assertEqual(b["commit"], self.commit)
        self.assertEqual(b["steps"], {})  # measured again by the next selftest
        self.assertNotIn("tools", b)
        self.assertEqual(b["restored"]["snapshot"], res["snapshot"])
        self.assertEqual(b["schema"], fx.schema_path(self.f.ctx()))
        self.assertEqual(slurp(fx.schema_path(self.f.ctx())), SCHEMA)
        self.assertEqual(fx.baseline_of(self.f.ctx())["permissions"], base_run())

    def test_it_counts_only_for_the_commit_it_was_made_on(self):
        self.lose_the_machine()
        seed = os.path.join(self.tmp, "seed")
        write(os.path.join(seed, "new.txt"), "x\n")
        sh(["git", "add", "-A"], seed)
        sh(["git", "commit", "-q", "-m", "moved on"], seed)
        sh(["git", "push", "-q", self.f.origin, "HEAD:main"], seed)
        code, res = self.fx("selftest", "pull")
        self.assertEqual(code, 0, res)
        self.assertEqual(res["restored"], [])
        self.assertIn("main is at", res["repos"][0]["why"])
        self.assertIn("fx selftest", res["next"])
        self.assertFalse(os.path.exists(self.baseline_path()))

    def test_a_result_without_its_commit_is_not_trusted(self):
        self.assertIn("kept no commit", fx.selftest_trust(self.f.ctx(), "proj", {"base": "origin/main"}))
        self.assertIn("base branch is", fx.selftest_trust(self.f.ctx(), "proj", {"base": "origin/dev",
                                                                                 "commit": self.commit}))

    def test_this_machine_s_own_result_is_kept_unless_forced(self):
        mine = self.write_baseline(permissions=base_run(cells=99))
        code, res = self.fx("selftest", "pull")
        self.assertEqual((code, res["restored"]), (0, []))
        self.assertIn("--force", res["repos"][0]["why"])
        self.assertEqual(load_json(self.baseline_path())["permissions"]["cells"], 99)
        code, res = self.fx("selftest", "pull", "--force")
        self.assertEqual(res["restored"], ["proj"])
        self.assertEqual(load_json(self.baseline_path())["permissions"]["cells"], 3)
        self.assertEqual(load_json(res["replaced"])["permissions"], mine["permissions"])

    def test_fx_new_restores_it_by_itself(self):
        self.lose_the_machine()
        note = fx.selftest_restore_missing(self.f.ctx())
        self.assertIn("restored proj from the jobs store", note)
        self.assertEqual(fx.baseline_of(self.f.ctx())["permissions"], base_run())
        self.assertIsNone(fx.selftest_restore_missing(self.f.ctx()))  # it is here now: S3 is not asked again

    def test_fx_new_says_why_nothing_came_back(self):
        self.lose_the_machine()
        self.s3.objects.clear()
        note = fx.selftest_restore_missing(self.f.ctx())
        self.assertIn("none came back from the jobs store", note)
        self.assertIn("no snapshot on S3", note)

    def test_a_snapshot_fx_could_not_have_written_is_refused(self):
        self.lose_the_machine()
        key = self.snapshots()[-1]
        snap = json.loads(self.s3.objects[key])
        snap["files"] = [{"path": "../../evil.sh", "sha256": sha(b"x"), "size": 1}]
        self.s3.objects[key] = json.dumps(snap).encode()
        code, res = self.fx("selftest", "pull")
        self.assertEqual(code, 3)
        self.assertIn("unsafe path", res["error"])
        self.assertFalse(os.path.exists(self.baseline_path()))
        snap["files"] = [{"path": "run.sh", "sha256": sha(b"x"), "size": 1}]
        self.s3.objects[key] = json.dumps(snap).encode()
        code, res = self.fx("selftest", "pull")
        self.assertEqual(code, 3)
        self.assertIn("fx could not have written", res["error"])

    def test_a_tampered_schema_is_rejected(self):
        self.lose_the_machine()
        h = sha(SCHEMA.encode())
        self.s3.objects["%s/jobs/sha256/%s/%s" % (PREFIX, h[:2], h)] = b"DROP TABLE projects;\n" + b" " * 11
        code, res = self.fx("selftest", "pull")
        self.assertEqual(code, 3)
        self.assertFalse(os.path.exists(fx.schema_path(self.f.ctx())))
        self.assertFalse(os.path.exists(self.baseline_path()))


if __name__ == "__main__":
    unittest.main()
