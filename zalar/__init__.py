"""Zalar - maximális tömörítésű archiváló saját .zar formátummal, ZIP kimenettel."""
from .archive import Archive, ZarError, WrongPassword, Cancelled, create, optimize, LEVELS, CONFLICT_MODES
from .archive import append as _zar_append, delete as _zar_delete, is_encrypted as _zar_is_encrypted
from . import zipfmt
from .zipfmt import is_zip, create_zip

__version__ = "1.6.0"


def open_any(path, password=None):
    """.zar vagy .zip megnyitása ugyanazzal a felülettel (entries, extract, test, read, stats)."""
    return zipfmt.ZipArchive(path, password) if is_zip(path) else Archive(path, password)


def is_encrypted(path):
    return zipfmt.is_encrypted(path) if is_zip(path) else _zar_is_encrypted(path)


def append(archive_path, inputs, zip_mode="strong", **kw):
    if is_zip(archive_path):
        return zipfmt.append_zip(archive_path, inputs, mode=zip_mode, **kw)
    return _zar_append(archive_path, inputs, **kw)


def delete(archive_path, names, password=None):
    if is_zip(archive_path):
        return zipfmt.delete_zip(archive_path, names, password)
    return _zar_delete(archive_path, names, password)
