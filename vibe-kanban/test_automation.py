import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import uuid4

HERE = Path(__file__).parent


class LaunchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="vibe test ")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.workspace = str(root / "workspace")
        store = root / "store"
        (store / "tickets").mkdir(parents=True)
        self.ticket = store / "tickets" / "t.json"
        self.cli = store / "bin" / "vibectl.py"
        self.main = root / "main.py"
        bundle = (HERE / "extension.js").read_text().splitlines()[0]
        files = json.loads(bundle.removeprefix("const AUTOMATION_FILES = ").removesuffix(";"))
        for name in ("main.py", "vibectl.py", "vibestore.py"):
            self.assertEqual(files[name], (HERE / "automation" / name).read_text())
            (root / name).write_text(files[name])
        config = {"store_dir": str(store), "working_dir": self.workspace}
        (root / "config.json").write_text(json.dumps(config))
        self.launches = launches = {}

        class Agent(BaseHTTPRequestHandler):
            def send(self, data):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path != "/api/conversations":
                    self.send({})
                    return
                cid = body.get("conversation_id") or str(uuid4())
                launches[cid] = body
                self.send({"id": cid})

            def do_GET(self):
                cid = self.path.split("?")[0].split("/")[-1]
                if self.path == "/api/settings":
                    self.send({"agent_settings": {}})
                else:
                    self.send({"execution_status": "finished", "tags": launches[cid]["tags"]})

            def do_PATCH(self):
                self.send({})

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Agent)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(root), "SESSION_API_KEY": "test",
            "AGENT_SERVER_URL": f"http://127.0.0.1:{server.server_port}",
        }

    def manager(self, count, **env):
        self.ticket.write_text(json.dumps({
            "id": "t", "status": "pending", "entries": [{"author": "user", "body": "task"}] * count,
        }))
        subprocess.run([sys.executable, self.main], env={**self.env, **env}, check=True)
        return self.launches[next(reversed(self.launches))]

    def test_manager_worker_and_manual_launches(self):
        name = "Manager's $(example) " + "🎫" * 300
        first = self.manager(1, AUTOMATION_RUN_ID="run", AUTOMATION_ID="id", AUTOMATION_NAME=name)
        origin = {
            "automationtrigger": "automation", "automationrunid": "run",
            "automationid": "id", "automationname": name[:256],
        }
        self.assertEqual(first["tags"], {"workspace": self.workspace, "viberole": "manager", **origin})
        prompt = first["initial_message"]["content"][0]["text"]
        self.assertNotIn("$(example)", prompt)
        dispatch = re.search(r"Start worker: `(.* dispatch) --ticket", prompt).group(1)

        self.manager(2, AUTOMATION_RUN_ID="later")
        subprocess.run([*shlex.split(dispatch), "--prompt", "work"], env=self.env, check=True)
        worker_id = next(reversed(self.launches))
        normal = {"workspace": self.workspace, "viberole": "worker"}
        self.assertEqual(self.launches[worker_id]["tags"], {**normal, **origin})
        subprocess.run([self.cli, "followup", worker_id, "--prompt", "more"], env=self.env, check=True)
        self.assertEqual(len(self.launches), 3)
        subprocess.run([self.cli, "dispatch", "--prompt", "manual"], env=self.env, check=True)
        self.assertEqual(self.launches[next(reversed(self.launches))]["tags"], normal)
