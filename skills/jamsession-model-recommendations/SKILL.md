---
name: jamsession-model-recommendations
description: "Choose agent providers, models and effort using Jamon's recommendations when the caller has not specified them."
---

# Jam Session Model Recommendations

These recommendations are fresh as of December 11, 2026. If that date is more
than two months old, warn that the recommendations could be stale.

Pick a tier, not a model: `jamsession run <tier> <new|session> <read|edit>
<prompt>`. The tier sets model and effort, starts on its rung with the most
usage left, and fails over inside the tier (`--allow-lower` permits cheaper
tiers). Name a provider and model only when the work needs one exact model,
such as a panel seat that must be a different family; take it from the tier's
rungs. `jamsession tiers` lists them; `groups.toml` holds them, best first.
A provider's accounts go best first by usage (over 10% left and resetting
soonest, then the most left, paid API last); an account's `min_usage`
replaces the 5% skip, using the weekly window.

## Tiers

| Tier | Rungs (model effort) |
| --- | --- |
| premium | Fable medium · Astra high · Neon xhigh |
| daily | Neon medium · Opus medium · Sol high · Wonder high |
| efficient | Sonnet high · Terra high · Grok high |
| cheap | SWE max · Luna max · Copilot Fusion high · Haiku max |

Premium, daily and efficient start new work on the rung with over 10% left
whose window resets soonest, then the most left; cheap starts on free SWE.
A resume stays on the pool that started it. Every route is a tier; name a
model only when a human does. Neon runs on Antigravity; its
`read` mode warns and uses a no-edits instruction, not a write guarantee.
Cursor is not used.

## Work

| Work | Tier |
| --- | --- |
| Interactive planning sessions | daily |
| Difficult planning or diagnosis | premium, council ×2 |
| Architecture | premium, council ×2 |
| Performance work | Astra high leads; Neon xhigh and Fable medium check |
| 3D design, planning, implementation | premium |
| UI / UX design planning | premium |
| Analysis, planning, ordinary diagnosis | daily |
| Building new things, ordinary task work | daily |
| Light task work or implementation from a plan | efficient |
| Cheap limited-scope work from a good plan | cheap |
| Contrarian review | efficient with `--avoid=<author's family>` |
| Babysitting external agents | cheap |
| Routine replies and questions | daily |

Performance work names its models (Jamon, December 11, 2026): the lead does the
primary analysis and orchestration (`jamsession run codex new astra@latest high
<read|edit> <prompt>`), and both checkers review its work
(`antigravity ... neon@latest xhigh read`, `claude ... fable@latest medium read`).

"Council ×N" means `jamsession-council-panel` with N revision rounds, its
seats drawn from the tier. Cheap work assumes a good supplied plan: SWE is
free for now, so use it as a limited-scope spider with a clear heuristic
written by a stronger model.

## Peasant Mob

Use `jamsession-peasant-mob` for the requested eight-lane planning/research/
diagnosis workflow; that skill owns its roster.

## New autonomous assignments

In-process Claude Code subagents (the Agent tool) never default to Opus: hand
the work to a `jamsession run <tier>` session, or use latest Sonnet or Haiku
when it must stay in-process. Apply these choices at new assignments or
natural handoffs rather than by restarting productive workers; explicit
restrictions always win.

## Naming models

Always write `<family>@latest`, never a version number; say "latest Opus" in
prose. Jam Session picks the newest version each harness lists. Use an exact ID
from `jamsession models <provider>` only when a person asks for that version or
the harness cannot list its models (Copilot's `mai-code-2`).

| Native agent | Families |
| --- | --- |
| Codex / OpenAI | `astra`, `sol`, `terra`, `luna` |
| Claude / Anthropic | `fable`, `opus`, `sonnet`, `haiku` |
| Grok / xAI | `grok` |
| Devin / Cognition | `swe`, `swe-flash` (both free for now); Fusion combines models |
| Muse / Meta | `wonder`, `spark` |
| Antigravity / Google | `neon` |
| Copilot / GitHub | Fusion and `mai-code-2`; it hosts other providers' models |

Devin, Cursor, Copilot and Antigravity also host other providers' models.

## Notes

* Muse Wonder and Muse Wonder Full are distinct models; keep their roles and
  requested settings separate
* Latest Wonder runs only at high effort
* SWE has low through max; the groups set its effort. Its `-lightning` and
  `-priority` variants are billed, so never pick them by default
* Devin `swe@latest` high is the fallback when Fusion returns
  `resource_exhausted`; routine cheap implementation uses max
* Older versions of a family are poor choices; use one only when a harness has
  nothing newer

Unknown, haven't used enough (do not route to these): Gemini Flash, Carbon,
Argon and Hydrogen; GLM; Kimi; Muse Ember.

Users can copy this skill under another name and maintain their own model
recommendations. Prefer user recommendations over Jamon's if present.
