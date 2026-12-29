#!/usr/bin/env bash

set -u

# A developer with Jam Session configured in their own environment must not have
# those values leak into the fixtures. Otherwise the suite writes into the
# checkout instead of its temporary directories.
unset JAMSESSION_HOME JAMSESSION_ADAPTER_DIR JAMSESSION_CONFIG JAMSESSION_SKILL_DIR \
  JAMSESSION_PACK_DIR JAMSESSION_SOURCE_URL JAMSESSION_INSTALL_URL JAMSESSION_CWD \
  JAMSESSION_CODEX_BIN JAMSESSION_CLAUDE_BIN JAMSESSION_CURSOR_BIN \
  JAMSESSION_GROK_BIN JAMSESSION_COPILOT_BIN JAMSESSION_DEVIN_BIN JAMSESSION_MUSE_BIN \
  JAMSESSION_ANTIGRAVITY_BIN \
  JAMSESSION_CODEX_CONTROL_SOCKET JAMSESSION_PYTHON_BIN \
  CLAUDE_CONFIG_DIR CLAUDE_ENV_FILE CODEX_HOME GROK_HOME \
  JAMSESSION_CLAUDE_ACCOUNT JAMSESSION_CODEX_ACCOUNT JAMSESSION_CURSOR_ACCOUNT \
  JAMSESSION_GROK_ACCOUNT JAMSESSION_COPILOT_ACCOUNT JAMSESSION_DEVIN_ACCOUNT \
  JAMSESSION_MUSE_ACCOUNT JAMSESSION_ANTIGRAVITY_ACCOUNT \
  JAMSESSION_SECURITY_BIN JAMSESSION_SPEND \
  JAMSESSION_ACCOUNT_KIND JAMSESSION_ACCOUNT_NAME JAMSESSION_ACCOUNT_BACKEND \
  JAMSESSION_ACCOUNT_PROVIDER JAMSESSION_MODELS JAMSESSION_FAILOVER_STEP \
  JAMSESSION_USAGE_CACHE JAMSESSION_STREAM JAMSESSION_STREAM_CLI JAMSESSION_AUTH_UNSET

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/jamsession-test.XXXXXX")"
control_fixture_pid=""
trap '[ -z "$control_fixture_pid" ] || kill "$control_fixture_pid" 2>/dev/null; rm -rf "$TEMP_ROOT"' EXIT HUP INT TERM
JAMSESSION_CONFIG="$TEMP_ROOT/jamsession.conf"
export JAMSESSION_CONFIG
# A real Grok out-of-credit marker would make every Grok run here refuse.
export JAMSESSION_GROK_NO_CREDIT_MARK="$TEMP_ROOT/no-grok-mark"
# Likewise a real Devin quota marker, and a test run must not clear one.
export JAMSESSION_DEVIN_EXHAUSTED_DIR="$TEMP_ROOT/devin-exhausted"
: >"$JAMSESSION_CONFIG"
# A real accounts.toml would retag usage JSON and change every claude run.
# These paths are intentionally missing.
JAMSESSION_ACCOUNTS="$TEMP_ROOT/no-accounts.toml"
JAMSESSION_SESSION_ACCOUNTS="$TEMP_ROOT/no-session-accounts.json"
JAMSESSION_SPEND="$TEMP_ROOT/no-spend.json"
JAMSESSION_USAGE_CACHE="$TEMP_ROOT/usage-cache.json"
export JAMSESSION_ACCOUNTS JAMSESSION_SESSION_ACCOUNTS JAMSESSION_SPEND JAMSESSION_USAGE_CACHE
# Launches must never start a real background usage refresh.
export JAMSESSION_USAGE_REFRESH=0

passed=0
failed=0

pass() { passed=$((passed + 1)); printf 'PASS: %s\n' "$1"; }
fail() { failed=$((failed + 1)); printf 'FAIL: %s\n' "$1" >&2; }

check() {
  local label="$1"
  shift
  if "$@"; then pass "$label"; else fail "$label"; fi
}

run_command() {
  stdout_file="$TEMP_ROOT/stdout"
  stderr_file="$TEMP_ROOT/stderr"
  status=0
  "$@" >"$stdout_file" 2>"$stderr_file" || status=$?
}

contains() { grep -Fq -- "$2" "$1"; }
equals() { [ "$(cat "$1")" = "$2" ]; }

# Modes are asserted, never repaired. A repository file that ships non-executable
# would otherwise be hidden by the test run that fixes it.
check "the CLI ships executable" test -x "$ROOT/jamsession"
check "the installer ships executable" test -x "$ROOT/install.sh"
check "the usage helper ships executable" test -x "$ROOT/usage/jamsession_usage"
non_executable_adapter=""
for adapter in "$ROOT"/adapters/jamsession_*; do
  [ -x "$adapter" ] || non_executable_adapter="$adapter"
done
check "every adapter ships executable" test -z "$non_executable_adapter"
check "the adapter helper ships non-executable" test ! -x "$ROOT/adapters/_jamsession_adapter_common"

INBOX_HOME="$TEMP_ROOT/inbox-home"
INBOX_DIR="$INBOX_HOME/.agents/jamsession/inbox"
INBOX_PROJECT="$TEMP_ROOT/inbox-project"
INBOX_TRANSCRIPTS="$INBOX_HOME/.claude/projects/-inbox-project"
mkdir -p "$INBOX_PROJECT/.agents" "$INBOX_PROJECT/subdir" "$INBOX_TRANSCRIPTS"
MANAGER=11111111-aaaa-4aaa-8aaa-000000000001
MANAGER_2="$MANAGER-2"
PARALLEL=11111111-aaaa-4aaa-8aaa-000000000003
OTHER=11111111-aaaa-4aaa-8aaa-000000000004
ARRIVAL=11111111-aaaa-4aaa-8aaa-000000000005
for inbox_session in "$MANAGER" "$MANAGER_2" "$PARALLEL" "$OTHER" "$ARRIVAL"; do
  printf '{"type":"user","sessionId":"%s","cwd":"%s"}\n' "$inbox_session" "$INBOX_PROJECT" >"$INBOX_TRANSCRIPTS/$inbox_session.jsonl"
done
with_inbox_home() { env HOME="$INBOX_HOME" "$@"; }
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT/subdir" "$ROOT/jamsession" inbox manager write worker-123 'labels are refused'
check "inbox refuses a label recipient" test "$status" -eq 2
check "a refused label explains how to address the note" contains "$stderr_file" 'not a session ID'
check "a refused label queues nothing" test ! -e "$INBOX_DIR"
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT/subdir" "$ROOT/jamsession" inbox 99999999-0000-4000-8000-000000000000 write worker-123 'unknown'
check "inbox refuses an unknown session ID" test "$status" -eq 2
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT/subdir" "$ROOT/jamsession" inbox "$MANAGER" write worker-123 'Implemented slice A; review remains.'
check "inbox writes succeed without a provider" test "$status" -eq 0
first_note="$(cat "$stdout_file")"
check "inbox storage is the one per-user inbox under ~/.agents" test "$first_note" != "${first_note#"$(cd "$INBOX_HOME" && pwd -P)/.agents/jamsession/inbox/agent-note-$MANAGER-"}"
check "inbox writes never touch the project" test ! -e "$INBOX_PROJECT/.agents/jamsession"
check "inbox notes identify their sender" contains "$first_note" 'From: worker-123'
check "inbox notes identify their recipient" contains "$first_note" "To: $MANAGER"
check "inbox notes preserve literal content" contains "$first_note" 'Implemented slice A; review remains.'
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$MANAGER_2" write worker-456 'Do not drain me for manager.'
other_note="$(cat "$stdout_file")"
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT/subdir" "$ROOT/jamsession" inbox "$MANAGER" read
check "inbox read prints the recipient's notes" contains "$stdout_file" 'Implemented slice A; review remains.'
check "inbox read archives only after printing" test -f "$INBOX_DIR/archive/${first_note##*/}"
check "inbox read removes the live copy" test ! -e "$first_note"
check "inbox IDs with a shared prefix remain distinct" test -f "$other_note"
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$MANAGER" read
check "a drained inbox does not repeat archived notes" test ! -s "$stdout_file"

# A nudge points at the note; the note's text never goes to the app's queue.
NUDGED=11111111-aaaa-4aaa-8aaa-000000000006
NUDGE_ADAPTERS="$TEMP_ROOT/nudge-adapters"
mkdir -p "$NUDGE_ADAPTERS" "$INBOX_HOME/.codex/sessions/2026/01/01"
printf '{"type":"session_meta","payload":{"id":"%s","cwd":"%s"}}\n' "$NUDGED" "$INBOX_PROJECT" >"$INBOX_HOME/.codex/sessions/2026/01/01/rollout-2026-01-01T00-00-00-$NUDGED.jsonl"
printf '#!/bin/bash\nprintf "%%s\\n" "$@" >>"%s"\n' "$TEMP_ROOT/nudges" >"$NUDGE_ADAPTERS/jamsession_codex"
chmod +x "$NUDGE_ADAPTERS/jamsession_codex"
run_command with_inbox_home env JAMSESSION_NUDGE_WAIT=0 JAMSESSION_ADAPTER_DIR="$NUDGE_ADAPTERS" "$ROOT/jamsession" inbox "$NUDGED" write source --nudge codex 'A long private explanation.'
nudged_note="$(cat "$stdout_file")"; nudged_id="${nudged_note##*-"$NUDGED"-}"
check "an unread note is nudged once" contains "$TEMP_ROOT/nudges" "inbox for message ${nudged_id%.txt}"
check "a nudge never carries the note" test "$(grep -c 'long private' "$TEMP_ROOT/nudges")" -eq 0
check "a nudge leaves the note to be read" contains "$nudged_note" 'A long private explanation.'
: >"$TEMP_ROOT/nudges"
( for _ in 1 2 3 4 5 6 7 8 9 10; do sleep 0.5; for file in "$INBOX_DIR/agent-note-$NUDGED-"*; do rm -f -- "$file"; done; done ) &
run_command with_inbox_home env JAMSESSION_NUDGE_WAIT=10 JAMSESSION_ADAPTER_DIR="$NUDGE_ADAPTERS" "$ROOT/jamsession" inbox "$NUDGED" write source --nudge codex 'Read at once.'
wait
check "a note read while waiting gets no nudge" test ! -s "$TEMP_ROOT/nudges"

for index in 1 2 3 4 5; do
  env HOME="$INBOX_HOME" JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$PARALLEL" write "worker-$index" "parallel note $index" >/dev/null &
done
wait
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$PARALLEL" read
check "concurrent writers publish unique complete notes" test "$(grep -c '^From: worker-' "$stdout_file")" -eq 5

run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$OTHER" write source 'expired unread note'
expired_note="$(cat "$stdout_file")"
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$OTHER" write source 'not yet three days old'
recent_note="$(cat "$stdout_file")"
unrelated="$INBOX_DIR/agent-note-personal.txt"
printf '%s\n' 'unrelated file' >"$unrelated"
printf '%s\n' 'nested file' >"$INBOX_DIR/archive/NOTES.md"
ln -s "$unrelated" "$INBOX_DIR/agent-note-symlink-20200101T000000Z-ABCDEFGH.txt"
python3 - "$expired_note" "$recent_note" "$INBOX_DIR/archive/${first_note##*/}" "$unrelated" <<'PY'
import os, sys, time
for path, age in zip(sys.argv[1:], (3*86400+120, 3*86400-120, 3*86400+120, 10*86400)):
    stamp = time.time()-age
    os.utime(path, (stamp, stamp))
PY
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox nobody read
check "read expires unread notes older than three days" test ! -e "$expired_note"
check "read expires old archived notes" test ! -e "$INBOX_DIR/archive/${first_note##*/}"
check "cleanup keeps notes younger than three days" test -f "$recent_note"
check "cleanup keeps files outside its exact filename contract" equals "$unrelated" 'unrelated file'
check "cleanup does not follow note symlinks" test -L "$INBOX_DIR/agent-note-symlink-20200101T000000Z-ABCDEFGH.txt"
check "cleanup keeps unrelated archived files" test -f "$INBOX_DIR/archive/NOTES.md"

INBOX_FAKE_BIN="$TEMP_ROOT/inbox-fake-bin"
mkdir -p "$INBOX_FAKE_BIN"
printf '#!/bin/sh\nexit 7\n' >"$INBOX_FAKE_BIN/cat"
chmod 755 "$INBOX_FAKE_BIN/cat"
run_command with_inbox_home env PATH="$INBOX_FAKE_BIN:$PATH" JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$MANAGER_2" read
check "a failed cat is a failed drain" test "$status" -ne 0
check "a failed cat keeps the original note" test -f "$other_note"
check "a failed cat does not archive the note" test ! -e "$INBOX_DIR/archive/${other_note##*/}"
printf '%s\n' collision >"$INBOX_DIR/archive/${other_note##*/}"
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$MANAGER_2" read
check "an archive collision fails safely" test "$status" -ne 0
check "an archive collision never overwrites the saved file" equals "$INBOX_DIR/archive/${other_note##*/}" collision
check "an archive collision leaves the unread note" test -f "$other_note"

run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$ARRIVAL" write worker 'first arrival'
cat >"$INBOX_FAKE_BIN/cat" <<'EOF'
#!/bin/sh
/bin/cat "$@" || exit $?
"$INBOX_TEST_CLI" inbox "$ARRIVAL" write late-worker 'arrived during drain' >/dev/null
EOF
run_command with_inbox_home env PATH="$INBOX_FAKE_BIN:$PATH" HOME="$INBOX_HOME" ARRIVAL="$ARRIVAL" INBOX_TEST_CLI="$ROOT/jamsession" \
  JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$ARRIVAL" read
check "read finishes its initial snapshot" test "$status" -eq 0
check "a newly published note is not erased by the drain" test "$(find "$INBOX_DIR" -maxdepth 1 -name "agent-note-$ARRIVAL-*.txt" | wc -l | tr -d ' ')" -eq 1
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$ARRIVAL" read
check "notes arriving during read are available at the next checkpoint" contains "$stdout_file" 'arrived during drain'

INBOX_LINK_HOME="$TEMP_ROOT/inbox-link-home"
mkdir -p "$INBOX_LINK_HOME/.agents/jamsession" "$TEMP_ROOT/outside-inbox"
ln -s "$TEMP_ROOT/outside-inbox" "$INBOX_LINK_HOME/.agents/jamsession/inbox"
run_command env HOME="$INBOX_LINK_HOME" "$ROOT/jamsession" inbox "$MANAGER" read
check "inbox refuses a symlink root" test "$status" -eq 2
rm "$INBOX_LINK_HOME/.agents/jamsession/inbox"
mkdir "$INBOX_LINK_HOME/.agents/jamsession/inbox"
ln -s "$TEMP_ROOT/outside-inbox" "$INBOX_LINK_HOME/.agents/jamsession/inbox/archive"
run_command env HOME="$INBOX_LINK_HOME" "$ROOT/jamsession" inbox "$MANAGER" read
check "inbox refuses a symlink archive" test "$status" -eq 2
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox ../escape write source note
check "inbox rejects recipient path traversal" test "$status" -eq 2
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$MANAGER" write ../escape note
check "inbox rejects unsafe sender IDs" test "$status" -eq 2
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$MANAGER" write note
check "inbox requires sender identity" test "$status" -eq 2
run_command env HOME="$INBOX_HOME" JAMSESSION_CWD=/ "$ROOT/jamsession" inbox "$OTHER" read
check "inbox works from any directory, project or not" test "$status" -eq 0
check "inbox read from anywhere sees the same notes" contains "$stdout_file" 'not yet three days old'

run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$OTHER" write source --expires 2020-01-01T00:00:00Z 'already past'
check "inbox rejects a past --expires timestamp" test "$status" -eq 2
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$OTHER" write source --expires 6h 'soon expired note'
check "inbox accepts --expires duration on direct notes" test "$status" -eq 0
exp_direct="$(cat "$stdout_file")"
check "direct note with --expires records an Expires header" contains "$exp_direct" 'Expires: '
python3 - "$exp_direct" <<'PY'
from pathlib import Path
import sys
p = Path(sys.argv[1])
p.write_text("\n".join("Expires: 2020-01-01T00:00:00Z" if l.startswith("Expires:") else l for l in p.read_text().splitlines()) + "\n")
PY
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$OTHER" read
check "inbox read succeeds when only expired notes exist" test "$status" -eq 0
check "inbox read silently skips expired notes" test ! -s "$stdout_file"
check "inbox cleanup removes expired notes" test ! -e "$exp_direct"

run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox --broadcast "$INBOX_PROJECT" write archie --expires 12h --subject 'Release freeze' 'freeze in effect'
check "broadcast write succeeds with --expires" test "$status" -eq 0
BCAST_ID="$(cat "$stdout_file")"
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox --broadcast "$INBOX_PROJECT" list
check "broadcast list shows active broadcasts" contains "$stdout_file" "$BCAST_ID"
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$MANAGER" read
check "inbox read delivers active project broadcasts" contains "$stdout_file" 'Release freeze'
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox "$MANAGER" read
check "inbox read delivers a broadcast only once per session" test ! -s "$stdout_file"
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox --broadcast "$INBOX_PROJECT" end "$BCAST_ID"
check "broadcast end succeeds" test "$status" -eq 0
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox --broadcast "$INBOX_PROJECT" list
check "ended broadcast no longer lists" test ! -s "$stdout_file"
run_command with_inbox_home env JAMSESSION_CWD="$INBOX_PROJECT" "$ROOT/jamsession" inbox --broadcast ../escape write archie --expires 1h --subject 'Bad path' 'bad'
check "broadcast rejects unsafe project paths" test "$status" -eq 2
rm -f "$INBOX_LINK_HOME/.agents/jamsession/inbox/archive"
ln -s "$TEMP_ROOT/outside-inbox" "$INBOX_LINK_HOME/.agents/jamsession/inbox/broadcasts"
run_command env HOME="$INBOX_LINK_HOME" "$ROOT/jamsession" inbox --broadcast demo list
check "inbox refuses a symlink broadcasts directory" test "$status" -eq 2

run_command "$ROOT/jamsession" adapters
check "bundled providers are discovered" contains "$stdout_file" codex
check "adapter helper is not exposed as a provider" sh -c "! grep -Fq _jamsession '$stdout_file'"

run_command "$ROOT/jamsession" providers
check "providers lists the bundled adapters" contains "$stdout_file" claude
check "providers lists Devin" contains "$stdout_file" devin
check "providers lists Muse" contains "$stdout_file" muse
check "providers lists Antigravity" contains "$stdout_file" antigravity
cp "$stdout_file" "$TEMP_ROOT/providers-output"
run_command "$ROOT/jamsession" adapters
check "adapters is an exact alias for providers" sh -c "diff -q '$TEMP_ROOT/providers-output' '$stdout_file' >/dev/null"
run_command "$ROOT/jamsession" agents
check "agents remains an exact alias" sh -c "diff -q '$TEMP_ROOT/providers-output' '$stdout_file' >/dev/null"
run_command "$ROOT/jamsession" providers extra
check "providers rejects arguments" test "$status" -eq 2

run_command "$ROOT/jamsession" help
check "main help documents providers" contains "$stdout_file" "jamsession providers"
check "main help documents transcript discovery" contains "$stdout_file" "jamsession which <provider> [session]"
check "main help notes the adapters alias" contains "$stdout_file" "\`adapters\` is an exact alias"
check "main help does not present adapters as the primary name" sh -c "! grep -q '^  jamsession adapters\$' '$stdout_file'"
check "main help documents skills uninstall" contains "$stdout_file" "uninstall <name|all>"
check "main help no longer documents recommendation packs" sh -c "! grep -Eq 'jamsession (packs|recommend)' '$stdout_file'"

run_command "$ROOT/jamsession" packs
check "the removed packs command is rejected" test "$status" -eq 2

run_command "$ROOT/jamsession" help providers
check "provider help explains the listing" contains "$stdout_file" "Usage: jamsession providers"
check "provider help names the alias" contains "$stdout_file" "exact alias"

run_command "$ROOT/jamsession" help which
check "which help documents its optional session" contains "$stdout_file" "jamsession which <provider> [session]"
check "which help explains read-only transcript discovery" contains "$stdout_file" "read-only discovery"

run_command "$ROOT/jamsession" help configure
check "configure help does not execute its examples" test ! -s "$stderr_file"
check "configure help includes the init command" contains "$stdout_file" "jamsession init"

run_command "$ROOT/jamsession" run codex new default default maybe prompt
check "invalid access fails" test "$status" -eq 2
check "invalid access prints compact help" contains "$stderr_file" "access must be read or edit"

CUSTOM_HOME="$TEMP_ROOT/custom-home"
run_command env JAMSESSION_HOME="$CUSTOM_HOME" "$ROOT/jamsession" make-adapter antigravity
check "make-adapter creates an executable" test -x "$CUSTOM_HOME/adapters/jamsession_antigravity"
run_command env JAMSESSION_HOME="$CUSTOM_HOME" "$ROOT/jamsession" make-adapter antigravity
check "make-adapter protects an existing file" test "$status" -eq 2
run_command env JAMSESSION_HOME="$CUSTOM_HOME" "$ROOT/jamsession" make-adapter antigravity --force
check "make-adapter force replaces explicitly" test "$status" -eq 0

cat >"$CUSTOM_HOME/adapters/jamsession_echo" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >"$FAKE_LOG"
printf '%s\n' DISPATCH_RESULT
EOF
chmod 755 "$CUSTOM_HOME/adapters/jamsession_echo"
LOG="$TEMP_ROOT/dispatch-args"
run_command env FAKE_LOG="$LOG" JAMSESSION_HOME="$CUSTOM_HOME" \
  "$ROOT/jamsession" run echo new model high read prompt
check "core dispatches without the provider argument" equals "$LOG" "run new model high read prompt"
check "core preserves adapter stdout" equals "$stdout_file" DISPATCH_RESULT

FAKE_BIN="$TEMP_ROOT/bin"
mkdir -p "$FAKE_BIN"

cat >"$FAKE_BIN/codex" <<'EOF'
#!/bin/sh
if [ "${1:-}" = --version ]; then printf '%s\n' CODEX_VERSION; exit 0; fi
if [ "${1:-}" = login ]; then printf '%s\n' CODEX_AUTH_OK; exit 0; fi
if [ "${1:-}" = debug ] && [ "${2:-}" = models ]; then
  printf '%s\n' '{"models":[{"slug":"codex-current","display_name":"Codex Current","description":"Workhorse.","default_reasoning_level":"low","supported_reasoning_levels":[{"effort":"low"},{"effort":"high"}],"visibility":"list"},{"slug":"codex-hidden","visibility":"hide","supported_reasoning_levels":[]}]}'
  exit 0
fi
if [ "${1:-}" = queue ]; then
  printf '%s\n' queue >>"$FAKE_LOG.calls"
  printf '%s\n' "$@" >"$FAKE_LOG"
  printf '%s\n' CODEX_QUEUED
  exit "${FAKE_EXIT:-0}"
fi
last=
printf '%s\n' run >>"$FAKE_LOG.calls"
take_last=0
for argument in "$@"; do
  if [ "$take_last" -eq 1 ]; then last=$argument; take_last=0; fi
  [ "$argument" = -o ] && take_last=1
done
printf '%s\n' "$*" >"$FAKE_LOG"
printf '%s' CODEX_RESULT >"$last"
printf '%s\n' '{"type":"thread.started","thread_id":"codex-session"}'
exit "${FAKE_EXIT:-0}"
EOF

cat >"$FAKE_BIN/claude" <<'EOF'
#!/bin/sh
if [ "${1:-}" = --version ]; then printf '%s\n' CLAUDE_VERSION; exit 0; fi
if [ "${1:-}" = auth ]; then printf '%s\n' CLAUDE_AUTH_OK; exit 0; fi
if [ "${1:-}" = agents ]; then
  printf '%s\n' "${FAKE_ACTIVE_CLAUDE:-[]}"
  exit "${FAKE_AGENTS_EXIT:-0}"
fi
printf '%s\n' "$*" >"$FAKE_LOG"
printf '%s\n' "${CLAUDE_ENV_FILE:-unset}" >"$FAKE_LOG.envfile"
for last_argument do :; done
printf '%s' "$last_argument" >"$FAKE_LOG.last"
case " $* " in
  *" --model invalid-model "*)
    printf '%s\n' 'There is an issue with the selected model. It may not exist.'
    printf '%s\n' '[claude-code:unrecognized_model]' >&2
    exit 1
    ;;
  *" --model synthetic-error "*)
    printf '%s\n' "There's an issue with the selected model (synthetic-error). It may not exist."
    exit 0
    ;;
  *" --model logged-out "*)
    printf '%s\n' 'Not logged in · Please run /login'
    exit 0
    ;;
esac
printf '%s\n' CLAUDE_RESULT
exit "${FAKE_EXIT:-0}"
EOF

cat >"$FAKE_BIN/claude-slow-usage" <<'EOF'
#!/usr/bin/env bash
[ "${1:-}" = -p ] && exit 1  # the screen version only: print mode fails, so usage falls back to the screen
printf 'Claude Code v9\n'
IFS= read -r command || exit 1
[ "$command" = /usage ] || exit 1
for _ in {1..7}; do
  if IFS= read -rsn1 -t 1 key && [ "$key" = $'\033' ]; then exit 0; fi
done
printf '%s\n' \
  'Current session' '6% used' 'Resets 4:30pm' \
  'Current week (all models)' '15% used' 'Resets Sep 7 at 7am' \
  'Current week (Fable)' '24% used' 'Resets Sep 7 at 7am'
EOF

cat >"$FAKE_BIN/claude-model-reader" <<'EOF'
#!/bin/sh
printf '%s\n' 'default - Opus 5' 'opus 5 - Best for everyday tasks' 'fable 5.1 - Fable 5.1 for the hardest tasks' 'haiku 4.5 - Fastest'
EOF

cat >"$FAKE_BIN/cursor-agent" <<'EOF'
#!/bin/sh
if [ "${1:-}" = create-chat ]; then printf '%s\n' cursor-session; exit 0; fi
if [ "${1:-}" = --list-models ]; then
  printf '%s\n' 'Available models' \
    'cursor-model - Cursor Model' \
    'cursor-grok-4.6-low - Cursor Grok 4.6 Low' \
    'cursor-grok-4.6-high - Cursor Grok 4.6' \
    'cursor-grok-4.6-high-fast - Cursor Grok 4.6 Fast' \
    'gpt-5.5-extra-high - GPT-5.5 Extra High'
  exit 0
fi
if [ "${1:-}" = status ]; then printf '%s\n' CURSOR_AUTH_OK; exit 0; fi
printf '%s\n' "$*" >"$FAKE_LOG"
printf '%s\n' "$#" >"$FAKE_LOG.count"
shift $(($# - 1))
printf '%s' "$1" >"$FAKE_LOG.last"
printf '%s\n' '{"type":"result","result":"CURSOR_RESULT\n\"quoted\" \\ path"}'
exit "${FAKE_EXIT:-0}"
EOF

cat >"$FAKE_BIN/grok" <<'EOF'
#!/bin/sh
case "${1:-}" in
  --version) printf '%s\n' GROK_VERSION; exit 0 ;;
  sessions) printf '%s\n' GROK_SESSIONS; exit 0 ;;
  models)
    if [ -n "${FAKE_GROK_REFRESH_MARK:-}" ] && [ ! -e "$FAKE_GROK_REFRESH_MARK" ]; then
      : >"$FAKE_GROK_REFRESH_MARK"
      printf '%s\n' 'You are not authenticated.' 'Default model: grok-4.6'
      exit 0
    fi
    printf '%s\n' "${FAKE_GROK_MODELS:-You are logged in with grok.com.}"
    exit "${FAKE_GROK_MODELS_EXIT:-0}" ;;
  doctor) printf '%s\n' GROK_DOCTOR_OK; exit 0 ;;
esac
printf '%s\n' "$*" >"$FAKE_LOG"
if [ -n "${FAKE_GROK_402:-}" ]; then
  printf '%s\n' 'Error: Internal error: {' '  "message": "API error (status 402 Payment Required): Grok Build usage balance exhausted",' '  "http_status": 402' '}' >&2
  exit 1
fi
if [ -n "${FAKE_GROK_STREAM:-}" ]; then
  printf '%s\n' '{"type":"text","data":"Checking the "}' '{"type":"text","data":"claim."}' \
    '{"type":"tool_call","toolName":"run_terminal_command"}' '{"type":"text","data":"FINAL "}' \
    '{"type":"text","data":"ANSWER"}' '{"type":"tool_call","toolName":"todo_write"}' '{"type":"end","stopReason":"end_turn"}'
  exit 0
fi
printf '%s\n' GROK_RESULT
exit "${FAKE_EXIT:-0}"
EOF

cat >"$FAKE_BIN/copilot" <<'EOF'
#!/bin/sh
case "${1:-}" in --version) printf '%s\n' COPILOT_VERSION; exit 0 ;; esac
printf '%s\n' "$*" >"$FAKE_LOG"
printf '%s\n' COPILOT_RESULT
exit "${FAKE_EXIT:-0}"
EOF

cat >"$FAKE_BIN/devin" <<'EOF'
#!/bin/sh
case "${1:-}" in
  --version) printf '%s\n' DEVIN_VERSION; exit 0 ;;
  auth)
    [ "${2:-}" = status ] || exit 2
    case "${FAKE_DEVIN_AUTH_STATE:-logged-in}" in
      logged-in) printf '%s\n' 'Logged in (via Devin).' 'Email: example@example.invalid' 'Team: Example' ;;
      logged-out) printf '%s\n' 'Not logged in.' ;;
      malformed) printf '%s\n' 'Failed to load credentials: TOML parse error' >&2 ;;
      network-error)
        printf '%s\n' 'Logged in (via Devin).' 'Email: example@example.invalid' 'Team: Example'
        printf '%s\n' 'Network error: connection timed out' >&2
        exit 1 ;;
      unexpected) printf '%s\n' 'Logged inside the wrong status output.' ;;
      *) exit 2 ;;
    esac
    exit 0 ;;
  doctor) printf '%s\n' DEVIN_DOCTOR_OK; exit 0 ;;
  acp)
    [ -z "${FAKE_ACP_FAIL:-}" ] || exit 1
    exec python3 "$FAKE_DEVIN_ACP" ;;
  models)
    printf '%s\n' 'Available models' 'Grok 4.6 (grok-4.6)' \
      '  grok-4-6-medium  Grok Medium' '  grok-4-6-high  Grok High'
    exit 0 ;;
  list)
    printf '%s\n' 'id,short_id,working_directory,last_activity_at,last_activity_ago,title'
    [ -f "$FAKE_DEVIN_STATE" ] && printf '%s\n' 'new-devin-session,new-devin-session,./,1,now,Prompt'
    exit 0 ;;
esac
printf '%s\n' "$*" >"$FAKE_LOG"
case " $* " in
  *' --resume '*) ;;
  *) : >"$FAKE_DEVIN_STATE" ;;
esac
printf '%s\n' DEVIN_RESULT
[ -z "${FAKE_DEVIN_ERR:-}" ] || printf '%s\n' "$FAKE_DEVIN_ERR" >&2
exit "${FAKE_EXIT:-0}"
EOF

cat >"$FAKE_BIN/muse" <<'EOF'
#!/bin/sh
if [ "${1:-}" = --version ]; then printf '%s\n' MUSE_VERSION; exit 0; fi
if [ "${1:-}" = session-message ]; then
  printf '%s\n' "$@" >"$FAKE_LOG"
  cat >"$FAKE_LOG.body"
  printf '%s\n' MUSE_SENT
  exit "${FAKE_EXIT:-0}"
fi
printf '%s\n' "$*" >"$FAKE_LOG"
printf '%s\n' '{"stream":{"kind":"session","id":"muse-session"},"payload_type":"runtime.command.accepted"}'
printf '%s\n' '{"payload_type":"run.terminal.completed","payload":{"text":"MUSE_RESULT"}}'
exit "${FAKE_EXIT:-0}"
EOF
chmod 755 "$FAKE_BIN"/*

LOG="$TEMP_ROOT/args"

JAMSESSION_CODEX_CONTROL_SOCKET="$TEMP_ROOT/control.sock"
export JAMSESSION_CODEX_CONTROL_SOCKET
python3 "$ROOT/tests/test_codex_control.py" --serve "$JAMSESSION_CODEX_CONTROL_SOCKET" >"$TEMP_ROOT/control-ready" &
control_fixture_pid=$!
for _ in {1..100}; do
  [ ! -S "$JAMSESSION_CODEX_CONTROL_SOCKET" ] || break
  sleep 0.02
done
check "native Codex ownership fixture is ready" test -S "$JAMSESSION_CODEX_CONTROL_SOCKET"
run_command env FAKE_LOG="$LOG" JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" \
  "$ROOT/jamsession" message codex target-session 'Question with "quotes" and $literal'
check "Codex messages use native queue" contains "$LOG" queue
check "Codex messages target the exact session" contains "$LOG" target-session
check "Codex messages preserve literal text" contains "$LOG" 'Question with "quotes" and $literal'
check "Codex message acknowledgement passes through" equals "$stdout_file" CODEX_QUEUED
run_command env FAKE_LOG="$LOG" JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" \
  "$ROOT/jamsession" codex target-session message 'alias question'
check "provider-first messaging alias works" equals "$stdout_file" CODEX_QUEUED
run_command env FAKE_LOG="$LOG" FAKE_EXIT=7 JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" \
  "$ROOT/jamsession" message codex target-session question
check "message preserves provider failure" test "$status" -eq 7
run_command env FAKE_LOG="$LOG" JAMSESSION_MUSE_BIN="$FAKE_BIN/muse" \
  "$ROOT/jamsession" message muse target-session 'Muse question'
check "Muse messages use native send" contains "$LOG" session-message
check "Muse messages target the exact session" contains "$LOG" target-session
check "Muse message text goes through stdin" equals "$LOG.body" 'Muse question'
run_command sh -c 'printf "%s\n%s" "line one" "line two" | env FAKE_LOG="$1" JAMSESSION_MUSE_BIN="$2" "$3" message muse target-session -' \
  sh "$LOG" "$FAKE_BIN/muse" "$ROOT/jamsession"
check "message accepts multiline stdin" contains "$LOG.body" 'line two'
run_command "$ROOT/jamsession" message claude target-session question
check "unsupported messaging reports unavailable" test "$status" -eq 3
run_command "$ROOT/jamsession" message codex target-session ''
check "message rejects empty text" test "$status" -eq 2
run_command "$ROOT/jamsession" message codex -x question
check "message rejects option-like session" test "$status" -eq 2

run_command env FAKE_LOG="$LOG" JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" \
  "$ROOT/jamsession" message codex new question --resume-with default default read
check "messaging cannot create a new session" test "$status" -eq 2
run_command env FAKE_LOG="$LOG" JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" \
  "$ROOT/jamsession" message codex target question --resume-with model high maybe
check "messaging rejects invalid fallback access before sending" test "$status" -eq 2
rm -f "$LOG.calls"
run_command env FAKE_LOG="$LOG" FAKE_EXIT=3 JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" \
  "$ROOT/jamsession" message codex target question --resume-with model high read
check "native exit 3 remains a delivery error" test "$status" -eq 3
check "native failure never launches a resume" equals "$LOG.calls" queue
check "native delivery explains unused fallback settings" contains "$stderr_file" "--resume-with ignored"
check "native queue receives no model override" sh -c "! grep -Fxq -- '-m' '$LOG'"
run_command env FAKE_LOG="$LOG" JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
  "$ROOT/jamsession" message claude target question --resume-with model high read
check "explicit Claude fallback succeeds" test "$status" -eq 0
check "fallback resumes the exact session" contains "$LOG" "--resume target"
check "fallback enforces the requested read access" contains "$LOG" "--permission-mode plan"
check "fallback passes chosen model" contains "$LOG" "--model model"
check "fallback is visibly synchronous" contains "$stderr_file" "resume (not queued)"
run_command env FAKE_LOG="$LOG" JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
  "$ROOT/jamsession" claude target message 'alias reply' --resume-with model high read
check "provider-first alias supports explicit fallback" equals "$LOG.last" 'alias reply'
run_command sh -c 'printf "%s\n%s" "line one" "line two" | env FAKE_LOG="$1" JAMSESSION_CLAUDE_BIN="$2" "$3" message claude target - --resume-with default default read' \
  sh "$LOG" "$FAKE_BIN/claude" "$ROOT/jamsession"
check "resume fallback reads caller stdin once" equals "$LOG.last" $'line one\nline two'
run_command sh -c 'printf "%s" "-" | env FAKE_LOG="$1" JAMSESSION_CLAUDE_BIN="$2" "$3" message claude target - --resume-with default default read' \
  sh "$LOG" "$FAKE_BIN/claude" "$ROOT/jamsession"
check "fallback preserves a literal dash reply" equals "$LOG.last" '-'
run_command env FAKE_LOG="$LOG" JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
  "$ROOT/jamsession" message claude target $'reply\n\n' --resume-with default default read
printf 'reply\n\n' >"$TEMP_ROOT/literal-message"
check "fallback preserves literal trailing newlines" cmp -s "$LOG.last" "$TEMP_ROOT/literal-message"
run_command sh -c 'printf "%s" "stdin body" | env JAMSESSION_PROMPT_LITERAL=1 FAKE_LOG="$1" JAMSESSION_CLAUDE_BIN="$2" "$3" message claude target - --resume-with default default read' \
  sh "$LOG" "$FAKE_BIN/claude" "$ROOT/jamsession"
check "private literal flag cannot disable caller stdin" equals "$LOG.last" 'stdin body'
rm -f "$LOG"
run_command env FAKE_LOG="$LOG" FAKE_ACTIVE_CLAUDE='[{"sessionId":"target","status":"idle"}]' \
  JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" "$ROOT/jamsession" message claude target question --resume-with model high read
check "an idle but open Claude session is refused" test "$status" -eq 2
check "busy Claude fallback launches no provider turn" test ! -e "$LOG"
run_command env FAKE_LOG="$LOG" FAKE_AGENTS_EXIT=1 JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
  "$ROOT/jamsession" message claude target question --resume-with model high read
check "Claude ownership discovery failure refuses fallback" test "$status" -eq 2
run_command env FAKE_LOG="$LOG" GROK_SESSION_ID=target JAMSESSION_GROK_BIN="$FAKE_BIN/grok" \
  "$ROOT/jamsession" message grok target question --resume-with default high edit
check "known own Grok session cannot be resumed for messaging" test "$status" -eq 2
run_command env FAKE_LOG="$LOG" JAMSESSION_GROK_BIN="$FAKE_BIN/grok" \
  "$ROOT/jamsession" message grok another-session question --resume-with default high read
check "Grok read fallback carries the no-edits instruction" contains "$LOG" "Do not modify, create, delete"
run_command env FAKE_LOG="$LOG" JAMSESSION_CURSOR_BIN="$FAKE_BIN/cursor-agent" \
  "$ROOT/jamsession" message cursor target question --resume-with default default read
check "Cursor fallback retains its existing read adapter" test "$status" -eq 0
check "Cursor fallback targets an existing chat" contains "$LOG" "--resume target"
run_command env FAKE_LOG="$LOG" JAMSESSION_COPILOT_BIN="$FAKE_BIN/copilot" \
  "$ROOT/jamsession" message copilot target question --resume-with auto default edit
check "Copilot fallback targets the existing session" contains "$LOG" "--session-id target"
run_command env FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$TEMP_ROOT/message-devin-state" \
  JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" "$ROOT/jamsession" message devin target question --resume-with default default edit
check "Devin fallback targets the existing session" contains "$LOG" "--resume target"

SIZE_HOME="$TEMP_ROOT/size-home"
mkdir -p "$SIZE_HOME/.claude/projects/workspace" "$SIZE_HOME/.codex/sessions/2026" \
  "$SIZE_HOME/.copilot/session-state/copilot-size" "$SIZE_HOME/.grok/sessions/workspace/grok-size" \
  "$SIZE_HOME/.local/share/muse/sessions/2026/muse-session"
cat >"$SIZE_HOME/.claude/projects/workspace/claude-size.jsonl" <<'JSONL'
{"type":"assistant","message":{"content":[{"type":"text","text":"\"usage\":{\"input_tokens\":9}"}],"usage":{"input_tokens":2,"cache_creation_input_tokens":20000,"cache_read_input_tokens":240000,"output_tokens":800,"iterations":[{"input_tokens":1}]}}}
{"type":"user","toolUseResult":{"usage":{"input_tokens":5,"output_tokens":5}}}
{"type":"assistant","isSidechain":true,"message":{"usage":{"input_tokens":7,"output_tokens":7}}}
JSONL
cat >"$SIZE_HOME/.codex/sessions/2026/rollout-codex-session.jsonl" <<'JSONL'
{"type":"event_msg","payload":{"type":"token_count","info":{"total_token_usage":{"total_tokens":999999},"last_token_usage":{"input_tokens":1200,"output_tokens":34,"total_tokens":1234}}}}
JSONL
printf '%s\n' '{"data":{"currentTokens":100}}' '{"data":{"currentTokens":200}}' \
  >"$SIZE_HOME/.copilot/session-state/copilot-size/events.jsonl"
printf '%s\n' '{"turnCount":1,"contextTokensUsed":300,"contextWindowTokens":256000}' \
  >"$SIZE_HOME/.grok/sessions/workspace/grok-size/signals.json"
printf '%s\n' '{"payload":{"event":{"kind":"model_completed","usage":{"input_tokens":400,"output_tokens":5,"cached_tokens":390}}}}' \
  >"$SIZE_HOME/.local/share/muse/sessions/2026/muse-session/session.jsonl"

run_command env HOME="$SIZE_HOME" FAKE_LOG="$LOG" JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
  "$ROOT/jamsession" run claude claude-size default default read prompt
check "Claude resume reports the latest main-thread context size" contains "$stderr_file" "session-size: 260802 tokens"
check "a session past 250K tokens suggests a worksheet hand-off" contains "$stderr_file" "consider a fresh session"
check "the size report stays off stdout" equals "$stdout_file" CLAUDE_RESULT
run_command env HOME="$SIZE_HOME" FAKE_LOG="$LOG" JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
  "$ROOT/jamsession" run claude new default default read prompt
check "a session without token data says so plainly" contains "$stderr_file" "session-size: unavailable"
CLAUDE_SHELL="$ROOT/adapters/_jamsession_claude_shell.sh"
check "a Claude run names the shell guard" equals "$LOG.envfile" "$CLAUDE_SHELL"
run_command env HOME="$SIZE_HOME" FAKE_LOG="$LOG" JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" CLAUDE_ENV_FILE=/mine.sh \
  "$ROOT/jamsession" run claude new default default read prompt
check "a person's own Claude env file wins" equals "$LOG.envfile" /mine.sh
# Claude Code leaves an open, silent socket as the input of a command that redirects input anywhere.
run_command python3 - "$CLAUDE_SHELL" <<'PY'
import socket, subprocess, sys
quiet, _writer = socket.socketpair()
for shell in ("bash", "sh", "zsh"):
    try:
        ran = subprocess.run([shell, "-c", '. "$1"; cat; cat <<E\nkept\nE\necho piped | cat', shell, sys.argv[1]],
                             stdin=quiet, capture_output=True, text=True, timeout=5)
    except FileNotFoundError:
        continue  # zsh is optional on Linux
    assert ran.stdout == "kept\npiped\n", (shell, ran)
ran = subprocess.run(["sh", "-c", '. "$1"; cat', "sh", sys.argv[1]], input="real pipe", capture_output=True, text=True, timeout=5)
assert ran.stdout == "real pipe", ran
PY
check "the shell guard ends a read of a silent socket and keeps heredocs and pipes" test "$status" -eq 0
run_command env HOME="$SIZE_HOME" FAKE_LOG="$LOG" JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" \
  "$ROOT/jamsession" run codex new default default read prompt
check "Codex reports the latest call, not cumulative usage" contains "$stderr_file" "session-size: 1234 tokens"
check "a small session gets no hand-off advice" sh -c "! grep -Fq 'fresh session' '$stderr_file'"
run_command env HOME="$SIZE_HOME" FAKE_LOG="$LOG" JAMSESSION_COPILOT_BIN="$FAKE_BIN/copilot" \
  "$ROOT/jamsession" run copilot copilot-size default default edit prompt
check "Copilot reports its latest context count" contains "$stderr_file" "session-size: 200 tokens"
run_command env HOME="$SIZE_HOME" FAKE_LOG="$LOG" JAMSESSION_GROK_BIN="$FAKE_BIN/grok" \
  "$ROOT/jamsession" run grok grok-size default default edit prompt
check "Grok reports its context count" contains "$stderr_file" "session-size: 300 tokens"
GROK_MARK="$TEMP_ROOT/grok-out-of-credit"
run_command env HOME="$SIZE_HOME" FAKE_LOG="$LOG" FAKE_GROK_402=1 JAMSESSION_GROK_NO_CREDIT_MARK="$GROK_MARK" \
  JAMSESSION_GROK_BIN="$FAKE_BIN/grok" "$ROOT/jamsession" run grok new default default edit prompt
check "a spent Grok balance is a usage refusal" test "$status" -eq 75
check "a spent Grok balance is remembered" test -s "$GROK_MARK"
rm -f "$LOG"
run_command env HOME="$SIZE_HOME" FAKE_LOG="$LOG" JAMSESSION_GROK_NO_CREDIT_MARK="$GROK_MARK" \
  JAMSESSION_GROK_BIN="$FAKE_BIN/grok" "$ROOT/jamsession" run grok new default default edit prompt
check "a remembered spent balance refuses without launching Grok" sh -c "[ $status -eq 75 ] && [ ! -e '$LOG' ]"
printf '%s\n' 0 >"$GROK_MARK"
run_command env HOME="$SIZE_HOME" FAKE_LOG="$LOG" JAMSESSION_GROK_NO_CREDIT_MARK="$GROK_MARK" \
  JAMSESSION_GROK_BIN="$FAKE_BIN/grok" "$ROOT/jamsession" run grok new default default edit prompt
check "after an hour Grok is tried again and success clears the memory" sh -c "[ $status -eq 0 ] && [ ! -e '$GROK_MARK' ]"
run_command env HOME="$SIZE_HOME" FAKE_LOG="$LOG" JAMSESSION_MUSE_BIN="$FAKE_BIN/muse" \
  "$ROOT/jamsession" run muse new default default read prompt
check "Muse reports its latest model call" contains "$stderr_file" "session-size: 405 tokens"
run_command env HOME="$SIZE_HOME" FAKE_LOG="$LOG" JAMSESSION_CURSOR_BIN="$FAKE_BIN/cursor-agent" \
  "$ROOT/jamsession" run cursor new default default read prompt
check "Cursor explains why its size is unavailable" contains "$stderr_file" "session-size: unavailable (Cursor"
if command -v sqlite3 >/dev/null 2>&1; then
  mkdir -p "$SIZE_HOME/.local/share/devin/cli"
  sqlite3 "$SIZE_HOME/.local/share/devin/cli/sessions.db" \
    "CREATE TABLE message_nodes (session_id TEXT, node_id INTEGER, metadata TEXT);
     INSERT INTO message_nodes VALUES ('devin-size', 1, '{\"num_tokens_preceding\":100}'),
       ('devin-size', 2, NULL), ('devin-size', 3, '{\"num_tokens_preceding\":600}');"
  run_command env HOME="$SIZE_HOME" FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$TEMP_ROOT/size-devin-state" \
    JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" "$ROOT/jamsession" run devin devin-size default default edit prompt
  check "Devin resume reports its latest recorded context" contains "$stderr_file" "session-size: 600 tokens"
fi

WATCH_REPLY="$TEMP_ROOT/watch reply.txt"
printf 'literal [ready].\n\n' >"$WATCH_REPLY"
run_command "$ROOT/jamsession" watch "$WATCH_REPLY" '[ready].' --timeout 0
check "watch accepts a reply that arrived before it started" test "$status" -eq 0
check "watch returns the exact matched snapshot including trailing newlines" cmp -s "$WATCH_REPLY" "$stdout_file"
run_command "$ROOT/jamsession" watch "$WATCH_REPLY" '[missing].' --timeout 0
check "watch matches literal text rather than regex syntax" test "$status" -eq 124
check "timeout never prints unmatched file contents" test ! -s "$stdout_file"
check "watch timeout explains the watched file" contains "$stderr_file" 'Timeout after 0 seconds'
for bad_timeout in -1 NaN 86401 999999999999999999999; do
  run_command "$ROOT/jamsession" watch "$WATCH_REPLY" ready --timeout "$bad_timeout"
  check "watch rejects timeout $bad_timeout" test "$status" -eq 2
done
run_command "$ROOT/jamsession" watch "$WATCH_REPLY" $'line one\nline two' --timeout 0
check "watch rejects multiline grep patterns" test "$status" -eq 2
run_command "$ROOT/jamsession" watch "$TEMP_ROOT" ready --timeout 0
check "watch refuses a directory" test "$status" -eq 2
mkfifo "$TEMP_ROOT/watch-fifo"
run_command "$ROOT/jamsession" watch "$TEMP_ROOT/watch-fifo" ready --timeout 0
check "watch refuses streams without blocking" test "$status" -eq 2
run_command "$ROOT/jamsession" watch "$WATCH_REPLY" ready --resume-with default default read
check "watch requires a target for fallback settings" test "$status" -eq 2
run_command "$ROOT/jamsession" watch "$WATCH_REPLY" ready codex
check "watch rejects a partial target" test "$status" -eq 2
run_command "$ROOT/jamsession" watch "$WATCH_REPLY" ready --timeout 0 --timeout 0
check "watch rejects duplicate timeout decisions" test "$status" -eq 2
rm -f "$WATCH_REPLY"
(sleep 0.2; printf 'request-42-DONE\nfull reply\n' >"$WATCH_REPLY.new"; mv "$WATCH_REPLY.new" "$WATCH_REPLY") &
writer_pid=$!
run_command "$ROOT/jamsession" watch "$WATCH_REPLY" request-42-DONE --timeout 3
wait "$writer_pid"
check "watch sees a file published later by another process" test "$status" -eq 0
check "delayed reply is printed whole" cmp -s "$WATCH_REPLY" "$stdout_file"
FAULT_BIN="$TEMP_ROOT/watch-fault-tools"
mkdir -p "$FAULT_BIN"
cat >"$FAULT_BIN/cp" <<'EOF'
#!/bin/sh
if [ "${WATCH_COPY_ERROR:-0}" = 1 ]; then
  printf 'cp: snapshot: No space left on device\n' >&2
  exit 1
fi
if [ -n "${WATCH_COPY_ONCE:-}" ] && [ ! -f "$WATCH_COPY_ONCE" ]; then
  : >"$WATCH_COPY_ONCE"
  printf 'cp: reply: No such file or directory\n' >&2
  exit 1
fi
exec "$REAL_CP" "$@"
EOF
cat >"$FAULT_BIN/grep" <<'EOF'
#!/bin/sh
if [ "${WATCH_SEARCH_ERROR:-0}" = 1 ]; then exit 2; fi
exec "$REAL_GREP" "$@"
EOF
chmod 755 "$FAULT_BIN/cp" "$FAULT_BIN/grep"
REAL_CP="$(command -v cp)"; REAL_GREP="$(command -v grep)"
rm -f "$LOG.calls"
run_command env PATH="$FAULT_BIN:$PATH" REAL_CP="$REAL_CP" REAL_GREP="$REAL_GREP" WATCH_COPY_ERROR=1 \
  FAKE_LOG="$LOG" JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" \
  "$ROOT/jamsession" watch "$WATCH_REPLY" request-42-DONE codex target --timeout 0
check "snapshot I/O failure is not a timeout" test "$status" -eq 2
check "snapshot failure sends no misleading timeout notification" test ! -e "$LOG.calls"
run_command env PATH="$FAULT_BIN:$PATH" REAL_CP="$REAL_CP" REAL_GREP="$REAL_GREP" WATCH_SEARCH_ERROR=1 \
  "$ROOT/jamsession" watch "$WATCH_REPLY" request-42-DONE --timeout 0
check "search I/O failure is not a timeout" test "$status" -eq 2
run_command env PATH="$FAULT_BIN:$PATH" REAL_CP="$REAL_CP" REAL_GREP="$REAL_GREP" WATCH_COPY_ONCE="$TEMP_ROOT/disappeared-once" \
  "$ROOT/jamsession" watch "$WATCH_REPLY" request-42-DONE --timeout 2
check "disappearance during snapshot retries a recreated readable file" test "$status" -eq 0
run_command env FAKE_LOG="$LOG" JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" \
  "$ROOT/jamsession" watch "$WATCH_REPLY" request-42-DONE codex target --timeout 0
check "notifying watch keeps stdout as the reply" cmp -s "$WATCH_REPLY" "$stdout_file"
check "watch routes acknowledgement separately" contains "$stderr_file" CODEX_QUEUED
check "watch notifies the exact target" contains "$LOG" target
check "watch notification does not copy the reply body" sh -c "! grep -Fq 'full reply' '$LOG'"
rm -f "$LOG.calls"
run_command env FAKE_LOG="$LOG" FAKE_EXIT=7 JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" \
  "$ROOT/jamsession" watch "$WATCH_REPLY" request-42-DONE codex target --timeout 0 --resume-with model high read
check "watch propagates notification failure" test "$status" -eq 7
check "watch does not retry failed notification" equals "$LOG.calls" queue
check "delivery outcome is reported separately" contains "$stderr_file" 'delivery-result: 7'
run_command env FAKE_LOG="$LOG" JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" \
  "$ROOT/jamsession" watch "$WATCH_REPLY" missing codex target --timeout 0
check "delivered timeout retains watch timeout status" test "$status" -eq 124
check "timeout sends an explicit notification" contains "$LOG" 'Timeout after 0 seconds'
run_command env FAKE_LOG="$LOG" JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
  "$ROOT/jamsession" watch "$WATCH_REPLY" request-42-DONE claude target --timeout 0 --resume-with model high read
check "watch uses explicit resume fallback" test "$status" -eq 0
check "watch fallback message locates the reply" contains "$LOG.last" 'has contents containing'
run_command "$ROOT/jamsession" watch "$TEMP_ROOT/never-created" missing --timeout 1
check "watch deadline expires when a file never arrives" test "$status" -eq 124
"$ROOT/jamsession" watch "$TEMP_ROOT/never-created" missing --timeout 30 >"$TEMP_ROOT/cancel.out" 2>"$TEMP_ROOT/cancel.err" &
watch_pid=$!
cancel_started=$SECONDS
while ! grep -Fq 'watching:' "$TEMP_ROOT/cancel.err" && [ $((SECONDS - cancel_started)) -lt 10 ]; do
  kill -0 "$watch_pid" 2>/dev/null || break
  sleep 0.05
done
kill -TERM "$watch_pid"
cancel_status=0; wait "$watch_pid" || cancel_status=$?
check "polling watch is cancellable" test "$cancel_status" -eq 130
check "cancelling is not reported as a timeout" sh -c "! grep -Fq 'watch-result: timeout' '$TEMP_ROOT/cancel.err'"

USAGE_FIXTURES="$TEMP_ROOT/usage-fixtures"
mkdir -p "$USAGE_FIXTURES"
cat >"$USAGE_FIXTURES/codex.json" <<'EOF'
{"id":2,"result":{"rateLimitsByLimitId":{"codex":{"limitId":"codex","limitName":"Codex","primary":{"usedPercent":25,"windowDurationMins":10080,"resetsAt":1788973081},"secondary":null},"spark":{"limitId":"spark","limitName":"Spark","primary":{"usedPercent":10,"windowDurationMins":300,"resetsAt":1788654830},"secondary":{"usedPercent":20,"windowDurationMins":10080,"resetsAt":1788919635}}}}}
EOF
cat >"$USAGE_FIXTURES/claude.txt" <<'EOF'
Current session
6% used
Resets 4:30pm
Current week (all models)
15% used
Resets Sep 7 at 7am
Current week (Fable)
24% used
Resets Sep 7 at 7am
EOF
printf '%s\n' 'plan 68% left' >"$USAGE_FIXTURES/cursor.txt"
printf '%s\n' 'Weekly limit (Pro) 35% used Resets: Sep 8, 09:00' >"$USAGE_FIXTURES/grok.txt"
printf '%s\n' 'Monthly AI credits 40% used' >"$USAGE_FIXTURES/copilot.txt"
printf '%s\n' 'Quota: devin_daily|Daily' '0% used' 'Resets: in 2h' 'Quota: devin_weekly|Weekly' '4% used' 'Resets: in 5d 8h' \
  'Extra usage balance: $10407.22' >"$USAGE_FIXTURES/devin.txt"
printf '%s\n' 'Observed at: 2026-10-05T12:00:00+00:00' 'Subscription window' '12% used' 'Resets: 2100-01-01T00:00:00+00:00' \
  'Subscription weekly' '25% used' 'Resets: 2100-01-02T00:00:00+00:00' >"$USAGE_FIXTURES/muse.txt"
printf '%s\n' 'Quota: gemini_models_weekly|Gemini Models (weekly)' '12% used' 'Resets: 2026-10-20T06:59:20Z' \
  'Quota: claude_and_gpt_models_weekly|Claude and GPT models (weekly)' '0% used' 'Resets: not exposed' >"$USAGE_FIXTURES/antigravity.txt"

run_command env JAMSESSION_USAGE_FIXTURE_DIR="$USAGE_FIXTURES" "$ROOT/jamsession" usage --json
check "aggregate usage stays complete for providers with readable quota" contains "$stdout_file" '"status":"complete"'
check "Codex usage includes multiple rate-limit buckets" contains "$stdout_file" '"bucket_id":"spark:secondary"'
check "Cursor usage reports remaining plan percentage" contains "$stdout_file" '"remaining_percent":68'
check "aggregate usage succeeds when every fixture parses" test "$status" -eq 0
check "aggregate usage includes Muse subscription windows" contains "$stdout_file" '"bucket_id":"subscription_weekly"'
check "aggregate usage includes Antigravity" contains "$stdout_file" '"agent":"antigravity","status":"ok"'
run_command env JAMSESSION_USAGE_FIXTURE_DIR="$USAGE_FIXTURES" "$ROOT/jamsession" usage gemini --json
check "Gemini usage alias resolves to Antigravity" contains "$stdout_file" '"agent":"antigravity","status":"ok"'
check "Antigravity reports separate model group quota" contains "$stdout_file" '"label":"Claude and GPT models (weekly)","used_percent":0,"remaining_percent":100'
check "Antigravity weekly windows carry their length" contains "$stdout_file" '"remaining_percent":88,"reset_display":"2026-10-20T06:59:20Z","window_minutes":10080'
run_command env JAMSESSION_USAGE_FIXTURE_DIR="$USAGE_FIXTURES" "$ROOT/jamsession" usage devin --json
check "Devin reports its weekly window with its length" contains "$stdout_file" '"bucket_id":"devin_weekly","label":"Weekly","used_percent":4,"remaining_percent":96,"reset_display":"in 5d 8h","window_minutes":10080'
check "Devin reports its extra usage balance" contains "$stdout_file" '"extra_usage_balance_usd":10407.22'

# A fake Claude usage TUI: an optional trust prompt, then one input line for /usage.
cat >"$FAKE_BIN/claude-usage-tui" <<'EOF'
#!/usr/bin/env bash
[ "${1:-}" = -p ] && exit 1  # the screen version only: print mode fails, so usage falls back to the screen
pwd -P >"$FAKE_LOG.cwd"
if [ -n "${FAKE_TRUST:-}" ]; then
  printf 'Yes, I trust this folder\nEnter y/n: '
  IFS= read -r -n1 answer; printf '%s' "$answer" >>"$FAKE_LOG"
fi
printf 'Claude Code v9\n'
IFS= read -r line; printf '[%s]' "$line" >>"$FAKE_LOG"
printf '%s\n' 'Current week (all models)' '35% used' 'Resets Nov 30' 'Current week (Fable)' '0% used' 'Resets Nov 30'
sleep 30
EOF
chmod +x "$FAKE_BIN/claude-usage-tui"
USAGE_HOME="$TEMP_ROOT/usage-home"; mkdir -p "$USAGE_HOME"
for trust in 1 ""; do
  : >"$LOG"
  run_command env HOME="$USAGE_HOME" FAKE_LOG="$LOG" FAKE_TRUST="$trust" JAMSESSION_USAGE_TIMEOUT=15 \
    JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude-usage-tui" "$ROOT/jamsession" usage claude --json
  check "Claude usage reads after trust prompt '${trust:-none}'" contains "$stdout_file" '"bucket_id":"weekly_fable"'
  check "Claude usage reads from its own folder" equals "$LOG.cwd" "$(cd "$USAGE_HOME" && pwd -P)/.cache/jamsession/claude-usage"
  check "Claude usage answers trust only when asked, never at the main prompt" equals "$LOG" "${trust:+y}[/usage]"
done
# Accounts read one after another must not see the previous account's screen.
printf '%s\n' '[claude.one]' 'env = { FAKE_TRUST = "" }' '[claude.two]' 'env = { FAKE_TRUST = "" }' >"$TEMP_ROOT/two-accounts.toml"
run_command env HOME="$USAGE_HOME" FAKE_LOG="$LOG" JAMSESSION_ACCOUNTS="$TEMP_ROOT/two-accounts.toml" JAMSESSION_USAGE_TIMEOUT=15 \
  JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude-usage-tui" "$ROOT/jamsession" usage claude --json
check "every Claude account reads when several are read in one call" \
  test "$(grep -o '"status":"ok"' "$stdout_file" | wc -l | tr -d ' ')" -eq 2

cursor_missing_start=$SECONDS
run_command env JAMSESSION_CURSOR_BIN="$TEMP_ROOT/no-such-cursor" "$ROOT/jamsession" usage cursor --json
check "missing Cursor binary reports usage unavailable" contains "$stdout_file" '"status":"unavailable"'
check "missing Cursor binary does not wait on a capture" test $((SECONDS - cursor_missing_start)) -le 2

cat >"$FAKE_BIN/agy" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  --version) printf '1.3.4\n'; exit 0 ;;
  models)
    [ "${FAKE_AGY_AUTH_ERROR:-0}" -eq 0 ] || { printf 'authentication failed\n'; exit 1; }
    printf '%s\n' 'gemini-3.8-flash-high Gemini 3.8 Flash (High)' 'gemini-3.8-flash-medium Gemini 3.8 Flash (Medium)' 'gemini-3.8-flash-low Gemini 3.8 Flash (Low)' 'gemini-4-neon-high Gemini 4 Neon (High)' 'gemini-4-neon-xhigh Gemini 4 Neon (XHigh)' 'gemini-4-neon-medium Gemini 4 Neon (Medium)' 'gemini-4-neon-low Gemini 4 Neon (Low)' 'gemini-pro-orchestrator-neon Orchestrator (Neon)' 'gpt-oss-120b-medium GPT-OSS 120B (Medium)' 'claude-opus-4-6-thinking Claude Opus 4.6'; exit 0 ;;
esac
printf '%s\n' "$@" >"$FAKE_LOG"
if [ "$2" = /usage ]; then
  printf 'Gemini Models\tWeekly Limit Remaining\t88%%\t2026-10-20T06:59:20Z\nClaude and GPT models\tWeekly Limit Remaining\t100%%\t2026-10-20T07:24:31Z\n'
  exit 0
fi
if [ "${FAKE_AGY_NO_SESSION:-0}" -eq 1 ]; then
  printf '%s\n' '{"status":"SUCCESS","response":"must fail"}'; exit 0
fi
printf '{"conversation_id":"agy-session","status":"%s","response":"AGY_RESULT","usage":{"total_tokens":12345}}\n' "${FAKE_AGY_STATUS:-SUCCESS}"
exit "${FAKE_EXIT:-0}"
EOF
chmod 755 "$FAKE_BIN/agy"
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" usage agy --json
check "Antigravity reads native print-mode quota without a model turn" contains "$stdout_file" '"remaining_percent":88'
check "Antigravity usage sends only native /usage" sh -c "grep -Fxq '/usage' '$LOG' && ! grep -Eq -- 'conversation|skip-permissions' '$LOG'"
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" status agy
check "Antigravity status combines readiness and quota" contains "$stdout_file" 'Gemini Models'
check "Antigravity status succeeds" test "$status" -eq 0

run_command env JAMSESSION_USAGE_FIXTURE_DIR="$TEMP_ROOT/no-usage-fixtures" "$ROOT/jamsession" usage devin --json
check "Devin usage reports unavailable instead of an invented quota" contains "$stdout_file" '"agent":"devin","status":"unavailable"'
run_command env JAMSESSION_USAGE_FIXTURE_DIR="$TEMP_ROOT/no-usage-fixtures" "$ROOT/jamsession" usage muse --json
check "Muse usage reports unavailable instead of an invented quota" contains "$stdout_file" '"agent":"muse","status":"unavailable"'
run_command env JAMSESSION_USAGE_FIXTURE_DIR="$USAGE_FIXTURES" "$ROOT/adapters/jamsession_devin" usage --json
check "Devin adapter usage reaches the shared collector" contains "$stdout_file" '"remaining_percent":96'
run_command env JAMSESSION_USAGE_FIXTURE_DIR="$USAGE_FIXTURES" "$ROOT/adapters/jamsession_muse" usage --json
check "Muse adapter usage reaches the shared collector" contains "$stdout_file" '"remaining_percent":88'
check "Muse observations retain their as-of stamp" contains "$stdout_file" '"observed_at":"2026-10-05T12:00:00+00:00"'
run_command env FAKE_LOG="$LOG" JAMSESSION_USAGE_FIXTURE_DIR="$USAGE_FIXTURES" \
  JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
  JAMSESSION_CURSOR_BIN="$FAKE_BIN/cursor-agent" JAMSESSION_GROK_BIN="$FAKE_BIN/grok" \
  JAMSESSION_COPILOT_BIN="$FAKE_BIN/copilot" JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  JAMSESSION_MUSE_BIN="$FAKE_BIN/muse" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" status
check "aggregate status includes readable Muse quota" contains "$stdout_file" 'Subscription weekly'
check "aggregate status collects all eight fixture providers" contains "$stdout_file" 'Jam Session usage (complete)'

DEVIN_USAGE_TUI="$TEMP_ROOT/devin-usage-tui"
cat >"$DEVIN_USAGE_TUI" <<'EOF'
#!/usr/bin/env python3
import select, sys, time
sys.stdout.write('\033[2J\033[8;3HMax · 84.5% remaining (resets in 4d 2h)\n')
sys.stdout.flush()
# Only the /usage slash command may be submitted; never a model prompt.
line = sys.stdin.readline().strip()
if line == '/usage':
    sys.stdout.write(' Usage\n Daily   ■■  10% used · resets in 2h\n Weekly  ■■  15.5% used · resets in 4d 2h\n')
else:
    sys.stdout.write('UNEXPECTED_INPUT\n')
sys.stdout.flush()
time.sleep(30)
EOF
chmod 755 "$DEVIN_USAGE_TUI"
run_command env JAMSESSION_DEVIN_BIN="$DEVIN_USAGE_TUI" "$ROOT/jamsession" usage devin --json
check "Devin usage reads its /usage panel" contains "$stdout_file" '"agent":"devin","status":"ok"'
check "Devin weekly window comes from the panel, not the banner" contains "$stdout_file" '"bucket_id":"devin_weekly","label":"Weekly","used_percent":15.5,"remaining_percent":84.5,"reset_display":"in 4d 2h","window_minutes":10080'

MUSE_USAGE_HOST="$TEMP_ROOT/muse-usage-host"
cat >"$MUSE_USAGE_HOST" <<'EOF'
#!/usr/bin/env python3
import json, os, sys, time
for line in sys.stdin:
    request = json.loads(line)
    method = request['method']
    with open(os.environ['FAKE_MUSE_REQUESTS'], 'a') as log:
        log.write(method + '\n')
    if method == 'initialize':
        result = {'schema': {'version': 1}}
    elif method == 'initialized':
        initialized = True
        continue
    elif method == 'usage/read':
        assert initialized
        mode = os.environ.get('FAKE_MUSE_USAGE', 'quota')
        if mode == 'stall': time.sleep(30)
        if mode == 'empty': result = {}
        else:
            used = 'bad' if mode == 'malformed' else (0.000001 if mode == 'tiny' else 18.5)
            reset = 1 if mode == 'expired' else 4102444800000
            result = {'usage': {'observedAtMs': 1791201600000, 'tier': 'power',
                'window': {'usedPercent': used, 'resetsAtMs': reset, 'windowDurationMins': 300},
                'weekly': {'usedPercent': 32, 'resetsAtMs': reset}}}
    else:
        raise AssertionError('Quota reader must never start a session or model turn')
    print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}), flush=True)
EOF
chmod 755 "$MUSE_USAGE_HOST"
MUSE_REQUESTS="$TEMP_ROOT/muse-usage-requests"
run_command env JAMSESSION_MUSE_BIN="$MUSE_USAGE_HOST" FAKE_MUSE_REQUESTS="$MUSE_REQUESTS" "$ROOT/jamsession" usage muse --json
check "Muse usage is read through its native protocol" contains "$stdout_file" '"agent":"muse","status":"ok"'
check "Muse window quota is normalized" contains "$stdout_file" '"remaining_percent":81.5'
check "Muse weekly quota is normalized" contains "$stdout_file" '"remaining_percent":68'
check "Muse handshake precedes quota reading" equals "$MUSE_REQUESTS" $'initialize\ninitialized\nusage/read'
run_command env JAMSESSION_MUSE_BIN="$MUSE_USAGE_HOST" FAKE_MUSE_REQUESTS="$MUSE_REQUESTS" python3 -c 'import socket, subprocess, sys
quiet, _writer = socket.socketpair()
sys.exit(subprocess.run(sys.argv[1:], stdin=quiet).returncode)' "$ROOT/jamsession" usage muse --json
check "Muse usage does not wait on the caller's silent input" contains "$stdout_file" '"agent":"muse","status":"ok"'
run_command env JAMSESSION_MUSE_BIN="$MUSE_USAGE_HOST" FAKE_MUSE_REQUESTS="$MUSE_REQUESTS" FAKE_MUSE_USAGE=empty "$ROOT/jamsession" usage muse --json
check "Muse empty observations are not fabricated as unused quota" contains "$stdout_file" '"code":"usage_not_observed"'
check "Muse missing observations preserve unavailable status" test "$status" -eq 1
run_command env JAMSESSION_MUSE_BIN="$MUSE_USAGE_HOST" FAKE_MUSE_REQUESTS="$MUSE_REQUESTS" FAKE_MUSE_USAGE=malformed "$ROOT/jamsession" usage muse --json
check "Muse malformed quota is rejected" contains "$stdout_file" '"status":"unavailable"'
run_command env JAMSESSION_MUSE_BIN="$MUSE_USAGE_HOST" FAKE_MUSE_REQUESTS="$MUSE_REQUESTS" FAKE_MUSE_USAGE=expired "$ROOT/jamsession" usage muse --json
check "Muse expired observations are not reported as current quota" contains "$stdout_file" '"code":"usage_not_observed"'
run_command env JAMSESSION_MUSE_BIN="$MUSE_USAGE_HOST" FAKE_MUSE_REQUESTS="$MUSE_REQUESTS" FAKE_MUSE_USAGE=tiny "$ROOT/jamsession" usage muse --json
check "Muse small percentages are not misparsed from exponent notation" contains "$stdout_file" '"used_percent":0.000001'
run_command env JAMSESSION_USAGE_TIMEOUT=1 JAMSESSION_MUSE_BIN="$MUSE_USAGE_HOST" FAKE_MUSE_REQUESTS="$MUSE_REQUESTS" FAKE_MUSE_USAGE=stall "$ROOT/jamsession" usage muse --json
check "Muse quota read is bounded by its timeout" test "$status" -eq 1

MUSE_USAGE_TUI="$TEMP_ROOT/muse-usage-tui"
cat >"$MUSE_USAGE_TUI" <<'EOF'
#!/usr/bin/env python3
import json, os, sys, time, tty
if sys.argv[1] == '--version':
    print('Muse Code fixture')
elif sys.argv[1] == 'serve':
    for line in sys.stdin:
        request = json.loads(line)
        if request['method'] == 'initialized': continue
        result = {'schema': {'version': 1}} if request['method'] == 'initialize' else {}
        print(json.dumps({'id': request['id'], 'result': result}), flush=True)
else:
    assert {'--no-session-log', '--disable-write', '--disable-shell', '--trust-workspace'} <= set(sys.argv)
    assert os.getcwd().split('/')[-1].startswith('jamsession-usage-')
    # Like native Muse, read the controlling terminal, not the stdin pipe.
    with open('/dev/tty', 'rb', buffering=0) as terminal:
        tty.setraw(terminal.fileno())
        if os.environ.get('FAKE_MUSE_QUERIES') == 'split':
            for fragment in ('\033[?', 'u\033[', 'c'):
                sys.stdout.write(fragment); sys.stdout.flush(); time.sleep(0.1)
        else:
            sys.stdout.write('\033[?u\033[c'); sys.stdout.flush()
        reply = b'\033[?0u\033[?1;2c'
        received = b''
        while len(received) < len(reply): received += terminal.read(1)
        assert received == reply, received
        message = b''
        while not message.endswith(b'\r'): message += terminal.read(1)
    assert message == b'/usage\r', message
    print('Session usage\r\n  Input 999\r\n  Output 777\r\n  Turns 0\r', flush=True)
    if os.environ.get('FAKE_MUSE_PANEL') != 'missing':
        print('Subscription · Muse Code High Usage\r\n'
              'Current 0% used · Resets at 10:00 PM\r\n'
              'Weekly 1% used · Resets Oct 11 at 5:00 PM\r\n'
              'as of 6:09 PM\r', flush=True)
    time.sleep(30)
EOF
chmod 755 "$MUSE_USAGE_TUI"
run_command env JAMSESSION_MUSE_BIN="$MUSE_USAGE_TUI" "$ROOT/jamsession" usage muse --json
check "Muse missing MSP quota falls back to local usage command" contains "$stdout_file" '"status":"ok"'
check "Muse subscription screen preserves current quota" contains "$stdout_file" '"remaining_percent":100'
check "Muse subscription screen preserves weekly quota" contains "$stdout_file" '"remaining_percent":99'
check "Muse screen preserves provider as-of text" contains "$stdout_file" '"observed_at":"6:09 PM"'
check "Muse screen preserves provider reset text" contains "$stdout_file" '"reset_display":"Oct 11 at 5:00 PM"'
run_command env JAMSESSION_MUSE_BIN="$MUSE_USAGE_TUI" FAKE_MUSE_QUERIES=split "$ROOT/jamsession" usage muse --json
check "Muse terminal queries survive split PTY reads" contains "$stdout_file" '"status":"ok"'
run_command env JAMSESSION_MUSE_BIN="$MUSE_USAGE_TUI" "$ROOT/jamsession" status muse
check "Muse status combines readiness and real reader quota" contains "$stdout_file" 'Muse Code fixture'
check "Muse status includes the current subscription window" contains "$stdout_file" 'Subscription window'
check "Muse status includes the weekly subscription window" contains "$stdout_file" 'Subscription weekly'
check "Muse status preserves the provider observation time" contains "$stdout_file" 'usage as of 6:09 PM'
check "Muse status succeeds when quota is readable" test "$status" -eq 0
run_command env JAMSESSION_USAGE_TIMEOUT=6 JAMSESSION_MUSE_BIN="$MUSE_USAGE_TUI" FAKE_MUSE_PANEL=missing "$ROOT/jamsession" usage muse --json
check "Muse session tokens alone never become subscription quota" contains "$stdout_file" '"code":"usage_not_observed"'
run_command env JAMSESSION_USAGE_TIMEOUT=6 JAMSESSION_MUSE_BIN="$MUSE_USAGE_TUI" FAKE_MUSE_PANEL=missing "$ROOT/jamsession" status muse
check "Muse status keeps readiness when quota is missing" test "$status" -eq 0
check "Muse status explains missing quota without inventing a balance" contains "$stdout_file" 'session tokens are not quota'

GROK_USAGE_CLI="$TEMP_ROOT/grok-usage-cli"
cat >"$GROK_USAGE_CLI" <<'EOF'
#!/usr/bin/env python3
import json
import os
import sys
assert sys.argv[1:] == ['usage', '--json'], sys.argv
assert os.environ.get('GROK_UNIFY_ASK') == '0', os.environ.get('GROK_UNIFY_ASK')
print(json.dumps({
    'status': 'ok',
    'plan': 'Team',
    'period': 'monthly',
    'usedPercent': 14,
    'resetsAt': '2026-12-06T20:43:34Z',
}))
EOF
chmod 755 "$GROK_USAGE_CLI"
run_command env JAMSESSION_GROK_BIN="$GROK_USAGE_CLI" "$ROOT/jamsession" usage grok --json
check "Grok usage reads native non-TUI JSON with unify suppressed" contains "$stdout_file" '"agent":"grok","status":"ok"'
check "Grok usage reads the reported percentage" contains "$stdout_file" '"remaining_percent":86'
check "Grok usage reads the reported reset" contains "$stdout_file" '"reset_display":"2026-12-06T20:43:34Z"'

COPILOT_USAGE_TUI="$TEMP_ROOT/copilot-usage-tui"
cat >"$COPILOT_USAGE_TUI" <<'EOF'
#!/usr/bin/env python3
import sys
import time
sys.stdout.write('\033[2J\033[12;3HPlan       1% used\033[13;15H15 / 1,500 AIC')
sys.stdout.flush()
time.sleep(30)
EOF
chmod 755 "$COPILOT_USAGE_TUI"
run_command env JAMSESSION_COPILOT_BIN="$COPILOT_USAGE_TUI" "$ROOT/jamsession" usage copilot --json
check "Copilot usage renders its cursor-addressed screen" contains "$stdout_file" '"agent":"copilot","status":"ok"'
check "Copilot usage reads the plan percentage" contains "$stdout_file" '"remaining_percent":99'

chmod 755 "$FAKE_BIN/claude-slow-usage"
run_command env JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude-slow-usage" JAMSESSION_USAGE_TIMEOUT=12 \
  "$ROOT/jamsession" usage claude --json
check "Claude usage waits for the delayed Fable window" contains "$stdout_file" '"bucket_id":"weekly_fable"'

# First-run onboarding stops at the theme picker and never shows a usage screen.
cat >"$FAKE_BIN/claude-onboarding" <<'EOF'
#!/usr/bin/env bash
[ "${1:-}" = -p ] && exit 1  # the screen version only: print mode fails, so usage falls back to the screen
printf 'Welcome to Claude Code v9\n'
printf 'Choose the text style that looks best with your terminal\n'
sleep 30
EOF
chmod +x "$FAKE_BIN/claude-onboarding"
claude_onboarding_start=$SECONDS
run_command env HOME="$USAGE_HOME" JAMSESSION_USAGE_TIMEOUT=15 \
  JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude-onboarding" "$ROOT/jamsession" usage claude --json
check "Claude first-run onboarding reports usage unavailable" contains "$stdout_file" '"status":"unavailable"'
check "Claude first-run onboarding does not wait out the timeout" test $((SECONDS - claude_onboarding_start)) -le 7

ANSI_FIXTURES="$TEMP_ROOT/ansi-usage-fixtures"
cp -R "$USAGE_FIXTURES" "$ANSI_FIXTURES"
printf '\033[1mCurrent session\033[0m\n\033[1m6%%\033[0m used\nResets \033[1m4:30pm \\ local\033[0m\n' >"$ANSI_FIXTURES/claude.txt"
run_command env JAMSESSION_USAGE_FIXTURE_DIR="$ANSI_FIXTURES" "$ROOT/jamsession" usage claude --json
check "usage strips terminal escapes" sh -c "! grep -q $'\033' '$stdout_file'"
check "usage JSON escapes provider backslashes" contains "$stdout_file" '4:30pm \\ local'
check "usage parses percentages wrapped in terminal styling" contains "$stdout_file" '"bucket_id":"current_session"'

printf 'Current week (all models)\n82%% used\nResets Dec 23 at 11am (America/Los_Angeles) · day 7 of 7\n' >"$ANSI_FIXTURES/claude.txt"
run_command env JAMSESSION_USAGE_FIXTURE_DIR="$ANSI_FIXTURES" "$ROOT/jamsession" usage claude --json
check "usage keeps only Claude's reset time from its screen" contains "$stdout_file" '"reset_display":"Dec 23 at 11am (America/Los_Angeles)"'

CONFIG_CODEX="$TEMP_ROOT/configured-codex"
cat >"$CONFIG_CODEX" <<EOF
#!/bin/sh
printf '%s\n' '$(cat "$USAGE_FIXTURES/codex.json")'
EOF
chmod 755 "$CONFIG_CODEX"
CONFIG_ONLY="$TEMP_ROOT/usage-path.conf"
printf 'JAMSESSION_CODEX_BIN=%q\n' "$CONFIG_CODEX" >"$CONFIG_ONLY"
run_command env PATH="/usr/bin:/bin" JAMSESSION_CONFIG="$CONFIG_ONLY" "$ROOT/jamsession" usage codex --json
check "usage honors the provider path recorded by init" contains "$stdout_file" '"agent":"codex","status":"ok"'

# Answers rate limits as soon as the request arrives, then logs "held" when
# stdin stays open for another second.
cat >"$FAKE_BIN/codex-usage-fast" <<'EOF'
#!/usr/bin/env bash
if [ "${1:-}" = app-server ]; then
  while IFS= read -r line; do
    case "$line" in *'"id":2'*) cat "$USAGE_FIXTURES/codex.json"; break ;; esac
  done
  IFS= read -r -t 1 line
  [ $? -le 128 ] || printf 'held' >"$FAKE_LOG"
fi
EOF
chmod +x "$FAKE_BIN/codex-usage-fast"
: >"$LOG"
run_command env FAKE_LOG="$LOG" USAGE_FIXTURES="$USAGE_FIXTURES" JAMSESSION_CODEX_BIN="$FAKE_BIN/codex-usage-fast" \
  "$ROOT/jamsession" usage codex --json
check "Codex usage closes stdin once rate limits arrive" contains "$stdout_file" '"agent":"codex","status":"ok"'
check "Codex usage does not hold stdin open after the reply" test ! -s "$LOG"

run_command env FAKE_LOG="$LOG" JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" \
  JAMSESSION_USAGE_FIXTURE_DIR="$USAGE_FIXTURES" "$ROOT/jamsession" status codex
check "status combines readiness and usage" contains "$stdout_file" "Jam Session usage (complete)"
check "status keeps the provider diagnostic" contains "$stdout_file" CODEX_AUTH_OK
check "status renders the provider's usage windows" contains "$stdout_file" "Spark secondary"
check "status does not mislabel available usage" sh -c "! grep -Fq unavailable '$stdout_file'"

mkdir -p "$TEMP_ROOT/partial-usage"
run_command env FAKE_LOG="$LOG" JAMSESSION_GROK_BIN="$FAKE_BIN/grok" \
  JAMSESSION_USAGE_FIXTURE_DIR="$TEMP_ROOT/partial-usage" "$ROOT/jamsession" status grok
check "status succeeds when readiness passes but usage is unavailable" test "$status" -eq 0
check "status reports unavailable usage without hiding readiness" contains "$stdout_file" unavailable

run_command env JAMSESSION_GROK_BIN="$FAKE_BIN/grok" \
  JAMSESSION_USAGE_FIXTURE_DIR="$USAGE_FIXTURES" "$ROOT/jamsession" status grok
check "Grok status recognizes native login evidence" contains "$stdout_file" 'authentication: ready'
check "Grok status keeps quota separate from login" contains "$stdout_file" '65%'

for catalog_exit in 0 1; do
  run_command env JAMSESSION_GROK_BIN="$FAKE_BIN/grok" \
    FAKE_GROK_MODELS='Failed to connect to model catalog' FAKE_GROK_MODELS_EXIT="$catalog_exit" \
    JAMSESSION_USAGE_FIXTURE_DIR="$USAGE_FIXTURES" "$ROOT/jamsession" status grok
  check "Grok inconclusive catalog exit $catalog_exit does not exclude the provider" test "$status" -eq 0
  check "Grok inconclusive catalog exit $catalog_exit is unverified" contains "$stdout_file" 'authentication: unverified'
  check "Grok inconclusive catalog exit $catalog_exit retains diagnostics" contains "$stderr_file" 'Failed to connect'
done

for auth_error in 'Not authenticated' 'You are not logged in.' 'Error: not signed in'; do
  run_command env JAMSESSION_GROK_BIN="$FAKE_BIN/grok" FAKE_GROK_MODELS="$auth_error" \
    JAMSESSION_USAGE_FIXTURE_DIR="$USAGE_FIXTURES" "$ROOT/jamsession" status grok
  check "Grok rejects explicit authentication failure: $auth_error" test "$status" -ne 0
  check "Grok preserves authentication failure evidence: $auth_error" contains "$stderr_file" "$auth_error"
done

run_command env JAMSESSION_GROK_BIN="$FAKE_BIN/grok" FAKE_GROK_REFRESH_MARK="$TEMP_ROOT/grok-refresh-models" \
  "$ROOT/jamsession" models grok
check "Grok models retries once while an expired token refreshes" contains "$stdout_file" 'You are logged in with grok.com.'
check "Grok models drops the pre-refresh catalog" sh -c "! grep -Fq grok-4.6 '$stdout_file'"
run_command env JAMSESSION_GROK_BIN="$FAKE_BIN/grok" FAKE_GROK_REFRESH_MARK="$TEMP_ROOT/grok-refresh-doctor" \
  JAMSESSION_USAGE_FIXTURE_DIR="$USAGE_FIXTURES" "$ROOT/jamsession" status grok
check "Grok status survives a token refresh" contains "$stdout_file" 'authentication: ready'

run_command env JAMSESSION_GROK_BIN="$FAKE_BIN/grok" \
  FAKE_GROK_MODELS='Help: if not authenticated, run grok login' "$ROOT/jamsession" doctor grok
check "Grok does not treat incidental authentication wording as rejection" test "$status" -eq 0
check "Grok does not invent readiness from an unrecognized catalog" contains "$stdout_file" 'authentication: unverified'

run_command env FAKE_LOG="$LOG" JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" \
  "$ROOT/adapters/jamsession_codex" run new default high read prompt
check "Codex final response is normalized" equals "$stdout_file" CODEX_RESULT
check "Codex new session ID is reported" contains "$stderr_file" "session: codex-session"
check "Codex read mode uses native read-only sandbox" contains "$LOG" "-s read-only"

run_command env FAKE_LOG="$LOG" JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" JAMSESSION_CODEX_SANDBOX=off \
  "$ROOT/adapters/jamsession_codex" run new default high read prompt
check "Codex read wins over legacy sandbox-off" contains "$LOG" "-s read-only"
check "Codex read selects the named read-only profile too" contains "$LOG" 'default_permissions=":read-only"'
check "Codex read never passes the bypass flag" sh -c "! grep -Fq -- '--dangerously-bypass-approvals-and-sandbox' '$LOG'"

run_command env FAKE_LOG="$LOG" JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
  "$ROOT/adapters/jamsession_claude" run new default high read prompt
check "Claude response passes through" contains "$stdout_file" CLAUDE_RESULT
check "Claude read mode uses plan permissions" contains "$LOG" "--permission-mode plan"
check "Claude session ID is a UUID" grep -Eq 'session: [0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}' "$stderr_file"

run_command env FAKE_LOG="$LOG" JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
  JAMSESSION_PYTHON_BIN="$FAKE_BIN/claude-model-reader" \
  "$ROOT/adapters/jamsession_claude" models
check "Claude models reads the interactive picker" contains "$stdout_file" "Fable 5.1"
check "Claude models prefixes picker names with CLI IDs" contains "$stdout_file" "claude-fable-5-1 - fable 5.1 - "

run_command env FAKE_LOG="$LOG" JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
  JAMSESSION_PYTHON_BIN="$FAKE_BIN/claude-model-reader" \
  "$ROOT/adapters/jamsession_claude" run new invalid-model medium read prompt
check "Claude preserves an invalid-model failure" test "$status" -eq 1
check "Claude invalid-model failures print picker choices" contains "$stderr_file" "Fable 5.1"

run_command env FAKE_LOG="$LOG" JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
  "$ROOT/adapters/jamsession_claude" run new "Opus 5.5" high read prompt
check "Claude maps a picker name to its CLI model ID" contains "$LOG" "--model claude-opus-5-5 "

for synthetic_model in synthetic-error logged-out; do
  run_command env FAKE_LOG="$LOG" JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
    JAMSESSION_PYTHON_BIN="$FAKE_BIN/claude-model-reader" \
    "$ROOT/adapters/jamsession_claude" run new "$synthetic_model" high read prompt
  expected_status=1
  [ "$synthetic_model" != logged-out ] || expected_status=75  # an auth refusal, so failover can move on
  check "Claude $synthetic_model reply exits nonzero" test "$status" -eq "$expected_status"
  check "Claude $synthetic_model reply names provider unavailable" contains "$stderr_file" "provider unavailable"
done

rm -f "$LOG"
run_command env FAKE_LOG="$LOG" JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
  "$ROOT/adapters/jamsession_claude" run new default none read prompt
check "Claude rejects an unsupported explicit effort" test "$status" -eq 2
check "Claude names the rejected effort" contains "$stderr_file" "no none effort"
check "a rejected Claude run never invokes the provider CLI" test ! -e "$LOG"

run_command env FAKE_LOG="$LOG" JAMSESSION_CURSOR_BIN="$FAKE_BIN/cursor-agent" \
  "$ROOT/adapters/jamsession_cursor" run new cursor-model high read prompt
check "Cursor creates and reports a native session" contains "$stderr_file" "session: cursor-session"
check "Cursor explicit effort is encoded in the model" contains "$LOG" "cursor-model[effort=high]"
check "Cursor read mode uses ask mode" contains "$LOG" "--mode ask"
check "Cursor read mode does not force tool approval" sh -c "! grep -Fq -- '--force' '$LOG'"
check "Cursor JSON result is decoded without dependencies" equals "$stdout_file" 'CURSOR_RESULT
"quoted" \ path'

rm -f "$LOG"
run_command env FAKE_LOG="$LOG" JAMSESSION_CURSOR_BIN="$FAKE_BIN/cursor-agent" \
  "$ROOT/adapters/jamsession_cursor" run new default high read prompt
check "Cursor rejects effort without a model" test "$status" -eq 2
check "Cursor explains the model requirement" contains "$stderr_file" "explicit effort needs an explicit model"

rm -f "$LOG"
run_command env FAKE_LOG="$LOG" JAMSESSION_CURSOR_BIN="$FAKE_BIN/cursor-agent" \
  "$ROOT/adapters/jamsession_cursor" run new 'cursor-model[effort=low]' high read prompt
check "Cursor rejects effort on an overridden model" test "$status" -eq 2
check "Cursor explains the override conflict" contains "$stderr_file" "already contains overrides"
check "a rejected Cursor run creates no chat session" sh -c "! grep -Fq 'session:' '$stderr_file'"

rm -f "$LOG"
run_command env FAKE_LOG="$LOG" JAMSESSION_CURSOR_BIN="$FAKE_BIN/cursor-agent" \
  "$ROOT/adapters/jamsession_cursor" run new cursor-grok-4.6-high high read prompt
check "Cursor accepts a matching effort-qualified model" contains "$LOG" "--model cursor-grok-4.6-high"
check "Cursor does not append a duplicate effort override" sh -c "! grep -Fq -- '[effort=' '$LOG'"

rm -f "$LOG"
run_command env FAKE_LOG="$LOG" JAMSESSION_CURSOR_BIN="$FAKE_BIN/cursor-agent" \
  "$ROOT/adapters/jamsession_cursor" run new grok-4.6 high read prompt
check "Cursor resolves a shorthand model from its live catalog" contains "$LOG" "--model cursor-grok-4.6-high"
check "Cursor shorthand resolution does not append an override" sh -c "! grep -Fq -- '[effort=' '$LOG'"

rm -f "$LOG"
run_command env FAKE_LOG="$LOG" JAMSESSION_CURSOR_BIN="$FAKE_BIN/cursor-agent" \
  "$ROOT/adapters/jamsession_cursor" run new gpt-5.5 xhigh read prompt
check "Cursor maps xhigh to Cursor's extra-high model suffix" contains "$LOG" "--model gpt-5.5-extra-high"

rm -f "$LOG"
run_command env FAKE_LOG="$LOG" JAMSESSION_CURSOR_BIN="$FAKE_BIN/cursor-agent" \
  "$ROOT/adapters/jamsession_cursor" run new grok-4.6 medium read prompt
check "Cursor rejects a shorthand effort absent from the catalog" test "$status" -eq 2
check "Cursor shows available exact variants after a shorthand mismatch" contains "$stderr_file" "cursor-grok-4.6-high"
check "an unavailable shorthand variant creates no chat" sh -c "! grep -Fq 'session:' '$stderr_file'"

rm -f "$LOG"
run_command env FAKE_LOG="$LOG" JAMSESSION_CURSOR_BIN="$FAKE_BIN/cursor-agent" \
  "$ROOT/adapters/jamsession_cursor" run new cursor-grok-4.6-high medium read prompt
check "Cursor rejects a mismatched effort-qualified model" test "$status" -eq 2
check "Cursor names the encoded effort mismatch" contains "$stderr_file" "already encodes effort 'high'"
check "a mismatched effort-qualified model creates no chat" sh -c "! grep -Fq 'session:' '$stderr_file'"

# Establish how many arguments a one-word prompt produces, so the stdin case can
# prove it adds exactly one more rather than word-splitting into several.
rm -f "$LOG" "$LOG.last" "$LOG.count"
run_command env FAKE_LOG="$LOG" JAMSESSION_CURSOR_BIN="$FAKE_BIN/cursor-agent" \
  "$ROOT/adapters/jamsession_cursor" run new default default read single
baseline_count="$(cat "$LOG.count")"
check "a one-word prompt is the final argument" equals "$LOG.last" single

PIPED_PROMPT='piped prompt with spaces $(touch /dev/null) "quotes" & | ; * ~
and a second line'
rm -f "$LOG" "$LOG.last" "$LOG.count"
run_command env FAKE_LOG="$LOG" JAMSESSION_CURSOR_BIN="$FAKE_BIN/cursor-agent" \
  PIPED_PROMPT="$PIPED_PROMPT" sh -c \
  'printf "%s" "$PIPED_PROMPT" | "$0" run new default default read -' \
  "$ROOT/adapters/jamsession_cursor"
check "stdin prompt arrives whole as the final argument" equals "$LOG.last" "$PIPED_PROMPT"
check "stdin prompt is neither word-split nor glob-expanded" equals "$LOG.count" "$baseline_count"

run_command env FAKE_LOG="$LOG" JAMSESSION_GROK_BIN="$FAKE_BIN/grok" \
  "$ROOT/adapters/jamsession_grok" run new default high read prompt
check "Grok runs read access with a no-edits instruction" contains "$LOG" "Do not modify, create, delete"
check "Grok warns no edits cannot be guaranteed" contains "$stderr_file" "Grok cannot guarantee no edits; the agent has been instructed not to make edits"
check "Grok read does not use bypassPermissions" contains "$LOG" "--permission-mode dontAsk"

rm -f "$LOG"
run_command env FAKE_LOG="$LOG" JAMSESSION_GROK_BIN="$FAKE_BIN/grok" \
  "$ROOT/adapters/jamsession_grok" run new default xhigh edit prompt
check "Grok rejects an effort above its ceiling" test "$status" -eq 2
check "Grok states its effort ceiling" contains "$stderr_file" "up to high effort"
check "a rejected Grok run never invokes the provider CLI" test ! -e "$LOG"

run_command env FAKE_LOG="$LOG" JAMSESSION_GROK_BIN="$FAKE_BIN/grok" \
  "$ROOT/adapters/jamsession_grok" run new default high edit prompt
check "Grok passes a supported effort natively" contains "$LOG" "--reasoning-effort high"

run_command env FAKE_LOG="$LOG" FAKE_GROK_STREAM=1 JAMSESSION_GROK_BIN="$FAKE_BIN/grok" \
  "$ROOT/adapters/jamsession_grok" run new default high edit prompt
check "Grok returns only its last reply, not the narration between tool calls" equals "$stdout_file" "FINAL ANSWER"

run_command env FAKE_LOG="$LOG" JAMSESSION_GROK_BIN="$FAKE_BIN/grok" \
  "$ROOT/adapters/jamsession_grok" list 7
check "Grok uses its native session list" contains "$stdout_file" GROK_SESSIONS

run_command env FAKE_LOG="$LOG" JAMSESSION_COPILOT_BIN="$FAKE_BIN/copilot" \
  "$ROOT/adapters/jamsession_copilot" run new auto default read prompt
check "Copilot accepts prompt-only read" test "$status" -eq 0
check "Copilot passes the no-edits instruction" contains "$LOG" "Do not modify, create, delete"
check "Copilot warns no edits cannot be guaranteed" contains "$stderr_file" "Copilot cannot guarantee no edits; the agent has been instructed not to make edits"
check "Copilot read does not add allow-all-tools" sh -c "! grep -Fq -- '--allow-all-tools' '$LOG'"

rm -f "$LOG"
run_command env FAKE_LOG="$LOG" JAMSESSION_COPILOT_BIN="$FAKE_BIN/copilot" \
  "$ROOT/adapters/jamsession_copilot" run new fusion xhigh edit prompt
check "Copilot Fusion turns effort into an Auto profile, not a reasoning effort" contains "$LOG" "--auto-tier intelligence"
check "Copilot Fusion never passes a reasoning effort" test -z "$(grep -F -- --reasoning-effort "$LOG")"

run_command env FAKE_LOG="$LOG" JAMSESSION_COPILOT_BIN="$FAKE_BIN/copilot" \
  "$ROOT/adapters/jamsession_copilot" run new auto default edit prompt
check "Copilot response passes through" contains "$stdout_file" COPILOT_RESULT
check "Copilot edit mode allows tools" contains "$LOG" "--allow-all-tools"
check "Copilot auto model sends no effort flag" sh -c "! grep -Fq -- '-effort' '$LOG'"

run_command env FAKE_LOG="$LOG" JAMSESSION_COPILOT_BIN="$FAKE_BIN/copilot" \
  "$ROOT/adapters/jamsession_copilot" run new copilot-model high edit prompt
check "Copilot passes explicit effort with a named model" contains "$LOG" "--reasoning-effort high"

DEVIN_STATE="$TEMP_ROOT/devin-session-state"
rm -f "$LOG" "$DEVIN_STATE"
run_command env FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$DEVIN_STATE" \
  JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/adapters/jamsession_devin" run new grok-4.6 high edit prompt
check "Devin returns its response" equals "$stdout_file" DEVIN_RESULT
check "Devin reports the newly listed native session" contains "$stderr_file" "session: new-devin-session"
check "Devin resolves model and effort to an available ID" contains "$LOG" "--model grok-4-6-high"
check "Devin uses unattended edit permission" contains "$LOG" "--permission-mode dangerous"

run_command env FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$DEVIN_STATE" \
  JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/adapters/jamsession_devin" run saved-devin-session default default edit prompt
check "Devin resumes the exact requested session" contains "$LOG" "--resume saved-devin-session"
check "Devin reports the resumed session" contains "$stderr_file" "session: saved-devin-session"

rm -f "$LOG"
run_command env FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$DEVIN_STATE" FAKE_EXIT=1 FAKE_DEVIN_ERR="too many requests" \
  JAMSESSION_DEVIN_AUTOMATION=0 JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/adapters/jamsession_devin" run new grok-4.6 high edit prompt
check "a passing Devin rate limit refuses but is not remembered" \
  sh -c "[ $status -eq 75 ] && [ ! -e '$JAMSESSION_DEVIN_EXHAUSTED_DIR/devin-exhausted-grok-4.6' ]"
rm -f "$LOG"
run_command env FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$DEVIN_STATE" FAKE_EXIT=1 FAKE_DEVIN_ERR="resource_exhausted: weekly quota" \
  JAMSESSION_DEVIN_AUTOMATION=0 JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/adapters/jamsession_devin" run new grok-4.6 high edit prompt
check "an exhausted Devin model is a usage refusal and is remembered" \
  sh -c "[ $status -eq 75 ] && [ -s '$JAMSESSION_DEVIN_EXHAUSTED_DIR/devin-exhausted-grok-4.6' ]"
rm -f "$LOG"
run_command env FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$DEVIN_STATE" \
  JAMSESSION_DEVIN_AUTOMATION=0 JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/adapters/jamsession_devin" run new grok-4.6 high edit prompt
check "a remembered exhausted Devin model refuses without launching Devin" sh -c "[ $status -eq 75 ] && [ ! -e '$LOG' ]"
printf '%s\n' 0 >"$JAMSESSION_DEVIN_EXHAUSTED_DIR/devin-exhausted-grok-4.6"
rm -f "$DEVIN_STATE"
run_command env FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$DEVIN_STATE" \
  JAMSESSION_DEVIN_AUTOMATION=0 JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/adapters/jamsession_devin" run new grok-4.6 high edit prompt
check "after an hour Devin is tried again and success clears the memory" \
  sh -c "[ $status -eq 0 ] && [ ! -e '$JAMSESSION_DEVIN_EXHAUSTED_DIR/devin-exhausted-grok-4.6' ]"

rm -f "$LOG" "$DEVIN_STATE"
run_command env FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$DEVIN_STATE" \
  JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/adapters/jamsession_devin" run new grok-4.6 high read prompt
check "Devin accepts prompt-only read" test "$status" -eq 0
check "Devin passes the no-edits instruction" contains "$LOG" "Do not modify, create, delete"
check "Devin warns no edits cannot be guaranteed" contains "$stderr_file" "Devin cannot guarantee no edits; the agent has been instructed not to make edits"
check "Devin read uses normal permissions" contains "$LOG" "--permission-mode normal --respect-workspace-trust true"
run_command env FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$DEVIN_STATE" \
  JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/adapters/jamsession_devin" run known-devin-session grok-4.6 high read 'review the patch'
check "Devin read resume warns too" contains "$stderr_file" "Devin cannot guarantee no edits"
check "Devin read resume preserves the request" contains "$LOG" "review the patch"

rm -f "$LOG" "$DEVIN_STATE"
run_command env FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$DEVIN_STATE" \
  FAKE_DEVIN_ERR="warning: rejected a tool call that requires confirmation. Running in non-interactive mode. Use --permission-mode dangerous to auto-approve all tools." \
  JAMSESSION_DEVIN_AUTOMATION=0 JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/adapters/jamsession_devin" run new grok-4.6 high read 'run status probe'
check "Devin read fails when a tool call requires confirmation" test "$status" -eq 1
check "Devin read confirmation rejection preserves stdout reply" equals "$stdout_file" DEVIN_RESULT
check "Devin read confirmation rejection still reports the new session" contains "$stderr_file" "session: new-devin-session"
check "Devin read confirmation rejection explains the degraded reply" contains "$stderr_file" "Devin read mode rejected a tool call that required confirmation"

run_command env FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$DEVIN_STATE" \
  FAKE_DEVIN_ERR="warning: rejected a tool call that requires confirmation. Running in non-interactive mode." \
  JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/adapters/jamsession_devin" run known-devin-session grok-4.6 high read 'run status probe'
check "Devin resumed read fails on confirmation rejection" test "$status" -eq 1
check "Devin resumed read preserves stdout on confirmation rejection" equals "$stdout_file" DEVIN_RESULT
check "Devin resumed read preserves session on confirmation rejection" contains "$stderr_file" "session: known-devin-session"

run_command env FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$DEVIN_STATE" \
  FAKE_DEVIN_ERR="warning: rejected a tool call that requires confirmation. Running in non-interactive mode." \
  JAMSESSION_STREAM=1 JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/adapters/jamsession_devin" run known-devin-session grok-4.6 high read 'streamed status probe'
check "Devin streamed read fails on confirmation rejection" test "$status" -eq 1
check "Devin streamed read explains confirmation rejection" contains "$stderr_file" "Devin read mode rejected a tool call that required confirmation"

run_command env FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$DEVIN_STATE" \
  JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/adapters/jamsession_devin" run new grok-4.6 xhigh edit prompt
check "Devin rejects an unavailable effort before launch" test "$status" -eq 2
check "Devin points to its live model list" contains "$stderr_file" "jamsession models devin"

run_command env FAKE_DEVIN_STATE="$DEVIN_STATE" JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/adapters/jamsession_devin" list 1
check "Devin lists provider-native sessions" contains "$stdout_file" new-devin-session

run_command env FAKE_DEVIN_STATE="$DEVIN_STATE" JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" FAKE_DEVIN_AUTH_STATE=logged-in \
  "$ROOT/adapters/jamsession_devin" doctor
check "Devin doctor checks native authentication" contains "$stdout_file" "authentication: ready"
check "Devin doctor succeeds when logged in" test "$status" -eq 0
check "Devin doctor keeps authenticated account metadata out of stdout" equals "$stdout_file" $'DEVIN_VERSION\nauthentication: ready'
check "Devin doctor is quiet on stderr when logged in" test ! -s "$stderr_file"

run_command env JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" FAKE_DEVIN_AUTH_STATE=logged-out \
  "$ROOT/adapters/jamsession_devin" doctor
check "Devin doctor fails when logged out despite a successful status command" test "$status" -eq 1
check "Devin doctor reports sign-out on stderr" contains "$stderr_file" "authentication: unavailable"

run_command env JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" FAKE_DEVIN_AUTH_STATE=malformed \
  "$ROOT/adapters/jamsession_devin" doctor
check "Devin doctor fails when credentials are malformed" test "$status" -eq 1
check "Devin doctor reports malformed credentials as unavailable" contains "$stderr_file" "authentication: unavailable"
check "Devin doctor points to the native status command for details" contains "$stderr_file" "Run devin auth status directly for details."

run_command env JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" FAKE_DEVIN_AUTH_STATE=network-error \
  "$ROOT/adapters/jamsession_devin" doctor
check "Devin doctor fails on a status command error even with a login confirmation" test "$status" -eq 1
check "Devin doctor reports status command failures as unavailable" contains "$stderr_file" "authentication: unavailable"
check "Devin doctor keeps failed authentication diagnostics out of captured output" equals "$stderr_file" $'authentication: unavailable\nRun devin auth status directly for details.'
check "Devin doctor keeps failed authentication metadata out of stdout" equals "$stdout_file" DEVIN_VERSION

printf '#!/bin/sh\n[ "$1" = --version ] && exit 0\n[ -n "$USER" ] && [ -n "$LOGNAME" ]\n' > "$FAKE_BIN/claude-needs-user"
chmod +x "$FAKE_BIN/claude-needs-user"
run_command env -u USER -u LOGNAME JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude-needs-user" "$ROOT/jamsession" doctor claude
check "a cleaned environment still gives Claude the user name its login needs" contains "$stdout_file" "authentication: ready"

run_command env JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" FAKE_DEVIN_AUTH_STATE=unexpected \
  "$ROOT/adapters/jamsession_devin" doctor
check "Devin doctor fails when status output only resembles a login confirmation" test "$status" -eq 1
check "Devin doctor reports unexpected status output as unavailable" contains "$stderr_file" "authentication: unavailable"

# --- Devin automation marking over ACP ---------------------------------------
FAKE_ACP="$TEMP_ROOT/fake-devin-acp.py"
cat >"$FAKE_ACP" <<'EOF'
import json, os, sys
log = os.environ["FAKE_LOG"] + ".acp"
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except json.JSONDecodeError:
        continue
    with open(log, "a") as f:
        f.write(json.dumps(msg) + "\n")
    if "id" not in msg:
        continue
    method = msg.get("method")
    result = {"sessionId": os.environ.get("FAKE_ACP_ID", "fake-acp-session")} \
        if method == "session/new" else \
        {"stopReason": "cancelled"} if method == "session/prompt" else {}
    sys.stdout.write(json.dumps(
        {"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\n")
    sys.stdout.flush()
EOF

DEVIN_ACP_HOME="$TEMP_ROOT/devin-acp-home"
mkdir -p "$DEVIN_ACP_HOME/.local/share/devin/cli"
if command -v python3 >/dev/null 2>&1; then
  rm -f "$LOG" "$LOG.acp"
  run_command env HOME="$DEVIN_ACP_HOME" FAKE_LOG="$LOG" FAKE_DEVIN_ACP="$FAKE_ACP" \
    FAKE_DEVIN_STATE="$DEVIN_STATE" JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
    "$ROOT/adapters/jamsession_devin" run new grok-4.6 high edit prompt
  check "Devin ACP run returns its response" equals "$stdout_file" DEVIN_RESULT
  check "Devin ACP run reports the pre-created session" contains "$stderr_file" "session: fake-acp-session"
  check "Devin ACP run resumes the pre-created session" contains "$LOG" "--resume fake-acp-session"
  check "Devin ACP pre-create marks automation" contains "$LOG.acp" '"cognition.ai/isAutomation": true'
  check "Devin ACP pre-create cancels the setup turn" contains "$LOG.acp" '"method": "session/cancel"'
  check "Devin ACP setup prompt points at the real task" contains "$LOG.acp" 'Jam Session created this session. Your task arrives in the next message; do that task fully.'
fi

if command -v python3 >/dev/null 2>&1 && command -v sqlite3 >/dev/null 2>&1; then
  sqlite3 "$DEVIN_ACP_HOME/.local/share/devin/cli/sessions.db" \
    "CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, title TEXT);
     CREATE TABLE IF NOT EXISTS message_nodes (session_id TEXT, node_id INTEGER, metadata TEXT);
     INSERT OR REPLACE INTO sessions VALUES ('fake-acp-session', 'Fake task title');"
  rm -f "$LOG" "$LOG.acp"
  run_command env HOME="$DEVIN_ACP_HOME" FAKE_LOG="$LOG" FAKE_DEVIN_ACP="$FAKE_ACP" \
    FAKE_DEVIN_STATE="$DEVIN_STATE" JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
    "$ROOT/adapters/jamsession_devin" run new grok-4.6 high edit prompt
  check "Devin ACP run attempts the [auto] rename" contains "$LOG.acp" '"[auto] Fake task title"'
  check "Devin ACP rename loads the session first" contains "$LOG.acp" '"method": "session/load"'

  sqlite3 "$DEVIN_ACP_HOME/.local/share/devin/cli/sessions.db" \
    "UPDATE sessions SET title = 'Jam Session created this session. Your task arrives in the next message; do t...' WHERE id = 'fake-acp-session';"
  rm -f "$LOG" "$LOG.acp"
  run_command env HOME="$DEVIN_ACP_HOME" FAKE_LOG="$LOG" FAKE_DEVIN_ACP="$FAKE_ACP" \
    FAKE_DEVIN_STATE="$DEVIN_STATE" JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
    "$ROOT/adapters/jamsession_devin" run new grok-4.6 high edit 'rename from this prompt'
  check "Devin ACP rename prefers the task text over a truncated setup title" contains "$LOG.acp" '"[auto] rename from this prompt"'
fi

DEVIN_STATE_OPTOUT="$TEMP_ROOT/devin-session-state-optout"
rm -f "$LOG" "$LOG.acp" "$DEVIN_STATE_OPTOUT"
run_command env HOME="$DEVIN_ACP_HOME" FAKE_LOG="$LOG" FAKE_DEVIN_ACP="$FAKE_ACP" \
  FAKE_DEVIN_STATE="$DEVIN_STATE_OPTOUT" JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  JAMSESSION_DEVIN_AUTOMATION=0 \
  "$ROOT/adapters/jamsession_devin" run new grok-4.6 high edit prompt
check "Devin automation opt-out skips ACP" test ! -e "$LOG.acp"
check "Devin automation opt-out uses the listed-session diff" contains "$stderr_file" "session: new-devin-session"

if command -v python3 >/dev/null 2>&1; then
  DEVIN_STATE_FAIL="$TEMP_ROOT/devin-session-state-fail"
  rm -f "$LOG" "$LOG.acp" "$DEVIN_STATE_FAIL"
  run_command env HOME="$DEVIN_ACP_HOME" FAKE_LOG="$LOG" FAKE_DEVIN_ACP="$FAKE_ACP" \
    FAKE_ACP_FAIL=1 FAKE_DEVIN_STATE="$DEVIN_STATE_FAIL" JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
    "$ROOT/adapters/jamsession_devin" run new grok-4.6 high edit prompt
  check "Devin ACP pre-create failure still runs" test "$status" -eq 0
  check "Devin ACP pre-create failure hints the fallback" contains "$stderr_file" "starting unflagged"
  check "Devin ACP pre-create failure uses the listed-session diff" contains "$stderr_file" "session: new-devin-session"

  rm -f "$LOG" "$LOG.acp"
  run_command env HOME="$DEVIN_ACP_HOME" FAKE_LOG="$LOG" FAKE_DEVIN_ACP="$FAKE_ACP" \
    FAKE_DEVIN_STATE="$DEVIN_STATE" JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
    "$ROOT/adapters/jamsession_devin" run saved-devin-session default default edit prompt
  check "Devin resumed sessions skip ACP entirely" test ! -e "$LOG.acp"
  check "Devin resumed sessions still resume exactly" contains "$LOG" "--resume saved-devin-session"
fi

run_command env FAKE_LOG="$LOG" JAMSESSION_MUSE_BIN="$FAKE_BIN/muse" \
  "$ROOT/adapters/jamsession_muse" run new muse-model medium read prompt
check "Muse returns its final response" equals "$stdout_file" MUSE_RESULT
check "Muse reports its native session ID" contains "$stderr_file" "session: muse-session"
check "Muse passes the explicit model" contains "$LOG" "--model muse-model"
check "Muse passes the explicit effort" contains "$LOG" "--reasoning-effort medium"
check "Muse read mode disables shell execution" contains "$LOG" "--disable-shell"
check "Muse read mode disables workspace writes" contains "$LOG" "--disable-write"

run_command env FAKE_LOG="$LOG" JAMSESSION_MUSE_BIN="$FAKE_BIN/muse" \
  "$ROOT/adapters/jamsession_muse" run muse-session default default edit prompt
check "Muse resumes the requested session" contains "$LOG" "--session-id muse-session"
check "Muse edit mode omits read-only restrictions" sh -c "! grep -Eq -- '--disable-(shell|write)' '$LOG'"
check "Muse reports a resumed session" contains "$stderr_file" "session: muse-session"

MUSE_HOME="$TEMP_ROOT/muse-home"
mkdir -p "$MUSE_HOME/.local/share/muse/model-catalog" \
  "$MUSE_HOME/.local/share/muse/sessions/2026/09/24/older-session" \
  "$MUSE_HOME/.local/share/muse/sessions/2026/09/25/newer-session" \
  "$MUSE_HOME/.local/share/muse/sessions/2026/09/25/newer-session/subagent/child-session"
cat >"$MUSE_HOME/.local/share/muse/model-catalog/meta.json" <<'JSON'
{"rows":[
  {"model_id":"muse-current","visibility":"visible"},
  {"model_id":"muse-hidden","visibility":"hidden"},
  {"model_id":"muse-older","visibility":"visible"}
]}
JSON
# Set distinct log mtimes so list order does not depend on clock resolution.
TZ=UTC0 touch -t 202609240000 "$MUSE_HOME/.local/share/muse/sessions/2026/09/24/older-session/session.jsonl"
TZ=UTC0 touch -t 202609250000 "$MUSE_HOME/.local/share/muse/sessions/2026/09/25/newer-session/session.jsonl"
TZ=UTC0 touch -t 202609260000 "$MUSE_HOME/.local/share/muse/sessions/2026/09/25/newer-session/subagent/child-session/session.jsonl"
run_command env JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" "$ROOT/adapters/jamsession_codex" models
check "Codex models reads codex debug models" contains "$stdout_file" "codex-current - Codex Current - Workhorse. (efforts: low, high; default low)"
check "Codex models excludes hidden models" sh -c "! grep -Fq codex-hidden '$stdout_file'"
run_command env HOME="$MUSE_HOME" JAMSESSION_MUSE_BIN="$FAKE_BIN/muse" "$ROOT/adapters/jamsession_muse" models
check "Muse lists cached visible models" contains "$stdout_file" muse-current
check "Muse excludes hidden models" sh -c "! grep -Fq muse-hidden '$stdout_file'"
run_command env HOME="$MUSE_HOME" JAMSESSION_MUSE_BIN="$FAKE_BIN/muse" "$ROOT/adapters/jamsession_muse" list 1
check "Muse lists its newest local session" equals "$stdout_file" newer-session
check "Muse excludes child sessions" sh -c "! grep -Fq child-session '$stdout_file'"
run_command env HOME="$MUSE_HOME" JAMSESSION_MUSE_BIN="$FAKE_BIN/muse" "$ROOT/adapters/jamsession_muse" list 0
check "Muse rejects a zero list count" test "$status" -eq 2
run_command env JAMSESSION_MUSE_BIN="$FAKE_BIN/muse" "$ROOT/adapters/jamsession_muse" doctor
check "Muse doctor does not claim authentication was verified" contains "$stdout_file" "authentication: not checked"

WHICH_HOME="$TEMP_ROOT/which-home"
mkdir -p \
  "$WHICH_HOME/.codex/sessions/2026/09/19" \
  "$WHICH_HOME/.claude/projects/project" \
  "$WHICH_HOME/.cursor/chats/workspace/cursor-session" \
  "$WHICH_HOME/.grok/sessions/project/grok-session" \
  "$WHICH_HOME/.copilot/session-state/copilot-session" \
  "$WHICH_HOME/.local/share/devin/cli" \
  "$WHICH_HOME/.local/share/muse/sessions/2026/09/19/muse-session"
: >"$WHICH_HOME/.codex/sessions/2026/09/19/rollout-test-codex-session.jsonl"
: >"$WHICH_HOME/.claude/projects/project/claude-session.jsonl"
: >"$WHICH_HOME/.cursor/chats/workspace/cursor-session/store.db"
: >"$WHICH_HOME/.grok/sessions/project/grok-session/events.jsonl"
: >"$WHICH_HOME/.copilot/session-state/copilot-session/events.jsonl"
if command -v sqlite3 >/dev/null 2>&1; then
  sqlite3 "$WHICH_HOME/.local/share/devin/cli/sessions.db" <<'SQL'
CREATE TABLE sessions (id TEXT PRIMARY KEY, working_directory TEXT, last_activity_at INTEGER, title TEXT, main_chain_id INTEGER, hidden INTEGER DEFAULT 0);
CREATE TABLE message_nodes (session_id TEXT, node_id INTEGER, parent_node_id INTEGER, chat_message TEXT);
INSERT INTO sessions VALUES ('devin-session', '/tmp/work', 1, 'Test', 2, 0);
INSERT INTO message_nodes VALUES ('devin-session', 1, NULL, '{"role":"user","content":"hello"}');
INSERT INTO message_nodes VALUES ('devin-session', 2, 1, '{"role":"assistant","content":"hi"}');
SQL
else
  : >"$WHICH_HOME/.local/share/devin/cli/sessions.db"
fi
: >"$WHICH_HOME/.local/share/muse/sessions/2026/09/19/muse-session/session.jsonl"

run_command env HOME="$WHICH_HOME" "$ROOT/jamsession" which codex codex-session
check "Codex which resolves an exact transcript" contains "$stdout_file" "rollout-test-codex-session.jsonl"
run_command env HOME="$WHICH_HOME" "$ROOT/jamsession" which claude claude-session
check "Claude which resolves an exact transcript" contains "$stdout_file" "claude-session.jsonl"
run_command env HOME="$WHICH_HOME" "$ROOT/jamsession" which cursor cursor-session
check "Cursor which resolves its session store" contains "$stdout_file" "cursor-session/store.db"
check "Cursor which names its internal transcript limitation" contains "$stdout_file" "no stable raw transcript export"
run_command env HOME="$WHICH_HOME" "$ROOT/jamsession" which grok grok-session
check "Grok which recommends its native export" contains "$stdout_file" "grok export grok-session"
run_command env HOME="$WHICH_HOME" "$ROOT/jamsession" which copilot copilot-session
check "Copilot which resolves events JSONL" contains "$stdout_file" "copilot-session/events.jsonl"
run_command env HOME="$WHICH_HOME" "$ROOT/jamsession" which devin devin-session
check "Devin which resolves its SQLite store" contains "$stdout_file" ".local/share/devin/cli/sessions.db"
check "Devin which uses immutable mode without WAL sidecars" contains "$stdout_file" "immutable=1"
check "Devin which walks the live transcript chain" contains "$stdout_file" "WITH\\ RECURSIVE"
check "Devin which filters the requested session" contains "$stdout_file" "devin-session"
run_command env HOME="$WHICH_HOME" "$ROOT/jamsession" which devin
check "Devin which lists sessions from its SQLite store" contains "$stdout_file" "hidden\\ =\\ 0"
run_command env HOME="$WHICH_HOME" "$ROOT/jamsession" which muse muse-session
check "Muse which resolves session JSONL" contains "$stdout_file" "muse-session/session.jsonl"
check "Muse which recommends redacted native export" contains "$stdout_file" "muse export --session muse-session --redacted"
run_command env HOME="$WHICH_HOME" "$ROOT/jamsession" which devin "bad' OR 1=1"
check "which rejects unsafe session characters" test "$status" -eq 2
run_command env HOME="$WHICH_HOME" "$ROOT/jamsession" which devin -x
check "which rejects option-like session IDs" test "$status" -eq 2
if command -v sqlite3 >/dev/null 2>&1; then
  run_command env HOME="$WHICH_HOME" "$ROOT/jamsession" which devin missing-session
  check "Devin which rejects an unknown session" test "$status" -eq 2
fi

mkdir -p "$WHICH_HOME/.local/share/devin/cli/session_locks"
printf '%s\n' "$$" >"$WHICH_HOME/.local/share/devin/cli/session_locks/locked-session.lock"
rm -f "$LOG"
run_command env HOME="$WHICH_HOME" FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$DEVIN_STATE" \
  JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/adapters/jamsession_devin" run locked-session default default edit prompt
check "Devin rejects a resume held by a live process" test "$status" -eq 2
check "locked Devin guidance points to which" contains "$stderr_file" "jamsession which devin locked-session"
check "locked Devin resume does not invoke the provider" test ! -e "$LOG"

printf '%s\n' 99999999 >"$WHICH_HOME/.local/share/devin/cli/session_locks/stale-session.lock"
run_command env HOME="$WHICH_HOME" FAKE_LOG="$LOG" FAKE_DEVIN_STATE="$DEVIN_STATE" \
  JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/adapters/jamsession_devin" run stale-session default default edit prompt
check "Devin leaves stale-lock handling to the provider" contains "$LOG" "--resume stale-session"

run_command env FAKE_LOG="$LOG" JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" \
  "$ROOT/adapters/jamsession_codex" doctor
check "Codex doctor checks native authentication" contains "$stdout_file" CODEX_AUTH_OK

run_command env JAMSESSION_CODEX_BIN="$FAKE_BIN/codex" \
  "$ROOT/adapters/jamsession_codex" usage
check "unsupported operations return the standard status" test "$status" -eq 3
check "unsupported operations explain the limitation" contains "$stderr_file" "not available from this provider CLI"

run_command env FAKE_LOG="$LOG" JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
  "$ROOT/adapters/jamsession_claude" doctor
check "Claude doctor checks native authentication" contains "$stdout_file" "authentication: ready"

run_command env FAKE_LOG="$LOG" FAKE_EXIT=17 JAMSESSION_CLAUDE_BIN="$FAKE_BIN/claude" \
  "$ROOT/adapters/jamsession_claude" run saved-session default default edit prompt
check "provider exit status is preserved" test "$status" -eq 17
check "resumed session ID is preserved" contains "$stderr_file" "session: saved-session"

INIT_HOME="$TEMP_ROOT/init-home"
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run agy new gemini-3.8-flash xhigh edit prompt
check "Antigravity returns the response" equals "$stdout_file" AGY_RESULT
check "Antigravity reports the native ID from its own launch" contains "$stderr_file" 'session: agy-session'
check "Antigravity prints native cumulative token usage" contains "$stderr_file" 'session-size: 12345 tokens'
check "Antigravity maps xhigh to high loudly" contains "$stderr_file" 'using high instead of xhigh'
check "Antigravity selects the effort-qualified Gemini model" contains "$LOG" 'gemini-3.8-flash-high'
check "Antigravity edit is explicitly unattended" contains "$LOG" '--dangerously-skip-permissions'
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run gemini agy-session gemini-3.8-flash-high medium edit prompt
check "Gemini provider alias resumes the exact session" contains "$LOG" 'agy-session'
check "Antigravity replaces the model effort suffix" contains "$LOG" 'gemini-3.8-flash-medium'
check "Antigravity never doubles effort suffixes" sh -c "! grep -Fq 'high-medium' '$LOG'"
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run agy new flash low edit prompt
check "Antigravity flash shorthand selects low variant" contains "$LOG" 'gemini-3.8-flash-low'
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run agy new default default edit prompt
check "Antigravity default is Neon medium" contains "$LOG" 'gemini-4-neon-medium'
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run agy new flash max edit prompt
check "Antigravity max on Flash falls back to high" contains "$LOG" 'gemini-3.8-flash-high'
check "Antigravity max downgrade warns" contains "$stderr_file" 'using high instead of max'
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run agy new gemini-4-neon xhigh edit prompt
check "Antigravity uses the catalog xhigh variant" contains "$LOG" 'gemini-4-neon-xhigh'
check "Antigravity xhigh with a catalog variant does not warn" sh -c "! grep -Fq 'warning' '$stderr_file'"
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run agy new gemini-4-neon max edit prompt
check "Antigravity max maps to the catalog xhigh variant" contains "$LOG" 'gemini-4-neon-xhigh'
check "Antigravity max to xhigh warns" contains "$stderr_file" 'using xhigh instead of max'
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run agy new gemini-4-neon-high high edit prompt
check "Antigravity accepts an effort-qualified ID as given" test "$status" -eq 0
check "Antigravity keeps an effort-qualified ID" contains "$LOG" 'gemini-4-neon-high'
check "Antigravity never doubles a matching suffix" sh -c "! grep -Fq 'high-high' '$LOG'"
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run agy new gemini-4-neon-xhigh high edit prompt
check "Antigravity replaces an xhigh suffix" contains "$LOG" 'gemini-4-neon-high'
check "Antigravity never appends to an xhigh suffix" sh -c "! grep -Fq 'xhigh-high' '$LOG'"
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run agy new gemini-pro-orchestrator-neon high edit prompt
check "Antigravity uses exact non-variant catalog IDs as given" contains "$LOG" 'gemini-pro-orchestrator-neon'
check "Antigravity does not append effort to exact catalog IDs" sh -c "! grep -Fq 'orchestrator-neon-high' '$LOG'"
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run agy new gpt-oss-120b-medium high edit prompt
check "Antigravity keeps an exact ID when its effort variant is missing" contains "$LOG" 'gpt-oss-120b-medium'
rm -f "$LOG"
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run agy new gemini high read prompt
check "Antigravity accepts prompt-only read" test "$status" -eq 0
check "Antigravity passes the no-edits instruction" contains "$LOG" "Do not modify, create, delete"
check "Antigravity warns no edits cannot be guaranteed" contains "$stderr_file" "Antigravity cannot guarantee no edits; the agent has been instructed not to make edits"
check "Antigravity read does not skip permissions" sh -c "! grep -Fq -- '--dangerously-skip-permissions' '$LOG'"
rm -f "$LOG"
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run agy new nonexistent high edit prompt
check "Antigravity validates against the live model catalog" test "$status" -eq 2
check "Antigravity rejected model prints available models" contains "$stderr_file" 'Available Antigravity models:'
check "Antigravity rejected model never starts a turn" test ! -e "$LOG"
run_command env FAKE_LOG="$LOG" FAKE_AGY_NO_SESSION=1 JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run agy new gemini medium edit prompt
check "Antigravity success without a resumable ID is a failure" test "$status" -ne 0
run_command env FAKE_LOG="$LOG" FAKE_AGY_STATUS=WAITING JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run agy new gemini high edit prompt
check "Antigravity waiting is not treated as completed work" test "$status" -ne 0
run_command env FAKE_LOG="$LOG" FAKE_EXIT=17 JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" run agy agy-session gemini medium edit prompt
check "Antigravity preserves provider failure status" test "$status" -eq 17
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" message agy agy-session question
check "Antigravity does not pretend to queue messages" test "$status" -eq 3
run_command env FAKE_LOG="$LOG" JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" message agy agy-session question --resume-with gemini high edit
check "Antigravity supports explicit message resume fallback" equals "$stdout_file" AGY_RESULT
check "Antigravity names the exited-owner requirement" contains "$stderr_file" 'target must have no owning process'
run_command env FAKE_LOG="$LOG" FAKE_AGY_AUTH_ERROR=1 JAMSESSION_ANTIGRAVITY_BIN="$FAKE_BIN/agy" "$ROOT/jamsession" doctor agy
check "Antigravity failed authentication is not ready" test "$status" -ne 0

AGY_HOME="$TEMP_ROOT/agy-home"
mkdir -p "$AGY_HOME/.gemini/antigravity-cli/conversations"
: >"$AGY_HOME/.gemini/antigravity-cli/conversations/agy-session.db"
run_command env HOME="$AGY_HOME" "$ROOT/jamsession" list agy 1
check "Antigravity lists local conversation IDs without an index dependency" equals "$stdout_file" agy-session
run_command env HOME="$AGY_HOME" "$ROOT/jamsession" which gemini agy-session
check "Antigravity which locates the native SQLite store" contains "$stdout_file" 'conversations/agy-session.db'
check "Antigravity which does not claim binary payloads are text" contains "$stdout_file" 'internal binary step payloads'
check "Antigravity which keeps inspection read-only" contains "$stdout_file" 'immutable=1'
if command -v sqlite3 >/dev/null 2>&1; then
  sqlite3 "$AGY_HOME/.gemini/antigravity-cli/conversation_summaries.db" <<'SQL'
CREATE TABLE conversation_summaries (conversation_id TEXT, workspace_uris TEXT, parent_conversation_id TEXT, last_modified_time INTEGER);
INSERT INTO conversation_summaries VALUES ('scoped-session', '/tmp/Jamon''s_100%project', '', 1);
INSERT INTO conversation_summaries VALUES ('other-session', '/elsewhere', '', 2);
INSERT INTO conversation_summaries VALUES ('child-session', '/tmp/Jamon''s_100%project', 'scoped-session', 3);
SQL
  run_command env HOME="$AGY_HOME" JAMSESSION_CWD="/tmp/Jamon's_100%project" "$ROOT/jamsession" list agy 1
  check "Antigravity session index safely scopes quote and wildcard paths" equals "$stdout_file" scoped-session
fi
run_command env HOME="$TEMP_ROOT/user" JAMSESSION_HOME="$INIT_HOME" JAMSESSION_CONFIG="$INIT_HOME/jamsession.conf" \
  PATH="$FAKE_BIN:/usr/bin:/bin" "$ROOT/jamsession" init
check "init creates shell configuration" test -f "$INIT_HOME/jamsession.conf"
check "init records discovered Codex path" contains "$INIT_HOME/jamsession.conf" JAMSESSION_CODEX_BIN
check "init records discovered Muse path" contains "$INIT_HOME/jamsession.conf" JAMSESSION_MUSE_BIN
check "init records discovered agy path" contains "$INIT_HOME/jamsession.conf" JAMSESSION_ANTIGRAVITY_BIN
before="$(cat "$INIT_HOME/jamsession.conf")"
run_command env HOME="$TEMP_ROOT/user" JAMSESSION_HOME="$INIT_HOME" JAMSESSION_CONFIG="$INIT_HOME/jamsession.conf" \
  PATH="$FAKE_BIN:/usr/bin:/bin" "$ROOT/jamsession" init
check "init is idempotent" test "$(cat "$INIT_HOME/jamsession.conf")" = "$before"

INSTALL_HOME="$TEMP_ROOT/install-user"
mkdir -p "$INSTALL_HOME/.agents/jamsession/adapters"
printf '%s\n' custom >"$INSTALL_HOME/.agents/jamsession/adapters/jamsession_custom"
chmod 755 "$INSTALL_HOME/.agents/jamsession/adapters/jamsession_custom"
run_command env HOME="$INSTALL_HOME" JAMSESSION_SOURCE_URL="file://$ROOT" sh "$ROOT/install.sh"
check "installer installs the command" test -x "$INSTALL_HOME/.agents/jamsession/bin/jamsession"
check "installer installs Devin's adapter" test -x "$INSTALL_HOME/.agents/jamsession/adapters/jamsession_devin"
check "installer installs Muse's adapter" test -x "$INSTALL_HOME/.agents/jamsession/adapters/jamsession_muse"
check "installer installs Antigravity's adapter" test -x "$INSTALL_HOME/.agents/jamsession/adapters/jamsession_antigravity"
check "installer includes Codex's native control helper" test -f "$INSTALL_HOME/.agents/jamsession/adapters/_jamsession_codex_control.py"
check "installer includes the Claude shell guard" cmp -s "$ROOT/adapters/_jamsession_claude_shell.sh" "$INSTALL_HOME/.agents/jamsession/adapters/_jamsession_claude_shell.sh"
check "nothing can append to the installed Claude shell guard" test -z "$(find "$INSTALL_HOME/.agents/jamsession/adapters/_jamsession_claude_shell.sh" -perm -200)"
check "installer includes the shared stream helper" cmp -s "$ROOT/adapters/_jamsession_stream.py" "$INSTALL_HOME/.agents/jamsession/adapters/_jamsession_stream.py"
check "installer links the command" test -L "$INSTALL_HOME/.local/bin/jamsession"
check "installer installs the accounts helper" test -x "$INSTALL_HOME/.agents/jamsession/bin/jamsession_accounts.py"
check "installer ships the accounts example" contains "$INSTALL_HOME/.agents/jamsession/accounts.toml.example" CLAUDE_CONFIG_DIR
check "installer does not create accounts.toml" test ! -e "$INSTALL_HOME/.agents/jamsession/accounts.toml"
check "installer does not create session-accounts.json" test ! -e "$INSTALL_HOME/.agents/jamsession/session-accounts.json"
run_command env HOME="$INSTALL_HOME" JAMSESSION_USAGE_FIXTURE_DIR="$USAGE_FIXTURES" \
  "$INSTALL_HOME/.local/bin/jamsession" usage codex --json
check "the installed symlink finds its usage helper" contains "$stdout_file" '"agent":"codex"'
check "installer preserves unknown adapters" equals "$INSTALL_HOME/.agents/jamsession/adapters/jamsession_custom" custom
check "installer installs the summon-agent skill" test -f "$INSTALL_HOME/.agents/skills/jamsession-summon-agent/SKILL.md"
check "installer installs summon-agent metadata" test -f "$INSTALL_HOME/.agents/skills/jamsession-summon-agent/agents/openai.yaml"
check "installer installs the agent-usage skill" test -f "$INSTALL_HOME/.agents/skills/jamsession-get-agent-usage/SKILL.md"
check "installer installs agent-usage metadata" test -f "$INSTALL_HOME/.agents/skills/jamsession-get-agent-usage/agents/openai.yaml"
INSTALLED_READER=22222222-bbbb-4bbb-8bbb-000000000001
mkdir -p "$INSTALL_HOME/.claude/projects/-installed"
printf '{"sessionId":"%s"}\n' "$INSTALLED_READER" >"$INSTALL_HOME/.claude/projects/-installed/$INSTALLED_READER.jsonl"
run_command env HOME="$INSTALL_HOME" "$INSTALL_HOME/.local/bin/jamsession" inbox installed-reader write installed-sender 'label note'
check "the installed CLI refuses a label recipient" test "$status" -eq 2
run_command env HOME="$INSTALL_HOME" JAMSESSION_CWD="$INBOX_PROJECT" \
  "$INSTALL_HOME/.local/bin/jamsession" inbox "$INSTALLED_READER" write installed-sender 'installed inbox note'
check "the installed CLI writes to the per-user inbox" test "$status" -eq 0
run_command env HOME="$INSTALL_HOME" \
  "$INSTALL_HOME/.local/bin/jamsession" inbox "$INSTALLED_READER" read
check "the installed CLI drains attributed inbox notes" contains "$stdout_file" 'From: installed-sender'

run_command env HOME="$INSTALL_HOME" JAMSESSION_HOME="$INSTALL_HOME/.agents/jamsession" \
  JAMSESSION_SKILL_DIR="$INSTALL_HOME/.agents/skills" JAMSESSION_SOURCE_URL="file://$ROOT" \
  "$ROOT/jamsession" skills install jamsession-work-over-ssh
check "optional skill installs on request" test -f "$INSTALL_HOME/.agents/skills/jamsession-work-over-ssh/SKILL.md"
check "optional skill installs its metadata" test -f "$INSTALL_HOME/.agents/skills/jamsession-work-over-ssh/agents/openai.yaml"

run_command env HOME="$INSTALL_HOME" JAMSESSION_HOME="$INSTALL_HOME/.agents/jamsession" \
  JAMSESSION_SKILL_DIR="$INSTALL_HOME/.agents/skills" "$ROOT/jamsession" skills
check "skills lists installed state" contains "$stdout_file" "jamsession-work-over-ssh"

run_command env HOME="$INSTALL_HOME" JAMSESSION_HOME="$INSTALL_HOME/.agents/jamsession" \
  JAMSESSION_SKILL_DIR="$INSTALL_HOME/.agents/skills" JAMSESSION_SOURCE_URL="file://$ROOT" \
  "$ROOT/jamsession" skills install jamsession-model-recommendations
check "model-recommendations skill installs on request" test -f "$INSTALL_HOME/.agents/skills/jamsession-model-recommendations/SKILL.md"
check "model recommendations install the current source bytes" cmp -s "$ROOT/skills/jamsession-model-recommendations/SKILL.md" "$INSTALL_HOME/.agents/skills/jamsession-model-recommendations/SKILL.md"

run_command env HOME="$INSTALL_HOME" JAMSESSION_HOME="$INSTALL_HOME/.agents/jamsession" \
  JAMSESSION_SKILL_DIR="$INSTALL_HOME/.agents/skills" JAMSESSION_SOURCE_URL="file://$ROOT" \
  "$ROOT/jamsession" skills install jamsession-use-agent-worksheet
check "agent-worksheet skill installs on request" test -f "$INSTALL_HOME/.agents/skills/jamsession-use-agent-worksheet/SKILL.md"
check "agent-worksheet skill installs its metadata" test -f "$INSTALL_HOME/.agents/skills/jamsession-use-agent-worksheet/agents/openai.yaml"

run_command env HOME="$INSTALL_HOME" JAMSESSION_HOME="$INSTALL_HOME/.agents/jamsession" \
  JAMSESSION_SKILL_DIR="$INSTALL_HOME/.agents/skills" JAMSESSION_SOURCE_URL="file://$ROOT" \
  "$ROOT/jamsession" skills install jamsession-peasant-mob
check "Peasant Mob installs through the normal skill command" test "$status" -eq 0
check "Peasant Mob installed instructions match source" cmp -s "$ROOT/skills/jamsession-peasant-mob/SKILL.md" "$INSTALL_HOME/.agents/skills/jamsession-peasant-mob/SKILL.md"
check "Peasant Mob installed UI metadata matches source" cmp -s "$ROOT/skills/jamsession-peasant-mob/agents/openai.yaml" "$INSTALL_HOME/.agents/skills/jamsession-peasant-mob/agents/openai.yaml"
run_command env HOME="$INSTALL_HOME" JAMSESSION_HOME="$INSTALL_HOME/.agents/jamsession" \
  JAMSESSION_SKILL_DIR="$INSTALL_HOME/.agents/skills" "$ROOT/jamsession" skills
check "Peasant Mob is discoverable as an installed bundled skill" contains "$stdout_file" jamsession-peasant-mob

# --- Skill resource bundles: isolated local downloads, no provider calls ---
RESOURCE_SOURCE="$TEMP_ROOT/resource-source"
RESOURCE_SKILL=jamsession-work-over-ssh
RESOURCE_PACKAGE="$RESOURCE_SOURCE/skills/$RESOURCE_SKILL"
RESOURCE_TARGET="$INSTALL_HOME/.agents/skills/$RESOURCE_SKILL"
mkdir -p "$RESOURCE_SOURCE"
cp "$ROOT/jamsession" "$ROOT/models.toml" "$ROOT/groups.toml" "$ROOT/accounts.toml.example" "$RESOURCE_SOURCE/"
cp -R "$ROOT/adapters" "$ROOT/usage" "$ROOT/skills" "$RESOURCE_SOURCE/"
mkdir -p "$RESOURCE_PACKAGE/references" "$RESOURCE_PACKAGE/assets"
printf '%s\n' references/guide.md assets/template.json >"$RESOURCE_PACKAGE/resources.txt"
printf '%s\n' 'resource v1' >"$RESOURCE_PACKAGE/references/guide.md"
printf '%s\n' '{"template":1}' >"$RESOURCE_PACKAGE/assets/template.json"
resource_install() {
  env HOME="$INSTALL_HOME" JAMSESSION_HOME="$INSTALL_HOME/.agents/jamsession" \
    JAMSESSION_SKILL_DIR="$INSTALL_HOME/.agents/skills" JAMSESSION_SOURCE_URL="file://$RESOURCE_SOURCE" \
    "$ROOT/jamsession" skills install "$RESOURCE_SKILL"
}
run_command resource_install
check "skill install stages resource bundle" test "$status" -eq 0
check "skill install copies references" equals "$RESOURCE_TARGET/references/guide.md" 'resource v1'
check "skill install copies assets" equals "$RESOURCE_TARGET/assets/template.json" '{"template":1}'
check "skill install records resource manifest" cmp -s "$RESOURCE_PACKAGE/resources.txt" "$RESOURCE_TARGET/resources.txt"
printf '%s\n' 'resource v2' >"$RESOURCE_PACKAGE/references/guide.md"
run_command resource_install
check "skill reinstall refreshes resources" equals "$RESOURCE_TARGET/references/guide.md" 'resource v2'
printf '%s\n' 'resource v3' >"$RESOURCE_PACKAGE/references/guide.md"
run_command env HOME="$INSTALL_HOME" JAMSESSION_SOURCE_URL="file://$RESOURCE_SOURCE" sh "$ROOT/install.sh"
check "standalone installer refreshes installed optional resources" equals "$RESOURCE_TARGET/references/guide.md" 'resource v3'
printf '%s\n' 'resource v4' >"$RESOURCE_PACKAGE/references/guide.md"
run_command env HOME="$INSTALL_HOME" JAMSESSION_HOME="$INSTALL_HOME/.agents/jamsession" \
  JAMSESSION_SOURCE_URL="file://$RESOURCE_SOURCE" JAMSESSION_INSTALL_URL="file://$ROOT/install.sh" \
  "$ROOT/jamsession" update
check "CLI update refreshes installed skill resources" equals "$RESOURCE_TARGET/references/guide.md" 'resource v4'
printf '%s\n' 'resource v3' >"$RESOURCE_PACKAGE/references/guide.md"
run_command resource_install
mkdir -p "$INSTALL_HOME/.agents/skills/custom-skill"
printf '%s\n' custom >"$INSTALL_HOME/.agents/skills/custom-skill/SKILL.md"
cp "$RESOURCE_TARGET/SKILL.md" "$TEMP_ROOT/resource-old-skill"
cp "$INSTALL_HOME/.agents/jamsession/bin/jamsession" "$TEMP_ROOT/resource-old-cli"
# Different source bytes make preservation assertions capable of detecting replacement.
printf '%s\n' '# newer source marker' >>"$RESOURCE_SOURCE/jamsession"
printf '%s\n' 'Newer skill source marker.' >>"$RESOURCE_PACKAGE/SKILL.md"
for unsafe in '../escape.md' '/absolute.md' 'references/../escape.md' 'references//bad.md' 'references/./bad.md' 'assets/' ''; do
  printf '%s\n' "$unsafe" >"$RESOURCE_PACKAGE/resources.txt"
  run_command resource_install
  check "skill install rejects unsafe manifest [$unsafe]" test "$status" -ne 0
  check "unsafe manifest preserves old skill [$unsafe]" cmp -s "$TEMP_ROOT/resource-old-skill" "$RESOURCE_TARGET/SKILL.md"
  check "unsafe manifest preserves old resource [$unsafe]" equals "$RESOURCE_TARGET/references/guide.md" 'resource v3'
done
printf '%s\n' '../escape.md' >"$RESOURCE_PACKAGE/resources.txt"
run_command env HOME="$INSTALL_HOME" JAMSESSION_SOURCE_URL="file://$RESOURCE_SOURCE" sh "$ROOT/install.sh"
check "installer rejects unsafe resource manifest" test "$status" -ne 0
check "unsafe installer bundle preserves prior CLI" cmp -s "$TEMP_ROOT/resource-old-cli" "$INSTALL_HOME/.agents/jamsession/bin/jamsession"
printf '%s\n' references/guide.md assets/missing.json >"$RESOURCE_PACKAGE/resources.txt"
printf '%s\n' 'must not replace old resource' >"$RESOURCE_PACKAGE/references/guide.md"
run_command resource_install
check "missing required resource fails skill installation" test "$status" -ne 0
check "missing resource preserves prior resource" equals "$RESOURCE_TARGET/references/guide.md" 'resource v3'
run_command env HOME="$INSTALL_HOME" JAMSESSION_SOURCE_URL="file://$RESOURCE_SOURCE" sh "$ROOT/install.sh"
check "missing required resource fails entire installer staging" test "$status" -ne 0
check "missing installer resource preserves prior CLI" cmp -s "$TEMP_ROOT/resource-old-cli" "$INSTALL_HOME/.agents/jamsession/bin/jamsession"
check "missing installer resource preserves prior guide" equals "$RESOURCE_TARGET/references/guide.md" 'resource v3'
check "missing installer resource preserves prior skill" cmp -s "$TEMP_ROOT/resource-old-skill" "$RESOURCE_TARGET/SKILL.md"
printf '%s\n' references/guide.md >"$RESOURCE_PACKAGE/resources.txt"
rm "$RESOURCE_PACKAGE/references/guide.md"
ln -s "$TEMP_ROOT/resource-old-skill" "$RESOURCE_PACKAGE/references/guide.md"
run_command resource_install
check "local resource source symlink is rejected" test "$status" -ne 0
rm "$RESOURCE_PACKAGE/references/guide.md"
printf '%s\n' safe >"$RESOURCE_PACKAGE/references/guide.md"
mv "$RESOURCE_TARGET/references" "$RESOURCE_TARGET/references-held"
ln -s "$RESOURCE_TARGET/references-held" "$RESOURCE_TARGET/references"
run_command resource_install
check "resource destination directory symlink is rejected" test "$status" -ne 0
check "destination symlink target remains unchanged" equals "$RESOURCE_TARGET/references-held/guide.md" 'resource v3'
run_command env HOME="$INSTALL_HOME" JAMSESSION_SOURCE_URL="file://$RESOURCE_SOURCE" sh "$ROOT/install.sh"
check "installer rejects destination resource symlink before replacement" test "$status" -ne 0
check "destination symlink rejection preserves installed CLI" cmp -s "$TEMP_ROOT/resource-old-cli" "$INSTALL_HOME/.agents/jamsession/bin/jamsession"
rm "$RESOURCE_TARGET/references"
mv "$RESOURCE_TARGET/references-held" "$RESOURCE_TARGET/references"
# Non-directory parents must fail during staging, before changing the old skill.
mv "$RESOURCE_TARGET/references" "$RESOURCE_TARGET/references-held"
printf '%s\n' not-a-directory >"$RESOURCE_TARGET/references"
run_command resource_install
check "CLI rejects non-directory resource parent during staging" test "$status" -ne 0
check "bad resource parent preserves old skill" cmp -s "$TEMP_ROOT/resource-old-skill" "$RESOURCE_TARGET/SKILL.md"
run_command env HOME="$INSTALL_HOME" JAMSESSION_SOURCE_URL="file://$RESOURCE_SOURCE" sh "$ROOT/install.sh"
check "installer rejects non-directory resource parent" test "$status" -ne 0
check "bad resource parent preserves installed CLI" cmp -s "$TEMP_ROOT/resource-old-cli" "$INSTALL_HOME/.agents/jamsession/bin/jamsession"
rm "$RESOURCE_TARGET/references"
mv "$RESOURCE_TARGET/references-held" "$RESOURCE_TARGET/references"

# Commit-time filesystem errors must return failure, never print success.
RESOURCE_FAIL_BIN="$TEMP_ROOT/resource-fail-bin"
mkdir -p "$RESOURCE_FAIL_BIN"
for failing_command in mkdir chmod mv; do
  if [ "$failing_command" = mkdir ]; then
    cat >"$RESOURCE_FAIL_BIN/mkdir" <<'SH'
#!/bin/sh
case "$*" in *'/skills/jamsession-work-over-ssh/agents'*) exit 17 ;; esac
exec /bin/mkdir "$@"
SH
  else
    printf '#!/bin/sh\nexit 17\n' >"$RESOURCE_FAIL_BIN/$failing_command"
  fi
  chmod 755 "$RESOURCE_FAIL_BIN/$failing_command"
  PATH="$RESOURCE_FAIL_BIN:$PATH" run_command resource_install
  check "CLI reports $failing_command installation failure" test "$status" -ne 0
  check "CLI does not claim success after $failing_command failure" sh -c '! grep -q "^Installed " "$1"' sh "$stdout_file"
  check "$failing_command failure before replacement preserves old skill" cmp -s "$TEMP_ROOT/resource-old-skill" "$RESOURCE_TARGET/SKILL.md"
  rm "$RESOURCE_FAIL_BIN/$failing_command"
done

rm "$RESOURCE_PACKAGE/resources.txt"
run_command resource_install
check "legacy package without manifest still installs" test "$status" -eq 0
check "legacy reinstall leaves unrelated package files alone" equals "$RESOURCE_TARGET/references/guide.md" 'resource v3'
check "resource installs preserve custom skills" equals "$INSTALL_HOME/.agents/skills/custom-skill/SKILL.md" custom

# Install the real kit and verify its resource manifest matches its local links.
COMPARISON_SKILL=jamsession-run-agent-comparison
COMPARISON_SOURCE="$ROOT/skills/$COMPARISON_SKILL"
COMPARISON_ROOT="$TEMP_ROOT/comparison-skills"
COMPARISON_LINK="$TEMP_ROOT/comparison-skills-link"
mkdir -p "$COMPARISON_ROOT"
ln -s "$COMPARISON_ROOT" "$COMPARISON_LINK"
run_command env HOME="$INSTALL_HOME" JAMSESSION_SKILL_DIR="$COMPARISON_LINK" JAMSESSION_SOURCE_URL="file://$ROOT" \
  "$ROOT/jamsession" skills install "$COMPARISON_SKILL"
check "CLI installs actual comparison kit through symlinked skills root" test "$status" -eq 0
check "actual comparison resources match links and installed bytes" python3 - "$COMPARISON_SOURCE" "$COMPARISON_ROOT/$COMPARISON_SKILL" <<'PY'
from pathlib import Path
import re, sys
source, installed = map(Path, sys.argv[1:])
manifest = source.joinpath('resources.txt').read_text().splitlines()
links = re.findall(r'\]\((?:\./)?((?:references|assets)/[^)#\s]+)(?:#[^)]*)?\)', source.joinpath('SKILL.md').read_text())
assert len(manifest) == len(set(manifest))
assert set(links) == set(manifest), (links, manifest)
actual = {str(p.relative_to(source)) for folder in ('references', 'assets') for p in source.joinpath(folder).rglob('*') if p.is_file()}
assert actual == set(manifest), (actual, manifest)
for name in ['SKILL.md'] + [p for p in manifest if p.endswith('.md')]:
    for link in re.findall(r'\]\(([^)]+)\)', source.joinpath(name).read_text()):
        if '://' in link or link.startswith(('#', 'mailto:')):
            continue
        target = source.joinpath(name).parent.joinpath(link.split('#')[0]).resolve()
        assert target.is_relative_to(source.resolve()) and target.is_file(), (name, link)
for name in ['SKILL.md', 'agents/openai.yaml', 'resources.txt'] + manifest:
    assert source.joinpath(name).read_bytes() == installed.joinpath(name).read_bytes(), name
PY
printf '%s\n' stale >"$COMPARISON_ROOT/$COMPARISON_SKILL/assets/coordinator-prompt.md"
run_command env HOME="$INSTALL_HOME" JAMSESSION_SKILL_DIR="$COMPARISON_LINK" JAMSESSION_SOURCE_URL="file://$ROOT" sh "$ROOT/install.sh"
check "installer refreshes comparison kit through symlinked skills root" test "$status" -eq 0
check "installer restores actual comparison asset" cmp -s "$COMPARISON_SOURCE/assets/coordinator-prompt.md" "$COMPARISON_ROOT/$COMPARISON_SKILL/assets/coordinator-prompt.md"
mv "$COMPARISON_ROOT/$COMPARISON_SKILL" "$COMPARISON_ROOT/held-package"
ln -s "$COMPARISON_ROOT/held-package" "$COMPARISON_ROOT/$COMPARISON_SKILL"
run_command env HOME="$INSTALL_HOME" JAMSESSION_SKILL_DIR="$COMPARISON_LINK" JAMSESSION_SOURCE_URL="file://$ROOT" \
  "$ROOT/jamsession" skills install "$COMPARISON_SKILL"
check "individual package symlink remains rejected" test "$status" -ne 0
rm "$COMPARISON_ROOT/$COMPARISON_SKILL"
mv "$COMPARISON_ROOT/held-package" "$COMPARISON_ROOT/$COMPARISON_SKILL"
# Losing the manifest of a resource-linked skill must not turn it into a legacy package.
cp -R "$COMPARISON_SOURCE" "$RESOURCE_SOURCE/skills/kit-without-manifest"
rm "$RESOURCE_SOURCE/skills/kit-without-manifest/resources.txt"
mv "$RESOURCE_SOURCE/skills/$COMPARISON_SKILL" "$RESOURCE_SOURCE/skills/kit-original"
mv "$RESOURCE_SOURCE/skills/kit-without-manifest" "$RESOURCE_SOURCE/skills/$COMPARISON_SKILL"
printf '%s\n' '# newer source marker' >>"$RESOURCE_SOURCE/skills/$COMPARISON_SKILL/SKILL.md"
run_command env HOME="$INSTALL_HOME" JAMSESSION_SKILL_DIR="$COMPARISON_LINK" JAMSESSION_SOURCE_URL="file://$RESOURCE_SOURCE" \
  "$ROOT/jamsession" skills install "$COMPARISON_SKILL"
check "resource-linked skill rejects missing manifest" test "$status" -ne 0
check "missing linked manifest preserves old skill" cmp -s "$COMPARISON_SOURCE/SKILL.md" "$COMPARISON_ROOT/$COMPARISON_SKILL/SKILL.md"
run_command env HOME="$INSTALL_HOME" JAMSESSION_SKILL_DIR="$COMPARISON_LINK" JAMSESSION_SOURCE_URL="file://$RESOURCE_SOURCE" sh "$ROOT/install.sh"
check "installer rejects missing manifest for linked resources" test "$status" -ne 0
check "missing linked manifest preserves old bundle" cmp -s "$COMPARISON_SOURCE/SKILL.md" "$COMPARISON_ROOT/$COMPARISON_SKILL/SKILL.md"

# Simulate an HTTP404 specifically for the manifest while other fetches succeed.
cat >"$RESOURCE_FAIL_BIN/curl" <<'SH'
#!/bin/sh
case "$*" in */resources.txt*) printf 404; exit 22 ;; esac
exec /usr/bin/curl "$@"
SH
chmod 755 "$RESOURCE_FAIL_BIN/curl"
run_command env PATH="$RESOURCE_FAIL_BIN:$PATH" HOME="$INSTALL_HOME" JAMSESSION_SKILL_DIR="$COMPARISON_LINK" JAMSESSION_SOURCE_URL="file://$ROOT" \
  "$ROOT/jamsession" skills install "$COMPARISON_SKILL"
check "HTTP404 cannot silently omit a linked resource kit" test "$status" -ne 0
check "HTTP404 linked manifest preserves old skill" cmp -s "$COMPARISON_SOURCE/SKILL.md" "$COMPARISON_ROOT/$COMPARISON_SKILL/SKILL.md"
rm "$RESOURCE_FAIL_BIN/curl"

# --- Second run: recognized files refresh, everything else survives ---
INSTALLED="$INSTALL_HOME/.agents/jamsession"
INSTALLED_SKILLS="$INSTALL_HOME/.agents/skills"
mkdir -p "$INSTALLED_SKILLS/jamsession-agent-worker-task" "$INSTALLED_SKILLS/jamsession-run-remote-agents"
printf '%s\n' old >"$INSTALLED_SKILLS/jamsession-agent-worker-task/SKILL.md"
printf '%s\n' old >"$INSTALLED_SKILLS/jamsession-run-remote-agents/SKILL.md"
printf '%s\n' stale >"$INSTALLED/bin/jamsession"
printf '%s\n' stale >"$INSTALLED/adapters/jamsession_codex"
printf '%s\n' stale >"$INSTALLED/adapters/_jamsession_adapter_common"
printf '%s\n' stale >"$INSTALLED_SKILLS/jamsession-summon-agent/SKILL.md"
printf '%s\n' stale >"$INSTALLED_SKILLS/jamsession-summon-agent/agents/openai.yaml"
printf '%s\n' stale >"$INSTALLED_SKILLS/jamsession-get-agent-usage/SKILL.md"
printf '%s\n' stale >"$INSTALLED_SKILLS/jamsession-work-over-ssh/SKILL.md"
printf '%s\n' stale >"$INSTALLED_SKILLS/jamsession-use-agent-worksheet/SKILL.md"
printf '%s\n' stale >"$INSTALLED_SKILLS/jamsession-use-agent-worksheet/agents/openai.yaml"
printf '%s\n' 'JAMSESSION_CUSTOM_SETTING=kept' >>"$INSTALLED/jamsession.conf"
printf '%s\n' 'user-accounts = true' >"$INSTALLED/accounts.toml"

run_command env HOME="$INSTALL_HOME" JAMSESSION_SOURCE_URL="file://$ROOT" sh "$ROOT/install.sh"
check "a second install succeeds" test "$status" -eq 0
check "second install refreshes the command" contains "$INSTALLED/bin/jamsession" JAMSESSION_VERSION
check "second install refreshes a bundled adapter" contains "$INSTALLED/adapters/jamsession_codex" jamsession_validate_run
check "second install refreshes the adapter helper" contains "$INSTALLED/adapters/_jamsession_adapter_common" jamsession_adapter_setup
check "second install refreshes the default skill" contains "$INSTALLED_SKILLS/jamsession-summon-agent/SKILL.md" "name: jamsession-summon-agent"
check "second install refreshes default skill metadata" contains "$INSTALLED_SKILLS/jamsession-summon-agent/agents/openai.yaml" "interface:"
check "second install refreshes the default usage skill" contains "$INSTALLED_SKILLS/jamsession-get-agent-usage/SKILL.md" "name: jamsession-get-agent-usage"
check "second install migrates the worker skill name" test -f "$INSTALLED_SKILLS/jamsession-individual-worker-workflow/SKILL.md"
check "second install removes the retired worker identifier" test ! -e "$INSTALLED_SKILLS/jamsession-agent-worker-task"
check "second install migrates the remote-agent skill name" test -f "$INSTALLED_SKILLS/jamsession-use-remote-agent-over-ssh/SKILL.md"
check "second install removes the retired remote-agent identifier" test ! -e "$INSTALLED_SKILLS/jamsession-run-remote-agents"
check "second install refreshes an installed optional skill" contains "$INSTALLED_SKILLS/jamsession-work-over-ssh/SKILL.md" "name: jamsession-work-over-ssh"
check "second install refreshes the worksheet skill" contains "$INSTALLED_SKILLS/jamsession-use-agent-worksheet/SKILL.md" "name: jamsession-use-agent-worksheet"
check "second install refreshes worksheet metadata" contains "$INSTALLED_SKILLS/jamsession-use-agent-worksheet/agents/openai.yaml" "interface:"
check "second install preserves configuration" contains "$INSTALLED/jamsession.conf" JAMSESSION_CUSTOM_SETTING=kept
check "second install leaves the user's accounts.toml alone" equals "$INSTALLED/accounts.toml" 'user-accounts = true'
check "second install refreshes the accounts example" contains "$INSTALLED/accounts.toml.example" CLAUDE_CONFIG_DIR
check "installed accounts helper stays executable" test -x "$INSTALLED/bin/jamsession_accounts.py"
check "second install preserves a custom adapter" equals "$INSTALLED/adapters/jamsession_custom" custom
check "second install leaves uninstalled optional skills absent" test ! -e "$INSTALLED_SKILLS/jamsession-ask-agent-panel/SKILL.md"
check "second install leaves no staging files behind" sh -c "! ls '$INSTALLED/bin/'*.jamsession-new '$INSTALLED/adapters/'*.jamsession-new >/dev/null 2>&1"
check "installed command stays executable" test -x "$INSTALLED/bin/jamsession"
check "installed usage helper stays executable" test -x "$INSTALLED/bin/jamsession_usage"
check "installed terminal usage reader stays executable" test -x "$INSTALLED/bin/jamsession_tui_usage.py"
check "installed adapters stay executable" test -x "$INSTALLED/adapters/jamsession_codex"
check "installed adapter helper stays non-executable" test ! -x "$INSTALLED/adapters/_jamsession_adapter_common"

# --- An incomplete bundle must replace nothing ---
BROKEN_SOURCE="$TEMP_ROOT/broken-source"
mkdir -p "$BROKEN_SOURCE"
cp "$ROOT/jamsession" "$BROKEN_SOURCE/jamsession"
cp -R "$ROOT/adapters" "$ROOT/skills" "$BROKEN_SOURCE/"
rm -f "$BROKEN_SOURCE/adapters/jamsession_grok"
printf '%s\n' stale >"$INSTALLED/bin/jamsession"
printf '%s\n' stale >"$INSTALLED/adapters/jamsession_codex"
run_command env HOME="$INSTALL_HOME" JAMSESSION_SOURCE_URL="file://$BROKEN_SOURCE" sh "$ROOT/install.sh"
check "an incomplete bundle fails the install" test "$status" -ne 0
check "a failed install says nothing changed" contains "$stderr_file" "nothing installed was changed"
check "a failed install replaces no command" equals "$INSTALLED/bin/jamsession" stale
check "a failed install replaces no adapter" equals "$INSTALLED/adapters/jamsession_codex" stale

run_command env HOME="$INSTALL_HOME" JAMSESSION_SOURCE_URL="file://$ROOT" sh "$ROOT/install.sh"
check "a later complete install recovers" contains "$INSTALLED/bin/jamsession" JAMSESSION_VERSION

missing_skill=""
missing_metadata=""
while IFS= read -r listed_skill; do
  listed_skill="${listed_skill%% *}"
  [ -n "$listed_skill" ] || continue
  [ -f "$ROOT/skills/$listed_skill/SKILL.md" ] || missing_skill="$listed_skill"
  [ -f "$ROOT/skills/$listed_skill/agents/openai.yaml" ] || missing_metadata="$listed_skill"
done < <(env JAMSESSION_SKILL_DIR="$TEMP_ROOT/none" "$ROOT/jamsession" skills)
check "every listed skill exists in the repository" test -z "$missing_skill"
check "every listed skill has agent metadata" test -z "$missing_metadata"

missing_install=""
while IFS= read -r listed_skill; do
  listed_skill="${listed_skill%% *}"
  [ -n "$listed_skill" ] || continue
  grep -Fq -- "$listed_skill" "$ROOT/install.sh" || missing_install="$listed_skill"
done < <(env JAMSESSION_SKILL_DIR="$TEMP_ROOT/none" "$ROOT/jamsession" skills)
check "every listed skill is known to the installer" test -z "$missing_install"

# --- skills uninstall --------------------------------------------------------
# A skill directory holding bundled skills, a custom prefixed skill, and skills
# Jam Session must never remove.
SKILLS_ONLY="$TEMP_ROOT/skills-only"
build_skill_dir() {
  rm -rf "$SKILLS_ONLY"
  mkdir -p "$SKILLS_ONLY/jamsession-summon-agent" "$SKILLS_ONLY/jamsession-work-over-ssh" \
    "$SKILLS_ONLY/jamsession-my-custom" "$SKILLS_ONLY/my-own-skill" \
    "$SKILLS_ONLY/notjamsession-thing"
  printf -- '---\nname: jamsession-summon-agent\n---\n' >"$SKILLS_ONLY/jamsession-summon-agent/SKILL.md"
  printf -- '---\nname: jamsession-work-over-ssh\n---\n' >"$SKILLS_ONLY/jamsession-work-over-ssh/SKILL.md"
  printf -- '---\nname: jamsession-my-custom\n---\n' >"$SKILLS_ONLY/jamsession-my-custom/SKILL.md"
  printf -- '---\nname: my-own-skill\n---\n' >"$SKILLS_ONLY/my-own-skill/SKILL.md"
  printf -- '---\nname: notjamsession-thing\n---\n' >"$SKILLS_ONLY/notjamsession-thing/SKILL.md"
  printf '%s\n' loose >"$SKILLS_ONLY/loose-file.md"
}

run_skills() {
  run_command env JAMSESSION_SKILL_DIR="$SKILLS_ONLY" "$ROOT/jamsession" skills "$@"
}

build_skill_dir
run_skills uninstall jamsession-work-over-ssh
check "named skill uninstall succeeds" test "$status" -eq 0
check "named skill uninstall removes the directory" test ! -e "$SKILLS_ONLY/jamsession-work-over-ssh"
check "named skill uninstall reports the path" contains "$stdout_file" "jamsession-work-over-ssh"
check "named skill uninstall keeps other bundled skills" test -f "$SKILLS_ONLY/jamsession-summon-agent/SKILL.md"
check "named skill uninstall keeps unrelated skills" test -f "$SKILLS_ONLY/my-own-skill/SKILL.md"

run_skills uninstall jamsession-work-over-ssh
check "uninstalling a missing skill fails clearly" test "$status" -eq 1
check "uninstalling a missing skill says so" contains "$stderr_file" "is not installed"

run_skills uninstall jamsession-my-custom
check "a custom prefixed skill can be named" test "$status" -eq 0
check "a custom prefixed skill is removed" test ! -e "$SKILLS_ONLY/jamsession-my-custom"

# Names outside the namespace, and anything path-shaped, are refused outright.
build_skill_dir
for bad_name in my-own-skill notjamsession-thing jamsession ../../etc /etc/passwd \
  "jamsession-../escape" "jamsession-a/b" "jamsession-..";
do
  run_skills uninstall "$bad_name"
  check "skills uninstall rejects '$bad_name'" test "$status" -eq 2
done
check "a rejected name removes nothing" test -f "$SKILLS_ONLY/my-own-skill/SKILL.md"
check "a rejected name leaves bundled skills alone" test -f "$SKILLS_ONLY/jamsession-summon-agent/SKILL.md"
check "a rejected name leaves the lookalike alone" test -f "$SKILLS_ONLY/notjamsession-thing/SKILL.md"

run_skills uninstall
check "skills uninstall requires an argument" test "$status" -eq 2

run_skills uninstall jamsession-summon-agent extra
check "skills uninstall rejects extra arguments" test "$status" -eq 2

# `all` covers every prefixed directory, including custom ones, and nothing else.
build_skill_dir
printf '%s\n' notes >"$SKILLS_ONLY/jamsession-summon-agent/NOTES.md"
run_skills uninstall all
check "skills uninstall all succeeds" test "$status" -eq 0
check "all removes a bundled skill" test ! -e "$SKILLS_ONLY/jamsession-summon-agent"
check "all removes a second bundled skill" test ! -e "$SKILLS_ONLY/jamsession-work-over-ssh"
check "all removes a custom prefixed skill" test ! -e "$SKILLS_ONLY/jamsession-my-custom"
check "all announces removing extra files" contains "$stdout_file" "including files Jam Session did not install"
check "all keeps an unrelated skill" test -f "$SKILLS_ONLY/my-own-skill/SKILL.md"
check "all keeps a lookalike prefix" test -f "$SKILLS_ONLY/notjamsession-thing/SKILL.md"
check "all keeps loose files in the skill directory" equals "$SKILLS_ONLY/loose-file.md" loose
check "all keeps the skill directory itself" test -d "$SKILLS_ONLY"

run_skills uninstall all
check "a second skills uninstall all succeeds" test "$status" -eq 0
check "a second all reports nothing to remove" contains "$stdout_file" "No jamsession-* skills"
check "a second all still keeps unrelated skills" test -f "$SKILLS_ONLY/my-own-skill/SKILL.md"

# A symlink is never followed or removed as if it were a skill directory.
build_skill_dir
mkdir -p "$TEMP_ROOT/link-target"
printf '%s\n' precious >"$TEMP_ROOT/link-target/keep.txt"
ln -sfn "$TEMP_ROOT/link-target" "$SKILLS_ONLY/jamsession-linked"
run_skills uninstall all
check "all refuses a symlinked skill" test "$status" -eq 1
check "all keeps the symlink" test -L "$SKILLS_ONLY/jamsession-linked"
check "all never touches the symlink target" equals "$TEMP_ROOT/link-target/keep.txt" precious

run_command env JAMSESSION_SKILL_DIR="$TEMP_ROOT/no-such-skill-dir" \
  "$ROOT/jamsession" skills uninstall all
check "skills uninstall all tolerates a missing directory" test "$status" -eq 0

run_command env JAMSESSION_SKILL_DIR="$ROOT/skills" "$ROOT/jamsession" skills uninstall all
check "skills uninstall refuses a checkout skill directory" test "$status" -eq 2
check "the checkout skills survived" test -f "$ROOT/skills/jamsession-summon-agent/SKILL.md"

run_command env JAMSESSION_SKILL_DIR="relative/skills" "$ROOT/jamsession" skills uninstall all
check "skills uninstall refuses a relative skill directory" test "$status" -eq 2

run_command "$ROOT/jamsession" help skills
check "skill help documents uninstall" contains "$stdout_file" "uninstall <name|all>"
check "skill help states the prefix rule" contains "$stdout_file" "jamsession-"
check "skill help explains whole-directory removal" contains "$stdout_file" "removed with it"

# --- uninstall ---------------------------------------------------------------
# Every scenario gets its own private HOME holding a complete installation plus
# artifacts Jam Session must never touch.
build_installation() {
  rm -rf "$1"
  mkdir -p "$1"
  env HOME="$1" JAMSESSION_SOURCE_URL="file://$ROOT" sh "$ROOT/install.sh" >/dev/null 2>&1
  env HOME="$1" JAMSESSION_HOME="$1/.agents/jamsession" \
    JAMSESSION_SKILL_DIR="$1/.agents/skills" JAMSESSION_SOURCE_URL="file://$ROOT" \
    "$ROOT/jamsession" skills install jamsession-work-over-ssh >/dev/null 2>&1
  mkdir -p "$1/.agents/skills/my-own-skill"
  printf -- '---\nname: my-own-skill\n---\n' >"$1/.agents/skills/my-own-skill/SKILL.md"
  printf '%s\n' keep >"$1/.agents/keep-me.txt"
  printf '%s\n' custom >"$1/.agents/jamsession/adapters/jamsession_custom"
}

run_uninstall() {
  run_command env HOME="$1" JAMSESSION_HOME="$1/.agents/jamsession" \
    JAMSESSION_SKILL_DIR="$1/.agents/skills" "$ROOT/jamsession" uninstall
}

UNINSTALL_HOME="$TEMP_ROOT/uninstall-user"
build_installation "$UNINSTALL_HOME"
check "the fixture installed the command" test -x "$UNINSTALL_HOME/.agents/jamsession/bin/jamsession"
check "the fixture installed an optional skill" test -f "$UNINSTALL_HOME/.agents/skills/jamsession-work-over-ssh/SKILL.md"

run_uninstall "$UNINSTALL_HOME"
check "uninstall succeeds on a clean installation" test "$status" -eq 0
check "uninstall reports completion" contains "$stdout_file" "Jam Session is uninstalled."
check "uninstall removes the installation tree" test ! -e "$UNINSTALL_HOME/.agents/jamsession"
check "uninstall removes the shared stream helper" test ! -e "$UNINSTALL_HOME/.agents/jamsession/adapters/_jamsession_stream.py"
check "uninstall removes the command symlink" test ! -e "$UNINSTALL_HOME/.local/bin/jamsession"
check "uninstall removes the default skill" test ! -e "$UNINSTALL_HOME/.agents/skills/jamsession-summon-agent"
check "uninstall removes an installed optional skill" test ! -e "$UNINSTALL_HOME/.agents/skills/jamsession-work-over-ssh"
check "uninstall keeps an unrelated skill" contains "$UNINSTALL_HOME/.agents/skills/my-own-skill/SKILL.md" "name: my-own-skill"
check "uninstall keeps the skill directory itself" test -d "$UNINSTALL_HOME/.agents/skills"
check "uninstall keeps the agents directory" test -d "$UNINSTALL_HOME/.agents"
check "uninstall keeps unrelated files under the agents directory" equals "$UNINSTALL_HOME/.agents/keep-me.txt" keep
check "uninstall keeps the local bin directory" test -d "$UNINSTALL_HOME/.local/bin"

run_uninstall "$UNINSTALL_HOME"
check "a second uninstall succeeds" test "$status" -eq 0
check "a second uninstall reports the missing tree" contains "$stderr_file" "no installation tree"
check "a second uninstall still keeps the unrelated skill" test -f "$UNINSTALL_HOME/.agents/skills/my-own-skill/SKILL.md"

# A jamsession-* directory is Jam Session's, so files kept inside it are removed
# with it and the removal is announced.
build_installation "$UNINSTALL_HOME"
printf '%s\n' notes >"$UNINSTALL_HOME/.agents/skills/jamsession-summon-agent/NOTES.md"
run_uninstall "$UNINSTALL_HOME"
check "extra files do not block uninstall" test "$status" -eq 0
check "uninstall removes a skill directory holding other files" test ! -e "$UNINSTALL_HOME/.agents/skills/jamsession-summon-agent"
check "uninstall says the extra files went with it" contains "$stdout_file" "including files Jam Session did not install"
check "uninstall still removes the installation tree" test ! -e "$UNINSTALL_HOME/.agents/jamsession"

# Ownership is the jamsession- prefix, not the bundled list or the name field.
build_installation "$UNINSTALL_HOME"
mkdir -p "$UNINSTALL_HOME/.agents/skills/jamsession-my-custom" \
  "$UNINSTALL_HOME/.agents/skills/notjamsession-thing"
printf -- '---\nname: jamsession-my-custom\n---\n' \
  >"$UNINSTALL_HOME/.agents/skills/jamsession-my-custom/SKILL.md"
printf -- '---\nname: notjamsession-thing\n---\n' \
  >"$UNINSTALL_HOME/.agents/skills/notjamsession-thing/SKILL.md"
run_uninstall "$UNINSTALL_HOME"
check "uninstall removes a custom prefixed skill" test ! -e "$UNINSTALL_HOME/.agents/skills/jamsession-my-custom"
check "uninstall keeps a skill that only looks prefixed" contains "$UNINSTALL_HOME/.agents/skills/notjamsession-thing/SKILL.md" "name: notjamsession-thing"

# An unrelated file at the link path is never removed.
build_installation "$UNINSTALL_HOME"
rm -f "$UNINSTALL_HOME/.local/bin/jamsession"
printf '%s\n' 'my own script' >"$UNINSTALL_HOME/.local/bin/jamsession"
run_uninstall "$UNINSTALL_HOME"
check "uninstall reports the untouched bin file" test "$status" -eq 1
check "uninstall keeps a non-symlink at the link path" equals "$UNINSTALL_HOME/.local/bin/jamsession" "my own script"
check "uninstall says why the bin file was kept" contains "$stderr_file" "not a symlink"

# A symlink pointing at something else is never removed.
build_installation "$UNINSTALL_HOME"
mkdir -p "$UNINSTALL_HOME/elsewhere"
printf '%s\n' other >"$UNINSTALL_HOME/elsewhere/jamsession"
ln -sfn "$UNINSTALL_HOME/elsewhere/jamsession" "$UNINSTALL_HOME/.local/bin/jamsession"
run_uninstall "$UNINSTALL_HOME"
check "uninstall reports the untouched symlink" test "$status" -eq 1
check "uninstall keeps a symlink to another target" equals "$UNINSTALL_HOME/elsewhere/jamsession" other
check "uninstall keeps the foreign symlink itself" test -L "$UNINSTALL_HOME/.local/bin/jamsession"
check "uninstall says the symlink did not match" contains "$stderr_file" "does not point at this installation"

# Source-checkout safety. The checkout must survive every one of these.
SAFE_HOME="$TEMP_ROOT/safe-home"
mkdir -p "$SAFE_HOME"
run_command env HOME="$SAFE_HOME" "$ROOT/jamsession" uninstall
check "uninstall refuses to remove a source checkout it detected" test "$status" -eq 2
check "uninstall names the checkout marker" contains "$stderr_file" "source checkout"

run_command env HOME="$SAFE_HOME" JAMSESSION_HOME="$ROOT" "$ROOT/jamsession" uninstall
check "uninstall refuses an explicit source checkout" test "$status" -eq 2

build_installation "$UNINSTALL_HOME"
run_command env HOME="$UNINSTALL_HOME" JAMSESSION_HOME="$UNINSTALL_HOME/.agents/jamsession" \
  JAMSESSION_SKILL_DIR="$ROOT/skills" "$ROOT/jamsession" uninstall
check "uninstall refuses a checkout skills directory" test "$status" -eq 2
check "uninstall explains the refused skills directory" contains "$stderr_file" "source checkout"

# These must be stopped by the root guard itself, so they assert its wording
# rather than accepting a refusal from some later check.
run_command env HOME="$UNINSTALL_HOME" JAMSESSION_HOME="$UNINSTALL_HOME" "$ROOT/jamsession" uninstall
check "uninstall refuses a home directory as the tree" test "$status" -eq 2
check "the root guard refuses the home directory" contains "$stderr_file" "refusing to touch"

run_command env HOME="$UNINSTALL_HOME" JAMSESSION_HOME="$UNINSTALL_HOME/.agents" "$ROOT/jamsession" uninstall
check "uninstall refuses the agents directory as the tree" test "$status" -eq 2
check "the root guard refuses the agents directory" contains "$stderr_file" "refusing to touch"

# Without the guard, a skill root of $HOME would walk bundled names through the
# home directory itself.
run_command env HOME="$UNINSTALL_HOME" JAMSESSION_HOME="$UNINSTALL_HOME/.agents/jamsession" \
  JAMSESSION_SKILL_DIR="$UNINSTALL_HOME" "$ROOT/jamsession" uninstall
check "uninstall refuses a home directory as the skill root" test "$status" -eq 2
check "the root guard refuses the home skill root" contains "$stderr_file" "refusing to touch"

# The marker guard is the only thing standing between uninstall and a checkout
# that someone has also installed into.
CHECKOUT_LIKE="$TEMP_ROOT/checkout-like/jamsession"
mkdir -p "$CHECKOUT_LIKE/bin" "$CHECKOUT_LIKE/adapters"
printf '%s\n' '#!/bin/sh' >"$CHECKOUT_LIKE/bin/jamsession"
printf '%s\n' 'source' >"$CHECKOUT_LIKE/install.sh"
printf '%s\n' 'work' >"$CHECKOUT_LIKE/my-work.txt"
run_command env HOME="$SAFE_HOME" JAMSESSION_HOME="$CHECKOUT_LIKE" "$ROOT/jamsession" uninstall
check "uninstall refuses a checkout that also has bin/jamsession" test "$status" -eq 2
check "uninstall blames the checkout marker" contains "$stderr_file" "source checkout"
check "the checkout-like tree is untouched" equals "$CHECKOUT_LIKE/my-work.txt" work

run_command env HOME="$UNINSTALL_HOME" JAMSESSION_HOME="relative/path" "$ROOT/jamsession" uninstall
check "uninstall refuses a relative tree path" test "$status" -eq 2

check "the source checkout survived every refusal" test -x "$ROOT/jamsession"
check "the checkout skills survived every refusal" test -f "$ROOT/skills/jamsession-summon-agent/SKILL.md"
check "the checkout worker skill survived every refusal" test -f "$ROOT/skills/jamsession-individual-worker-workflow/SKILL.md"
check "the refused installation was left alone" test -x "$UNINSTALL_HOME/.agents/jamsession/bin/jamsession"

run_command env HOME="$UNINSTALL_HOME" "$ROOT/jamsession" help uninstall
check "uninstall help lists what it removes" contains "$stdout_file" "Removes only what the installer created"
check "uninstall help states the safety rule" contains "$stdout_file" "never removes"
run_command env HOME="$UNINSTALL_HOME" "$ROOT/jamsession" help
check "main help lists uninstall" contains "$stdout_file" "jamsession uninstall"

check "the site workflow ships the install guide linked from the home page" \
  sh -c "grep -Fq 'install.md' '$ROOT/.github/workflows/pages.yml'"
check "the site workflow ships image assets" \
  sh -c "grep -Fq 'cp -R assets _site/' '$ROOT/.github/workflows/pages.yml'"
check "the home page demotes manual installation" \
  sh -c "grep -Fq '<details class=\"manual-install\">' '$ROOT/index.html'"
check "the install prompt is presented as an agent message" \
  sh -c "grep -Fq '<div class=\"prompt-card agent-message\">' '$ROOT/index.html'"
check "the home page uses the orchestration screenshot" \
  sh -c "grep -Fq 'assets/jamsession-orchestration-example.png' '$ROOT/index.html'"
check "the orchestration screenshot ships with the site" \
  test -s "$ROOT/assets/jamsession-orchestration-example.png"
check "the test workflow runs the current test path" \
  sh -c "grep -Fq 'tests/test_jamsession.sh' '$ROOT/.github/workflows/test.yml'"
check "no workflow still refers to the old name" \
  sh -c "! grep -rqi jamwrap '$ROOT/.github/workflows/'"
check "the model recommendation skill is bundled" \
  sh -c "grep -q '^name: jamsession-model-recommendations$' '$ROOT/skills/jamsession-model-recommendations/SKILL.md'"
check "model recommendations install their current UI metadata" \
  cmp -s "$ROOT/skills/jamsession-model-recommendations/agents/openai.yaml" "$INSTALL_HOME/.agents/skills/jamsession-model-recommendations/agents/openai.yaml"
check "the agent-usage skill requests structured usage" \
  sh -c "grep -Fq 'jamsession usage --json' '$ROOT/skills/jamsession-get-agent-usage/SKILL.md'"
check "the remote-agent skill depends on no separately optional skill" \
  sh -c "! grep -Eq 'jamsession-(individual-worker-workflow|work-over-ssh|orchestrate-agent-work)' '$ROOT/skills/jamsession-use-remote-agent-over-ssh/SKILL.md'"
check "retired skill identifiers are absent from active source" \
  sh -c "! grep -R -E 'jamsession-(agent-worker-task|run-remote-agents)' '$ROOT/skills' '$ROOT/jamsession' '$ROOT/README.md' '$ROOT/index.html'"
check "the website summarizes orchestrator support skills" \
  grep -Fq 'supporting skills for worksheets, worker discipline, and SSH' "$ROOT/index.html"

# --- Opt-in streaming (--stream / JAMSESSION_STREAM=1) -----------------------
run_command "$ROOT/jamsession" help
check "main help documents --stream on run" contains "$stdout_file" "jamsession run [--stream]"
run_command "$ROOT/jamsession" help run
check "run help documents --stream and JAMSESSION_STREAM=1" contains "$stdout_file" "JAMSESSION_STREAM=1"
check "run help explains Devin's raw output" contains "$stdout_file" "where the harness exposes structured events; Devin passes raw output through"
run_command "$ROOT/jamsession" help configure
check "configure help documents JAMSESSION_STREAM=1" contains "$stdout_file" "JAMSESSION_STREAM=1"

STREAM_BIN="$TEMP_ROOT/stream-bin"
mkdir -p "$STREAM_BIN"

cat >"$STREAM_BIN/claude" <<'EOF'
#!/usr/bin/env bash
if [ "${1:-}" = agents ]; then printf '[]\n'; exit 0; fi
printf '%s\n' "$*" >"$FAKE_LOG"
if [ "${FAKE_CLAUDE_MODE:-deltas}" = assistant ]; then
  printf '%s\n' \
    '{"type":"assistant","message":{"id":"m1","content":[{"type":"thinking","thinking":"SECRET_THINK"},{"type":"text","text":"First step."},{"type":"tool_use","id":"t1","name":"Bash","input":{"cmd":"ls"}}]}}' \
    '{"type":"assistant","message":{"id":"m2","content":[{"type":"text","text":"Second step."}]}}' \
    '{"type":"result","subtype":"success","result":"Second step.","total_cost_usd":0.25}'
elif [ "${FAKE_CLAUDE_MODE:-deltas}" = auth_error ]; then
  printf '%s\n' \
    '{"type":"system","subtype":"init","session_id":"s1"}' \
    '{"type":"assistant","error":"authentication_failed","message":{"model":"<synthetic>","content":[{"type":"text","text":"Not logged in · Please run /login"}]}}' \
    '{"type":"result","subtype":"success","is_error":true,"result":"Request failed"}'
elif [ "${FAKE_CLAUDE_MODE:-deltas}" = synthetic_model ]; then
  printf '%s\n' \
    '{"type":"assistant","message":{"model":"<synthetic>","content":[{"type":"text","text":"Not logged in · Please run /login"}]}}' \
    '{"type":"result","subtype":"success","is_error":true,"result":"Request failed"}'
elif [ "${FAKE_CLAUDE_MODE:-deltas}" = nested ]; then
  [ -z "${JAMSESSION_STREAM+x}${JAMSESSION_STREAM_CLI+x}${JAMSESSION_STREAM_ACTIVE+x}" ] || exit 1
  FAKE_CLAUDE_MODE=text_only "$JAMSESSION_CLI" run claude new default high read 'inner run' || exit $?
elif [ "${FAKE_CLAUDE_MODE:-deltas}" = text_only ]; then
  printf '%s\n' 'NON_STREAM_TEXT'
else
  printf '%s\n' \
    '{"type":"system","subtype":"init","session_id":"s1"}' \
    '{"type":"stream_event","event":{"type":"message_start","message":{"id":"m1"}}}' \
    '{"type":"stream_event","event":{"type":"content_block_start","index":0,"content_block":{"type":"thinking","thinking":""}}}' \
    '{"type":"stream_event","event":{"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"SECRET_THINK"}}}' \
    '{"type":"stream_event","event":{"type":"content_block_stop","index":0}}' \
    '{"type":"stream_event","event":{"type":"content_block_start","index":1,"content_block":{"type":"text","text":""}}}' \
    '{"type":"stream_event","event":{"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"Checking "}}}' \
    '{"type":"stream_event","event":{"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"files."}}}' \
    '{"type":"stream_event","event":{"type":"content_block_stop","index":1}}' \
    '{"type":"assistant","message":{"id":"m1","content":[{"type":"text","text":"Checking files."}]}}' \
    '{"type":"stream_event","event":{"type":"content_block_start","index":2,"content_block":{"type":"tool_use","id":"t1","name":"Bash","input":{}}}}' \
    '{"type":"stream_event","event":{"type":"content_block_delta","index":2,"delta":{"type":"input_json_delta","partial_json":"{\"cmd\":\"ls\"}"}}}' \
    '{"type":"stream_event","event":{"type":"content_block_stop","index":2}}' \
    '{"type":"assistant","message":{"id":"m1","content":[{"type":"tool_use","id":"t1","name":"Bash","input":{"cmd":"ls"}}]}}' \
    '{"type":"stream_event","event":{"type":"message_stop"}}' \
    '{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"t1","content":"TOOL_OUTPUT"}]}}' \
    '{"type":"stream_event","event":{"type":"message_start","message":{"id":"m2"}}}' \
    '{"type":"stream_event","event":{"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}}' \
    '{"type":"stream_event","event":{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"All done."}}}' \
    '{"type":"stream_event","event":{"type":"content_block_stop","index":0}}' \
    '{"type":"assistant","message":{"id":"m2","content":[{"type":"text","text":"All done."}]}}' \
    '{"type":"stream_event","event":{"type":"message_stop"}}' \
    '{"type":"result","subtype":"success","result":"All done.","total_cost_usd":0.42}'
fi
exit "${FAKE_EXIT:-0}"
EOF

cat >"$STREAM_BIN/codex" <<'EOF'
#!/usr/bin/env bash
last=
take_last=0
for argument in "$@"; do
  if [ "$take_last" -eq 1 ]; then last=$argument; take_last=0; fi
  [ "$argument" = -o ] && take_last=1
done
printf '%s\n' "$*" >"$FAKE_LOG"
printf '%s' 'All set.' >"$last"
if [ "${FAKE_CODEX_MODE:-deltas}" = fallback ]; then
  printf '%s\n' '{"thread_id":"codex-stream-fb","type":"thread.started"}'
elif [ "${FAKE_CODEX_MODE:-deltas}" = refusal ]; then
  printf '%s\n' '{"type":"thread.started","thread_id":"codex-stream-ref"}' \
    '{"type":"error","message":"You have hit your usage limit. Try again later."}'
  : >"$last"
  exit 1
else
  printf '%s\n' \
    '{"thread_id":"codex-stream-1","type":"thread.started"}' \
    '{"type":"item.completed","item":{"id":"r1","type":"reasoning","text":"SECRET_REASON"}}' \
    '{"type":"item.agent_message.delta","item_id":"m1","delta":"Looking "}' \
    '{"type":"item.agent_message.delta","item_id":"m1","delta":"around."}' \
    '{"type":"item.completed","item":{"id":"m1","type":"agent_message","text":"Looking around."}}' \
    '{"type":"item.completed","item":{"id":"c1","type":"command_execution","command":"ls"}}' \
    '{"type":"item.completed","item":{"id":"m2","type":"agent_message","text":"All set."}}'
fi
exit "${FAKE_EXIT:-0}"
EOF

cat >"$STREAM_BIN/copilot" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >"$FAKE_LOG"
if [ "${FAKE_COPILOT_MODE:-deltas}" = message_only ]; then
  printf '%s\n' \
    '{"type":"assistant.reasoning","data":{"content":"SECRET_REASON"}}' \
    '{"type":"assistant.message","data":{"messageId":"m1","content":"Message only."}}'
elif [ "${FAKE_COPILOT_MODE:-deltas}" = refusal ]; then
  printf '%s\n' '{"type":"session.error","data":{"message":"rate limit exceeded"}}'
  exit 1
else
  printf '%s\n' \
    '{"type":"assistant.reasoning_delta","data":{"reasoningId":"r1","deltaContent":"SECRET_THINK"}}' \
    '{"type":"assistant.message_delta","data":{"messageId":"m1","deltaContent":"Inspecting "}}' \
    '{"type":"assistant.message_delta","data":{"messageId":"m1","deltaContent":"repo."}}' \
    '{"type":"assistant.message","data":{"messageId":"m1","content":"Inspecting repo."}}' \
    '{"type":"tool.execution_start","data":{"toolName":"bash"}}' \
    '{"type":"tool.execution_complete","data":{"toolName":"bash"}}' \
    '{"type":"assistant.message_delta","data":{"messageId":"m2","deltaContent":"Done."}}' \
    '{"type":"assistant.message","data":{"messageId":"m2","content":"Done."}}'
fi
exit "${FAKE_EXIT:-0}"
EOF

cat >"$STREAM_BIN/agy" <<'EOF'
#!/usr/bin/env bash
if [ "${1:-}" = models ]; then
  printf '%s\n' 'gemini-4-neon-medium Gemini 4 Neon (Medium)' 'gemini-4-neon-high Gemini 4 Neon (High)'
  exit 0
fi
printf '%s\n' "$@" >"$FAKE_LOG"
printf '%s\n' \
  '{"event":"init","conversation_id":"agy-stream-1","init":{}}' \
  '{"event":"step_update","step_update":{"conversation_id":"agy-stream-1","step_index":0,"state":"DONE","step_type":"user_input"}}' \
  '{"event":"step_update","step_update":{"conversation_id":"agy-stream-1","step_index":1,"state":"ACTIVE","step_type":"thought","thinking_delta":"SECRET_THOUGHT"}}' \
  '{"event":"step_update","step_update":{"conversation_id":"agy-stream-1","step_index":2,"state":"ACTIVE","step_type":"agent_response","text_delta":"Checking "}}' \
  '{"event":"step_update","step_update":{"conversation_id":"agy-stream-1","step_index":2,"state":"DONE","step_type":"agent_response","text_delta":"now."}}' \
  '{"event":"step_update","step_update":{"conversation_id":"agy-stream-1","step_index":3,"state":"DONE","step_type":"tool_call","text":"TOOL_TRACE"}}' \
  '{"event":"step_update","step_update":{"conversation_id":"agy-stream-1","step_index":4,"state":"ACTIVE","step_type":"agent_response","text_delta":"Finished."}}' \
  '{"event":"step_update","step_update":{"conversation_id":"agy-stream-1","step_index":4,"state":"DONE","step_type":"agent_response","text_delta":"\n"}}' \
  '{"event":"result","result":{"conversation_id":"agy-stream-1","status":"SUCCESS","response":"Finished.\n","usage":{"total_tokens":4321}}}'
exit "${FAKE_EXIT:-0}"
EOF

cat >"$STREAM_BIN/muse" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >"$FAKE_LOG"
if [ "${FAKE_MUSE_MODE:-deltas}" = terminal_only ]; then
  printf '%s\n' \
    '{"stream":{"kind":"session","id":"muse-stream-term"},"payload_type":"runtime.command.accepted"}' \
    '{"payload_type":"run.terminal.completed","payload":{"text":"TERMINAL_ONLY"}}'
elif [ "${FAKE_MUSE_MODE:-deltas}" = refusal ]; then
  printf '%s\n' '{"payload_type":"run.failed","error":"Not authenticated. Run muse auth login."}'
  exit 1
else
  printf '%s\n' \
    '{"stream":{"kind":"session","id":"muse-stream-1"},"payload_type":"runtime.command.accepted"}' \
    '{"payload_type":"reasoning.delta","payload":{"delta":"SECRET_REASON"}}' \
    '{"payload_type":"assistant.text.delta","payload":{"delta":"First "}}' \
    '{"payload_type":"assistant.text.delta","payload":{"delta":"thought."}}' \
    '{"payload_type":"tool.call","payload":{"name":"shell"}}' \
    '{"payload_type":"assistant.message","payload":{"text":"Final reply."}}' \
    '{"payload_type":"run.terminal.completed","payload":{"text":"Final reply."}}'
fi
exit "${FAKE_EXIT:-0}"
EOF

chmod 755 "$STREAM_BIN"/*

# Config precedence: --stream overrides JAMSESSION_STREAM=0 in jamsession.conf.
STREAM_EMPTY_CONF="$TEMP_ROOT/stream-empty.conf"
: >"$STREAM_EMPTY_CONF"
STREAM_OFF_CONF="$TEMP_ROOT/stream-off.conf"
printf 'JAMSESSION_STREAM=0\n' >"$STREAM_OFF_CONF"
STREAM_ON_CONF="$TEMP_ROOT/stream-on.conf"
printf 'JAMSESSION_STREAM=1\n' >"$STREAM_ON_CONF"
STREAM_WS="$TEMP_ROOT/stream-worksheet.md"
printf '# Stream test\n' >"$STREAM_WS"

run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_OFF_CONF" JAMSESSION_CLAUDE_BIN="$STREAM_BIN/claude" \
  "$ROOT/jamsession" run --stream --worksheet "$STREAM_WS" claude new default high read 'stream test'
check "Claude --stream succeeds and overrides JAMSESSION_STREAM=0 in config" test "$status" -eq 0
check "Claude --stream passes stream-json partial-messages flags" contains "$LOG" "--output-format stream-json --verbose --include-partial-messages"
check "Claude --stream separates pre-tool narration and final text without duplication" \
  equals "$stdout_file" $'Checking files.\n\nAll done.'
check "Claude --stream omits thinking deltas and tool traces" \
  sh -c "! grep -Eq 'SECRET_THINK|TOOL_OUTPUT' '$stdout_file'"
check "Claude --stream works with --worksheet logging" contains "$STREAM_WS" "run claude "

run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_ON_CONF" JAMSESSION_CLAUDE_BIN="$STREAM_BIN/claude" \
  "$ROOT/jamsession" run claude new default high read 'config stream'
check "JAMSESSION_STREAM=1 in jamsession.conf enables streaming" \
  contains "$LOG" "--output-format stream-json --verbose --include-partial-messages"

run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" FAKE_CLAUDE_MODE=assistant JAMSESSION_CLAUDE_BIN="$STREAM_BIN/claude" \
  "$ROOT/jamsession" run --stream claude new default high read 'assistant fallback'
check "Claude --stream falls back to assistant message text when no deltas arrive" \
  equals "$stdout_file" $'First step.\n\nSecond step.'

run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" FAKE_CLAUDE_MODE=auth_error JAMSESSION_CLAUDE_BIN="$STREAM_BIN/claude" \
  "$ROOT/jamsession" run --stream claude new default high read 'auth fail'
check "Claude --stream classifies synthetic login refusal as exit 75" test "$status" -eq 75
check "Claude --stream keeps synthetic assistant and result errors off stdout" test ! -s "$stdout_file"
check "Claude --stream keeps synthetic provider unavailable guard" contains "$stderr_file" "provider unavailable"
check "Claude --stream emits auth refusal line" contains "$stderr_file" "refusal: auth:"

run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" FAKE_CLAUDE_MODE=synthetic_model JAMSESSION_CLAUDE_BIN="$STREAM_BIN/claude" \
  "$ROOT/jamsession" run --stream claude new default high read 'marker-only auth fail'
check "Claude --stream classifies a marker-only synthetic login refusal as exit 75" test "$status" -eq 75
check "Claude --stream keeps marker-only synthetic text off stdout" test ! -s "$stdout_file"
check "Claude --stream reports the marker-only login diagnostic" contains "$stderr_file" "refusal: auth: Not logged in"

STREAM_SPEND="$TEMP_ROOT/stream-spend.json"
rm -f "$STREAM_SPEND"
run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" JAMSESSION_SPEND="$STREAM_SPEND" \
  JAMSESSION_ACCOUNT_KIND=api JAMSESSION_ACCOUNT_PROVIDER=claude JAMSESSION_ACCOUNT_NAME=apipool \
  JAMSESSION_CLAUDE_BIN="$STREAM_BIN/claude" \
  "$ROOT/jamsession" run --stream claude new default high read 'api cost'
check "Claude --stream API run succeeds" test "$status" -eq 0
check "Claude --stream API run records total_cost_usd from raw JSONL" contains "$STREAM_SPEND" "0.42"
check "Claude --stream API run still streams plain text" equals "$stdout_file" $'Checking files.\n\nAll done.'

# message --resume-with must not stream even when JAMSESSION_STREAM=1 is in env or config.
run_command env FAKE_LOG="$LOG" FAKE_CLAUDE_MODE=text_only JAMSESSION_STREAM=1 \
  JAMSESSION_CONFIG="$STREAM_ON_CONF" JAMSESSION_CLAUDE_BIN="$STREAM_BIN/claude" \
  "$ROOT/jamsession" message claude target-sess 'hello' --resume-with default high read
check "message --resume-with ignores JAMSESSION_STREAM=1 from env and config" \
  sh -c "grep -Fq -- '--output-format text' '$LOG' && ! grep -Fq -- 'stream-json' '$LOG'"
check "message --resume-with preserves plain text response" equals "$stdout_file" "NON_STREAM_TEXT"

# Codex CLI streaming
run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" JAMSESSION_CODEX_CONTROL_SOCKET="$TEMP_ROOT/no-sock" \
  JAMSESSION_CODEX_BIN="$STREAM_BIN/codex" \
  "$ROOT/jamsession" run --stream codex new default high read 'codex stream'
check "Codex CLI --stream succeeds" test "$status" -eq 0
check "Codex CLI --stream emits session from reordered thread.started" contains "$stderr_file" "session: codex-stream-1"
check "Codex CLI --stream separates text across tools without duplicating -o" \
  equals "$stdout_file" $'Looking around.\n\nAll set.'
check "Codex CLI --stream omits reasoning" sh -c "! grep -Fq 'SECRET_REASON' '$stdout_file'"

run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" FAKE_CODEX_MODE=fallback JAMSESSION_CODEX_CONTROL_SOCKET="$TEMP_ROOT/no-sock" \
  JAMSESSION_CODEX_BIN="$STREAM_BIN/codex" \
  "$ROOT/jamsession" run --stream codex new default high read 'codex fallback'
check "Codex CLI --stream falls back to -o last message when no agent_message events arrived" \
  equals "$stdout_file" "All set."

run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" FAKE_CODEX_MODE=refusal JAMSESSION_CODEX_CONTROL_SOCKET="$TEMP_ROOT/no-sock" \
  JAMSESSION_CODEX_BIN="$STREAM_BIN/codex" \
  "$ROOT/jamsession" run --stream codex new default high read 'codex refusal'
check "Codex CLI --stream classifies error event refusal as exit 75" test "$status" -eq 75
check "Codex CLI --stream refusal has empty stdout" test ! -s "$stdout_file"

# Copilot streaming
run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" JAMSESSION_COPILOT_BIN="$STREAM_BIN/copilot" \
  "$ROOT/jamsession" run --stream copilot new auto default edit 'copilot stream'
check "Copilot --stream succeeds" test "$status" -eq 0
check "Copilot --stream passes --output-format json --stream on" contains "$LOG" "--output-format json --stream on"
check "Copilot --stream extracts deltas with boundary and omits reasoning" \
  equals "$stdout_file" $'Inspecting repo.\n\nDone.'
check "Copilot --stream omits reasoning deltas" sh -c "! grep -Fq 'SECRET_THINK' '$stdout_file'"

run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" FAKE_COPILOT_MODE=message_only JAMSESSION_COPILOT_BIN="$STREAM_BIN/copilot" \
  "$ROOT/jamsession" run --stream copilot new auto default edit 'copilot msg'
check "Copilot --stream falls back to assistant.message when no deltas arrive" \
  equals "$stdout_file" "Message only."

run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" FAKE_COPILOT_MODE=refusal JAMSESSION_COPILOT_BIN="$STREAM_BIN/copilot" \
  "$ROOT/jamsession" run --stream copilot new auto default edit 'copilot refusal'
check "Copilot --stream classifies session.error refusal as exit 75" test "$status" -eq 75
check "Copilot --stream refusal has empty stdout" test ! -s "$stdout_file"

# Devin streaming
DEVIN_STREAM_STATE="$TEMP_ROOT/devin-stream-state"
rm -f "$DEVIN_STREAM_STATE" "$JAMSESSION_DEVIN_EXHAUSTED_DIR/devin-exhausted-grok-4.6"
run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" FAKE_DEVIN_STATE="$DEVIN_STREAM_STATE" JAMSESSION_DEVIN_AUTOMATION=0 \
  JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/jamsession" run --stream devin new grok-4.6 high edit 'devin stream'
check "Devin --stream tees stdout and succeeds" sh -c "[ $status -eq 0 ] && [ \"\$(cat '$stdout_file')\" = 'DEVIN_RESULT' ]"
check "Devin --stream still reports new session ID" contains "$stderr_file" "session: new-devin-session"

run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" FAKE_DEVIN_STATE="$DEVIN_STREAM_STATE" FAKE_EXIT=1 \
  FAKE_DEVIN_ERR="resource_exhausted: weekly quota" JAMSESSION_DEVIN_AUTOMATION=0 \
  JAMSESSION_DEVIN_BIN="$FAKE_BIN/devin" \
  "$ROOT/jamsession" run --stream devin new grok-4.6 high edit 'devin quota'
check "Devin --stream preserves exit 75 and exhaustion mark" \
  sh -c "[ $status -eq 75 ] && [ -s '$JAMSESSION_DEVIN_EXHAUSTED_DIR/devin-exhausted-grok-4.6' ]"
rm -f "$JAMSESSION_DEVIN_EXHAUSTED_DIR/devin-exhausted-grok-4.6"

# Antigravity streaming
run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" JAMSESSION_ANTIGRAVITY_BIN="$STREAM_BIN/agy" \
  "$ROOT/jamsession" run --stream antigravity new default medium edit 'agy stream'
check "Antigravity --stream succeeds" test "$status" -eq 0
check "Antigravity --stream emits session and session-size" \
  sh -c "grep -Fq 'session: agy-stream-1' '$stderr_file' && grep -Fq 'session-size: 4321 tokens' '$stderr_file'"
check "Antigravity --stream separates response steps and avoids result duplication" \
  equals "$stdout_file" $'Checking now.\n\nFinished.'
check "Antigravity --stream omits thinking and tool steps" \
  sh -c "! grep -Eq 'SECRET_THOUGHT|TOOL_TRACE' '$stdout_file'"

PARTIAL_ADAPTERS="$TEMP_ROOT/partial-adapters"
mkdir -p "$PARTIAL_ADAPTERS"
cp "$ROOT/adapters/"{_jamsession_adapter_common,jamsession_antigravity,jamsession_copilot} "$PARTIAL_ADAPTERS/"
run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" JAMSESSION_ADAPTER_DIR="$PARTIAL_ADAPTERS" JAMSESSION_ANTIGRAVITY_BIN="$STREAM_BIN/agy" \
  "$ROOT/jamsession" run --stream antigravity new default medium edit 'partial install'
check "Antigravity succeeds without the stream helper" test "$status" -eq 0
check "Antigravity still decodes its final response without the stream helper" equals "$stdout_file" "Finished."
run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" JAMSESSION_ADAPTER_DIR="$PARTIAL_ADAPTERS" JAMSESSION_COPILOT_BIN="$FAKE_BIN/copilot" \
  "$ROOT/jamsession" run --stream copilot new auto default edit 'partial install'
check "Copilot succeeds without the stream helper" test "$status" -eq 0
check "Copilot still emits its final response without the stream helper" equals "$stdout_file" "COPILOT_RESULT"
check "Copilot requests buffered output without the stream helper" sh -c "! grep -Fq -- '--stream' '$LOG'"

# Grok streaming
run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" FAKE_GROK_STREAM=1 JAMSESSION_GROK_BIN="$FAKE_BIN/grok" \
  "$ROOT/jamsession" run --stream grok new default high edit 'grok stream'
check "Grok --stream succeeds" test "$status" -eq 0
check "Grok --stream includes pre-tool narration separated by blank line" \
  equals "$stdout_file" $'Checking the claim.\n\nFINAL ANSWER'

GROK_STREAM_MARK="$TEMP_ROOT/grok-stream-402"
run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" FAKE_GROK_402=1 JAMSESSION_GROK_NO_CREDIT_MARK="$GROK_STREAM_MARK" \
  JAMSESSION_GROK_BIN="$FAKE_BIN/grok" \
  "$ROOT/jamsession" run --stream grok new default high edit 'grok 402'
check "Grok --stream preserves 402 refusal and exhaustion marker" \
  sh -c "[ $status -eq 75 ] && [ -s '$GROK_STREAM_MARK' ]"

# Muse streaming
run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" JAMSESSION_MUSE_BIN="$STREAM_BIN/muse" \
  "$ROOT/jamsession" run --stream muse new muse-model medium read 'muse stream'
check "Muse --stream succeeds" test "$status" -eq 0
check "Muse --stream emits session from stream envelope" contains "$stderr_file" "session: muse-stream-1"
check "Muse --stream separates deltas and messages without duplicating terminal text" \
  equals "$stdout_file" $'First thought.\n\nFinal reply.'
check "Muse --stream omits reasoning deltas" sh -c "! grep -Fq 'SECRET_REASON' '$stdout_file'"

run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" FAKE_MUSE_MODE=terminal_only JAMSESSION_MUSE_BIN="$STREAM_BIN/muse" \
  "$ROOT/jamsession" run --stream muse new muse-model medium read 'muse term'
check "Muse --stream falls back to run.terminal.completed when no deltas arrive" \
  equals "$stdout_file" "TERMINAL_ONLY"

run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" FAKE_MUSE_MODE=refusal JAMSESSION_MUSE_BIN="$STREAM_BIN/muse" \
  "$ROOT/jamsession" run --stream muse new muse-model medium read 'muse refusal'
check "Muse --stream classifies run.failed auth refusal as exit 75" test "$status" -eq 75
check "Muse --stream refusal has empty stdout" test ! -s "$stdout_file"

# Cursor streaming fallback warning
run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" JAMSESSION_CURSOR_BIN="$FAKE_BIN/cursor-agent" \
  "$ROOT/jamsession" run --stream cursor new cursor-model high read 'cursor stream'
check "Cursor --stream succeeds with end-of-turn output" test "$status" -eq 0
check "Cursor --stream emits warning on stderr" \
  contains "$stderr_file" "warning: cursor does not support streaming; outputting at end"
check "Cursor --stream still prints decoded end-of-turn result" \
  equals "$stdout_file" 'CURSOR_RESULT
"quoted" \ path'

# Direct env var JAMSESSION_STREAM=1 works for cursor warning too
run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" JAMSESSION_STREAM=1 JAMSESSION_CURSOR_BIN="$FAKE_BIN/cursor-agent" \
  "$ROOT/jamsession" run cursor new cursor-model high read 'cursor env stream'
check "JAMSESSION_STREAM=1 in env triggers cursor warning" \
  contains "$stderr_file" "warning: cursor does not support streaming; outputting at end"

# CLI option parsing for --stream with --failover, tier (4-arg), and --route
STREAM_GROUPS="$TEMP_ROOT/stream-groups.toml"
cat >"$STREAM_GROUPS" <<'EOF'
tiers = ["fast"]
[group.fast]
rungs = [
  { provider = "claude", model = "claude-opus-5-5", effort = "medium", meter = false },
]
EOF
STREAM_ROUTES="$TEMP_ROOT/stream-routes.toml"
cat >"$STREAM_ROUTES" <<'EOF'
[route.quick]
group = "fast"
EOF
run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_OFF_CONF" \
  JAMSESSION_GROUPS="$STREAM_GROUPS" JAMSESSION_ROUTES="$STREAM_ROUTES" \
  JAMSESSION_CLAUDE_BIN="$STREAM_BIN/claude" \
  "$ROOT/jamsession" run --stream --failover --min-usage 0 claude new claude-opus-5-5 medium read 'failover stream'
check "jamsession run --stream --failover succeeds" test "$status" -eq 0
check "jamsession run --stream --failover streams plain text" equals "$stdout_file" $'Checking files.\n\nAll done.'

run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_OFF_CONF" \
  JAMSESSION_GROUPS="$STREAM_GROUPS" JAMSESSION_ROUTES="$STREAM_ROUTES" \
  JAMSESSION_CLAUDE_BIN="$STREAM_BIN/claude" \
  "$ROOT/jamsession" run --stream fast new read 'tier stream'
check "jamsession run --stream <tier> (4-arg) succeeds" test "$status" -eq 0
check "jamsession run --stream <tier> streams plain text" equals "$stdout_file" $'Checking files.\n\nAll done.'

run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_OFF_CONF" \
  JAMSESSION_GROUPS="$STREAM_GROUPS" JAMSESSION_ROUTES="$STREAM_ROUTES" \
  JAMSESSION_CLAUDE_BIN="$STREAM_BIN/claude" \
  "$ROOT/jamsession" run --stream --route quick new read 'route stream'
check "jamsession run --stream --route succeeds" test "$status" -eq 0
check "jamsession run --stream --route streams plain text" equals "$stdout_file" $'Checking files.\n\nAll done.'

run_command env FAKE_LOG="$LOG" JAMSESSION_CONFIG="$STREAM_EMPTY_CONF" FAKE_CLAUDE_MODE=nested \
  JAMSESSION_GROUPS="$STREAM_GROUPS" JAMSESSION_ROUTES="$STREAM_ROUTES" JAMSESSION_CLAUDE_BIN="$STREAM_BIN/claude" \
  "$ROOT/jamsession" run --stream --route quick new read 'outer run'
check "a routed streaming provider can run a nested jamsession" test "$status" -eq 0
check "the nested run uses buffered provider output" contains "$LOG" "--output-format text"
check "the outer run receives the nested reply" equals "$stdout_file" "NON_STREAM_TEXT"

check "Codex native control delivery and resume contracts" python3 "$ROOT/tests/test_codex_control.py"
check "Codex launch settings preserve native configuration" python3 "$ROOT/tests/test_codex_launch_settings.py"
check "parallel adapter sessions keep independent OS-backed IDs" python3 "$ROOT/tests/test_adapter_sessions.py"
check "quota reader process cleanup always has a deadline" python3 "$ROOT/tests/test_tui_usage.py"
check "refusals fail over by tier, never upward" python3 "$ROOT/tests/test_failover.py"
check "named accounts stay on one run, one session and one usage pool" python3 "$ROOT/tests/test_accounts.py"
check "inbox hooks merge, refuse unwired projects and deliver to the recipient" python3 "$ROOT/tests/test_hooks.py"

printf '\n%d passed, %d failed\n' "$passed" "$failed"
[ "$failed" -eq 0 ]
