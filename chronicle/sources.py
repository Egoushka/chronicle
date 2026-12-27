"""Source policy — what Chronicle ingests, in what order, and why.

"Use all possible information channels" is the right instinct and it has a
specific failure mode. Chronicle exists because 681,331 Telegram messages were
indexed at the wrong UNIT — 65% of them under 20 characters. Turning on twenty
sources without a policy reproduces that mistake one level up, at the wrong
SOURCE MIX: the archive grows to millions of events of which most carry no
evidence you ever encountered them, and precision collapses again.

So every source declares three things:

    density    how much meaning one row carries (drives aggregation)
    tier       when it gets turned on (drives sequencing)
    bank       where its promoted facts route in Hindsight

The tiers are ordered by signal-per-unit-of-work, not by how interesting the
source sounds. Tier 1 is four sources and covers most of the value.
"""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any

from . import defs
from .adapters import builtin  # noqa: F401  (registers the built-in adapters)
from .adapters.base import ADAPTERS, Adapter, Density
from .declared import DeclaredAdapter, SourceDef, parse, shipped_definitions
from .defs import DefError


class Tier(IntEnum):
    """Rollout order. Ship a tier, measure, then open the next."""

    CORE = 1        # the archive is worth having with only these
    BEHAVIOUR = 2   # what you did, as opposed to what you said
    ARTIFACT = 3    # things you made, saved, or were sent
    AMBIENT = 4     # weak signal; on last, off first if precision drops


@dataclass(frozen=True)
class SourcePolicy:
    source: str
    density: Density
    tier: Tier
    bank: str | None            # Hindsight routing for promoted facts
    why: str
    caution: str | None = None


POLICIES: list[SourcePolicy] = [
    # ---------------- Tier 1 — CORE -----------------------------------------
    SourcePolicy(
        "telegram", Density.NARRATIVE, Tier.CORE, "personal",
        "681k messages over 7.6 years. The richest single channel by a wide "
        "margin and the only one with relationship depth.",
        "65% under 20 chars — must be segmented, never indexed per message.",
    ),
    SourcePolicy(
        "wakapi", Density.TELEMETRY, Tier.CORE, "projects",
        "Answers 'what was I working on' exactly, from data, with zero NLP. "
        "Cheapest high-value adapter in the set.",
        "SQLite, not Postgres. Heartbeats roll up in the adapter or they "
        "become 10^6 meaningless rows.",
    ),
    SourcePolicy(
        "selfmarks", Density.DISCRETE, Tier.BEHAVIOUR, None,
        "The owner's own felt-change marks (better, same or worse, with a "
        "size), each stamped with when it was felt and whether it was entered "
        "later, read from the approvals server's feed. Lets a sleep or work "
        "pattern sit beside how it felt.",
        "The word he may attach never leaves approvals: only `has_word` is "
        "read. No score, no threshold, no medical wording in the text. No "
        "Hindsight bank.",
    ),
    SourcePolicy(
        "sessions", Density.DISCRETE, Tier.BEHAVIOUR, None,
        "What the owner did with his agents and on his board: each session's "
        "last report and each board item's state changes, read from the "
        "wheelhouse hub.",
        "Never employer data: the hub's `chronicle` key is non-work only and "
        "the adapter drops anything naming the employer's folder. The agent's "
        "words only; what the owner typed to a session is never read. No "
        "Hindsight bank.",
    ),
    SourcePolicy(
        "dawarich", Density.TELEMETRY, Tier.CORE, "personal",
        "Where you were. The missing axis on every timeline — and behavioural "
        "signal you cannot curate, which makes it more honest than chat.",
        "Overlaps owntracks. Run ONE of them or every trip is double-counted "
        "and the duplicate reads as corroboration.",
    ),
    SourcePolicy(
        "calendar", Density.DISCRETE, Tier.CORE, "personal",
        "The structure of time, with names attached. Answers 'what was I "
        "doing that week' for periods where you said nothing in chat.",
    ),

    # ---------------- Tier 2 — BEHAVIOUR ------------------------------------
    SourcePolicy(
        "firefly", Density.DISCRETE, Tier.BEHAVIOUR, "finance",
        "Spending is uncurated behaviour, precisely dated. Often answers "
        "'what changed' better than anything that was said out loud.",
        "MariaDB, and amounts live on `transactions` (two signed rows per "
        "journal) — take the positive leg or you double-count.",
    ),
    SourcePolicy(
        "lastfm", Density.TELEMETRY, Tier.BEHAVIOUR, "personal",
        "Continuously recorded, second-resolution, nobody curates it. One of "
        "the few honest proxies for mood and daily rhythm.",
    ),
    SourcePolicy(
        "forgejo", Density.NARRATIVE, Tier.BEHAVIOUR, "projects",
        "Commit messages are deliberate text. Unlike wakapi (which knows you "
        "typed) this knows what you finished.",
    ),
    SourcePolicy(
        "jira", Density.DISCRETE, Tier.BEHAVIOUR, "employer",
        "Day-job ticket transitions are a precise work timeline.",
        "Routes to an `employer` bank, not `work` — day-to-day delivery is a "
        "different bank from career.",
    ),

    # ---------------- Tier 3 — ARTIFACT -------------------------------------
    SourcePolicy(
        "immich", Density.TELEMETRY, Tier.ARTIFACT, "personal",
        "Photos anchor segments visually and corroborate travel.",
        "Use EXIF dateTimeOriginal, NOT createdAt — a 2019 photo imported in "
        "2024 would otherwise land five years out. Burst shots must cluster.",
    ),
    SourcePolicy(
        "paperless", Density.DISCRETE, Tier.ARTIFACT, "personal",
        "Already OCR'd. Contracts and receipts are official life events, and "
        "one row here is genuinely one meaningful thing.",
    ),
    SourcePolicy(
        "gmail", Density.NARRATIVE, Tier.ARTIFACT, "personal",
        "Deliberate written communication outside Telegram.",
        "The channel most polluted by third-party automated mail. Filter in "
        "the query, not after ingest.",
    ),
    SourcePolicy(
        "notion", Density.NARRATIVE, Tier.ARTIFACT, "learning",
        "Thinking-out-loud, study notes, project docs.",
        "Pages are EDITED, so last_edited_time is not when the thought "
        "happened. Timeline uses created_time.",
    ),
    SourcePolicy(
        "karakeep", Density.DISCRETE, Tier.ARTIFACT, "learning",
        "A bookmark is deliberate, timestamped interest — much stronger "
        "signal than an RSS fetch.",
    ),
    SourcePolicy(
        "github", Density.NARRATIVE, Tier.ARTIFACT, "projects",
        "Public work; complements forgejo.",
    ),
    SourcePolicy(
        "linkedin", Density.DISCRETE, Tier.ARTIFACT, "social",
        "Posts plus engagement — the only source with an outcome metric "
        "attached to something you wrote.",
    ),
    SourcePolicy(
        "slack", Density.NARRATIVE, Tier.ARTIFACT, "employer",
        "Work conversation. Segments like Telegram.",
        "Contains colleagues' words. Keep local; never promote quotes.",
    ),

    SourcePolicy(
        "oura", Density.DISCRETE, Tier.BEHAVIOUR, "personal",
        "Sleep, readiness, activity and heart rate per day: the body's side of "
        "every timeline, recorded without curating. One event per day per kind.",
        "Complete days only; today's row is still being upserted.",
    ),

    # ---------------- Tier 4 — AMBIENT --------------------------------------
    SourcePolicy(
        "miniflux", Density.AMBIENT, Tier.AMBIENT, None,
        "Information diet — weak but real interest signal.",
        "ONLY read/starred entries. The unread firehose is exactly the noise "
        "that would drown the archive.",
    ),
    SourcePolicy(
        "nytka", Density.NARRATIVE, Tier.AMBIENT, None,
        "Speech around the owner, from a wearable: what was said in rooms the "
        "owner was in, with no chat to have written it down.",
        "Other people's words, several times Telegram's volume a day, and a transcriber's "
        "errors. No Hindsight bank: nothing from it is ever promoted. Last tier "
        "because it is the likeliest to crowd out the archive; see CLAUDE.md.",
    ),
    SourcePolicy(
        "owntracks", Density.TELEMETRY, Tier.AMBIENT, None,
        "Raw location, if you prefer it to dawarich.",
        "Mutually exclusive with dawarich — same underlying GPS.",
    ),
]

BY_SOURCE: dict[str, SourcePolicy] = {p.source: p for p in POLICIES}


#: Homelab stacks that carry NO life signal. Listed explicitly so "all
#: channels" has a documented boundary and nobody wires them in later by
#: mistake. These are infrastructure: they describe the machine, not the life.
NOT_SOURCES = {
    "adguard", "alerting", "apprise", "autoheal", "beszel", "changedetection",
    "cloudflared", "diun", "dozzle", "gatus", "glance", "goflow2", "headroom",
    "headscale", "homepage", "host", "komodo", "langfuse", "librechat",
    "lichylnyk", "litellm", "metamcp", "mikrotik", "mktxp", "monitoring",
    "netalertx", "ntfy", "pangolin", "pocket-id", "qdrant", "searxng",
    "skysend", "sonarqube", "tinyauth", "uptime-kuma", "vaultwarden",
    "watchtower", "website", "whisperx", "zerobyte", "n8n", "activepieces",
    "agent-runner", "tg-assistant", "khoj", "hindsight", "forgejo-runner",
    "nextcloud",   # file store, not an event stream — index via paperless
    "ghostfolio",  # positions, not events — read live for finance questions
    "mono-firefly",  # a sync script feeding firefly, not a source itself
}


def enabled(max_tier: Tier = Tier.CORE) -> list[SourcePolicy]:
    """Policies up to and including `max_tier`, declared sources (sources.d, plugins) included.

    Default is CORE deliberately. Open the next tier only after measuring that
    retrieval precision did not drop — adding sources is not monotonically
    good, and the point of the tiers is to make a regression attributable.
    """
    ensure_loaded()
    return [p for p in POLICIES if p.tier <= max_tier]


def conflicts(active: set[str]) -> list[str]:
    """Source pairs that must not both be on."""
    out = []
    if {"dawarich", "owntracks"} <= active:
        out.append("dawarich and owntracks read the same GPS signal — "
                   "enabling both double-counts every trip")
    return out


# ---------------------------------------------------------------------------
#  The registry: shipped definitions, the user's, plugins (`declared` builds the adapters)
# ---------------------------------------------------------------------------

@dataclass
class Registry:
    sources: dict[str, SourceDef] = field(default_factory=dict)
    plugins: dict[str, str] = field(default_factory=dict)     # source name -> plugin file
    errors: list[DefError] = field(default_factory=list)


_cache: Registry | None = None
#: what this module added to the global tables, so `reset` can put them back exactly
_added_adapters: set[str] = set()
_added_policies: set[str] = set()
_replaced_policies: dict[str, Any] = {}
_permanent: set[str] = set()


def _policy_of(d: SourceDef):
    return SourcePolicy(d.name, d.density, Tier(d.tier), d.bank, d.why, d.caution)


def _put_policy(policy, permanent: bool = False) -> None:
    old = BY_SOURCE.get(policy.source)
    if old is not None:
        if old == policy:
            return
        i = POLICIES.index(old)
        POLICIES[i] = policy
        if not permanent and policy.source not in _permanent:
            _replaced_policies.setdefault(policy.source, old)
    else:
        at = max((i + 1 for i, p in enumerate(POLICIES) if p.tier <= policy.tier), default=0)
        POLICIES.insert(at, policy)
        if not permanent:
            _added_policies.add(policy.source)
    BY_SOURCE[policy.source] = policy
    if permanent:
        _permanent.add(policy.source)


def _class_for(d: SourceDef) -> type[Adapter]:
    cls = ADAPTERS.get(d.name)
    if cls is not None:
        return cls
    cls = type(f"Declared_{d.name.replace('-', '_')}", (DeclaredAdapter,),
               {"source": d.name, "density": d.density, "show_sample": d.show_sample,
                "__module__": DeclaredAdapter.__module__})
    ADAPTERS[d.name] = cls
    _added_adapters.add(d.name)
    return cls


def install_shipped() -> None:
    """Run once when this module is imported: the shipped definitions' policies, permanently."""
    for d in shipped_definitions().values():
        _put_policy(_policy_of(d), permanent=True)
        if d.name not in ADAPTERS:
            _class_for(d)
            _added_adapters.discard(d.name)


def reset() -> None:
    """Forget everything `load` added; the shipped definitions stay."""
    global _cache
    for name in _added_adapters:
        ADAPTERS.pop(name, None)
    for name in _added_policies:
        p = BY_SOURCE.pop(name, None)
        if p in POLICIES:
            POLICIES.remove(p)
    for name, old in _replaced_policies.items():
        cur = BY_SOURCE.get(name)
        if cur in POLICIES:
            POLICIES[POLICIES.index(cur)] = old
        BY_SOURCE[name] = old
    _added_adapters.clear()
    _added_policies.clear()
    _replaced_policies.clear()
    _cache = None


def _load_plugins(reg: Registry) -> None:
    pdir = defs.plugins_dir()
    try:
        files = sorted(p for p in pdir.glob("*.py") if p.is_file() and not p.name.startswith("_"))
    except OSError:
        files = []
    for f in files:
        before = set(ADAPTERS)
        mod = f"chronicle_plugin_{f.stem}"
        try:
            spec = importlib.util.spec_from_file_location(mod, f)
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod] = module
            spec.loader.exec_module(module)
        except BaseException as exc:                      # noqa: BLE001 (a plugin must not stop the rest)
            for name in set(ADAPTERS) - before:
                ADAPTERS.pop(name, None)
            sys.modules.pop(mod, None)
            if isinstance(exc, (KeyboardInterrupt, SystemExit)) and not isinstance(exc, SystemExit):
                raise
            reg.errors.append(DefError(f, "(file)", f"{type(exc).__name__}: {exc}"))
            continue
        for name in sorted(set(ADAPTERS) - before):
            cls = ADAPTERS[name]
            _added_adapters.add(name)
            reg.plugins[name] = str(f)
            _put_policy(SourcePolicy(
                name, cls.density, Tier(getattr(cls, "tier", 4)), getattr(cls, "bank", None),
                getattr(cls, "why", f"plugin {f.name}"), getattr(cls, "caution", None)))


def load() -> Registry:
    """Read every definition and plugin afresh. Errors are collected, never raised: one bad
    file must not take the other sources down (rule 2)."""
    global _cache
    reset()
    install_shipped()
    reg = Registry(sources=dict(shipped_definitions()))
    for f in defs.toml_files(defs.sources_dir()):
        try:
            data = defs.read_toml(f)
            if set(data) <= {"name", "enabled"} and "enabled" in data:
                name = defs.expect(f, data, "name", str, default=f.stem)
                if not defs.expect(f, data, "enabled", bool, required=True):
                    reg.sources.pop(name, None)
                elif name not in reg.sources:
                    raise DefError(f, "name", f"there is no source {name!r} to switch on")
                continue
            d = parse(f, data)
            if d.name in reg.sources and not reg.sources[d.name].shipped:
                raise DefError(f, "name", f"{d.name!r} is already defined in {reg.sources[d.name].file}")
            if d.name in ADAPTERS and d.name not in reg.sources:
                raise DefError(f, "name", f"{d.name!r} is a built-in adapter; pick another name")
            if d.name in ADAPTERS and not issubclass(ADAPTERS[d.name], DeclaredAdapter):
                raise DefError(f, "name", f"{d.name!r} is a built-in adapter; pick another name")
            _class_for(d)
            _put_policy(_policy_of(d))
            reg.sources[d.name] = d
        except DefError as exc:
            reg.errors.append(exc)
    _load_plugins(reg)
    _cache = reg
    return reg


def ensure_loaded() -> Registry:
    return _cache if _cache is not None else load()


def is_declared(name: str) -> bool:
    reg = ensure_loaded()
    return name in reg.sources or name in reg.plugins


def build(name: str) -> Adapter | None:
    """The adapter for a declared or plugin source, or None when it is not wired here (a
    connection variable is unset). Raises KeyError for a name that is neither."""
    reg = ensure_loaded()
    d = reg.sources.get(name)
    if d is not None:
        if d.impl.unset_env():
            return None
        return getattr(ADAPTERS[name], "from_definition", DeclaredAdapter.from_definition)(d)
    if name in reg.plugins:
        cls = ADAPTERS[name]
        return cls.from_env() if hasattr(cls, "from_env") else cls()
    raise KeyError(name)


def problems() -> list[DefError]:
    """What is wrong with the definitions as they stand: parse errors, plugins that did not
    load, and for the user's own sources a connection variable that is unset or a path that
    is not there. A shipped definition with its variable unset is simply not wired: no error."""
    reg = ensure_loaded()
    out = list(reg.errors)
    for d in reg.sources.values():
        if d.shipped:
            continue
        for key, var in d.impl.unset_env():
            out.append(DefError(d.file, key, f"environment variable {var} is not set"))
        if not d.impl.unset_env():
            out.extend(d.impl.problems())
    return out


# Sources defined by a shipped file (today: mail, chronicle/defaults/sources.d/mail.toml) put
# their policy in POLICIES, in tier order, so every reader of POLICIES / BY_SOURCE sees them.
install_shipped()
