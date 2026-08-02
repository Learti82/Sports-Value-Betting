"""Scraper registry — add a book by dropping in one file.

A concrete scraper registers itself with ``@register``. ``load_all()`` imports
every module in this package so that simply creating ``scrapers/mybook.py`` with
a ``@register`` decorated class makes the book available everywhere — no edits
anywhere else.
"""

from __future__ import annotations

import importlib
import pkgutil
from typing import TypeVar

from scrapers.base import BaseScraper

_REGISTRY: dict[str, type[BaseScraper]] = {}

_S = TypeVar("_S", bound=BaseScraper)


def register(cls: type[_S]) -> type[_S]:
    """Class decorator that registers a scraper under its ``book_name``."""
    name = cls.book_name
    if not name:
        raise ValueError(f"{cls.__name__} must set book_name before registering")
    if name in _REGISTRY:
        raise ValueError(f"Duplicate scraper registered for book {name!r}")
    _REGISTRY[name] = cls
    return cls


def load_all() -> None:
    """Import every scraper module so its ``@register`` side effect runs."""
    package = importlib.import_module(__package__ or "scrapers")
    for module in pkgutil.iter_modules(package.__path__):
        if module.name in {"base", "registry"}:
            continue
        importlib.import_module(f"{package.__name__}.{module.name}")


def available() -> dict[str, type[BaseScraper]]:
    """Snapshot of registered scrapers, keyed by book name."""
    load_all()
    return dict(_REGISTRY)


def get(book_name: str) -> type[BaseScraper]:
    load_all()
    if book_name not in _REGISTRY:
        raise KeyError(f"No scraper registered for book {book_name!r}")
    return _REGISTRY[book_name]
