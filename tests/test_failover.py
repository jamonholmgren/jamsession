"""Refusal classification per adapter, and tier failover through the public CLI, with fake providers."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

# A real spent-Grok marker on this machine must not change these tests.
os.environ["JAMSESSION_GROK_NO_CREDIT_MARK"] = os.path.join(tempfile.gettempdir(), "jamsession-test-no-grok-mark")
# Devin quota marks go to a scratch folder and, outside the test that wants one, never hold.
os.environ["JAMSESSION_DEVIN_EXHAUSTED_DIR"] = tempfile.mkdtemp(prefix="jamsession-test-devin-marks-")
os.environ["JAMSESSION_DEVIN_EXHAUSTED_HOLD"] = "0"

ROOT = Path(__file__).resolve().parents[1]
# Launches must never start a real background usage refresh.
os.environ["JAMSESSION_USAGE_REFRESH"] = "0"

REFUSAL = 75
# A fixed set of tiers, so these tests never follow the shipped groups.toml.
TIERS_GROUPS = Path(tempfile.mkdtemp(prefix="jamsession-test-tiers-")) / "groups.toml"
TIERS_GROUPS.write_text(
    'tiers = ["premium", "daily", "efficient", "cheap"]\n'
    '[group.premium]\nrungs = [\n'
    '  { provider = "claude", model = "fable@latest", effort = "medium" },\n'
    '  { provider = "codex", model = "astra@latest", effort = "high" },\n'
    '  { provider = "antigravity", model = "neon@latest", effort = "xhigh" },\n]\n'
    '[group.daily]\nrungs = [\n'
    '  { provider = "antigravity", model = "neon@latest", effort = "medium" },\n'
    '  { provider = "claude", model = "opus@latest", effort = "medium" },\n'
    '  { provider = "codex", model = "sol@latest", effort = "high" },\n]\n'
    '[group.efficient]\nrungs = [\n'
    '  { provider = "devin", model = "swe-2.1@latest", effort = "max", meter = false },\n'
    '  { provider = "claude", model = "sonnet@latest", effort = "high" },\n'
    '  { provider = "codex", model = "terra@latest", effort = "high" },\n]\n'
    '[group.cheap]\nrungs = [\n'
    '  { provider = "codex", model = "luna@latest", effort = "max" },\n'
    '  { provider = "claude", model = "haiku@latest", effort = "max" },\n]\n')
os.environ["JAMSESSION_GROUPS"] = str(TIERS_GROUPS)
spec = importlib.util.spec_from_file_location("failover", ROOT / "usage" / "jamsession_failover.py")
failover = importlib.util.module_from_spec(spec)
sys.modules["failover"] = failover
spec.loader.exec_module(failover)

# One fake binary serves every provider: listing commands get what each adapter
# needs, and a run prints FAKE_STDOUT / FAKE_STDERR and exits FAKE_STATUS.
FAKE = r"""#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
if args[:1] == ["create-chat"]:
    print("chat-1"); sys.exit(0)
if args[:1] == ["models"]:
    print(os.environ.get("FAKE_MODELS", "gemini-3.8-flash-high\ngemini-4-neon-medium")); sys.exit(0)
if os.environ.get("FAKE_ECHO_ARGS"):
    print(" ".join(args)); sys.exit(0)
if args[:2] == ["list", "--format"]:
    print("id,title"); sys.exit(0)
sys.stdout.write(os.environ.get("FAKE_STDOUT", ""))
sys.stderr.write(os.environ.get("FAKE_STDERR", ""))
sys.exit(int(os.environ.get("FAKE_STATUS", "0")))
"""

PROVIDERS = ["claude", "codex", "cursor", "grok", "copilot", "devin", "muse", "antigravity"]


def codex_error(message):
    return json.dumps({"type": "error", "message": message}) + "\n"


def muse_error(message):
    return json.dumps({"payload_type": "run.failed", "error": message}) + "\n"


def antigravity_error(message):
    return json.dumps({"status": "ERROR", "conversation_id": "c1", "error": message}) + "\n"


# Where each provider puts a refusal: stdout events for JSON harnesses, else stderr.
REFUSAL_OUTPUT = {
    "claude": {"FAKE_STDOUT": "Claude AI usage limit reached|1763400000\n"},
    "codex": {"FAKE_STDOUT": codex_error("You've hit your usage limit. Try again at 3pm.")},
    "cursor": {"FAKE_STDERR": "Error: You've hit your usage limit for this billing cycle\n"},
    "grok": {"FAKE_STDERR": "error: 429 Too Many Requests: rate limit exceeded\n"},
    "copilot": {"FAKE_STDERR": "Error: You have exceeded your premium request allowance\n"},
    "devin": {"FAKE_STDERR": "error: resource_exhausted: subscription quota used\n"},
    "muse": {"FAKE_STDOUT": muse_error("Not authenticated. Run muse auth login.")},
    "antigravity": {"FAKE_STDOUT": antigravity_error("RESOURCE_EXHAUSTED: quota exceeded")},
}


class AdapterRefusalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="jamsession-refusal-test-")
        root = Path(cls.temp.name)
        fake = root / "agent"
        fake.write_text(FAKE)
        fake.chmod(0o755)
        config = root / "config"
        config.write_text("")
        cls.env = dict(os.environ, HOME=str(root), JAMSESSION_CONFIG=str(config), JAMSESSION_CWD=str(root),
                       JAMSESSION_DEVIN_AUTOMATION="0",
                       JAMSESSION_CODEX_CONTROL_SOCKET=str(root / "no-socket"))
        for provider in PROVIDERS:
            cls.env[f"JAMSESSION_{provider.upper()}_BIN"] = str(fake)
        for name in ("JAMSESSION_HOME", "JAMSESSION_ADAPTER_DIR"):
            cls.env.pop(name, None)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def run_adapter(self, provider, status, **output):
        env = dict(self.env, FAKE_STATUS=str(status), **{"FAKE_STDOUT": "", "FAKE_STDERR": "", **output})
        return subprocess.run([str(ROOT / "jamsession"), "run", provider, "new", "default", "default", "edit",
                               "test only"], env=env, capture_output=True, text=True, timeout=30)

    def test_each_adapter_reports_a_provider_refusal_as_exit_75(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                reply = self.run_adapter(provider, 1, **REFUSAL_OUTPUT[provider])
                self.assertEqual(reply.returncode, REFUSAL, reply.stderr)
                self.assertRegex(reply.stderr, r"(?m)^refusal: (limit|auth): ")

    def test_file_only_success_preserves_status_but_not_hidden_refusals(self):
        for provider, output in (("grok", " \n"), ("antigravity", json.dumps({"status": "SUCCESS", "conversation_id": "c1", "response": " \n"}))):
            with self.subTest(provider=provider):
                reply = self.run_adapter(provider, 0, FAKE_STDOUT=output)
                self.assertEqual(reply.returncode, 0, reply.stderr)
                self.assertIn("session:", reply.stderr)
                refused = self.run_adapter(provider, 0, FAKE_STDOUT=output,
                                           FAKE_STDERR="error: 429 Too Many Requests: rate limit exceeded\n")
                self.assertEqual(refused.returncode, REFUSAL, refused.stderr)

    def test_antigravity_terminal_result_survives_trailing_status(self):
        output = json.dumps({"event": "result", "result": {"status": "SUCCESS", "conversation_id": "c1", "response": "answer"}})
        output += "\n" + json.dumps({"status": "idle"})
        reply = self.run_adapter("antigravity", 0, FAKE_STDOUT=output)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual(reply.stdout, "answer")

    def test_each_adapter_keeps_an_ordinary_failure(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                reply = self.run_adapter(provider, 1, FAKE_STDERR="error: build failed in parser.gd\n")
                self.assertNotIn(reply.returncode, (0, REFUSAL), reply.stderr)
                self.assertNotIn("refusal:", reply.stderr)

    def test_auth_failure_is_a_refusal(self):
        for notice in ("Not logged in · Please run /login\n", "Failed to authenticate: OAuth session expired and could not be refreshed\n"):
            with self.subTest(notice=notice):
                reply = self.run_adapter("claude", 1, FAKE_STDOUT=notice)
                self.assertEqual(reply.returncode, REFUSAL)
                self.assertIn("refusal: auth: ", reply.stderr)
        answer = self.run_adapter("claude", 0, FAKE_STDOUT="Fixed: users who failed to authenticate now see why.\n")
        self.assertEqual(answer.returncode, 0, answer.stderr)

    def test_a_limit_notice_answered_as_success_is_still_a_refusal(self):
        reply = self.run_adapter("claude", 0, FAKE_STDOUT="You've hit your spend limit · resets 3pm\n")
        self.assertEqual(reply.returncode, REFUSAL)

    def test_a_safeguard_stop_is_named_and_never_becomes_a_refusal(self):
        stop = ("API Error: Fable's safeguards flagged this message (https://example.com/aup).\n\n"
                "Try rephrasing the request in a new session or change your model.\n\nDetails: `[general_harms]`\n\n"
                "Request ID: req_1\n\nMessage ID: msg_1\n")
        reply = self.run_adapter("claude", 1, FAKE_STDOUT=stop)
        self.assertEqual(reply.returncode, 1, reply.stderr)  # 75 would send the prompt to another model
        self.assertRegex(reply.stderr, r"(?m)^safeguard: .*\(general_harms\)")
        self.assertRegex(reply.stdout, r"\Asafeguard: .*\(general_harms\).*\n\Z")  # a caller may save and read only stdout
        self.assertIn("Request ID: req_1", reply.stderr)
        self.assertNotIn("refusal:", reply.stderr)
        for status, answer in ((0, stop), (1, "The log says:\n" + stop)):  # an answer, or a failure that quotes one
            with self.subTest(status=status):
                self.assertNotIn("safeguard:", self.run_adapter("claude", status, FAKE_STDOUT=answer).stderr)
        event = json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": stop}) + "\n"
        streamed = self.run_adapter("claude", 1, FAKE_STDOUT=event, JAMSESSION_STREAM="1")
        self.assertNotIn(streamed.returncode, (0, REFUSAL), streamed.stderr)
        self.assertEqual(streamed.stderr.count("safeguard: "), 1, streamed.stderr)
        self.assertEqual(streamed.stdout, reply.stdout)

        limited = self.run_adapter("claude", 1, FAKE_STDOUT=stop, FAKE_STDERR="warning: rate limit hit, retrying\n")
        self.assertEqual(limited.returncode, 1, limited.stderr)

    def test_a_codex_safeguard_stop_is_named_and_never_becomes_a_refusal(self):
        started = json.dumps({"type": "thread.started", "thread_id": "t1"}) + "\n"
        for message in ("This content was flagged for possible cybersecurity risk. If this seems wrong, try rephrasing.",
                        "This content was flagged for possible biological risk.",
                        "Invalid prompt: your prompt was flagged as potentially violating our usage policy."):
            stop = started + codex_error(message) + json.dumps({"type": "turn.failed", "error": {"message": message}}) + "\n"
            for status in (1, 0):  # a failed turn is a failure even if the provider exits 0
                for stream in ({}, {"JAMSESSION_STREAM": "1"}):
                    with self.subTest(message=message, status=status, stream=stream):
                        reply = self.run_adapter("codex", status, FAKE_STDOUT=stop,
                                                 FAKE_STDERR="warning: rate limit hit, retrying\n", **stream)
                        self.assertEqual(reply.returncode, 1, reply.stderr)  # 75 would send the prompt to another model
                        self.assertEqual(reply.stderr.count("safeguard: "), 1, reply.stderr)
                        self.assertEqual(reply.stdout.count("safeguard: "), 1, reply.stdout)
                        self.assertNotIn("refusal:", reply.stderr)
                        self.assertIn(message, reply.stderr)
        quoted = started + json.dumps({"type": "item.completed", "item": {
            "type": "command_execution", "aggregated_output": "This content was flagged for possible cybersecurity risk."}}) + "\n"
        other = quoted + json.dumps({"type": "turn.failed", "error": {"message": "stream disconnected"}}) + "\n"
        reply = self.run_adapter("codex", 1, FAKE_STDOUT=other)  # a tool's output that quotes a stop is not one
        self.assertEqual(reply.returncode, 1, reply.stderr)
        self.assertNotIn("safeguard: ", reply.stderr)

    def test_an_adapter_resolves_family_at_latest_before_launching(self):
        env = dict(self.env, FAKE_MODELS="* grok-4.7 (default)\n- grok-4.7-build-fast\n- grok-4.6",
                   FAKE_ECHO_ARGS="1", JAMSESSION_LATEST_CACHE=str(Path(self.temp.name) / "latest.json"))
        reply = subprocess.run([str(ROOT / "jamsession"), "run", "grok", "new", "grok@latest", "high", "edit", "hi"],
                               env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertIn("-m grok-4.7 ", reply.stdout)
        self.assertIn("model: grok@latest -> grok-4.7", reply.stderr)

    def test_a_long_successful_reply_that_mentions_limits_is_not_a_refusal(self):
        answer = "Added a rate limit to the API.\nThe quota now resets daily.\nTests pass.\nDone.\n"
        reply = self.run_adapter("grok", 0, FAKE_STDOUT=answer, FAKE_STDERR="warning: rate limit hit, retrying\n")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual(reply.stdout, answer)

    def test_a_one_line_json_answer_is_not_a_refusal(self):
        for answer in ('{"prompt": "Only the words inside the quotation marks are theirs."}\n',
                       '{"prompt": "Add a rate limit. ' + "Keep the rest as it is. " * 30 + '"}\n'):
            reply = self.run_adapter("claude", 0, FAKE_STDOUT=answer)
            self.assertEqual(reply.returncode, 0, reply.stderr)
            self.assertEqual(reply.stdout, answer)


class LatestTests(unittest.TestCase):
    def test_newest_version_wins_numerically(self):
        self.assertEqual(failover.newest("gpt-6.1-sol gpt-6.2-sol gpt-5.6-sol", "sol"), "gpt-6.2-sol")
        self.assertEqual(failover.newest("claude-opus-4-8 claude-opus-5-5 claude-opus-5", "opus"), "claude-opus-5-5")
        self.assertEqual(failover.newest("grok-4.10 grok-4.9", "grok"), "grok-4.10")

    def test_fast_lightning_mini_thinking_and_default_variants_never_qualify(self):
        listing = ("default - Fable\nclaude-opus-6-0-fast\nclaude-opus-6-0-thinking-high\ngpt-6.3-sol-mini\n"
                   "swe-3-max-lightning\nclaude-opus-5-5-high\ngpt-6.2-sol\nswe-2-max\nswe-2-flash-max\n")
        self.assertEqual(failover.newest(listing, "opus"), "claude-opus-5-5")
        self.assertEqual(failover.newest(listing, "sol"), "gpt-6.2-sol")
        self.assertEqual(failover.newest(listing, "swe"), "swe-2")
        self.assertEqual(failover.newest(listing, "swe-flash"), "swe-2-flash")

    def test_swe_point_release_beats_its_base_and_old_names_alias_to_it(self):
        listing = "swe-2-1-max-lightning\nswe-2-max\nswe-2-1-max\nswe-2-flash-max\n"
        self.assertEqual(failover.newest(listing, "swe"), "swe-2-1")
        self.assertEqual(failover.newest(listing, "swe-flash"), "swe-2-flash")
        for name in ("swe@latest", "swe-2@latest", "swe-2.1@latest"):
            self.assertEqual(failover.family_name(name), "swe")

    def latest(self, listings, ttl=3600.0):
        def lister(harness):
            if listings.get(harness) is None:
                raise failover.Failure("listing failed")
            return listings[harness]
        return failover.Latest(self.cache, ttl, lister)

    def test_a_pinned_family_stays_at_that_version_even_with_a_newer_one_cached(self):
        catalog = self.cache.with_name("models.toml")
        catalog.write_text('[pin]\nswe = "swe-2"\n[model.swe]\nvia = [{ harness = "devin", id = "swe@latest" }]\n')
        latest = self.latest({"devin": "swe-2-max\nswe-2-1-max\nswe-2-flash-max\n"})
        self.assertEqual(latest.resolve("devin", "swe@latest"), "swe-2-1")
        with mock.patch.dict(os.environ, {"JAMSESSION_MODELS": str(catalog)}):
            self.assertEqual(latest.resolve("devin", "swe@latest"), "swe-2")
            self.assertEqual(latest.resolve("devin", "swe-flash@latest"), "swe-2-flash")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="jamsession-latest-test-")
        self.cache = Path(self.temp.name) / "latest.json"

    def tearDown(self):
        self.temp.cleanup()

    def test_each_harness_resolves_its_own_newest_and_skips_families_it_lacks(self):
        latest = self.latest({"codex": "gpt-6.2-sol gpt-6.1-sol", "devin": "gpt-6-1-sol-high gpt-6-sol-high"})
        self.assertEqual(latest.resolve("codex", "sol@latest"), "gpt-6.2-sol")
        self.assertEqual(latest.resolve("devin", "sol@latest"), "gpt-6-1-sol")
        with self.assertRaises(failover.Unresolved):
            latest.resolve("codex", "opus@latest")
        self.assertEqual(latest.resolve("codex", "gpt-6.1-sol"), "gpt-6.1-sol")

    def test_a_failed_listing_falls_back_to_the_last_resolved_value(self):
        self.assertEqual(self.latest({"codex": "gpt-6.2-sol"}).resolve("codex", "sol@latest"), "gpt-6.2-sol")
        self.assertEqual(self.latest({"codex": None}, ttl=0).resolve("codex", "sol@latest"), "gpt-6.2-sol")
        with self.assertRaises(failover.Unresolved):
            self.latest({"devin": None}, ttl=0).resolve("devin", "sol@latest")

    def test_a_fresh_cache_skips_listing(self):
        self.latest({"codex": "gpt-6.2-sol"}).resolve("codex", "sol@latest")
        self.assertEqual(self.latest({"codex": "gpt-7-sol"}).resolve("codex", "sol@latest"), "gpt-6.2-sol")
        self.assertEqual(self.latest({"codex": "gpt-7-sol"}, ttl=0).resolve("codex", "sol@latest"), "gpt-7-sol")

    def test_an_unknown_family_is_an_error(self):
        with self.assertRaises(failover.Failure):
            self.latest({}).resolve("codex", "gpt@latest")


def table():
    return failover.load_models(ROOT / "models.toml")


class LadderTests(unittest.TestCase):
    def test_failover_never_moves_to_a_costlier_tier(self):
        models = table()
        rank = {name: index for index, name in enumerate(failover.tier_names())}
        rank[""] = len(rank)
        for name, entry in models["model"].items():
            for via in entry["via"]:
                for allow_lower in (False, True):
                    candidates = failover.ladder(models, via["harness"], via["id"], "high", allow_lower)
                    start = rank[candidates[0].tier]
                    with self.subTest(model=name, harness=via["harness"], allow_lower=allow_lower):
                        self.assertTrue(all(rank[c.tier] >= start for c in candidates))
                        if not allow_lower:
                            self.assertTrue(all(rank[c.tier] == start for c in candidates))

    def test_same_model_through_other_harnesses_comes_first_then_its_tier(self):
        with mock.patch.object(failover.accounts, "load", return_value={}):
            candidates = failover.ladder(table(), "claude", "claude-opus-5-5", "medium")
        self.assertEqual([(c.provider, c.name) for c in candidates[:2]], [("claude", "opus"), ("devin", "opus")])
        self.assertEqual({c.name for c in candidates[2:]}, {"neon", "sol"})

    def test_effort_picks_the_tier_and_an_unlisted_effort_never_goes_costlier(self):
        models = table()
        self.assertEqual(failover.ladder(models, "antigravity", "neon@latest", "xhigh")[0].tier, "premium")
        self.assertEqual(failover.ladder(models, "antigravity", "neon@latest", "medium")[0].tier, "daily")
        self.assertEqual(failover.ladder(models, "antigravity", "neon@latest", "high")[0].tier, "daily")

    def test_lower_tiers_only_with_allow_lower(self):
        models = table()
        self.assertNotIn("efficient", {c.tier for c in failover.ladder(models, "codex", "gpt-6.1-sol", "high")})
        self.assertIn("efficient", {c.tier for c in failover.ladder(models, "codex", "gpt-6.1-sol", "high", True)})

    def test_lowest_tier_caps_how_far_failover_falls_and_letters_still_work(self):
        for lowest in ("efficient", "C"):
            tiers = failover.ladder(table(), "codex", "gpt-6.1-sol", "high", lowest_tier=lowest)
            self.assertEqual({c.tier for c in tiers}, {"daily", "efficient"})

    def test_an_unknown_model_has_no_fallbacks(self):
        self.assertEqual(len(failover.ladder(table(), "copilot", "gpt-4.1", "high")), 1)

    def test_effort_folded_into_a_model_id_carries_to_fallbacks(self):
        candidates = failover.ladder(table(), "devin", "grok-4.7-high", "default")
        self.assertEqual(candidates[1].effort, "high")


# A fake `jamsession` CLI for the failover loop: FAKE_PLAN maps provider to
# [status, reply]; every call is appended to FAKE_CALLS.
FAKE_CLI = r"""#!/usr/bin/env python3
import json, os, sys, time
args = sys.argv[1:]
stdin = sys.stdin.read()
with open(os.environ["FAKE_CALLS"], "a") as calls:
    calls.write(json.dumps(args + [stdin]) + "\n")
idx = 1
while idx < len(args):
    if args[idx] == "--stream":
        idx += 1
    elif args[idx] == "--worksheet":
        idx += 2
    else:
        break
provider = args[idx] if idx < len(args) else ""
plan = json.loads(os.environ["FAKE_PLAN"]).get(provider, [0, "ok"])
status, reply = plan[:2]
sys.stderr.write(plan[2] if len(plan) > 2 else "")
sys.stderr.flush()
gate = os.environ.get("FAKE_STREAM_GATE")
if gate and isinstance(reply, list):
    for i, chunk in enumerate(reply):
        sys.stdout.write(chunk)
        sys.stdout.flush()
        if i == 0:
            deadline = time.monotonic() + 5
            while not os.path.exists(gate) and time.monotonic() < deadline:
                time.sleep(0.02)
else:
    sys.stdout.write(reply if isinstance(reply, str) else "".join(reply))
    sys.stdout.flush()
sys.exit(status)
"""


# What each fake harness lists for `<family>@latest`.
LISTINGS = {
    "claude": "claude-opus-5-5\nclaude-sonnet-5-5\nclaude-fable-5-2\nclaude-haiku-5-5",
    "devin": "claude-opus-5-5-medium\ngpt-6-1-sol-high\ngpt-6-astra-high\ngrok-4-7-high\nclaude-sonnet-5-5-high\n"
             "gpt-6-1-terra-high\nmuse-wonder-1-0-high\nswe-2-max\ngpt-6-luna-high",
    "cursor": "claude-opus-5-5-medium - Opus\ngrok-4.7-high - Grok\nclaude-sonnet-5-5-high - Sonnet",
    "codex": "gpt-6.2-sol - Sol\ngpt-6.1-sol - Sol\ngpt-6.2-astra - Astra\ngpt-6.1-terra - Terra",
    "grok": "* grok-4.7 (default)",
    "muse": "muse-wonder-1.0\nmuse-spark-1.3",
    "antigravity": "gemini-4-neon",
}


class FailoverRunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="jamsession-failover-test-")
        root = Path(self.temp.name)
        self.adapters = root / "adapters"
        self.adapters.mkdir()
        for harness, listing in LISTINGS.items():
            adapter = self.adapters / f"jamsession_{harness}"
            adapter.write_text(f"#!/bin/sh\n[ \"$1\" = models ] && printf '%s\\n' '{listing}'\n")
            adapter.chmod(0o755)
        self.cli = root / "jamsession"
        self.cli.write_text(FAKE_CLI)
        self.cli.chmod(0o755)
        self.calls = root / "calls"
        self.usage = root / "usage.json"
        self.usage.write_text(json.dumps({"providers": []}))
        self.routes = root / "routes.toml"

    def tearDown(self):
        self.temp.cleanup()

    def run_helper(self, plan, *args, usage=None, extra_env=None):
        if usage is not None:
            self.usage.write_text(json.dumps({"providers": usage}))
        root = Path(self.temp.name)
        env = dict(os.environ, JAMSESSION_CLI=str(self.cli), FAKE_CALLS=str(self.calls), FAKE_PLAN=json.dumps(plan),
                   JAMSESSION_USAGE_JSON=str(self.usage), JAMSESSION_MODELS=str(ROOT / "models.toml"),
                   JAMSESSION_ROUTES=str(self.routes), JAMSESSION_ADAPTER_DIR=str(self.adapters),
                   JAMSESSION_LATEST_CACHE=str(root / "latest.json"),
                   JAMSESSION_ACCOUNTS=str(root / "no-accounts.toml"),
                   JAMSESSION_SESSION_ACCOUNTS=str(root / "no-sessions.json"),
                   JAMSESSION_SPEND=str(root / "no-spend.json"),
                   JAMSESSION_USAGE_CACHE=str(root / "no-usage-cache.json"),
                   JAMSESSION_ROUTE_SESSIONS=str(root / "route-sessions"))
        env.pop("JAMSESSION_STREAM", None)
        if extra_env:
            env.update(extra_env)
        reply = subprocess.run([sys.executable, str(ROOT / "usage" / "jamsession_failover.py"), *args],
                               env=env, capture_output=True, text=True, timeout=30)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []
        return reply, calls

    def test_empty_success_preserves_session_and_never_replays_work(self):
        reply, calls = self.run_helper({"claude": [0, " \n", "session: empty-turn\n"], "devin": [0, "answer"]},
                                       "run", "claude", "new", "claude-opus-5-5", "medium", "edit", "do it")
        self.assertEqual(reply.returncode, 1, reply.stderr)
        self.assertEqual(len(calls), 1)
        self.assertIn("session: empty-turn", reply.stderr)
        self.assertIn("completion unknown", reply.stderr)

    def test_a_refusal_moves_to_the_same_model_on_devin_and_reports_what_ran(self):
        reply, calls = self.run_helper({"claude": [REFUSAL, "Claude AI usage limit reached"], "devin": [0, "answer"]},
                                       "run", "claude", "sess-1", "claude-opus-5-5", "medium", "edit", "do it")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual(reply.stdout, "answer")
        self.assertEqual([call[1:5] for call in calls],
                         [["claude", "sess-1", "claude-opus-5-5", "medium"], ["devin", "new", "claude-opus-5-5", "medium"]])
        self.assertIn("ran: provider=devin model=claude-opus-5-5 effort=medium session=new", reply.stderr)

    def test_family_at_latest_resolves_per_harness_and_ran_names_the_resolved_id(self):
        reply, calls = self.run_helper({"codex": [REFUSAL, ""]},
                                       "run", "codex", "new", "sol@latest", "high", "edit", "do it")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual([call[1:4] for call in calls], [["codex", "new", "gpt-6.2-sol"], ["devin", "new", "gpt-6-1-sol"]])
        self.assertIn("ran: provider=devin model=gpt-6-1-sol effort=high", reply.stderr)

    def test_an_ordinary_failure_does_not_fail_over(self):
        reply, calls = self.run_helper({"claude": [1, "partial"]},
                                       "run", "claude", "new", "claude-opus-5-5", "medium", "edit", "do it")
        self.assertEqual(reply.returncode, 1)
        self.assertEqual(len(calls), 1)

    def test_low_usage_pools_are_skipped_but_unmetered_and_unread_pools_are_not(self):
        low = [{"agent": "devin", "status": "ok", "windows": [{"remaining_percent": 4}]}]
        reply, calls = self.run_helper({"claude": [REFUSAL, ""]},
                                       "run", "claude", "new", "claude-opus-5-5", "medium", "edit", "do it", usage=low)
        self.assertEqual([call[1] for call in calls], ["claude", "antigravity"])  # antigravity usage is unread
        self.assertIn("skipping devin claude-opus-5-5 medium (usage 4% left", reply.stderr)

    def test_antigravity_skips_by_its_model_groups_weekly_window_only(self):
        usage = failover.Usage("jamsession", live=False)
        usage.report = {"providers": [{"agent": "antigravity", "status": "ok", "windows": [
            {"bucket_id": "gemini_models_weekly", "remaining_percent": 5, "window_minutes": 10080},
            {"bucket_id": "gemini_models_five_hour", "remaining_percent": 95, "window_minutes": 300},
            {"bucket_id": "claude_and_gpt_models_weekly", "remaining_percent": 100, "window_minutes": 10080},
            {"bucket_id": "claude_and_gpt_models_five_hour", "remaining_percent": 2, "window_minutes": 300}]}]}
        with mock.patch.object(failover.accounts, "skip_until_reason", return_value=""), \
                mock.patch.object(failover.accounts, "min_usage_for", return_value=None):
            opus = failover.Candidate("antigravity", "opus@latest", "medium")
            neon = failover.Candidate("antigravity", "neon@latest", "medium")
            self.assertEqual(failover.skip_reason(opus, usage, 10), "")
            self.assertIn("usage 5% left", failover.skip_reason(neon, usage, 10))

    def test_every_refusal_exits_75_without_printing_a_refusal_as_the_answer(self):
        plan = {name: [REFUSAL, "limit reached"] for name in ("claude", "devin", "codex", "antigravity")}
        reply, calls = self.run_helper(plan, "run", "claude", "new", "claude-opus-5-5", "medium", "edit", "do it")
        self.assertEqual(reply.returncode, REFUSAL)
        self.assertEqual(reply.stdout, "")
        self.assertIn("all routes refused", reply.stderr)
        self.assertEqual(len(calls), 4)

    def test_a_spent_grok_balance_is_skipped_without_launching_grok(self):
        mark = Path(self.temp.name) / "grok-out-of-credit"
        mark.write_text(f"{int(__import__('time').time())}\n")
        os.environ["JAMSESSION_GROK_NO_CREDIT_MARK"] = str(mark)
        try:
            self.routes.write_text('[archetype.clerk]\nrungs = [{ provider = "grok", model = "grok-4.6", effort = "high" },'
                                   ' { provider = "codex", model = "gpt-6.2-sol", effort = "medium" }]\n[route.chat]\narchetype = "clerk"\n')
            reply, calls = self.run_helper({}, "run", "--route", "chat", "new", "edit", "hi")
        finally:
            os.environ["JAMSESSION_GROK_NO_CREDIT_MARK"] = str(mark) + "-absent"
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual([call[1] for call in calls], ["codex"])

    def test_read_runs_can_fail_over_to_devin_without_widening_access(self):
        reply, calls = self.run_helper({"claude": [REFUSAL, ""]},
                                       "run", "claude", "new", "claude-opus-5-5", "medium", "read", "look")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual([call[1] for call in calls[:2]], ["claude", "devin"])
        self.assertEqual(calls[1][5], "read")

    def test_routed_read_leaves_no_edits_instruction_to_the_adapter(self):
        reply, calls = self.run_helper({}, "run", "antigravity", "new", "gemini-4-neon", "medium", "read", "look")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual(calls[0][1], "antigravity")
        self.assertEqual(calls[0][5], "read")
        self.assertEqual(calls[0][6], "-")
        self.assertEqual(calls[0][-1], "look")

    def test_a_route_capped_at_a_tier_never_reaches_a_cheaper_one(self):
        self.routes.write_text('[route.night]\ntier = "daily"\neffort = "medium"\nlowest_tier = "efficient"\n')
        plan = {name: [REFUSAL, "limit reached"] for name in PROVIDERS}
        reply, calls = self.run_helper(plan, "run", "--route", "night", "new", "edit", "fix")
        self.assertEqual(reply.returncode, REFUSAL)
        self.assertIn("all routes refused", reply.stderr)
        tried = {failover.find_model(table(), call[1], call[3]) for call in calls}
        self.assertIn("terra", tried)
        self.assertFalse(tried & {"luna", "haiku", "fable", "astra"}, tried)

    def test_a_tier_route_expands_and_fails_over(self):
        self.routes.write_text('[defaults]\nskip_below_usage = 25\n[route.doctor]\ntier = "daily"\neffort = "medium"\n')
        reply, calls = self.run_helper({"antigravity": [REFUSAL, ""]}, "run", "--route", "doctor", "new", "edit", "fix")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual([call[1] for call in calls], ["antigravity", "claude"])

    def test_a_tier_runs_in_place_of_a_provider_and_model(self):
        reply, calls = self.run_helper({"antigravity": [REFUSAL, ""]}, "run", "daily", "new", "edit", "fix")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual([call[1:5] for call in calls], [["antigravity", "new", "gemini-4-neon", "medium"],
                                                         ["claude", "new", "claude-opus-5-5", "medium"]])
        reply, calls = self.run_helper({}, "run", "C", "new", "edit", "more")
        self.assertEqual(calls[-1][1:3], ["devin", "new"])  # a letter still names a tier: C is efficient
        reply, _ = self.run_helper({}, "run", "nosuch", "new", "edit", "fix")
        self.assertEqual(reply.returncode, 2)
        self.assertIn("unknown tier", reply.stderr)

    def test_a_route_rung_accepts_provider_account(self):
        self.routes.write_text(
            '[route.project-lead]\nrungs = [\n'
            '  { provider = "claude:personal", model = "opus@latest", effort = "medium" },\n'
            ']\n')
        reply, _calls = self.run_helper({}, "route", "project-lead")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertIn("claude:personal opus@latest medium", reply.stdout)
        reply, _calls = self.run_helper({}, "route", "--json", "project-lead")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        candidate = json.loads(reply.stdout)["candidates"][0]
        self.assertEqual(candidate["provider"], "claude")
        self.assertEqual(candidate["account"], "personal")

    def test_a_route_rung_refuses_an_account_named_twice(self):
        self.routes.write_text(
            '[route.project-lead]\nrungs = [\n'
            '  { provider = "claude:personal", model = "opus@latest", effort = "medium", account = "work" },\n'
            ']\n')
        reply, _calls = self.run_helper({}, "route", "project-lead")
        self.assertNotEqual(reply.returncode, 0)
        self.assertIn("names an account twice", reply.stderr)

    def write_groups(self, balance: int = 0) -> None:
        groups = Path(self.temp.name) / "groups.toml"
        groups.write_text(
            f"[group.daily]\nbalance = {balance}\nrungs = [\n"
            '  { provider = "antigravity", model = "neon@latest", effort = "medium" },\n'
            '  { provider = "claude", model = "opus@latest", effort = "medium" },\n'
            '  { provider = "codex", model = "sol@latest", effort = "high" },\n'
            "]\n[group.premium]\nrungs = [\n"
            '  { provider = "claude", model = "fable@latest", effort = "medium" },\n'
            '  { provider = "codex", model = "astra@latest", effort = "high" },\n'
            '  { provider = "codex", model = "sol@latest", effort = "high" },\n'
            '  { provider = "antigravity", model = "neon@latest", effort = "xhigh" },\n'
            "]\n")
        os.environ["JAMSESSION_GROUPS"] = str(groups)
        self.addCleanup(os.environ.__setitem__, "JAMSESSION_GROUPS", str(TIERS_GROUPS))

    def test_a_group_route_and_prefer_reorder_the_ladder(self):
        self.write_groups()
        self.routes.write_text('[route.chat]\ngroup = "daily"\n'
                               '[route.lead]\ngroup = "daily"\nprefer = { model = "sol@latest", effort = "xhigh" }\n'
                               '[route.new]\ngroup = "daily"\nprefer = { provider = "grok", model = "grok@latest" }\n')
        reply, _ = self.run_helper({}, "route", "chat")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual([line.split()[:2] for line in reply.stdout.splitlines()],
                         [["antigravity", "neon@latest"], ["claude", "opus@latest"], ["codex", "sol@latest"]])
        reply, _ = self.run_helper({}, "route", "lead")
        self.assertEqual(reply.stdout.splitlines()[0].split()[:3], ["codex", "sol@latest", "xhigh"])
        self.assertEqual(len(reply.stdout.splitlines()), 3)
        reply, _ = self.run_helper({}, "route", "new")
        self.assertEqual(reply.stdout.splitlines()[0].split()[:2], ["grok", "grok@latest"])
        reply, _ = self.run_helper({}, "route", "group:daily")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertIn("archetype=group:daily", reply.stdout)

    def test_avoid_drops_whole_model_families_on_every_harness(self):
        self.write_groups()
        self.routes.write_text('[route.chat]\ngroup = "premium"\n')
        reply, _ = self.run_helper({}, "route", "--avoid=codex,claude", "chat")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual([line.split()[:2] for line in reply.stdout.splitlines()], [["antigravity", "neon@latest"]])
        reply, _ = self.run_helper({}, "route", "--avoid", "gemini,claude,gpt", "chat")
        self.assertNotEqual(reply.returncode, 0)
        self.assertIn("leaves no rung", reply.stderr)

    def balanced_order(self, route, usage):
        reply, _ = self.run_helper({}, "route", route, usage=usage)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        return [line.split()[0] for line in reply.stdout.splitlines()]

    def test_a_balanced_group_starts_on_the_peer_with_the_most_usage_left(self):
        self.write_groups(balance=2)
        self.routes.write_text('[route.chat]\ngroup = "daily"\n'
                               '[route.pm]\ngroup = "daily"\nbalance = false\n'
                               '[route.lead]\ngroup = "daily"\nprefer = { model = "sol@latest" }\n')

        def pool(agent, *lefts, **extra):
            return {"agent": agent, "status": "ok", "windows": [{"remaining_percent": left} for left in lefts], **extra}

        self.assertEqual(self.balanced_order("chat", [pool("antigravity", 94), pool("claude", 30)]),
                         ["antigravity", "claude", "codex"])
        self.assertEqual(self.balanced_order("chat", [pool("antigravity", 40), pool("claude", 60)]),
                         ["claude", "antigravity", "codex"])
        # The lowest window decides a pool, a 5-hour session window included.
        self.assertEqual(self.balanced_order("chat", [pool("antigravity", 90, 35), pool("claude", 60)])[:2],
                         ["claude", "antigravity"])
        # Unread counts as available, after a known healthy pool and ahead of one below its floor.
        self.assertEqual(self.balanced_order("chat", [pool("claude", 60)])[:2], ["claude", "antigravity"])
        self.assertEqual(self.balanced_order("chat", [pool("claude", 10)])[:2], ["antigravity", "claude"])
        stale = pool("claude", 90, checked_at=__import__("time").time() - 5 * 3600)
        self.assertEqual(self.balanced_order("chat", [pool("antigravity", 40), stale])[:2], ["antigravity", "claude"])
        # Ties and no readings keep group order.
        self.assertEqual(self.balanced_order("chat", [pool("antigravity", 50), pool("claude", 50)])[:2],
                         ["antigravity", "claude"])
        self.assertEqual(self.balanced_order("chat", [])[:2], ["antigravity", "claude"])
        # A preference or a route that opts out is never balanced.
        self.assertEqual(self.balanced_order("lead", [pool("codex", 5), pool("claude", 90)])[0], "codex")
        self.assertEqual(self.balanced_order("pm", [pool("antigravity", 5), pool("claude", 90)])[0], "antigravity")

    def test_a_balanced_group_uses_the_pool_that_resets_soonest_first(self):
        self.write_groups(balance=3)
        self.routes.write_text('[route.chat]\ngroup = "daily"\n')

        def pool(agent, left, reset):
            return {"agent": agent, "status": "ok", "windows": [
                {"remaining_percent": left, "window_minutes": 10080, "reset_display": reset}]}

        # Over 10% left, the soonest reset wins even with less left; at 10% or under it waits.
        self.assertEqual(self.balanced_order("chat", [pool("antigravity", 90, "in 6d"), pool("claude", 30, "in 1d"),
                                                      pool("codex", 50, "in 3d")]), ["claude", "codex", "antigravity"])
        self.assertEqual(self.balanced_order("chat", [pool("antigravity", 90, "in 6d"), pool("claude", 9, "in 1d"),
                                                      pool("codex", 50, "in 3d")])[:2], ["codex", "antigravity"])
        # A reset nobody can read goes after the known ones, then most left.
        self.assertEqual(self.balanced_order("chat", [pool("antigravity", 90, "not exposed"), pool("claude", 40, "not exposed"),
                                                      pool("codex", 30, "in 5d")]), ["codex", "antigravity", "claude"])

    def test_a_first_rung_stays_ahead_of_balanced_peers_until_it_expires(self):
        groups = Path(self.temp.name) / "groups.toml"
        def write(until):
            groups.write_text(
                "[group.daily]\nbalance = 2\nrungs = [\n"
                f'  {{ provider = "grok", model = "claude-opus-5-5", effort = "high", first = true, until = "{until}" }},\n'
                '  { provider = "antigravity", model = "neon@latest", effort = "medium" },\n'
                '  { provider = "codex", model = "sol@latest", effort = "high" },\n'
                "]\n")
        os.environ["JAMSESSION_GROUPS"] = str(groups)
        self.addCleanup(os.environ.__setitem__, "JAMSESSION_GROUPS", str(TIERS_GROUPS))
        self.routes.write_text('[route.chat]\ngroup = "daily"\n')
        usage = [{"agent": "antigravity", "status": "ok", "windows": [{"remaining_percent": 30}]},
                 {"agent": "codex", "status": "ok", "windows": [{"remaining_percent": 90}]}]
        write("2099-01-01T00:00:00Z")
        self.assertEqual(self.balanced_order("chat", usage), ["grok", "codex", "antigravity"])
        write("2000-01-01T00:00:00Z")
        self.assertEqual(self.balanced_order("chat", usage), ["codex", "antigravity"])

    def test_a_claude_rung_leads_with_its_best_account(self):
        self.write_groups(balance=2)
        (Path(self.temp.name) / "no-accounts.toml").write_text("[claude.personal]\n[claude.work]\n")
        self.routes.write_text('[route.chat]\ngroup = "daily"\n')

        def claude(personal, work):
            return [{"agent": "antigravity", "status": "ok", "windows": [{"remaining_percent": 40}]},
                    {"agent": "claude", "account": "personal", "status": "ok", "windows": [{"remaining_percent": personal}]},
                    {"agent": "claude", "account": "work", "status": "ok", "windows": [{"remaining_percent": work}]}]

        reply, _ = self.run_helper({}, "route", "chat", usage=claude(60, 90))
        self.assertEqual([line.split()[0] for line in reply.stdout.splitlines()],
                         ["claude:work", "antigravity", "claude:personal", "codex"], reply.stderr)
        reply, _ = self.run_helper({}, "route", "chat", usage=claude(60, 3))  # work is under the 5% cutoff
        self.assertEqual([line.split()[0] for line in reply.stdout.splitlines()],
                         ["claude:personal", "antigravity", "claude:work", "codex"], reply.stderr)
        (Path(self.temp.name) / "no-accounts.toml").write_text('[claude.api]\nkind = "api"\n[claude.personal]\n[claude.work]\n')
        reply, _ = self.run_helper({}, "route", "chat", usage=claude(6, 8))
        order = [line.split()[0] for line in reply.stdout.splitlines()]
        self.assertEqual([item for item in order if item.startswith("claude")], ["claude:work", "claude:personal", "claude:api"],
                         "a paid API account goes after every plan account")
        self.routes.write_text('[route.steady]\ngroup = "daily"\nbalance = false\n[route.chat]\ngroup = "daily"\nbalance = "accounts"\n')
        providers = lambda name: list(dict.fromkeys(line.split()[0] for line in self.run_helper({}, "route", name, usage=claude(60, 90))[0].stdout.splitlines()))
        self.assertLess(providers("steady").index("claude:personal"), providers("steady").index("claude:work"))
        self.assertEqual([providers("chat")[0], *[item for item in providers("chat") if item.startswith("claude")][:2]],
                         [providers("steady")[0], "claude:work", "claude:personal"], "providers keep the group's order; accounts do not")

    def test_a_balanced_rungs_route_starts_on_the_account_with_room(self):
        (Path(self.temp.name) / "no-accounts.toml").write_text("[codex.personal]\n[codex.work]\n")
        self.routes.write_text('[route.design]\nbalance = 2\nrungs = [{ provider = "codex", model = "astra@latest", effort = "xhigh" },'
                               ' { provider = "antigravity", model = "neon@latest", effort = "xhigh" }]\n')

        def codex(personal, work):
            return [{"agent": "codex", "account": "personal", "status": "ok", "windows": [{"remaining_percent": personal}]},
                    {"agent": "codex", "account": "work", "status": "ok", "windows": [{"remaining_percent": work}]}]

        self.assertEqual(self.balanced_order("design", codex(7, 96)), ["codex:work", "codex:personal", "antigravity"])
        self.assertEqual(self.balanced_order("design", codex(80, 40)), ["codex:personal", "codex:work", "antigravity"])

    def test_a_resumed_route_session_goes_back_to_the_pool_that_started_it(self):
        self.write_groups(balance=2)
        self.routes.write_text('[route.lead]\ngroup = "daily"\n')
        neon_low = [{"agent": "antigravity", "status": "ok", "windows": [{"remaining_percent": 30}]},
                    {"agent": "claude", "status": "ok", "windows": [{"remaining_percent": 90}]}]
        # The owner is known from the session line, even when that run then dies.
        reply, calls = self.run_helper({"claude": [1, "", "session: lead-1\n"]},
                                       "run", "--route", "lead", "new", "edit", "go", usage=neon_low)
        self.assertEqual(reply.returncode, 1, reply.stderr)
        self.assertEqual(calls[-1][1:3], ["claude", "new"])
        claude_low = [{"agent": "antigravity", "status": "ok", "windows": [{"remaining_percent": 95}]},
                      {"agent": "claude", "status": "ok", "windows": [{"remaining_percent": 30}]}]
        reply, calls = self.run_helper({}, "run", "--route", "lead", "lead-1", "edit", "more", usage=claude_low)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual(calls[-1][1:3], ["claude", "lead-1"])
        # Under the usage floor, a resume still stays with its pool rather than lose the conversation.
        nearly_out = [{"agent": "antigravity", "status": "ok", "windows": [{"remaining_percent": 95}]},
                      {"agent": "claude", "status": "ok", "windows": [{"remaining_percent": 3}]}]
        reply, calls = self.run_helper({}, "run", "--route", "lead", "lead-1", "edit", "more", usage=nearly_out)
        self.assertEqual(calls[-1][1:3], ["claude", "lead-1"], reply.stderr)
        # A session no route run started is not balanced: it resumes on the group's first rung, as before.
        reply, calls = self.run_helper({}, "run", "--route", "lead", "other-1", "edit", "more", usage=neon_low)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual(calls[-1][1:3], ["antigravity", "other-1"])

    def test_a_resumed_session_keeps_its_account_after_the_route_drops_it(self):
        (Path(self.temp.name) / "no-accounts.toml").write_text("[codex.first]\n[codex.second]\n")
        rungs = ' { provider = "antigravity", model = "neon@latest", effort = "xhigh" }]\n'
        self.routes.write_text('[route.design]\nrungs = [{ provider = "codex", model = "astra@latest", effort = "xhigh" },' + rungs)
        self.run_helper({"codex:first": [0, "ok", "session: design-1\n"]}, "run", "--route", "design", "new", "read", "go")
        # The route now pins the other account; the session still resumes where it started.
        self.routes.write_text('[route.design]\nrungs = [{ provider = "codex:second", model = "astra@latest", effort = "xhigh" },'
                               + rungs)
        reply, calls = self.run_helper({}, "run", "--route", "design", "design-1", "read", "more")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual(calls[-1][1:3], ["codex:first", "design-1"])
        self.assertIn("stays on codex:first", reply.stderr)
        # A route without the session's provider starts new rather than hand it the wrong session id.
        self.routes.write_text('[route.design]\nrungs = [' + rungs.lstrip())
        reply, calls = self.run_helper({}, "run", "--route", "design", "design-1", "read", "more")
        self.assertEqual(calls[-1][1:3], ["antigravity", "new"])
        self.assertIn("starting new with only this prompt", reply.stderr)

    def test_an_exhausted_devin_model_is_skipped_without_launching_devin(self):
        marks = Path(self.temp.name) / "devin-marks"
        marks.mkdir()
        (marks / "devin-exhausted-swe-2").write_text(f"{int(__import__('time').time())}\n")
        saved = os.environ["JAMSESSION_DEVIN_EXHAUSTED_DIR"]
        os.environ.update(JAMSESSION_DEVIN_EXHAUSTED_DIR=str(marks), JAMSESSION_DEVIN_EXHAUSTED_HOLD="3600")
        try:
            self.routes.write_text('[archetype.cheap]\nrungs = [{ provider = "devin", model = "swe-2.1@latest", effort = "max", meter = false },'
                                   ' { provider = "codex", model = "gpt-6.2-sol", effort = "medium" }]\n[route.cheap]\narchetype = "cheap"\n')
            reply, calls = self.run_helper({}, "run", "--route", "cheap", "new", "edit", "hi")
        finally:
            os.environ.update(JAMSESSION_DEVIN_EXHAUSTED_DIR=saved, JAMSESSION_DEVIN_EXHAUSTED_HOLD="0")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual([call[1] for call in calls], ["codex"])
        self.assertIn("Devin quota exhausted", reply.stderr)

    def test_a_group_panel_seats_distinct_models_skipping_spent_pools(self):
        self.write_groups()
        self.routes.write_text('[route.council]\ngroup = "premium"\nsize = 3\n')
        spent = [{"agent": "claude", "status": "ok", "windows": [{"remaining_percent": 1}]}]
        reply, _ = self.run_helper({}, "route", "council", usage=spent)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        seats = [line.split()[0] for line in reply.stdout.splitlines()[1:]]
        self.assertEqual(seats, ["codex", "antigravity"])  # Fable is spent; Sol shares Astra's pool

    def test_an_archetype_route_expands_its_rungs(self):
        self.routes.write_text(
            "[archetype.owner]\n"
            "rungs = [\n"
            '  { provider = "claude:work", model = "opus@latest", effort = "high" },\n'
            '  { provider = "codex", model = "sol@latest", effort = "medium" },\n'
            "]\n"
            '[route.lead]\n'
            'archetype = "owner"\n'
        )
        reply, _calls = self.run_helper({}, "route", "lead")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual(
            reply.stdout,
            "claude:work opus@latest high archetype=owner\n"
            "codex sol@latest medium archetype=owner\n")
        reply, _calls = self.run_helper({}, "route", "--json", "lead")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        candidates = json.loads(reply.stdout)["candidates"]
        self.assertEqual(candidates[0]["provider"], "claude")
        self.assertEqual(candidates[0]["account"], "work")
        self.assertEqual(candidates[0]["archetype"], "owner")
        self.assertEqual(candidates[1]["provider"], "codex")
        self.assertEqual(candidates[1]["effort"], "medium")
        self.assertNotIn("account", candidates[1])

    def test_an_archetype_effort_override_applies_to_every_rung(self):
        self.routes.write_text(
            "[archetype.owner]\n"
            "rungs = [\n"
            '  { provider = "claude", model = "opus@latest", effort = "low" },\n'
            '  { provider = "grok", model = "grok@latest", effort = "low" },\n'
            "]\n"
            "[route.lead]\n"
            'archetype = "owner"\n'
            'effort = "max"\n'
        )
        reply, _calls = self.run_helper({}, "route", "lead")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual(
            reply.stdout,
            "claude opus@latest max archetype=owner\n"
            "grok grok@latest high archetype=owner\n")

    def test_a_panel_picks_distinct_providers_from_archetype_heads(self):
        self.routes.write_text(
            "[archetype.owner]\n"
            "rungs = [\n"
            '  { provider = "claude", model = "opus@latest", effort = "high" },\n'
            '  { provider = "codex", model = "sol@latest", effort = "high" },\n'
            "]\n"
            "[archetype.thinker]\n"
            "rungs = [\n"
            '  { provider = "claude", model = "fable@latest", effort = "high" },\n'
            '  { provider = "grok", model = "grok@latest", effort = "high" },\n'
            "]\n"
            "[archetype.extra]\n"
            "rungs = [\n"
            '  { provider = "codex", model = "sol@latest", effort = "high" },\n'
            '  { provider = "muse", model = "spark@latest", effort = "low" },\n'
            "]\n"
            "[route.review]\n"
            'from_archetypes = ["owner", "thinker", "extra"]\n'
            "size = 3\n"
            "[route.short]\n"
            'from_archetypes = ["owner", "thinker", "extra"]\n'
            "size = 2\n"
            "[route.listed]\n"
            "size = 1\n"
            "from = [\n"
            '  { provider = "claude", model = "opus@latest", effort = "high" },\n'
            '  { provider = "codex", model = "sol@latest", effort = "medium" },\n'
            "]\n"
        )
        usage = [
            {"agent": "claude", "status": "ok", "windows": [
                {"remaining_percent": 4, "window_minutes": 10080, "bucket_id": "weekly"}]},
            {"agent": "codex", "status": "ok", "windows": [
                {"remaining_percent": 80, "window_minutes": 10080, "bucket_id": "weekly"}]},
            {"agent": "grok", "status": "ok", "windows": [
                {"remaining_percent": 90, "window_minutes": 10080, "bucket_id": "weekly"}]},
            {"agent": "muse", "status": "ok", "windows": [
                {"remaining_percent": 70, "window_minutes": 10080, "bucket_id": "weekly"}]},
        ]
        reply, _calls = self.run_helper({}, "route", "review", usage=usage)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual(
            reply.stdout,
            "panel: 3 of these\n"
            "codex sol@latest high archetype=owner\n"
            "grok grok@latest high archetype=thinker\n"
            "muse spark@latest low archetype=extra\n")
        short, _calls = self.run_helper({}, "route", "short", usage=usage)
        self.assertEqual(short.returncode, 0, short.stderr)
        self.assertEqual(
            short.stdout,
            "panel: 2 of these\n"
            "codex sol@latest high archetype=owner\n"
            "grok grok@latest high archetype=thinker\n")
        listed, _calls = self.run_helper({}, "route", "listed")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(
            listed.stdout,
            "panel: 1 of these\n"
            "claude opus@latest high\n"
            "codex sol@latest medium\n")
        self.assertNotIn("archetype=", listed.stdout)

    def test_an_unknown_archetype_is_a_clear_error(self):
        self.routes.write_text(
            "[archetype.owner]\n"
            "rungs = [\n"
            '  { provider = "claude", model = "opus@latest", effort = "high" },\n'
            "]\n"
            "[route.lead]\n"
            'archetype = "missing"\n'
            "[route.review]\n"
            'from_archetypes = ["owner", "missing"]\n'
        )
        reply, _calls = self.run_helper({}, "route", "lead")
        self.assertEqual(reply.returncode, 2, reply.stderr)
        self.assertIn("unknown archetype 'missing'", reply.stderr)
        self.assertIn("known: owner", reply.stderr)
        panel, _calls = self.run_helper({}, "route", "review")
        self.assertEqual(panel.returncode, 2, panel.stderr)
        self.assertIn("unknown archetype 'missing'", panel.stderr)

    def test_live_usage_probes_only_checked_provider_and_respects_grok_cache(self):
        root = Path(self.temp.name)
        cache = root / "usage-cache.json"
        grok_log = root / "grok-calls.log"
        fake_grok = root / "fake-grok"
        fake_grok.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "with open(os.environ['GROK_LOG'], 'a') as fh:\n"
            "    fh.write(json.dumps({'argv': sys.argv[1:], 'unify': os.environ.get('GROK_UNIFY_ASK')}) + '\\n')\n"
            "if sys.argv[1:3] == ['usage', '--json']:\n"
            "    print(json.dumps({'status': 'ok', 'plan': 'Team', 'period': 'monthly', 'usedPercent': 10, 'resetsAt': '2026-12-06T20:43:34Z'}))\n"
            "    sys.exit(0)\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        fake_grok.chmod(0o755)
        usage_cli = root / "jamsession-live"
        usage_cli.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, subprocess, sys\n"
            "args = sys.argv[1:]\n"
            "if args and args[0] == 'usage':\n"
            "    with open(os.environ['FAKE_CALLS'], 'a') as fh:\n"
            "        fh.write(json.dumps(args) + '\\n')\n"
            "    proc = subprocess.run([os.environ['REAL_USAGE'], *args[1:]], capture_output=True, text=True)\n"
            "    sys.stdout.write(proc.stdout)\n"
            "    sys.stderr.write(proc.stderr)\n"
            "    sys.exit(proc.returncode)\n"
            "stdin = sys.stdin.read()\n"
            "with open(os.environ['FAKE_CALLS'], 'a') as fh:\n"
            "    fh.write(json.dumps(args + [stdin]) + '\\n')\n"
            "sys.stdout.write('ok')\n",
            encoding="utf-8",
        )
        usage_cli.chmod(0o755)
        self.routes.write_text(
            "[route.lead]\n"
            'rungs = [{ provider = "codex", model = "gpt-6.1-sol", effort = "high" }]\n'
            "[route.grok_only]\n"
            'rungs = [{ provider = "grok", model = "grok-4.7", effort = "high" }]\n',
            encoding="utf-8",
        )

        def run_live(route_name):
            env = dict(
                os.environ,
                JAMSESSION_CLI=str(usage_cli),
                REAL_USAGE=str(ROOT / "usage" / "jamsession_usage"),
                FAKE_CALLS=str(self.calls),
                GROK_LOG=str(grok_log),
                JAMSESSION_GROK_BIN=str(fake_grok),
                JAMSESSION_CODEX_BIN=str(root / "no-codex"),
                JAMSESSION_USAGE_TIMEOUT="5",
                JAMSESSION_MODELS=str(ROOT / "models.toml"),
                JAMSESSION_ROUTES=str(self.routes),
                JAMSESSION_ADAPTER_DIR=str(self.adapters),
                JAMSESSION_LATEST_CACHE=str(root / "latest.json"),
                JAMSESSION_ACCOUNTS=str(root / "no-accounts.toml"),
                JAMSESSION_SESSION_ACCOUNTS=str(root / "no-sessions.json"),
                JAMSESSION_SPEND=str(root / "no-spend.json"),
                JAMSESSION_USAGE_CACHE=str(cache),
                JAMSESSION_ROUTE_SESSIONS=str(root / "route-sessions"),
            )
            env.pop("JAMSESSION_USAGE_JSON", None)
            env.pop("JAMSESSION_USAGE_TTL", None)
            return subprocess.run(
                [sys.executable, str(ROOT / "usage" / "jamsession_failover.py"),
                 "run", "--route", route_name, "new", "edit", "ping"],
                env=env, capture_output=True, text=True, timeout=30,
            )

        # 1. A non-Grok route with an empty cache probes ONLY its provider, never all providers or Grok.
        reply = run_live("lead")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertEqual([call for call in calls if call[0] == "usage"], [["usage", "codex", "--json"]])
        self.assertFalse(grok_log.exists())

        # 1b. With fresh cached codex usage, the non-Grok route never probes usage at all.
        self.calls.unlink()
        cache.write_text(json.dumps({
            "schema_version": 1, "status": "complete",
            "providers": [{"agent": "codex", "status": "ok", "checked_at": int(time.time()),
                           "windows": [{"remaining_percent": 80, "window_minutes": 10080}]}],
        }), encoding="utf-8")
        reply = run_live("lead")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertFalse(any(call[0] == "usage" for call in calls), calls)
        self.assertFalse(grok_log.exists())

        # 2. A Grok route with no cached Grok row probes ONLY grok via non-TUI `grok usage --json`.
        self.calls.unlink()
        reply = run_live("grok_only")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        usage_calls = [call for call in calls if call[0] == "usage"]
        self.assertEqual(usage_calls, [["usage", "grok", "--json"]])
        grok_calls = [json.loads(line) for line in grok_log.read_text().splitlines()]
        self.assertEqual(len(grok_calls), 1)
        self.assertEqual(grok_calls[0]["argv"], ["usage", "--json"])
        self.assertEqual(grok_calls[0]["unify"], "0")
        self.assertNotIn("--fullscreen", grok_calls[0]["argv"])

        # 3. A second Grok route run within the 1-hour cache window does not probe Grok again.
        self.calls.unlink()
        reply = run_live("grok_only")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertFalse(any(call[0] == "usage" for call in calls), calls)
        grok_calls = [json.loads(line) for line in grok_log.read_text().splitlines()]
        self.assertEqual(len(grok_calls), 1)

        # 4. Once the cached Grok row ages past 1 hour, one new non-TUI probe runs.
        stored = json.loads(cache.read_text(encoding="utf-8"))
        for row in stored["providers"]:
            if row.get("agent") == "grok":
                row["checked_at"] = int(time.time()) - 3700
        cache.write_text(json.dumps(stored), encoding="utf-8")
        self.calls.unlink()
        reply = run_live("grok_only")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        grok_calls = [json.loads(line) for line in grok_log.read_text().splitlines()]
        self.assertEqual(len(grok_calls), 2)
        self.assertEqual(grok_calls[1]["argv"], ["usage", "--json"])

    def test_skip_until_and_rung_until_auto_revert(self):
        root = Path(self.temp.name)
        accounts_file = root / "accounts.toml"
        accounts_file.write_text(
            '[claude.personal]\n'
            'min_usage = 5\n'
            'skip_until = "2026-12-02T11:00:00-08:00"\n'
            'env = { CLAUDE_CONFIG_DIR = "~/.claude-personal" }\n'
            '[claude.work]\n'
            'min_usage = 5\n'
            'skip_until = "2026-12-02T11:00:00-08:00"\n'
            'env = { CLAUDE_CONFIG_DIR = "~/.claude" }\n'
            '[grok.ir]\n'
            'min_usage = 5\n'
            'env = { GROK_HOME = "~/.grok" }\n',
            encoding="utf-8",
        )
        groups_file = root / "groups.toml"
        groups_file.write_text(
            '[group.daily]\n'
            'balance = 2\n'
            'rungs = [\n'
            '  { provider = "antigravity", model = "neon@latest", effort = "medium" },\n'
            '  { provider = "claude", model = "opus@latest", effort = "medium" },\n'
            '  { provider = "codex", model = "sol@latest", effort = "high" },\n'
            ']\n'
            '[group.efficient]\n'
            'rungs = [\n'
            '  { provider = "devin", model = "swe-2.1@latest", effort = "max", meter = false },\n'
            '  { provider = "claude", model = "sonnet@latest", effort = "high" },\n'
            '  { provider = "codex", model = "terra@latest", effort = "high" },\n'
            '  { provider = "grok:ir", model = "claude-sonnet-5-5", effort = "high", until = "2026-12-02T11:00:00-08:00" },\n'
            ']\n',
            encoding="utf-8",
        )
        routes_file = root / "routes.toml"
        routes_file.write_text(
            '[route.lead]\n'
            'group = "daily"\n'
            '[route.implement]\n'
            'group = "efficient"\n',
            encoding="utf-8",
        )

        def inspect_route(name: str, now_iso: str) -> list[str]:
            env = {
                **os.environ,
                "JAMSESSION_ACCOUNTS": str(accounts_file),
                "JAMSESSION_GROUPS": str(groups_file),
                "JAMSESSION_ROUTES": str(routes_file),
                "JAMSESSION_NOW": now_iso,
                "JAMSESSION_USAGE_JSON": str(root / "empty-usage.json"),
            }
            out = subprocess.run(
                [sys.executable, str(ROOT / "usage" / "jamsession_failover.py"), "route", name],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(out.returncode, 0, out.stderr)
            return [line.split()[0] for line in out.stdout.splitlines() if line.strip()]

        # Before reset: Claude accounts are omitted; grok:ir fallback is active on implement only.
        self.assertEqual(inspect_route("lead", "2026-11-30T19:00:00-08:00"), ["antigravity", "codex"])
        self.assertEqual(inspect_route("implement", "2026-11-30T19:00:00-08:00"), ["devin", "codex", "grok:ir"])

        # After reset: Claude accounts return automatically and temporary grok:ir rung expires.
        self.assertEqual(
            inspect_route("lead", "2026-12-02T11:00:00-08:00"),
            ["antigravity", "claude:personal", "claude:work", "codex"],
        )
        self.assertEqual(
            inspect_route("implement", "2026-12-02T11:00:00-08:00"),
            ["devin", "claude:personal", "claude:work", "codex"],
        )

        # Explicit account prepare still works while skip_until is active (manual/direct message).
        old_env = {k: os.environ.get(k) for k in ("JAMSESSION_ACCOUNTS", "JAMSESSION_NOW")}
        try:
            os.environ["JAMSESSION_ACCOUNTS"] = str(accounts_file)
            os.environ["JAMSESSION_NOW"] = "2026-11-30T19:00:00-08:00"
            account, _, _ = failover.accounts.prepare("existing", "claude", "sess-1", "work")
            self.assertEqual(account, "work")
            self.assertEqual(failover.accounts.first_eligible("claude"), "")
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        # New sessions avoid the skipped account; a session it already holds resumes there.
        sessions = root / "route-sessions"
        sessions.mkdir(exist_ok=True)
        (sessions / "sess-held").write_text("claude:personal")
        one_paused = root / "one-paused.toml"
        one_paused.write_text('[claude.personal]\nskip_until = "2026-12-02T11:00:00-08:00"\n[claude.work]\n', encoding="utf-8")
        paused = {"JAMSESSION_ACCOUNTS": str(one_paused), "JAMSESSION_GROUPS": str(groups_file),
                  "JAMSESSION_ROUTES": str(routes_file), "JAMSESSION_NOW": "2026-11-30T19:00:00-08:00"}
        reply, calls = self.run_helper({}, "run", "--route", "lead", "new", "edit", "go", extra_env=paused)
        self.assertEqual(calls[-1][1], "antigravity", reply.stderr)
        reply, calls = self.run_helper({}, "run", "--route", "lead", "sess-held", "edit", "go", extra_env=paused)
        self.assertEqual(calls[-1][1:3], ["claude:personal", "sess-held"], reply.stderr)

        # Naive timestamp without timezone offset is rejected.
        bad = root / "bad-accounts.toml"
        bad.write_text('[claude.personal]\nskip_until = "2026-12-02T11:00:00"\n', encoding="utf-8")
        old_acc = os.environ.get("JAMSESSION_ACCOUNTS")
        try:
            os.environ["JAMSESSION_ACCOUNTS"] = str(bad)
            with self.assertRaises(failover.accounts.AccountError):
                failover.accounts.load()
        finally:
            if old_acc is None:
                os.environ.pop("JAMSESSION_ACCOUNTS", None)
            else:
                os.environ["JAMSESSION_ACCOUNTS"] = old_acc

    def test_streaming_passes_flag_and_retries_refusal_before_stdout(self):
        reply, calls = self.run_helper(
            {"claude": [REFUSAL, "", "refusal: limit: quota\n"], "devin": [0, "streamed answer\n"]},
            "run", "--stream", "claude", "new", "claude-opus-5-5", "medium", "edit", "do it",
        )
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual(reply.stdout, "streamed answer\n")
        self.assertEqual([call[:3] for call in calls], [["run", "--stream", "claude"], ["run", "--stream", "devin"]])
        self.assertIn("ran: provider=devin model=claude-opus-5-5 effort=medium session=new", reply.stderr)

    def test_streaming_stops_on_refusal_after_stdout_was_emitted(self):
        reply, calls = self.run_helper(
            {"claude": [REFUSAL, "partial reply\n", "refusal: limit: mid-turn\n"], "devin": [0, "second answer\n"]},
            "run", "--stream", "claude", "new", "claude-opus-5-5", "medium", "edit", "do it",
        )
        self.assertEqual(reply.returncode, REFUSAL, reply.stderr)
        self.assertEqual(reply.stdout, "partial reply\n")
        self.assertNotIn("second answer", reply.stdout)
        self.assertEqual(len(calls), 1)
        self.assertIn("refused after streaming output", reply.stderr)

    def test_streaming_empty_success_still_reports_completion_unknown(self):
        reply, calls = self.run_helper(
            {"claude": [0, "  \n", "session: empty-stream\n"], "devin": [0, "second\n"]},
            "run", "--stream", "claude", "new", "claude-opus-5-5", "medium", "edit", "do it",
        )
        self.assertEqual(reply.returncode, 1, reply.stderr)
        self.assertEqual(len(calls), 1)
        self.assertIn("completion unknown", reply.stderr)

    def test_streaming_env_var_enables_streaming_for_routes_and_tiers(self):
        self.routes.write_text('[route.fast]\nrungs = [{ provider = "claude", model = "opus@latest", effort = "medium" }]\n')
        reply, calls = self.run_helper(
            {"claude": [0, "route streamed\n"]},
            "run", "--route", "fast", "new", "edit", "go",
            extra_env={"JAMSESSION_STREAM": "1"},
        )
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual(reply.stdout, "route streamed\n")
        self.assertEqual(calls[0][:3], ["run", "--stream", "claude"])

    def test_streaming_flushes_stdout_live_before_child_exits(self):
        root = Path(self.temp.name)
        gate = root / "release-gate"
        env = dict(
            os.environ,
            JAMSESSION_CLI=str(self.cli),
            FAKE_CALLS=str(self.calls),
            FAKE_PLAN=json.dumps({"claude": [0, ["FIRST_CHUNK\n", "SECOND_CHUNK\n"], "session: live-1\n"]}),
            FAKE_STREAM_GATE=str(gate),
            JAMSESSION_USAGE_JSON=str(self.usage),
            JAMSESSION_MODELS=str(ROOT / "models.toml"),
            JAMSESSION_ROUTES=str(self.routes),
            JAMSESSION_ADAPTER_DIR=str(self.adapters),
            JAMSESSION_LATEST_CACHE=str(root / "latest.json"),
            JAMSESSION_ACCOUNTS=str(root / "no-accounts.toml"),
            JAMSESSION_SESSION_ACCOUNTS=str(root / "no-sessions.json"),
            JAMSESSION_SPEND=str(root / "no-spend.json"),
            JAMSESSION_USAGE_CACHE=str(root / "no-usage-cache.json"),
            JAMSESSION_ROUTE_SESSIONS=str(root / "route-sessions"),
        )
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "usage" / "jamsession_failover.py"),
             "run", "--stream", "claude", "new", "claude-opus-5-5", "medium", "edit", "live"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            first_line = proc.stdout.readline()
            self.assertEqual(first_line, "FIRST_CHUNK\n")
            self.assertIsNone(proc.poll(), "first chunk should arrive before child exits")
            gate.write_text("go")
            rest, stderr = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 0, stderr)
            self.assertEqual(rest, "SECOND_CHUNK\n")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()


if __name__ == "__main__":
    unittest.main()
