# Jam Session

_An open-source project by [Jamon Holmgren](https://jamon.dev)._

A tiny CLI your favorite coding agent uses to summon other coding agents, and some useful skills and workflows that this enables.

Spin up any of the agents below and resume their sessions, view usage data, and more.

All in a few small bash scripts.

<img width="800" alt="Example of using Jam Session" src="https://github.com/user-attachments/assets/7cff32a2-f2f4-469c-9b25-b9e5ea8e5900" />

### Supported Agent Providers

* Codex
* Claude Code
* Cursor Agent
* Grok
* Copilot
* Devin
* Muse
* Antigravity (Google's `agy` CLI)
* _any other agent CLI -- just have your agent build an adapter for it!_

**Star this repo if you find it interesting!** I appreciate the support.

**No dependencies.**

## Install

The easiest way is to just tell your agent to install it with this prompt:

```
Install Jam Session by following https://jamsession.jamon.dev/install.md, then onboard me and teach me to use it effectively.
```

[Manual install steps below.](#install-manually)

## How to use Jam Session as a human

I like to have my _agent_ use Jam Session to manage other CLI-based agents.

Currently, we support the providers [listed above](#supported-agent-providers). But here's how I use it.

When I have a task and want agents to talk to each other, I'll use the proper skills associated with that:

* **Agent Panel:** I'll have my agent ask two or more different agents to form a panel to answer a question. They make separate plans and then your agent will combine them into a single response.
* **Council Panel (PPP):** Agents draft independently, then challenge and improve a combined plan. The premium council (Fable, Astra and Neon) is nicknamed **Noble Court**; `jamsession-ping-pong-planning` is its alias. One revision round by default unless you ask for more.
* **Peasant Mob:** Eight parallel analysis lanes, a LOW-effort Sol or Opus synthesizer, and at least two feedback rounds after the initial drafts. Failed members are named and left behind, not replaced. The [skill](skills/jamsession-peasant-mob/SKILL.md) has the roster and limits. It's experimental—not a claim that more agents beat a premium model or cost the same at every effort.
* **Contrarian Review:** Can be combined with the panel or ping-ponging. Introduce a contrarian (adverse) reviewer. I like to use Grok for this, and Opus / Astra as main "adults talking", while this annoying kid Grok tries hard to poke holes in it.
* **Orchestrator:** This is essentially what runs my well-known [Night Shift](https://jamon.dev/night-shift) autonomous work system. Your agent runs workers (or sometimes even managers, who then manage workers) to do autonomous loop work. It can keep checked-in task state with **Agent Worksheet**, and uses the **Individual Worker Workflow**, **Work Over SSH**, and **Use Remote Agent Over SSH** skills, which aren't necessarily intended for you to use directly.
* **Model Recommendations:** If you're using the same providers that I do, this is useful for knowing what I (Jamon) prefer to use for what types of work. Loading it up means you can focus on your work, and the agent will decide what other agents work best for what situations.
* **Agent Comparison:** Use the [comparison kit](skills/jamsession-run-agent-comparison/SKILL.md) to design, run or evaluate controlled trials with reusable prompts, a manifest and blind scoring guidance. Keep quality, process, availability and cost separate. The caller or project chooses the results home; sharing results is a separate decision, and loading the skill does not authorize new runs.
* Your agent will already know to use the **Summon agent** skill to load up and resume the other agent sessions, so it underlies all the others.

## How to use Jam Session as an agent

These instructions are for agents using Jam Session.

### Install manually

Here's the install script:

```sh
curl -fsSL https://jamsession.jamon.dev/install.sh | sh
```

Installs to `~/.agents/jamsession/` and links `~/.local/bin/jamsession`. Never touches your shell startup files.

### Run an agent

```sh
jamsession run <provider> <new|session> <model> <effort> <read|edit> <prompt>

jamsession run codex new sol@latest high read "Review the current diff."
jamsession run claude new opus@latest high edit "Implement the requested change."
jamsession run codex 019abc sol@latest high read "Check the revised diff."
```

Every part is required. Pass a session ID instead of `new` to resume, and `-` as the prompt to read stdin. The reply goes to stdout; session IDs, the session's current token size, and diagnostics go to stderr. Past 250K tokens it suggests handing off to a fresh session.

Routed and tier runs require a nonblank stdout answer. An empty successful turn exits 1 without retrying because it may already have changed files. Direct provider runs may instead use a reply artifact that the caller validates.

A provider refusal (spend, usage or rate limit, quota, or auth failure) exits 75. `run --failover` then retries the same model through its other harnesses, Devin first, ([`models.toml`](models.toml)), then the rest of its tier, skipping pools that `jamsession usage` shows below 25% before trying them, including the one named in the command (`--min-usage 0` tries every pool). That percentage is the longest window: a 5-hour session window does not skip a pool that also has a weekly or monthly window. An account's `min_usage` replaces 25% for that account. When that provider has two or more accounts, those accounts are tried in the order listed in `accounts.toml` before the run moves to another harness. `--allow-lower` permits cheaper tiers and `--lowest-tier efficient` only down to that tier, never costlier ones; if all refuse it exits 75 with no answer. `--avoid=codex,claude` drops those model families on every harness, for a second opinion from a different family. `jamsession route <name>` and `run --route <name>` read a `routes.toml` named by `JAMSESSION_ROUTES`, where a route can name a tier and effort instead of a ladder. A routes file can also name `[archetype.<name>]` rung lists: a route sets `archetype` instead of `rungs` or `tier`, with an optional `effort` for every rung, and a panel can set `from_archetypes` to take each list's first available rung. A route can instead name a model group from [`groups.toml`](groups.toml) (`group = "daily"`, optional `prefer` to move one model first, or `size` for a panel of distinct models); `jamsession route group:<name>` prints one. A group's `balance = N` makes its first N rungs peers: a new run starts on the one with over 10% left whose window resets soonest, then the most left (cached usage), while `prefer`, panels and resumed sessions keep the group order; a resume stays on its own pool to its last percent. Four groups are tiers, best first (`tiers = ["premium", "daily", "efficient", "cheap"]`): `jamsession run daily new edit "<prompt>"` runs a tier in place of a provider, model and effort, starting on its rung that resets soonest with over 10% left. Each rung carries its effort, so Neon at xhigh is premium and at medium is daily; `--failover` puts a model in the tier holding it at that effort, or the cheapest one holding it.

### Accounts

One provider can have several logins. `jamsession accounts add claude personal` creates `~/.claude-personal`, writes `~/.agents/jamsession/accounts.toml`, and prints the one login command (`claude-personal`, then `/login` inside it). Codex (`CODEX_HOME`) and Grok (`GROK_HOME`) work the same way: `jamsession accounts add codex side` installs `codex-side` and prints `codex-side login`, and `jamsession accounts add grok cursor` prints `GROK_HOME=~/.grok-cursor grok login` (with `unify_ask = false` and the inbox hook wired). `--link` symlinks Claude `settings.json` and `skills`, or Codex/Grok `config.toml`, from the default account without replacing files that already exist. `jamsession accounts list` shows each account and its usage. `jamsession accounts wrappers` (re)installs `claude-<name>` and `codex-<name>` for every login account, using each account's own home.

The first account listed for a provider is the default. Each `env` map applies to that one run only. Copy [`accounts.toml.example`](accounts.toml.example) if you would rather edit the file by hand. Jam Session does not overwrite an entry it did not just add.

```sh
jamsession run claude:personal new opus@latest high edit "Use the personal login."
JAMSESSION_CLAUDE_ACCOUNT=personal jamsession run claude new opus@latest high edit "Same selection."
```

A new session records its account in `~/.agents/jamsession/session-accounts.json`. Resume, message and steer use that account again. Naming a different account for a recorded session is refused. With two or more accounts, `jamsession status` and `jamsession usage` report each one separately. One account leaves the row untagged. Bare `recall` searches every account's history directory; `recall provider:account` stays in the named account's history. Codex (`CODEX_HOME`) and Grok (`GROK_HOME`) accounts participate in run, resume, message, usage, status, hooks, recall, and failover the same way. Cursor Agent does not support a separate auth home on macOS (it stores OAuth tokens in fixed macOS Keychain items).

With two or more accounts, and no `account` field in the tiers file, failover tries them in the order listed, then the other harnesses. A tiers via can still name an account; those vias set the order instead. No per-repo pin is required. One account, or no accounts file, leaves the provider argument unchanged. `min_usage = 5` keeps using that account until its longest window is below 5%. `jamsession usage` and `accounts list` lead with the weekly window. Adding another account is `jamsession accounts add` and, when a tiers file names accounts, one more via in that order.

Every new or resumed `run` prints one stderr line with the chosen account's remaining usage and reset time from that cache, for example `jamsession: usage: claude:personal Current week (all models): 72% left, resets Nov 25 at 11am [12m ago]`. When the cached row is older than 30 minutes (`JAMSESSION_USAGE_TTL`, in seconds) the launch starts `jamsession usage <provider>` in the background and does not wait for it, so a later launch shows the new numbers. `JAMSESSION_USAGE_REFRESH=0` turns the refresh off, and `JAMSESSION_USAGE_LINE=0` hides the line.

Naming a bare provider when several accounts exist prints a one-line warning with each account's weekly remaining usage from the last usage cache (`?` when that cache has none; a budgeted account shows spend against its budget) and runs the first account still above its `min_usage` and budget.

An account can take a secret from the macOS Keychain. The value is a service name, read at run time with `security find-generic-password -s <name> -w`, passed only to that run, and never logged or written. A missing item skips the account with one line.

`kind = "api"` with `backend = "claude-cli"` runs headless Claude Code on an API key, in its own `CLAUDE_CONFIG_DIR` (for example `~/.claude-api`), so it does not touch a login session. Each run's `total_cost_usd` is added to that calendar month in `~/.agents/jamsession/spend.json`. `monthly_budget_usd = 500` makes the account unavailable once the month's spend reaches it. `accounts list` and `usage` show the spend against the budget. The backend name is the seam for a later runner; anything other than `claude-cli` is skipped until that runner exists.

```toml
[claude.api]
kind = "api"
backend = "claude-cli"
monthly_budget_usd = 500
env = { CLAUDE_CONFIG_DIR = "~/.claude-api" }
keychain_env = { ANTHROPIC_API_KEY = "jamsession-claude-api" }
```

### Run a local model

Enable `[copilot.local]` in your Jam Session accounts file and choose one of the two `env` lines in [accounts.toml.example](accounts.toml.example). Keep your usual Copilot account first if it should remain the default. The endpoint and model must support streaming and tool calls. The Copilot adapter requires `edit`, which allows unattended workspace changes. See [Copilot CLI model requirements](https://docs.github.com/en/copilot/concepts/copilot-surfaces/copilot-cli).

**Direct endpoint.** Set `COPILOT_PROVIDER_BASE_URL` to the API base URL, including its prefix (usually `/v1`). Supply `COPILOT_PROVIDER_API_KEY` if the server requires authentication. Pass the exact model ID served by the endpoint. To resume, use the session ID printed by the first command.

```sh
jamsession run copilot:local new <model-id> default edit "Summarize the project"
jamsession run copilot:local <session-id> <model-id> default edit "Explain its entry point"
```

**Model registry.** Choose `COPILOT_PROVIDERS_CONFIG` to configure credentials and token budgets per deployment. A populated registry takes precedence over the direct endpoint settings. Save the following example as `~/.agents/jamsession/copilot-local.json` and replace the URL and model ID with those served by your endpoint.

```json
{
  "providers": [
    {
      "name": "local",
      "type": "openai",
      "wireApi": "completions",
      "baseUrl": "http://127.0.0.1:8000/v1",
      "apiKeyCommand": "printenv COPILOT_PROVIDER_API_KEY"
    }
  ],
  "models": [
    {
      "provider": "local",
      "id": "coder",
      "maxContextWindowTokens": 65536,
      "maxPromptTokens": 49152,
      "maxOutputTokens": 16384,
      "capabilities": { "supports": { "toolCalls": true, "streaming": true } },
      "systemMessage": {
        "mode": "customize",
        "sections": { "runtime_instructions": { "action": "remove" } }
      }
    }
  ]
}
```

For an authenticated endpoint, export `COPILOT_PROVIDER_API_KEY` before launching Jam Session, or replace `apiKeyCommand` with a command that prints the credential. Omit that field for an unauthenticated endpoint. The capability flags describe features the model and server already support. See the [Copilot registry reference](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-config-dir-reference).

Set the three limits to match your deployment. This example splits a 65,536-token context window into 49,152 input tokens and 16,384 output tokens. A reasoning model may need a larger output allowance and a correspondingly smaller prompt budget. These settings apply to Copilot requests. A client calling the gateway directly supplies its own output limit.

The `systemMessage` entry keeps the prompt cache warm. Copilot CLI writes a per-session folder path into its system prompt, so without it every new session starts with a different prompt and the server reads all of it again. Removing the `runtime_instructions` section makes the prompt identical across sessions. A new session on a model that is already loaded then starts in about a second instead of tens of seconds. The model no longer sees Copilot's notes about its session folder, such as plan and checkpoint files. This helps only if your server caches prompt prefixes, as llama.cpp does by default.

Here `copilot:local` selects the Jam Session account. The separate argument `local/coder` selects the registry provider named `local` and its model ID `coder`.

```sh
jamsession run copilot:local new local/coder default edit "Summarize the project"
```

### Continue from a worksheet instead of compacting

```sh
jamsession run --worksheet .agents/worksheets/task.md claude new haiku@latest low edit "Continue the task in .agents/worksheets/task.md."
jamsession recall --worksheet .agents/worksheets/task.md "Parse Error"
jamsession recall claude SESSION_ID --entry 212 --around 2
```

`--worksheet` on `run`, `message` and `steer` appends the session, its settings and the exact prompt or message to the worksheet's `## Jam Session log`. When a session grows too large, start a fresh one pointed at the worksheet: it reads the worksheet and repo state, then uses `recall` to copy exact lines (an error, a path, an instruction) from every earlier session instead of trusting a summary. `recall` reads JSONL transcripts and Devin's database without changing them; see `jamsession help recall`.

`read` uses the provider's enforced read-only mode when available. Antigravity, Copilot, Devin, and Grok prepend a no-edits instruction and warn on stderr that they cannot guarantee no edits. The fallback does not add edit-mode approval bypasses. Use an enforced adapter when no writes is a hard requirement. `edit` uses the provider's unattended coding mode. Model and effort are passed through or mapped to provider-supported variants.

### Get Providers, Models, Sessions

For Codex follow-ups, use `run`: it resumes first and waits for the answer.
Only a confirmed busy/ownership refusal falls back to native delivery, once.
Queued work keeps the owner's settings; `read` runs refuse queue fallback.
`message` also starts idle work directly and queues only if busy/owned;
`steer` explicitly redirects active work. Native control needs system Python 3.
Another process's writer lock stays protected. Its queue may wait until you focus
the desktop session. `delivery: queued; execution unconfirmed` is not an answer
or proof that work started. Do not resend an accepted message.
Unloaded custom permission policies fail safely if they cannot be restored.
Other providers report unsupported steering rather than pretending to interrupt.

Follow up on an existing Codex session:

```sh
jamsession run codex SESSION_ID MODEL EFFORT edit "Continue the assigned task."
```

To send an asynchronous note, or contact your own live session:

```sh
jamsession message codex SESSION_ID "Which checkout can I use? Reply to ..."
```

Codex and Muse support native asynchronous messages. Claude, Grok, Devin,
Antigravity, Cursor, Copilot, headless Codex (`codex exec`) and headless Muse
(`muse exec`) get an inbox note read mid-run; `jamsession hooks install <project>`
wires `.claude/settings.json` plus user-level Grok, Antigravity, Codex, Cursor,
Muse and Copilot hooks, and `message` refuses when unwired. Include your return
provider and session ID so the other agent can message back, or agree on a
reply-file path. Any of them can resume once if you append
`--resume-with <model> <effort> <read|edit>` and the session's owning process has
exited. Native send errors never fall back to resume. See `jamsession help message`.

Waiting for a file reply doesn't need another agent call:

```sh
jamsession watch /absolute/reply.txt "REQUEST-42-DONE" --timeout 300
jamsession watch /absolute/reply.txt "REQUEST-42-DONE" codex SESSION_ID
```

The first waits and prints the reply; the second also messages that session on
match or timeout. Use a unique marker written last. Already-arrived replies
count. Default wait is five minutes. For your own live session, use foreground
waiting or native messaging—not resume fallback. Native messaging is not a
guaranteed wake-up; Muse may reject a closed session. `jamsession help watch`
explains backgrounding and cancellation without a daemon.

```sh
jamsession providers
jamsession status
jamsession models cursor # lists models available on cursor agent
jamsession list grok 5 # lists the last 5 grok sessions in this code base (if available)
jamsession which devin SESSION_ID # locates the transcript store and explains read-only access
jamsession init # installs jam session in the current project
```

Bundled: `claude`, `codex`, `copilot`, `cursor`, `grok`, `devin`, `muse`, `antigravity`. `jamsession adapters` is an exact alias for `jamsession providers`. `init` finds the provider executables and writes `~/.agents/jamsession/jamsession.conf`. `status` combines provider readiness with available subscription usage; use `doctor` for focused diagnostics. `which <provider> [session]` reports the provider's local transcript store and safe access instructions. Devin supports `edit` but not guaranteed `read` access. Muse supports both; its `models` and `list` commands read Muse's local model cache and session logs. Codex `models` reads `codex debug models`.

`agy` and `gemini` are aliases for `antigravity`. For example:

```sh
jamsession run agy new neon@latest xhigh edit "Implement the agreed change."
```

This selects the newest Neon in the catalog at the matching effort variant.
`max` maps to `xhigh`; a model with no `-xhigh` variant uses `high` and warns.
An exact ID's effort suffix is replaced, never doubled, and exact IDs are
checked against `agy models`. Antigravity `read` uses the no-edits instruction and
warns because writes are not mechanically blocked. Usage reads native `/usage` without a model turn,
keeping Gemini and Claude/GPT quota separate. Messaging requires explicit
`--resume-with` settings and an exited owner; there is no native queue.

### Codex launch settings

Fresh Codex `edit` runs use the operator's native Codex configuration, not a
Jam Session workspace-write/never preset. CLI `read` always forces read-only/never,
including when the old `JAMSESSION_CODEX_SANDBOX=off` setting is present. Control
read resumes request read-only while retaining saved approval/reviewer policy.

Optional overrides in `jamsession.conf`:

```bash
JAMSESSION_CODEX_PROFILE=automation
JAMSESSION_CODEX_CONFIG=('sandbox_mode="danger-full-access"' 'approval_policy="never"')
```

`JAMSESSION_CODEX_PROFILE` names a readable `$CODEX_HOME/automation.config.toml`
(normally `~/.codex/automation.config.toml`). Missing profiles fail rather than
silently falling back. Native CLI launches use `--strict-config`; unsupported
configuration or a Codex version without that flag fails before work starts.

Explicit `JAMSESSION_CODEX_SANDBOX` beats that array; the array beats the selected
profile/native configuration. Approval policies use the native array. Read mode
wins last. Managed requirements always apply. Native Codex resolves trusted
project, selected profile, user and system configuration in its supported order;
invalid/unsupported configuration fails instead of trying different permissions.

Control resumes keep saved permissions and their cold-start validation. Explicit
launch overrides select native CLI resume up front, where Codex loads/validates
them; no failed policy check triggers this selection. A busy queue keeps the
owner's settings and reports that the requested settings were not applied.
Legacy sandbox `off` selects full-access/never for edit only; `on`/`inherit`
delegate to native defaults. Run `jamsession help configure` for details.

### Codex discovery and delivery

Codex `list [count]` lists recent sessions in the current directory through its
native control server, including headless runs. Output is ID and this controller's
runtime status, not proof of desktop availability. An absent listing does not
invalidate a known ID: use `jamsession which codex SESSION_ID` to locate it.
Listing does not resume work. Message output distinguishes accepted turns from
queued work; neither proves the recipient read or completed the assignment.
Verify a task-specific reply or transcript checkpoint before reporting that.

Cold Codex resumes require verified saved settings. Older ID-less settings do
not poison the history when newer verified settings exist, but cannot restore
permissions themselves or leave an older policy eligible. Foreign IDs,
conflicting headers and unsupported permissions still stop before input.

### Low-priority inbox

Low-priority notes can wait without waking another agent:

```sh
jamsession inbox MANAGER_SESSION_ID write worker-id "Slice A is ready for the next review."
jamsession inbox MY_SESSION_ID read
```

Notes live in one per-user inbox, `~/.agents/jamsession/inbox/`, whatever the
project. The recipient must be a real session ID (Claude, Codex, Grok, Devin or
Antigravity); roles and labels are refused. Read prints then archives notes, and expires
recognized notes older than three days. Use direct messages for blockers and
final handoffs.

### Skills

```sh
jamsession skills
jamsession skills install jamsession-orchestrate-agent-work
jamsession skills install all
jamsession skills uninstall jamsession-orchestrate-agent-work
jamsession skills uninstall all
```

`jamsession-summon-agent` and `jamsession-get-agent-usage` are installed by default. Ask your agent for current usage and it will turn `jamsession usage --json` into a readable table. The rest are opt-in: model recommendations, the council panel (Noble Court), Peasant Mob, contrarian review, agent panels, orchestration, agent worksheets, worker tasks, and SSH.

Install the mob skill with `jamsession skills install jamsession-peasant-mob`,
then ask your agent to use it on a scoped question. It is a skill, not a new
`jamsession` subcommand; provider permissions and approvals still apply.

The optional `jamsession-run-agent-comparison` skill owns the comparison workflow;
the caller owns the results. Loading it does not authorize new runs.

Usage reports include Devin and Muse. Devin reads its startup quota screen;
Muse reads its CLI's last-observed subscription windows, falling back to its
local `/usage` screen when needed. Muse preserves the provider's as-of timestamp;
missing data stays unavailable. Neither reader spends a model prompt or uses a
reset; both use system Python 3.

Uninstalling `all` removes every `jamsession-*` skill directory, including custom ones. It leaves unrelated skills and `~/.agents/skills/` alone.

### Add an adapter

```sh
jamsession make-adapter myprovider
```

Scaffolds `~/.agents/jamsession/adapters/jamsession_myprovider` with the contract documented inline. Won't overwrite without `--force`. Run `jamsession help make-adapter` first and use bundled adapters as examples.

### Update

```sh
jamsession update
```

Refreshes core files, bundled adapters, and installed skills. Leaves your config and custom adapters alone.

### Uninstall

```sh
jamsession uninstall
```

Removes the command, installation tree, and every `jamsession-*` skill. It leaves unrelated files alone and is safe to run twice. Custom adapters and config inside `~/.agents/jamsession/` are removed too.

### Development

```sh
bash tests/test_jamsession.sh
```

Uses fake providers, so no accounts or quota.

## License

[MIT licensed](https://opensource.org/license/mit).
