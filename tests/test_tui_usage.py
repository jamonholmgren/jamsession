"""Provider cleanup must stay bounded even when the native process cannot exit."""

import contextlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, call, patch


spec = importlib.util.spec_from_file_location(
    "usage_reader", Path(__file__).resolve().parents[1] / "usage/jamsession_tui_usage.py"
)
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)


class AntigravityQuotaTests(unittest.TestCase):
    def test_native_quota_keeps_each_group_and_limit_with_literal_resets(self):
        text = ('Gemini Models\tWeekly Limit Remaining\t13%\t2026-12-08T06:04:18Z\n'
                'Gemini Models\tFive Hour Limit Remaining\t95%\t2026-12-05T10:04:18Z\n'
                'Claude and GPT models\tWeekly Limit Remaining\t100%\t1970-01-01T00:00:00Z\n'
                'Claude and GPT models\tFive Hour Limit Remaining\t100%\t1970-01-01T00:00:00Z\n')
        result = reader.antigravity_usage_text(text)
        self.assertIn('Quota: gemini_models_weekly|Gemini Models (weekly)\n87% used\nResets: 2026-12-08T06:04:18Z', result)
        self.assertIn('Quota: gemini_models_five_hour|Gemini Models (5-hour)\n5% used', result)
        self.assertIn('Quota: claude_and_gpt_models_weekly|Claude and GPT models (weekly)\n0% used\nResets: 2026-12-08T06:04:18Z', result)
        self.assertIn('Quota: claude_and_gpt_models_five_hour|Claude and GPT models (5-hour)\n0% used\nResets: not exposed', result)
        self.assertNotIn('1970', result)

    def test_invalid_quota_is_not_reported(self):
        for percent in ('101%', '-1%', 'nan%', 'unknown'):
            self.assertIsNone(reader.antigravity_usage_text(f'Gemini Models\tWeekly Limit Remaining\t{percent}\t2026-10-20T06:59:20Z'))

    def test_muse_cli_usage_becomes_window_lines(self):
        text = "Tier: Muse Code High Usage\nWindow: 3% used, resets in 4h 58m\nWeekly: 97% used, resets in 3d 22h\n"
        self.assertEqual(reader.muse_cli_usage_text(text), "Subscription window\n3% used\nResets: in 4h 58m\nSubscription weekly\n97% used\nResets: in 3d 22h")
        self.assertIsNone(reader.muse_cli_usage_text("Not signed in\n"))

    def test_copilot_plan_keeps_its_reset(self):
        screen = Mock(text=Mock(return_value="Plan       ■■■■ 3% used • resets in 21 days\n           57 / 1,500 AIC"))
        self.assertEqual(reader.visible_usage("copilot", screen), "Plan\n3% used · Resets: in 21d")

    def test_session_tokens_are_not_quota(self):
        self.assertIsNone(reader.antigravity_usage_text('Total tokens: 12345'))

    def test_json_report_keeps_a_spent_group_and_skips_its_disabled_limit(self):
        payload = {"command": {"data": {"groups": [
            {"name": "Gemini Models", "buckets": [
                {"window": "weekly", "remaining_fraction": 0.9, "reset_time": "2026-12-12T22:00:23Z"},
                {"window": "5h", "remaining_fraction": 0.975, "reset_time": "2026-12-08T02:22:50Z"}]},
            {"name": "Claude and GPT models", "buckets": [
                {"window": "weekly", "remaining_fraction": 0, "reset_time": "2026-12-12T06:30:56Z"},
                {"window": "5h", "disabled": True, "remaining_fraction": 1}]}]}}}
        result = reader.antigravity_json_text(payload)
        self.assertIn('Quota: claude_and_gpt_models_weekly|Claude and GPT models (weekly)\n100% used', result)
        self.assertIn('Quota: gemini_models_five_hour|Gemini Models (5-hour)\n2.5% used', result)
        self.assertNotIn('claude_and_gpt_models_five_hour', result)

    def test_claude_print_usage_becomes_window_lines(self):
        result = reader.claude_print_text({"is_error": False, "result":
            "You are currently using your subscription\n\nCurrent week (all models): 9% used · day 7 of 7 · resets Dec 14 at 6am (America/Los_Angeles)\n"
            "Current week (Fable): 3% used · resets Dec 14 at 6am (America/Los_Angeles)\n  75%  Start fresh when you switch tasks"})
        self.assertEqual(result, 'Current week (all models)\n9% used\nResets: Dec 14 at 6am (America/Los_Angeles)\n'
                                 'Current week (Fable)\n3% used\nResets: Dec 14 at 6am (America/Los_Angeles)')
        self.assertIsNone(reader.claude_print_text({"is_error": True, "result": "Current session: 3% used"}))

    def test_claude_usage_reads_print_mode_json_without_a_screen(self):
        payload = '{"is_error": false, "result": "Current week (all models): 9% used \u00b7 resets Dec 14 at 6am"}'
        out = io.StringIO()
        with patch.object(reader.subprocess, 'run', return_value=Mock(returncode=0, stdout=payload)) as run, \
                contextlib.redirect_stdout(out):
            self.assertEqual(reader.claude_usage('claude', 5), 0)
        self.assertEqual(run.call_args.args[0], ['claude', '-p', '--output-format', 'json', '/usage'])
        self.assertIn('9% used', out.getvalue())

    def test_invalid_reset_is_not_reported(self):
        self.assertIsNone(reader.antigravity_usage_text('Gemini Models\tWeekly Limit Remaining\t88%\tnot-a-date'))

    def test_headless_reader_uses_only_native_usage_in_disposable_cwd(self):
        process = Mock(returncode=0)
        process.communicate.return_value = ('Gemini Models\tWeekly Limit Remaining\t88%\t2026-10-20T06:59:20Z', '')
        with patch.object(reader, 'antigravity_json_usage', return_value=None), \
                patch.object(reader.subprocess, 'Popen', return_value=process) as launch, patch.object(reader, 'stop_process') as stop, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(reader.antigravity_usage('agy', 5), 0)
        self.assertEqual(launch.call_args.args[0], ['agy', '-p', '/usage', '--print-timeout', '5s'])
        self.assertEqual(launch.call_args.kwargs['stdin'], subprocess.DEVNULL)
        self.assertIn('jamsession-agy-usage-', launch.call_args.kwargs['cwd'])
        process.communicate.assert_called_once_with(timeout=5)
        stop.assert_called_once_with(process)

    def test_headless_timeout_cleans_up_and_never_guesses_quota(self):
        process = Mock()
        process.communicate.side_effect = subprocess.TimeoutExpired('agy', 5)
        with patch.object(reader, 'antigravity_json_usage', return_value=None), \
                patch.object(reader.subprocess, 'Popen', return_value=process), patch.object(reader, 'stop_process') as stop:
            self.assertEqual(reader.antigravity_usage('agy', 5), 1)
        stop.assert_called_once_with(process)


class DevinQuotaTests(unittest.TestCase):
    PANEL = (' Usage\n'
             ' Daily                ■■■■■■■■  0% used · resets in 2h 4m\n'
             ' Weekly               ■■■■■■■■  100% used · resets in 1d 2h\n'
             ' Extra usage balance  $10407.22\n')

    def test_usage_panel_reports_daily_weekly_and_balance(self):
        self.assertEqual(reader.devin_usage_text(self.PANEL),
                         'Quota: devin_daily|Daily\n0% used\nResets: in 2h 4m\n'
                         'Quota: devin_weekly|Weekly\n100% used\nResets: in 1d 2h\n'
                         'Extra usage balance: $10407.22')

    def test_startup_banner_alone_is_not_the_usage_panel(self):
        banner = ' Teams · 0% remaining (resets in 1d 2h)\n'
        self.assertIsNone(reader.devin_usage_text(banner))
        self.assertIn('100% used', reader.devin_banner_text(banner))


class GrokQuotaTests(unittest.TestCase):
    def test_monthly_and_weekly_json_format_cleanly(self):
        monthly = reader.grok_usage_text({
            "status": "ok",
            "plan": "Team",
            "period": "monthly",
            "usedPercent": 0.04,
            "resetsAt": "2026-12-06T20:43:34Z",
        })
        self.assertEqual(monthly, "Monthly limit (Team)\n0.04% used\nResets: 2026-12-06T20:43:34Z")
        weekly = reader.grok_usage_text({
            "status": "ok",
            "plan": "Pro",
            "period": "weekly",
            "usedPercent": 35,
        })
        self.assertEqual(weekly, "Weekly limit (Pro)\n35% used\nResets: not exposed")

    def test_non_ok_or_invalid_grok_payload_is_not_reported(self):
        for payload in (
            {"status": "managedByTeam"},
            {"status": "apiKey"},
            {"status": "ok", "period": "monthly", "usedPercent": 101},
            {"status": "ok", "period": "daily", "usedPercent": 10},
            {"status": "ok", "period": "monthly", "usedPercent": True},
        ):
            self.assertIsNone(reader.grok_usage_text(payload))

    def test_grok_usage_runs_headless_cli_with_unify_suppressed_and_never_opens_pty(self):
        process = Mock(returncode=0)
        process.communicate.return_value = (
            '{"status":"ok","plan":"Team","period":"monthly","usedPercent":4,"resetsAt":"2026-12-06T20:43:34Z"}',
            "",
        )
        stdout = io.StringIO()
        with (
            patch.object(reader.sys, "argv", ["jamsession_tui_usage.py", "grok", "grok", "5"]),
            patch.object(reader.subprocess, "Popen", return_value=process) as launch,
            patch.object(reader.pty, "openpty", side_effect=AssertionError("must not spawn Grok TUI")),
            patch.object(reader, "stop_process") as stop,
            contextlib.redirect_stdout(stdout),
        ):
            self.assertEqual(reader.main(), 0)
        self.assertEqual(launch.call_args.args[0], ["grok", "usage", "--json"])
        self.assertEqual(launch.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(launch.call_args.kwargs["env"].get("GROK_UNIFY_ASK"), "0")
        self.assertIn("Monthly limit (Team)", stdout.getvalue())
        stop.assert_called_once_with(process)

    def test_grok_usage_timeout_cleans_up_without_tui_fallback(self):
        process = Mock()
        process.communicate.side_effect = subprocess.TimeoutExpired("grok", 5)
        with (
            patch.object(reader.sys, "argv", ["jamsession_tui_usage.py", "grok", "grok", "5"]),
            patch.object(reader.subprocess, "Popen", return_value=process),
            patch.object(reader.pty, "openpty", side_effect=AssertionError("must not fall back to TUI")),
            patch.object(reader, "stop_process") as stop,
        ):
            self.assertEqual(reader.main(), 1)
        stop.assert_called_once_with(process)

    def test_grok_screen_usage_parses_modal_and_rejects_incomplete_text(self):
        sample_screen = (
            "              ┌──────────────────────────────────────────── [✗] ─┐\n"
            "              │  Context usage  Usage limit  Session info        │\n"
            "              │──────────────────────────────────────────────────│\n"
            "              │  Weekly limit (SuperGrok Heavy)                  │\n"
            "              │                                                  │\n"
            "              │  ██░░░░░░░░░░░░░░░░░░░░░░░░░░░░  8%              │\n"
            "              │  Resets: December 6, 21:12                       │ut] [Opt in]\n"
            "              │                                                  │\n"
            "              │  Session usage: no model calls yet in this       │\n"
            "              └──────────────────────────────────────────────────┘\n"
        )
        screen = reader.Screen()
        screen.feed(sample_screen.replace("\n", "\r\n"))
        self.assertEqual(
            reader.visible_usage("grok", screen),
            "Weekly limit (SuperGrok Heavy)\n8% used\nResets: December 6, 21:12",
        )
        self.assertEqual(
            reader.grok_screen_usage_text(sample_screen),
            "Weekly limit (SuperGrok Heavy)\n8% used\nResets: December 6, 21:12",
        )
        redrawn = "│ Weekly imit (SuperGrok Heavy) │\n│ 12.5% │\n│ Resets: Dec 6, 21:12 │\n"
        self.assertEqual(
            reader.grok_screen_usage_text(redrawn),
            "Weekly limit (SuperGrok Heavy)\n12.5% used\nResets: Dec 6, 21:12",
        )
        monthly = "│ Monthly limit (Pro) │\n│ 35% │\n│ Resets: January 1, 00:00 │\n"
        self.assertEqual(
            reader.grok_screen_usage_text(monthly),
            "Monthly limit (Pro)\n35% used\nResets: January 1, 00:00",
        )
        for bad in (
            "Session usage: no model calls yet in this session.",
            "Weekly limit (SuperGrok Heavy)\n105%\nResets: December 6, 21:12",
            "Weekly limit (SuperGrok Heavy)\n8%\nResets: Dec",
            "Weekly limit (SuperGrok Heavy)\n8%",
        ):
            self.assertIsNone(reader.grok_screen_usage_text(bad))

    def test_grok_tui_cache_respects_ttl_and_grok_home_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = str(Path(tmp) / "usage.json")
            home_a = str(Path(tmp) / "home-a")
            home_b = str(Path(tmp) / "home-b")
            expected = "Weekly limit (SuperGrok Heavy)\n8% used\nResets: December 6, 21:12"
            with patch.dict(os.environ, {"JAMSESSION_USAGE_CACHE": cache_file, "GROK_HOME": home_a}, clear=False):
                reader.write_grok_tui_cache("/fake/grok", expected, now=1000.0)
                self.assertEqual(reader.read_grok_tui_cache("/fake/grok", now=4599.0), expected)
                self.assertIsNone(reader.read_grok_tui_cache("/fake/grok", now=4600.0))
            with patch.dict(os.environ, {"JAMSESSION_USAGE_CACHE": cache_file, "GROK_HOME": home_b}, clear=False):
                self.assertIsNone(reader.read_grok_tui_cache("/fake/grok", now=1001.0))

    def test_grok_acp_billing_text_parses_weekly_monthly_and_rejects_invalid(self):
        weekly = reader.grok_acp_billing_text({
            "config": {
                "creditUsagePercent": 8.0,
                "currentPeriod": {
                    "type": "USAGE_PERIOD_TYPE_WEEKLY",
                    "start": "2026-11-30T05:12:33.892395+00:00",
                    "end": "2026-12-07T05:12:33.892395+00:00",
                },
                "billingPeriodEnd": "2026-12-07T05:12:33.892395+00:00",
            },
            "subscription_tier": "SuperGrok Heavy",
        })
        self.assertEqual(weekly, "Weekly limit (SuperGrok Heavy)\n8% used\nResets: 2026-12-07T05:12:33Z")
        monthly = reader.grok_acp_billing_text({
            "config": {
                "creditUsagePercent": 12.5,
                "currentPeriod": {"type": "USAGE_PERIOD_TYPE_MONTHLY"},
                "billingPeriodEnd": "2027-01-01T00:00:00Z",
            },
            "subscription_tier": "Pro",
        })
        self.assertEqual(monthly, "Monthly limit (Pro)\n12.5% used\nResets: 2027-01-01T00:00:00Z")
        for bad in (
            None,
            {},
            {"config": {"creditUsagePercent": 101, "currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY"}}},
            {"config": {"creditUsagePercent": True, "currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY"}}},
            {"config": {"creditUsagePercent": 8.0, "currentPeriod": {"type": "USAGE_PERIOD_TYPE_UNKNOWN"}}},
        ):
            self.assertIsNone(reader.grok_acp_billing_text(bad))

    def test_grok_usage_unsupported_cli_prefers_acp_billing_without_opening_pty(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_bin = tmp_path / "fake-grok-acp"
            fake_bin.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "if len(sys.argv) > 1 and sys.argv[1] == 'usage':\n"
                "    sys.stderr.write(\"Error: `grok usage` can't show your plan's usage here yet. Run /usage inside grok instead.\\n\")\n"
                "    raise SystemExit(1)\n"
                "if sys.argv[1:4] == ['agent', '--no-leader', 'stdio']:\n"
                "    assert os.environ.get('GROK_UNIFY_ASK') == '0'\n"
                "    for line in sys.stdin:\n"
                "        msg = json.loads(line)\n"
                "        if msg.get('method') == 'initialize':\n"
                "            print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'protocolVersion': 1}}), flush=True)\n"
                "        elif msg.get('method') == '_x.ai/billing':\n"
                "            print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {\n"
                "                'config': {\n"
                "                    'creditUsagePercent': 8.0,\n"
                "                    'currentPeriod': {\n"
                "                        'type': 'USAGE_PERIOD_TYPE_WEEKLY',\n"
                "                        'end': '2026-12-07T05:12:33.892395+00:00',\n"
                "                    },\n"
                "                },\n"
                "                'subscription_tier': 'SuperGrok Heavy',\n"
                "            }}), flush=True)\n"
                "            break\n"
                "    raise SystemExit(0)\n"
                "raise SystemExit(2)\n"
            )
            fake_bin.chmod(0o755)
            stdout = io.StringIO()
            with (
                patch.dict(os.environ, {"JAMSESSION_USAGE_CACHE": str(tmp_path / "usage.json"), "GROK_HOME": str(tmp_path / "heavy")}, clear=False),
                patch.object(reader.sys, "argv", ["jamsession_tui_usage.py", "grok", str(fake_bin), "10"]),
                patch.object(reader.pty, "openpty", side_effect=AssertionError("ACP billing must not spawn TUI")),
                contextlib.redirect_stdout(stdout),
            ):
                self.assertEqual(reader.main(), 0)
            self.assertEqual(
                stdout.getvalue().strip(),
                "Weekly limit (SuperGrok Heavy)\n8% used\nResets: 2026-12-07T05:12:33Z",
            )

    def test_grok_usage_unsupported_cli_uses_cache_without_opening_pty(self):
        process = Mock(returncode=1)
        process.communicate.return_value = (
            "",
            "Error: `grok usage` can't show your plan's usage here yet. Run /usage inside grok instead.\n",
        )
        cached = "Weekly limit (SuperGrok Heavy)\n8% used\nResets: December 6, 21:12"
        stdout = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            env = {"JAMSESSION_USAGE_CACHE": str(Path(tmp) / "usage.json"), "GROK_HOME": str(Path(tmp) / "heavy")}
            with (
                patch.dict(os.environ, env, clear=False),
                patch.object(reader.sys, "argv", ["jamsession_tui_usage.py", "grok", "grok", "5"]),
                patch.object(reader.subprocess, "Popen", return_value=process),
                patch.object(reader, "grok_acp_billing", return_value=3),
                patch.object(reader.pty, "openpty", side_effect=AssertionError("fresh cache must not spawn TUI")),
                patch.object(reader, "stop_process") as stop,
                contextlib.redirect_stdout(stdout),
            ):
                reader.write_grok_tui_cache("grok", cached)
                self.assertEqual(reader.main(), 0)
        self.assertEqual(stdout.getvalue().strip(), cached)
        stop.assert_called_once_with(process)

    def test_grok_usage_unsupported_cli_falls_back_to_tui_and_caches_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_bin = tmp_path / "fake-grok"
            tui_runs = tmp_path / "tui-runs"
            fake_bin.write_text(
                "#!/usr/bin/env python3\n"
                "import os, sys, termios, tty\n"
                "if len(sys.argv) > 1 and sys.argv[1] == 'usage':\n"
                "    sys.stderr.write(\"Error: `grok usage` can't show your plan's usage here yet. Run /usage inside grok instead.\\n\")\n"
                "    raise SystemExit(1)\n"
                "if len(sys.argv) > 1 and sys.argv[1] == 'agent':\n"
                "    raise SystemExit(1)\n"
                f"with open({str(tui_runs)!r}, 'a') as f:\n"
                "    f.write(os.environ.get('GROK_UNIFY_ASK', '') + '\\n')\n"
                "fd = sys.stdin.fileno()\n"
                "tty.setraw(fd)\n"
                "sys.stdout.write('\\x1b[2J\\x1b[HDo you trust the contents of this directory?\\r\\nYes, proceed\\r\\n')\n"
                "sys.stdout.flush()\n"
                "ch = os.read(fd, 16)\n"
                "sys.stdout.write('\\x1b[2J\\x1b[H│ ❯ │\\r\\n')\n"
                "sys.stdout.flush()\n"
                "buf = b''\n"
                "while b'\\r' not in buf:\n"
                "    chunk = os.read(fd, 64)\n"
                "    if not chunk:\n"
                "        break\n"
                "    buf += chunk\n"
                "if b'/usage' in buf:\n"
                "    sys.stdout.write(\n"
                "        '\\x1b[2J\\x1b[H'\n"
                "        '│  Weekly limit (SuperGrok Heavy)  │\\r\\n'\n"
                "        '│  ██░░░░░░░░  8%                  │\\r\\n'\n"
                "        '│  Resets: December 6, 21:12       │\\r\\n'\n"
                "    )\n"
                "    sys.stdout.flush()\n"
                "    import time; time.sleep(5)\n"
            )
            fake_bin.chmod(0o755)
            env = {
                "JAMSESSION_USAGE_CACHE": str(tmp_path / "usage.json"),
                "GROK_HOME": str(tmp_path / "grok-heavy"),
            }
            expected = "Weekly limit (SuperGrok Heavy)\n8% used\nResets: December 6, 21:12"
            with patch.dict(os.environ, env, clear=False):
                out1 = io.StringIO()
                with (
                    patch.object(reader.sys, "argv", ["jamsession_tui_usage.py", "grok", str(fake_bin), "10"]),
                    contextlib.redirect_stdout(out1),
                ):
                    self.assertEqual(reader.main(), 0)
                self.assertEqual(out1.getvalue().strip(), expected)
                # Second call uses the 1h cache and does not launch the TUI again.
                out2 = io.StringIO()
                with (
                    patch.object(reader.sys, "argv", ["jamsession_tui_usage.py", "grok", str(fake_bin), "10"]),
                    contextlib.redirect_stdout(out2),
                ):
                    self.assertEqual(reader.main(), 0)
                self.assertEqual(out2.getvalue().strip(), expected)
            self.assertEqual(tui_runs.read_text().splitlines(), ["0"])

    def test_grok_usage_unsupported_cli_returns_3_when_tui_exits_without_modal(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_bin = tmp_path / "fake-grok-no-modal"
            fake_bin.write_text(
                "#!/bin/sh\n"
                "if [ \"${1:-}\" = usage ]; then\n"
                "  echo \"Error: \\`grok usage\\` can't show your plan's usage here yet. Run /usage inside grok instead.\" >&2\n"
                "  exit 1\n"
                "fi\n"
                "exit 0\n"
            )
            fake_bin.chmod(0o755)
            env = {
                "JAMSESSION_USAGE_CACHE": str(tmp_path / "usage.json"),
                "GROK_HOME": str(tmp_path / "grok-heavy"),
            }
            with (
                patch.dict(os.environ, env, clear=False),
                patch.object(reader.sys, "argv", ["jamsession_tui_usage.py", "grok", str(fake_bin), "5"]),
            ):
                self.assertEqual(reader.main(), 3)


class ClaudeModelsTests(unittest.TestCase):
    PROMPT = r"""
sys.stdout.write('\x1b[2J\x1b[H❯ Try "edit <filepath> to..."\r\n⏸ plan mode on\r\n')
sys.stdout.flush()
"""
    MODEL_MENU = r"""
buf = b''
while b'\r' not in buf:
    chunk = os.read(fd, 64)
    if not chunk:
        break
    buf += chunk
open(log, 'ab').write(buf)
if b'/model' in buf:
    sys.stdout.write('\x1b[2J\x1b[H Select model\r\n'
                     ' ❯ 1. Default (recommended) ✔  Opus for complex work\r\n'
                     '   2. Sonnet                   Sonnet for daily tasks\r\n'
                     ' Enter to set as default\r\n')
    sys.stdout.flush()
time.sleep(30)
"""

    def run_fake(self, body):
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "fake-claude"
            log = Path(tmp) / "keys"
            fake_bin.write_text(
                "#!/usr/bin/env python3\n"
                "import os, sys, time, tty\n"
                f"log = {str(log)!r}\n"
                "fd = sys.stdin.fileno()\n"
                "tty.setraw(fd)\n" + body
            )
            fake_bin.chmod(0o755)
            out, err = io.StringIO(), io.StringIO()
            started = time.monotonic()
            with (
                patch.object(reader.sys, "argv", ["jamsession_tui_usage.py", "claude-models", str(fake_bin), "20"]),
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                status = reader.main()
            keys = log.read_bytes() if log.exists() else b""
            return status, out.getvalue(), err.getvalue(), keys, time.monotonic() - started

    def test_prompt_without_trust_dialog_sends_model(self):
        status, out, _, keys, _ = self.run_fake(self.PROMPT + self.MODEL_MENU)
        self.assertEqual(status, 0)
        self.assertEqual(out.strip(), "default - Opus for complex work\nsonnet - Sonnet for daily tasks")
        self.assertEqual(keys, b"/model\r")

    def test_trust_dialog_is_accepted_before_model(self):
        trust = r"""
sys.stdout.write('\x1b[2J\x1b[HDo you trust the files in this folder?\r\n'
                 ' ❯ 1. No, exit\r\n   2. Yes, I trust this folder\r\n')
sys.stdout.flush()
answer = b''
while b'\r' not in answer:
    answer += os.read(fd, 16)
open(log, 'ab').write(answer)
if answer != b'\x1b[B\r':
    raise SystemExit(1)
"""
        status, out, _, keys, _ = self.run_fake(trust + self.PROMPT + self.MODEL_MENU)
        self.assertEqual(status, 0)
        self.assertIn("sonnet - Sonnet for daily tasks", out)
        self.assertEqual(keys, b"\x1b[B\r/model\r")

    def test_onboarding_theme_picker_fails_fast_with_fix(self):
        picker = r"""
sys.stdout.write("\x1b[2J\x1b[HLet's get started.\r\n"
                 'Choose the text style that looks best with your terminal\r\n ❯ 1. Dark mode ✔\r\n')
sys.stdout.flush()
time.sleep(30)
"""
        status, out, err, keys, elapsed = self.run_fake(picker)
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertIn("first-run setup", err)
        self.assertEqual(keys, b"")
        self.assertLess(elapsed, 5)


class ScreenTests(unittest.TestCase):
    def test_kitty_keyboard_and_parameterized_s_do_not_touch_saved_cursor(self):
        screen = reader.Screen()
        screen.feed("\x1b[3;5Hsaved\x1b[s\x1b[10;1H")
        screen.feed("\x1b[?u\x1b[>5u\x1b[<u")
        self.assertEqual((screen.row, screen.column), (9, 0))
        screen.feed("\x1b[1;40s")
        screen.feed("\x1b[u")
        self.assertEqual((screen.row, screen.column), (2, 9))
        screen.feed("X")
        self.assertIn("savedX", screen.text())


class ClaudeModelPickerTests(unittest.TestCase):
    def picker(self, footer):
        screen = reader.Screen()
        lines = [
            "Select model",
            "",
            "\u276f 1. Default (recommended)  Opus 5.5 \u00b7 Most capable for complex work",
            "  2. Opus 5.5  Most capable for complex work",
            "  3. Sonnet 5.5  Best for everyday tasks",
            "",
            footer,
        ]
        screen.feed("\r\n".join(lines))
        return screen

    def test_current_footer_is_parsed(self):
        screen = self.picker("\u2191/\u2193 to navigate \u00b7 s to use this session only \u00b7 enter to save \u00b7 esc to cancel")
        self.assertEqual(
            reader.visible_claude_models(screen),
            "default - Opus 5.5 \u00b7 Most capable for complex work\n"
            "opus 5.5 - Most capable for complex work\n"
            "sonnet 5.5 - Best for everyday tasks",
        )

    def test_version_only_in_the_description_is_parsed(self):
        screen = reader.Screen()
        screen.feed("\r\n".join([
            "Select model",
            "\u276f 1. Default (recommended)  Use the default model (currently Opus 5.6)",
            "  2. Opus  Opus 5.6 \u00b7 For complex work",
            "  3. Haiku  Haiku 5.5 \u00b7 Fastest for quick answers",
            "Enter to save",
        ]))
        self.assertEqual(
            reader.visible_claude_models(screen),
            "default - Use the default model (currently Opus 5.6)\n"
            "opus 5.6 - Opus 5.6 \u00b7 For complex work\n"
            "haiku 5.5 - Haiku 5.5 \u00b7 Fastest for quick answers",
        )

    def test_legacy_footer_is_parsed(self):
        self.assertIsNotNone(reader.visible_claude_models(self.picker("Enter to set as default")))
        self.assertIsNotNone(reader.visible_claude_models(self.picker("s to use this session only \u00b7 Enter to save \u00b7 Esc to cancel")))

    def test_missing_footer_is_not_parsed(self):
        self.assertIsNone(reader.visible_claude_models(self.picker("esc to cancel")))


class ProcessCleanupTests(unittest.TestCase):
    def test_already_exited_process_is_not_signalled(self):
        process = Mock()
        process.poll.return_value = 0
        reader.stop_process(process)
        process.terminate.assert_not_called()
        process.kill.assert_not_called()

    def test_normal_exit_is_reaped_with_a_deadline(self):
        process = Mock()
        process.poll.return_value = None
        reader.stop_process(process)
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=2)
        process.kill.assert_not_called()

    def test_term_timeout_kills_and_reaps_with_a_deadline(self):
        process = Mock()
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired("provider", 2), 0]
        reader.stop_process(process)
        process.kill.assert_called_once_with()
        self.assertEqual(process.wait.call_args_list, [call(timeout=2), call(timeout=2)])

    def test_unreapable_native_process_does_not_hold_the_reader(self):
        process = Mock()
        process.poll.return_value = None
        process.wait.side_effect = subprocess.TimeoutExpired("provider", 2)
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            reader.stop_process(process)
        process.terminate.assert_called_once_with()
        process.kill.assert_called_once_with()
        self.assertEqual(process.wait.call_args_list, [call(timeout=2), call(timeout=2)])
        self.assertIn("did not finish exiting", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
