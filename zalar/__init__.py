"""Zalar - maximális tömörítésű archiváló saját .zar formátummal."""
from .archive import Archive, ZarError, WrongPassword, Cancelled, create, append, delete, optimize, is_encrypted, LEVELS, CONFLICT_MODES

__version__ = "1.5.0"
