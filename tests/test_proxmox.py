"""The built executable with the Proxmox backend, a fake Proxmox API and a stand-in for ssh."""

import http.server
import json
import os
import re
import signal
import socket
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

HERE = Path(__file__).resolve().parent
BINARY = Path(os.environ.get("BOAT_POOL_BIN", HERE.parent / "build/boat-pool")).resolve()
BACKEND = HERE.parent / "backends/boat-pool-proxmox"
TOKEN = "pool@pve!boat-pool=SECRET"


class FakeProxmox(http.server.BaseHTTPRequestHandler):
    def reply(self, data, status=200, reason=None):
        body = json.dumps({"data": data}).encode()
        self.send_response(status, reason)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_call(self):
        root = self.server.root
        url = urlsplit(self.path)
        path = unquote(url.path).removeprefix("/api2/json")
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        params = dict(parse_qsl(url.query) + parse_qsl(body))
        if self.headers["Authorization"] != "PVEAPIToken=" + TOKEN:
            return self.reply(None, 401, "no such token")
        if self.command != "GET":
            self.server.calls.append((self.command, path, params))
        if path == "/cluster/nextid":
            return self.reply(str(max(int(p.name) for p in root.iterdir() if p.name.isdigit()) + 1))
        if path == "/pools":
            boxes = {p.parent.name: json.loads(p.read_text()) for p in root.glob("*/vm.json")}
            return self.reply([{"poolid": params["poolid"], "members": [
                {"vmid": int(i), "type": "qemu", "status": b["status"]}
                for i, b in boxes.items() if b.get("pool") == params["poolid"]]}])
        if path.startswith("/nodes/pve/tasks/"):
            return self.reply({"status": "stopped", "exitstatus": "OK"})
        vmid, action = re.fullmatch(r"/nodes/pve/qemu/(\d+)/?(.*)", path).groups()
        file = root / vmid / "vm.json"
        if not file.exists():
            return self.reply(None, 500, f"Configuration file 'nodes/pve/qemu-server/{vmid}.conf' does not exist")
        box = json.loads(file.read_text())
        if action == "config" and self.command == "GET":
            return self.reply(box["config"])
        if action == "agent/network-get-interfaces":
            return self.reply({"result": [
                {"hardware-address": "02:42:00:00:00:01", "ip-addresses": [{"ip-address-type": "ipv4", "ip-address": "172.17.0.1"}]},
                {"hardware-address": "bc:24:11:00:00:01", "ip-addresses": [{"ip-address-type": "ipv4", "ip-address": f"10.0.0.{vmid}"}]}]})
        if action == "config":
            box["config"].update(params)
        elif action == "clone":
            assert box["config"]["template"] == 1
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            file = root / params["newid"] / "vm.json"
            (file.parent / ".local/bin").mkdir(parents=True)
            (file.parent / ".local/bin/t3").symlink_to(HERE / "bin/worker-t3")
            box = {"status": "stopped", "pool": params["pool"], "port": port, "config": {
                "net0": "virtio=BC:24:11:00:00:01,bridge=vmbr0", "description": params["description"] + "\n"}}
        elif action == "status/start":
            box["status"] = "running"
        elif action in ("status/shutdown", "status/stop"):
            kill_server(file.parent)
            box["status"] = "stopped"
        elif self.command == "DELETE":
            assert box["status"] == "stopped"
            file.unlink()
            return self.reply("UPID:pve:1")
        file.write_text(json.dumps(box))
        self.reply("UPID:pve:1")

    do_GET = do_POST = do_PUT = do_DELETE = handle_call

    def log_message(self, *args):
        pass


def kill_server(vm):
    for pid in vm.glob(".boat-pool/*/t3.pid"):
        try:
            os.killpg(int(pid.read_text()), signal.SIGKILL)
        except ProcessLookupError:
            pass


class ProxmoxTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name, "vms")
        self.home = Path(tmp.name, "home")
        self.home.mkdir()
        (self.root / "9000").mkdir(parents=True)
        (self.root / "9000/vm.json").write_text(json.dumps({"status": "stopped", "config": {"template": 1}}))
        self.addCleanup(lambda: [kill_server(vm) for vm in self.root.iterdir() if vm.is_dir()])
        self.api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeProxmox)
        self.api.root, self.api.calls = self.root, []
        threading.Thread(target=self.api.serve_forever, daemon=True).start()
        self.addCleanup(self.api.server_close)
        self.addCleanup(self.api.shutdown)
        self.env = {"PATH": f"{HERE / 'pve-bin'}:{HERE / 'bin'}:{os.environ['PATH']}", "HOME": str(self.home),
                    "FAKE_ROOT": str(self.root), "GIT_CONFIG_NOSYSTEM": "1"}
        self.cli("init", "--backend", str(BACKEND), "--template", "9000", "--environment", "small")
        settings = self.home / ".config/boat-pool/proxmox.json"
        settings.write_text(json.dumps({
            "url": f"http://127.0.0.1:{self.api.server_port}", "node": "pve", "token": TOKEN, "pool": "workers",
            "user": "agent", "environments": {"small": {"cores": 2, "memory": 4096}}}))
        settings.chmod(0o600)

    def cli(self, *args, code=0):
        result = subprocess.run([BINARY, *args], env=self.env, capture_output=True, text=True, timeout=100)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertNotIn("SECRET", result.stdout + result.stderr)
        return json.loads(result.stdout) if result.stdout else result.stderr

    def scratch(self):
        job = self.cli("start", "@scratch", "-", "codex")["jobs"][0]
        self.addCleanup(self.stop_tunnel, job["job"])
        return job

    def stop_tunnel(self, name):
        pid = json.loads((self.home / f".local/state/boat-pool/jobs/{name}/job.json").read_text())["tunnel_pid"]
        if pid:
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def edit_vm(self, job, **config):
        path = self.root / job["sandbox"] / "vm.json"
        box = json.loads(path.read_text())
        box["config"].update(config)
        path.write_text(json.dumps(box))

    def called(self, method, suffix):
        return [params for m, path, params in self.api.calls if m == method and path.endswith(suffix)]

    def test_life_cycle(self):
        job = self.scratch()
        self.assertEqual((job["phase"], job["sandbox"], job["backend"]), ("ready", "9001", str(BACKEND)))
        clone = self.called("POST", "/9000/clone")[0]
        self.assertEqual((clone["name"], clone["pool"]), (job["job"], "workers"))
        self.assertEqual(json.loads(clone["description"]), {"pool": job["pool"], "job": job["job"]})
        self.assertEqual(self.called("PUT", "/9001/config"), [{"cores": "2", "memory": "4096"}])
        shown = self.cli("status")["jobs"][0]
        self.assertEqual((shown["sandbox_state"], shown["tunnel"], shown["linked"]), ("ready", True, True))

        Path(job["checkout"], "it's here.txt").write_text("hello\n")
        patch = Path(self.cli("collect", job["job"])["patch"])
        self.assertIn("it's here.txt", patch.read_text())
        self.assertEqual(self.cli("close", job["job"])["result"], "deleted")
        self.assertFalse((self.root / "9001/vm.json").exists())
        self.assertTrue((self.root / "9000/vm.json").exists())

    def test_pause_and_resume_keep_the_files(self):
        job = self.scratch()
        Path(job["checkout"], "work").write_text("work\n")
        record = self.home / f".local/state/boat-pool/jobs/{job['job']}/job.json"
        record.write_text(json.dumps({**json.loads(record.read_text()), "active": "2020-01-01T00:00:00Z"}))
        self.assertEqual(self.cli("sweep")["swept"], [{"job": job["job"], "action": "pausing"}])
        self.assertEqual(self.called("POST", "/9001/status/shutdown"), [{"timeout": "90", "forceStop": "1"}])
        again = self.cli("reconnect", job["job"])
        self.assertEqual((again["phase"], again["environment"]), ("ready", job["environment"]))
        self.assertIn("work", Path(self.cli("collect", job["job"])["patch"]).read_text())

    def test_vm_with_other_labels_is_never_deleted(self):
        job = self.scratch()
        self.cli("collect", job["job"])
        self.edit_vm(job, description="my own notes")
        self.assertIn("ownership", self.cli("close", job["job"], code=1))
        self.assertEqual([c for c in self.api.calls if c[0] == "DELETE"], [])
        self.edit_vm(job, description="42")
        self.assertNotEqual(self.scratch()["sandbox"], job["sandbox"])

    def test_missing_vm_is_cleaned_up_but_an_api_error_is_not(self):
        job = self.scratch()
        self.cli("collect", job["job"])
        settings = self.home / ".config/boat-pool/proxmox.json"
        good = settings.read_text()
        settings.write_text(good.replace("SECRET", "revoked"))
        self.assertIn("no such token", self.cli("close", job["job"], code=1))
        settings.write_text(good)
        kill_server(self.root / job["sandbox"])
        (self.root / job["sandbox"] / "vm.json").unlink()
        self.assertEqual(self.cli("close", job["job"])["result"], "already gone")

    def test_open_jobs_keep_their_backend(self):
        job = self.scratch()
        self.cli("init", "--template", "bx_base", "--environment", "work", "--force")
        self.assertEqual(self.cli("status")["jobs"][0]["sandbox_state"], "ready")
        self.cli("collect", job["job"])
        self.assertEqual(self.cli("close", job["job"])["result"], "deleted")

    def test_template_needs_no_refresh(self):
        self.assertEqual(self.cli("maintain")["result"], "fresh")
        self.assertEqual(self.api.calls, [])


if __name__ == "__main__":
    unittest.main()
