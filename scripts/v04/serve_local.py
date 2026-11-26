#!/usr/bin/env python3
"""Serve the local v0.4 aggregate explorer on loopback."""

from __future__ import annotations

from pathlib import Path

from eidos.analytics.service import serve_local


if __name__ == "__main__":
    serve_local(Path(__file__).resolve().parents[2])
