"""Tests for issues #37, #39 and #40 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

#39/#40: a program that is not where `fx run --job` would run it is answered at once, before any wait for room, with
this repository's way to run it: the checks script's `run` stage, its stages (fx checks --only), or, when it has none,
what the builder reports instead. Looked for where the command runs: the job's box, or this machine.
#37: the planner names the owners of a split's job-folder UI files.
"""

import contextlib
import io
import os
import shlex
import stat
import subprocess
import tempfile
import shutil
import unittest
from unittest import mock

from test_project_gate import GateCase
from test_security import FxTestCase, fx, slurp, write

SKILL = os.path.dirname(fx.__file__)
AGENTS = os.path.join(os.path.dirname(os.path.dirname(SKILL)), "agents")
MISSING = "no-such-program-fx-39"

STAGED = r'''#!/usr/bin/env bash
set -euo pipefail
only() { [ -z "${FACTORY_ONLY_STAGE:-}" ] || [[ ",$FACTORY_ONLY_STAGE," == *",$1,"* ]]; }
TEST_ARGS=(); [ -n "${FACTORY_TEST_ARGS:-}" ] && eval "TEST_ARGS=($FACTORY_TEST_ARGS)"
if only lint; then echo "::fx-stage lint $(date +%s)"; fi
if only unit; then echo "::fx-stage unit $(date +%s)"; fi
'''

RUN_STAGE = STAGED + r'''if [[ ",${FACTORY_ONLY_STAGE:-}," == *",run,"* ]]; then
  echo "::fx-stage run $(date +%s)"
  printf 'ran:%s\n' "${TEST_ARGS[@]}"
fi
'''


class ProgramMissingTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fx-run-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_on_this_machine(self):
        env = {"PATH": os.environ.get("PATH", os.defpath)}
        self.assertTrue(fx.run_program_missing(None, MISSING, self.dir, env))
        self.assertFalse(fx.run_program_missing(None, "sh", self.dir, env))
        self.assertFalse(fx.run_program_missing(None, "FOO=1", self.dir, env))  # an assignment says nothing
        self.assertTrue(fx.run_program_missing(None, "./bin/tool", self.dir, env))
        tool = os.path.join(self.dir, "bin", "tool")
        write(tool, "#!/bin/sh\n")
        os.chmod(tool, os.stat(tool).st_mode | stat.S_IXUSR)
        self.assertFalse(fx.run_program_missing(None, "./bin/tool", self.dir, env))
        # not on the command's PATH: a login shell looks once more (a profile may add nvm's folders), and decides
        found = subprocess.CompletedProcess([], 0, "fx-run-found\n")
        with mock.patch.object(fx, "run", return_value=found) as r:
            self.assertFalse(fx.run_program_missing(None, "node", self.dir, {"PATH": self.dir}))
        self.assertIn("command -v -- node", r.call_args[0][0][-1])
        with mock.patch.object(fx, "run", return_value=subprocess.CompletedProcess([], 0, "fx-run-missing\n")):
            self.assertTrue(fx.run_program_missing(None, "node", self.dir, {"PATH": self.dir}))
        with mock.patch.object(fx, "run", side_effect=subprocess.TimeoutExpired("x", 1)):
            self.assertFalse(fx.run_program_missing(None, "node", self.dir, {"PATH": self.dir}))

    def test_in_the_box(self):
        box = {"name": "fxbox-t"}
        seen = []

        def vm(out):
            return lambda argv, **kw: seen.append(argv) or subprocess.CompletedProcess(argv, 0, out)
        with mock.patch.object(fx, "vm_run", vm(b"some profile line\nfx-run-missing\n")):
            self.assertTrue(fx.run_program_missing(box, "pnpm", "/w", {}))
        self.assertIn("command -v -- pnpm", seen[-1][-1])
        self.assertIn("fxbox-t", seen[-1])
        with mock.patch.object(fx, "vm_run", vm(b"fx-run-found\n")):
            self.assertFalse(fx.run_program_missing(box, "pnpm", "/w", {}))
        with mock.patch.object(fx, "vm_run", vm(b"Error response from daemon\n")):
            self.assertFalse(fx.run_program_missing(box, "pnpm", "/w", {}))  # a probe that failed says nothing
        with mock.patch.object(fx, "vm_run", side_effect=subprocess.TimeoutExpired("x", 1)):
            self.assertFalse(fx.run_program_missing(box, "pnpm", "/w", {}))
        with mock.patch.object(fx, "vm_run", side_effect=AssertionError("a path is not looked for in the box")):
            self.assertFalse(fx.run_program_missing(box, "./node_modules/.bin/vitest", "/w", {}))

    def test_the_stages_a_script_prints(self):
        self.assertEqual(fx.script_stages(RUN_STAGE), ["lint", "unit", "run"])
        self.assertEqual(fx.script_stages('# echo "::fx-stage <name> $(date +%s)"\necho "::fx-stage $n"\n'), [])


class RunAnswersAtOnceTest(GateCase):
    def setUp(self):
        super().setUp()
        self.job = self.job_for("be")

    def script(self, text):
        write(os.path.join(self.factory, "checks", "be.sh"), text)
        self.commit_factory()

    def run_missing(self, *extra):
        with mock.patch.object(fx, "step_place", side_effect=AssertionError("it waited for room")):
            return self.fx("run", "--job", self.job, *extra, "--", MISSING, "exec", "vitest", "run", "a b.test.ts")

    def test_a_script_without_stages(self):
        self.script("#!/usr/bin/env bash\ndocker run img sh -c 'pnpm i && pnpm test'\n")
        code, res = self.run_missing()
        self.assertEqual(code, 127, res)
        self.assertEqual(res["next"], "report-no-single-test")
        self.assertIn("did not wait for room", res["error"])
        self.assertIn("has no stages", res["error"])
        self.assertIn("test-first was not observed", res["error"])
        self.assertIn("fx", res["error"].split("sparingly")[0])  # the whole checks, sparingly
        self.assertEqual(res["missing"], MISSING)

    def test_a_script_with_stages(self):
        self.script(STAGED)
        code, res = self.run_missing()
        self.assertEqual((code, res["next"], res["stages"]), (127, "checks-only", ["lint", "unit"]), res)
        self.assertIn("checks %s --only <stage> -- " % self.job, res["then"])
        self.assertIn("lint, unit", res["error"])

    def test_a_script_with_a_run_stage(self):
        self.script(RUN_STAGE)
        code, res = self.run_missing()
        self.assertEqual((code, res["next"]), (127, "checks-only"), res)
        self.assertTrue(res["then"].endswith("checks %s --only run -- %s exec vitest run 'a b.test.ts'" % (self.job, MISSING)),
                        res["then"])
        # the way it names runs the command in the script's own container (here: the script itself)
        args = res["then"].split(" -- ", 1)[1]
        code, res = self.fx("checks", self.job, "--only", "run", "--", *shlex.split(args))
        self.assertEqual((code, res["stages_ran"]), (0, ["run"]), res)
        self.assertIn("ran:a b.test.ts", slurp(res["log"]))

    def test_a_program_that_is_there_runs_as_before(self):
        self.script("#!/usr/bin/env bash\ntrue\n")
        mark = os.path.join(tempfile.mkdtemp(prefix="fx-run-ran-"), "ran")
        self.addCleanup(shutil.rmtree, os.path.dirname(mark), True)
        code, text = self.raw_run("sh", "-c", "echo hello-39 > %s" % shlex.quote(mark))
        self.assertEqual(code, 0, text)
        self.assertEqual(slurp(mark).strip(), "hello-39")  # on this machine it writes to fx's own stdout

    def raw_run(self, *cmd):
        buf, code = io.StringIO(), 0
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            try:
                fx.main(["--repo", self.factory, "run", "--job", self.job, "--"] + list(cmd))
            except SystemExit as e:
                code = e.code or 0
        os.chdir(self.cwd)
        return code, buf.getvalue()

    def test_checks_only_on_a_script_without_stages_says_what_to_report(self):
        self.script("#!/usr/bin/env bash\ntrue\n")
        code, res = self.fx("checks", self.job, "--only", "unit")
        self.assertEqual(code, 3, res)
        self.assertIn("FACTORY_ONLY_STAGE", res["error"])
        self.assertIn("test-first was not observed", res["error"])
        self.assertIn("batched", res["error"])


class RunInTheBoxTest(FxTestCase):
    """As test_isolation.JobBoxTest: a job's commands run in its box (the limactl stub runs them here)."""
    cfg = {"setup": "echo setup-ran", "sandbox": {"jobs": "box"}}  # boxes are opt-in since 3.18

    def setUp(self):
        super().setUp()
        self.rundir = os.path.join(self.tmp, "stubrun")
        os.makedirs(self.rundir)
        p = mock.patch.dict(os.environ, {"FACTORY_TEST_JOB_BOX": "1", "STUB_RUN_DIR": self.rundir})
        p.start()
        self.addCleanup(p.stop)
        write(os.path.join(self.f.factory, "checks.sh"), "echo checks-ran\nexit 0\n")

    def box_cmds(self):
        return self.f.calls("box")

    def raw(self, *argv):
        buf, code = io.StringIO(), 0
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            try:
                fx.main(["--repo", self.f.factory] + list(argv))
            except SystemExit as e:
                code = e.code or 0
        os.chdir(self.cwd)
        return code, buf.getvalue()

    def setup_job(self):
        code, res = self.fx("setup", "T-1", "--force")
        self.assertEqual(code, 0, res)

    def test_a_program_missing_in_the_box_is_answered_before_the_line(self):
        self.setup_job()
        with mock.patch.object(fx, "step_place", side_effect=AssertionError("it waited for room")):
            code, text = self.raw("run", "--job", "T-1", "--", MISSING, "test")
        self.assertEqual(code, 127, text)
        cmds = [c["cmd"] for c in self.box_cmds()]
        self.assertTrue(any("command -v -- %s" % MISSING in c for c in cmds), cmds)  # looked for in the box itself
        self.assertFalse([c for c in cmds if c.startswith(MISSING)], cmds)  # and never run

    def test_a_program_the_box_has_still_runs(self):
        self.setup_job()
        code, text = self.raw("run", "--job", "T-1", "--", "sh", "-c", "echo in-box-39")
        self.assertEqual(code, 0, text)
        self.assertIn("in-box-39", text)


class DocsTest(unittest.TestCase):
    def test_the_planner_names_the_owners_of_job_folder_ui_files(self):
        text = slurp(os.path.join(AGENTS, "factory-planner.md"))
        self.assertIn("ui/parts/<package-or-area>.js", text)
        self.assertIn("name the owner of every `ui/` file", text)

    def test_the_builder_reports_when_no_single_test_can_run(self):
        text = slurp(os.path.join(AGENTS, "factory-builder.md"))
        self.assertIn("If neither path can run one test", text)
        self.assertIn("report test-first as not observed", text)
        self.assertIn("--only run -- <command>", text)

    def test_init_adds_stages_to_a_one_container_script(self):
        text = slurp(os.path.join(SKILL, "init.md"))
        self.assertIn("one container call", text)
        self.assertIn('*",run,"*', text)  # the run stage runs only when asked by name


if __name__ == "__main__":
    unittest.main()
