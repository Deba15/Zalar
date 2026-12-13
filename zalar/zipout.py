"""ZIP kimenet: bármelyik kicsomagoló (Windows Intéző, 7-Zip, WinRAR, macOS, telefon) megnyitja.

Csak Deflate (vagy tárolt) tömörítést használ, mert azt minden program ismeri. A „Maximum” szint
Zopflival tömörít: ez szabványos Deflate, csak sokkal alaposabban keresi a legrövidebb kódolást,
így kb. 3–8%-kal kisebb, mint a szokásos zlib -9, de jóval lassabb. Ami nem tömöríthető, tárolva kerül be.
Jelszót nem támogat: a régi ZIP-titkosítás gyenge, az AES-es ZIP-et pedig a Windows nem tudja megnyitni.
"""
import os
import struct
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor

from .archive import ZarError, collect, _tracker

MB = 1 << 20
U32 = 0xFFFFFFFF
FLAG_UTF8 = 0x0800
STORED, DEFLATED = 0, 8

# szint -> (módszer, zlib szint); a Zopfli a memóriában dolgozik, ezért csak eddig a méretig használjuk
LEVELS = {1: ("zlib", 6), 2: ("zlib", 9), 3: ("zopfli", 9)}
ZOPFLI_MAX = 32 * MB
STREAM_MIN = 64 * MB   # ennél nagyobb fájl darabonként, közvetlenül a kimenetbe tömörül
CHUNK = 4 * MB

CODEC_NAMES = {"zopfli": "Deflate (Zopfli)", "zlib": "Deflate", "stored": "Tárolt"}


def _zopfli(data):
    import zopfli.zopfli
    return zopfli.zopfli.compress(data, numiterations=15)[2:-4]  # zlib-keret nélkül: nyers Deflate


def _deflate(data, level):
    c = zlib.compressobj(level, zlib.DEFLATED, -15, 9)
    return c.compress(data) + c.flush()


def _compress(data, level):
    """-> (módszer, kódnév, adat)"""
    kind, zl = LEVELS[level]
    comp = _deflate(data, zl)
    if kind == "zopfli" and len(data) <= ZOPFLI_MAX and len(comp) < len(data) * 0.97:
        z = _zopfli(data)
        if len(z) < len(comp):
            return DEFLATED, "zopfli", z
    if len(comp) >= len(data):
        return STORED, "stored", data
    return DEFLATED, "zlib", comp


def _dos_time(ts):
    t = time.localtime(max(ts, 315532800))
    if t.tm_year < 1980:
        t = time.localtime(315532800)
    return ((t.tm_hour << 11) | (t.tm_min << 5) | (t.tm_sec // 2),
            (((min(t.tm_year, 2107) - 1980) << 9) | (t.tm_mon << 5) | t.tm_mday))


class _Entry:
    __slots__ = ("name", "is_dir", "mtime", "method", "crc", "csize", "usize", "offset", "zip64")


def _local_header(e):
    dtime, ddate = _dos_time(e.mtime)
    name = e.name.encode("utf-8")
    extra = struct.pack("<HHBI", 0x5455, 5, 1, int(e.mtime) & U32)
    if e.zip64:
        extra += struct.pack("<HHQQ", 0x0001, 16, e.usize, e.csize)
        sizes = (U32, U32)
    else:
        sizes = (e.csize, e.usize)
    return struct.pack("<IHHHHHIIIHH", 0x04034B50, 45 if e.zip64 else 20, FLAG_UTF8, e.method,
                       dtime, ddate, e.crc, *sizes, len(name), len(extra)) + name + extra


def _central_header(e):
    dtime, ddate = _dos_time(e.mtime)
    name = e.name.encode("utf-8")
    extra = struct.pack("<HHBI", 0x5455, 5, 1, int(e.mtime) & U32)
    z64, usize, csize, offset = b"", e.usize, e.csize, e.offset
    if usize >= U32:
        z64 += struct.pack("<Q", usize); usize = U32
    if csize >= U32:
        z64 += struct.pack("<Q", csize); csize = U32
    if offset >= U32:
        z64 += struct.pack("<Q", offset); offset = U32
    if z64:
        extra = struct.pack("<HH", 0x0001, len(z64)) + z64 + extra
    need = 45 if z64 or e.zip64 else 20
    attr = 0x10 if e.is_dir else 0x20
    return struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, need, need, FLAG_UTF8, e.method, dtime, ddate,
                       e.crc, csize, usize, len(name), len(extra), 0, 0, 0, attr, offset) + name + extra


def _write_end(out, entries, cd_start):
    cd_end = out.tell()
    n, cd_size = len(entries), cd_end - cd_start
    if n >= 0xFFFF or cd_size >= U32 or cd_start >= U32:
        out.write(struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, 45, 45, 0, 0, n, n, cd_size, cd_start))
        out.write(struct.pack("<IIQI", 0x07064B50, 0, cd_end, 1))
    out.write(struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, min(n, 0xFFFF), min(n, 0xFFFF),
                          min(cd_size, U32), min(cd_start, U32), 0))


def create_zip(archive_path, inputs, level=3, workers=None, progress=None, cancel=None):
    """ZIP létrehozása. A visszatérési érték ugyanolyan szerkezetű, mint az archive.create()-é."""
    if level not in LEVELS:
        raise ZarError(f"Ismeretlen szint: {level}")
    cancel = cancel or threading.Event()
    prog, tick = _tracker(progress, cancel)
    workers = workers or max(1, min(os.cpu_count() or 2, 8))

    items = collect(inputs)
    target = os.path.abspath(archive_path)
    items = [it for it in items if os.path.abspath(it[0]) != target]
    total = sum(os.path.getsize(p) for p, _, t in items if t == "f")
    tick(stage="Tömörítés", total=total, done=0, detail="")

    codecs = {}
    entries = []

    def load(item):
        path, rel, typ = item
        if typ == "d" or os.path.getsize(path) > STREAM_MIN:
            return None
        if cancel.is_set():
            return None
        with open(path, "rb") as f:
            data = f.read()
        return (zlib.crc32(data), len(data)) + _compress(data, level)

    def stream(out, e, path):
        """Nagy fájl: darabonként tömörítve közvetlenül a kimenetbe, utána a fejléc javítása."""
        header_pos = out.tell()
        e.method, e.crc, e.csize = DEFLATED, 0, 0
        out.write(_local_header(e))
        data_pos = out.tell()
        c = zlib.compressobj(LEVELS[level][1], zlib.DEFLATED, -15, 9)
        with open(path, "rb") as f:
            while chunk := f.read(CHUNK):
                e.crc = zlib.crc32(chunk, e.crc)
                out.write(c.compress(chunk))
                prog.done += len(chunk)
                tick(detail=e.name)
        out.write(c.flush())
        e.csize = out.tell() - data_pos
        name = "zlib"
        if e.csize >= e.usize:  # nem tömöríthető: tárolva írjuk újra
            out.seek(data_pos)
            out.truncate()
            with open(path, "rb") as f:
                while chunk := f.read(CHUNK):
                    out.write(chunk)
            e.method, e.csize, name = STORED, e.usize, "stored"
        end = out.tell()
        out.seek(header_pos)
        out.write(_local_header(e))
        out.seek(end)
        return name

    tmp_path = archive_path + ".tmp"
    try:
        with open(tmp_path, "wb") as out, ThreadPoolExecutor(workers) as pool:
            # korlátozott előretekintés, hogy ne legyen egyszerre túl sok fájl a memóriában
            pending, it = [], iter(items)

            def fill():
                while len(pending) < workers * 2:
                    item = next(it, None)
                    if item is None:
                        return
                    pending.append((item, pool.submit(load, item)))

            fill()
            while pending:
                (path, rel, typ), fut = pending.pop(0)
                res = fut.result()
                fill()
                tick()
                e = _Entry()
                e.is_dir = typ == "d"
                e.name = rel + "/" if e.is_dir else rel
                e.mtime = os.path.getmtime(path)
                e.offset = out.tell()
                if e.is_dir:
                    e.method, e.crc, e.csize, e.usize, e.zip64 = STORED, 0, 0, 0, False
                    out.write(_local_header(e))
                elif res is None:
                    e.usize = os.path.getsize(path)
                    e.zip64 = e.usize >= U32
                    name = stream(out, e, path)
                    codecs[name] = codecs.get(name, 0) + 1
                else:
                    e.crc, e.usize, e.method, name, data = res
                    e.csize, e.zip64 = len(data), e.usize >= U32
                    out.write(_local_header(e))
                    out.write(data)
                    codecs[name] = codecs.get(name, 0) + 1
                    prog.done += e.usize
                    tick(detail=e.name)
                entries.append(e)
            cd_start = out.tell()
            for e in entries:
                out.write(_central_header(e))
            _write_end(out, entries, cd_start)
        os.replace(tmp_path, archive_path)
    except BaseException:
        cancel.set()
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise

    tick(stage="Kész", detail="")
    n_files = sum(not e.is_dir for e in entries)
    return {"files": n_files, "input": total, "output": os.path.getsize(archive_path), "dup_saved": 0,
            "blocks": n_files, "seconds": time.time() - prog.started,
            "codecs": {CODEC_NAMES[k]: v for k, v in codecs.items()}}
