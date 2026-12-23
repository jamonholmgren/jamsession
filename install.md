# Install Jam Session

Jam Session is a small Bash CLI and a set of optional agent skills. It lets a
coding agent start and resume sessions through Codex, Claude, Cursor Agent,
Grok, GitHub Copilot, Devin, and Muse using one explicit positional interface.

## Install

Run:

```sh
curl -fsSL https://jamsession.jamon.dev/install.sh | sh
```

The installer requires `curl` and POSIX `sh`. The installed command requires
Bash 3.2 or newer. It installs under `~/.agents/jamsession/`, installs the
direct-use skill under `~/.agents/skills/`, and links the command at
`~/.local/bin/jamsession`. It does not edit shell startup files.

If `~/.local/bin` is not already on `PATH`, follow the installer message for
your shell, then open a new shell or reload its configuration.

## Find providers

Run:

```sh
jamsession init
jamsession status
```

`init` records provider CLIs already available on `PATH` without replacing
existing configuration. If a provider is missing, install and authenticate its
native CLI first, then run `jamsession init` again. `status` shows readiness and
available subscription usage; use `doctor` for focused diagnostics. Run `jamsession help
configure` for manual path overrides.

## Run an agent

Every execution choice is explicit:

```text
jamsession run <provider> <new|session> <model> <effort> <read|edit> <prompt>
```

For example:

```sh
jamsession run codex new sol@latest high read "Review the current diff."
```

Agent output goes to stdout. The provider-native session ID, hints, warnings,
and diagnostics go to stderr. A provider can name an account, `claude:personal`
or `grok:ultra`, from `~/.agents/jamsession/accounts.toml` (see
`accounts.toml.example`). That account's env applies to the one run, `status`
and `usage` report each account separately, and the session keeps it for resume.
With two or more accounts, a new run tries them best first by usage: the plan with over 10% left that resets soonest, then the most left, then a paid API account. The usage skip reads the longest window, so a 5-hour session window does not block an account that still has weekly room. `min_usage` on an account replaces the 5% default.
Retain the printed session ID to continue:

```sh
jamsession run codex <session-id> sol@latest high read "Check the revision."
```

To inspect retained session data without resuming an agent, run:

```sh
jamsession which <provider> [session-id]
```

It prints the local transcript store, its format, and read-only access guidance.
Some providers store one file per session; others use a shared SQLite database.

For Codex follow-up work, use `jamsession run codex <session-id> <model> <effort>
<read|edit> "<prompt>"`. It resumes first and waits for a result. Only a confirmed
pre-input busy/ownership refusal falls back to native delivery, once. Queued
work keeps the owner's settings; `read` runs refuse queue fallback. Denials and
uncertain sends never retry.

To send an asynchronous note to a running session, or contact your own live session:

```sh
jamsession message <provider> <session-id> "<message>"
```

Include your return provider/session or an agreed absolute reply-file path.
Codex messages start idle/unloaded work directly and queue only if busy/owned
through its native app-server daemon, started as needed (system Python 3 required).
Use `jamsession steer codex <session-id> "<message>"` to redirect active work;
steer also starts idle work. Both keep existing execution settings. A different
owning process receives messages in its own queue; it cannot be steered through
an unrelated controller. Muse may not wake an idle session (and falls back to
the inbox hook for headless `muse exec`). Acceptance is not
an answer. Unloaded custom Codex permission policies fail before sending if they
cannot be restored safely. Claude, Grok, Devin, Antigravity, Cursor, Copilot,
headless Codex (`codex exec`) and headless Muse (`muse exec`) get an inbox note
read mid-run, once `jamsession hooks install <project>` has wired the hooks (it
merges settings and refuses otherwise). Any of them can resume once with explicitly appended
`--resume-with <model> <effort> <read|edit>`, only after the owning process exits.
Native delivery errors never trigger resume. Run `jamsession help message`.
`delivery: queued; execution unconfirmed` means the work may not have started.
An idle desktop owner may leave it pending until its session is focused. Do not resend.

For low-priority notes between sessions on this machine:

```sh
jamsession inbox <recipient-id> write <sender-id> "<note>"
jamsession inbox <my-id> read
```

Notes live in `~/.agents/jamsession/inbox/` and must be addressed to a real
session ID; labels are refused. Reads print then archive notes and expire recognized files older than three days. No session
is woken. Use direct messages for blockers and terminal handoffs; see
`jamsession help inbox`.

For a file reply, agree on a unique completion marker written last, then wait:

```sh
jamsession watch /absolute/reply.txt "REQUEST-42-DONE" --timeout 300
```

It prints the matched reply, or exits 124 on timeout. Existing matches count;
the default wait is 300 seconds. Append `<provider> <session-id>` to send a
notification on match or timeout. For your own live session, prefer foreground
waiting or supported native messaging. See `jamsession help watch` for safe
shell backgrounding and cancellation.

Use `read` for inspection. Antigravity, Copilot, Devin, and Grok warn and
prepend a no-edits instruction instead of enforcing a write boundary. If the
workspace must not change, choose an adapter with enforced read-only access.
Provider-native session metadata and Jam Session temporary output may still
be written outside the workspace. Use `edit` only when the task authorizes
unattended changes. For Antigravity (`agy` or `gemini`), run `jamsession models agy`
for its live catalog; a family such as `neon@latest` selects the variant
matching your effort. `xhigh` is used when the catalog lists a `-xhigh` variant
(`max` maps to it); otherwise both fall back to `high` with a warning. Its native `/usage` reader is
included in `jamsession usage` and `status`. Run `jamsession update` to install
new bundled adapters without changing your config.
Muse supports both modes. `jamsession models muse` and `jamsession list muse`
read its cached local model catalog and session logs, respectively; they do
not query a live Muse service.

## Install workflow skills

List the available skills:

```sh
jamsession skills
```

The installer includes `jamsession-summon-agent` and
`jamsession-get-agent-usage` by default. Ask your coding agent for current
provider usage to get a table of limits, remaining capacity, and reset times.
Devin quota is read from its startup screen; Muse first reads its official
CLI protocol, then its local `/usage` screen if no unexpired observation exists.
Both use system Python 3 without submitting a model prompt.
Muse's windows include provider as-of timestamps, and missing quota
stays explicitly unavailable rather than being guessed.

Install one or all optional skills:

```sh
jamsession skills install jamsession-ping-pong-planning
jamsession skills install jamsession-contrarian-review
jamsession skills install jamsession-ask-agent-panel
jamsession skills install all
```

Remove skills you no longer want:

```sh
jamsession skills uninstall jamsession-ask-agent-panel
jamsession skills uninstall all
```

Only directories named `jamsession-*` are removed, and `all` includes prefixed
skills you wrote yourself. Unrelated skills and `~/.agents/skills/` itself stay.
A `jamsession-*` directory is removed whole, so your own notes inside one go
with it and the command says so.

Run `jamsession help` for the complete CLI contract and `jamsession help
<provider>` for provider-specific behavior.

## Uninstall

Run:

```sh
jamsession uninstall
```

This removes the `~/.local/bin/jamsession` symlink, the `~/.agents/jamsession`
installation tree, and every `jamsession-*` skill directory under
`~/.agents/skills/`. The installation tree includes `jamsession.conf` and any
custom adapters kept inside it.

It leaves `~/.agents` itself, skills outside the `jamsession-` namespace, and a
`~/.local/bin/jamsession` that is not a symlink to this installation. Whatever
it leaves is named on stderr and the command exits 1. Running it again is safe.

Run `jamsession help uninstall` for the exact paths on your machine.
