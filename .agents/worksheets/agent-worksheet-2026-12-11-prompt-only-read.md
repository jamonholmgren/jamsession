# Prompt-only read for adapters without an enforced mode

Status: ACTIVE. Base: 2b495cf4c0e301295135af4bc63d3d675fab15c5.

Use `read` for all bundled adapters. Keep the existing enforced modes in Codex, Claude, Cursor, and Muse. For Antigravity, Copilot, Devin, and Grok, prepend one no-edits instruction and warn on stderr on new and resumed calls. Do not add edit-mode approval bypasses. Leave native trust, approval checks, busy-session checks, and edit behavior in place. Routing forwards the requested access to the adapter.

Validation uses provider CLI stubs and does not spend model quota. Test direct launches, resumes, and routed/failover access. Publish on a review branch, not main.
