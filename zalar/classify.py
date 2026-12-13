"""Fájltípus felismerés: kiterjesztés + tartalom-szimatolás alapján csoportokba sorolunk,
mert minden csoportnak más tömörítő/szűrő a legjobb."""
import os

# Már tömörített formátumok: újratömörítésük csak időpazarlás
STORED_EXT = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".avif", ".jxl",
    ".mp3", ".aac", ".ogg", ".opus", ".m4a", ".flac", ".wma",
    ".mp4", ".mkv", ".avi", ".mov", ".webm", ".wmv", ".m4v",
    ".zip", ".rar", ".7z", ".gz", ".bz2", ".xz", ".zst", ".br", ".lz4", ".cab", ".zar",
    ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".epub", ".jar", ".apk", ".msi",
}
TEXT_EXT = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".css", ".js", ".ts",
    ".py", ".c", ".h", ".cpp", ".hpp", ".cs", ".java", ".go", ".rs", ".php", ".rb", ".lua",
    ".sql", ".log", ".ini", ".cfg", ".yml", ".yaml", ".toml", ".svg", ".tex", ".rtf",
    ".bat", ".ps1", ".sh", ".srt", ".po", ".yml", ".gui", ".gfx", ".asset",
}
EXE_EXT = {".exe", ".dll", ".sys", ".ocx", ".so", ".o", ".obj", ".lib", ".a", ".pyd", ".node"}
PCM_EXT = {".wav", ".bmp", ".tga", ".raw", ".pcm", ".aif", ".aiff", ".dds", ".tif", ".tiff"}


def _looks_text(sample):
    if not sample:
        return False
    if b"\x00" in sample:
        # UTF-16 szöveg (pl. Windows .reg, egyes logok)
        return sample[:2] in (b"\xff\xfe", b"\xfe\xff")
    try:
        sample.decode("utf-8")
        return True
    except UnicodeDecodeError as e:
        if e.start > len(sample) - 4:  # csak a minta végén vágtunk el egy karaktert
            return True
    printable = sum(32 <= b < 127 or b in (9, 10, 13) or b >= 160 for b in sample)
    return printable / len(sample) > 0.95


def classify(path, size, head=None):
    """head: ha megadva, nem olvassuk a fájlt (pl. archívumból kivett tartalomnál)."""
    ext = os.path.splitext(path)[1].lower()
    if ext in STORED_EXT:
        return "stored"
    if head is None:
        try:
            with open(path, "rb") as f:
                head = f.read(65536)
        except OSError:
            head = b""
    if head[:2] == b"MZ" or head[:4] == b"\x7fELF" or ext in EXE_EXT:
        return "exe"
    if ext in PCM_EXT or head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "pcm"
    if ext in TEXT_EXT or _looks_text(head):
        return "text"
    return "binary"
