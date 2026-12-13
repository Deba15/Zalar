"""ZIP formátum: létrehozás, megnyitás, kibontás, ellenőrzés, hozzáadás, törlés, AES-256 jelszó.

Két tömörítési mód:
  "strong" (alapértelmezett): fájlonként a legkisebb eredmény LZMA, PPMd és Deflate közül. Kicsi ZIP, de a
           kibontáshoz 7-Zip, WinRAR vagy hasonló kell (a Windows saját ZIP-kezelője csak Deflate-et ismer).
  "compat": csak Deflate (Maximum szinten Zopfli), ezt minden kicsomagoló megnyitja, a Windows is.

Jelszó: WinZip AES-256 (AE-2), ezt a 7-Zip és a WinRAR is kezeli, a Windows nem. A ZIP-ben a fájlnevek
nem titkosíthatók, csak a tartalom. Olvasáskor a régi ZipCrypto jelszavas ZIP-eket is kibontja.

A ZIP nem tömör (solid): minden fájl külön tömörül, és nincs duplikáció-szűrés, ezért sok kis fájlnál
a .zar jóval kisebb marad.
"""
import bz2
import hashlib
import hmac
import lzma
import os
import struct
import threading
import time
import zlib
from array import array
from concurrent.futures import ThreadPoolExecutor

from .archive import (CONFLICT_MODES, Cancelled, Progress, WrongPassword, ZarError, _safe_join, _tracker,
                      collect)
from .classify import classify

MB = 1 << 20
U32 = 0xFFFFFFFF
CHUNK = 4 * MB
STREAM_MIN = 64 * MB   # ennél nagyobb fájl darabonként, közvetlenül a kimenetbe tömörül
ZOPFLI_MAX = 32 * MB   # a Zopfli a memóriában dolgozik és lassú
SAMPLE_MIN = 24 * MB   # ennél nagyobb fájlnál mintán választunk módszert

STORED, DEFLATED, DEFLATE64, BZIP2, LZMA, ZSTD, XZ, PPMD, AES = 0, 8, 9, 12, 14, 93, 95, 98, 99
METHOD_NAMES = {STORED: "Tárolt", DEFLATED: "Deflate", DEFLATE64: "Deflate64", BZIP2: "BZip2", LZMA: "LZMA",
                ZSTD: "Zstd", XZ: "XZ", PPMD: "PPMd"}
NEED = {STORED: 10, DEFLATED: 20, DEFLATE64: 21, BZIP2: 46, LZMA: 63, PPMD: 63, ZSTD: 63, XZ: 63}

FLAG_ENCRYPTED, FLAG_LZMA_EOS, FLAG_DESCRIPTOR, FLAG_UTF8 = 0x1, 0x2, 0x8, 0x800
MODES = ("strong", "compat")
PPMD_ORDER = 16  # a ZIP legfeljebb 16-ot enged; mérve szövegen ez a legjobb

CENTRAL = struct.Struct("<IHHHHHHIIIHHHHHII")
LOCAL = struct.Struct("<IHHHHHIIIHH")


def is_zip(path):
    if path.lower().endswith(".zip"):
        return True
    try:
        with open(path, "rb") as f:
            return f.read(4) in (b"PK\x03\x04", b"PK\x05\x06")
    except OSError:
        return False


# ---------------------------------------------------------------- tömörítők

def _lzma_filter(size, lc=3, lp=0, pb=2):
    d = 1 * MB
    while d < size and d < 64 * MB:
        d <<= 1
    return {"id": lzma.FILTER_LZMA1, "preset": 9 | lzma.PRESET_EXTREME, "dict_size": d,
            "lc": lc, "lp": lp, "pb": pb, "nice_len": 273, "mf": lzma.MF_BT4, "depth": 0}


def _lzma_header(f):
    props = lzma._encode_filter_properties(f)  # ugyanígy csinálja a Python zipfile modulja is
    return struct.pack("<BBH", 9, 20, len(props)) + props


def _c_lzma(data, lc=3, lp=0, pb=2):
    f = _lzma_filter(len(data), lc, lp, pb)
    return _lzma_header(f) + lzma.compress(data, format=lzma.FORMAT_RAW, filters=[f])


def _c_ppmd(data, order=PPMD_ORDER):
    import pyppmd
    mem_mb = max(16, min(256, (len(data) * 4 >> 20) + 1))
    enc = pyppmd.Ppmd8Encoder(order, mem_mb * MB, 0)
    hdr = struct.pack("<H", (order - 1) | ((mem_mb - 1) << 4))  # restore method 0 = újraindítás
    return hdr + enc.encode(data) + enc.flush(endmark=True)


def _c_deflate(data, level=9):
    c = zlib.compressobj(level, zlib.DEFLATED, -15, 9)
    return c.compress(data) + c.flush()


def _c_zopfli(data):
    import zopfli.zopfli
    return zopfli.zopfli.compress(data, numiterations=15)[2:-4]  # zlib-keret nélkül: nyers Deflate


def _candidates(group, size, level, mode):
    """[(név, módszer, függvény)]"""
    deflate = ("Deflate", DEFLATED, lambda d: _c_deflate(d, 6 if level == 1 else 9))
    if group == "stored":
        return []
    if mode == "compat" or level == 1:
        c = [deflate]
        if mode == "compat" and level == 3 and size <= ZOPFLI_MAX:
            c.append(("Deflate (Zopfli)", DEFLATED, _c_zopfli))
        return c
    lz = lambda lc, lp, pb: ("LZMA", LZMA, lambda d: _c_lzma(d, lc, lp, pb))
    ppmd = ("PPMd", PPMD, _c_ppmd)
    if level == 2:
        return [ppmd] if group == "text" else [lz(3, 0, 2)]
    c = {"text": [ppmd, lz(4, 0, 0), lz(3, 0, 2)],
         "exe": [lz(3, 0, 2), lz(0, 2, 2)],
         "pcm": [lz(0, 1, 1), lz(0, 2, 2), ppmd],
         }.get(group, [lz(3, 0, 2), ppmd, lz(0, 2, 2)])
    if size > 256 * MB:
        c = [x for x in c if x[1] != PPMD]
    return c + [deflate]


def _compress(path, data, level, mode, cancel):
    """-> (kódnév, módszer, tömörített adat); a legkisebb nyer, ha semmi sem kisebb: tárolás."""
    cands = _candidates(classify(path, len(data), data[:65536]), len(data), level, mode)
    if len(cands) > 2 and len(data) > SAMPLE_MIN:
        step = len(data) // 6
        sample = b"".join(data[i:i + 2 * MB] for i in range(0, len(data), step))
        cands = sorted(cands, key=lambda c: len(c[2](sample)))[:2]
    best = ("Tárolt", STORED, data)
    for name, method, fn in cands:
        if cancel.is_set():
            raise Cancelled("Megszakítva")
        comp = fn(data)
        if len(comp) < len(best[2]):
            best = (name, method, comp)
    return best


# ---------------------------------------------------------------- AES (WinZip AE-2)

def _aes_keys(password, salt):
    k = hashlib.pbkdf2_hmac("sha1", password.encode("utf-8"), salt, 1000, 2 * 32 + 2)
    return k[:32], k[32:64], k[64:]


class _AesCtr:
    """AES-CTR kis-endián számlálóval, 1-től indulva (WinZip AES)."""

    def __init__(self, key):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        self.ecb = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
        self.ctr = 1
        self.left = b""

    def process(self, data):
        out = []
        for i in range(0, len(data), CHUNK):
            part = data[i:i + CHUNK]
            n = len(part)
            ks = self.left
            if n > len(ks):
                blocks = (n - len(ks) + 15) // 16
                ctr = array("Q", bytes(16 * blocks))
                ctr[0::2] = array("Q", range(self.ctr, self.ctr + blocks))
                self.ctr += blocks
                ks += self.ecb.update(ctr.tobytes())
            self.left = ks[n:]
            out.append((int.from_bytes(part, "little") ^ int.from_bytes(ks[:n], "little")).to_bytes(n, "little"))
        return b"".join(out)


class _AesEncryptor:
    def __init__(self, password):
        self.salt = os.urandom(16)
        key, mac, self.verify = _aes_keys(password, self.salt)
        self.ctr = _AesCtr(key)
        self.mac = hmac.new(mac, digestmod="sha1")

    def header(self):
        return self.salt + self.verify

    def update(self, data):
        enc = self.ctr.process(data)
        self.mac.update(enc)
        return enc

    def finish(self):
        return self.mac.digest()[:10]


AES_OVERHEAD = 16 + 2 + 10


def _aes_extra(method):
    return struct.pack("<HHH2sBH", 0x9901, 7, 2, b"AE", 3, method)


# ---------------------------------------------------------------- régi ZipCrypto (csak olvasás)

def _crc_table():
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0xEDB88320 if c & 1 else c >> 1
        t.append(c)
    return t


class _ZipCrypto:
    _table = None

    def __init__(self, password):
        if _ZipCrypto._table is None:
            _ZipCrypto._table = _crc_table()
        self.k = [305419896, 591751049, 878082192]
        for b in password.encode("utf-8"):
            self._update(b)

    def _update(self, b):
        t, k = self._table, self.k
        k[0] = (k[0] >> 8) ^ t[(k[0] ^ b) & 0xFF]
        k[1] = ((k[1] + (k[0] & 0xFF)) * 134775813 + 1) & U32
        k[2] = (k[2] >> 8) ^ t[(k[2] ^ (k[1] >> 24)) & 0xFF]

    def decrypt(self, data):
        out = bytearray(len(data))
        for i, c in enumerate(data):
            t = self.k[2] | 2
            p = c ^ (((t * (t ^ 1)) >> 8) & 0xFF)
            self._update(p)
            out[i] = p
        return bytes(out)


# ---------------------------------------------------------------- írás

def _dos_time(ts):
    t = time.localtime(max(ts, 315532800))
    if t.tm_year < 1980:
        t = time.localtime(315532800)
    return ((t.tm_hour << 11) | (t.tm_min << 5) | (t.tm_sec // 2),
            (((min(t.tm_year, 2107) - 1980) << 9) | (t.tm_mon << 5) | t.tm_mday))


def _ts_extra(mtime):
    return struct.pack("<HHBI", 0x5455, 5, 1, int(mtime) & U32)


class _Rec:
    """Egy elem adatai a központi könyvtárhoz."""
    __slots__ = ("name", "flags", "method", "dtime", "ddate", "crc", "csize", "usize", "offset", "extra",
                 "ext_attr", "made_by", "need", "local_zip64")

    def central(self):
        z64, usize, csize, offset = b"", self.usize, self.csize, self.offset
        if usize >= U32:
            z64 += struct.pack("<Q", usize); usize = U32
        if csize >= U32:
            z64 += struct.pack("<Q", csize); csize = U32
        if offset >= U32:
            z64 += struct.pack("<Q", offset); offset = U32
        extra = (struct.pack("<HH", 0x0001, len(z64)) + z64 if z64 else b"") + self.extra
        need = max(self.need, 45) if z64 or self.local_zip64 else self.need
        return CENTRAL.pack(0x02014B50, self.made_by, need, self.flags, self.method, self.dtime, self.ddate,
                            self.crc, csize, usize, len(self.name), len(extra), 0, 0, 0, self.ext_attr,
                            offset) + self.name + extra


class _Writer:
    def __init__(self, out, password=None):
        self.out = out
        self.password = password
        self.recs = []

    def _new(self, name, mtime, is_dir):
        r = _Rec()
        r.name = name.encode("utf-8")
        r.flags = FLAG_UTF8
        r.dtime, r.ddate = _dos_time(mtime)
        r.extra = _ts_extra(mtime)
        r.ext_attr = 0x10 if is_dir else 0x20
        r.made_by = 63  # 6.3, MS-DOS/Windows attribútumok
        r.offset = self.out.tell()
        r.crc = r.csize = r.usize = 0
        r.method, r.need, r.local_zip64 = STORED, 20, False
        return r

    def _local(self, r, real_method):
        extra = b""
        sizes = (r.csize, r.usize)
        if r.local_zip64:
            extra += struct.pack("<HHQQ", 0x0001, 16, r.usize, r.csize)
            sizes = (U32, U32)
        extra += r.extra
        return LOCAL.pack(0x04034B50, max(r.need, 45) if r.local_zip64 else r.need, r.flags, r.method,
                          r.dtime, r.ddate, r.crc, *sizes, len(r.name), len(extra)) + r.name + extra

    def _setup(self, r, method, crc, usize):
        r.usize = usize
        r.local_zip64 = usize >= U32 - 1024
        r.need = NEED.get(method, 20)
        if method == LZMA:
            r.flags |= FLAG_LZMA_EOS
        if self.password:
            r.flags |= FLAG_ENCRYPTED
            r.method, r.crc = AES, 0  # AE-2: a CRC helyett a HMAC véd
            r.need = max(r.need, 51)
            r.extra += _aes_extra(method)
        else:
            r.method, r.crc = method, crc

    def add_dir(self, name, mtime):
        r = self._new(name.rstrip("/") + "/", mtime, True)
        self.out.write(self._local(r, STORED))
        self.recs.append(r)

    def add_data(self, name, mtime, method, crc, usize, data):
        r = self._new(name, mtime, False)
        self._setup(r, method, crc, usize)
        if self.password:
            enc = _AesEncryptor(self.password)
            data = enc.header() + enc.update(data) + enc.finish()
        r.csize = len(data)
        self.out.write(self._local(r, method))
        self.out.write(data)
        self.recs.append(r)

    def add_stream(self, name, mtime, path, usize, method, make_compressor, on_chunk):
        """Nagy fájl darabonként; make_compressor() -> (fejléc bájtok, compress(chunk), flush())."""
        r = self._new(name, mtime, False)
        self._setup(r, method, 0, usize)
        start = self.out.tell()
        self.out.write(self._local(r, method))
        data_pos = self.out.tell()
        enc = _AesEncryptor(self.password) if self.password else None
        put = (lambda b: self.out.write(enc.update(b))) if enc else self.out.write
        if enc:
            self.out.write(enc.header())
        crc = 0
        head, comp, flush = make_compressor()
        put(head)
        with open(path, "rb") as f:
            while chunk := f.read(CHUNK):
                crc = zlib.crc32(chunk, crc)
                put(comp(chunk))
                on_chunk(len(chunk))
        put(flush())
        if enc:
            self.out.write(enc.finish())
        r.csize = self.out.tell() - data_pos
        if not self.password:
            r.crc = crc
        end = self.out.tell()
        self.out.seek(start)
        self.out.write(self._local(r, method))
        self.out.seek(end)
        self.recs.append(r)
        return r.csize - (AES_OVERHEAD if enc else 0)

    def copy(self, src, rec):
        """Meglévő elem bájtra változatlan átmásolása egy másik ZIP-ből (újratömörítés nélkül)."""
        src.f.seek(rec.offset)
        hdr = src.f.read(LOCAL.size)
        if hdr[:4] != b"PK\x03\x04":
            raise ZarError(f"Sérült helyi fejléc: {rec.name.decode('utf-8', 'replace')}")
        nlen, xlen = struct.unpack("<HH", hdr[26:30])
        rest = src.f.read(nlen + xlen)
        local_zip64 = _has_extra(rest[nlen:], 0x0001)
        length = rec.csize
        new = _Rec()
        for k in _Rec.__slots__:
            setattr(new, k, getattr(rec, k))
        new.offset = self.out.tell()
        new.local_zip64 = local_zip64
        self.out.write(hdr + rest)
        _copy_bytes(src.f, self.out, length)
        if rec.flags & FLAG_DESCRIPTOR:
            sig = src.f.read(4)
            size = (24 if local_zip64 else 16) if sig == b"PK\x07\x08" else (20 if local_zip64 else 12)
            self.out.write(sig + src.f.read(size - 4))
        self.recs.append(new)

    def finish(self):
        cd_start = self.out.tell()
        for r in self.recs:
            self.out.write(r.central())
        cd_end = self.out.tell()
        n, cd_size = len(self.recs), cd_end - cd_start
        if n >= 0xFFFF or cd_size >= U32 or cd_start >= U32:
            self.out.write(struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, 45, 45, 0, 0, n, n, cd_size, cd_start))
            self.out.write(struct.pack("<IIQI", 0x07064B50, 0, cd_end, 1))
        self.out.write(struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, min(n, 0xFFFF), min(n, 0xFFFF),
                                   min(cd_size, U32), min(cd_start, U32), 0))


def _copy_bytes(src, dst, n):
    while n > 0:
        b = src.read(min(CHUNK, n))
        if not b:
            raise ZarError("Az archívum csonka")
        dst.write(b)
        n -= len(b)


def _has_extra(extra, wanted):
    return any(i == wanted for i, _ in _iter_extra(extra))


def _iter_extra(extra):
    i = 0
    while i + 4 <= len(extra):
        eid, size = struct.unpack_from("<HH", extra, i)
        yield eid, extra[i + 4:i + 4 + size]
        i += 4 + size


def _stream_compressor(level, mode, group):
    """Nagy fájlokhoz: (módszer, kódnév, gyár)."""
    if group == "stored":
        return STORED, "Tárolt", lambda: (b"", lambda b: b, lambda: b"")
    if mode == "compat" or level == 1:
        def make():
            c = zlib.compressobj(6 if level == 1 else 9, zlib.DEFLATED, -15, 9)
            return b"", c.compress, c.flush
        return DEFLATED, "Deflate", make

    def make_lzma():
        f = _lzma_filter(1 << 40)
        c = lzma.LZMACompressor(format=lzma.FORMAT_RAW, filters=[f])
        return _lzma_header(f), c.compress, c.flush
    return LZMA, "LZMA", make_lzma


def _add_items(w, items, level, mode, workers, prog, tick, cancel):
    """Új fájlok/mappák tömörítése a writerbe. -> {kódnév: db}"""
    codecs = {}
    pending, it = [], iter(items)

    def load(item):
        path, rel, typ = item
        if typ == "d" or cancel.is_set() or os.path.getsize(path) > STREAM_MIN:
            return None
        with open(path, "rb") as f:
            data = f.read()
        return (zlib.crc32(data), len(data)) + _compress(path, data, level, mode, cancel)

    def fill():
        while len(pending) < workers * 2:
            item = next(it, None)
            if item is None:
                return
            pending.append((item, pool.submit(load, item)))

    def count(name):
        codecs[name] = codecs.get(name, 0) + 1

    with ThreadPoolExecutor(workers) as pool:
        try:
            fill()
            while pending:
                (path, rel, typ), fut = pending.pop(0)
                res = fut.result()
                fill()
                tick()
                mtime = os.path.getmtime(path)
                if typ == "d":
                    w.add_dir(rel, mtime)
                    continue
                if res is None:
                    size = os.path.getsize(path)
                    method, name, make = _stream_compressor(level, mode, classify(path, size))
                    start = w.out.tell()

                    def on_chunk(n, rel=rel):
                        prog.done += n
                        tick(detail=rel)

                    done_before = prog.done
                    csize = w.add_stream(rel, mtime, path, size, method, make, on_chunk)
                    if method != STORED and csize >= size:  # nem tömöríthető: tárolva újra
                        w.recs.pop()
                        w.out.seek(start)
                        w.out.truncate()
                        prog.done = done_before
                        w.add_stream(rel, mtime, path, size, STORED, lambda: (b"", lambda b: b, lambda: b""),
                                     on_chunk)
                        name = "Tárolt"
                    count(name)
                else:
                    crc, size, name, method, data = res
                    w.add_data(rel, mtime, method, crc, size, data)
                    count(name)
                    prog.done += size
                    tick(detail=rel)
        except BaseException:
            cancel.set()
            raise
    return codecs


def _default_workers(level, workers):
    return workers or max(1, min(os.cpu_count() or 2, 8 if level < 3 else 4))


def _finish_tmp(tmp_path, archive_path, write):
    try:
        with open(tmp_path, "wb") as out:
            result = write(out)
        os.replace(tmp_path, archive_path)
        return result
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def create_zip(archive_path, inputs, level=3, password=None, mode="strong", workers=None, progress=None,
               cancel=None):
    """ZIP létrehozása. A visszatérési érték ugyanolyan szerkezetű, mint az archive.create()-é."""
    if mode not in MODES:
        raise ValueError(mode)
    cancel = cancel or threading.Event()
    prog, tick = _tracker(progress, cancel)
    workers = _default_workers(level, workers)
    target = os.path.abspath(archive_path)
    items = [it for it in collect(inputs) if os.path.abspath(it[0]) != target]
    total = sum(os.path.getsize(p) for p, _, t in items if t == "f")
    tick(stage="Tömörítés", total=total, done=0, detail="")

    def write(out):
        w = _Writer(out, password)
        codecs = _add_items(w, items, level, mode, workers, prog, tick, cancel)
        w.finish()
        return codecs

    codecs = _finish_tmp(archive_path + ".tmp", archive_path, write)
    tick(stage="Kész", detail="")
    return {"files": sum(t == "f" for _, _, t in items), "input": total, "output": os.path.getsize(archive_path),
            "dup_saved": 0, "blocks": 0, "seconds": time.time() - prog.started, "codecs": codecs}


def append_zip(archive_path, inputs, password=None, level=3, dest="", on_conflict="replace", mode="strong",
               workers=None, progress=None, cancel=None):
    """Fájlok hozzáadása meglévő ZIP-hez. A régi elemek bájtra változatlanul átmásolódnak (nincs
    újratömörítés), a felülírtak kimaradnak. Új fájlba íródik, és csak a végén cseréli le a régit,
    így hiba vagy megszakítás esetén az eredeti érintetlen marad."""
    if on_conflict not in CONFLICT_MODES:
        raise ValueError(on_conflict)
    cancel = cancel or threading.Event()
    prog, tick = _tracker(progress, cancel)
    workers = _default_workers(level, workers)
    dest = dest.replace("\\", "/").strip("/")
    _safe_join("x", dest)

    with ZipArchive(archive_path, password) as src:
        existing = {e["p"]: e for e in src.entries}
        if src.encrypted and not password:
            raise WrongPassword("Az archívum jelszóval védett")
        items, skipped, replaced = [], [], set()
        target = os.path.abspath(archive_path)
        for path, rel, kind in collect(inputs):
            if os.path.abspath(path) == target:
                continue
            rel = f"{dest}/{rel}" if dest else rel
            old = existing.get(rel)
            if old is None or old.get("_implicit"):
                items.append((path, rel, kind))
            elif kind == "d" and old["t"] == "d":
                continue
            elif on_conflict == "skip" or (on_conflict == "newer" and os.stat(path).st_mtime <= old["m"] + 2):
                skipped.append(rel)
            else:
                replaced.add(rel)
                items.append((path, rel, kind))
        parents = []
        if dest:
            parts = dest.split("/")
            for i in range(1, len(parts) + 1):
                p = "/".join(parts[:i])
                if p not in existing or existing[p].get("_implicit"):
                    parents.append(p)
        if not items and not parents:
            return {"files": 0, "input": 0, "output": os.path.getsize(archive_path), "dup_saved": 0,
                    "blocks": 0, "seconds": 0.0, "codecs": {}, "skipped": skipped, "replaced": []}
        total = sum(os.path.getsize(p) for p, _, t in items if t == "f")
        tick(stage="Tömörítés", total=total, done=0, detail="")

        def write(out):
            w = _Writer(out, password)
            for e in src.entries:
                if "_r" in e and e["p"] not in replaced:
                    w.copy(src, e["_r"])
            for p in parents:
                w.add_dir(p, time.time())
            codecs = _add_items(w, items, level, mode, workers, prog, tick, cancel)
            w.finish()
            return codecs

        codecs = _finish_tmp(archive_path + ".tmp", archive_path + ".new", write)
    os.replace(archive_path + ".new", archive_path)
    tick(stage="Kész", detail="")
    return {"files": sum(t == "f" for _, _, t in items), "input": total, "output": os.path.getsize(archive_path),
            "dup_saved": 0, "blocks": 0, "seconds": time.time() - prog.started, "codecs": codecs,
            "skipped": skipped, "replaced": sorted(replaced)}


def delete_zip(archive_path, names, password=None):
    """Elemek törlése: a többi bájtra változatlanul átmásolódik egy új fájlba, így a hely azonnal felszabadul."""
    with ZipArchive(archive_path, password) as src:
        removed = src._select(names)
        if not removed:
            raise ZarError("A megadott elemek nem találhatók az archívumban")
        gone = {e["p"] for e in removed}

        def write(out):
            w = _Writer(out)
            for e in src.entries:
                if "_r" in e and e["p"] not in gone:
                    w.copy(src, e["_r"])
            w.finish()

        _finish_tmp(archive_path + ".tmp", archive_path + ".new", write)
    os.replace(archive_path + ".new", archive_path)
    return {"files": sum(e["t"] == "f" for e in removed), "dirs": sum(e["t"] == "d" for e in removed),
            "reclaimable": 0}


# ---------------------------------------------------------------- olvasás

def _oem_codec():
    try:
        import ctypes
        return f"cp{ctypes.windll.kernel32.GetOEMCP()}"
    except Exception:
        return "cp437"


def _filetime(ft):
    return ft / 1e7 - 11644473600


class _Decoder:
    """Darabonként etethető kitömörítő: feed(bájtok) -> bájtok, finish() -> bájtok."""

    def __init__(self, method, usize):
        self.method, self.usize, self.out_len = method, usize, 0
        self.head = b""
        self.d = None
        if method == STORED:
            self._feed = lambda b: b
        elif method == DEFLATED:
            self.d = zlib.decompressobj(-15)
            self._feed = self.d.decompress
        elif method == DEFLATE64:
            try:
                import inflate64
            except ImportError:
                raise ZarError("Deflate64 tömörítés: a kibontásához az inflate64 csomag kell")
            self.d = inflate64.Inflater()
            self._feed = self.d.inflate
        elif method == BZIP2:
            self.d = bz2.BZ2Decompressor()
            self._feed = self.d.decompress
        elif method == ZSTD:
            import zstandard
            self.d = zstandard.ZstdDecompressor(max_window_size=1 << 31).decompressobj()
            self._feed = self.d.decompress
        elif method == XZ:
            self.d = lzma.LZMADecompressor(format=lzma.FORMAT_XZ)
            self._feed = self.d.decompress
        elif method in (LZMA, PPMD):
            self._feed = None  # a fejléc beolvasása után jön létre
        else:
            raise ZarError(f"Nem támogatott tömörítési módszer: {METHOD_NAMES.get(method, method)}")

    def _start(self):
        if self.method == LZMA:
            if len(self.head) < 4:
                return False
            psize = struct.unpack_from("<H", self.head, 2)[0]
            if len(self.head) < 4 + psize:
                return False
            f = lzma._decode_filter_properties(lzma.FILTER_LZMA1, self.head[4:4 + psize])
            self.d = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=[f])
            self._feed = self.d.decompress
            rest, self.head = self.head[4 + psize:], b""
            return rest
        if len(self.head) < 2:
            return False
        import pyppmd
        v = struct.unpack_from("<H", self.head)[0]
        order, mem, restore = (v & 0xF) + 1, ((v >> 4) & 0xFF) + 1, v >> 12
        if order < 2 or restore > 2:
            raise ZarError("Hibás PPMd fejléc")
        self.d = pyppmd.Ppmd8Decoder(order, mem * MB, restore)
        self._feed = lambda b: self.d.decode(b, self.usize - self.out_len)
        rest, self.head = self.head[2:], b""
        return rest

    def feed(self, data):
        if self._feed is None:
            self.head += data
            data = self._start()
            if data is False:
                return b""
        out = self._feed(data) if data else b""
        self.out_len += len(out)
        return out

    def finish(self):
        if self._feed is None:
            raise ZarError("Csonka tömörített adat")
        out = b""
        if self.method == PPMD:
            while self.out_len < self.usize:
                b = self.d.decode(b"", self.usize - self.out_len)
                if not b:
                    break
                out += b
                self.out_len += len(b)
        elif self.method == DEFLATED:
            out = self.d.flush()
            self.out_len += len(out)
        return out


class ZipArchive:
    """Ugyanaz a felület, mint az archive.Archive-é (entries, extract, test, read, stats)."""

    def __init__(self, path, password=None):
        self.path = path
        self.password = password
        self.f = open(path, "rb")
        try:
            self._read_directory()
            self.encrypted = any(r.flags & FLAG_ENCRYPTED for r in self.recs)
            if self.encrypted:
                if not password:
                    raise WrongPassword("Az archívum jelszóval védett")
                first = next(r for r in self.recs if r.flags & FLAG_ENCRYPTED)
                self._check_password(first)
        except BaseException:
            self.f.close()
            raise
        self.created = os.path.getmtime(path)

    # ---- központi könyvtár
    def _read_directory(self):
        f = self.f
        f.seek(0, os.SEEK_END)
        size = f.tell()
        tail_len = min(size, 65536 + 22)
        f.seek(size - tail_len)
        tail = f.read()
        pos = tail.rfind(b"PK\x05\x06")
        if pos < 0:
            raise ZarError("Ez nem ZIP archívum, vagy sérült (nincs központi könyvtár)")
        eocd_pos = size - tail_len + pos
        _, disk, _, _, n, cd_size, cd_off, _ = struct.unpack_from("<IHHHHIIH", tail, pos)
        end_of_cd = eocd_pos
        if n == 0xFFFF or cd_size == U32 or cd_off == U32:
            loc = tail.rfind(b"PK\x06\x07", 0, pos)
            if loc >= 0:
                _, _, z64_off, _ = struct.unpack_from("<IIQI", tail, loc)
                f.seek(z64_off)
                z = f.read(56)
                if z[:4] == b"PK\x06\x06":
                    n, cd_size, cd_off = struct.unpack_from("<QQQ", z, 32)
                    end_of_cd = z64_off
        # Elé fűzött adat (pl. önkicsomagoló): az eltolások ennyivel csúsznak
        self.delta = delta = end_of_cd - cd_size - cd_off
        f.seek(cd_off + delta)
        cd = f.read(cd_size)
        oem = _oem_codec()
        self.recs, self.entries = [], []
        seen = set()
        i = 0
        for _ in range(n):
            if cd[i:i + 4] != b"PK\x01\x02":
                raise ZarError("Sérült központi könyvtár")
            (_, made_by, need, flags, method, dtime, ddate, crc, csize, usize, nlen, xlen, clen, _, _,
             ext_attr, offset) = CENTRAL.unpack_from(cd, i)
            raw_name = cd[i + 46:i + 46 + nlen]
            extra = cd[i + 46 + nlen:i + 46 + nlen + xlen]
            i += 46 + nlen + xlen + clen
            mtime, uname, keep = None, None, b""
            for eid, data in _iter_extra(extra):
                if eid == 0x0001:
                    vals = list(struct.unpack_from(f"<{len(data) // 8}Q", data))
                    if usize == U32 and vals:
                        usize = vals.pop(0)
                    if csize == U32 and vals:
                        csize = vals.pop(0)
                    if offset == U32 and vals:
                        offset = vals.pop(0)
                    continue
                keep += struct.pack("<HH", eid, len(data)) + data
                if eid == 0x5455 and len(data) >= 5 and data[0] & 1:
                    mtime = struct.unpack_from("<I", data, 1)[0]
                elif eid == 0x000A and len(data) >= 32:
                    j = 4
                    while j + 4 <= len(data):
                        tag, tsize = struct.unpack_from("<HH", data, j)
                        if tag == 1 and tsize >= 8 and mtime is None:
                            mtime = _filetime(struct.unpack_from("<Q", data, j + 4)[0])
                        j += 4 + tsize
                elif eid == 0x7075 and len(data) > 5:
                    uname = data[5:].decode("utf-8", "replace")
            if flags & FLAG_UTF8:
                name = raw_name.decode("utf-8", "replace")
            else:
                name = uname or raw_name.decode(oem, "replace")
            if mtime is None:
                try:
                    mtime = time.mktime(((ddate >> 9) + 1980, (ddate >> 5) & 0xF, ddate & 0x1F,
                                         dtime >> 11, (dtime >> 5) & 0x3F, (dtime & 0x1F) * 2, 0, 0, -1))
                except (OverflowError, ValueError):
                    mtime = 0
            r = _Rec()
            r.name, r.flags, r.method, r.dtime, r.ddate = raw_name, flags, method, dtime, ddate
            r.crc, r.csize, r.usize, r.offset = crc, csize, usize, offset + delta
            r.extra, r.ext_attr, r.made_by, r.need, r.local_zip64 = keep, ext_attr, made_by, need, False
            self.recs.append(r)
            p = name.replace("\\", "/").strip("/")
            if not p:
                continue
            is_dir = name.endswith(("/", "\\")) or (ext_attr & 0x10 and usize == 0 and (made_by >> 8) in (0, 10, 11))
            e = {"p": p, "t": "d" if is_dir else "f", "s": 0 if is_dir else usize, "m": mtime, "_r": r}
            self.entries.append(e)
            seen.add(p)
        # Hiányzó szülőmappák (sok ZIP nem tárolja őket külön)
        stamp = os.path.getmtime(self.path)
        for e in list(self.entries):
            parts = e["p"].split("/")[:-1]
            for k in range(1, len(parts) + 1):
                p = "/".join(parts[:k])
                if p not in seen:
                    seen.add(p)
                    self.entries.append({"p": p, "t": "d", "s": 0, "m": stamp, "_implicit": True})

    def _data_start(self, r):
        self.f.seek(r.offset)
        hdr = self.f.read(LOCAL.size)
        if hdr[:4] != b"PK\x03\x04":
            raise ZarError("Sérült helyi fejléc")
        nlen, xlen = struct.unpack("<HH", hdr[26:30])
        return r.offset + LOCAL.size + nlen + xlen

    def _aes_info(self, r):
        for eid, data in _iter_extra(r.extra):
            if eid == 0x9901 and len(data) >= 7:
                return struct.unpack_from("<H2sBH", data)
        raise ZarError("Hiányos AES-adatok")

    def _check_password(self, r):
        start = self._data_start(r)
        self.f.seek(start)
        if r.method == AES:
            version, _, strength, _ = self._aes_info(r)
            salt_len = 4 * (strength + 1)
            salt, verify = self.f.read(salt_len), self.f.read(2)
            if self._aes_keys_any(salt, strength)[2] != verify:
                raise WrongPassword("Hibás jelszó")
        else:
            head = _ZipCrypto(self.password).decrypt(self.f.read(12))
            check = (r.dtime >> 8) if r.flags & FLAG_DESCRIPTOR else (r.crc >> 24)
            if head[11] != check:
                raise WrongPassword("Hibás jelszó")

    def _aes_keys_any(self, salt, strength):
        klen = 8 * (strength + 1)  # 16 / 24 / 32 bájt
        k = hashlib.pbkdf2_hmac("sha1", self.password.encode("utf-8"), salt, 1000, 2 * klen + 2)
        return k[:klen], k[klen:2 * klen], k[2 * klen:]

    def _chunks(self, r, cancel=None):
        """A tárolt (titkosított/tömörített) adat darabjai, visszafejtve; a végén a HMAC ellenőrzése."""
        start = self._data_start(r)
        remaining = r.csize
        pos = start
        method, check_crc = r.method, True
        dec = mac = None
        zc = None
        if r.flags & FLAG_ENCRYPTED:
            if not self.password:
                raise WrongPassword("Az archívum jelszóval védett")
            self.f.seek(pos)
            if method == AES:
                version, _, strength, method = self._aes_info(r)
                salt_len = 4 * (strength + 1)
                salt, verify = self.f.read(salt_len), self.f.read(2)
                key, mac_key, ver = self._aes_keys_any(salt, strength)
                if ver != verify:
                    raise WrongPassword("Hibás jelszó")
                dec, mac = _AesCtr(key), hmac.new(mac_key, digestmod="sha1")
                check_crc = version == 1
                pos += salt_len + 2
                remaining -= salt_len + 2 + 10
            else:
                zc = _ZipCrypto(self.password)
                zc.decrypt(self.f.read(12))
                pos += 12
                remaining -= 12
        if remaining < 0:
            raise ZarError("Sérült elem")

        def gen():
            p, left = pos, remaining
            while left > 0:
                if cancel is not None and cancel.is_set():
                    raise Cancelled("Megszakítva")
                self.f.seek(p)
                b = self.f.read(min(CHUNK, left))
                if not b:
                    raise ZarError("Az archívum csonka")
                p += len(b)
                left -= len(b)
                if mac:
                    mac.update(b)
                    b = dec.process(b)
                elif zc:
                    b = zc.decrypt(b)
                yield b
            if mac:
                self.f.seek(p)
                if not hmac.compare_digest(mac.digest()[:10], self.f.read(10)):
                    raise ZarError("Sérült fájl (hitelesítési hiba)")
        return method, check_crc, gen()

    def iter_entry(self, entry, cancel=None):
        r = entry["_r"]
        method, check_crc, chunks = self._chunks(r, cancel)
        d = _Decoder(method, r.usize)
        crc, size = 0, 0
        for b in chunks:
            out = d.feed(b)
            if out:
                crc, size = zlib.crc32(out, crc), size + len(out)
                yield out
        out = d.finish()
        if out:
            crc, size = zlib.crc32(out, crc), size + len(out)
            yield out
        if size != r.usize:
            raise ZarError(f"Méreteltérés: {entry['p']}")
        if check_crc and crc != r.crc:
            raise ZarError(f"Ellenőrzőösszeg-hiba: {entry['p']}")

    # ---- az Archive-val közös felület
    def close(self):
        self.f.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def read(self, entry):
        if entry["t"] != "f":
            return b""
        return b"".join(self.iter_entry(entry))

    def space(self):
        return {"dead_raw": 0, "reclaimable": 0}

    def stats(self):
        files = [e for e in self.entries if e["t"] == "f"]
        codecs = {}
        aes = False
        for e in files:
            r = e["_r"]
            m = r.method
            if m == AES:
                aes = True
                m = self._aes_info(r)[3]
            n = METHOD_NAMES.get(m, f"#{m}")
            codecs[n] = codecs.get(n, 0) + 1
        return {"files": len(files), "dirs": len(self.entries) - len(files),
                "unpacked": sum(e["s"] for e in files), "packed": os.path.getsize(self.path),
                "blocks": len(files), "encrypted": self.encrypted, "codecs": codecs, "format": "zip",
                "encryption": ("AES-256 (a fájlnevek látszanak)" if aes else "ZipCrypto (gyenge)")
                if self.encrypted else "nincs", "dead_raw": 0, "reclaimable": 0}

    def _select(self, names):
        if not names:
            return list(self.entries)
        names = [n.replace("\\", "/").rstrip("/") for n in names]
        return [e for e in self.entries if any(e["p"] == n or e["p"].startswith(n + "/") for n in names)]

    def extract(self, dest, names=None, progress=None, cancel=None, overwrite=True):
        cancel = cancel or threading.Event()
        sel = self._select(names)
        prog = Progress(total=sum(e["s"] for e in sel if e["t"] == "f"), stage="Kibontás")
        dirs = []
        for e in sorted(sel, key=lambda e: e.get("_r").offset if "_r" in e else -1):
            if cancel.is_set():
                raise Cancelled("Megszakítva")
            target = _safe_join(dest, e["p"])
            if e["t"] == "d":
                os.makedirs(target, exist_ok=True)
                if not e.get("_implicit"):
                    dirs.append((target, e["m"]))
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if not overwrite and os.path.exists(target):
                continue
            tmp = target + ".zalar-tmp"
            try:
                with open(tmp, "wb") as f:
                    for b in self.iter_entry(e, cancel):
                        f.write(b)
                        prog.done += len(b)
                        prog.detail = e["p"]
                        if progress:
                            progress(prog)
                os.replace(tmp, target)
            except BaseException:
                if os.path.exists(tmp):
                    os.remove(tmp)
                raise
            os.utime(target, (e["m"], e["m"]))
        for d, m in dirs:
            try:
                os.utime(d, (m, m))
            except OSError:
                pass
        return len(sel)

    def test(self, progress=None, cancel=None):
        cancel = cancel or threading.Event()
        files = [e for e in self.entries if e["t"] == "f"]
        prog = Progress(total=sum(e["s"] for e in files), stage="Ellenőrzés")
        bad = []
        for e in files:
            if cancel.is_set():
                raise Cancelled("Megszakítva")
            try:
                for b in self.iter_entry(e, cancel):
                    prog.done += len(b)
                    prog.detail = e["p"]
                    if progress:
                        progress(prog)
            except Cancelled:
                raise
            except (ZarError, OSError, lzma.LZMAError, zlib.error, EOFError, ValueError):
                bad.append(e["p"])
        return bad


def is_encrypted(path):
    try:
        with ZipArchive(path) as z:
            return z.encrypted
    except WrongPassword:
        return True
