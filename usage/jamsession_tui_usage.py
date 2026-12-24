#!/usr/bin/env python3
"""Read native quota commands and supported /usage screens, never model turns."""

import codecs
import errno
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import pty
import re
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
from datetime import datetime, timezone
from decimal import Decimal

GROK_TUI_CACHE_TTL_SECONDS = 3600


def stop_process(process: subprocess.Popen) -> None:
    """Do not let a provider stuck exiting hold the quota reader forever."""
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            print("Provider process did not finish exiting after termination", file=sys.stderr)


class Screen:
    """The small ANSI subset used by the supported interactive usage screens."""

    def __init__(self, rows: int = 40, columns: int = 120) -> None:
        self.rows = rows
        self.columns = columns
        self.cells = [[" "] * columns for _ in range(rows)]
        self.row = 0
        self.column = 0
        self.saved_row = 0
        self.saved_column = 0

    def _scroll(self, count: int = 1) -> None:
        for _ in range(max(count, 1)):
            self.cells.pop(0)
            self.cells.append([" "] * self.columns)
        self.row = max(0, self.row - count)

    def _linefeed(self) -> None:
        self.row += 1
        if self.row >= self.rows:
            self._scroll(self.row - self.rows + 1)
            self.row = self.rows - 1

    def _put(self, char: str) -> None:
        if self.column >= self.columns:
            self.column = 0
            self._linefeed()
        self.cells[self.row][self.column] = char
        self.column += 1

    @staticmethod
    def _params(value: str) -> list[int]:
        values = value.lstrip("?>!").split(";")
        return [int(item) if item.isdigit() else 0 for item in values]

    def _erase_display(self, mode: int) -> None:
        if mode == 2:
            for line in self.cells:
                line[:] = [" "] * self.columns
        elif mode == 1:
            for line in self.cells[: self.row]:
                line[:] = [" "] * self.columns
            self.cells[self.row][: self.column + 1] = [" "] * (self.column + 1)
        else:
            self.cells[self.row][self.column :] = [" "] * (self.columns - self.column)
            for line in self.cells[self.row + 1 :]:
                line[:] = [" "] * self.columns

    def _erase_line(self, mode: int) -> None:
        if mode == 1:
            self.cells[self.row][: self.column + 1] = [" "] * (self.column + 1)
        elif mode == 2:
            self.cells[self.row][:] = [" "] * self.columns
        else:
            self.cells[self.row][self.column :] = [" "] * (self.columns - self.column)

    def _csi(self, parameters: str, final: str) -> None:
        values = self._params(parameters)
        first = values[0] if values else 0
        amount = first or 1
        if final in "Hf":
            self.row = max(0, min(self.rows - 1, (values[0] if values else 1) - 1))
            self.column = max(0, min(self.columns - 1, (values[1] if len(values) > 1 else 1) - 1))
        elif final == "A":
            self.row = max(0, self.row - amount)
        elif final == "B":
            self.row = min(self.rows - 1, self.row + amount)
        elif final == "C":
            self.column = min(self.columns - 1, self.column + amount)
        elif final == "D":
            self.column = max(0, self.column - amount)
        elif final == "E":
            self.row = min(self.rows - 1, self.row + amount)
            self.column = 0
        elif final == "F":
            self.row = max(0, self.row - amount)
            self.column = 0
        elif final == "G":
            self.column = max(0, min(self.columns - 1, amount - 1))
        elif final == "d":
            self.row = max(0, min(self.rows - 1, amount - 1))
        elif final == "J":
            self._erase_display(first)
        elif final == "K":
            self._erase_line(first)
        elif final == "S":
            self._scroll(amount)
        elif final == "s" and not parameters:
            self.saved_row, self.saved_column = self.row, self.column
        elif final == "u" and not parameters:
            self.row, self.column = self.saved_row, self.saved_column

    def feed(self, text: str) -> None:
        index = 0
        while index < len(text):
            char = text[index]
            index += 1
            if char == "\x1b":
                if index >= len(text):
                    break
                kind = text[index]
                index += 1
                if kind == "[":
                    start = index
                    while index < len(text) and not ("@" <= text[index] <= "~"):
                        index += 1
                    if index < len(text):
                        self._csi(text[start:index], text[index])
                        index += 1
                elif kind == "]":
                    while index < len(text) and text[index] not in "\a\x1b":
                        index += 1
                    if index < len(text) and text[index] == "\x1b" and index + 1 < len(text) and text[index + 1] == "\\":
                        index += 2
                    else:
                        index += 1
                elif kind in "78":
                    if kind == "7":
                        self.saved_row, self.saved_column = self.row, self.column
                    else:
                        self.row, self.column = self.saved_row, self.saved_column
                elif kind in "()":
                    index += 1
                continue
            if char == "\r":
                self.column = 0
            elif char in "\n\v\f":
                self._linefeed()
            elif char == "\b":
                self.column = max(0, self.column - 1)
            elif char >= " ":
                self._put(char)

    def text(self) -> str:
        return "\n".join("".join(line).rstrip() for line in self.cells)


def grok_screen_usage_text(text: str) -> str | None:
    """Parse Grok's interactive `/usage` modal screen into shared usage lines."""
    # Grok can redraw the `l` in "limit" in an earlier terminal frame. The
    # completed screen still has the same modal and its unique tier label.
    limit = re.search(r"(Weekly|Monthly)\s+(?:l)?imit\s*\(([^)\n│]+)\)", text)
    if not limit:
        return None
    reset = re.search(r"Resets:\s*([^\n│]+)", text[limit.end() :])
    if not reset:
        return None
    between = text[limit.end() : limit.end() + reset.start()]
    percent = re.search(r"\b(\d+(?:\.\d+)?)%", between)
    if not percent:
        return None
    used = float(percent.group(1))
    if not math.isfinite(used) or not 0 <= used <= 100:
        return None
    reset_text = reset.group(1).strip()
    if not reset_text or not re.search(r"\d", reset_text):
        return None
    period = limit.group(1)
    plan = limit.group(2).strip()
    return "\n".join((f"{period} limit ({plan})", f"{percent.group(1)}% used", f"Resets: {reset_text}"))


def visible_usage(provider: str, screen: Screen) -> str | None:
    text = screen.text()
    if provider == "muse":
        # Session token counts are not account quota. Require the whole
        # subscription panel, including the provider's observation stamp.
        panel = text.partition("Subscription ·")[2]
        observed = re.search(r"\bas of\s+([^\n│]+)", panel)
        if not observed:
            return None
        rows = [f"Observed at: {observed.group(1).strip()}"]
        for name, label in (("Current", "Subscription window"), ("Weekly", "Subscription weekly")):
            quota = re.search(rf"\b{name}\s+(\d+(?:\.\d+)?)% used\s*·\s*Resets\s+([^\n│]+)", panel)
            if not quota or not 0 <= float(quota.group(1)) <= 100:
                return None
            rows.extend((label, f"{quota.group(1)}% used", f"Resets: {quota.group(2).strip()}"))
        return "\n".join(rows)
    if provider == "devin":
        return devin_usage_text(text)
    if provider == "grok":
        return grok_screen_usage_text(text)
    plan = re.search(r"\bPlan\b[^\n%]*?(\d+(?:\.\d+)?)%\s+used\b(?:\s*[•·]\s*resets in ([^\n│]+))?", text)
    if plan:
        used = f"{plan.group(1)}% used"
        if plan.group(2):
            # "21 days" becomes the compact "21d" the other providers use, on the
            # used line, since the window parser does not wait for a Copilot reset line.
            used += " · Resets: in " + re.sub(r"(\d+)\s*(d|h|m)[a-z]*", r"\1\2", plan.group(2).strip())
        return "\n".join(("Plan", used))
    return None


DEVIN_WINDOWS = (("Daily", "devin_daily"), ("Weekly", "devin_weekly"))


def devin_usage_text(text: str) -> str | None:
    """Devin's /usage panel: Daily and Weekly windows plus any extra usage balance."""
    rows = []
    for name, bucket in DEVIN_WINDOWS:
        quota = re.search(rf"^\s*{name}\b[^\n%]*?(\d+(?:\.\d+)?)% used\s*·\s*resets in ([^\n│]+)", text, re.MULTILINE)
        if not quota or not 0 <= float(quota.group(1)) <= 100:
            return None
        rows.extend((f"Quota: {bucket}|{name}", f"{quota.group(1)}% used", f"Resets: in {quota.group(2).strip()}"))
    balance = re.search(r"Extra usage balance\s+\$([\d,]+(?:\.\d+)?)", text)
    if balance:
        rows.append(f"Extra usage balance: ${balance.group(1).replace(',', '')}")
    return "\n".join(rows)


def devin_banner_text(text: str) -> str | None:
    """The startup banner's single figure, used only when the /usage panel never renders."""
    quota = re.search(r"([^\n·]+)\s*·\s*(\d+(?:\.\d+)?)%\s+remaining\s*\(resets in ([^)\n]+)\)", text)
    if not quota or not 0 <= float(quota.group(2)) <= 100:
        return None
    used = Decimal(100) - Decimal(quota.group(2))
    return "\n".join((f"Subscription ({quota.group(1).strip()})", f"{used:f}% used", f"Resets: in {quota.group(3).strip()}"))


def visible_claude_models(screen: Screen) -> str | None:
    text = screen.text()
    if "Select model" not in text:
        return None
    choices = []
    for line in text.splitlines():
        match = re.match(r"\s*(?:❯\s*)?(\d+)\.\s+(.+?)\s*$", line)
        if match:
            parts = re.split(r"\s{2,}", match.group(2), maxsplit=1)
            label = re.sub(r"\s*(?:\([^)]*\)|✔).*", "", parts[0]).strip().lower()
            description = parts[1] if len(parts) == 2 else parts[0]
            # Newer pickers name only the family and put its version in the description.
            version = re.match(rf"{re.escape(label)} \d+(?:\.\d+)?(?![\d.])", description, re.IGNORECASE)
            if version:
                label = version.group(0).lower()
            choices.append(f"{label} - {description}")
    footer = re.search(r"enter to (?:set as default|save)", text, re.IGNORECASE)  # the wording's case varies by release
    return "\n".join(choices) if len(choices) >= 2 and footer else None


def command(provider: str, binary: str, directory: str) -> tuple[list[str], dict[str, str]]:
    environment = os.environ.copy()
    if provider == "muse":
        environment["TERM"] = "xterm-256color"
        return [binary, "--no-session-log", "--disable-write", "--disable-shell", "--trust-workspace"], environment
    if provider == "grok":
        environment["TERM"] = "xterm-256color"
        environment["COLORTERM"] = "truecolor"
        environment["GROK_UNIFY_ASK"] = "0"
        return [binary, "--fullscreen", "--no-alt-screen"], environment
    if provider == "claude-models":
        environment["TERM"] = "xterm-256color"
        return [binary, "--permission-mode", "plan"], environment
    if provider == "devin":
        environment["TERM"] = "xterm-256color"
        return [binary, "--permission-mode", "auto", "--respect-workspace-trust", "false"], environment
    environment["TERM"] = "dumb"
    return [binary, "--screen-reader", "--mode", "plan", "-C", directory], environment


def muse_usage_text(usage: dict) -> str | None:
    """Only provider subscription observations count, never session tokens."""
    observed = usage.get("observedAtMs")
    if type(observed) is not int or observed <= 0:
        raise ValueError("invalid Muse observation timestamp")
    stamp = datetime.fromtimestamp(observed / 1000, timezone.utc).isoformat()
    rows = [f"Observed at: {stamp}"]
    for key, label in (("window", "Subscription window"), ("weekly", "Subscription weekly")):
        block = usage.get(key)
        if not isinstance(block, dict):
            raise ValueError("invalid Muse subscription window")
        used, reset = block.get("usedPercent"), block.get("resetsAtMs")
        if type(used) not in (int, float) or not math.isfinite(used) or used < 0 or type(reset) is not int:
            raise ValueError("invalid Muse subscription numbers")
        # Last-observed data can outlive a reset; do not invent the new balance.
        if reset <= time.time() * 1000:
            continue
        reset_text = datetime.fromtimestamp(reset / 1000, timezone.utc).isoformat()
        rows.extend((label, f"{Decimal(str(used)):f}% used", f"Resets: {reset_text}"))
    return "\n".join(rows) if len(rows) > 1 else None


MUSE_CLI_RE = re.compile(r"^(Window|Weekly):\s*([0-9]+(?:\.[0-9]+)?)% used, resets (in [0-9dhm ]+)$")


def muse_cli_usage_text(text: str) -> str | None:
    """`muse usage` prints one line per subscription window, e.g. "Weekly: 97% used, resets in 3d 22h"."""
    rows = []
    for line in text.splitlines():
        match = MUSE_CLI_RE.match(line.strip())
        if match:
            rows.extend((f"Subscription {match.group(1).lower()}", f"{match.group(2)}% used", f"Resets: {match.group(3).strip()}"))
    return "\n".join(rows) or None


def muse_usage(binary: str, timeout: int) -> int:
    """Use the documented MSP read method, with no session or model turn."""
    with tempfile.TemporaryDirectory(prefix="jamsession-muse-usage-") as directory:
        process = subprocess.Popen(
            [binary, "serve", "--no-session-log", "--disable-write", "--disable-shell"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=directory,
        )
        def send(frame: dict) -> None:
            process.stdin.write((json.dumps(frame) + "\n").encode())
            process.stdin.flush()
        try:
            send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "jamsession", "version": "1"}}})
            deadline = time.monotonic() + timeout
            buffer = b""
            while time.monotonic() < deadline:
                ready, _, _ = select.select([process.stdout], [], [], max(0, min(0.2, deadline - time.monotonic())))
                if not ready:
                    continue
                data = os.read(process.stdout.fileno(), 65536)
                if not data:
                    break
                buffer += data
                if len(buffer) > 1024 * 1024:
                    raise ValueError("Muse frame exceeds usage reader limit")
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    frame = json.loads(line)
                    if "error" in frame and frame.get("id") in (1, 2):
                        raise ValueError("Muse usage protocol request failed")
                    if frame.get("id") == 1:
                        if frame.get("result", {}).get("schema", {}).get("version") != 1:
                            raise ValueError("unsupported Muse protocol schema")
                        send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
                        send({"jsonrpc": "2.0", "id": 2, "method": "usage/read", "params": {}})
                    elif frame.get("id") == 2:
                        usage = frame.get("result", {}).get("usage")
                        if usage is None:
                            return 3
                        if not isinstance(usage, dict):
                            raise ValueError("invalid Muse usage result")
                        text = muse_usage_text(usage)
                        if not text:
                            return 3
                        print(text)
                        return 0
            raise ValueError("Muse usage read timed out or host exited")
        finally:
            process.stdin.close()
            stop_process(process)
            process.stdout.close()


ANTIGRAVITY_LIMITS = {"Weekly Limit Remaining": ("weekly", "weekly"), "Five Hour Limit Remaining": ("five_hour", "5-hour")}


def antigravity_usage_text(text: str) -> str | None:
    """The supported print-mode /usage command emits tab-separated quotas, one per model group and limit."""
    quotas = []
    for line in text.splitlines():
        fields = line.split("\t")
        if len(fields) != 4 or fields[1] not in ANTIGRAVITY_LIMITS:
            continue
        label, limit, percent, reset = fields
        if percent == "disabled":  # a 5-hour limit is off while its weekly limit is spent
            continue
        if not label or not re.fullmatch(r"\d+(?:\.\d+)?%", percent):
            return None
        remaining = Decimal(percent[:-1])
        if not 0 <= remaining <= 100:
            return None
        try:
            when = datetime.fromisoformat(reset.replace("Z", "+00:00"))
        except ValueError:
            return None
        quotas.append((label, limit, remaining, reset if when.year > 1970 else ""))
    # A "Quota available" group reports the epoch. Jamon: every group's week resets with Gemini's,
    # so an unset weekly reset borrows another group's; anything else stays not exposed.
    weekly = next((reset for _, limit, _, reset in quotas if limit == "Weekly Limit Remaining" and reset), "")
    rows = []
    for label, limit, remaining, reset in quotas:
        suffix, name = ANTIGRAVITY_LIMITS[limit]
        group = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
        reset = reset or (weekly if suffix == "weekly" else "") or "not exposed"
        rows.extend((f"Quota: {group}_{suffix}|{label} ({name})", f"{100 - remaining:f}% used", f"Resets: {reset}"))
    return "\n".join(rows) if rows else None


AGY_WINDOWS = {"weekly": "Weekly Limit Remaining", "5h": "Five Hour Limit Remaining"}


def antigravity_json_text(payload) -> str | None:
    """`agy usage --json`: each model group's buckets, as the same tab-separated quota lines the text form prints."""
    try:
        groups = payload["command"]["data"]["groups"]
        lines = []
        for group in groups:
            for bucket in group["buckets"]:
                limit = AGY_WINDOWS.get(bucket.get("window"))
                if not limit:
                    continue
                if bucket.get("disabled"):
                    lines.append(f"{group['name']}\t{limit}\tdisabled\t")
                    continue
                fraction = bucket["remaining_fraction"]
                if isinstance(fraction, bool) or not isinstance(fraction, (int, float)) or not 0 <= fraction <= 1:
                    return None
                lines.append(f"{group['name']}\t{limit}\t{round(fraction * 100, 1):g}%\t{bucket.get('reset_time') or '1970-01-01T00:00:00Z'}")
    except (KeyError, TypeError):
        return None
    return antigravity_usage_text("\n".join(lines))


def antigravity_json_usage(binary: str, timeout: int) -> str | None:
    with tempfile.TemporaryDirectory(prefix="jamsession-agy-usage-") as directory:
        try:
            result = subprocess.run([binary, "usage", "--json"], capture_output=True, text=True, timeout=timeout, cwd=directory,
                                    stdin=subprocess.DEVNULL, env={**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"})
        except subprocess.TimeoutExpired:
            return None
    if result.returncode:
        return None
    try:
        return antigravity_json_text(json.loads(result.stdout))
    except ValueError:
        return None


# Claude adds parts between the percentage and the reset ("· day 7 of 7 ·"), so only those two are read.
CLAUDE_LINE = re.compile(r"^(Current session|Current week \([^)]*\)):\s*(\d+(?:\.\d+)?)% used\b(?:.*?·\s*resets\s+(.+))?")


def claude_print_text(payload) -> str | None:
    """`claude -p --output-format json /usage`: its report, as the window lines the screen reader would show."""
    if not isinstance(payload, dict) or payload.get("is_error") or not isinstance(payload.get("result"), str):
        return None
    rows = []
    for line in payload["result"].splitlines():
        found = CLAUDE_LINE.match(line.strip())
        if found:
            rows.extend((found.group(1), f"{found.group(2)}% used", f"Resets: {found.group(3) or 'not exposed'}"))
    return "\n".join(rows) if rows else None


def claude_usage(binary: str, timeout: int) -> int:
    """No model prompt: /usage is a local slash command (0 turns, $0). Runs from an empty folder."""
    with tempfile.TemporaryDirectory(prefix="jamsession-claude-usage-") as directory:
        try:
            result = subprocess.run([binary, "-p", "--output-format", "json", "/usage"], capture_output=True, text=True,
                                    timeout=timeout, cwd=directory, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return 1
    try:
        text = claude_print_text(json.loads(result.stdout)) if result.returncode == 0 else None
    except ValueError:
        text = None
    if not text:
        return 1
    print(text)
    return 0


def antigravity_usage(binary: str, timeout: int) -> int:
    started = time.monotonic()
    text = antigravity_json_usage(binary, timeout)
    if text:
        print(text)
        return 0
    timeout = max(1, math.ceil(timeout - (time.monotonic() - started)))
    # /usage is a native slash command, not a model prompt. Use an empty cwd
    # and no resume flag so existing sessions and repository content stay out.
    with tempfile.TemporaryDirectory(prefix="jamsession-agy-usage-") as directory:
        process = subprocess.Popen(
            [binary, "-p", "/usage", "--print-timeout", f"{timeout}s"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=directory, text=True,
        )
        try:
            try:
                output, _ = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                return 1
            result = antigravity_usage_text(output) if process.returncode == 0 else None
            if result:
                print(result)
                return 0
            return 1
        finally:
            stop_process(process)


def grok_usage_text(payload: dict) -> str | None:
    """Format `grok usage --json` output into the shared usage lines."""
    if not isinstance(payload, dict) or payload.get("status") != "ok":
        return None
    period = payload.get("period")
    if period == "weekly":
        heading = "Weekly limit"
    elif period == "monthly":
        heading = "Monthly limit"
    else:
        return None
    plan = payload.get("plan")
    if isinstance(plan, str) and plan.strip():
        heading = f"{heading} ({plan.strip()})"
    used = payload.get("usedPercent")
    if type(used) not in (int, float) or not math.isfinite(used) or not 0 <= used <= 100:
        return None
    reset = payload.get("resetsAt")
    reset_text = reset.strip() if isinstance(reset, str) and reset.strip() else "not exposed"
    return "\n".join((heading, f"{Decimal(str(used)):f}% used", f"Resets: {reset_text}"))


def _grok_tui_cache_dir() -> Path:
    override = os.environ.get("JAMSESSION_USAGE_CACHE")
    if override:
        return Path(override).expanduser().parent
    return Path.home() / ".cache" / "jamsession"


def _grok_tui_cache_ttl() -> float:
    raw = os.environ.get("JAMSESSION_GROK_TUI_USAGE_TTL")
    if raw is not None:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return float(GROK_TUI_CACHE_TTL_SECONDS)


def _grok_tui_cache_path(binary: str) -> Path:
    grok_home = os.path.realpath(os.path.expanduser(os.environ.get("GROK_HOME") or "~/.grok"))
    bin_path = os.path.realpath(os.path.expanduser(binary))
    digest = hashlib.sha256(f"{bin_path}\0{grok_home}".encode("utf-8")).hexdigest()[:16]
    return _grok_tui_cache_dir() / f"grok-tui-usage-{digest}.json"


def read_grok_tui_cache(binary: str, *, now: float | None = None) -> str | None:
    """Return a fresh cached Grok TUI `/usage` reading for this binary and GROK_HOME."""
    ttl = _grok_tui_cache_ttl()
    if ttl <= 0:
        return None
    try:
        payload = json.loads(_grok_tui_cache_path(binary).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    if not isinstance(payload, dict):
        return None
    checked = payload.get("checked_at")
    text = payload.get("text")
    if not isinstance(checked, (int, float)) or isinstance(checked, bool) or not isinstance(text, str):
        return None
    current = time.time() if now is None else now
    if current - float(checked) >= ttl or current - float(checked) < -300:
        return None
    cleaned = text.strip()
    return cleaned if cleaned and "% used" in cleaned else None


def write_grok_tui_cache(binary: str, text: str, *, now: float | None = None) -> None:
    """Atomically store a Grok TUI `/usage` reading so repeated probes stay fast."""
    path = _grok_tui_cache_path(binary)
    payload = json.dumps(
        {"checked_at": time.time() if now is None else now, "text": text},
        separators=(",", ":"),
    ) + "\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        pass


def _grok_usage_cwd(fallback: str) -> str:
    """Reuse one empty folder outside any repo so Grok's trust prompt only fires once."""
    folder = _grok_tui_cache_dir() / "grok-usage"
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        return str(folder)
    except OSError:
        return fallback


def _format_percent(value: int | float) -> str:
    text = format(Decimal(str(value)).normalize(), "f")
    return "0" if text == "-0" else text


def grok_acp_billing_text(result: dict) -> str | None:
    """Format Grok 1.0.92 ACP `_x.ai/billing` response into shared usage lines."""
    if not isinstance(result, dict):
        return None
    config = result.get("config")
    if not isinstance(config, dict):
        return None
    used = config.get("creditUsagePercent")
    if type(used) not in (int, float) or not math.isfinite(used) or not 0 <= used <= 100:
        return None
    current = config.get("currentPeriod")
    period_type = str(current.get("type") or "").upper() if isinstance(current, dict) else ""
    if "WEEKLY" in period_type:
        heading = "Weekly limit"
    elif "MONTHLY" in period_type:
        heading = "Monthly limit"
    else:
        return None
    tier = result.get("subscription_tier")
    if isinstance(tier, str) and tier.strip():
        heading = f"{heading} ({tier.strip()})"
    raw_end = (current.get("end") if isinstance(current, dict) else None) or config.get("billingPeriodEnd")
    reset_text = "not exposed"
    if isinstance(raw_end, str) and raw_end.strip():
        cleaned = raw_end.strip()
        try:
            parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                reset_text = parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            else:
                reset_text = cleaned
        except ValueError:
            reset_text = cleaned
    return "\n".join((heading, f"{_format_percent(used)}% used", f"Resets: {reset_text}"))


def grok_acp_billing(binary: str, timeout: float) -> int:
    """Read Grok 1.0.92 plan quota over ACP stdio (`_x.ai/billing`), no TUI or model turn."""
    environment = os.environ.copy()
    environment["GROK_UNIFY_ASK"] = "0"
    with tempfile.TemporaryDirectory(prefix="jamsession-grok-acp-") as directory:
        process = subprocess.Popen(
            [binary, "agent", "--no-leader", "stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=directory,
            env=environment,
        )

        def send(frame: dict) -> None:
            process.stdin.write((json.dumps(frame) + "\n").encode())
            process.stdin.flush()

        try:
            send({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": 1, "clientCapabilities": {}},
            })
            deadline = time.monotonic() + timeout
            buffer = b""
            sent_billing = False
            while time.monotonic() < deadline:
                ready, _, _ = select.select([process.stdout], [], [], max(0.0, min(0.2, deadline - time.monotonic())))
                if not ready:
                    if process.poll() is not None:
                        return 3
                    continue
                data = os.read(process.stdout.fileno(), 65536)
                if not data:
                    break
                buffer += data
                if len(buffer) > 1024 * 1024:
                    return 3
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    try:
                        frame = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(frame, dict):
                        continue
                    if frame.get("id") == 1:
                        if "error" in frame or sent_billing:
                            return 3
                        sent_billing = True
                        send({"jsonrpc": "2.0", "id": 2, "method": "_x.ai/billing", "params": {}})
                    elif frame.get("id") == 2:
                        if "error" in frame:
                            return 3
                        text = grok_acp_billing_text(frame.get("result"))
                        if not text:
                            return 3
                        print(text)
                        return 0
            return 3
        except (OSError, ValueError, TypeError, AttributeError):
            return 3
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass
            stop_process(process)
            try:
                process.stdout.close()
            except OSError:
                pass


def grok_usage(binary: str, timeout: int) -> int:
    """Read Grok's plan quota via `grok usage --json`; return 3 when the CLI requires `/usage`."""
    environment = os.environ.copy()
    environment["GROK_UNIFY_ASK"] = "0"
    with tempfile.TemporaryDirectory(prefix="jamsession-grok-usage-") as directory:
        process = subprocess.Popen(
            [binary, "usage", "--json"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=directory,
            env=environment,
            text=True,
        )
        try:
            try:
                output, err = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                return 1
            if process.returncode != 0:
                combined = f"{output}\n{err}".lower()
                if "run /usage inside grok" in combined or "can't show your plan's usage" in combined:
                    return 3
                return 1
            try:
                payload = json.loads(output)
            except ValueError:
                return 1
            result = grok_usage_text(payload)
            if result:
                print(result)
                return 0
            return 1
        finally:
            stop_process(process)


def main() -> int:
    if len(sys.argv) != 4 or sys.argv[1] not in {"grok", "copilot", "claude", "claude-models", "devin", "muse", "antigravity"}:
        return 2
    provider, binary = sys.argv[1:3]
    try:
        timeout = max(1, int(sys.argv[3]))
    except ValueError:
        return 2
    if provider == "grok":
        started = time.monotonic()
        try:
            status = grok_usage(binary, timeout)
        except OSError:
            return 1
        if status != 3:
            return status
        remaining = timeout - (time.monotonic() - started)
        if remaining > 0:
            acp_status = grok_acp_billing(binary, min(remaining, 10.0))
            if acp_status == 0:
                return 0
        cached = read_grok_tui_cache(binary)
        if cached:
            print(cached)
            return 0
        timeout -= time.monotonic() - started
        if timeout <= 0:
            return 3
    if provider == "claude":
        try:
            return claude_usage(binary, timeout)
        except OSError:
            return 1
    if provider == "antigravity":
        try:
            return antigravity_usage(binary, timeout)
        except OSError:
            return 1
    if provider == "muse":
        started = time.monotonic()
        try:
            cli = subprocess.run([binary, "usage"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=min(timeout, 30), check=False)
            text = muse_cli_usage_text(cli.stdout) if cli.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            text = None
        if text:
            print(text)
            return 0
        try:
            status = muse_usage(binary, timeout - (time.monotonic() - started))
        except (OSError, ValueError, TypeError, OverflowError, AttributeError):
            print("Muse usage could not be read through its CLI protocol", file=sys.stderr)
            return 1
        if status != 3:
            return status
        timeout -= time.monotonic() - started
        if timeout <= 0:
            return 3
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    with tempfile.TemporaryDirectory(prefix="jamsession-usage-") as directory:
        process_command, environment = command(provider, binary, directory)
        run_cwd = (
            _grok_usage_cwd(directory)
            if provider == "grok"
            else (directory if provider in {"claude-models", "devin", "muse"} else None)
        )
        try:
            process = subprocess.Popen(
                process_command,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                close_fds=True,
                cwd=run_cwd,
                env=environment,
                # Muse reads /dev/tty rather than stdin. Its disposable PTY
                # must own the child session so input cannot reach our caller.
                preexec_fn=(lambda: (os.setsid(), fcntl.ioctl(slave, termios.TIOCSCTTY, 0))) if provider == "muse" else None,
            )
        except OSError:
            os.close(master)
            os.close(slave)
            return 3 if provider == "grok" else 1
        os.close(slave)
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        screen = Screen()
        deadline = time.monotonic() + timeout
        send_usage_at = time.monotonic() + min(3, timeout / 2)
        usage_keys = iter((b"/usage", b"\r"))
        accepted_trust = provider not in {"copilot", "claude-models"}
        grok_trusted = False
        grok_trust_at = None
        grok_prompt_ready = False
        claude_prompt_ready = False
        sent_usage = False
        dismissed_screen_reader = False
        result = None
        query_tail = b""
        try:
            while time.monotonic() < deadline:
                ready, _, _ = select.select([master], [], [], min(0.2, deadline - time.monotonic()))
                if ready:
                    try:
                        data = os.read(master, 65536)
                    except OSError as error:
                        if error.errno != errno.EIO:
                            raise
                        break
                    if not data:
                        break
                    screen.feed(decoder.decode(data))
                    if provider == "muse":
                        # Declare the PTY's ordinary key encoding. Without a
                        # reply Muse interprets legacy Enter as a line break.
                        queries = query_tail + data
                        for query in re.finditer(rb"\x1b\[(?:\?u|c)", queries):
                            if query.end() > len(query_tail):
                                reply = b"\x1b[?0u" if query.group() == b"\x1b[?u" else b"\x1b[?1;2c"
                                os.write(master, reply)
                        query_tail = queries[-3:]
                    if b"\x1b[6n" in data:
                        os.write(master, f"\x1b[{screen.row + 1};{screen.column + 1}R".encode())
                    trust_text = screen.text()
                    if (
                        provider == "copilot"
                        and not dismissed_screen_reader
                        and "Do you want to remember screen reader mode for future sessions?" in trust_text
                    ):
                        # Escape dismisses the prompt without saving a preference.
                        os.write(master, b"\x1b")
                        dismissed_screen_reader = True
                        sent_usage = False
                        send_usage_at = time.monotonic() + 1.5
                    if provider == "grok":
                        if "Do you trust the contents of this directory?" in trust_text:
                            if not grok_trusted and grok_trust_at is None:
                                grok_trust_at = time.monotonic() + 0.5
                            # Do not send /usage while the trust prompt is up.
                            send_usage_at = time.monotonic() + 3.0
                        elif not grok_prompt_ready and "❯" in trust_text:
                            grok_prompt_ready = True
                            send_usage_at = time.monotonic() + 0.5
                    trust_prompt = (
                        "Yes, I trust this folder" in trust_text
                        if provider == "claude-models"
                        else "Do you trust the files in this folder?" in trust_text
                    )
                    if provider == "claude-models":
                        if "Choose the text style that looks best with your terminal" in trust_text:
                            # The theme picker opens Claude's first-run setup,
                            # which continues into login. Fail fast instead of
                            # driving setup or waiting for the timeout.
                            print(
                                "Claude Code has not finished its first-run setup for this account. "
                                "Run claude interactively once with the same CLAUDE_CONFIG_DIR and complete setup.",
                                file=sys.stderr,
                            )
                            return 1
                        if not claude_prompt_ready and not trust_prompt and "plan mode on" in trust_text:
                            # Claude can open straight to its input prompt with
                            # no folder-trust dialog. Let input settle first.
                            claude_prompt_ready = True
                            send_usage_at = max(send_usage_at, time.monotonic() + 0.5)
                    if not accepted_trust and trust_prompt:
                        # Ink-based TUIs can paint the prompt just before their
                        # input handler is ready. A short settle avoids choosing
                        # Claude's default "No, exit" option by racing startup.
                        time.sleep(0.5)
                        os.write(master, b"\x1b[B\r" if provider == "claude-models" else b"\r")
                        accepted_trust = True
                        send_usage_at = time.monotonic() + 3
                    result = visible_claude_models(screen) if provider == "claude-models" else visible_usage(provider, screen)
                    if result and sent_usage:
                        break
                now = time.monotonic()
                if provider == "grok" and grok_trust_at is not None and not grok_trusted and now >= grok_trust_at:
                    os.write(master, b"\r")
                    grok_trusted = True
                    send_usage_at = now + 1.5
                if (
                    (accepted_trust or claude_prompt_ready)
                    and not sent_usage
                    and now >= send_usage_at
                    and not (provider == "claude-models" and "Yes, I trust this folder" in screen.text())
                ):
                    if provider in {"muse", "grok", "devin"}:
                        # Drain the slash-command menu redraw before submitting.
                        key = next(usage_keys)
                        os.write(master, key)
                        send_usage_at = now + (0.4 if provider == "grok" else 0.2)
                        sent_usage = key == b"\r"
                    else:
                        os.write(master, b"/model\r" if provider == "claude-models" else b"/usage\r")
                        sent_usage = True
            if not result and provider == "devin":
                result = devin_banner_text(screen.text())
            if result:
                if provider == "grok":
                    write_grok_tui_cache(binary, result)
                print(result)
                return 0
            if os.environ.get("JAMSESSION_TUI_DEBUG"):
                print(screen.text(), file=sys.stderr)
            return 3 if provider in {"muse", "grok"} else 1
        finally:
            os.close(master)
            stop_process(process)


if __name__ == "__main__":
    raise SystemExit(main())
