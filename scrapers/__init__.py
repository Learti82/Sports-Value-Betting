"""Scraper framework: isolated, fail-safe, self-registering book scrapers."""

from scrapers.base import BaseScraper, ScrapeOutcome
from scrapers.registry import available, get, load_all, register

__all__ = [
    "BaseScraper",
    "ScrapeOutcome",
    "available",
    "get",
    "load_all",
    "register",
]
