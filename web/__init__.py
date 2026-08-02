"""Read-only web dashboard (deployable to Vercel) over the engine's data."""

from web.dashboard import app, create_app

__all__ = ["app", "create_app"]
