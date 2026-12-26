"""Agentoodle: a lightweight agent operating system."""

from agentoodle.versions import begin

__path__ = begin(list(__path__))        # the version that is wanted: this one, or a kept one the person went back to

from agentoodle.quiet import hide_console_windows

hide_console_windows()

__version__ = "0.1.0"

import csv as _csv

# Python's table reader refuses a cell of more than 131,072 characters. A page that came as one long line made every model call with it fail (2026-12-25).
_csv.field_size_limit(2**31 - 1)
