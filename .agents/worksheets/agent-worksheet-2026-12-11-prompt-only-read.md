# Prompt-only read for adapters without an enforced mode

Status: COMPLETE. Base: 2b495cf4c0e301295135af4bc63d3d675fab15c5.

Use `read` for all bundled adapters. Keep the existing enforced modes in Codex, Claude, Cursor, and Muse. For Antigravity, Copilot, Devin, and Grok, prepend one no-edits instruction and warn on stderr on new and resumed calls. Do not add edit-mode approval bypasses. Leave native trust, approval checks, busy-session checks, and edit behavior in place. Routing forwards the requested access to the adapter.

Validation uses provider CLI stubs and does not spend model quota. Test direct launches, resumes, and routed/failover access. Publish on a review branch, not main.

The implementation is in PR #6. Bash syntax checks, all 52 failover tests, and the 22-check focused shell extraction passed. The focused checks cover fallback instructions and warnings, no added approval bypass, and a Devin resume. Full shell suite and GitHub checks were pending at handoff. No model calls or merge.
