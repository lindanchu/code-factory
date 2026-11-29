"""Tests for the full ZAP scan in the sandbox VM (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

Since 3.18 security.zap_mode "full" runs ZAP in the sandbox VM's own Docker, against the app on this machine (through
an ssh tunnel that ends on the VM's Docker network, or Lima's own network), with its files copied in and its report
out; the quick scan stays on this machine's Docker; without the VM the full scan runs here, with a note.
"""

import json
import os
import subprocess
import unittest
from unittest import mock

from test_security import FxTestCase, fx, load_json, slurp, write

REPORT = json.dumps({"site": [{"alerts": [{
    "pluginid": "40012", "riskcode": "3", "alert": "Cross Site Scripting (Reflected)", "name": "XSS", "cweid": "79",
    "instances": [{"uri": "http://host.docker.internal:5100/search?q=x", "evidence": "<script>"}]}]}]})


class ZapVmCase(FxTestCase):
    cfg = {"app": {"up": "true"}, "security": {"zap_mode": "full", "required": [], "scanners": {"headers": False}}}

    def setUp(self):
        super().setUp()
        self.vmdir = os.path.join(self.tmp, "vm-zap")
        p = mock.patch.dict(os.environ, {"FACTORY_TEST_ZAP_VM": "1", "STUB_ZAP_REPORT": REPORT})
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(fx, "ZAP_VM_DIR", self.vmdir)
        p.start()
        self.addCleanup(p.stop)
        self.tunnels = []

    def tunnel(self, addr, ports):
        proc = subprocess.Popen(["sleep", "60"], stderr=subprocess.PIPE)
        self.tunnels.append((addr, ports, proc))
        return proc, None

    def scan(self, **patches):
        rdir = os.path.join(self.tmp, "zap")
        defaults = {"zap_vm_bridge": mock.DEFAULT, "zap_vm_tunnel": mock.DEFAULT, "zap_vm_image": mock.DEFAULT}
        with mock.patch.multiple(fx, **defaults) as m:
            m["zap_vm_bridge"].return_value = patches.get("bridge", "172.17.0.1")
            m["zap_vm_tunnel"].side_effect = patches.get("tunnel", self.tunnel)
            m["zap_vm_image"].return_value = patches.get("image", ("sha256:vmimage", None))
            with mock.patch.object(fx, "zap_vm_gateway", return_value=patches.get("gateway")):
                notes = []
                found, err = fx.scan_zap(self.f.ctx(), self.f.job(), "http://127.0.0.1:5100/", rdir, notes)
        return found, err, notes, rdir

    def vm_runs(self):
        return [c["argv"] for c in self.f.calls("vmdocker")]

    def host_runs(self):
        return [c["argv"] for c in self.f.calls("docker") if c["argv"][:1] == ["run"]]


class FullScanInTheVmTest(ZapVmCase):
    def test_it_runs_in_the_vm_against_the_app_here(self):
        found, err, notes, rdir = self.scan()
        self.assertIsNone(err)
        self.assertEqual(self.host_runs(), [])
        argv = self.vm_runs()[0]
        self.assertIn("host.docker.internal:172.17.0.1", argv[argv.index("--add-host") + 1])
        env = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
        no_proxy = [e for e in env if e.startswith("no_proxy=")][0]
        for name in ("127.0.0.1", "host.docker.internal", "172.17.0.1"):
            self.assertIn(name, no_proxy)
        self.assertTrue([e for e in env if e.startswith("NO_PROXY=")])
        self.assertEqual(argv[argv.index("-t") + 1], "http://host.docker.internal:5100/")
        self.assertIn("sha256:vmimage", argv)
        self.assertIn("zap-full-scan.py", argv)
        self.assertTrue(argv[argv.index("-v") + 1].startswith(self.vmdir + "/"))
        self.assertNotIn("--user", argv)  # ZAP's own user in the VM, in a folder open to it
        # the report came out to where the rest of the scan reads it, and the VM's folder went
        self.assertEqual(json.loads(slurp(os.path.join(rdir, "zap.json"))), json.loads(REPORT))
        self.assertTrue(found and found[0]["rule"] == "zap-40012", found)
        self.assertEqual([n for n in os.listdir(self.vmdir)] if os.path.isdir(self.vmdir) else [], [])
        # the tunnel ended on the VM's Docker network, for the app's port, and was closed after
        addr, ports, proc = self.tunnels[0]
        self.assertEqual((addr, ports), ("172.17.0.1", [5100]))
        self.assertIsNotNone(proc.poll())

    def test_without_the_tunnel_lima_s_own_network_is_used(self):
        found, err, notes, rdir = self.scan(tunnel=lambda a, p: (None, "no"), gateway="192.168.5.2")
        argv = self.vm_runs()[0]
        self.assertIn("host.docker.internal:192.168.5.2", argv[argv.index("--add-host") + 1])
        self.assertEqual(self.host_runs(), [])

    def test_the_login_goes_in_a_file_of_the_vm_not_the_command_line(self):
        login = {"web": ("Authorization", "Bearer FAKE_SCAN_TOKEN", None)}
        with mock.patch.object(fx, "scanner_logins", return_value=login):
            found, err, notes, rdir = self.scan()
        argv = self.vm_runs()[0]
        self.assertNotIn("FAKE_SCAN_TOKEN", " ".join(argv))
        self.assertIn("--env-file", argv)
        text = self.f.calls("vmdocker-env")[0]["text"]
        self.assertIn("ZAP_AUTH_HEADER_VALUE=Bearer FAKE_SCAN_TOKEN", text)
        self.assertIn("ZAP_AUTH_HEADER_SITE=host.docker.internal", text)
        self.assertFalse(os.path.exists(argv[argv.index("--env-file") + 1]))  # deleted with the folder

    def test_a_web_plan_goes_into_the_vm(self):
        web = {"web_routes": ["GET /search"], "starts": ["/search"], "total": 3}
        rdir = os.path.join(self.tmp, "zap")
        with mock.patch.multiple(fx, zap_vm_bridge=mock.DEFAULT, zap_vm_tunnel=mock.DEFAULT,
                                 zap_vm_image=mock.DEFAULT) as m:
            m["zap_vm_bridge"].return_value = "172.17.0.1"
            m["zap_vm_tunnel"].side_effect = self.tunnel
            m["zap_vm_image"].return_value = ("sha256:vmimage", None)
            seen = []
            real = fx.zap_vm_put

            def put(wrk, rdir_, names, auth=None):
                real(wrk, rdir_, names, auth)
                seen.append(sorted(os.listdir(wrk)))
            with mock.patch.object(fx, "zap_vm_put", side_effect=put):
                fx.scan_zap(self.f.ctx(), self.f.job(), "http://127.0.0.1:5100/", rdir, [], web=web)
        self.assertIn("zap-plan.yaml", seen[0])
        self.assertIn("host.docker.internal:5100", slurp(os.path.join(rdir, "zap-plan.yaml")))
        argv = self.vm_runs()[0]
        self.assertIn("-autorun", argv)


class FullScanFallsBackHereTest(ZapVmCase):
    def test_no_vm_runs_it_here_with_a_note(self):
        with mock.patch.dict(os.environ, {"STUB_LIMACTL": "none"}):
            found, err, notes, rdir = self.scan()
        self.assertIsNone(err)
        self.assertEqual(self.vm_runs(), [])
        self.assertTrue(self.host_runs())
        self.assertTrue(any("fx sandbox install" in n for n in notes), notes)

    def test_a_vm_that_cannot_reach_the_app(self):
        found, err, notes, rdir = self.scan(tunnel=lambda a, p: (None, "refused"), gateway=None)
        self.assertEqual(self.vm_runs(), [])
        self.assertTrue(self.host_runs())
        self.assertTrue(any("could not reach the app" in n for n in notes), notes)

    def test_an_image_the_vm_cannot_get(self):
        found, err, notes, rdir = self.scan(image=(None, "the sandbox VM could not pull it"))
        self.assertEqual(self.vm_runs(), [])
        self.assertTrue(self.host_runs())
        self.assertTrue(any("could not pull" in n for n in notes), notes)
        self.assertIsNotNone(self.tunnels[0][2].poll())  # its tunnel closed all the same


class QuickScanStaysHereTest(ZapVmCase):
    cfg = {"app": {"up": "true"}, "security": {"zap_mode": "baseline", "required": [], "scanners": {"headers": False}}}

    def test_the_vm_is_never_asked(self):
        with mock.patch.object(fx, "sandbox_up", side_effect=AssertionError("the quick scan never needs the VM")):
            found, err, notes, rdir = self.scan()
        self.assertTrue(self.host_runs())
        self.assertEqual(self.vm_runs(), [])
        self.assertTrue(any("zap-baseline.py" in a for a in self.host_runs()[0]), self.host_runs()[0])


class TunnelCommandTest(FxTestCase):
    def test_the_tunnel_ends_on_the_vm_s_docker_network(self):
        cfg = os.path.join(self.tmp, "ssh.config")
        write(cfg, "Host lima-fx-sandbox\n")
        got = {}

        class Proc:
            stderr = None

            def __init__(self, argv, **kw):
                got["argv"] = argv

            def poll(self):
                return None
        with mock.patch.object(fx, "sandbox_vm_row", return_value={"sshConfigFile": cfg, "hostname": "lima-fx-sandbox"}), \
                mock.patch.object(fx.subprocess, "Popen", Proc), \
                mock.patch.object(fx, "vm_run", return_value=subprocess.CompletedProcess([], 0, b"")):
            proc, why = fx.zap_vm_tunnel("172.17.0.1", [5100, 5101])
        self.assertIsNone(why)
        argv = got["argv"]
        self.assertEqual(argv[:3], ["ssh", "-F", cfg])
        self.assertIn("ExitOnForwardFailure=yes", argv)
        self.assertIn("172.17.0.1:5100:127.0.0.1:5100", argv)
        self.assertIn("172.17.0.1:5101:127.0.0.1:5101", argv)
        self.assertEqual(argv[-1], "lima-fx-sandbox")


class CapacityTest(FxTestCase):
    def test_a_gate_whose_scan_ran_in_the_vm_is_counted_without_the_old_scans(self):
        cfg = fx.ledger_settings()
        kind = fx.GATE_APP
        fx.cost_learn(self.f.factory, kind, {"docker_mb": 20000, "host_mb": 100, "cpu": 2}, 600)
        need, _ = fx.cost_expected(cfg, self.f.factory, kind)
        self.assertGreaterEqual(need["docker_mb"], 20000)
        fx.cost_learn(self.f.factory, kind, {"docker_mb": 1500, "host_mb": 100, "cpu": 2}, 600, zap_vm=True)
        need, _ = fx.cost_expected(cfg, self.f.factory, kind)
        self.assertLess(need["docker_mb"], 20000)
        self.assertAlmostEqual(need["docker_mb"], 1500 * cfg["safety"])
        fx.cost_learn(self.f.factory, kind, {"docker_mb": 18000, "host_mb": 100, "cpu": 2}, 600)  # back here: all count
        need, _ = fx.cost_expected(cfg, self.f.factory, kind)
        self.assertGreaterEqual(need["docker_mb"], 20000)

    def test_the_step_s_place_is_marked(self):
        lease = {"kind": fx.GATE_APP, "id": "lease-1"}

        class Place:
            pass
        place = Place()
        place.lease = lease
        fx._PLACES.append(place)
        self.addCleanup(fx._PLACES.remove, place)
        vmdir = os.path.join(self.tmp, "vm-zap")
        with mock.patch.dict(os.environ, {"FACTORY_TEST_ZAP_VM": "1"}), mock.patch.object(fx, "ZAP_VM_DIR", vmdir), \
                mock.patch.multiple(fx, zap_vm_bridge=mock.DEFAULT, zap_vm_tunnel=mock.DEFAULT,
                                    zap_vm_image=mock.DEFAULT) as m:
            m["zap_vm_bridge"].return_value = "172.17.0.1"
            m["zap_vm_tunnel"].return_value = (None, "x")
            m["zap_vm_image"].return_value = ("sha256:vmimage", None)
            path = os.path.join(self.f.factory, "factory.json")
            c = load_json(path)
            c["security"] = {"zap_mode": "full"}
            write(path, json.dumps(c))
            with mock.patch.object(fx, "zap_vm_gateway", return_value="192.168.5.2"):
                fx.scan_zap(self.f.ctx(), self.f.job(), "http://127.0.0.1:5100/", os.path.join(self.tmp, "z"), [])
        self.assertTrue(lease.get("zap_vm"))


@unittest.skipUnless(os.environ.get("FX_SANDBOX_REAL") == "1",
                     "the real sandbox VM: FX_SANDBOX_REAL=1 after fx sandbox install")
class RealTunnelTest(unittest.TestCase):
    """The tunnel in the real VM: an app on this machine's 127.0.0.1 only is reached from a container of the VM's
    Docker at host.docker.internal, through the VM's Docker network."""

    def test_a_container_of_the_vm_reaches_an_app_listening_on_127_0_0_1_here(self):
        import http.server
        import threading
        srv = http.server.HTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]
        ok, why = fx.sandbox_up()
        self.assertTrue(ok, why)
        addr = fx.zap_vm_bridge()
        self.assertTrue(addr)
        proc, why = fx.zap_vm_tunnel(addr, [port])
        self.addCleanup(fx.zap_vm_tunnel_close, proc)
        self.assertIsNotNone(proc, why)
        p = fx.vm_run(["sudo", "docker", "run", "--rm", "--add-host", "host.docker.internal:%s" % addr, "alpine:3.20",
                       "wget", "-q", "-O", "-", "http://host.docker.internal:%d/" % port], timeout=300)
        self.assertEqual(p.returncode, 0, fx.vm_text(p))


if __name__ == "__main__":
    unittest.main()
