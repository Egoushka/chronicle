"""Adapter registry — every channel Chronicle can ingest.

`ADAPTERS` maps source name to class. Importing `.builtin` registers the built-in
ones, which `chronicle.sources` does; it also holds the deployment policy for each.
This init imports only `.base`: every adapter and reader imports through it.
"""

from .base import (ADAPTERS, Adapter, ApiAdapter, Density, FileAdapter,
                   SourceEvent, SqlAdapter, ingest_all, register)

__all__ = ["ADAPTERS", "Adapter", "ApiAdapter", "Density", "FileAdapter",
           "SourceEvent", "SqlAdapter", "ingest_all", "register"]
