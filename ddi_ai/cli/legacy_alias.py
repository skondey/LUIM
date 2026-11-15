"""Deprecated ``ddi`` console command: an alias of ``luim`` (Req 34.3, 34.4).

The alias writes one deprecation line to standard error, then runs the ``luim`` command
with the same arguments. Standard output, standard error and the exit status are the
ones ``luim`` produces. The ``ddi`` name stays until a later release announces its removal.
"""

from __future__ import annotations

import sys

DEPRECATION_LINE = "ddi: this command is deprecated and will be removed in a later release; use luim"


def main() -> None:
    sys.stderr.write(DEPRECATION_LINE + "\n")
    sys.stderr.flush()
    # Relative import: the module resolves under ``ddi_ai`` now and under ``luim`` after the rename.
    # It runs after the deprecation line, so the line comes first even if the CLI fails to import.
    from .main import main as luim_main

    luim_main()  # same argv, stdout, stderr and SystemExit code as ``luim``
