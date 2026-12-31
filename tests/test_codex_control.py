"""Exercise the shipped CLI across a real Unix WebSocket boundary."""

import base64
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
# Launches must never start a real background usage refresh.
os.environ["JAMSESSION_USAGE_REFRESH"] = "0"



class Peer(socketserver.BaseRequestHandler):
    def handle(self):
        stream = self.request.makefile("rb")
        try:
            headers = {}
            stream.readline()
            while True:
                line = stream.readline().strip()
                if not line:
                    break
                key, value = line.decode().split(":", 1)
                headers[key.lower()] = value.strip()
            accept = base64.b64encode(hashlib.sha1(
                (headers["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
            ).digest()).decode()
            self.request.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                                  "Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + "\r\n\r\n").encode())
            while True:
                frame = stream.read(2)
                if not frame:
                    return
                first, second = frame
                assert first == 0x81 and second & 0x80
                length = second & 127
                if length == 126:
                    length = struct.unpack("!H", stream.read(2))[0]
                elif length == 127:
                    length = struct.unpack("!Q", stream.read(8))[0]
                mask = stream.read(4)
                body = stream.read(length)
                msg = json.loads(bytes(value ^ mask[index % 4] for index, value in enumerate(body)))
                if "id" not in msg:
                    continue
                self.server.calls.append(msg)
                method = msg["method"]
                params = msg.get("params", {})
                response = {"id": msg["id"]}
                if method == "initialize":
                    response["result"] = {}
                elif method == "thread/read":
                    if self.server.scenario == "busy":
                        self.server.save(params["threadId"])
                    response["result"] = {"thread": {"id": params["threadId"], "path": self.server.rollout,
                        "status": {"type": "notLoaded" if self.server.scenario in ("busy", "cold") else
                                   "active" if self.server.scenario == "active" else "idle"}}}
                elif method == "thread/list":
                    if self.server.scenario == "denied" or (params.get("cursor") and self.server.list_error_page):
                        response["error"] = {"code": -32600, "message": "denied by managed policy"}
                    else:
                        page = 1 if params.get("cursor") else 0
                        response["result"] = self.server.list_pages[page]
                elif method == "thread/resume":
                    if self.server.scenario == "busy":
                        response["error"] = {"code": -32600, "message": "thread fixture already has an active writer"}
                    else:
                        response["result"] = {"thread": {"id": "fixture", "status": {
                            "type": "active" if self.server.scenario == "active" else "idle",
                        }}, "model": "saved-model", "cwd": self.server.saved["cwd"],
                            "approvalPolicy": "on-request", "approvalsReviewer": "guardian_subagent",
                            "sandbox": {"type": "readOnly", "networkAccess": False}, "reasoningEffort": "high"}
                        if params.get("sandbox") == "workspace-write":
                            response["result"]["sandbox"] = {
                                "type": "workspaceWrite", "writableRoots": params["config"]["sandbox_workspace_write.writable_roots"],
                                "networkAccess": params["config"]["sandbox_workspace_write.network_access"],
                                "excludeTmpdirEnvVar": params["config"]["sandbox_workspace_write.exclude_tmpdir_env_var"],
                                "excludeSlashTmp": params["config"]["sandbox_workspace_write.exclude_slash_tmp"],
                            }
                        response["result"].update(self.server.resume_overrides)
                elif method == "thread/settings/update":
                    response["result"] = {}
                elif method == "thread/queue/add":
                    if self.server.scenario == "lost_ack":
                        return
                    if self.server.scenario == "denied":
                        response["error"] = {"code": -32600, "message": "denied by managed policy"}
                    else:
                        response["result"] = {"queuedSubmission": {"id": "q1", "input": params["input"]}}
                elif method == "turn/start":
                    if self.server.scenario == "lost_ack":
                        return
                    elif self.server.scenario == "denied":
                        response["error"] = {"code": -32600, "message": "denied by managed policy"}
                    else:
                        response["result"] = {"turn": {"id": "t1", "status": "inProgress"}}
                else:
                    response["error"] = {"code": -32601, "message": "unexpected method"}
                delay = self.server.method_delays.get(method)
                if delay:
                    time.sleep(delay)
                self.send(response)
                if method == "turn/start" and "error" not in response:
                    if self.server.scenario == "accepted_disconnect":
                        return
                    if self.server.scenario == "stalled":
                        continue
                    if self.server.stream_events is not None:
                        for ev in self.server.stream_events:
                            if ev == "WAIT_GATE":
                                self.server.stream_gate.wait(timeout=5)
                            else:
                                self.send(ev)
                    else:
                        self.send({"method": "item/completed", "params": {
                            "threadId": "fixture", "turnId": "t1", "item": {
                                "type": "agentMessage", "phase": "final_answer", "text": "CONTROL_RESULT",
                            },
                        }})
                    self.send({"method": "turn/completed", "params": {
                        "threadId": "fixture", "turn": self.server.final_turn,
                    }})
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            stream.close()

    def send(self, message):
        payload = json.dumps(message).encode()
        if len(payload) < 126:
            header = bytes([0x81, len(payload)])
        elif len(payload) <= 65535:
            header = b"\x81\x7e" + struct.pack("!H", len(payload))
        else:
            header = b"\x81\x7f" + struct.pack("!Q", len(payload))
        self.request.sendall(header + payload)


class Fixture(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path, scenario="idle"):
        self.calls = []
        self.scenario = scenario
        self.resume_overrides = {}
        self.method_delays = {}
        self.stream_events = None
        self.final_turn = {"id": "t1", "status": "completed"}
        self.stream_gate = threading.Event()
        self.list_pages = [{"data": [], "nextCursor": None}]
        self.list_error_page = None
        self.rollout = str(Path(path).with_suffix(".jsonl"))
        self.saved = {"cwd": str(Path(path).parent), "model": "saved-model", "reasoning_effort": "high",
                      "approval_policy": "on-request", "approvals_reviewer": "guardian_subagent",
                      "permission_profile": {"type": "managed", "network": "restricted", "file_system": {
                          "type": "restricted", "entries": [{"path": {"type": "special", "value": {"kind": "root"}}, "access": "read"}]}}}
        self.save()
        super().__init__(path, Peer)
        self.worker = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        self.worker.start()

    def save(self, session="fixture"):
        Path(self.rollout).write_text(json.dumps({"type": "session_meta", "payload": {"id": session}}) + "\n" +
                                     json.dumps({"type": "event_msg", "payload": {"type": "thread_settings_applied",
                                         "thread_id": session, "thread_settings": self.saved}}) + "\n")

    def close(self):
        self.shutdown()
        self.server_close()
        self.worker.join()


class ControlTests(unittest.TestCase):
    def setUp(self):
        # Published endpoint suffix must also fit macOS's Unix socket path limit.
        self.temp = tempfile.TemporaryDirectory(prefix="jc-", dir="/tmp")
        self.path = Path(self.temp.name)
        self.peer = Fixture(str(self.path / "control.sock"))
        binary = self.path / "codex"
        binary.write_text("#!" + sys.executable + "\nimport os,json,sys\nfrom pathlib import Path\n"
                          "with open(os.environ['FAKE_LOG'],'a') as f: f.write(json.dumps(sys.argv[1:])+'\\n')\n"
                          "assert 'JAMSESSION_STREAM' not in os.environ and 'JAMSESSION_STREAM_CLI' not in os.environ\n"
                          "if sys.argv[1:4]==['app-server','daemon','version']:\n"
                          " if os.environ.get('FAKE_VERSION_FAILS') and not Path(os.environ['FAKE_DAEMON_MARKER']).exists(): print('Error: failed to connect',file=sys.stderr);sys.exit(1)\n"
                          " print(json.dumps({'status':'running' if Path(os.environ['FAKE_DAEMON_MARKER']).exists() else 'stopped','socketPath':os.environ['FAKE_DAEMON_SOCKET']}));sys.exit(0)\n"
                          "if sys.argv[1:4]==['app-server','daemon','start']:\n"
                          " Path(os.environ['FAKE_DAEMON_MARKER']).touch();sys.exit(0)\n"
                          "if sys.argv[1]=='--profile': del sys.argv[1:3]\n"
                          "if sys.argv[1]=='exec':\n"
                          " mode=os.environ.get('FAKE_RESUME_MODE','denied')\n"
                          " if mode=='stalled':\n"
                          "  import signal\n"
                          "  event={'thread_id':'native-fixture','type':'thread.started'} if os.environ.get('FAKE_REVERSE_EVENT') else {'type':'thread.started','thread_id':'native-fixture'}\n"
                          "  print(json.dumps(event),flush=True)\n"
                          "  print(json.dumps({'type':'turn.started'}),flush=True)\n"
                          "  signal.pause()\n"
                          " if mode=='after_input': print(json.dumps({'type':'thread.started','thread_id':'fixture'}))\n"
                          " print('Error: thread/resume: thread/resume failed: thread fixture already has an active writer (code -32600)' if mode in ('busy','after_input') else 'Error: denied by managed policy',file=sys.stderr);sys.exit(1)\n"
                          "print('CODEX_QUEUED')\nsys.exit(int(os.environ.get('FAKE_EXIT','0')))\n")
        binary.chmod(0o755)
        self.env = dict(os.environ, HOME=str(self.path), CODEX_HOME=str(self.path / ".codex"),
                        JAMSESSION_CONFIG="/dev/null", JAMSESSION_CODEX_BIN=str(binary),
                        JAMSESSION_CWD=str(self.path), JAMSESSION_CODEX_CONTROL_SOCKET=str(self.path / "control.sock"),
                        JAMSESSION_PYTHON_BIN=sys.executable, JAMSESSION_CODEX_SANDBOX="on",
                        FAKE_LOG=str(self.path / "cli-calls"))
        for key in ("JAMSESSION_HOME", "JAMSESSION_ADAPTER_DIR", "JAMSESSION_PROMPT_LITERAL",
                    "JAMSESSION_STREAM", "JAMSESSION_STREAM_CLI", "JAMSESSION_CODEX_CONTROL_TIMEOUT"):
            self.env.pop(key, None)

    def tearDown(self):
        self.peer.close()
        self.temp.cleanup()

    def cli(self, *args):
        return subprocess.run([str(ROOT / "jamsession"), *args], env=self.env,
                              capture_output=True, text=True, timeout=10)

    def methods(self):
        return [call["method"] for call in self.peer.calls if call["method"] != "initialize"]

    def interrupted_run(self, session, stop_signal):
        process = subprocess.Popen(
            [str(ROOT / "jamsession"), "run", "codex", session, "default", "default", "read", "test"],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=True,
        )
        try:
            with self.assertRaises(subprocess.TimeoutExpired) as pending:
                process.communicate(timeout=2)
            captured = pending.exception.stderr or b""
            if isinstance(captured, bytes):
                captured = captured.decode()
            # Assert before cancellation: shutdown-time flushing is too late.
            self.assertIn("session: " + ("native-fixture" if session == "new" else session), captured)
            if session != "new":
                self.assertIn("turn: t1", captured)
            os.killpg(process.pid, stop_signal)
            output = process.communicate(timeout=5)
            self.assertNotEqual(process.returncode, 0, output)
            return output
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()

    def test_control_identity_survives_caller_timeout_and_cancellation(self):
        self.peer.scenario = "stalled"
        for stop_signal in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(stop_signal=stop_signal):
                self.peer.calls.clear()
                _, stderr = self.interrupted_run("fixture", stop_signal)
                self.assertIn("session: fixture\nturn: t1\n", stderr)
                self.assertIn("delivery: started", stderr)
                self.assertNotIn("CONTROL_RESULT", stderr)
                self.assertEqual(self.methods(), ["thread/read", "thread/resume", "turn/start"])

    def test_fresh_native_identity_streams_without_inventing_turn_id(self):
        self.env["FAKE_RESUME_MODE"] = "stalled"
        for stop_signal in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(stop_signal=stop_signal):
                _, stderr = self.interrupted_run("new", stop_signal)
                self.assertIn("session: native-fixture", stderr)
                self.assertNotIn("turn:", stderr)
                self.assertEqual(self.peer.calls, [])

    def test_fresh_native_identity_accepts_reordered_fields(self):
        self.env.update(FAKE_RESUME_MODE="stalled", FAKE_REVERSE_EVENT="1")
        _, stderr = self.interrupted_run("new", signal.SIGTERM)
        self.assertIn("session: native-fixture", stderr)
        self.assertNotIn("turn:", stderr)

    def test_preinput_denial_has_no_accepted_identity(self):
        self.peer.scenario = "denied"
        result = self.cli("run", "codex", "fixture", "default", "default", "read", "test")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn("turn:", result.stderr)
        self.assertNotIn("delivery: started", result.stderr)
        self.assertNotIn("thread/queue/add", self.methods())

    def test_accepted_disconnect_preserves_identity_without_fallback(self):
        self.peer.scenario = "accepted_disconnect"
        result = self.cli("run", "codex", "fixture", "default", "default", "read", "test")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("session: fixture\nturn: t1\n", result.stderr)
        self.assertIn("delivery: started", result.stderr)
        self.assertIn("No fallback or retry was attempted", result.stderr)
        self.assertEqual(self.methods(), ["thread/read", "thread/resume", "turn/start"])
        self.assertFalse((self.path / "cli-calls").exists())

    def test_list_uses_native_pagination_and_includes_exec_without_resuming(self):
        self.peer.list_pages = [
            {"data": [{"id": "one", "status": {"type": "active"}}], "nextCursor": "next"},
            {"data": [{"id": "two", "status": {"type": "notLoaded"}},
                      {"id": "three", "status": {"type": "idle"}}], "nextCursor": None},
        ]
        result = self.cli("list", "codex", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "one\tactive\ntwo\tnotLoaded\n")
        self.assertEqual(self.methods(), ["thread/list", "thread/list"])
        first, second = [call["params"] for call in self.peer.calls if call["method"] == "thread/list"]
        self.assertEqual(first["cwd"], str(self.path))
        self.assertEqual(first["sortKey"], "updated_at")
        self.assertEqual(first["sortDirection"], "desc")
        self.assertIn("exec", first["sourceKinds"])
        self.assertEqual(second["cursor"], "next")
        self.assertIn("controller", result.stderr)
        self.assertFalse((self.path / "cli-calls").exists())

    def test_empty_list_and_native_rejection_remain_distinct(self):
        result = self.cli("list", "codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.peer.scenario = "denied"
        rejected = self.cli("list", "codex")
        self.assertEqual(rejected.returncode, 2, rejected.stderr)
        self.assertIn("denied by managed policy", rejected.stderr)
        self.assertNotIn("turn/start", self.methods())

    def test_list_invalid_count_never_connects(self):
        for count in ("0", "-1", "bad"):
            self.assertEqual(self.cli("list", "codex", count).returncode, 2)
        self.assertEqual(self.peer.calls, [])

    def test_repeated_list_cursor_fails_instead_of_looping(self):
        self.peer.list_pages = [{"data": [], "nextCursor": "same"},
                                {"data": [], "nextCursor": "same"}]
        result = self.cli("list", "codex")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("results are incomplete", result.stderr)
        self.assertEqual(self.methods(), ["thread/list", "thread/list"])

    def test_list_deduplicates_and_does_not_print_partial_results_on_error(self):
        self.peer.list_pages = [
            {"data": [{"id": "one", "status": {"type": "idle"}}], "nextCursor": "next"},
            {"data": [{"id": "one", "status": {"type": "idle"}},
                      {"id": "two", "status": {"type": "active"}}], "nextCursor": None},
        ]
        result = self.cli("list", "codex", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "one\tidle\ntwo\tactive\n")
        self.peer.list_error_page = True
        result = self.cli("list", "codex", "2")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("Session discovery failed", result.stderr)
        self.assertNotIn("before resending", result.stderr)

    def test_message_rejoins_owner_and_sends_once_without_execution_overrides(self):
        text = 'literal $text "quotes"\n' + "x" * 70000 + "\n\n"
        result = self.cli("message", "codex", "fixture", text)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.methods(), ["thread/read", "turn/start"])
        self.assertEqual(self.peer.calls[-1]["params"]["input"][0]["text"], text)
        self.assertEqual(set(self.peer.calls[-1]["params"]), {"threadId", "input"})
        self.assertIn("delivery: started", result.stderr)
        self.assertIn("native turn accepted, completion unconfirmed", result.stderr)
        self.assertFalse((self.path / "cli-calls").exists())

    def test_steer_uses_native_turn_input_not_queue_or_kill(self):
        self.peer.scenario = "active"
        result = self.cli("codex", "fixture", "steer", "change direction")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.methods(), ["thread/read", "turn/start"])
        self.assertEqual(set(self.peer.calls[-1]["params"]), {"threadId", "input"})

    def test_idle_steer_uses_the_same_native_operation(self):
        self.assertEqual(self.cli("steer", "codex", "fixture", "start work").returncode, 0)
        self.assertEqual(self.methods(), ["thread/read", "turn/start"])

    def test_foreign_writer_keeps_its_native_queue_and_exit_status(self):
        self.peer.scenario = "busy"
        self.env["FAKE_EXIT"] = "7"
        result = self.cli("message", "codex", "fixture", "hello")
        self.assertEqual(result.returncode, 7)
        self.assertEqual(self.methods(), ["thread/read", "thread/resume"])
        self.assertEqual(json.loads((self.path / "cli-calls").read_text()),
                         ["queue", "--thread", "fixture", "--message", "hello"])

    def test_foreign_writer_steer_falls_back_to_the_native_queue_and_says_so(self):
        self.peer.scenario = "busy"
        result = self.cli("steer", "codex", "fixture", "redirect")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("steer unavailable", result.stderr)
        self.assertIn("delivery: queued; execution unconfirmed", result.stderr)
        self.assertNotIn("turn/start", self.methods())
        self.assertEqual(json.loads((self.path / "cli-calls").read_text()),
                         ["queue", "--thread", "fixture", "--message", "redirect"])

    def test_denial_does_not_trigger_queue_or_resume_fallback(self):
        self.peer.scenario = "denied"
        result = self.cli("message", "codex", "fixture", "hello")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.methods(), ["thread/read", "turn/start"])
        self.assertFalse((self.path / "cli-calls").exists())

    def test_uncertain_acceptance_is_not_retried(self):
        self.peer.scenario = "lost_ack"
        self.assertNotEqual(self.cli("message", "codex", "fixture", "hello").returncode, 0)
        self.assertEqual(self.methods(), ["thread/read", "turn/start"])
        self.assertFalse((self.path / "cli-calls").exists())

    def test_control_resume_honors_read_and_returns_its_own_turn_result(self):
        result = self.cli("run", "codex", "fixture", "model", "high", "read", "continue")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "CONTROL_RESULT")
        params = self.peer.calls[-1]["params"]
        self.assertEqual(params["model"], "model")
        self.assertEqual(params["effort"], "high")
        self.assertEqual(params["sandboxPolicy"], {"type": "readOnly"})
        self.assertFalse((self.path / "cli-calls").exists())

    def test_resume_applies_explicit_settings_without_disabling_approval_policy(self):
        result = self.cli("run", "codex", "fixture", "model", "high", "read", "continue")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.methods(), ["thread/read", "thread/resume", "turn/start"])
        params = self.peer.calls[-1]["params"]
        self.assertEqual(params["sandboxPolicy"], {"type": "readOnly"})
        self.assertNotIn("approvalPolicy", params)
        self.assertNotIn("approvalsReviewer", params)

    def test_edit_resume_preserves_saved_permission_policy(self):
        result = self.cli("run", "codex", "fixture", "model", "high", "edit", "continue")
        self.assertEqual(result.returncode, 0, result.stderr)
        params = self.peer.calls[-1]["params"]
        self.assertNotIn("sandboxPolicy", params)
        self.assertNotIn("approvalPolicy", params)
        self.assertNotIn("approvalsReviewer", params)

    def test_cold_full_access_edit_resume_restores_saved_permissions(self):
        self.peer.scenario = "cold"
        self.peer.saved['permission_profile'] = {'type': 'disabled'}
        self.peer.saved['approval_policy'] = 'never'
        self.peer.save('fixture')
        self.peer.resume_overrides['sandbox'] = {'type': 'dangerFullAccess'}
        self.peer.resume_overrides['approvalPolicy'] = 'never'
        result = self.cli("run", "codex", "fixture", "model", "high", "edit", "continue")
        self.assertEqual(result.returncode, 0, result.stderr)
        resume = next(call['params'] for call in self.peer.calls if call['method'] == 'thread/resume')
        self.assertEqual(resume['sandbox'], 'danger-full-access')
        self.assertEqual(resume['approvalPolicy'], 'never')
        self.assertNotIn('sandboxPolicy', self.peer.calls[-1]['params'])

    def test_explicit_profile_selects_native_resume_before_connecting(self):
        (self.path / '.codex').mkdir(exist_ok=True)
        (self.path / '.codex/automation.config.toml').write_text('sandbox_mode="danger-full-access"\n')
        self.env['JAMSESSION_CODEX_PROFILE'] = 'automation'
        result = self.cli('run', 'codex', 'fixture', 'model', 'high', 'edit', 'continue')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.peer.calls, [])
        calls = [json.loads(line) for line in (self.path / 'cli-calls').read_text().splitlines()]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:4], ['--profile', 'automation', 'exec', 'resume'])

    def test_steer_rejects_execution_override_flags_before_connecting(self):
        self.assertEqual(self.cli("steer", "codex", "fixture", "hello", "--resume-with", "model", "high", "edit").returncode, 2)
        self.assertEqual(self.peer.calls, [])

    def test_unsupported_provider_steering_is_reported_without_a_run(self):
        self.assertEqual(self.cli("steer", "claude", "fixture", "hello").returncode, 3)
        self.assertEqual(self.peer.calls, [])

    def test_message_starts_only_the_native_daemon_when_needed(self):
        self.env.pop("JAMSESSION_CODEX_CONTROL_SOCKET")
        self.env["FAKE_DAEMON_MARKER"] = str(self.path / "daemon-started")
        self.env["FAKE_DAEMON_SOCKET"] = str(self.path / "control.sock")
        result = self.cli("message", "codex", "fixture", "start work")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [json.loads(line) for line in (self.path / "cli-calls").read_text().splitlines()]
        self.assertEqual(calls, [["app-server", "daemon", "version"],
                                 ["app-server", "daemon", "start"],
                                 ["app-server", "daemon", "version"]])
        self.assertEqual(self.methods(), ["thread/read", "turn/start"])

    def test_steer_starts_the_daemon_when_version_fails_because_none_runs(self):
        # Codex 0.169 exits nonzero from `daemon version` while no daemon runs.
        self.env.pop("JAMSESSION_CODEX_CONTROL_SOCKET")
        self.env.update(FAKE_VERSION_FAILS="1", FAKE_DAEMON_MARKER=str(self.path / "daemon-started"),
                        FAKE_DAEMON_SOCKET=str(self.path / "control.sock"))
        result = self.cli("steer", "codex", "fixture", "are you blocked?")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("delivery: steer accepted", result.stderr)
        calls = [json.loads(line) for line in (self.path / "cli-calls").read_text().splitlines()]
        self.assertEqual(calls, [["app-server", "daemon", "version"],
                                 ["app-server", "daemon", "start"],
                                 ["app-server", "daemon", "version"]])

    def test_published_native_socket_does_not_require_discovery_subprocess(self):
        self.env.pop("JAMSESSION_CODEX_CONTROL_SOCKET")
        endpoint = self.path / ".codex/app-server-control/app-server-control.sock"
        endpoint.parent.mkdir(parents=True)
        endpoint.symlink_to(self.path / "control.sock")
        result = self.cli("message", "codex", "fixture", "hello")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.methods(), ["thread/read", "turn/start"])
        self.assertFalse((self.path / "cli-calls").exists())

    def test_dead_implicit_socket_uses_discovery_but_explicit_socket_stops(self):
        self.env.pop("JAMSESSION_CODEX_CONTROL_SOCKET")
        endpoint = self.path / ".codex/app-server-control/app-server-control.sock"
        endpoint.parent.mkdir(parents=True)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
            stale.bind(str(endpoint))
        self.env["FAKE_DAEMON_MARKER"] = str(self.path / "daemon-started")
        self.env["FAKE_DAEMON_SOCKET"] = str(self.path / "control.sock")
        result = self.cli("message", "codex", "fixture", "hello")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.methods(), ["thread/read", "turn/start"])
        calls = [json.loads(line) for line in (self.path / "cli-calls").read_text().splitlines()]
        self.assertEqual(calls, [["app-server", "daemon", "version"],
                                 ["app-server", "daemon", "start"],
                                 ["app-server", "daemon", "version"]])
        self.peer.calls.clear()
        (self.path / "cli-calls").unlink()
        self.env["JAMSESSION_CODEX_CONTROL_SOCKET"] = str(endpoint)
        result = self.cli("message", "codex", "fixture", "hello")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.peer.calls, [])
        self.assertFalse((self.path / "cli-calls").exists())

    def test_non_socket_endpoint_is_rejected_before_sending(self):
        self.env["JAMSESSION_CODEX_CONTROL_SOCKET"] = self.env["JAMSESSION_CODEX_BIN"]
        self.assertNotEqual(self.cli("message", "codex", "fixture", "hello").returncode, 0)
        self.assertEqual(self.peer.calls, [])

    def test_known_self_resume_is_rejected_before_waiting_on_itself(self):
        self.env["CODEX_THREAD_ID"] = "fixture"
        result = self.cli("run", "codex", "fixture", "model", "high", "read", "continue")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.peer.calls, [])

    def test_unloaded_message_restores_saved_read_only_and_approval_before_sending(self):
        self.peer.scenario = "cold"
        result = self.cli("message", "codex", "fixture", "start work")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.methods(), ["thread/read", "thread/resume", "turn/start"])
        restore = self.peer.calls[-2]["params"]
        self.assertEqual(restore["sandbox"], "read-only")
        self.assertEqual(restore["approvalPolicy"], "on-request")
        self.assertEqual(restore["approvalsReviewer"], "guardian_subagent")
        self.assertEqual(restore["config"]["model_reasoning_effort"], "high")

    def test_custom_policy_is_not_downgraded_to_legacy_read_only(self):
        self.peer.scenario = "cold"
        self.peer.saved["permission_profile"]["file_system"]["entries"].append(
            {"path": {"type": "path", "path": "/private/secret"}, "access": "deny"})
        self.peer.save()
        result = self.cli("message", "codex", "fixture", "start work")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("custom permission profile", result.stderr)
        self.assertEqual(self.methods(), ["thread/read"])
        self.assertFalse((self.path / "cli-calls").exists())

    def test_provider_rollout_identity_must_match_target(self):
        self.peer.scenario = "cold"
        Path(self.peer.rollout).write_text(Path(self.peer.rollout).read_text().replace('"id": "fixture"', '"id": "other"'))
        self.assertEqual(self.cli("message", "codex", "fixture", "hello").returncode, 2)
        self.assertEqual(self.methods(), ["thread/read"])

    def test_legacy_unidentified_settings_do_not_poison_verified_history(self):
        self.peer.scenario = "cold"
        path = Path(self.peer.rollout)
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        legacy = {"type": "event_msg", "payload": {"type": "thread_settings_applied",
                  "thread_settings": {"permission_profile": {"type": "disabled"}}}}
        rows.insert(1, legacy)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        result = self.cli("message", "codex", "fixture", "hello")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.peer.calls[-2]["params"]["sandbox"], "read-only")

    def test_trailing_unidentified_settings_cannot_restore_stale_permissions(self):
        self.peer.scenario = "cold"
        with open(self.peer.rollout, "a") as rollout:
            rollout.write(json.dumps({"type": "event_msg", "payload": {
                "type": "thread_settings_applied", "thread_settings": self.peer.saved}}) + "\n")
        result = self.cli("message", "codex", "fixture", "hello")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("latest saved", result.stderr)
        self.assertEqual(self.methods(), ["thread/read"])

    def test_legacy_only_settings_cannot_supply_permissions(self):
        self.peer.scenario = "cold"
        path = Path(self.peer.rollout)
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        del rows[1]["payload"]["thread_id"]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        result = self.cli("message", "codex", "fixture", "hello")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.methods(), ["thread/read"])

    def test_file_anchored_turn_context_can_follow_legacy_settings(self):
        self.peer.scenario = "cold"
        path = Path(self.peer.rollout)
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        del rows[1]["payload"]["thread_id"]
        rows.append({"type": "turn_context", "payload": self.peer.saved})
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        result = self.cli("message", "codex", "fixture", "hello")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.methods(), ["thread/read", "thread/resume", "turn/start"])

    def test_explicit_invalid_settings_identity_is_never_ignored(self):
        self.peer.scenario = "cold"
        for bad_id in (None, "", "other", 17, ["fixture"]):
            with self.subTest(thread_id=bad_id):
                self.peer.calls.clear()
                self.peer.save()
                path = Path(self.peer.rollout)
                rows = [json.loads(line) for line in path.read_text().splitlines()]
                bad = {"type": "event_msg", "payload": {"type": "thread_settings_applied",
                       "thread_id": bad_id, "thread_settings": self.peer.saved}}
                rows.insert(1, bad)  # Superseding settings must not hide a foreign record.
                path.write_text("".join(json.dumps(row) + "\n" for row in rows))
                result = self.cli("message", "codex", "fixture", "hello")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(self.methods(), ["thread/read"])
                self.assertFalse((self.path / "cli-calls").exists())

    def test_header_must_be_unique_matching_and_precede_settings(self):
        self.peer.scenario = "cold"
        self.peer.save()
        valid = [json.loads(line) for line in Path(self.peer.rollout).read_text().splitlines()]
        for rows in (valid[1:], valid + valid[:1], list(reversed(valid)),
                     [{"type": "session_meta", "payload": {"id": "other"}}] + valid):
            with self.subTest(rows=rows):
                self.peer.calls.clear()
                Path(self.peer.rollout).write_text("".join(json.dumps(row) + "\n" for row in rows))
                result = self.cli("message", "codex", "fixture", "hello")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(self.methods(), ["thread/read"])

    def test_malformed_rollout_objects_fail_clearly_before_input(self):
        self.peer.scenario = "cold"
        for record in (None, [], {"type": "session_meta", "payload": None}):
            with self.subTest(record=record):
                self.peer.calls.clear()
                Path(self.peer.rollout).write_text(json.dumps(record) + "\n")
                result = self.cli("message", "codex", "fixture", "hello")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("malformed saved rollout", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(self.methods(), ["thread/read"])

    def test_latest_turn_context_wins_but_unsupported_policy_does_not_fall_back(self):
        self.peer.scenario = "cold"
        for supported in (True, False):
            with self.subTest(supported=supported):
                self.peer.calls.clear()
                self.peer.save()
                context = dict(self.peer.saved, reasoning_effort="medium")
                if not supported:
                    context["permission_profile"] = {"type": "unknown"}
                self.peer.resume_overrides["reasoningEffort"] = "medium"
                with open(self.peer.rollout, "a") as rollout:
                    rollout.write(json.dumps({"type": "turn_context", "payload": context}) + "\n")
                result = self.cli("message", "codex", "fixture", "hello")
                self.assertEqual(result.returncode, 0 if supported else 2, result.stderr)
                if supported:
                    self.assertEqual(self.peer.calls[-2]["params"]["config"]["model_reasoning_effort"], "medium")
                else:
                    self.assertEqual(self.methods(), ["thread/read"])

    def test_unloaded_workspace_preserves_roots_temp_and_network_policy(self):
        self.peer.scenario = "cold"
        entries = self.peer.saved["permission_profile"]["file_system"]["entries"]
        entries.append({"path": {"type": "path", "path": str(self.path)}, "access": "write"})
        for protected in (".git", ".agents", ".codex", ".aws"):
            entries.append({"path": {"type": "path", "path": str(self.path / protected)},
                            "access": "read", "missing_path_behavior": "skip"})
        entries.append({"path": {"type": "special", "value": {"kind": "slash_tmp"}}, "access": "write"})
        self.peer.save()
        result = self.cli("message", "codex", "fixture", "hello")
        self.assertEqual(result.returncode, 0, result.stderr)
        config = self.peer.calls[-2]["params"]["config"]
        self.assertEqual(config["sandbox_workspace_write.writable_roots"], [str(self.path)])
        self.assertFalse(config["sandbox_workspace_write.network_access"])
        self.assertTrue(config["sandbox_workspace_write.exclude_tmpdir_env_var"])
        self.assertFalse(config["sandbox_workspace_write.exclude_slash_tmp"])

    def test_linked_worktree_gitdir_restores_only_when_it_is_the_roots_own(self):
        # Codex's real shape for a worktree slot: the root listed twice, its protections partly repeated.
        self.peer.scenario = "cold"
        entries = self.peer.saved["permission_profile"]["file_system"]["entries"]
        for protections in ((".git", ".agents", ".codex", ".aws"), (".git", ".agents")):
            entries.append({"path": {"type": "path", "path": str(self.path)}, "access": "write"})
            for protected in protections:
                entries.append({"path": {"type": "path", "path": str(self.path / protected)},
                                "access": "read", "missing_path_behavior": "skip"})
        for special in ("slash_tmp", "tmpdir"):
            entries.append({"path": {"type": "special", "value": {"kind": special}}, "access": "write"})
        inner = str(self.path / "inner" / "slot")  # inside the writable root: restore could not keep it read-only
        for named, gitdir, code in (("/repo/.git/worktrees/slot", "/repo/.git/worktrees/slot", 0),
                                    ("/repo/.git/worktrees/slot", "/repo/.git/worktrees/other", 2), (inner, inner, 2),
                                    ("/tmp/slot", "/tmp/slot", 2)):
            with self.subTest(gitdir=gitdir):
                self.peer.calls.clear()
                (self.path / ".git").write_text(f"gitdir: {named}\n")
                entries.append({"path": {"type": "path", "path": gitdir}, "access": "read", "missing_path_behavior": "skip"})
                self.peer.save()
                result = self.cli("message", "codex", "fixture", "hello")
                self.assertEqual(result.returncode, code, result.stderr)
                entries.pop()

    def test_settings_restore_mismatch_stops_before_prompt(self):
        self.peer.scenario = "cold"
        self.peer.resume_overrides = {"approvalPolicy": "never"}
        result = self.cli("message", "codex", "fixture", "hello")
        self.assertEqual(result.returncode, 2)
        self.assertIn("did not restore saved approvalPolicy", result.stderr)
        self.assertEqual(self.methods(), ["thread/read", "thread/resume"])

    def test_latest_native_settings_and_disabled_plugins_take_precedence(self):
        self.peer.scenario = "cold"
        self.peer.saved["disabled_plugin_ids"] = ["user-disabled-plugin"]
        self.peer.save()
        path = Path(self.peer.rollout)
        rows = path.read_text().splitlines()
        rows.insert(1, json.dumps({"type": "turn_context", "payload": {"model": "stale-model"}}))
        path.write_text("\n".join(rows) + "\n")
        result = self.cli("message", "codex", "fixture", "hello")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.methods(), ["thread/read", "thread/resume", "thread/settings/update", "turn/start"])
        self.assertEqual(self.peer.calls[-3]["params"]["model"], "saved-model")
        self.assertEqual(self.peer.calls[-2]["params"]["disabledPluginIds"], ["user-disabled-plugin"])

    def test_busy_run_queues_once_without_steering_or_changing_settings(self):
        self.peer.scenario = "active"
        result = self.cli("run", "codex", "fixture", "model", "high", "edit", "continue")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.methods(), ["thread/read", "thread/read", "thread/queue/add"])
        self.assertIn("delivery: queued; execution unconfirmed", result.stderr)
        self.assertIn("requested run settings do not apply", result.stderr)
        self.assertNotIn("CONTROL_RESULT", result.stdout)
        self.assertEqual(set(self.peer.calls[-1]["params"]), {"threadId", "input", "clientUserMessageId"})

    def test_foreign_owner_run_falls_back_once_and_warns_about_desktop_focus(self):
        self.peer.scenario = "busy"
        result = self.cli("run", "codex", "fixture", "model", "high", "edit", "continue")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [json.loads(line) for line in (self.path / "cli-calls").read_text().splitlines()]
        self.assertEqual(calls, [["queue", "--thread", "fixture", "--message", "continue"]])
        self.assertIn("execution unconfirmed", result.stderr)
        self.assertIn("focused", result.stderr)
        (self.path / "cli-calls").unlink()
        self.env["FAKE_EXIT"] = "7"
        rejected = self.cli("run", "codex", "fixture", "model", "high", "edit", "continue")
        self.assertEqual(rejected.returncode, 7, rejected.stderr)
        self.assertNotIn("delivery: queued; execution unconfirmed", rejected.stderr)
        self.assertEqual(len((self.path / "cli-calls").read_text().splitlines()), 1)

    def test_busy_read_run_never_weakens_access_by_queueing(self):
        for scenario in ("active", "busy"):
            self.peer.scenario = scenario
            self.peer.calls.clear()
            result = self.cli("run", "codex", "fixture", "model", "high", "read", "continue")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("cannot enforce read access", result.stderr)
            self.assertNotIn("thread/queue/add", self.methods())
            self.assertFalse((self.path / "cli-calls").exists())

    def test_a_safeguard_stop_is_named_and_other_failed_turns_are_not(self):
        self.peer.stream_events = []
        for message, named in (("This content was flagged for possible cybersecurity risk.", 1), ("stream disconnected", 0)):
            self.peer.calls.clear()
            self.peer.final_turn = {"id": "t1", "status": "failed", "error": {"message": message}}
            result = self.cli("run", "codex", "fixture", "model", "high", "read", "continue")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(result.stderr.count("safeguard: "), named, result.stderr)
            self.assertIn(message, result.stderr)
            self.assertEqual(self.methods().count("turn/start"), 1)
            self.assertFalse((self.path / "cli-calls").exists())

    def test_run_denial_or_lost_ack_never_becomes_a_queue(self):
        for scenario in ("denied", "lost_ack"):
            self.peer.scenario = scenario
            self.peer.calls.clear()
            result = self.cli("run", "codex", "fixture", "model", "high", "edit", "continue")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(self.methods(), ["thread/read", "thread/resume", "turn/start"])
            self.assertFalse((self.path / "cli-calls").exists())

    def test_cli_resume_queues_only_after_exact_pre_input_ownership_refusal(self):
        self.env["JAMSESSION_CODEX_CONTROL_SOCKET"] = str(self.path / "no-controller")
        self.env["FAKE_RESUME_MODE"] = "busy"
        result = self.cli("run", "codex", "fixture", "model", "high", "edit", "continue")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [json.loads(line) for line in (self.path / "cli-calls").read_text().splitlines()]
        self.assertEqual(calls[0][:2], ["exec", "resume"])
        self.assertEqual(calls[1], ["queue", "--thread", "fixture", "--message", "continue"])
        self.assertEqual(len(calls), 2)
        self.assertIn("execution unconfirmed", result.stderr)
        self.assertEqual(self.peer.calls, [])

    def test_cli_denial_or_prior_output_never_retries_in_the_queue(self):
        self.env["JAMSESSION_CODEX_CONTROL_SOCKET"] = str(self.path / "no-controller")
        for mode in ("denied", "after_input"):
            self.env["FAKE_RESUME_MODE"] = mode
            (self.path / "cli-calls").unlink(missing_ok=True)
            result = self.cli("run", "codex", "fixture", "model", "high", "edit", "continue")
            self.assertEqual(result.returncode, 1, result.stderr)
            calls = [json.loads(line) for line in (self.path / "cli-calls").read_text().splitlines()]
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][:2], ["exec", "resume"])

    def test_foreign_exec_writer_uses_trusted_inbox_hook_instead_of_queue(self):
        codex_home = Path(self.env["HOME"]) / ".codex"
        rollout_dir = codex_home / "sessions" / "2026" / "11" / "30"
        rollout_dir.mkdir(parents=True)
        rollout = rollout_dir / "rollout-2026-11-30T11-00-00-fixture.jsonl"
        rollout.write_text(json.dumps({
            "type": "session_meta",
            "payload": {"id": "fixture", "cwd": str(self.path), "source": "exec", "originator": "codex_exec"},
        }) + "\n")
        hooks_path = (codex_home / "hooks.json").resolve()
        hooks_path.write_text(json.dumps({
            "hooks": {"PostToolUse": [{"hooks": [{"type": "command", "command": "python3 jamsession_hooks.py run", "timeout": 30}]}]}
        }) + "\n")
        (codex_home / "config.toml").write_text(
            f'[hooks.state."{hooks_path}:post_tool_use:0:0"]\ntrusted_hash = "sha256:fake"\n'
        )
        self.peer.scenario = "busy"
        result = self.cli("message", "codex", "fixture", "hello exec")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("delivery: inbox note", result.stderr)
        self.assertFalse((self.path / "cli-calls").exists())
        inbox = Path(self.env["HOME"]) / ".agents" / "jamsession" / "inbox"
        notes = sorted(inbox.glob("agent-note-fixture-*.txt"))
        self.assertEqual(len(notes), 1)
        self.assertIn("hello exec", notes[0].read_text())

        # A non-exec (desktop) foreign writer still uses codex queue.
        rollout.write_text(json.dumps({
            "type": "session_meta",
            "payload": {"id": "fixture", "cwd": str(self.path), "source": "vscode", "originator": "codex_desktop"},
        }) + "\n")
        desktop = self.cli("message", "codex", "fixture", "hello desktop")
        self.assertEqual(desktop.returncode, 0, desktop.stderr)
        self.assertEqual(json.loads((self.path / "cli-calls").read_text()),
                         ["queue", "--thread", "fixture", "--message", "hello desktop"])

    def test_control_streaming_emits_deltas_live_without_duplication(self):
        self.peer.stream_events = [
            {"method": "item/agentMessage/delta", "params": {
                "threadId": "fixture", "turnId": "t1", "itemId": "c1", "phase": "commentary", "delta": "HIDDEN_COMMENTARY",
            }},
            {"method": "item/agentMessage/delta", "params": {
                "threadId": "fixture", "turnId": "t1", "itemId": "m1", "delta": "First ",
            }},
            {"method": "item/agentMessage/delta", "params": {
                "threadId": "fixture", "turnId": "t1", "itemId": "m1", "delta": "part.\n",
            }},
            "WAIT_GATE",
            {"method": "item/completed", "params": {
                "threadId": "fixture", "turnId": "t1", "item": {
                    "id": "m1", "type": "agentMessage", "phase": "final_answer", "text": "First part.\n",
                },
            }},
            {"method": "item/completed", "params": {
                "threadId": "fixture", "turnId": "t1", "item": {
                    "id": "t_tool", "type": "commandExecution", "text": "TOOL_TRACE",
                },
            }},
            {"method": "item/completed", "params": {
                "threadId": "fixture", "turnId": "t1", "item": {
                    "id": "m2", "type": "agentMessage", "phase": "final_answer", "text": "Second part.",
                },
            }},
        ]
        proc = subprocess.Popen(
            [str(ROOT / "jamsession"), "run", "--stream", "codex", "fixture", "model", "high", "read", "stream please"],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            first_line = proc.stdout.readline()
            self.assertEqual(first_line, "First part.\n")
            self.assertIsNone(proc.poll(), "streamed delta should arrive before turn/completed")
            self.peer.stream_gate.set()
            rest, stderr = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 0, stderr)
            self.assertEqual(rest, "\nSecond part.\n")
            self.assertNotIn("HIDDEN_COMMENTARY", first_line + rest)
            self.assertNotIn("TOOL_TRACE", first_line + rest)
        finally:
            self.peer.stream_gate.set()
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    def test_control_streaming_without_deltas_emits_item_completed_once(self):
        self.peer.stream_events = [
            {"method": "item/completed", "params": {
                "threadId": "fixture", "turnId": "t1", "item": {
                    "id": "c1", "type": "agentMessage", "phase": "commentary", "text": "SKIP_ME",
                },
            }},
            {"method": "item/completed", "params": {
                "threadId": "fixture", "turnId": "t1", "item": {
                    "id": "m1", "type": "agentMessage", "phase": "final_answer", "text": "FINAL_ONLY",
                },
            }},
        ]
        result = self.cli("run", "--stream", "codex", "fixture", "model", "high", "read", "continue")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "FINAL_ONLY\n")

    def test_commentary_completion_separates_the_final_message(self):
        turn = {"threadId": "fixture", "turnId": "t1"}
        for final_has_delta in (True, False):
            with self.subTest(final_has_delta=final_has_delta):
                self.peer.stream_events = [
                    {"method": "item/agentMessage/delta", "params": {**turn, "itemId": "c1", "delta": "Checking."}},
                    {"method": "item/completed", "params": {**turn, "item": {
                        "id": "c1", "type": "agentMessage", "phase": "commentary", "text": "Checking.",
                    }}},
                ]
                if final_has_delta:
                    self.peer.stream_events.append({"method": "item/agentMessage/delta", "params": {
                        **turn, "itemId": "m1", "delta": "Done.",
                    }})
                self.peer.stream_events.append({"method": "item/completed", "params": {**turn, "item": {
                    "id": "m1", "type": "agentMessage", "phase": "final_answer", "text": "Done.",
                }}})
                result = self.cli("run", "--stream", "codex", "fixture", "model", "high", "read", "continue")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "Checking.\n\nDone.\n")

    def test_streaming_control_starts_daemon_without_stream_flags(self):
        self.env.pop("JAMSESSION_CODEX_CONTROL_SOCKET")
        endpoint = self.path / ".codex/app-server-control/app-server-control.sock"
        endpoint.parent.mkdir(parents=True)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
            stale.bind(str(endpoint))
        self.env.update(FAKE_DAEMON_MARKER=str(self.path / "daemon-started"),
                        FAKE_DAEMON_SOCKET=str(self.path / "control.sock"))
        result = self.cli("run", "--stream", "codex", "fixture", "model", "high", "read", "continue")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.path / "daemon-started").exists())
        self.assertEqual(result.stdout, "CONTROL_RESULT\n")

    def test_control_default_timeouts_cover_slow_resume(self):
        sys.path.insert(0, str(ROOT / "adapters"))
        import _jamsession_codex_control as cc
        self.assertGreaterEqual(cc.DEFAULT_CONTROL_TIMEOUT, 60)
        self.assertGreaterEqual(cc.DEFAULT_RESUME_TIMEOUT, 120)
        client = cc.Control(str(self.path / "control.sock"))
        try:
            self.assertEqual(client.timeout, cc.DEFAULT_CONTROL_TIMEOUT)
            self.assertEqual(client.resume_timeout, cc.DEFAULT_RESUME_TIMEOUT)
        finally:
            client.close()

    def test_control_timeout_reports_pre_input_resume_stage(self):
        self.peer.scenario = "cold"
        self.peer.method_delays["thread/resume"] = 0.6
        self.env["JAMSESSION_CODEX_CONTROL_TIMEOUT"] = "0.2"
        result = self.cli("run", "codex", "fixture", "model", "high", "read", "continue")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Codex control thread/resume timed out after 0.2s; no prompt was sent", result.stderr)
        self.assertNotIn("turn/start", self.methods())

    def test_control_timeout_reports_uncertain_turn_start(self):
        self.peer.method_delays["turn/start"] = 0.6
        self.env["JAMSESSION_CODEX_CONTROL_TIMEOUT"] = "0.2"
        result = self.cli("run", "codex", "fixture", "model", "high", "read", "continue")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Codex control turn/start timed out after 0.2s; delivery is uncertain; do not resend blindly", result.stderr)
        self.assertNotIn("jamsession_codex: timed out\n", result.stderr)

    def test_control_invalid_timeout_env_fails_before_sending(self):
        for bad in ("bogus", "0", "-5", "nan", "inf"):
            with self.subTest(bad=bad):
                self.peer.calls.clear()
                self.env["JAMSESSION_CODEX_CONTROL_TIMEOUT"] = bad
                result = self.cli("run", "codex", "fixture", "model", "high", "read", "continue")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("JAMSESSION_CODEX_CONTROL_TIMEOUT must be a positive number", result.stderr)
                self.assertEqual(self.peer.calls, [])


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--serve":
        fixture = Fixture(sys.argv[2], "busy")
        stopped = threading.Event()
        signal.signal(signal.SIGTERM, lambda *_: stopped.set())
        print("READY", flush=True)
        stopped.wait()
        fixture.close()
    else:
        unittest.main()
