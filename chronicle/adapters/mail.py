"""Mail adapter: the owner's mailbox, one event per human-written message.

Reads the Maildir that mail-sync (mbsync, pull-only) keeps: `<root>/<account>/
<folder>/{cur,new}/<file>`. Read-only against the files, headers first, so a
10k-message folder costs a header parse per file and a body read only for the
messages that pass the filters.

What it emits per message: sender, subject and a one- or two-line snippet of
the first text part. Never an attachment, never a quoted reply, never the
raw header block. Secrets in the snippet are redacted by the worker like any
other event (`chronicle.redact`).

Filters, because "all mail" is the wrong source mix (a mailbox is mostly
machines): only the folders in `folders` (default INBOX), and a message with
List-Unsubscribe, `Precedence: bulk|list|junk` or `Auto-Submitted` other than
`no` is skipped. `exclude_senders` drops addresses by substring.

Sent mail: the folders in `sent_folders` (Gmail's `[Gmail]/Sent Mail`, or the
usual `Sent` names; a name that does not exist is skipped) become `kind="sent"`
events with the same snippet, redaction and filters, so a reply he wrote is
visible to `chronicle.signals`. Every event carries `refs`: the ids of the
messages it answers (In-Reply-To, References), hashed exactly like
`source_id`, so a thread joins on the stored ids and no raw Message-ID is kept.

The filters, the event shape and the knobs are a definition now, not code:
`chronicle/defaults/sources.d/mail.toml` plus `defaults/readers/maildir.toml`, read by
`chronicle.readers.MaildirReader`. This class is only the constructor older callers and
the tests use (`MailAdapter(root, folders=..., exclude_senders=...)`): it builds that same
definition with the arguments as explicit options.

Resume: mbsync names a file `<download epoch>.<n>_<m>.<host>,U=<uid>:2,<flags>`.
The download epoch is the watermark, so mail that arrives late with an old
Date header is still seen; `ts` is the Date header.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Iterator

from .base import Adapter, Density, SourceEvent, register

#: Re-exported for callers that import them from here. Lazy because `chronicle.readers`
#: imports `chronicle.adapters.base`, which runs this package's `__init__`, which imports
#: this file: a module-level import would meet a half-built `readers`.
_FROM_READERS = {"BACKFILL", "SENT_FOLDERS", "SNIPPET_CHARS", "node_id", "parse_folders"}


def __getattr__(name: str):
    if name in _FROM_READERS:
        from .. import readers
        return getattr(readers, name)
    raise AttributeError(name)


@register
class MailAdapter(Adapter):
    source = "mail"
    density = Density.DISCRETE
    # Other people's mail: a preflight check must not echo it.
    show_sample = False

    def __init__(self, root: str | Path | None = None, folders: tuple[str, ...] | None = None,
                 exclude_senders: tuple[str, ...] | None = None,
                 sent_folders: tuple[str, ...] | None = None):
        from ..declared import DeclaredAdapter, shipped_definitions, with_options
        from ..readers import SENT_FOLDERS
        # Explicit arguments are the old constructor's whole configuration: the environment
        # does not leak into a test or a script that passed them.
        opts = {"folders": list(folders if folders is not None else ("INBOX",)),
                "exclude_senders": list(exclude_senders or ()),
                "sent_folders": list(sent_folders if sent_folders is not None else SENT_FOLDERS)}
        if root is not None:
            opts["path"] = str(root)
        d = shipped_definitions()["mail"]
        self._inner = DeclaredAdapter(with_options(d, **opts))

    @classmethod
    def from_definition(cls, d) -> "MailAdapter":
        """The deployment's own definition of `mail` (a file replacing the shipped one)."""
        from ..declared import DeclaredAdapter
        self = cls.__new__(cls)
        self._inner = DeclaredAdapter(d)
        return self

    @property
    def part_key(self) -> str | None:
        return self._inner.part_key

    def fetch(self, since: datetime | None = None, until: datetime | None = None,
              known: dict[str, datetime | None] | None = None) -> Iterator[SourceEvent]:
        return self._inner.fetch(since, until, known)
