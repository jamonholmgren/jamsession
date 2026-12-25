"""Independent new sessions through the public CLI, without real agent calls."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
# Launches must never start a real background usage refresh.
os.environ["JAMSESSION_USAGE_REFRESH"] = "0"



class AdapterSessionTests(unittest.TestCase):
    def test_parallel_claude_grok_and_copilot_sessions_are_distinct(self):
        with tempfile.TemporaryDirectory(prefix="jamsession-session-test-") as temp:
            root = Path(temp)
            binary = root / "agent"
            binary.write_text("#!" + sys.executable + "\nimport json,sys\nprint(json.dumps(sys.argv[1:]))\n")
            binary.chmod(0o755)
            config = root / "config"
            # Repeat the weak PRNG seed: OS-backed session identity must not depend on it.
            config.write_text("RANDOM=42\n")
            env = dict(os.environ, HOME=temp, JAMSESSION_CONFIG=str(config),
                       JAMSESSION_CWD=temp, JAMSESSION_CLAUDE_BIN=str(binary),
                       JAMSESSION_GROK_BIN=str(binary), JAMSESSION_COPILOT_BIN=str(binary))
            for name in ("JAMSESSION_HOME", "JAMSESSION_ADAPTER_DIR"):
                env.pop(name, None)

            def launch(provider):
                reply = subprocess.run([str(ROOT / "jamsession"), "run", provider, "new", "default",
                                        "high", "edit", "test only"], env=env,
                                       capture_output=True, text=True, timeout=10)
                self.assertEqual(reply.returncode, 0, reply.stderr)
                session = re.search(r"^session: (\S+)$", reply.stderr, re.MULTILINE)[1]
                parsed = uuid.UUID(session)
                self.assertEqual(parsed.version, 4)
                args = json.loads(reply.stdout)
                self.assertEqual(args[args.index("--session-id") + 1], session)
                return session

            with ThreadPoolExecutor(max_workers=5) as pool:
                sessions = list(pool.map(launch, ["claude", "grok", "copilot"] * 20))
            self.assertEqual(len(set(sessions)), len(sessions))

    def test_shared_uuid_reports_entropy_failure(self):
        script = 'source "$1"; JAMSESSION_PROVIDER=test; od() { return 1; }; session_id="$(jamsession_uuid)" || exit $?; printf LAUNCHED'
        reply = subprocess.run(["/bin/bash", "-c", script, "entropy-test",
                                str(ROOT / "adapters/_jamsession_adapter_common")],
                               capture_output=True, text=True, timeout=10)
        self.assertEqual(reply.returncode, 2)
        self.assertNotIn("LAUNCHED", reply.stdout)
        self.assertIn("OS randomness", reply.stderr)

    def test_every_adapter_uses_the_entropy_source_and_stops_if_it_fails(self):
        with tempfile.TemporaryDirectory(prefix="jamsession-entropy-test-") as temp:
            root = Path(temp)
            binary = root / "agent"
            binary.write_text("#!" + sys.executable + "\nimport json,sys\nprint(json.dumps(sys.argv[1:]))\n")
            binary.chmod(0o755)
            config = root / "config"
            env = dict(os.environ, HOME=temp, JAMSESSION_CONFIG=str(config),
                       JAMSESSION_CWD=temp, JAMSESSION_CLAUDE_BIN=str(binary),
                       JAMSESSION_GROK_BIN=str(binary), JAMSESSION_COPILOT_BIN=str(binary))
            for name in ("JAMSESSION_HOME", "JAMSESSION_ADAPTER_DIR"):
                env.pop(name, None)
            entropy = os.urandom(16).hex()
            config.write_text("od() { printf '%s\\n' '" + entropy + "'; }\n")
            for provider in ("claude", "grok", "copilot"):
                args = [str(ROOT / "jamsession"), "run", provider, "new", "default", "high", "edit", "test"]
                reply = subprocess.run(args, env=env, text=True, capture_output=True, timeout=10)
                self.assertEqual(reply.returncode, 0, reply.stderr)
                native_args = json.loads(reply.stdout)
                self.assertEqual(native_args[native_args.index("--session-id") + 1], str(uuid.UUID(hex=entropy, version=4)))
            config.write_text("od() { return 1; }\n")
            for provider in ("claude", "grok", "copilot"):
                reply = subprocess.run([str(ROOT / "jamsession"), "run", provider, "new", "default", "high", "edit", "test"],
                                       env=env, text=True, capture_output=True, timeout=10)
                self.assertEqual(reply.returncode, 2, reply.stderr)
                self.assertEqual(reply.stdout, "")

    def test_antigravity_prints_session_id_as_soon_as_init_arrives(self):
        with tempfile.TemporaryDirectory(prefix="jamsession-agy-stream-") as temp:
            root = Path(temp)
            gate = root / "release.gate"
            binary = root / "fake-agy"
            binary.write_text(
                "#!" + sys.executable + "\n"
                "import json, os, sys, time\n"
                "if sys.argv[1:] == ['models']:\n"
                "    print('gemini-4-neon-medium Gemini 4 Neon (Medium)')\n"
                "    sys.exit(0)\n"
                "print(json.dumps({'event': 'init', 'conversation_id': 'agy-live-123', 'init': {'model': 'gemini-4-neon-medium'}}), flush=True)\n"
                "deadline = time.monotonic() + 10\n"
                "while not os.path.exists(os.environ['AGY_GATE']) and time.monotonic() < deadline:\n"
                "    time.sleep(0.05)\n"
                "print(json.dumps({'event': 'result', 'result': {'conversation_id': 'agy-live-123', 'status': 'SUCCESS', 'response': 'AGY_STREAM_OK\\n', 'usage': {'total_tokens': 4321}}}), flush=True)\n"
            )
            binary.chmod(0o755)
            config = root / "config"
            config.write_text("")
            env = dict(os.environ, HOME=temp, JAMSESSION_CONFIG=str(config),
                       JAMSESSION_CWD=temp, JAMSESSION_ANTIGRAVITY_BIN=str(binary),
                       JAMSESSION_ACCOUNTS=str(root / "no-accounts.toml"),
                       JAMSESSION_USAGE_LINE="0", AGY_GATE=str(gate))
            for name in ("JAMSESSION_HOME", "JAMSESSION_ADAPTER_DIR"):
                env.pop(name, None)
            proc = subprocess.Popen(
                [str(ROOT / "jamsession"), "run", "antigravity", "new", "gemini-4-neon", "medium", "edit", "hello"],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                seen_session = False
                stderr_lines = []
                while True:
                    line = proc.stderr.readline()
                    if not line:
                        break
                    stderr_lines.append(line)
                    if line.strip() == "session: agy-live-123":
                        seen_session = True
                        # Prove the session line arrived while agy is still running (before the gate exists).
                        self.assertIsNone(proc.poll())
                        gate.write_text("go\n")
                out, _ = proc.communicate(timeout=10)
            finally:
                if proc.poll() is None:
                    gate.write_text("go\n")
                    proc.kill()
            self.assertTrue(seen_session, "".join(stderr_lines))
            self.assertEqual(proc.returncode, 0, "".join(stderr_lines))
            self.assertEqual(out, "AGY_STREAM_OK\n")
            self.assertIn("session-size: 4321 tokens", "".join(stderr_lines))

    def test_antigravity_run_without_output_fails(self):
        """Dec 25: agy denied a read, produced nothing and exited 0, so the caller took an empty review for a finished one."""
        with tempfile.TemporaryDirectory(prefix="jamsession-agy-denied-") as temp:
            binary = Path(temp) / "fake-agy"
            for response, code in (("", 1), ("REVIEW", 0)):
                binary.write_text(
                    f"#!{sys.executable}\n"
                    "import json, sys\n"
                    "if 'models' in sys.argv[1:]: sys.exit(print('gemini-4-neon-medium Gemini 4 Neon (Medium)'))\n"
                    "print(json.dumps({'event': 'init', 'conversation_id': 'agy-denied-1', 'init': {}}), flush=True)\n"
                    "print('agy: no output produced \\u2014 a tool required the \"read_file\" permission', file=sys.stderr)\n"
                    f"print(json.dumps({{'event': 'result', 'result': {{'conversation_id': 'agy-denied-1', 'status': 'SUCCESS', 'response': {response!r}}}}}))\n")
                binary.chmod(0o755)
                (Path(temp) / "config").write_text("")
                env = {**{key: value for key, value in os.environ.items() if key not in ("JAMSESSION_HOME", "JAMSESSION_ADAPTER_DIR")},
                       "HOME": temp, "JAMSESSION_CONFIG": f"{temp}/config", "JAMSESSION_ACCOUNTS": f"{temp}/no-accounts.toml",
                       "JAMSESSION_CWD": temp, "JAMSESSION_ANTIGRAVITY_BIN": str(binary), "JAMSESSION_USAGE_LINE": "0"}
                done = subprocess.run([str(ROOT / "jamsession"), "run", "antigravity", "new", "gemini-4-neon", "medium", "read", "hello"],
                                      env=env, text=True, capture_output=True, timeout=60)
                self.assertEqual(done.returncode, code, done.stdout + done.stderr)
                self.assertIn("agy: no output produced", done.stderr)
                self.assertEqual(done.stdout.strip(), response)


if __name__ == "__main__":
    unittest.main()
