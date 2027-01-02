#!/usr/bin/env python3
"""Tier-based failover, tier runs, routes and the model catalog for jamsession.

Only a provider refusal (adapter exit 75: a spend, usage or rate limit, a quota,
or an auth failure) moves a run to the next candidate. Candidates are the same
model through its other harnesses, then the rest of its tier; a later (cheaper)
tier only with --allow-lower, and never an earlier one.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, replace

# Accounts live beside this file when installed (bin/) and in the repo (usage/).
_ACCOUNTS_DIR = str(Path(__file__).resolve().parent)
if _ACCOUNTS_DIR not in sys.path:
    sys.path.insert(0, _ACCOUNTS_DIR)
import jamsession_accounts as accounts  # noqa: E402

REFUSAL = 75
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
DEFAULT_MIN_USAGE = 5.0
# A 5-hour Claude session is 300 minutes. Anything up to 6 hours is that short
# window. Weekly is 7 days; a monthly window is longer than that.
SHORT_WINDOW_MINUTES = 360
WEEKLY_WINDOW_MINUTES = 10080

try:
    import tomllib
except ImportError:  # Python before 3.11
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment]


class Failure(Exception):
    pass


class Unresolved(Failure):
    """`<family>@latest` has no ID on this harness, or its listing failed with nothing cached."""


# `<family>@latest` resolves per harness to the newest ID its `models` listing
# shows. An ID must be exactly the family pattern plus an optional effort
# suffix, so fast, lightning, mini, thinking, 1m and "default" never qualify.
_VERSION = r"(\d+(?:[.-]\d+)*)"
_EFFORT = r"(?:-(?:none|minimal|low|medium|high|xhigh|max|ultra))?"
FAMILIES = {name: re.compile(pattern.replace("V", _VERSION) + _EFFORT) for name, pattern in {
    "fable": "claude-fable-V", "opus": "claude-opus-V", "sonnet": "claude-sonnet-V", "haiku": "claude-haiku-V",
    "astra": "gpt-V-astra", "sol": "gpt-V-sol", "terra": "gpt-V-terra", "luna": "gpt-V-luna",
    "grok": "grok-V", "wonder": "muse-wonder-V", "spark": "muse-spark-V", "neon": "gemini-V-neon",
    "swe": "swe-V", "swe-flash": "swe-V-flash",
}.items()}
FAMILY_ALIASES = {"swe-2": "swe", "swe-2.1": "swe", "swe-2-flash": "swe-flash"}  # names older routes files use
LATEST_TTL = 3600.0


def family_name(model: str) -> str:
    """The family of `<family>@latest`, or "" for a concrete ID."""
    if "@" not in model:
        return ""
    family, tag = model.split("@", 1)
    family = FAMILY_ALIASES.get(family.lower(), family.lower())
    if tag != "latest" or family not in FAMILIES:
        raise Failure(f"unknown model '{model}'; use <family>@latest with one of: {', '.join(FAMILIES)}")
    return family


def pins() -> dict:
    """models.toml's `[pin]` table: the version `<family>@latest` means here, for when the newest one costs extra."""
    try:
        return load_toml(models_path()).get("pin") or {}
    except Failure:  # no catalog: nothing is pinned, and whoever needs the catalog reports it
        return {}


def family_of_id(model: str) -> str:
    key = model.strip().lower()
    return next((name for name, pattern in FAMILIES.items() if pattern.fullmatch(key)), "")


def newest(listing: str, family: str) -> str:
    """The newest ID in a harness's model listing for `family`, without its effort suffix."""
    pattern, best, best_version = FAMILIES[family], "", ()
    for token in re.findall(r"[a-z0-9][a-z0-9._-]*", listing.lower()):
        match = pattern.fullmatch(token)
        if not match:
            continue
        version = tuple(int(part) for part in re.split(r"[.-]", match.group(1)))
        if version > best_version:
            best, best_version = re.sub(r"-(none|minimal|low|medium|high|xhigh|max|ultra)$", "", token), version
    return best


class Latest:
    """Resolves `<family>@latest` per harness, caching results for LATEST_TTL seconds.
    A failed listing falls back to the last resolved value, however old."""

    def __init__(self, path: Path | None = None, ttl: float | None = None, lister=None):
        self.path = path or Path(os.environ.get("JAMSESSION_LATEST_CACHE")
                                 or os.path.expanduser("~/.cache/jamsession/latest-models.json"))
        self.ttl = float(os.environ.get("JAMSESSION_LATEST_TTL", LATEST_TTL)) if ttl is None else ttl
        self.lister = lister or list_models
        self.listings: dict[str, str | None] = {}

    def load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save(self, cache: dict) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(cache, indent=2) + "\n", encoding="utf-8")
            temporary.replace(self.path)
        except OSError:
            pass  # a resolution that cannot be cached is still right for this run

    def resolve(self, harness: str, model: str) -> str:
        family = family_name(model)
        if not family:
            return model
        if pinned := pins().get(family):
            return pinned
        key = f"{harness}/{family}"
        cache = self.load()
        entry = cache.get(key)
        if entry and time.time() - float(entry.get("at", 0)) < self.ttl:
            return entry["id"]
        if harness not in self.listings:
            try:
                self.listings[harness] = self.lister(harness)
            except (OSError, subprocess.SubprocessError, Failure):
                self.listings[harness] = None
        listing = self.listings[harness]
        if listing is None:
            if entry:
                print(f"note: could not list {harness} models; using last resolved {family}@latest = {entry['id']}",
                      file=sys.stderr)
                return entry["id"]
            raise Unresolved(f"could not list {harness} models to resolve {model}, and none is cached")
        found = newest(listing, family)
        if not found:
            raise Unresolved(f"{harness} does not serve {family}")
        cache[key] = {"id": found, "at": time.time()}
        self.save(cache)
        return found


def list_models(harness: str) -> str:
    adapter_dir = os.environ.get("JAMSESSION_ADAPTER_DIR") or str(Path(__file__).resolve().parent.parent / "adapters")
    adapter = Path(adapter_dir) / f"jamsession_{harness}"
    command = [str(adapter), "models"] if adapter.is_file() else [os.environ.get("JAMSESSION_CLI", "jamsession"), "models", harness]
    # Adapters find their helpers through JAMSESSION_HOME, which the CLI normally exports.
    env = dict(os.environ, JAMSESSION_HOME=os.environ.get("JAMSESSION_HOME") or str(Path(adapter_dir).parent))
    result = subprocess.run(command, capture_output=True, text=True, timeout=120, env=env)
    if result.returncode != 0 or not result.stdout.strip():
        raise Failure(f"{harness} model listing failed")
    return result.stdout


@dataclass
class Candidate:
    provider: str
    model: str
    effort: str
    meter: bool = True
    name: str = ""  # tiers-table model name, when known
    tier: str = ""
    account: str = ""  # empty means the provider's default account, if it has one
    archetype: str = ""  # routes file archetype this rung was copied from

    def provider_arg(self) -> str:
        return f"{self.provider}:{self.account}" if self.account else self.provider

    def label(self) -> str:
        return f"{self.provider_arg()} {self.model} {self.effort}"

    def route_label(self) -> str:
        text = self.label()
        if self.archetype:
            text += f" archetype={self.archetype}"
        if not self.meter:
            text += " meter=false"
        return text


def load_toml(path: Path) -> dict:
    if tomllib is None:
        raise Failure("reading TOML needs Python 3.11 or newer (or the tomli package)")
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise Failure(f"cannot read {path}: {error.strerror}") from None
    except tomllib.TOMLDecodeError as error:
        raise Failure(f"{path}: {error}") from None


def models_path() -> Path:
    for name in ("JAMSESSION_MODELS", "JAMSESSION_TIERS"):  # an old tiers file still works as a catalog
        if os.environ.get(name):
            return Path(os.environ[name])
    here = Path(__file__).resolve().parent
    for candidate in (Path(os.environ.get("JAMSESSION_HOME", "")) / "models.toml", here.parent / "models.toml"):
        if candidate.is_file():
            return candidate
    raise Failure("models.toml not found; reinstall Jam Session or set JAMSESSION_MODELS")


def load_models(path: Path | None = None) -> dict:
    """The model catalog: `[model.<name>] via = [...]`, the harnesses that serve each model."""
    path = path or models_path()
    table = load_toml(path)
    models = table.get("model")
    if not isinstance(models, dict) or not models:
        raise Failure(f"{path}: needs [model.<name>] entries")
    for name, entry in models.items():
        vias = entry.get("via") if isinstance(entry, dict) else None
        if not vias:
            raise Failure(f"{path}: model '{name}' has no via list")
        for via in vias:
            account = via.get("account", "")
            if account and (not isinstance(account, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", account)):
                raise Failure(f"{path}: model '{name}' has an invalid via account '{account}'")
    return table


def normalize(model: str) -> tuple[str, str]:
    """A comparable model key and any effort folded into the ID (Cursor, Devin)."""
    text = model.strip().lower()
    picker = re.fullmatch(r"(opus|sonnet|haiku|fable)[ -](\d+(?:\.\d+)?)", text)
    if picker:
        text = f"claude-{picker.group(1)}-{picker.group(2)}"
    text = re.sub(r"[._ ]", "-", text)
    text = re.sub(r"-fast$", "", text)
    effort = ""
    for suffix in EFFORTS:
        if text.endswith("-" + suffix):
            text, effort = text[: -len(suffix) - 1], suffix
            break
    return text, effort


def find_model(table: dict, provider: str, model: str) -> str:
    family = family_name(model) or family_of_id(model)
    if family in table["model"]:
        return family
    if family:  # an older catalog can key the family by a version, e.g. [model."swe-2.1"]
        named = next((name for name in table["model"] if FAMILY_ALIASES.get(name) == family), "")
        if named:
            return named
    key, _ = normalize(model)
    matches = [name for name, entry in table["model"].items()
               for via in entry["via"] if normalize(via["id"])[0] == key]
    preferred = [name for name in matches
                 if any(via["harness"] == provider for via in table["model"][name]["via"])]
    return (preferred or matches or [""])[0]


def via_candidates(table: dict, name: str, effort: str) -> list[Candidate]:
    return [Candidate(via["harness"], via["id"], via.get("efforts", {}).get(effort, effort),
                      via.get("meter", True), name, "", str(via.get("account") or ""))
            for via in table["model"][name]["via"]]


# --- tiers -------------------------------------------------------------------
# A tier is a group that groups.toml lists in `tiers`, best first. Its rungs carry their own effort,
# so one model can sit in two tiers at different efforts. Failover never moves to an earlier tier.

def tier_names() -> list[str]:
    path = groups_path()
    names = load_toml(path).get("tiers")
    if not isinstance(names, list) or not names or not all(isinstance(item, str) and item for item in names):
        raise Failure(f"{path}: needs a tiers list of group names, best first")
    return names


def tier_name(name: str) -> str:
    """A tier's name; the old letters still work (A is the first tier)."""
    names = tier_names()
    if name in names:
        return name
    if re.fullmatch(r"[A-Z]", name) and ord(name) - ord("A") < len(names):
        return names[ord(name) - ord("A")]
    raise Failure(f"unknown tier '{name}'; tiers: {', '.join(names)}")


def tier_rungs(table: dict, tier: str) -> list[Candidate]:
    """A tier's rungs, tagged with the tier and their catalog model name."""
    return [replace(item, tier=tier, name=find_model(table, item.provider, item.model)) for item in load_group(tier)[0]]


def lower_tiers(tier: str, allow_lower: bool, lowest_tier: str = "") -> list[str]:
    """The tiers after `tier`, when allowed, down to `lowest_tier` (which alone also allows them)."""
    names = tier_names()
    lowest = tier_name(lowest_tier) if lowest_tier else ""
    if not (allow_lower or lowest):
        return []
    index = names.index(tier)
    if lowest and names.index(lowest) <= index:
        return []
    return names[index + 1:names.index(lowest) + 1] if lowest else names[index + 1:]


def home_tier(table: dict, name: str, effort: str) -> str:
    """The tier holding this model at this effort; else the cheapest tier holding it at all, so a
    failover never lands somewhere costlier. "" when no tier holds it."""
    holding = [(tier, item.effort) for tier in tier_names() for item in tier_rungs(table, tier) if item.name == name]
    exact = [tier for tier, rung_effort in holding if rung_effort == effort]
    return exact[0] if exact else (holding[-1][0] if holding else "")


def dedupe(candidates: list[Candidate]) -> list[Candidate]:
    seen: set[tuple] = set()
    kept: list[Candidate] = []
    for item in candidates:
        key = (item.provider, item.account, item.model, item.effort)
        if key not in seen:
            seen.add(key)
            kept.append(item)
    return kept


def expand_accounts(candidates: list[Candidate], *, requested_first: bool) -> list[Candidate]:
    """List a provider's accounts in file order when the tiers file does not name one; rank_accounts then orders them.

    Zero or one account leaves the provider argument unchanged. A via that
    names an account keeps that order instead of expanding.
    """
    if not candidates:
        return candidates
    try:
        loaded = accounts.load()
    except accounts.AccountError:
        return candidates
    source = candidates[1:] if requested_first else candidates
    via_explicit = {item.provider for item in source if item.account}
    result: list[Candidate] = []
    seen: set[tuple] = set()
    for candidate in candidates:
        group = loaded.get(candidate.provider, [])
        if not candidate.account and candidate.provider not in via_explicit and len(group) >= 2:
            clones = [replace(candidate, account=item.name) for item in group]
        else:
            clones = [candidate]
        for clone in clones:
            pool = clone.account or accounts.default_account(clone.provider)
            key = (clone.provider, pool, clone.model, clone.effort)
            if key in seen:
                continue
            seen.add(key)
            result.append(clone)
    return result


def ladder(table: dict, provider: str, model: str, effort: str, allow_lower: bool = False,
           lowest_tier: str = "", account: str = "", ranked: bool = False) -> list[Candidate]:
    """The requested run first, then the same model elsewhere, then the rest of its tier, then lower tiers
    when allowed.

    Two vias are the same pool when their harness and account match. An empty
    account is the provider's default account, so a plain `claude` request is
    not tried again as an explicit default-account via. With two or more
    accounts and no via naming one, each unlabeled candidate becomes one
    candidate per account: in file order, or best first when `ranked`. An
    account the caller named stays first.
    """
    first = Candidate(provider, model, effort, account=account)
    name = find_model(table, provider, model)
    if not name:
        return [first]
    _, folded = normalize(model)
    if effort == "default" and folded:
        effort = folded
    try:
        tier = home_tier(table, name, effort)
    except Failure:
        tier = ""  # no readable tiers: the same model elsewhere still fails over
    first.name, first.tier = name, tier
    for via in table["model"][name]["via"]:
        if via["harness"] == provider and accounts.pools_match(account, str(via.get("account") or ""), provider):
            first.meter = via.get("meter", True)
            break
    rest = [replace(candidate, tier=tier) for candidate in via_candidates(table, name, effort)
            if not (candidate.provider == provider and accounts.pools_match(account, candidate.account, provider))]
    if tier:
        rest += [item for item in tier_rungs(table, tier) if item.name != name]
        for lower in lower_tiers(tier, allow_lower, lowest_tier):
            rest += tier_rungs(table, lower)
    candidates = expand_accounts(dedupe([first] + rest), requested_first=True)
    if not ranked:
        return candidates
    return candidates[:1] + rank_accounts(candidates[1:]) if account else rank_accounts(candidates)


# --- routes ----------------------------------------------------------------

def load_routes() -> dict:
    path = os.environ.get("JAMSESSION_ROUTES")
    if not path:
        raise Failure("set JAMSESSION_ROUTES to a routes.toml file")
    return load_toml(Path(path))


def rung(entry: dict) -> Candidate:
    """One ladder step. `provider` may be `provider:account` (for example `claude:personal`)."""
    provider = str(entry["provider"])
    account = str(entry.get("account") or "")
    if ":" in provider:
        if account:
            raise Failure("route rung names an account twice")
        try:
            provider, account = accounts.split_spec(provider)
        except accounts.AccountError as error:
            raise Failure(str(error)) from None
    return Candidate(provider, entry["model"], entry.get("effort", "default"), entry.get("meter", True), account=account)


def groups_path() -> Path:
    if os.environ.get("JAMSESSION_GROUPS"):
        return Path(os.environ["JAMSESSION_GROUPS"])
    here = Path(__file__).resolve().parent
    for candidate in (Path(os.environ.get("JAMSESSION_HOME", "")) / "groups.toml", here.parent / "groups.toml"):
        if candidate.is_file():
            return candidate
    raise Failure("groups.toml not found; reinstall Jam Session or set JAMSESSION_GROUPS")


def active_entries(entries: list, label: str) -> list[dict]:
    """Filter out rung entries whose optional `until` timestamp has passed."""
    found: list[dict] = []
    for item in entries:
        if not isinstance(item, dict):
            raise Failure(f"{label} rung must be a table")
        try:
            active = accounts.is_active_until(item.get("until"), f"{label}.until")
        except accounts.AccountError as error:
            raise Failure(str(error)) from None
        if active:
            found.append(item)
    return found


def drop_skipped(candidates: list[Candidate]) -> list[Candidate]:
    """Omit candidates whose account has an active `skip_until`."""
    kept: list[Candidate] = []
    for candidate in candidates:
        try:
            skipped = bool(accounts.skip_until_reason(candidate.provider, candidate.account))
        except accounts.AccountError:
            skipped = False
        if not skipped:
            kept.append(candidate)
    return kept


def load_group(name: str) -> tuple[list[Candidate], int, int]:
    """The rungs of `[group.<name>]` in groups.toml in rank order, how many lead as balanced peers, and how many
    leading `first = true` rungs stay ahead of those peers."""
    path = groups_path()
    groups = load_toml(path).get("group") or {}
    table = (groups.get(name) or {}) if isinstance(groups, dict) else {}
    rungs = table.get("rungs") if isinstance(table, dict) else None
    if not isinstance(rungs, list) or not rungs or not all(isinstance(item, dict) for item in rungs):
        known = ", ".join(groups) if isinstance(groups, dict) else "none"
        raise Failure(f"unknown or empty group '{name}' in {path}; known: {known}")
    peers = table.get("balance", 0)
    if isinstance(peers, bool) or not isinstance(peers, int) or peers < 0:
        raise Failure(f"group '{name}' balance must be a count of leading rungs")
    active = active_entries(rungs, f"group '{name}'")
    pinned = next((index for index, item in enumerate(active) if item.get("first") is not True), len(active))
    return [rung(item) for item in active], min(peers, len(active) - pinned), pinned


def group_candidates(name: str) -> list[Candidate]:
    return load_group(name)[0]


# --- balance ---------------------------------------------------------------
# A group's `balance = N` makes its first N rungs peers. A new run starts on the peer
# with over BALANCE_USE_FIRST percent left whose window resets soonest (use it before
# it is lost), then the one with the most left. The accounts serving one rung are ordered the
# same way first (rank_accounts), so a plain `claude` peer stands for its best account; only that
# account moves, and the others stay as fallbacks. A paid API account goes after every plan.

BALANCE_MAX_AGE = 4 * 3600  # an older cached row counts as unread
BALANCE_USE_FIRST = 10.0
MONTHS = {name: index for index, name in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def reset_time(text: str, checked: float) -> float | None:
    """Epoch seconds of a provider's reset text, or None when it says no time we can read.
    Handles ISO times, `2026-12-09 23:27 PST`, `Dec 9 at 11am (America/Los_Angeles)`,
    `December 13, 21:12` and `in 6d 2h`; a zone abbreviation means local time."""
    import datetime
    text = str(text or "").strip()
    relative = re.fullmatch(r"in\s+((?:\d+\s*[dhm]\s*)+)", text, re.I)
    if relative:
        units = {"d": 86400, "h": 3600, "m": 60}
        return checked + sum(int(n) * units[u.lower()] for n, u in re.findall(r"(\d+)\s*([dhm])", relative.group(1), re.I))
    try:
        stamp = datetime.datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
        return (stamp if stamp.tzinfo else stamp.astimezone()).timestamp()
    except ValueError:
        pass
    zone = None
    named = re.search(r"\(([A-Za-z_]+/[A-Za-z_]+)\)", text)
    if named:
        try:
            from zoneinfo import ZoneInfo
            zone = ZoneInfo(named.group(1))
        except Exception:  # an unknown zone falls back to local time
            zone = None
    base = datetime.datetime.fromtimestamp(checked, zone).astimezone(zone) if zone else datetime.datetime.fromtimestamp(checked)
    found = re.match(r"(\d{4})-(\d\d)-(\d\d)[ T](\d\d?):(\d\d)", text)
    if found:
        year, month, day, hour, minute = map(int, found.groups())
        yearless = False
    else:
        found = re.match(r"([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})(?:,|\s+at)?\s+(\d{1,2})(?::(\d\d))?\s*(am|pm)?", text, re.I)
        if not found or found.group(1).lower() not in MONTHS:
            return None
        month, day, hour = MONTHS[found.group(1).lower()], int(found.group(2)), int(found.group(3))
        minute = int(found.group(4) or 0)
        if found.group(5):
            hour = hour % 12 + (12 if found.group(5).lower() == "pm" else 0)
        year, yearless = base.year, True
    try:
        when = base.replace(year=year, month=month, day=day, hour=hour, minute=minute, second=0, microsecond=0)
        if yearless and when.timestamp() < checked - 86400:
            when = when.replace(year=year + 1)
    except ValueError:
        return None
    return when.timestamp()


def balance_rank(candidate: Candidate, usage: "Usage", min_usage: float) -> tuple:
    """Over BALANCE_USE_FIRST left: (0, soonest reset, -left), an unreadable reset after a known one;
    then (1,) unread or stale, (2, -left) known but low, (3,) paid per use, (4,) refused or below its floor.
    Reads the usage cache only; a stale row starts the lock-guarded background refresh."""
    if rung_unavailable(candidate, usage, min_usage):
        return (4,)
    if accounts.is_paid(candidate.provider, candidate.account):
        return (3,)
    if not candidate.meter:
        return (1,)
    rows = usage.rows(candidate.provider, candidate.account)
    checked = [row.get("checked_at") for row in rows]
    ages = [time.time() - float(item) if isinstance(item, (int, float)) and not isinstance(item, bool)
            else usage.age for item in checked]
    age = max((item for item in ages if item is not None), default=None) if rows else None
    if age is not None and age >= accounts.usage_ttl(candidate.provider):
        accounts.refresh_usage_in_background(candidate.provider)  # lock-guarded; never waits
    if age is None or age >= BALANCE_MAX_AGE:
        return (1,)
    windows = quota_windows(candidate.provider, candidate.model,
                            [window for row in rows for window in row.get("windows") or []])
    left = governing_remaining(windows)
    if left is None:
        return (1,)
    if left <= BALANCE_USE_FIRST:
        return (2, -left)
    long_windows = [window for window in windows if isinstance(window, dict) and not is_short_window(window)
                    and isinstance(window.get("remaining_percent"), (int, float))]
    resets = [reset_time(window.get("reset_display"), time.time() - age) for window in long_windows]
    known = [item for item in resets if item is not None and item > time.time() - 3600]
    return (0, min(known) if known else float("inf"), -left)


def balance_order(heads: list[Candidate], min_usage: float) -> list[int]:
    """Indices of `heads` best first (see balance_rank). Ties keep group order."""
    usage = usage_snapshot()
    ranks = [balance_rank(item, usage, min_usage) for item in heads]
    return sorted(range(len(heads)), key=lambda index: ranks[index])


def account_order(candidates: list[Candidate], min_usage: float = DEFAULT_MIN_USAGE) -> list[int]:
    """Indices of `candidates` with the accounts that serve the same provider, model and effort best first, in the
    places those accounts already hold. Everything else stays put."""
    places: dict[tuple, list[int]] = {}
    for index, item in enumerate(candidates):
        places.setdefault((item.provider, item.model, item.effort), []).append(index)
    order = list(range(len(candidates)))
    for group in places.values():
        if len(group) > 1:
            for place, best in zip(group, balance_order([candidates[index] for index in group], min_usage)):
                order[place] = group[best]
    return order


def rank_accounts(candidates: list[Candidate], min_usage: float = DEFAULT_MIN_USAGE) -> list[Candidate]:
    return [candidates[index] for index in account_order(candidates, min_usage)]


def balance(candidates: list[Candidate], rungs: list[Candidate], peers: int, min_usage: float,
            pinned: int = 0) -> list[Candidate]:
    """Keep the `pinned` leading rungs first, then move the best of the next `peers` rungs' first pools up, in rank order."""
    if peers < 2:
        return candidates
    heads: list[int] = []
    for item in rungs[pinned:pinned + peers]:
        found = next((index for index, candidate in enumerate(candidates)
                      if index not in heads and (candidate.provider, candidate.model, candidate.effort)
                      == (item.provider, item.model, item.effort) and (not item.account or candidate.account == item.account)),
                     None)
        if found is not None:
            heads.append(found)
    if len(heads) < 2:
        return candidates
    order = balance_order([candidates[index] for index in heads], min_usage)
    first = [index for index in range(min(heads)) if index not in heads]  # pinned rungs (and their accounts) lead
    return ([candidates[index] for index in first] + [candidates[heads[index]] for index in order]
            + [item for index, item in enumerate(candidates) if index not in heads and index not in first])


# --- sessions a route started ----------------------------------------------
# A route run records which pool owns each new session, so a resume goes back to it.

ROUTE_SESSION_DAYS = 30


def route_session_file(session: str) -> Path:
    """One small file per session (its owner's provider argument), so parallel runs never drop each other's."""
    folder = Path(os.environ.get("JAMSESSION_ROUTE_SESSIONS")
                  or os.path.expanduser("~/.cache/jamsession/route-sessions"))
    return folder / re.sub(r"[^A-Za-z0-9._-]", "_", session)[:200]


def remember_route_session(session: str, candidate: Candidate) -> None:
    path = route_session_file(session)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temporary.write_text(candidate.provider_arg() + "\n", encoding="utf-8")
        temporary.replace(path)
        cutoff = time.time() - ROUTE_SESSION_DAYS * 86400
        for old in path.parent.iterdir():
            if old.stat().st_mtime < cutoff:
                old.unlink(missing_ok=True)
    except OSError:
        pass  # a lost record only means a later resume follows group order


def route_session_owner(session: str) -> str:
    try:
        return route_session_file(session).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def session_owner(session: str, candidates: list[Candidate]) -> str:
    """The pool a session belongs to: its route record, else the account it was recorded under."""
    owner = route_session_owner(session)
    for provider in dict.fromkeys(item.provider for item in candidates):
        if owner:
            break
        account = accounts.lookup(provider, session)
        owner = f"{provider}:{account}" if account else ""
    return owner


def owner_first(candidates: list[Candidate], session: str) -> tuple[list[Candidate], bool]:
    """A resumed route session goes back to the pool that started it, when known, even after the route
    stops listing that account. Returns the candidates and whether the first may resume the session."""
    owner = session_owner(session, candidates) if session != "new" else ""
    if not owner:
        return candidates, True
    found = next((item for item in candidates if item.provider_arg() == owner), None)
    provider, _, account = owner.partition(":")
    peer = next((item for item in candidates if item.provider == provider), None)
    if found is None and peer is not None and account:
        # A session keeps the account it started with; the route's accounts choose where new sessions start.
        found = replace(peer, account=account)
        candidates = [found] + candidates
        print(f"failover: session {session} stays on {owner}, which route no longer lists", file=sys.stderr)
    found = found or peer
    if found is None:
        return candidates, False
    return [found] + [item for item in candidates if item is not found], True


def apply_prefer(candidates: list[Candidate], prefer) -> list[Candidate]:
    """Move the rungs matching `prefer` (model, optional provider) to the front, with its effort if given.
    A preference the group does not hold becomes a new first rung."""
    if not prefer:
        return candidates
    if not isinstance(prefer, dict) or not prefer.get("model"):
        raise Failure("prefer needs at least a model")
    wanted = rung({"provider": prefer.get("provider", "-"), **prefer})
    effort = str(prefer["effort"]) if prefer.get("effort") else ""
    matches = [item for item in candidates if item.model == wanted.model
               and (not prefer.get("provider") or (item.provider, item.account) == (wanted.provider, wanted.account)
                    or (item.provider == wanted.provider and not wanted.account))]
    if not matches:
        if not prefer.get("provider"):
            raise Failure(f"prefer model '{wanted.model}' is not in the group; name its provider too")
        return [wanted] + candidates
    front = [replace(item, effort=effort) if effort else item for item in matches]
    return front + [item for item in candidates if item not in matches]


def archetype_tables(routes: dict) -> dict:
    found = routes.get("archetype") or {}
    if not isinstance(found, dict):
        raise Failure("archetype entries must be tables")
    return found


def archetype_candidates(name: str, routes: dict) -> list[Candidate]:
    """The rungs of `[archetype.<name>]`, in file order; `group:<name>` is that group's ladder."""
    if name.startswith("group:"):
        return group_candidates(name[len("group:"):])
    entry = archetype_tables(routes).get(name)
    if not isinstance(entry, dict):
        known = ", ".join(archetype_tables(routes)) or "none"
        raise Failure(f"unknown archetype '{name}'; known: {known}")
    rungs = entry.get("rungs")
    if not isinstance(rungs, list) or not rungs:
        raise Failure(f"archetype '{name}' needs rungs")
    return [rung(item) for item in active_entries(rungs, f"archetype '{name}'")]


def route_effort(route: dict) -> str:
    """A route-level effort override, or "" when the rungs keep their own."""
    if "effort" not in route:
        return ""
    effort = route["effort"]
    if not isinstance(effort, str) or not effort.strip():
        raise Failure("route effort must be a name")
    return effort


def harness_effort(candidate: Candidate, effort: str, table: dict) -> str:
    """Map `effort` the way this harness's tiers via does. Unlisted efforts pass through."""
    name = find_model(table, candidate.provider, candidate.model)
    if not name:
        return effort
    fallback = None
    for via in table["model"][name]["via"]:
        if via["harness"] != candidate.provider:
            continue
        mapped = str((via.get("efforts") or {}).get(effort, effort))
        via_account = str(via.get("account") or "")
        if accounts.pools_match(candidate.account, via_account, candidate.provider):
            return mapped
        if fallback is None:
            fallback = mapped
    return fallback if fallback is not None else effort


def with_effort(candidates: list[Candidate], effort: str) -> list[Candidate]:
    if not effort:
        return candidates
    table = load_models()
    return [replace(item, effort=harness_effort(item, effort, table)) for item in candidates]


def tag_archetype(candidates: list[Candidate], name: str) -> list[Candidate]:
    return [replace(item, archetype=name) for item in candidates]


def usage_snapshot() -> "Usage":
    """Usage already on disk. This never launches a provider or `jamsession usage`."""
    usage = Usage(os.environ.get("JAMSESSION_CLI", "jamsession"), live=False)
    usage.report = {}
    raw = os.environ.get("JAMSESSION_USAGE_JSON")
    path = Path(raw) if raw else accounts.usage_cache_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        usage.age = max(0.0, time.time() - path.stat().st_mtime)
    except (OSError, json.JSONDecodeError, UnicodeError):
        return usage
    if isinstance(data, dict):
        usage.report = data
    return usage


def pool_of(candidate: Candidate) -> tuple[str, str]:
    return candidate.provider, candidate.account or accounts.default_account(candidate.provider)


def rung_unavailable(candidate: Candidate, usage: "Usage", min_usage: float) -> bool:
    """True when this pool is refused or below its usage floor.

    Refused means the account cannot run (budget, keychain, unknown backend,
    or an account name that is not in the accounts file). Unknown usage is
    still available.
    """
    try:
        reason = accounts.unavailable_reason(candidate.provider, candidate.account)
    except accounts.AccountError:
        return True
    if reason:
        return True
    return bool(skip_reason(candidate, usage, min_usage))


def panel_from_archetypes(names, routes: dict, effort: str, min_usage: float, size: int) -> list[Candidate]:
    """Each archetype's first available rung, one pool apiece, up to `size`."""
    if not isinstance(names, list) or not all(isinstance(item, str) and item for item in names):
        raise Failure("from_archetypes must be a list of archetype names")
    usage = usage_snapshot()
    seen: set[tuple[str, str]] = set()
    picked: list[Candidate] = []
    for name in names:
        if len(picked) >= size:
            break
        for candidate in with_effort(archetype_candidates(name, routes), effort):
            candidate = replace(candidate, archetype=name)
            key = pool_of(candidate)
            if key in seen or rung_unavailable(candidate, usage, min_usage):
                continue
            picked.append(candidate)
            seen.add(key)
            break
    return picked


def panel_from_ladder(candidates: list[Candidate], min_usage: float, size: int) -> list[Candidate]:
    """The first available rung of each distinct model, one pool apiece, up to `size`."""
    usage = usage_snapshot()
    pools: set[tuple[str, str]] = set()
    models: set[str] = set()
    picked: list[Candidate] = []
    for candidate in candidates:
        if len(picked) >= size:
            break
        key = pool_of(candidate)
        if candidate.model in models or key in pools or rung_unavailable(candidate, usage, min_usage):
            continue
        picked.append(candidate)
        pools.add(key)
        models.add(candidate.model)
    return picked


def expand_route(name: str, balanced: bool = True, allow_lower: bool = False, lowest_tier: str = "") -> dict:
    """A route's candidates. `balanced` False keeps a group's rank order and accounts.toml order (a resumed session);
    so does the route's `balance = false`, while `balance = "accounts"` keeps only the providers in rank order.
    `allow_lower` and `lowest_tier` add the tiers below a tier route, as the route's own keys do."""
    path = os.environ.get("JAMSESSION_ROUTES")
    if name.startswith("group:"):  # a group runs as its own route; no routes file needed
        routes, route = {}, {"group": name[len("group:"):]}
    else:
        routes = load_routes()
        route = routes.get("route", {}).get(name) if isinstance(routes.get("route"), dict) else None
    if route is None:
        known = routes.get("route", {}) if isinstance(routes.get("route"), dict) else {}
        raise Failure(f"route '{name}' is not in {path}; known: {', '.join(known)}")
    defaults = routes.get("defaults", {}) if isinstance(routes.get("defaults"), dict) else {}
    result = {"name": name, "skip_below_usage": float(route.get("skip_below_usage", defaults.get("skip_below_usage", DEFAULT_MIN_USAGE)))}
    prefer = route.get("prefer")
    named = isinstance(prefer, dict) and (prefer.get("account") or ":" in str(prefer.get("provider") or ""))
    steady = not balanced or named or route.get("balance", True) is False  # keep the accounts in listed order

    def order(found: list[Candidate]) -> list[Candidate]:
        return found if steady else rank_accounts(found, result["skip_below_usage"])

    if "from_archetypes" in route:
        names = route["from_archetypes"]
        size = int(route.get("size", len(names) if isinstance(names, list) else 0))
        result.update(kind="panel", size=size, candidates=panel_from_archetypes(
            names, routes, route_effort(route), result["skip_below_usage"], size))
    elif "from" in route:
        result.update(kind="panel", size=int(route.get("size", len(route["from"]))),
                      candidates=drop_skipped([rung(entry) for entry in active_entries(route["from"], f"route '{name}'")]))
    elif "group" in route or "tier" in route:
        group = route.get("group") or route.get("tier")
        if not isinstance(group, str) or not group:
            raise Failure("group must be a name")
        if "tier" in route:
            group = tier_name(group)
        rungs, peers, pinned = load_group(group)
        rungs = tag_archetype(with_effort(rungs, route_effort(route)), f"group:{group}")
        candidates = order(drop_skipped(expand_accounts(apply_prefer(rungs, prefer), requested_first=False)))
        # A preference, a panel, a route that opts out, or a resume keeps the group's order.
        if balanced and not prefer and "size" not in route and route.get("balance", True) not in (False, "accounts"):
            candidates = balance(candidates, rungs, peers, result["skip_below_usage"], pinned)
        if "size" in route:
            size = int(route["size"])
            result.update(kind="panel", size=size,
                          candidates=panel_from_ladder(candidates, result["skip_below_usage"], size))
        else:
            lowest = str(route.get("lowest_tier") or lowest_tier)
            if (allow_lower or route.get("allow_lower") or lowest) and group in tier_names():
                lower = [item for tier in lower_tiers(group, True, lowest)
                         for item in tag_archetype(load_group(tier)[0], f"group:{tier}")]
                candidates = dedupe(candidates + order(drop_skipped(expand_accounts(
                    with_effort(lower, route_effort(route)), requested_first=False))))
            result.update(kind="ladder", candidates=candidates)
    elif "archetype" in route:
        archetype = route["archetype"]
        if not isinstance(archetype, str) or not archetype:
            raise Failure("archetype must be a name")
        candidates = tag_archetype(with_effort(archetype_candidates(archetype, routes), route_effort(route)), archetype)
        result.update(kind="ladder", candidates=order(drop_skipped(expand_accounts(candidates, requested_first=False))))
    elif "rungs" in route:
        candidates = order(drop_skipped(expand_accounts(
            [rung(entry) for entry in active_entries(route["rungs"], f"route '{name}'")], requested_first=False)))
        peers = route.get("balance")
        if balanced and isinstance(peers, int) and not isinstance(peers, bool) and peers >= 2:
            # The first N pools, accounts expanded, are peers: a plain `codex` rung starts on whichever account has room.
            heads = candidates[:peers]
            candidates = [heads[index] for index in balance_order(heads, result["skip_below_usage"])] + candidates[peers:]
        result.update(kind="ladder", candidates=candidates)
    else:
        raise Failure(f"route '{name}' needs group, rungs, from, from_archetypes, archetype, or tier")
    return result


# --- usage windows ---------------------------------------------------------

def window_minutes(window: dict) -> int | None:
    """Duration in minutes when the window names one, else a known class."""
    raw = window.get("window_minutes")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
        return int(raw)
    blob = f"{window.get('bucket_id') or ''} {window.get('label') or ''}".lower()
    if "current_session" in blob or "current session" in blob:
        return 300
    if "week" in blob:
        return WEEKLY_WINDOW_MINUTES
    if "month" in blob:
        return 43200
    return None


def is_short_window(window: dict) -> bool:
    """A 5-hour session window. It never makes an account unavailable."""
    minutes = window_minutes(window)
    if minutes is not None and minutes <= SHORT_WINDOW_MINUTES:
        return True
    return str(window.get("bucket_id") or "") == "current_session"


def is_fable_window(window: dict) -> bool:
    return "fable" in f"{window.get('bucket_id') or ''} {window.get('label') or ''}".lower()


def quota_windows(provider: str, model: str, windows) -> list:
    """The windows that meter `model`. Antigravity meters Claude/GPT models and Gemini models in
    separate groups (bucket ids start with the group name). Claude's Fable week meters only Fable;
    every Claude model counts toward its all-models week. Other providers use every window."""
    windows = [window for window in windows if isinstance(window, dict)]
    if provider == "claude" and "fable" not in (model or "").lower():
        return [window for window in windows if not is_fable_window(window)]
    if provider != "antigravity" or not model:
        return windows
    group = "claude_and_gpt" if re.search(r"claude|gpt|opus|sonnet|haiku|fable", model.lower()) else "gemini"
    def bucket(window: dict) -> str:
        return re.sub(r"[^a-z0-9]+", "_", str(window.get("bucket_id") or "").lower()).strip("_")
    mine = [window for window in windows if bucket(window).startswith(group)]
    return mine or windows


def governing_remaining(windows) -> float | None:
    """Remaining percent of the longest window, ignoring a short session window.

    When several windows share that longest duration, the lowest of them counts.
    A report that has only a short window does not skip the account.
    """
    known: list[tuple[int, float]] = []
    unknown: list[float] = []
    for window in windows:
        if not isinstance(window, dict):
            continue
        remaining = window.get("remaining_percent")
        if isinstance(remaining, bool) or not isinstance(remaining, (int, float)):
            continue
        if is_short_window(window):
            continue
        minutes = window_minutes(window)
        if minutes is None:
            unknown.append(float(remaining))
        else:
            known.append((minutes, float(remaining)))
    if known:
        longest = max(item[0] for item in known)
        return min(item[1] for item in known if item[0] == longest)
    if unknown:
        return min(unknown)
    return None


def _window_rank(window) -> int:
    """0 weekly, 1 other long windows, 2 a short session window."""
    if not isinstance(window, dict):
        return 1
    minutes = window_minutes(window)
    blob = f"{window.get('bucket_id') or ''} {window.get('label') or ''}".lower()
    if "week" in blob or (minutes is not None and 1440 < minutes <= 20160):
        return 0
    if is_short_window(window):
        return 2
    return 1


def order_windows(windows: list) -> list:
    """Weekly windows first, then other long windows, then a short session window."""
    indexed = list(enumerate(windows))
    indexed.sort(key=lambda item: (_window_rank(item[1]), item[0]))
    return [window for _, window in indexed]


def order_window_text(raw: str) -> str:
    """Reorder a comma-separated JSON object list without rewriting numbers.

    `json.dumps` would turn `0.000001` into `1e-06`.
    """
    parts = _split_json_objects(raw)
    if len(parts) < 2:
        return raw.strip()
    try:
        parsed = [json.loads(part) for part in parts]
    except json.JSONDecodeError:
        return raw.strip()
    order = sorted(range(len(parts)), key=lambda index: (_window_rank(parsed[index]), index))
    return ",".join(parts[index] for index in order)


def _split_json_objects(raw: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    quoted = False
    escaped = False
    start = None
    for index, char in enumerate(raw):
        if escaped:
            escaped = False
            continue
        if char == "\\" and quoted:
            escaped = True
            continue
        if char == '"':
            quoted = not quoted
            continue
        if quoted:
            continue
        if char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0 and start is not None:
                parts.append(raw[start:index + 1])
                start = None
    return parts


# --- usage -----------------------------------------------------------------

class Usage:
    """Cached or per-provider `jamsession usage <provider> --json`, read only for providers checked."""

    def __init__(self, cli: str, *, live: bool = True):
        self.cli, self.report = cli, None
        self.live = live
        self.age: float | None = None  # seconds since a snapshot file was written
        self._provider_rows: dict[str, list[dict]] = {}

    def load(self) -> dict:
        if self.report is None:
            self.report = {}
            try:
                if os.environ.get("JAMSESSION_USAGE_JSON"):
                    text = Path(os.environ["JAMSESSION_USAGE_JSON"]).read_text(encoding="utf-8")
                    self.report = json.loads(text)
            except (OSError, ValueError):
                print("failover: usage unreadable; treating every pool as available", file=sys.stderr)
        return self.report

    @staticmethod
    def _cached_provider_rows(provider: str) -> list[dict] | None:
        path = accounts.usage_cache_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            mtime = path.stat().st_mtime
        except (OSError, ValueError, UnicodeError):
            return None
        if not isinstance(data, dict) or not isinstance(data.get("providers"), list):
            return None
        matched = [row for row in data["providers"] if isinstance(row, dict) and row.get("agent") == provider]
        if not matched:
            return None
        ttl = accounts.usage_ttl(provider)
        now = time.time()
        for row in matched:
            checked = row.get("checked_at")
            stamp = float(checked) if isinstance(checked, (int, float)) and not isinstance(checked, bool) else mtime
            if now - stamp >= ttl:
                return None
        return matched

    def _provider(self, provider: str) -> list[dict]:
        if not self.live or os.environ.get("JAMSESSION_USAGE_JSON"):
            return [row for row in self.load().get("providers", [])
                    if isinstance(row, dict) and row.get("agent") == provider]
        if provider in self._provider_rows:
            return self._provider_rows[provider]
        cached = self._cached_provider_rows(provider)
        if cached is not None:
            self._provider_rows[provider] = cached
            return cached
        fetched: list[dict] = []
        try:
            print(f"failover: reading {provider} usage to skip low pools", file=sys.stderr)
            text = subprocess.run([self.cli, "usage", provider, "--json"], capture_output=True, text=True,
                                  timeout=120).stdout
            data = json.loads(text)
            if isinstance(data, dict) and isinstance(data.get("providers"), list):
                fetched = [row for row in data["providers"] if isinstance(row, dict) and row.get("agent") == provider]
        except (OSError, ValueError, subprocess.SubprocessError):
            print(f"failover: {provider} usage unreadable; treating pool as available", file=sys.stderr)
        self._provider_rows[provider] = fetched
        return fetched

    def lowest(self, provider: str, account: str = "", model: str = "") -> float | None:
        """Remaining percent of the longest window; None when unread or only short.

        An empty account is the default account when usage rows are tagged,
        and the untagged provider row when they are not. A 5-hour session
        window does not count when a weekly or monthly window is present.
        """
        windows = [window for row in self.rows(provider, account) for window in row.get("windows", [])]
        return governing_remaining(quota_windows(provider, model, windows))

    def rows(self, provider: str, account: str = "") -> list[dict]:
        """This pool's readable usage rows; an empty account is the default account (or the untagged row)."""
        rows = [row for row in self._provider(provider) if row.get("status") == "ok"]
        if account:
            return [row for row in rows if (row.get("account") or "") == account]
        default = accounts.default_account(provider)
        tagged = [row for row in rows if default and (row.get("account") or "") == default]
        return tagged or [row for row in rows if not (row.get("account") or "")]


# --- run -------------------------------------------------------------------

LAST_SESSION: dict[str, str] = {}  # the `session:` line of the latest attempt


def attempt(cli: str, worksheet: str, candidate: Candidate, session: str, access: str, prompt: bytes,
            remember: bool = False, stream: bool = False) -> tuple[int, bytes]:
    command = ([cli, "run"] + (["--stream"] if stream else [])
               + (["--worksheet", worksheet] if worksheet else [])
               + [candidate.provider_arg(), session, candidate.model, candidate.effort, access, "-"])
    # The selector that chose the first account must not veto a later account.
    env = os.environ.copy()
    env.pop(accounts.env_var(candidate.provider), None)
    # This child is the ladder, not the caller's choice. A bare default pool
    # must not warn again or switch to a later account.
    env["JAMSESSION_FAILOVER_STEP"] = "1"
    if stream:
        env["JAMSESSION_STREAM"] = "1"
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        emitted_any = False
        emitted_nonwhite = False

        def feed() -> None:
            try:
                process.stdin.write(prompt)
                process.stdin.close()
            except BrokenPipeError:
                pass

        def pump_stdout() -> None:
            nonlocal emitted_any, emitted_nonwhite
            try:
                while True:
                    chunk = process.stdout.read1(4096)
                    if not chunk:
                        break
                    emitted_any = True
                    if not emitted_nonwhite and chunk.strip():
                        emitted_nonwhite = True
                    sys.stdout.buffer.write(chunk)
                    sys.stdout.buffer.flush()
            finally:
                process.stdout.close()

        writer = threading.Thread(target=feed, daemon=True)
        reader = threading.Thread(target=pump_stdout, daemon=True)
        writer.start()
        reader.start()
        LAST_SESSION.clear()
        for line in process.stderr:
            if line.startswith(b"session: "):
                LAST_SESSION["id"] = line[len(b"session: "):].decode(errors="replace").strip()
                if remember and LAST_SESSION["id"]:  # now, so a run stopped midway can still be resumed
                    remember_route_session(LAST_SESSION["id"], candidate)
            sys.stderr.buffer.write(line)
            sys.stderr.buffer.flush()
        reader.join()
        status = process.wait()
        writer.join()
        return status, (b"x" if emitted_nonwhite else (b" " if emitted_any else b""))

    with tempfile.TemporaryFile() as reply:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=reply, stderr=subprocess.PIPE, env=env)

        def feed() -> None:
            try:
                process.stdin.write(prompt)
                process.stdin.close()
            except BrokenPipeError:
                pass

        writer = threading.Thread(target=feed, daemon=True)
        writer.start()
        LAST_SESSION.clear()
        for line in process.stderr:
            if line.startswith(b"session: "):
                LAST_SESSION["id"] = line[len(b"session: "):].decode(errors="replace").strip()
                if remember and LAST_SESSION["id"]:  # now, so a run stopped midway can still be resumed
                    remember_route_session(LAST_SESSION["id"], candidate)
            sys.stderr.buffer.write(line)
            sys.stderr.buffer.flush()
        status = process.wait()
        writer.join()
        reply.seek(0)
        return status, reply.read()


def grok_out_of_credit(account: str = "") -> bool:
    """The Grok adapter's marker for a spent balance (HTTP 402), within its one-hour hold."""
    override = os.environ.get("JAMSESSION_GROK_NO_CREDIT_MARK")
    if override:
        marks = [Path(override)]
    else:
        home = Path(os.environ.get("JAMSESSION_HOME") or Path.home() / ".agents" / "jamsession")
        pool = account or accounts.default_account("grok")
        if pool:
            marks = [home / "state" / f"grok-out-of-credit-{pool}"]
            if not account:
                marks.append(home / "state" / "grok-out-of-credit")
        else:
            marks = [home / "state" / "grok-out-of-credit"]
    hold = float(os.environ.get("JAMSESSION_GROK_NO_CREDIT_HOLD") or 3600)
    for mark in marks:
        try:
            since = int(mark.read_text(encoding="utf-8").split()[0])
        except (OSError, ValueError, IndexError):
            continue
        if time.time() - since < hold:
            return True
    return False


def devin_exhausted(model: str) -> bool:
    """The Devin adapter's marker for a model that refused for its quota, within its one-hour hold."""
    home = Path(os.environ.get("JAMSESSION_HOME") or Path.home() / ".agents" / "jamsession")
    folder = Path(os.environ.get("JAMSESSION_DEVIN_EXHAUSTED_DIR") or home / "state")
    try:
        since = int((folder / ("devin-exhausted-" + re.sub(r"[^A-Za-z0-9._-]", "_", model))).read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return False
    return time.time() - since < float(os.environ.get("JAMSESSION_DEVIN_EXHAUSTED_HOLD") or 3600)


def skip_reason(candidate: Candidate, usage: Usage, min_usage: float, resuming: bool = False) -> str:
    """Why this pool is passed over, or "". `skip_until` stops new sessions; a resume stays on its own pool."""
    try:
        until_reason = "" if resuming else accounts.skip_until_reason(candidate.provider, candidate.account)
    except accounts.AccountError:
        until_reason = ""
    if until_reason:
        return until_reason
    if candidate.provider == "grok":
        try:
            mismatch = accounts.identity_mismatch(candidate.provider, candidate.account)
        except accounts.AccountError:
            mismatch = ""
        if mismatch:
            return mismatch
        if grok_out_of_credit(candidate.account):
            return "Grok balance exhausted"
    if candidate.provider == "devin" and devin_exhausted(candidate.model):
        return "Devin quota exhausted"
    # --min-usage 0 tries every pool. A per-account floor replaces any other value.
    floor = min_usage
    if min_usage > 0:
        try:
            override = accounts.min_usage_for(candidate.provider, candidate.account)
        except accounts.AccountError:
            override = None
        if override is not None:
            floor = override
    if candidate.meter and floor > 0:
        left = usage.lowest(candidate.provider, candidate.account, candidate.model)
        if left is not None and left < floor:
            return f"usage {left:g}% left, below {floor:g}%"
    return ""


def run(candidates: list[Candidate], session: str, access: str, prompt: bytes, *, cli: str, worksheet: str,
        min_usage: float, latest: "Latest | None" = None, remember: bool = False, stream: bool = False) -> int:
    if not candidates:
        print("failover: all routes refused or were skipped; there is no answer", file=sys.stderr)
        return REFUSAL
    usage = Usage(cli)
    latest = latest or Latest()
    requested = candidates[0]
    if len(candidates) == 1:
        print(f"failover: {requested.model} is not in models.toml or any tier; no fallbacks", file=sys.stderr)
    tried, noted = 0, False
    for index, candidate in enumerate(candidates):
        try:
            candidate.model = latest.resolve(candidate.provider, candidate.model)
        except Unresolved as error:
            print(f"failover: skipping {candidate.label()} ({error})", file=sys.stderr)
            continue
        try:
            blocked = accounts.unavailable_reason(candidate.provider, candidate.account)
        except accounts.AccountError as error:
            blocked = str(error)
        if blocked:
            print(f"failover: skipping {candidate.label()} ({blocked})", file=sys.stderr)
            continue
        # A resume keeps its own pool down to its last percent: a new session elsewhere loses the conversation.
        resuming = index == 0 and session != "new"
        reason = skip_reason(candidate, usage, 0 if resuming else min_usage, resuming)
        if reason:
            print(f"failover: skipping {candidate.label()} ({reason})", file=sys.stderr)
            continue
        this_session = session if index == 0 else "new"
        if tried > 0:
            print(f"failover: trying {candidate.label()}", file=sys.stderr)
        if index > 0 and session != "new" and not noted:
            noted = True
            print(f"failover: session {session} cannot move to another account or provider; starting new with only this prompt",
                  file=sys.stderr)
        tried += 1
        status, reply = attempt(cli, worksheet, candidate, this_session, access, prompt, remember, stream=stream)
        if status == REFUSAL:
            if stream and reply:
                print(f"failover: {candidate.label()} refused after streaming output; not retrying", file=sys.stderr)
                return status
            print(f"failover: {candidate.label()} refused", file=sys.stderr)
            continue
        if status == 0 and not reply.strip():
            print("completion unknown: provider returned no answer; not retrying automatically", file=sys.stderr)
            status = 1
        if not stream:
            sys.stdout.buffer.write(reply)
            sys.stdout.buffer.flush()
        moved = candidate is not requested
        print(f"ran: provider={candidate.provider_arg()} model={candidate.model} effort={candidate.effort} "
              f"session={'resumed' if this_session != 'new' else 'new'}"
              + (f" requested={requested.provider_arg()}/{requested.model}/{requested.effort}" if moved else ""),
              file=sys.stderr)
        return status
    print("failover: all routes refused or were skipped; there is no answer", file=sys.stderr)
    return REFUSAL


def read_prompt(prompt: str) -> bytes:
    return sys.stdin.buffer.read() if prompt == "-" else prompt.encode()


# --- avoid ----------------------------------------------------------------
# `--avoid=codex,claude` drops every rung of those model families, whichever harness serves it,
# so a second opinion comes from a different family. A name that is no family matches a provider.

AVOID_NAMES = {"claude": "claude", "anthropic": "claude", "codex": "gpt", "gpt": "gpt", "openai": "gpt",
                  "gemini": "gemini", "antigravity": "gemini", "google": "gemini", "grok": "grok", "xai": "grok",
                  "devin": "swe", "swe": "swe", "muse": "wonder", "wonder": "wonder"}
AVOID_FAMILIES = [("claude", r"fable|opus|sonnet|haiku|claude"), ("gpt", r"astra|sol\b|sol@|terra|luna|gpt|fusion"),
                 ("gemini", r"neon|gemini"), ("grok", r"grok"), ("swe", r"swe"), ("wonder", r"wonder")]


def avoid_family(candidate: Candidate) -> str:
    text = f"{candidate.name} {candidate.model}".lower()
    return next((family for family, pattern in AVOID_FAMILIES if re.search(pattern, text)), "")


def avoid(candidates: list[Candidate], names: set[str]) -> list[Candidate]:
    if not names:
        return candidates
    families = {AVOID_NAMES[name] for name in names if name in AVOID_NAMES}
    kept = [item for item in candidates if avoid_family(item) not in families and item.provider not in names]
    if not kept:
        raise Failure(f"--avoid={','.join(sorted(names))} leaves no rung to run")
    return kept


def parse_options(args: list[str]) -> tuple[dict, list[str]]:
    options = {"allow_lower": False, "lowest_tier": "", "min_usage": None, "worksheet": "", "route": "", "json": False,
               "avoid": set(), "stream": os.environ.get("JAMSESSION_STREAM") == "1"}
    rest: list[str] = []
    iterator = iter(args)
    for arg in iterator:
        if arg == "--avoid" or arg.startswith("--avoid="):
            value = arg.partition("=")[2] if "=" in arg else next(iterator, None)
            if not value:
                raise Failure("--avoid needs a family or provider, for example --avoid=codex,claude")
            options["avoid"] |= {item.strip().lower() for item in value.split(",") if item.strip()}
        elif arg == "--allow-lower":
            options["allow_lower"] = True
        elif arg == "--stream":
            options["stream"] = True
        elif arg == "--json":
            options["json"] = True
        elif arg in ("--min-usage", "--worksheet", "--route", "--lowest-tier"):
            value = next(iterator, None)
            if value is None:
                raise Failure(f"{arg} needs a value")
            options[arg[2:].replace("-", "_")] = value
        elif arg == "--failover":
            pass
        else:
            rest.append(arg)
    if options["min_usage"] is not None:
        try:
            options["min_usage"] = float(options["min_usage"])
        except ValueError:
            raise Failure("--min-usage needs a number") from None
    return options, rest


def candidate_json(candidate: Candidate) -> dict:
    return {key: value for key, value in vars(candidate).items() if value != ""}


def main(argv: list[str]) -> int:
    if not argv:
        raise Failure("usage: jamsession_failover.py <run|route|tiers> ...")
    command, args = argv[0], argv[1:]
    options, rest = parse_options(args)
    cli = os.environ.get("JAMSESSION_CLI", "jamsession")
    if command == "resolve":
        if len(rest) != 2:
            raise Failure("resolve needs <harness> <model>")
        print(Latest().resolve(*rest))
        return 0
    if command == "route":
        if len(rest) != 1:
            raise Failure("route needs <name> [--json]")
        route = expand_route(rest[0], allow_lower=options["allow_lower"], lowest_tier=options["lowest_tier"])
        route["candidates"] = avoid(route["candidates"], options["avoid"])
        if options["json"]:
            print(json.dumps({**route, "candidates": [candidate_json(c) for c in route["candidates"]]}))
        else:
            if route["kind"] == "panel":
                print(f"panel: {route['size']} of these")
            for candidate in route["candidates"]:
                print(candidate.route_label())
        return 0
    if command == "tiers":
        table = load_models()
        if not rest:
            for tier in tier_names():
                for item in tier_rungs(table, tier):
                    print(f"{tier:<10} {item.label()}" + ("" if item.meter else " meter=false"))
            return 0
        if len(rest) != 3:
            raise Failure("tiers takes [<provider> <model> <effort>] [--allow-lower] [--json]")
        candidates = avoid(ladder(table, *rest, allow_lower=options["allow_lower"], lowest_tier=options["lowest_tier"], ranked=True),
                           options["avoid"])
        if options["json"]:
            print(json.dumps([candidate_json(c) for c in candidates]))
        else:
            for candidate in candidates:
                print(f"{candidate.tier or '-':<10} {candidate.label()}" + ("" if candidate.meter else " meter=false"))
        return 0
    if command == "run":
        if not options["route"] and len(rest) == 4:  # `run <tier> <new|session> <read|edit> <prompt>`
            options["route"], rest = f"group:{tier_name(rest[0])}", rest[1:]
        if options["route"]:
            if len(rest) != 3:
                raise Failure("run --route needs <name> <new|session> <read|edit> <prompt>")
            session, access, prompt = rest
            route = expand_route(options["route"], balanced=session == "new", allow_lower=options["allow_lower"],
                                 lowest_tier=options["lowest_tier"])
            if route["kind"] == "panel":
                raise Failure(f"route '{options['route']}' is a panel; run its members with `jamsession route`")
            candidates, resumable = owner_first(avoid(route["candidates"], options["avoid"]), session)
            if not resumable:
                print(f"failover: session {session} is on a provider this route does not list; "
                      "starting new with only this prompt", file=sys.stderr)
                session = "new"
            min_usage = route["skip_below_usage"] if options["min_usage"] is None else options["min_usage"]
        else:
            if len(rest) != 6:
                raise Failure("run --failover needs <provider> <new|session> <model> <effort> <read|edit> <prompt>")
            provider, session, model, effort, access, prompt = rest
            try:
                provider, named = accounts.split_spec(provider)
                account = accounts.resolve(provider, named)
                # Warn once for the caller's bare provider. Do not pin the
                # argument; the ladder still walks every account.
                accounts.warn_bare(provider, named, session)
            except accounts.AccountError as error:
                raise Failure(str(error)) from None
            candidates = avoid(ladder(load_models(), provider, model, effort, options["allow_lower"],
                                      options["lowest_tier"], account, ranked=session == "new"), options["avoid"])
            min_usage = DEFAULT_MIN_USAGE if options["min_usage"] is None else options["min_usage"]
        if access not in ("read", "edit"):
            raise Failure("access must be read or edit")
        return run(candidates, session, access, read_prompt(prompt), cli=cli, worksheet=options["worksheet"],
                   min_usage=min_usage, remember=bool(options["route"]), stream=options["stream"])
    raise Failure(f"unknown command '{command}'")


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Failure as error:
        print(f"jamsession: {error}", file=sys.stderr)
        sys.exit(2)
