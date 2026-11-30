"""Tests for issues #55 and #56 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests -p 'test_issue_55_56.py'

#56: `fx run --job <job> --repo <name>` runs in that repository's clone of a job of several repositories, as
`fx checks --repo` does. It used to be taken for --report (argparse's abbreviations): the command ran in the first
repository and fx then crashed writing a report to a bare file name (FileNotFoundError: '').
#55: a package builder that cannot run one test is told so at once, with the way that does run one (`fx checks --wp
--only <stage>`, which runs the package repository's script), and that it ends READY with "tests not run", not
BLOCKED. A script whose interpreter is missing (vendor/bin/phpunit and no php) is answered like a missing program.
"""

import contextlib
import io
import json
import os
import shlex
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from test_project_gate import GateCase
from test_security import FxTestCase, fx, prompt_text, sh, slurp, write  # noqa: F401
from test_issue_37_39_40 import MISSING, RUN_STAGE, STAGED

SKILL = os.path.dirname(fx.__file__)
AGENTS = os.path.join(os.path.dirname(os.path.dirname(SKILL)), "agents")


class TwoRepoRunCase(GateCase):
    def setUp(self):
        super().setUp()
        self.job = self.job_for("be,fe")
        self.out = tempfile.mkdtemp(prefix="fx-run-56-")
        self.addCleanup(shutil.rmtree, self.out, True)

    def raw_run(self, *argv):
        buf, code = io.StringIO(), 0
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            try:
                os.chdir(self.factory)
                fx.main(["run"] + list(argv))
            except SystemExit as e:
                code = e.code or 0
        os.chdir(self.cwd)
        return code, buf.getvalue()

    def where(self, *repo):
        mark = os.path.join(self.out, "where-%s" % (repo[0] if repo else "default"))
        code, text = self.raw_run("--job", self.job, *(("--repo",) + repo if repo else ()), "--", "sh", "-c",
                                  'printf "%%s %%s" "$PWD" "$FACTORY_PORT" > %s' % shlex.quote(mark))
        self.assertEqual(code, 0, text)
        cwd, port = slurp(mark).split()
        return os.path.realpath(cwd), port


class RunRepoTest(TwoRepoRunCase):
    def test_the_second_repository_s_clone(self):
        cwd, port = self.where("fe")
        self.assertEqual(cwd, os.path.realpath(self.work(self.job, "fe")))
        be_cwd, be_port = self.where("be")
        self.assertEqual(be_cwd, os.path.realpath(self.work(self.job, "be")))
        self.assertNotEqual(port, be_port)  # its own repository's port, as fx checks --repo gives it
        self.assertEqual(self.where(), (be_cwd, be_port))  # without --repo: the first it changes, as before

    def test_a_repository_the_job_does_not_change(self):
        code, res = self.fx("run", "--job", self.job, "--repo", "nope", "--", "true")
        self.assertEqual(code, 3, res)
        self.assertIn("not a repository this job changes (be, fe)", res["error"])
        code, res = self.fx("run", "--repo", "fe", "--", "true")  # no job: there is no clone to name
        self.assertEqual(code, 3, res)

    def test_a_report_with_a_bare_file_name(self):
        code, text = self.raw_run("--job", self.job, "--repo", "fe", "--report", "r.json", "--", "true")
        self.assertEqual(code, 0, text)
        self.assertEqual(json.loads(slurp(os.path.join(self.factory, "r.json")))["exit"], 0)

    def test_the_checks_script_of_that_repository_is_refused(self):
        script = os.path.join(self.factory, "checks", "fe.sh")
        code, res = self.fx("run", "--job", self.job, "--repo", "fe", "--", "bash", script)
        self.assertEqual(code, 1, res)
        self.assertEqual(res["then"], "%s checks %s --repo fe" % (fx.FX_CMD, self.job))

    def test_a_missing_program_names_that_repository_s_way(self):
        write(os.path.join(self.factory, "checks", "fe.sh"), RUN_STAGE)
        self.commit_factory()
        with mock.patch.object(fx, "step_place", side_effect=AssertionError("it waited for room")):
            code, res = self.fx("run", "--job", self.job, "--repo", "fe", "--", MISSING, "x.test.ts")
        self.assertEqual((code, res["next"], res["checks_script"]), (127, "checks-only", "checks/fe.sh"), res)
        self.assertTrue(res["then"].endswith("checks %s --repo fe --only run -- %s x.test.ts" % (self.job, MISSING)),
                        res["then"])
        code, res = self.fx("checks", self.job, "--repo", "fe", "--only", "run", "--", MISSING, "x.test.ts")
        self.assertEqual((code, res["stages_ran"]), (0, ["run"]), res)  # the way it names works
        self.assertIn("ran:x.test.ts", slurp(res["log"]))

    def test_without_repo_the_way_still_names_the_repository(self):
        write(os.path.join(self.factory, "checks", "be.sh"), STAGED)
        self.commit_factory()
        code, res = self.fx("run", "--job", self.job, "--", MISSING)
        self.assertEqual((code, res["checks_script"]), (127, "checks/be.sh"), res)
        self.assertIn("checks %s --repo be --only <stage>" % self.job, res["then"])  # fx checks needs it here

    def test_the_builder_is_told(self):
        res = self.ok("ctx", self.job, "--agent", "builder")
        self.assertIn("add `--repo <name>` for another repository's (be, fe)", prompt_text(res))


class PackageTestsTest(TwoRepoRunCase):
    def setUp(self):
        super().setUp()
        plan = {"packages": [{"id": "wp0", "title": "api", "repo": "be", "owns": ["api/**"]},
                             {"id": "wp1", "title": "form", "repo": "fe", "owns": ["web/**"]}]}
        write(os.path.join(self.factory, "jobs", self.job, "plan.md"),
              "PLAN: SPLIT\n\n```json\n%s\n```\n" % json.dumps(plan))
        self.ok("split", self.job)
        self.fx("wp", "next", self.job)
        self.clone = self.raw(self.job)["split"]["packages"]["wp1"]["clone"]
        self.assertTrue(os.path.isdir(self.clone), self.clone)

    def test_one_stage_of_the_package_repository_s_script(self):
        write(os.path.join(self.factory, "checks", "fe.sh"), RUN_STAGE)
        write(os.path.join(self.factory, "checks", "be.sh"), "#!/usr/bin/env bash\necho be-ran\n")
        self.commit_factory()
        code, res = self.fx("checks", self.job, "--wp", "wp1", "--only", "run", "--", "vitest", "web/a.test.ts")
        self.assertEqual((code, res["stages_ran"]), (0, ["run"]), res)
        log = slurp(res["log"])
        self.assertIn("ran:web/a.test.ts", log)
        self.assertNotIn("be-ran", log)

    def test_no_stages_ends_ready_not_blocked(self):
        write(os.path.join(self.factory, "checks", "fe.sh"), "#!/usr/bin/env bash\ndocker run img pnpm test\n")
        self.commit_factory()
        code, res = self.fx("checks", self.job, "--wp", "wp1", "--only", "unit")
        self.assertEqual((code, res["next"]), (3, "report-no-single-test"), res)
        self.assertIn("STATUS: READY", res["error"])
        self.assertIn("tests not run", res["error"])
        with mock.patch.object(fx, "step_place", side_effect=AssertionError("it waited for room")):
            code, res = self.fx("run", "--job", self.job, "--wp", "wp1", "--", MISSING, "exec", "vitest")
        self.assertEqual((code, res["next"], res["checks_script"]), (127, "report-no-single-test", "checks/fe.sh"), res)
        self.assertIn("STATUS: READY", res["error"])
        self.assertIn("integrator", res["error"])

    def test_the_whole_script_names_the_single_stage_way(self):
        code, res = self.fx("checks", self.job, "--wp", "wp1")
        self.assertEqual(code, 1, res)
        self.assertIn("checks %s --wp wp1 --only <stage>" % self.job, res["error"])

    def test_repo_must_be_the_package_s(self):
        code, res = self.fx("run", "--job", self.job, "--wp", "wp1", "--repo", "be", "--", "true")
        self.assertEqual(code, 3, res)
        self.assertIn("package wp1 is of fe", res["error"])
        mark = os.path.join(self.out, "p")
        code, text = self.raw_run("--job", self.job, "--wp", "wp1", "--repo", "fe", "--", "sh", "-c",
                                  "pwd > %s" % shlex.quote(mark))
        self.assertEqual(code, 0, text)
        self.assertEqual(os.path.realpath(slurp(mark).strip()), os.path.realpath(self.clone))

    def test_the_package_builder_is_told(self):
        res = self.ok("ctx", self.job, "--agent", "builder", "--wp", "wp1")
        text = prompt_text(res)
        self.assertIn("checks %s --wp wp1 --only <stage>" % self.job, text)
        self.assertIn("tests not run", text)


class InterpreterMissingTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fx-run-55-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.env = {"PATH": os.environ.get("PATH", os.defpath)}

    def tool(self, first_line):
        path = os.path.join(self.dir, "vendor", "bin", "phpunit")
        write(path, first_line + "\n<?php\n")
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return "vendor/bin/phpunit"

    def test_a_script_whose_interpreter_is_not_here(self):
        prog = self.tool("#!/usr/bin/env " + MISSING)
        with mock.patch.object(fx, "run", side_effect=OSError("no login shell here")):
            self.assertFalse(fx.run_program_missing(None, prog, self.dir, self.env))  # a probe that fails says nothing
        gone = subprocess.CompletedProcess([], 0, "fx-run-missing\n")
        with mock.patch.object(fx, "run", return_value=gone) as r:
            self.assertEqual(fx.run_program_missing(None, prog, self.dir, self.env), MISSING)
        self.assertIn("command -v -- %s" % MISSING, r.call_args[0][0][-1])
        self.assertEqual(fx.run_program_missing(None, self.tool("#!/no/such/php"), self.dir, self.env), "/no/such/php")
        self.assertEqual(fx.run_program_missing(None, MISSING, self.dir, self.env), MISSING)  # a name: as before

    def test_a_script_whose_interpreter_is_here(self):
        self.assertFalse(fx.run_program_missing(None, self.tool("#!/bin/sh"), self.dir, self.env))
        self.assertFalse(fx.run_program_missing(None, self.tool("#!/usr/bin/env sh"), self.dir, self.env))
        self.assertFalse(fx.run_program_missing(None, self.tool("<?php"), self.dir, self.env))  # no #!: the file runs

    def test_the_interpreter_named(self):
        self.assertEqual(fx.script_interpreter(os.path.join(self.dir, self.tool("#!/usr/bin/env -S php -d x"))), "php")
        self.assertEqual(fx.script_interpreter(os.path.join(self.dir, self.tool("#!/usr/bin/env FOO=1 node"))), "node")
        self.assertEqual(fx.script_interpreter(os.path.join(self.dir, self.tool("#! /bin/bash -e"))), "/bin/bash")
        self.assertIsNone(fx.script_interpreter(os.path.join(self.dir, "none")))

    def test_the_answer_names_both(self):
        a = mock.Mock(wp=None, candidate=None, repo_name=None)
        err = fx.run_missing_refusal(None, None, a, ["vendor/bin/phpunit"], None, "php")
        self.assertIn("php (which vendor/bin/phpunit starts) is not found in this machine", str(err))
        self.assertEqual(err.code, 127)


class DocsTest(unittest.TestCase):
    def test_the_builder_s_instructions(self):
        text = " ".join(slurp(os.path.join(AGENTS, "factory-builder.md")).split())
        self.assertIn('end with `STATUS: READY`, saying "tests not run"', text)
        self.assertIn("A program that `fx run` does not find (exit 127", text)

    def test_skill(self):
        text = " ".join(slurp(os.path.join(SKILL, "SKILL.md")).split())
        self.assertIn("`fx run --job <job> --repo <name>` runs in that repository's clone", text)


if __name__ == "__main__":
    unittest.main()
