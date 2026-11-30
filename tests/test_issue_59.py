"""Tests for issue #59 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests -p 'test_issue_59.py'

Gates side by side whenever the measured need fits, and a wait that says which room is short and by how much; a
job's own containers counted for its step on this machine's Docker (by the compose project fx names its stack and by
its block of ports, not only by its folders); and measurements kept per makeup, so figures from a gate of another
makeup (its jobs in boxes, ZAP in it) do not hold a gate back.
"""

import json
import os
import time
import unittest
from unittest import mock

from test_security import FxTestCase, fx


def reading(docker_mb=10000.0, host_mb=100000.0, by_lease=None):
    return {"at": time.time(), "host": {"total_mb": host_mb, "avail_mb": host_mb, "pressure": 0, "pressure_source": "-"},
            "docker": {"total_mb": docker_mb, "used_mb": 0.0, "cpus": 8}, "cpus": 8, "load1": 0.0,
            "by_lease": by_lease or {}}


def defaults():
    return json.loads(json.dumps(fx.MACHINE_DEFAULTS))


# --------------------------------------------------------------------------
# 1. gates side by side, and a wait that names what is short

class SideBySideTest(unittest.TestCase):
    def need(self, mb):
        return {"docker_mb": float(mb), "host_mb": 0.0, "cpu": 1.0}

    def test_a_second_gate_starts_beside_the_first_when_it_fits(self):
        t = time.time()
        running = {"id": "a", "kind": fx.GATE_APP, "job": "T-1", "need": self.need(2000)}
        second = {"id": "b", "kind": fx.GATE_APP, "job": "T-2", "seq": 1, "enqueued": t, "seen": t, "need": self.need(2000)}
        ok, why, _ = fx.place_decide(defaults(), {"leases": {"a": running}, "queue": [second]}, "b", reading())
        self.assertTrue(ok, why)

    def test_a_gate_that_does_not_fit_says_which_room_and_how_much_is_short(self):
        t = time.time()
        running = {"id": "a", "kind": fx.GATE_APP, "job": "T-1", "need": self.need(6000)}
        second = {"id": "b", "kind": fx.GATE_APP, "job": "T-2", "seq": 1, "enqueued": t, "seen": t, "need": self.need(4000)}
        ok, why, _ = fx.place_decide(defaults(), {"leases": {"a": running}, "queue": [second]}, "b", reading())
        self.assertFalse(ok)
        # 9000 MB of Docker's 10000 (10% kept free): 6000 spoken for, 4000 asked
        self.assertIn("Docker's memory: it needs 4000 MB, and 6000 of 9000 MB are spoken for (1000 MB short)", why)

    def test_behind_a_step_that_waited_long_the_wait_says_what_that_step_waits_for(self):
        t = time.time()
        running = {"id": "a", "kind": fx.GATE_APP, "job": "T-1", "need": self.need(6000)}
        head = {"id": "b", "kind": fx.GATE_APP, "job": "T-2", "seq": 1, "enqueued": t - 3600, "seen": t, "need": self.need(4000)}
        small = {"id": "c", "kind": fx.GATE_CHECKS, "job": "T-3", "seq": 2, "enqueued": t, "seen": t, "need": self.need(500)}
        ok, why, _ = fx.place_decide(defaults(), {"leases": {"a": running}, "queue": [head, small]}, "c", reading())
        self.assertFalse(ok)
        self.assertIn("nothing overtakes it", why)
        self.assertIn("it waits for Docker's memory", why)
        self.assertIn("1000 MB short", why)

    def test_a_gate_holds_no_name_that_keeps_other_gates_out(self):
        seen = []
        take = fx.place_take

        def spy(kind, *a, **k):
            seen.append((kind, list(k.get("exclusive") or [])))
            return take(kind, *a, **k)

        class Ctx:
            factory, cfg = "/f", {}

            def job_dir(self, i):
                return "/f/jobs/" + i
        with mock.patch.object(fx, "place_take", side_effect=spy):
            with fx.GatePhases(Ctx(), {"id": "T-1", "worktree": "/w/T-1", "port": 5100}, fx.GATE_CHECKS) as place:
                place.count = False
                place.next(fx.GATE_APP)
                place.count = False
        self.assertEqual(seen, [(fx.GATE_CHECKS, []), (fx.GATE_APP, [])])


# --------------------------------------------------------------------------
# 2. a job's containers on this machine's Docker count for its step

class StackFoundTest(unittest.TestCase):
    CLONE, JOB_DIR = "/w/factory-work/T-1", "/w/factory/jobs/T-1"

    def container(self, name, project, workdir, mb, ports=(), mounts=()):
        return {"name": name, "project": project, "workdir": workdir, "place": "", "oneoff": False,
                "mounts": list(mounts), "ports": list(ports), "mem_mb": float(mb), "cpu": 0.2}

    def test_the_ports_column(self):
        self.assertEqual(fx.host_ports("0.0.0.0:5110->80/tcp, [::]:5110->80/tcp, 3306/tcp"), [(5110, 5110)])
        self.assertEqual(fx.host_ports(":::5111-5112->81-82/tcp"), [(5111, 5112)])
        self.assertEqual(fx.host_ports(""), [])

    def test_docker_desktops_names_for_this_machines_folders(self):
        self.assertEqual(fx.norm_mount("/host_mnt/Users/me/w"), "/Users/me/w")
        self.assertEqual(fx.norm_mount("/run/desktop/mnt/host/c/Users/me/w"), "/mnt/c/Users/me/w")
        self.assertEqual(fx.norm_mount("/home/me/w"), "/home/me/w")

    def test_a_stack_started_from_the_factorys_folder_is_found_by_its_compose_project(self):
        """As it happened: app.up runs compose with the factory's ops/compose.job.yml and COMPOSE_PROJECT_NAME, so no
        container mounts the clone or was started from it, and the gate was measured at docker_mb 0."""
        rows = [self.container("factory_t_1-app-1", "factory_t_1", "/w/factory/ops", 900),
                self.container("factory_t_1-db-1", "factory_t_1", "/w/factory/ops", 600),
                self.container("factory_t_2-app-1", "factory_t_2", "/w/factory/ops", 800)]
        docker = {"containers": rows}
        self.assertEqual(fx.containers_of(docker, [self.CLONE, self.JOB_DIR])[0], [], "by its folders: nothing")
        mine, projs = fx.containers_of(docker, [self.CLONE, self.JOB_DIR], fx.job_compose_projects({"id": "T-1"}))
        self.assertEqual(sorted(c["name"] for c in mine), ["factory_t_1-app-1", "factory_t_1-db-1"])

    def test_a_stack_named_by_the_project_is_found_by_the_ports_it_publishes(self):
        rows = [self.container("c2p-t-1-app-1", "c2p-t-1", "/w/factory/ops", 900, ports=[(5100, 5100)]),
                self.container("c2p-t-1-db-1", "c2p-t-1", "/w/factory/ops", 600),  # publishes nothing: its project's
                self.container("c2p-t-2-app-1", "c2p-t-2", "/w/factory/ops", 800, ports=[(5110, 5110)])]
        mine, _ = fx.containers_of({"containers": rows}, [self.CLONE], ports=[[5100, 10]])
        self.assertEqual(sorted(c["name"] for c in mine), ["c2p-t-1-app-1", "c2p-t-1-db-1"])

    def test_the_names_fx_gives_a_jobs_stacks(self):
        self.assertEqual(fx.job_compose_projects({"id": "T-1"}), ["factory_t_1"])
        job = {"id": "T-1", "repos": {"be": {}, "fe": {}}, "repo_order": ["be", "fe"]}
        self.assertEqual(fx.job_compose_projects(job), ["factory_t_1", "factory_t_1_be", "factory_t_1_fe"])
        self.assertEqual(fx.compose_project_name("T-1", "be"), "factory_t_1_be")

    def test_only_a_jobs_own_block_of_ports(self):
        ctx = mock.Mock(cfg={"ports": {"step": 12}})
        self.assertEqual(fx.job_port_blocks(ctx, {"id": "T-1", "port": 5100}), [[5100, 12]])
        self.assertEqual(fx.job_port_blocks(ctx, {"id": "T-1-wp0", "of": "T-1", "port": 5160}), [])
        self.assertEqual(fx.job_port_blocks(ctx, {"id": "T-1"}), [])

    def test_the_step_is_measured_with_its_stack(self):
        rows = [self.container("factory_t_1-app-1", "factory_t_1", "/w/factory/ops", 900),
                self.container("factory_t_1-db-1", "factory_t_1", "/w/factory/ops", 600),
                self.container("factory_t_2-app-1", "factory_t_2", "/w/factory/ops", 800)]
        docker = {"total_mb": 16000.0, "cpus": 8, "system": "Docker Desktop", "used_mb": 2300.0, "containers": rows}
        lease = {"id": "g", "kind": fx.GATE_APP, "folders": [self.CLONE, self.JOB_DIR], "started": 1.0, "pid": 1,
                 "projects": fx.job_compose_projects({"id": "T-1"})}
        env = {k: v for k, v in os.environ.items() if k != "FACTORY_FAKE_MACHINE"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(fx, "meter_docker", return_value=docker), \
                mock.patch.object(fx, "proc_table", return_value={}), \
                mock.patch.object(fx, "meter_host", return_value={"total_mb": 32000.0, "avail_mb": 20000.0, "pressure": 0,
                                                                  "pressure_source": "test"}):
            by = fx.meter_read({"g": lease})["by_lease"]
        self.assertEqual(by["g"]["docker_mb"], 1500.0)

    def test_docker_ps_is_read_with_its_ports(self):
        ps = "factory_t_1-app-1\tfactory_t_1\t/w/factory/ops\t\tFalse\t/run/desktop/mnt/host/c/w\t0.0.0.0:5100->80/tcp\n"

        def try_out(argv, **kw):
            if argv[:2] == ["docker", "info"]:
                return "17179869184\t8\tDocker Desktop\n"
            if argv[:2] == ["docker", "ps"]:
                return ps
            if argv[:2] == ["docker", "stats"]:
                return "factory_t_1-app-1\t512MiB / 16GiB\t3.5%\n"
            return ""
        with mock.patch.object(fx.shutil, "which", return_value="/usr/bin/docker"), \
                mock.patch.object(fx, "try_out", side_effect=try_out):
            d = fx.meter_docker()
        c = d["containers"][0]
        self.assertEqual((c["ports"], c["mounts"], c["mem_mb"]), ([(5100, 5100)], ["/mnt/c/w"], 512.0))


class StepPlaceGivesItsStackTest(FxTestCase):
    def test_a_jobs_place_carries_its_compose_projects_its_ports_and_its_makeup(self):
        seen = {}
        take = fx.place_take

        def spy(kind, *a, **k):
            seen[kind] = k
            return take(kind, *a, **k)
        job = dict(self.f.job(), port=5100)
        with mock.patch.object(fx, "place_take", side_effect=spy):
            with fx.step_place(self.f.ctx(), fx.GATE_APP, job) as place:
                lease = dict(place.lease)
                place.count = False
        k = seen[fx.GATE_APP]
        self.assertEqual(k["projects"], ["factory_t_1"])
        self.assertEqual(k["ports"], [[5100, fx.ports_step(self.f.ctx())]])
        self.assertEqual(k["makeup"], "host")
        self.assertEqual((lease["projects"], lease["makeup"]), (["factory_t_1"], "host"))

    def test_makeup_is_the_box_where_jobs_run_in_boxes(self):
        ctx, job = self.f.ctx(), self.f.job()
        self.assertEqual(fx.step_makeup(ctx, job), "host")
        with mock.patch.object(fx, "jobs_in_box", return_value=True), \
                mock.patch.object(fx, "jobs_on_host_for_tests", return_value=False):
            self.assertEqual(fx.step_makeup(ctx, job), "box")
            self.assertEqual(fx.step_makeup(ctx, None), "host", "a step of no job runs here")
            self.assertEqual(fx.step_makeup(ctx, {"id": "_selftest"}), "host")


# --------------------------------------------------------------------------
# 3. what was measured of another makeup does not hold a gate back

class MakeupTest(FxTestCase):
    def setUp(self):
        super().setUp()
        self.cfg, self.kind = fx.ledger_settings(), fx.GATE_APP

    def learn(self, docker_mb, **kw):
        fx.cost_learn(self.f.factory, self.kind, {"docker_mb": docker_mb, "host_mb": docker_mb / 10, "cpu": 2}, 600, **kw)

    def expected(self, **kw):
        return fx.cost_expected(self.cfg, self.f.factory, self.kind, **kw)

    def test_before_any_measurement_with_a_makeup_the_old_ones_count_as_before(self):
        self.learn(25000)
        self.assertAlmostEqual(self.expected(makeup="host")[0]["docker_mb"], 25000 * self.cfg["safety"])

    def test_once_one_was_measured_with_its_makeup_the_old_ones_no_longer_count(self):
        self.learn(25000)  # 3.17: ZAP on this machine, inside the gate, makeup not written down
        self.learn(2500, makeup="host")
        need, source = self.expected(makeup="host")
        self.assertAlmostEqual(need["docker_mb"], 2500 * self.cfg["safety"])
        self.assertEqual(source, "measured (1)")
        self.assertAlmostEqual(self.expected()[0]["docker_mb"], 25000 * self.cfg["safety"], "no makeup asked: all count")

    def test_a_gate_on_this_machine_is_not_counted_by_gates_in_boxes_nor_the_other_way_round(self):
        self.learn(9000, makeup="box")
        self.learn(2500, makeup="host")
        self.assertAlmostEqual(self.expected(makeup="host")[0]["docker_mb"], 2500 * self.cfg["safety"])
        self.assertAlmostEqual(self.expected(makeup="box")[0]["docker_mb"], 9000 * self.cfg["safety"])

    def test_a_makeup_not_measured_yet_is_a_first_guess(self):
        self.learn(25000, makeup="box")
        need, source = self.expected(makeup="host")
        self.assertIn("share", need)
        self.assertIn("first guess", source)

    def test_without_zap_by_its_own_makeup_and_never_more_than_one_with_zap_of_it(self):
        self.learn(25000)  # old, with ZAP
        self.learn(20000, makeup="box")  # with ZAP, in boxes
        self.learn(3000, makeup="host", no_zap=True)
        self.assertAlmostEqual(self.expected(no_zap=True, makeup="host")[0]["docker_mb"], 3000 * self.cfg["safety"])
        need, _ = self.expected(no_zap=True, makeup="box")
        self.assertEqual(need["at_most"]["docker_mb"], 20000 * self.cfg["safety"])

    def test_what_a_step_learns_carries_its_makeup(self):
        lease = {"kind": self.kind, "factory": self.f.factory, "makeup": "host", "no_zap": True, "started": time.time()}
        fx.place_learn(lease, {"docker_mb": 1500, "host_mb": 2000}, 1, 1)
        rows = fx.costs_load()["%s|%s" % (self.f.factory, self.kind)]
        self.assertEqual((rows[-1]["makeup"], rows[-1]["no_zap"]), ("host", True))

    def test_a_place_is_counted_by_its_makeup(self):
        self.learn(25000)
        self.learn(2500, makeup="host")
        lease = fx.place_take(self.kind, factory=self.f.factory, name="x", makeup="host", max_wait=0)
        try:
            self.assertAlmostEqual(lease["need"]["docker_mb"], 2500 * self.cfg["safety"])
        finally:
            fx.place_release(lease["id"])

    def test_capacity_shows_how_a_gate_is_counted_now(self):
        self.learn(25000)
        self.learn(2500, makeup="host")
        self.learn(1200, makeup="host", no_zap=True)
        code, res = self.fx("capacity")
        row = res["measured_here"][os.path.basename(self.f.factory)][self.kind]
        self.assertEqual(row["makeup"], "host")
        self.assertAlmostEqual(row["host_mb"], round(250 * self.cfg["safety"], 1))  # the test's machine has no Docker
        self.assertAlmostEqual(row["without_zap"]["host_mb"], round(120 * self.cfg["safety"], 1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
