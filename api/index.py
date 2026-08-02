"""Vercel serverless entrypoint.

Vercel's Python runtime imports the module-level ASGI ``app`` from this file.
We add the repo root to ``sys.path`` so the ``web``/``db``/``engine`` packages
import correctly from inside the ``api/`` function directory.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from web.dashboard import app  # noqa: E402  (path set up above)

__all__ = ["app"]
