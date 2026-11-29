"""Tests for #52 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

A job that changes only route files is judged by the routes they change: the routes command runs on the job's clone,
with its changed route files as the merge-base has them (put back byte for byte), and on the job's clone again; the
rows of the routes that differ are called, not the whole table.
"""

import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from test_security import fx, slurp, write

# A routes command that reads the clone's route files, as an app's own would: one route per line,
# "METHOD URI ACTION MIDDLEWARE,... NAME". BOOM makes it fail; the file nomw makes it print no middleware.
ROUTES_PY = r'''
import glob, json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
if os.path.exists(os.path.join(here, "fail")):
    sys.exit("routes: boom")
out = []
for f in sorted(glob.glob("routes/*.php") + glob.glob("Modules/*/Routes/*.php")):
    for line in open(f):
        if "BOOM" in line:
            sys.exit("routes: a broken route file")
        parts = line.split()
        if len(parts) < 5 or line.startswith("#"):
            continue
        r = {"method": "GET|HEAD" if parts[0] == "GET" else parts[0], "uri": parts[1].lstrip("/"),
             "action": parts[2], "name": parts[4]}
        if not os.path.exists(os.path.join(here, "nomw")):
            r["middleware"] = [] if parts[3] == "-" else parts[3].split(",")
        out.append(r)
print(json.dumps(out))
'''

API = ("GET /me App\\Http\\Controllers\\MeController@show api,auth me\n"
       "GET /projects/{id} App\\Http\\Controllers\\ProjectController@show api,auth projects.show\n"
       "POST /admin/projects App\\Http\\Controllers\\Admin\\ProjectAdminController@store api,auth,admin admin.store\n")
ACCOUNT = "".join("GET /account/p%d Modules\\Account\\Http\\Controllers\\AccountController@p%d web,auth acc.p%d\n"
                  % (i, i, i) for i in range(7))
ROWS = {k: {"module": "m", "cells": {"guest": "no", "admin": "yes"}}
        for k in ["GET /me", "GET /projects/{id}", "POST /admin/projects"] + ["GET /account/p%d" % i for i in range(7)]}


class RouteDiffCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="fx-52-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.tools = os.path.join(self.tmp, "tools")
        write(os.path.join(self.tools, "routes.py"), ROUTES_PY)
        self.cmd = "python3 %s" % os.path.join(self.tools, "routes.py")
        self.wt = os.path.join(self.tmp, "clone")
        files = {"routes/api.php": API, "Modules/Account/Routes/web.php": ACCOUNT,
                 "app/Http/Controllers/MeController.php": "class MeController {}\n",
                 "app/Http/Middleware/Authenticate.php": "class Authenticate {}\n"}
        for rel, text in files.items():
            write(os.path.join(self.wt, rel), text)
        self.git("init", "-q")
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()
        self.view = {"id": "T-1", "worktree": self.wt, "base_ref": self.base}
        base_routes = fx.perm_routes_parse(subprocess.run(["python3", os.path.join(self.tools, "routes.py")],
                                                          cwd=self.wt, stdout=subprocess.PIPE, text=True).stdout)
        for p in (mock.patch.object(fx, "perm_job_file", return_value=os.path.join(self.tmp, "permissions.json")),
                  mock.patch.object(fx, "baseline_of", return_value={"permissions": {"routes": base_routes}}),
                  mock.patch.object(fx, "app_env", return_value=(dict(os.environ), "db")),
                  mock.patch.object(fx, "app_fill", side_effect=lambda cmd, job, db, strict=None: cmd)):
            p.start()
            self.addCleanup(p.stop)

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@e"] + list(args), cwd=self.wt,
                              check=True, stdout=subprocess.PIPE, text=True).stdout

    def commit(self, **files):
        for rel, text in files.items():
            if text is None:
                os.remove(os.path.join(self.wt, rel))
                try:
                    os.removedirs(os.path.dirname(os.path.join(self.wt, rel)))  # as a fresh clone would have it
                except OSError:
                    pass
            else:
                write(os.path.join(self.wt, rel), text)
        self.git("add", "-A")
        self.git("commit", "-qm", "c", "--allow-empty")

    def changed(self):
        return fx.diff_files(self.wt, self.base)

    def scope(self, routes_cmd=True, **conf):
        class Ctx:
            def c(self, key, default=None):
                return conf.get(key, default)
        with mock.patch.object(fx, "changed_files", return_value=self.changed()):
            fn = fx.perm_scope(Ctx(), self.view, self.view, ROWS, ROWS, routes_cmd=self.cmd if routes_cmd else None)
            routes = fx.perm_routes_parse(fx.perm_cmd(Ctx(), self.view, self.cmd, "routes"))
            sc = fn(routes)
        return sc["kind"], sorted(sc["only"]) if sc["only"] is not None else None, sc["why"]

    def snapshot(self):
        """Every file of the clone (not its git folder): bytes, mode and time."""
        got = {}
        for root, dirs, files in os.walk(self.wt):
            dirs[:] = [d for d in dirs if d != ".git"]
            for f in files:
                p = os.path.join(root, f)
                st = os.stat(p)
                with open(p, "rb") as fh:
                    got[os.path.relpath(p, self.wt)] = (fh.read(), stat.S_IMODE(st.st_mode), st.st_mtime_ns)
        return got

    def marker(self):
        return os.path.join(self.wt, ".git", fx.ROUTE_SWAP)


class RouteDiffTest(RouteDiffCase):
    def test_one_route_s_middleware_calls_only_its_rows(self):
        self.commit(**{"routes/api.php": API.replace("show api,auth projects.show", "show api,auth,owner projects.show")})
        os.chmod(os.path.join(self.wt, "routes/api.php"), 0o640)
        before = self.snapshot()
        kind, only, why = self.scope()
        self.assertEqual((kind, only), ("affected", ["GET /projects/{id}"]))
        self.assertIn("change 1 route (GET /projects/{id} middleware)", why)
        self.assertIn("routes/api.php", why)
        self.assertEqual(self.snapshot(), before)  # put back byte for byte, with its mode and time
        self.assertFalse(os.path.exists(self.marker()))

    def test_the_rows_of_the_other_changed_code_are_kept(self):
        self.commit(**{"routes/api.php": API.replace("show api,auth projects.show", "show api projects.show"),
                       "app/Http/Controllers/MeController.php": "class MeController { }\n"})
        kind, only, why = self.scope()
        self.assertEqual((kind, only), ("affected", ["GET /me", "GET /projects/{id}"]))
        self.assertIn("1 changed file of the code", why)
        self.assertIn("GET /projects/{id} middleware", why)

    def test_a_new_and_a_removed_route(self):
        text = API.replace("POST /admin/projects", "#POST /admin/projects") + \
            "GET /reports App\\Http\\Controllers\\ReportController@index api,auth reports\n"
        self.commit(**{"routes/api.php": text})
        kind, only, why = self.scope()
        self.assertEqual((kind, only), ("affected", ["GET /reports"]))  # a removed route has no row to call
        self.assertIn("change 2 routes", why)
        self.assertIn("GET /reports new", why)
        self.assertIn("POST /admin/projects removed", why)

    def test_a_new_route_file_and_a_removed_one(self):
        self.commit(**{"Modules/Report/Routes/api.php":
                       "GET /r Modules\\Report\\Http\\Controllers\\RController@i api,auth r\n"})
        self.base = self.git("rev-parse", "HEAD~1").strip()
        self.view["base_ref"] = self.base
        before = self.snapshot()
        kind, only, why = self.scope()
        self.assertEqual((kind, only), ("affected", ["GET /r"]))
        self.assertEqual(self.snapshot(), before)
        self.commit(**{"Modules/Report/Routes/api.php": None})
        self.base = self.git("rev-parse", "HEAD~1").strip()
        self.view["base_ref"] = self.base
        kind, only, why = self.scope()
        self.assertEqual((kind, only), ("affected", []))
        self.assertIn("GET /r removed", why)
        self.assertFalse(os.path.exists(os.path.join(self.wt, "Modules/Report/Routes/api.php")))
        self.assertFalse(os.path.exists(os.path.join(self.wt, "Modules/Report")))  # the folder it needed went too

    def test_a_shared_layer_or_the_factory_s_own_paths_call_the_whole_table(self):
        self.commit(**{"routes/api.php": API.replace("api,auth me", "api me"),
                       "app/Http/Middleware/Authenticate.php": "class Authenticate { }\n"})
        kind, only, why = self.scope()
        self.assertEqual((kind, only), ("full", None))
        self.assertIn("app/Http/Middleware/Authenticate.php", why)
        self.commit(**{"app/Http/Middleware/Authenticate.php": "class Authenticate {}\n"})
        self.assertEqual(self.scope()[0], "affected")
        self.assertEqual(self.scope(**{"permissions.full_paths": ["routes/*"]})[0], "full")
        self.assertEqual(self.scope(routes_cmd=False)[0], "full")  # no routes command: as before
        for path in ("app/Providers/RouteServiceProvider.php", "routes/middleware.php", "routes.config.js"):
            self.assertFalse(fx.perm_route_file(path), path)
        for path in ("routes/api.php", "Modules/Account/Routes/web.php", "blog/urls.py"):
            self.assertTrue(fx.perm_route_file(path), path)

    def test_a_routes_command_that_fails_or_prints_no_middleware(self):
        self.commit(**{"routes/api.php": API.replace("api,auth me", "api me")})
        write(os.path.join(self.tools, "nomw"), "")
        kind, only, why = self.scope_diff_only()
        self.assertEqual((kind, only), ("full", None))
        self.assertIn("no list of routes with their middleware", why)
        os.remove(os.path.join(self.tools, "nomw"))
        write(os.path.join(self.tools, "fail"), "")
        kind, only, why = self.scope_diff_only()
        self.assertEqual((kind, only), ("full", None))
        self.assertIn("the routes command failed", why)
        self.assertIn("routes/api.php", why)

    def scope_diff_only(self):
        """The scope's answer with the routes the gate already has (the command may fail for the diff alone)."""
        class Ctx:
            def c(self, key, default=None):
                return default
        with mock.patch.object(fx, "changed_files", return_value=self.changed()):
            fn = fx.perm_scope(Ctx(), self.view, self.view, ROWS, ROWS, routes_cmd=self.cmd)
            sc = fn({k: "x" for k in ROWS})
        return sc["kind"], sorted(sc["only"]) if sc["only"] is not None else None, sc["why"]

    def test_a_failure_with_the_merge_base_s_files_still_puts_the_job_s_back(self):
        self.commit(**{"routes/api.php": API.replace("api,auth me", "api me")})
        self.base_has("routes/api.php", API + "BOOM\n")
        before = self.snapshot()
        kind, only, why = self.scope_diff_only()
        self.assertEqual((kind, only), ("full", None))
        self.assertIn("the routes command failed", why)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(os.path.exists(self.marker()))

    def base_has(self, rel, text):
        """Make the merge-base hold rel as text: a commit before the job's, the job's rebased on it."""
        head = self.git("rev-parse", "HEAD").strip()
        self.git("checkout", "-q", self.base)
        write(os.path.join(self.wt, rel), text)
        self.git("commit", "-qam", "base")
        self.base = self.git("rev-parse", "HEAD").strip()
        self.view["base_ref"] = self.base
        self.git("checkout", "-q", head)
        self.git("rebase", "-q", "-X", "theirs", self.base)

    def test_more_than_a_third_of_the_routes_call_the_whole_table(self):
        self.commit(**{"Modules/Account/Routes/web.php": ACCOUNT.replace("web,auth", "web,auth,verified")})
        kind, only, why = self.scope()
        self.assertEqual((kind, only), ("full", None))
        self.assertIn("7 of the app's 10 routes differ", why)

    def test_a_list_that_changes_between_runs_or_not_at_all(self):
        self.commit(**{"routes/api.php": API + "# a comment\n"})
        kind, only, why = self.scope()
        self.assertEqual((kind, only), ("full", None))
        self.assertIn("the same routes", why)
        self.commit(**{"routes/api.php": API.replace("api,auth me", "api me")})
        with mock.patch.object(fx, "perm_routes_detail", wraps=fx.perm_routes_detail) as m:
            kind, only, why = self.scope()
        self.assertEqual(kind, "affected")
        self.assertEqual(m.call_count, 3)  # the job's, the merge-base's, the job's again
        flaky = iter([0, 1, 2])
        with mock.patch.object(fx, "perm_routes_detail",
                               side_effect=lambda text: {"GET /x": {"middleware": ["a"], "action": "",
                                                                    "name": str(next(flaky))}}):
            kind, only, why = self.scope_diff_only()
        self.assertEqual((kind, only), ("full", None))
        self.assertIn("two runs of the routes command on the job's clone printed different routes", why)

    def test_a_route_cache_calls_the_whole_table(self):
        self.commit(**{"routes/api.php": API.replace("api,auth me", "api me")})
        write(os.path.join(self.wt, "bootstrap", "cache", "routes-v7.php"), "<?php\n")
        kind, only, why = self.scope_diff_only()
        self.assertEqual((kind, only), ("full", None))
        self.assertIn("caches its routes", why)

    def test_a_closure_route_is_called_with_them(self):
        text = API.replace("api,auth me", "api me") + "GET /up Closure - up\n"
        self.commit(**{"routes/api.php": text})
        self.base_has("routes/api.php", API + "GET /up Closure - up\n")
        kind, only, why = self.scope()
        self.assertEqual((kind, only), ("affected", ["GET /me", "GET /up"]))
        self.assertIn("1 route whose handler may be in them", why)

    def test_the_routes_command_runs_where_the_table_s_runs(self):
        self.commit(**{"routes/api.php": API.replace("api,auth me", "api me")})
        with mock.patch.object(fx, "proj_run", wraps=fx.proj_run) as m:
            self.scope_diff_only()
        self.assertEqual(len(m.call_args_list), 3)
        for c in m.call_args_list:
            self.assertIs(c.args[1], self.view)
            self.assertEqual(c.args[3], self.wt)


class ZapFollowsTest(RouteDiffCase):
    def test_the_api_scan_follows_the_reached_routes(self):
        self.commit(**{"routes/api.php": API.replace("api,auth me", "api me")})

        class Ctx:
            def c(self, key, default=None):
                return default
        with mock.patch.object(fx, "changed_files", return_value=self.changed()), \
                mock.patch.object(fx, "perm_tech", return_value=({}, [])):
            sc = fx.zap_scope(Ctx(), self.view, self.view, {"routes_reached": ["GET /me"], "routes_total": 10})
            self.assertEqual((sc["kind"], sorted(sc["api_routes"])), ("affected", ["GET /me"]))
            self.assertIn("routes/api.php", sc["why"])
            sc = fx.zap_scope(Ctx(), self.view, self.view, {"routes_reached": None})  # the whole table was called
            self.assertEqual(sc["kind"], "full")
            self.assertIn("routes/api.php", sc["why"])


class RouteSwapTest(RouteDiffCase):
    def killed(self, paths):
        """route_swap_base entered, and fx killed in its block: nothing after the yield runs."""
        cm = fx.route_swap_base(self.wt, self.base, paths)
        cm.__enter__()
        self.addCleanup(cm.gen.close)  # once the test is over (the marker is gone by then, nothing to put back)
        return cm

    def test_a_killed_run_is_put_back_by_the_next_step(self):
        self.commit(**{"routes/api.php": API.replace("api,auth me", "api me"),
                       "routes/new.php": "GET /n X@y a n\n", "Modules/Account/Routes/web.php": None})
        os.chmod(os.path.join(self.wt, "routes/api.php"), 0o600)
        os.utime(os.path.join(self.wt, "routes/api.php"), ns=(10 ** 18, 10 ** 18))
        write(os.path.join(self.wt, "routes", "api.php"), slurp(os.path.join(self.wt, "routes", "api.php")) +
              "# not committed\n")  # what is on disk, not what git has, is the job's
        before = self.snapshot()
        paths = ["Modules/Account/Routes/web.php", "routes/api.php", "routes/new.php"]
        cm = self.killed(paths)
        self.assertEqual(slurp(os.path.join(self.wt, "routes/api.php")), API)
        self.assertEqual(slurp(os.path.join(self.wt, "Modules/Account/Routes/web.php")), ACCOUNT)
        self.assertFalse(os.path.exists(os.path.join(self.wt, "routes/new.php")))
        self.assertTrue(os.path.isfile(os.path.join(self.marker(), "swap.json")))
        state = os.path.join(self.tmp, "state")

        class Ctx:
            def job_dir(self, j):
                return os.path.join(state, "jobs", j)
        with mock.patch.dict(os.environ, {"FACTORY_STATE_DIR": state}), mock.patch.object(fx, "hint") as said:
            with fx.job_busy(Ctx(), dict(self.view), "gate"):
                self.assertEqual(self.snapshot(), before)  # byte for byte, mode and time, before the step reads it
        self.assertFalse(os.path.exists(self.marker()))
        self.assertFalse(os.path.exists(os.path.join(self.wt, "Modules/Account/Routes/web.php")))
        self.assertIn("put back", said.call_args.args[0])
        self.assertEqual(fx.route_swap_restore(self.wt), [])  # nothing left to put back

    def test_the_next_comparison_puts_back_what_a_killed_one_left(self):
        self.commit(**{"routes/api.php": API.replace("show api,auth projects.show", "show api,auth,x projects.show")})
        before = self.snapshot()
        self.killed(["routes/api.php"])
        self.assertNotEqual(self.snapshot(), before)
        kind, only, why = self.scope()
        self.assertEqual((kind, only), ("affected", ["GET /projects/{id}"]))
        self.assertEqual(self.snapshot(), before)

    def test_a_marker_half_written_touches_nothing(self):
        os.makedirs(self.marker())
        write(os.path.join(self.marker(), "0"), "half")
        before = self.snapshot()
        self.assertEqual(fx.route_swap_restore(self.wt), [])
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(os.path.exists(self.marker()))

    def test_a_path_outside_the_clone_is_never_written(self):
        os.makedirs(self.marker())
        write(os.path.join(self.marker(), "swap.json"), json.dumps({"files": [{"path": "../x", "had": False}]}))
        with self.assertRaises(fx.FxError):
            fx.route_swap_restore(self.wt)


if __name__ == "__main__":
    unittest.main()
