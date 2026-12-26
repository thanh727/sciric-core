"""Restricted profile for installed CRO; source fixtures remain available."""

from pathlib import Path

PROFILE = "observe-advisory-v1"
MARKER = ".cro-observe-advisory"


def installed_restricted():
    root = Path(__file__).resolve().parents[1]
    return ((root / MARKER).exists()
            or root.parts[-4:-1] == ("cache", "cro-local", "cro"))
