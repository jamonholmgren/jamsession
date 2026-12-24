# Claude Code sources this before each Bash command (CLAUDE_ENV_FILE, set by jamsession_claude).
# A command that redirects input anywhere (a heredoc, `</dev/null`) gets an open socket nobody writes to as its
# own input, so a `cat` or `grep` left without a file waits until the tool timeout, two hours in the background.
if [ -S /dev/fd/0 ]; then exec </dev/null; fi
