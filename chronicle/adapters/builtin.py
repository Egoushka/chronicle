"""Importing this module registers every built-in adapter."""

# Local databases and files
from . import dawarich, firefly, forgejo, immich, karakeep  # noqa: F401
from . import mail, miniflux, nytka, oura, owntracks, paperless, selfmarks, sessions, telegram, wakapi  # noqa: F401

# HTTP / MCP
from . import api_sources  # noqa: F401
