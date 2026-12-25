"""Inbox hook: merge-only install, refusal when unwired, one per-user inbox, fork-versus-parent delivery, silent no-op."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
# Launches must never start a real background usage refresh.
os.environ["JAMSESSION_USAGE_REFRESH"] = "0"

CLI = str(ROOT / "jamsession")
HELPER = str(ROOT / "usage" / "jamsession_hooks.py")
SESSION = "11111111-2222-3333-4444-555555555555"


class HookHarness(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="jamsession-hooks-test-")
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        self.project = self.root / "recipient"
        self.sender = self.root / "sender"
        for path in (self.home, self.project / ".git", self.sender / ".git"):
            path.mkdir(parents=True)
        transcripts = self.home / ".claude" / "projects" / "-recipient"
        transcripts.mkdir(parents=True)
        (transcripts / f"{SESSION}.jsonl").write_text(json.dumps({"type": "user", "cwd": str(self.project / "sub")}) + "\n")
        (self.project / "sub").mkdir()
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("JAMSESSION_", "CLAUDE_", "COPILOT_", "CURSOR_"))
                    and k not in ("CODEX_HOME", "GROK_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME")}
        self.env.update(HOME=str(self.home), JAMSESSION_CONFIG=str(self.root / "none.conf"),
                        JAMSESSION_ACCOUNTS=str(self.root / "none.toml"),
                        JAMSESSION_SESSION_ACCOUNTS=str(self.root / "none.json"))

    def tearDown(self):
        self.temp.cleanup()

    def run_cli(self, *args, cwd=None, stdin=None, command=None):
        return subprocess.run(command or [CLI, *args], cwd=cwd or self.sender, env=self.env, input=stdin,
                              capture_output=True, text=True, timeout=30)

    def notes(self):
        inbox = self.home / ".agents" / "jamsession" / "inbox"
        return sorted(inbox.glob("agent-note-*.txt")) if inbox.is_dir() else []

    def hook(self, session, transcript=None, **extra):
        payload = {"session_id": session, "cwd": str(self.project), "hook_event_name": "PostToolUse", **extra}
        if transcript is not None:
            payload["transcript_path"] = str(transcript)
        result = self.run_cli(command=["python3", HELPER, "run"], cwd=self.project, stdin=json.dumps(payload))
        self.assertEqual(result.returncode, 0)
        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"] if result.stdout else ""

    def use_cli_on_path(self):
        bin_dir = self.root / "bin"
        bin_dir.mkdir(exist_ok=True)
        if not (bin_dir / "jamsession").exists():
            (bin_dir / "jamsession").symlink_to(CLI)
        self.env["PATH"] = f"{bin_dir}:{self.env['PATH']}"

    def test_install_merges_existing_settings_and_is_idempotent(self):
        settings = self.project / ".claude" / "settings.json"
        settings.parent.mkdir()
        settings.write_text(json.dumps({"model": "x", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}],
                                                                "PostToolUse": [{"matcher": "Edit", "hooks": []}]}}))
        (self.home / ".grok").mkdir()
        for _ in range(2):
            self.assertEqual(self.run_cli("hooks", "install", str(self.project)).returncode, 0)
        data = json.loads(settings.read_text())
        self.assertEqual(data["model"], "x")
        self.assertEqual(len(data["hooks"]["Stop"]), 1)
        self.assertEqual(len(data["hooks"]["PostToolUse"]), 2)
        self.assertTrue((self.home / ".grok" / "hooks" / "jamsession-inbox.json").is_file())
        self.assertEqual(self.run_cli("hooks", "check", str(self.project)).returncode, 0)

    def test_install_refuses_invalid_settings_without_changing_them(self):
        settings = self.project / ".claude" / "settings.json"
        settings.parent.mkdir()
        settings.write_text("{not json")
        self.assertNotEqual(self.run_cli("hooks", "install", str(self.project)).returncode, 0)
        self.assertEqual(settings.read_text(), "{not json")

    def test_message_to_unwired_project_is_refused_and_writes_nothing(self):
        result = self.run_cli("message", "claude", SESSION, "hello")
        self.assertEqual(result.returncode, 3)
        self.assertEqual(self.notes(), [])

    def test_message_lands_in_the_recipients_project_and_the_hook_delivers_it(self):
        self.assertEqual(self.run_cli("hooks", "install", str(self.project)).returncode, 0)
        result = self.run_cli("message", "claude", SESSION, "the codeword is PELICAN")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.notes()), 1)
        self.assertFalse((self.sender / ".agents").exists())
        self.assertFalse((self.project / ".agents").exists())
        self.use_cli_on_path()
        payload = json.dumps({"session_id": SESSION, "cwd": str(self.project / "sub"), "hook_event_name": "PostToolUse"})
        hook = self.run_cli(command=["python3", HELPER, "run"], cwd=self.project / "sub", stdin=payload)
        self.assertEqual(hook.returncode, 0)
        self.assertIn("PELICAN", json.loads(hook.stdout)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.notes(), [])

    def test_install_replaces_legacy_project_inbox_wiring(self):
        settings = self.project / ".claude" / "settings.json"
        settings.parent.mkdir()
        legacy = {"type": "command", "command": 'python3 "${CLAUDE_PROJECT_DIR}/hooks/jamsession_inbox.py"'}
        other = {"matcher": "Edit", "hooks": [{"type": "command", "command": "true"}]}
        settings.write_text(json.dumps({"hooks": {"PostToolUse": [other, {"hooks": [legacy]}]}}))
        # The old hook reads <project>/.agents/jamsession/inbox, which no longer gets notes.
        self.assertEqual(self.run_cli("message", "claude", SESSION, "hello").returncode, 3)
        self.assertEqual(self.notes(), [])
        for _ in range(2):
            self.assertEqual(self.run_cli("hooks", "install", str(self.project)).returncode, 0)
        groups = json.loads(settings.read_text())["hooks"]["PostToolUse"]
        commands = [h["command"] for g in groups for h in g["hooks"]]
        self.assertEqual(groups[0], other)
        self.assertEqual(len(groups), 2)
        self.assertFalse(any("jamsession_inbox" in c for c in commands))
        self.assertEqual(self.run_cli("message", "claude", SESSION, "hello").returncode, 0)

    def test_inbox_path_is_fixed_under_home_whatever_the_working_directory(self):
        for cwd in (self.project / "sub", self.sender, self.root):
            result = self.run_cli("inbox", SESSION, "write", "tester", f"from {cwd.name}", cwd=cwd)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(Path(result.stdout.strip()).parent, self.home / ".agents" / "jamsession" / "inbox")
        self.assertEqual(len(self.notes()), 3)
        self.assertFalse((self.project / ".agents").exists())

    def test_label_and_unknown_recipients_are_refused_and_nothing_is_queued(self):
        for recipient in ("perf-team-lead", "99999999-0000-4000-8000-000000000000"):
            result = self.run_cli("inbox", recipient, "write", "tester", "hello")
            self.assertEqual(result.returncode, 2)
            self.assertIn("not a session ID", result.stderr)
        self.assertEqual(self.notes(), [])
        self.assertNotEqual(self.run_cli("message", "claude", "perf-team-lead", "hello").returncode, 0)
        self.assertEqual(self.notes(), [])

    def test_desktop_app_session_id_is_addressed_by_its_cli_session(self):
        desktop = self.root / "desktop"
        record = desktop / "account" / "environment" / "local_abc-123.json"
        record.parent.mkdir(parents=True)
        record.write_text(json.dumps({"sessionId": "local_abc-123", "cliSessionId": SESSION}))
        self.env["JAMSESSION_CLAUDE_DESKTOP_SESSIONS"] = str(desktop)
        result = self.run_cli("inbox", "local_abc-123", "write", "tester", "to the desktop session")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([n.name.startswith(f"agent-note-{SESSION}-") for n in self.notes()], [True])
        self.assertEqual(self.run_cli("hooks", "install", str(self.project)).returncode, 0)
        self.use_cli_on_path()
        self.assertIn("to the desktop session", self.hook(SESSION))
        sent = self.run_cli("message", "claude", "local_abc-123", "by message")
        self.assertEqual(sent.returncode, 0, sent.stderr)
        self.assertIn("by message", self.hook(SESSION))
        # Refused: no record, a CLI session unknown here, a stale previous session
        # beside an unknown current one, a malformed CLI ID, and disagreeing records.
        other = desktop / "account2" / "environment" / "local_abc-123.json"
        cases = [
            {"sessionId": "local_abc-123", "cliSessionId": "99999999-0000-4000-8000-000000000000"},
            {"sessionId": "local_abc-123", "cliSessionId": "99999999-0000-4000-8000-000000000000",
             "lastAssistantCliSessionId": SESSION},
            {"sessionId": "local_abc-123", "cliSessionId": "*"},
        ]
        for case in cases:
            record.write_text(json.dumps(case))
            refused = self.run_cli("inbox", "local_abc-123", "write", "tester", "hello")
            self.assertEqual(refused.returncode, 2, refused.stderr)
            self.assertIn("Claude desktop session", refused.stderr)
        record.write_text(json.dumps({"sessionId": "local_abc-123", "cliSessionId": SESSION}))
        other.parent.mkdir(parents=True)
        other.write_text(json.dumps({"sessionId": "local_abc-123", "cliSessionId": "aaaaaaaa-0000-4000-8000-000000000000"}))
        for recipient in ("local_abc-123", "local_missing"):
            refused = self.run_cli("inbox", recipient, "write", "tester", "hello")
            self.assertEqual(refused.returncode, 2, refused.stderr)
            self.assertIn("Claude desktop session", refused.stderr)
        self.assertNotEqual(self.run_cli("message", "claude", "local_missing", "hello").returncode, 0)
        self.assertEqual(self.notes(), [])

    def test_fork_and_parent_each_receive_only_their_own_notes(self):
        parent, fork = SESSION, "99999999-8888-7777-6666-555555555555"
        transcripts = self.home / ".claude" / "projects" / "-recipient"
        copied = [{"type": "user", "sessionId": parent, "cwd": str(self.project)},
                  {"type": "custom-title", "sessionId": parent, "customTitle": "Performance"}]
        own = [{"type": "custom-title", "sessionId": fork, "customTitle": "Side chat"},
               {"type": "user", "sessionId": fork, "cwd": str(self.project)}]
        (transcripts / f"{parent}.jsonl").write_text("".join(json.dumps(e) + "\n" for e in copied))
        (transcripts / f"{fork}.jsonl").write_text("".join(json.dumps(e) + "\n" for e in copied + own))
        self.assertEqual(self.run_cli("hooks", "install", str(self.project)).returncode, 0)
        self.use_cli_on_path()

        # Writing straight to the inbox names the fork too, so a sender sees the mix-up.
        direct = self.run_cli("inbox", fork, "write", "tester", "direct to the side chat")
        self.assertEqual(direct.returncode, 0, direct.stderr)
        self.assertIn("('Side chat'), a fork of " + parent + " ('Performance')", direct.stderr)
        self.assertIn("direct to the side chat", self.hook(fork, transcripts / f"{fork}.jsonl"))

        to_fork = self.run_cli("message", "claude", fork, "for the side chat")
        self.assertEqual(to_fork.returncode, 0, to_fork.stderr)
        self.assertIn("('Side chat'), a fork of " + parent + " ('Performance')", to_fork.stderr)
        self.assertEqual(self.run_cli("message", "claude", parent, "for performance").returncode, 0)

        # A payload naming the parent but carrying the fork's transcript is not the parent.
        self.assertEqual(self.hook(parent, transcripts / f"{fork}.jsonl"), "")
        fork_context = self.hook(fork, transcripts / f"{fork}.jsonl")
        self.assertIn("for the side chat", fork_context)
        self.assertNotIn("for performance", fork_context)
        parent_context = self.hook(parent, transcripts / f"{parent}.jsonl")
        self.assertIn("for performance", parent_context)
        self.assertNotIn("for the side chat", parent_context)
        self.assertEqual(self.notes(), [])

    def test_subagent_tool_calls_leave_the_note_for_the_parent(self):
        self.assertEqual(self.run_cli("hooks", "install", str(self.project)).returncode, 0)
        self.assertEqual(self.run_cli("message", "claude", SESSION, "for the parent").returncode, 0)
        self.use_cli_on_path()
        self.assertEqual(self.hook(SESSION, agent_id="a1"), "")
        self.assertEqual(len(self.notes()), 1)

    def test_hook_accepts_a_transcript_kept_in_a_folder_named_for_the_session(self):
        self.use_cli_on_path()
        self.assertEqual(self.run_cli("inbox", SESSION, "write", "tester", "grok-shaped").returncode, 0)
        grok_path = self.home / ".grok" / "sessions" / "%2Frecipient" / SESSION / "messages.jsonl"
        self.assertIn("grok-shaped", self.hook(SESSION, grok_path))

    def test_hook_is_silent_without_notes_helper_or_valid_payload(self):
        installed = 'f="$HOME/.agents/jamsession/bin/jamsession_hooks.py"; [ ! -f "$f" ] || python3 "$f" run; exit 0'
        for command, stdin in ((["sh", "-c", installed], "{}"), (["python3", HELPER, "run"], "not json"),
                               (["python3", HELPER, "run"], json.dumps({"session_id": SESSION, "cwd": str(self.project)}))):
            result = self.run_cli(command=command, cwd=self.project, stdin=stdin)
            self.assertEqual((result.returncode, result.stdout), (0, ""))

    def test_expired_direct_note_is_silently_skipped_and_deleted(self):
        self.use_cli_on_path()
        res = self.run_cli("inbox", SESSION, "write", "tester", "--expires", "30m", "stale warning")
        self.assertEqual(res.returncode, 0, res.stderr)
        note_path = Path(res.stdout.strip())
        self.assertTrue(note_path.is_file())
        # Push the Expires header into the past so the test is deterministic and instant.
        text = note_path.read_text()
        lines = ["Expires: 2020-01-01T00:00:00Z" if l.startswith("Expires:") else l for l in text.splitlines()]
        note_path.write_text("\n".join(lines) + "\n")
        self.assertEqual(self.hook(SESSION), "")
        self.assertFalse(note_path.exists())
        self.assertEqual(list((self.home / ".agents" / "jamsession" / "inbox" / "archive").glob("*.txt"))
                         if (self.home / ".agents" / "jamsession" / "inbox" / "archive").is_dir() else [], [])

    def test_broadcast_delivers_once_per_session_including_late_sessions_and_other_workfolders(self):
        # Create a real repo, a linked worktree, and an independent clone sharing the same origin.
        bare = self.root / "remotes" / "GunshipOrigins.git"
        bare.parent.mkdir(parents=True)
        subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
        main_wt = self.root / "GunshipOrigins"
        subprocess.run(["git", "clone", str(bare), str(main_wt)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(main_wt), "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", str(main_wt), "config", "user.name", "Test"], check=True)
        (main_wt / "README").write_text("hi\n")
        subprocess.run(["git", "-C", str(main_wt), "add", "README"], check=True)
        subprocess.run(["git", "-C", str(main_wt), "commit", "-m", "init"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(main_wt), "push", "-u", "origin", "HEAD"], check=True, capture_output=True)

        agent_wt = self.root / "GunshipOrigins-Agent2"
        subprocess.run(["git", "-C", str(main_wt), "worktree", "add", "--detach", str(agent_wt)],
                       check=True, capture_output=True)
        autobot_clone = self.root / "GunshipOrigins-Autobot"
        subprocess.run(["git", "clone", str(bare), str(autobot_clone)], check=True, capture_output=True)
        other_repo = self.root / "OtherProject"
        (other_repo / ".git").mkdir(parents=True)

        # Write broadcast once using project name (mixed case).
        wr = self.run_cli("inbox", "--broadcast", "GunshipOrigins", "write", "archie",
                          "--expires", "12h", "--subject", "Release freeze on main", "Release freeze on main")
        self.assertEqual(wr.returncode, 0, wr.stderr)
        bid = wr.stdout.strip()
        self.assertTrue(bid)

        # Stored once (no per-session fan-out at write time).
        bdir = self.home / ".agents" / "jamsession" / "inbox" / "broadcasts" / "gunshiporigins"
        self.assertEqual(sorted(p.name for p in bdir.glob("*.txt")), [f"{bid}.txt"])
        self.assertFalse((bdir / f"{bid}.seen").exists())

        # Session 1 in Agent2 worktree gets it once, not twice.
        s1 = "aaaaaaaa-1111-4111-8111-000000000001"
        self.assertIn("Release freeze on main", self.hook(s1, cwd=str(agent_wt)))
        self.assertEqual(self.hook(s1, cwd=str(agent_wt)), "")
        # Same session moving to main checkout still does not get it again.
        self.assertEqual(self.hook(s1, cwd=str(main_wt)), "")

        # Session 2 started later in independent clone gets it once.
        s2 = "aaaaaaaa-1111-4111-8111-000000000002"
        self.assertIn("Release freeze on main", self.hook(s2, cwd=str(autobot_clone)))
        self.assertEqual(self.hook(s2, cwd=str(autobot_clone)), "")

        # Session in an unrelated project does not receive it.
        s_other = "aaaaaaaa-1111-4111-8111-000000000099"
        self.assertEqual(self.hook(s_other, cwd=str(other_repo)), "")

        # List shows the active broadcast (and accepts a checkout path too).
        ls = self.run_cli("inbox", "--broadcast", str(agent_wt), "list")
        self.assertEqual(ls.returncode, 0, ls.stderr)
        self.assertIn(bid, ls.stdout)
        self.assertIn("Release freeze on main", ls.stdout)

        # Ending the broadcast removes the file and its delivery markers, stopping later delivery.
        end = self.run_cli("inbox", "--broadcast", "GunshipOrigins", "end", bid)
        self.assertEqual(end.returncode, 0, end.stderr)
        self.assertFalse((bdir / f"{bid}.txt").exists())
        self.assertFalse((bdir / f"{bid}.seen").exists())
        s3 = "aaaaaaaa-1111-4111-8111-000000000003"
        self.assertEqual(self.hook(s3, cwd=str(agent_wt)), "")

    def test_expired_broadcast_is_not_delivered_and_cleanup_removes_markers(self):
        wr = self.run_cli("inbox", "--broadcast", str(self.project), "write", "archie",
                          "--expires", "2h", "--subject", "Temporary pause", "Temporary pause")
        self.assertEqual(wr.returncode, 0, wr.stderr)
        bid = wr.stdout.strip()
        bdir = self.home / ".agents" / "jamsession" / "inbox" / "broadcasts" / "recipient"
        bfile = bdir / f"{bid}.txt"

        # Session 1 receives it while active, creating a delivery marker.
        self.assertIn("Temporary pause", self.hook(SESSION))
        self.assertTrue((bdir / f"{bid}.seen" / SESSION).is_file())

        # Expire the broadcast; a new session must not receive it, and cleanup deletes file + markers.
        lines = ["Expires: 2020-01-01T00:00:00Z" if l.startswith("Expires:") else l
                 for l in bfile.read_text().splitlines()]
        bfile.write_text("\n".join(lines) + "\n")
        s_late = "bbbbbbbb-2222-4222-8222-000000000002"
        self.assertEqual(self.hook(s_late), "")
        self.assertFalse(bfile.exists())
        self.assertFalse((bdir / f"{bid}.seen").exists())

    def test_broadcast_delivers_subject_line_and_keeps_full_text_in_its_file(self):
        note = "Rebase GSO-1-ONE onto main. " + "Long detail that a session reads only when it matters. " * 20
        wr = self.run_cli("inbox", "--broadcast", str(self.project), "write", "doctor", "--expires", "2h",
                          "--subject", "Deck headers\nare cached now", note)
        self.assertEqual(wr.returncode, 0, wr.stderr)
        bid = wr.stdout.strip()
        out = self.hook(SESSION)
        self.assertIn(f"- {bid} from doctor: Deck headers are cached now", out)
        self.assertIn("cat ~/.agents/jamsession/inbox/broadcasts/recipient/<id>.txt", out)
        self.assertNotIn("Rebase GSO-1-ONE", out)
        self.assertNotIn("Long detail", out)
        bfile = self.home / ".agents" / "jamsession" / "inbox" / "broadcasts" / "recipient" / f"{bid}.txt"
        self.assertIn("Long detail", bfile.read_text())
        self.assertIn("subject=Deck headers are cached now\t",
                      self.run_cli("inbox", "--broadcast", str(self.project), "list").stdout)

        # A broadcast written before subjects existed falls back to its first sentence.
        bfile.write_text(bfile.read_text().replace("Subject: Deck headers are cached now\n", ""))
        self.assertIn(f"- {bid} from doctor: Rebase GSO-1-ONE onto main.\n",
                      self.hook("bbbbbbbb-2222-4222-8222-000000000003") + "\n")

    def test_broadcast_requires_a_subject_of_at_most_90_characters(self):
        write = ("inbox", "--broadcast", str(self.project), "write", "archie", "--expires", "2h")
        for extra in ((), ("--subject", " "), ("--subject=" + "x" * 91,)):
            refused = self.run_cli(*write, *extra, "note")
            self.assertEqual(refused.returncode, 2)
            self.assertIn("90", refused.stderr)
        self.assertIn("is 91 characters", refused.stderr)
        exact = self.run_cli(*write, "--subject=" + "x" * 90, "note")
        self.assertEqual(exact.returncode, 0, exact.stderr)
        self.assertIn("from archie: " + "x" * 90, self.hook(SESSION))

    def test_broadcast_requires_expiry_and_enforces_cap(self):
        no_exp = self.run_cli("inbox", "--broadcast", "GunshipOrigins", "write", "archie", "missing expiry")
        self.assertEqual(no_exp.returncode, 2)
        too_long = self.run_cli("inbox", "--broadcast", "GunshipOrigins", "write", "archie", "--expires", "8d", "too long")
        self.assertEqual(too_long.returncode, 2)
        past = self.run_cli("inbox", "--broadcast", "GunshipOrigins", "write", "archie",
                            "--expires", "2020-01-01T00:00:00Z", "already past")
        self.assertEqual(past.returncode, 2)
        max_ok = self.run_cli("inbox", "--broadcast", "GunshipOrigins", "write", "archie", "--expires", "7d", "--subject", "max ok", "max ok")
        self.assertEqual(max_ok.returncode, 0, max_ok.stderr)
        from datetime import datetime, timedelta, timezone
        iso_future = (datetime.now(timezone.utc) + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
        iso_ok = self.run_cli("inbox", "--broadcast", "GunshipOrigins", "write", "archie", "--expires", iso_future, "--subject", "iso ok", "iso ok")
        self.assertEqual(iso_ok.returncode, 0, iso_ok.stderr)

    def test_antigravity_install_deliver_and_pre_invocation_inject_steps(self):
        agy_session = "22222222-3333-4444-8555-666666666666"
        convs = self.home / ".gemini" / "antigravity-cli" / "conversations"
        convs.mkdir(parents=True)
        (convs / f"{agy_session}.db").write_bytes(b"")

        # Refused when user-level agy hook is not wired.
        unwired = self.run_cli("message", "agy", agy_session, "hello")
        self.assertEqual(unwired.returncode, 3)
        self.assertEqual(self.notes(), [])

        # Merge into existing ~/.gemini/config/hooks.json idempotently.
        agy_hooks = self.home / ".gemini" / "config" / "hooks.json"
        agy_hooks.parent.mkdir(parents=True)
        agy_hooks.write_text(json.dumps({"other-hook": {"Stop": [{"type": "command", "command": "true"}]}}) + "\n")
        for _ in range(2):
            res = self.run_cli("hooks", "install", str(self.project))
            self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(agy_hooks.read_text())
        self.assertIn("other-hook", data)
        self.assertIn("jamsession-inbox", data)
        self.assertIn("jamsession_hooks.py", data["jamsession-inbox"]["PreInvocation"][0]["command"])

        # Direct message + broadcast delivered via agy PreInvocation injectSteps; silent when empty.
        sent = self.run_cli("message", "agy", agy_session, "codeword is FALCON")
        self.assertEqual(sent.returncode, 0, sent.stderr)
        self.assertEqual(len(self.notes()), 1)
        bcast = self.run_cli("inbox", "--broadcast", str(self.project), "write", "archie", "--expires", "2h", "--subject", "freeze on main", "freeze on main")
        self.assertEqual(bcast.returncode, 0, bcast.stderr)

        self.use_cli_on_path()
        agy_payload = {
            "conversationId": agy_session,
            "cwd": str(self.project),
            "workspacePaths": [str(self.project)],
            "transcriptPath": str(self.home / ".gemini" / "antigravity-cli" / "brain" / agy_session / "transcript_full.jsonl"),
            "hookEventName": "PreInvocation",
        }
        # Wrong transcript path must not steal the note.
        wrong_payload = dict(agy_payload, transcriptPath=str(self.home / ".gemini" / "antigravity-cli" / "brain" / "other-id" / "transcript_full.jsonl"))
        wrong = self.run_cli(command=["python3", HELPER, "run"], cwd=self.project, stdin=json.dumps(wrong_payload))
        self.assertEqual((wrong.returncode, wrong.stdout), (0, ""))
        self.assertEqual(len(self.notes()), 1)

        # Matching PreInvocation returns injectSteps.systemMessage.systemMessage with both notes.
        got = self.run_cli(command=["python3", HELPER, "run"], cwd=self.project, stdin=json.dumps(agy_payload))
        self.assertEqual(got.returncode, 0, got.stderr)
        out = json.loads(got.stdout)
        self.assertNotIn("hookSpecificOutput", out)
        injected = out["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("FALCON", injected)
        self.assertIn("freeze on main", injected)
        self.assertEqual(self.notes(), [])

        # No-note path exits 0 silently.
        empty = self.run_cli(command=["python3", HELPER, "run"], cwd=self.project, stdin=json.dumps(agy_payload))
        self.assertEqual((empty.returncode, empty.stdout), (0, ""))

    def test_codex_user_hook_install_trust_and_post_tool_use_delivery(self):
        codex_session = "33333333-4444-4555-8666-777777777777"
        codex_home = self.home / ".codex"
        rollout_dir = codex_home / "sessions" / "2026" / "11" / "30"
        rollout_dir.mkdir(parents=True)
        rollout = rollout_dir / f"rollout-2026-11-30T11-00-00-{codex_session}.jsonl"
        rollout.write_text(json.dumps({
            "type": "session_meta",
            "payload": {"id": codex_session, "cwd": str(self.project), "source": "exec", "originator": "codex_exec"},
        }) + "\n")

        # Fake codex binary implementing app-server stdio hooks/list + config/batchWrite.
        fake_codex = self.root / "fake-codex"
        fake_codex.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
chome = Path(os.environ["CODEX_HOME"])
hpath = chome / "hooks.json"  # Codex keys trust by this path, even through a symlink
key = f"{hpath}:post_tool_use:0:0"
for line in sys.stdin:
    msg = json.loads(line)
    m = msg.get("method")
    rid = msg.get("id")
    if m == "initialize":
        print(json.dumps({"id": rid, "result": {}}), flush=True)
    elif m == "hooks/list":
        data = json.loads(hpath.read_text())
        cmd = data["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
        print(json.dumps({"id": rid, "result": {"data": [{"cwd": "", "hooks": [{
            "key": key, "sourcePath": str(hpath), "command": cmd,
            "currentHash": "sha256:fakehash", "trustStatus": "untrusted",
        }]}]}}), flush=True)
    elif m == "config/batchWrite":
        cfg = chome / "config.toml"
        with cfg.open("a") as out:
            out.write(f'[hooks.state."{key}"]\\ntrusted_hash = "sha256:fakehash"\\n')
        print(json.dumps({"id": rid, "result": {"status": "ok"}}), flush=True)
""")
        fake_codex.chmod(0o755)
        self.env["JAMSESSION_CODEX_BIN"] = str(fake_codex)

        # Unwired codex deliver is refused.
        refused = self.run_cli(command=["python3", HELPER, "deliver", "codex", codex_session, "hi"])
        self.assertEqual(refused.returncode, 3)

        # Install writes hooks.json and trusts it in config.toml idempotently.
        for _ in range(2):
            res = self.run_cli("hooks", "install", str(self.project))
            self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue((codex_home / "hooks.json").is_file())
        self.assertIn("trusted_hash", (codex_home / "config.toml").read_text())

        # Deliver writes inbox note and PostToolUse hook returns additionalContext.
        self.use_cli_on_path()
        delivered = self.run_cli(command=["python3", HELPER, "deliver", "--if-exec", "codex", codex_session, "codeword OSPREY"])
        self.assertEqual(delivered.returncode, 0, delivered.stderr)
        self.assertEqual(len(self.notes()), 1)
        got = self.hook(codex_session, rollout)
        self.assertIn("OSPREY", got)
        self.assertEqual(self.notes(), [])

        # Untrusted hook (config.toml cleared) is refused again.
        (codex_home / "config.toml").write_text("")
        untrusted = self.run_cli(command=["python3", HELPER, "deliver", "--if-exec", "codex", codex_session, "hi"])
        self.assertEqual(untrusted.returncode, 3)

        # A second account home sharing hooks.json and config.toml by symlink needs, and gets, its own trust.
        self.run_cli("hooks", "install", str(self.project))
        work = self.home / ".codex-work"
        work.mkdir()
        for name in ("hooks.json", "config.toml"):
            (work / name).symlink_to(codex_home / name)
        accounts = self.root / "accounts.toml"
        accounts.write_text(f'[codex.personal]\nenv = {{ CODEX_HOME = "{codex_home}" }}\n'
                            f'[codex.work]\nenv = {{ CODEX_HOME = "{work}" }}\n')
        self.env["JAMSESSION_ACCOUNTS"] = str(accounts)
        self.env["CODEX_HOME"] = str(work)
        self.assertEqual(self.run_cli(command=["python3", HELPER, "deliver", "--if-exec", "codex", codex_session, "hi"]).returncode, 3)
        del self.env["CODEX_HOME"]
        self.run_cli("hooks", "install", str(self.project))
        self.assertIn(f'"{work}/hooks.json:post_tool_use:0:0"', (codex_home / "config.toml").read_text())
        self.assertTrue((work / "config.toml").is_symlink())

    def test_grok_agent_host_install_deliver_and_post_tool_use(self):
        grok_session = "44444444-5555-4666-8777-888888888888"
        ah_dir = self.home / ".grok" / "agent-host" / "sessions" / grok_session
        ah_dir.mkdir(parents=True)
        (ah_dir / "meta.json").write_text(json.dumps({
            "sessionId": grok_session,
            "workspacePaths": [str(self.project)],
        }) + "\n")

        # Unwired Grok hook is refused.
        refused = self.run_cli("message", "grok", grok_session, "hello")
        self.assertEqual(refused.returncode, 3)
        self.assertEqual(self.notes(), [])

        # Install wires ~/.grok/hooks/jamsession-inbox.json and message delivers.
        self.assertEqual(self.run_cli("hooks", "install", str(self.project)).returncode, 0)
        sent = self.run_cli("message", "grok", grok_session, "codeword FALCON-GROK")
        self.assertEqual(sent.returncode, 0, sent.stderr)
        self.assertEqual(len(self.notes()), 1)

        self.use_cli_on_path()
        transcript = (self.home / ".grok" / "agent-host" / "projects" / "p"
                      / "agent-transcripts" / grok_session / f"{grok_session}.jsonl")
        got = self.hook(grok_session, transcript)
        self.assertIn("FALCON-GROK", got)
        self.assertEqual(self.notes(), [])

    def test_grok_multiple_homes_install_deliver_and_lookup(self):
        accounts = self.home / ".agents" / "jamsession" / "accounts.toml"
        accounts.parent.mkdir(parents=True, exist_ok=True)
        accounts.write_text(
            '[grok.heavy]\nenv = { GROK_HOME = "~/.grok" }\n\n'
            '[grok.cursor]\nenv = { GROK_HOME = "~/.grok-cursor" }\n'
        )
        self.env["JAMSESSION_ACCOUNTS"] = str(accounts)
        (self.home / ".grok").mkdir(parents=True, exist_ok=True)
        cursor_home = self.home / ".grok-cursor"
        grok_session = "77777777-8888-4999-aaaa-bbbbbbbbbbbb"
        ah_dir = cursor_home / "agent-host" / "sessions" / grok_session
        ah_dir.mkdir(parents=True)
        (ah_dir / "meta.json").write_text(json.dumps({
            "sessionId": grok_session,
            "workspacePaths": [str(self.project)],
        }) + "\n")

        # Even if ~/.grok has the hook, ~/.grok-cursor without the hook is refused.
        default_hook = self.home / ".grok" / "hooks" / "jamsession-inbox.json"
        default_hook.parent.mkdir(parents=True, exist_ok=True)
        default_hook.write_text(json.dumps({"hooks": {"PostToolUse": [{"hooks": [{"type": "command", "command": "jamsession_hooks.py run"}]}]}}))
        refused = self.run_cli("message", "grok:cursor", grok_session, "hello")
        self.assertEqual(refused.returncode, 3)
        self.assertIn(".grok-cursor/hooks/jamsession-inbox.json", refused.stderr)

        # `known` discovers the session across GROK_HOME accounts.
        found = self.run_cli(command=["python3", HELPER, "known", grok_session])
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertIn("grok\t", found.stdout)
        self.assertIn(".grok-cursor", found.stdout)

        # `hooks install` wires ~/.grok-cursor/hooks/jamsession-inbox.json, and delivery succeeds.
        installed = self.run_cli("hooks", "install", str(self.project))
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertTrue((cursor_home / "hooks" / "jamsession-inbox.json").is_file())
        sent = self.run_cli("message", "grok:cursor", grok_session, "codeword CURSOR-GROK")
        self.assertEqual(sent.returncode, 0, sent.stderr)
        self.assertEqual(len(self.notes()), 1)

        self.use_cli_on_path()
        transcript = (cursor_home / "agent-host" / "projects" / "p"
                      / "agent-transcripts" / grok_session / f"{grok_session}.jsonl")
        got = self.hook(grok_session, transcript)
        self.assertIn("CURSOR-GROK", got)
        self.assertEqual(self.notes(), [])

    def test_cursor_install_deliver_and_post_tool_use_additional_context(self):
        cursor_session = "55555555-6666-4777-8888-999999999999"
        chat_dir = self.home / ".cursor" / "chats" / "abcd1234" / cursor_session
        chat_dir.mkdir(parents=True)
        (chat_dir / "store.db").write_bytes(b"")

        # Unwired Cursor hook is refused.
        refused = self.run_cli("message", "cursor", cursor_session, "hello")
        self.assertEqual(refused.returncode, 3)
        self.assertEqual(self.notes(), [])

        # Merge into existing ~/.cursor/hooks.json idempotently.
        cursor_hooks = self.home / ".cursor" / "hooks.json"
        cursor_hooks.write_text(json.dumps({
            "version": 1,
            "hooks": {"stop": [{"command": "true"}], "postToolUse": [{"command": "true"}]},
        }) + "\n")
        for _ in range(2):
            res = self.run_cli("hooks", "install", str(self.project))
            self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(cursor_hooks.read_text())
        self.assertEqual(data["version"], 1)
        self.assertEqual(len(data["hooks"]["stop"]), 1)
        self.assertEqual(len(data["hooks"]["postToolUse"]), 2)
        self.assertIn("jamsession_hooks.py", data["hooks"]["postToolUse"][1]["command"])

        # Direct message + broadcast delivered via Cursor postToolUse additional_context.
        sent = self.run_cli("message", "cursor", cursor_session, "codeword HAWK-CURSOR")
        self.assertEqual(sent.returncode, 0, sent.stderr)
        bcast = self.run_cli("inbox", "--broadcast", str(self.project), "write", "archie", "--expires", "2h", "--subject", "cursor notice", "cursor notice")
        self.assertEqual(bcast.returncode, 0, bcast.stderr)

        self.use_cli_on_path()
        payload = {
            "conversation_id": cursor_session,
            "session_id": cursor_session,
            "hook_event_name": "postToolUse",
            "workspace_roots": [str(self.project)],
            "cursor_version": "2026.11.22",
        }
        got = self.run_cli(command=["python3", HELPER, "run"], cwd=self.sender, stdin=json.dumps(payload))
        self.assertEqual(got.returncode, 0, got.stderr)
        out = json.loads(got.stdout)
        self.assertNotIn("hookSpecificOutput", out)
        self.assertIn("HAWK-CURSOR", out["additional_context"])
        self.assertIn("cursor notice", out["additional_context"])
        self.assertEqual(self.notes(), [])

        # Silent when no notes remain.
        empty = self.run_cli(command=["python3", HELPER, "run"], cwd=self.sender, stdin=json.dumps(payload))
        self.assertEqual((empty.returncode, empty.stdout), (0, ""))

    def test_muse_install_exec_fallback_and_post_tool_use(self):
        muse_session = "66666666-7777-4888-8999-aaaaaaaaaaaa"
        log_dir = self.home / ".local" / "share" / "muse" / "sessions" / "2026" / "11" / "30" / muse_session
        log_dir.mkdir(parents=True)
        (log_dir / "session.jsonl").write_text("{}\n")

        # Existing ~/.config/muse/settings.json is preserved when merging PostToolUse.
        muse_settings = self.home / ".config" / "muse" / "settings.json"
        muse_settings.parent.mkdir(parents=True)
        muse_settings.write_text(json.dumps({"schema_version": 1, "provider": "meta"}) + "\n")

        # Fake muse binary returning target_surface_excluded for exec, target_not_found for closed.
        fake_muse = self.root / "fake-muse"
        fake_muse.write_text("""#!/usr/bin/env python3
import json, os, sys
mode = os.environ.get("FAKE_MUSE_MODE", "excluded")
if mode == "excluded":
    print(json.dumps({"schema_version": 1, "status": "unavailable", "error_code": "target_surface_excluded", "receipts": []}))
    sys.exit(1)
print(json.dumps({"schema_version": 1, "status": "target_gone", "error_code": "target_not_found", "receipts": []}))
sys.exit(1)
""")
        fake_muse.chmod(0o755)
        self.env["JAMSESSION_MUSE_BIN"] = str(fake_muse)

        # Unwired Muse hook refuses fallback on target_surface_excluded.
        self.env["FAKE_MUSE_MODE"] = "excluded"
        refused = self.run_cli("message", "muse", muse_session, "hello")
        self.assertEqual(refused.returncode, 3)
        self.assertEqual(self.notes(), [])

        # Install merges PostToolUse into ~/.config/muse/settings.json idempotently.
        for _ in range(2):
            res = self.run_cli("hooks", "install", str(self.project))
            self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(muse_settings.read_text())
        self.assertEqual(data["provider"], "meta")
        self.assertEqual(len(data["hooks"]["PostToolUse"]), 1)

        # Closed session (target_not_found) errors without writing an inbox note.
        self.env["FAKE_MUSE_MODE"] = "gone"
        gone = self.run_cli("message", "muse", muse_session, "hello")
        self.assertEqual(gone.returncode, 1)
        self.assertIn("target_not_found", gone.stdout)
        self.assertEqual(self.notes(), [])

        # Live headless muse exec (target_surface_excluded) falls back to inbox hook.
        self.env["FAKE_MUSE_MODE"] = "excluded"
        sent = self.run_cli("message", "muse", muse_session, "codeword OSPREY-MUSE")
        self.assertEqual(sent.returncode, 0, sent.stderr)
        self.assertEqual(len(self.notes()), 1)

        self.use_cli_on_path()
        got = self.hook(muse_session)
        self.assertIn("OSPREY-MUSE", got)
        self.assertEqual(self.notes(), [])

    def test_copilot_install_deliver_and_post_tool_use_additional_context(self):
        copilot_session = "77777777-8888-4999-8aaa-bbbbbbbbbbbb"
        state_dir = self.home / ".copilot" / "session-state" / copilot_session
        state_dir.mkdir(parents=True)
        (state_dir / "events.jsonl").write_text("{}\n")

        # Unwired Copilot hook is refused.
        refused = self.run_cli("message", "copilot", copilot_session, "hello")
        self.assertEqual(refused.returncode, 3)
        self.assertEqual(self.notes(), [])

        # Install writes ~/.copilot/hooks/jamsession-inbox.json idempotently.
        for _ in range(2):
            res = self.run_cli("hooks", "install", str(self.project))
            self.assertEqual(res.returncode, 0, res.stderr)
        cp_hook = self.home / ".copilot" / "hooks" / "jamsession-inbox.json"
        self.assertTrue(cp_hook.is_file())
        data = json.loads(cp_hook.read_text())
        self.assertEqual(data["version"], 1)
        self.assertIn("jamsession_hooks.py", data["hooks"]["postToolUse"][0]["bash"])

        sent = self.run_cli("message", "copilot", copilot_session, "codeword KESTREL-CP")
        self.assertEqual(sent.returncode, 0, sent.stderr)
        self.use_cli_on_path()

        # Subagent call (camelCase agentId) leaves note for the parent.
        sub_payload = {
            "sessionId": copilot_session,
            "agentId": "sub-1",
            "cwd": str(self.project),
            "toolName": "bash",
            "toolResult": {"resultType": "success"},
        }
        sub = self.run_cli(command=["python3", HELPER, "run"], cwd=self.project, stdin=json.dumps(sub_payload))
        self.assertEqual((sub.returncode, sub.stdout), (0, ""))
        self.assertEqual(len(self.notes()), 1)

        # Native Copilot postToolUse payload returns top-level additionalContext.
        cp_payload = {
            "sessionId": copilot_session,
            "cwd": str(self.project),
            "toolName": "bash",
            "toolResult": {"resultType": "success"},
        }
        got = self.run_cli(command=["python3", HELPER, "run"], cwd=self.project, stdin=json.dumps(cp_payload))
        self.assertEqual(got.returncode, 0, got.stderr)
        out = json.loads(got.stdout)
        self.assertNotIn("hookSpecificOutput", out)
        self.assertIn("KESTREL-CP", out["additionalContext"])
        self.assertEqual(self.notes(), [])

        # Copilot running a repo's .claude/settings.json PostToolUse also gets top-level additionalContext.
        self.assertEqual(self.run_cli("message", "copilot", copilot_session, "via claude settings").returncode, 0)
        claude_shaped = {
            "hook_event_name": "PostToolUse",
            "session_id": copilot_session,
            "cwd": str(self.project),
            "tool_name": "Bash",
            "tool_result": {"result_type": "success"},
        }
        cp_env = dict(self.env, COPILOT_HOOK_DIR=str(self.project / ".claude"))
        got2 = subprocess.run(["python3", HELPER, "run"], cwd=self.project, env=cp_env,
                              input=json.dumps(claude_shaped), capture_output=True, text=True, timeout=30)
        self.assertEqual(got2.returncode, 0, got2.stderr)
        out2 = json.loads(got2.stdout)
        self.assertNotIn("hookSpecificOutput", out2)
        self.assertIn("via claude settings", out2["additionalContext"])
        self.assertEqual(self.notes(), [])


if __name__ == "__main__":
    unittest.main()
