"""ZAR archívum formátum: írás, olvasás, ellenőrzés.

Felépítés:
  FEJLÉC   "ZAR\\x1a" | verzió u8 | flag u8 | [só 16 | scrypt logN,r,p | jelszó-ellenőrző 16]
  BLOKKOK  kodek u8 | szűrő u8 | param u16 | nyers méret u64 | tárolt méret u64 | adat
  INDEX    ugyanolyan blokk, benne a fájllista JSON-ként (titkosítva, ha van jelszó)
  LÁBLÉC   index pozíció u64 | "ZAREND\\x00\\x01"

Titkosításnál minden blokk adata: nonce 12 | AES-256-GCM rejtjelszöveg + tag,
a blokkfejléc pedig hitelesített (AAD), így a manipulációt is észrevesszük.
"""
import hashlib
import json
import os
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import codecs as C
from .classify import classify

MAGIC = b"ZAR\x1a"
FOOTER_MAGIC = b"ZAREND\x00\x01"
VERSION = 1
FLAG_ENCRYPTED = 1

BLOCK_HDR = struct.Struct("<BBHQQ")
FOOTER = struct.Struct("<Q8s")
MB = 1 << 20

LEVELS = {
    1: dict(name="Gyors", block=32 * MB),
    2: dict(name="Normál", block=128 * MB),
    3: dict(name="Maximum", block=256 * MB),
}


class ZarError(Exception):
    pass


class WrongPassword(ZarError):
    pass


class Cancelled(ZarError):
    pass


# ---------------------------------------------------------------- titkosítás

def _derive_key(password, salt, logn=17, r=8, p=1):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=1 << logn, r=r, p=p,
                          maxmem=256 * MB, dklen=32)


def _key_check(key):
    return hashlib.sha256(key + b"zar-check").digest()[:16]


class _Cipher:
    def __init__(self, key):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        self.aes = AESGCM(key)

    def seal(self, data, aad):
        nonce = os.urandom(12)
        return nonce + self.aes.encrypt(nonce, data, aad)

    def open(self, data, aad):
        from cryptography.exceptions import InvalidTag
        try:
            return self.aes.decrypt(data[:12], data[12:], aad)
        except InvalidTag:
            raise ZarError("Sérült vagy manipulált blokk (hitelesítés sikertelen)")


# ---------------------------------------------------------------- segédek

def _hash_file(path):
    h = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as f:
        while chunk := f.read(4 * MB):
            h.update(chunk)
    return h.hexdigest()


def _safe_join(root, rel):
    """Megakadályozza, hogy egy rosszindulatú archívum a célmappán kívülre írjon."""
    rel = rel.replace("\\", "/")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts) or (parts and (":" in parts[0])):
        raise ZarError(f"Veszélyes útvonal az archívumban: {rel}")
    dest = os.path.abspath(os.path.join(root, *parts))
    if not dest.startswith(os.path.abspath(root)):
        raise ZarError(f"Veszélyes útvonal az archívumban: {rel}")
    return dest


def collect(paths):
    """Bemeneti fájlok/mappák bejárása -> [(abszolút út, archívumbeli út, típus)]"""
    out = []
    for p in paths:
        p = os.path.abspath(p)
        if not os.path.exists(p):
            raise ZarError(f"Nem található: {p}")
        base = os.path.dirname(p.rstrip("\\/"))
        if os.path.isfile(p):
            out.append((p, os.path.relpath(p, base).replace("\\", "/"), "f"))
            continue
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames.sort()
            rel = os.path.relpath(dirpath, base).replace("\\", "/")
            out.append((dirpath, rel, "d"))
            for fn in sorted(filenames):
                fp = os.path.join(dirpath, fn)
                if os.path.isfile(fp):
                    out.append((fp, f"{rel}/{fn}", "f"))
    return out


@dataclass
class Progress:
    total: int = 0
    done: int = 0
    stage: str = ""
    detail: str = ""
    started: float = field(default_factory=time.time)


# ---------------------------------------------------------------- tömörítő folyamat (közös)

def _tracker(progress, cancel):
    prog = Progress()

    def tick(**kw):
        for k, v in kw.items():
            setattr(prog, k, v)
        if progress:
            progress(prog)
        if cancel.is_set():
            raise Cancelled("Megszakítva")
    return prog, tick


def _scan(items, prog, tick, known=None):
    """Hash + duplikáció-szűrés + osztályozás.
    known: {(méret, hash): (blokk, eltolás)} - az archívumban már meglévő tartalom."""
    known = known or {}
    files = [i for i in items if i[2] == "f"]
    total = sum(os.path.getsize(f[0]) for f in files)
    tick(stage="Elemzés", total=total)
    entries, unique = [], {}
    for src, rel, kind in items:
        st = os.stat(src)
        e = {"p": rel, "t": kind, "m": st.st_mtime}
        if kind == "f":
            e["s"] = st.st_size
            e["h"] = _hash_file(src)
            key = (st.st_size, e["h"])
            if st.st_size and key not in unique and key not in known:
                unique[key] = {"src": src, "rel": rel, "size": st.st_size, "group": classify(src, st.st_size)}
            e["_key"] = key
            prog.done += st.st_size
            tick(detail=rel)
        entries.append(e)
    dup_saved = total - sum(u["size"] for u in unique.values())
    return entries, unique, total, dup_saved


def _plan_blocks(unique, level):
    """Csoportosítás és tömör (solid) blokkokra bontás."""
    limit = LEVELS[level]["block"]
    groups = {}
    for u in unique.values():
        groups.setdefault(u["group"], []).append(u)
    blocks = []
    for g in sorted(groups):
        # Azonos kiterjesztésűek egymás mellé -> a szótár jobban kihasználható
        members = sorted(groups[g], key=lambda u: (os.path.splitext(u["rel"])[1].lower(),
                                                   os.path.basename(u["rel"]).lower(), u["rel"]))
        cur, cur_size = [], 0
        for u in members:
            if cur and cur_size + u["size"] > limit:
                blocks.append((g, cur))
                cur, cur_size = [], 0
            cur.append(u)
            cur_size += u["size"]
        if cur:
            blocks.append((g, cur))
    return blocks


def _pack(out, blocks, level, cipher, workers, prog, tick, cancel, first_index=0):
    """Blokkok tömörítése párhuzamosan, írás sorrendben a fájl aktuális végére."""
    prog.done = 0
    tick(stage="Tömörítés", total=sum(u["size"] for _, m in blocks for u in m))
    lock = threading.Lock()

    def work(block):
        g, members = block
        if cancel.is_set():
            raise Cancelled("Megszakítva")
        data = bytearray()
        for u in members:
            u["offset"] = len(data)
            with open(u["src"], "rb") as f:
                if "src_off" in u:  # optimalizálásnál egy ideiglenes gyűjtőfájl darabja
                    f.seek(u["src_off"])
                    data += f.read(u["size"])
                else:
                    data += f.read()
        data = bytes(data)
        if C.is_incompressible(data):
            g = "stored"
        elif g == "stored" and level >= 3:
            g = "binary"  # pl. tömörítetlen ZIP: Maximum módban ezt is megpróbáljuk
        codec, flt, params, comp = _best(g, data, level, cancel)
        with lock:
            prog.done += len(data)
        tick(detail=f"{members[0]['rel']} ({len(members)} fájl, {C.CODEC_NAMES[codec]}{C.FILTER_NAMES[flt]})")
        return codec, flt, params, len(data), comp, members

    meta = []
    with ThreadPoolExecutor(workers) as ex:
        # Korlátozott ablak, hogy ne töltsünk be egyszerre minden blokkot a memóriába
        it = iter(blocks)
        pending = [ex.submit(work, b) for _, b in zip(range(workers), it)]
        idx = first_index
        while pending:
            codec, flt, params, raw, comp, members = pending.pop(0).result()
            nxt = next(it, None)
            if nxt is not None:
                pending.append(ex.submit(work, nxt))
            off = out.tell()
            _write_block(out, codec, flt, params, raw, comp, cipher)
            meta.append({"o": off, "c": codec, "f": flt, "r": raw, "z": len(comp)})
            for u in members:
                u["block"], u["boff"] = idx, u["offset"]
            idx += 1
    return meta


def _resolve(entries, unique, known):
    """Az új bejegyzésekhez beírja, melyik blokk melyik pontján van a tartalmuk."""
    for e in entries:
        if e["t"] != "f":
            continue
        key = e.pop("_key")
        if e["s"] == 0:
            e["b"], e["o"] = -1, 0
        elif key in unique:
            e["b"], e["o"] = unique[key]["block"], unique[key]["boff"]
        else:
            e["b"], e["o"] = known[key]


def _write_index(out, blocks, entries, cipher, created):
    index = json.dumps({"v": VERSION, "blocks": blocks, "entries": entries, "created": created,
                        "modified": time.time()}, ensure_ascii=False, separators=(",", ":")).encode()
    p = C.lzma_params()
    comp = C.compress(C.LZMA2, C.F_NONE, index, p)
    idx_off = out.tell()
    _write_block(out, C.LZMA2, C.F_NONE, p, len(index), comp, cipher)
    out.write(FOOTER.pack(idx_off, FOOTER_MAGIC))


def _default_workers(level, workers):
    return workers or max(1, min(os.cpu_count() or 2, 8 if level < 3 else 4))


def _result(prog, files, total, dup_saved, meta, out_size, **extra):
    return {"files": files, "input": total, "output": out_size, "dup_saved": dup_saved,
            "blocks": len(meta), "seconds": time.time() - prog.started, "codecs": _codec_stats(meta), **extra}


# ---------------------------------------------------------------- létrehozás

def create(archive_path, inputs, level=3, password=None, workers=None, progress=None, cancel=None):
    """Archívum létrehozása. progress(Progress) visszahívás, cancel: threading.Event."""
    workers = _default_workers(level, workers)
    cancel = cancel or threading.Event()
    prog, tick = _tracker(progress, cancel)

    items = collect(inputs)
    entries, unique, total, dup_saved = _scan(items, prog, tick)
    blocks = _plan_blocks(unique, level)

    flags, header_extra, cipher = 0, b"", None
    if password:
        flags |= FLAG_ENCRYPTED
        salt = os.urandom(16)
        key = _derive_key(password, salt)
        header_extra = salt + bytes([17, 8, 1]) + _key_check(key)
        cipher = _Cipher(key)

    tmp_path = archive_path + ".tmp"
    try:
        with open(tmp_path, "wb") as out:
            out.write(MAGIC + bytes([VERSION, flags]) + header_extra)
            meta = _pack(out, blocks, level, cipher, workers, prog, tick, cancel)
            _resolve(entries, unique, {})
            _write_index(out, meta, entries, cipher, time.time())
        os.replace(tmp_path, archive_path)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise

    tick(stage="Kész", detail="")
    n_files = sum(e["t"] == "f" for e in entries)
    return _result(prog, n_files, total, dup_saved, meta, os.path.getsize(archive_path))


# ---------------------------------------------------------------- hozzáadás meglévőhöz

CONFLICT_MODES = ("replace", "skip", "newer")


def append(archive_path, inputs, password=None, level=3, dest="", on_conflict="replace",
           workers=None, progress=None, cancel=None):
    """Fájlok hozzáadása meglévő archívumhoz a régi blokkok újratömörítése nélkül.

    A meglévő blokkok érintetlenek maradnak; csak a régi index kerül felülírásra
    az új blokkokkal és az új indexszel. Hiba vagy megszakítás esetén az eredeti
    index visszaíródik, így az archívum változatlan marad.

    dest: archívumon belüli célmappa ("" = gyökér).
    on_conflict: azonos nevű elemnél "replace" (felülírás), "skip" (kihagyás),
                 "newer" (csak ha az új fájl frissebb).
    """
    if on_conflict not in CONFLICT_MODES:
        raise ValueError(on_conflict)
    workers = _default_workers(level, workers)
    cancel = cancel or threading.Event()
    prog, tick = _tracker(progress, cancel)

    with Archive(archive_path, password) as ar:
        old_entries, old_blocks = ar.entries, ar.blocks
        idx_off, cipher, created = ar.idx_off, ar.cipher, ar.created

    dest = dest.replace("\\", "/").strip("/")
    _safe_join("x", dest)  # ugyanaz az útvonal-ellenőrzés, mint kibontáskor
    existing = {e["p"]: e for e in old_entries}

    # Az ütközések szűrése még a hash-elés előtt, hogy a kihagyott fájlokkal ne töltsünk időt
    items, skipped, replaced = [], [], set()
    for src, rel, kind in collect(inputs):
        rel = f"{dest}/{rel}" if dest else rel
        old = existing.get(rel)
        if old is None:
            items.append((src, rel, kind))
        elif kind == "d" and old["t"] == "d":
            continue  # a mappa már létezik
        elif on_conflict == "skip" or (on_conflict == "newer" and os.stat(src).st_mtime <= old["m"] + 1):
            skipped.append(rel)
        else:
            replaced.add(rel)
            items.append((src, rel, kind))

    # A célmappa szülőmappái, ha még nincsenek az archívumban
    parents = []
    if dest:
        parts = dest.split("/")
        for i in range(1, len(parts) + 1):
            p = "/".join(parts[:i])
            if p not in existing:
                parents.append({"p": p, "t": "d", "m": time.time()})

    if not items and not parents:
        return _result(prog, 0, 0, 0, [], os.path.getsize(archive_path), skipped=skipped, replaced=[])

    known = {(e["s"], e["h"]): (e["b"], e["o"]) for e in old_entries if e["t"] == "f" and e["s"]}
    entries, unique, total, dup_saved = _scan(items, prog, tick, known)
    blocks = _plan_blocks(unique, level)

    def write(f):
        meta = _pack(f, blocks, level, cipher, workers, prog, tick, cancel, first_index=len(old_blocks))
        _resolve(entries, unique, known)
        kept = [e for e in old_entries if e["p"] not in replaced]
        _write_index(f, old_blocks + meta, kept + parents + entries, cipher, created)
        return meta

    meta = _rewrite_tail(archive_path, idx_off, write)
    tick(stage="Kész", detail="")
    n_files = sum(e["t"] == "f" for e in entries)
    return _result(prog, n_files, total, dup_saved, meta, os.path.getsize(archive_path),
                   skipped=skipped, replaced=sorted(replaced))


def _rewrite_tail(archive_path, idx_off, write):
    """A régi index helyére ír (write(f) a fájl végére dolgozik). Hiba vagy megszakítás
    esetén a régi index + lábléc visszaíródik, így az archívum bájtra változatlan marad."""
    with open(archive_path, "r+b") as f:
        f.seek(idx_off)
        tail = f.read()
        f.seek(idx_off)
        f.truncate()
        try:
            result = write(f)
            f.flush()
            os.fsync(f.fileno())
            return result
        except BaseException:
            f.seek(idx_off)
            f.truncate()
            f.write(tail)
            f.flush()
            raise


# ---------------------------------------------------------------- törlés

def delete(archive_path, names, password=None):
    """Elemek (fájlok, mappák teljes tartalommal) törlése az archívumból.

    Csak a tartalomjegyzék íródik újra, ezért azonnali. A törölt adatok helye
    az optimize() futtatásáig foglalt marad."""
    with Archive(archive_path, password) as ar:
        removed = ar._select(names)
        if not removed:
            raise ZarError("A megadott elemek nem találhatók az archívumban")
        gone = {e["p"] for e in removed}
        kept = [e for e in ar.entries if e["p"] not in gone]
        blocks, idx_off, cipher, created = ar.blocks, ar.idx_off, ar.cipher, ar.created

    _rewrite_tail(archive_path, idx_off, lambda f: _write_index(f, blocks, kept, cipher, created))
    with Archive(archive_path, password) as ar:
        reclaimable = ar.space()["reclaimable"]
    return {"files": sum(e["t"] == "f" for e in removed), "dirs": sum(e["t"] == "d" for e in removed),
            "reclaimable": reclaimable}


# ---------------------------------------------------------------- optimalizálás

def _live_ranges(entries):
    """blokk -> rendezett, összevont (eleje, vége) tartományok, amelyekre még hivatkozik fájl."""
    per = {}
    for e in entries:
        if e["t"] == "f" and e["s"]:
            per.setdefault(e["b"], set()).add((e["o"], e["o"] + e["s"]))
    merged = {}
    for b, rs in per.items():
        out = []
        for s, t in sorted(rs):
            if out and s <= out[-1][1]:
                out[-1][1] = max(out[-1][1], t)
            else:
                out.append([s, t])
        merged[b] = out
    return merged


def optimize(archive_path, password=None, level=3, workers=None, progress=None, cancel=None):
    """A felülírt/törölt adatok helyének visszanyerése.

    - teljesen élő blokk: bájtra másolódik (nincs újratömörítés)
    - teljesen halott blokk: kimarad
    - részben halott blokk: csak az élő tartalom tömörítődik újra
    Új fájlba dolgozik, és csak a végén cseréli le az eredetit."""
    workers = _default_workers(level, workers)
    cancel = cancel or threading.Event()
    prog, tick = _tracker(progress, cancel)
    before = os.path.getsize(archive_path)
    tmp_path, spool_path = archive_path + ".tmp", archive_path + ".spool"
    stats = {"copied": 0, "rebuilt": 0, "dropped": 0}

    try:
        with Archive(archive_path, password) as ar:
            if ar.space()["dead_raw"] == 0:
                return {"before": before, "after": before, "seconds": 0.0, **stats}
            live = _live_ranges(ar.entries)
            names, chunks = {}, {}
            for e in ar.entries:
                if e["t"] == "f" and e["s"]:
                    names.setdefault((e["b"], e["o"]), e["p"])
                    chunks.setdefault(e["b"], set()).add((e["o"], e["s"]))
            tick(stage="Elemzés", total=sum(b["r"] for b in ar.blocks))

            with open(tmp_path, "wb") as out, open(spool_path, "w+b") as spool:
                ar.f.seek(0)
                out.write(ar.f.read(ar.header_len))  # fejléc (só, jelszó-ellenőrző) változatlan
                meta, renum, units = [], {}, {}
                for i, b in enumerate(ar.blocks):
                    ranges = live.get(i)
                    if not ranges:
                        stats["dropped"] += 1
                    elif sum(t - s for s, t in ranges) >= b["r"]:
                        renum[i] = len(meta)
                        meta.append({**b, "o": out.tell()})
                        out.write(ar.raw_block(i))  # titkosítva is érvényes: az AAD nem függ a pozíciótól
                        stats["copied"] += 1
                    else:
                        data = ar.block(i)
                        for o, s in sorted(chunks[i]):
                            chunk = data[o:o + s]
                            name = names[(i, o)]
                            units[(i, o)] = {"src": spool_path, "src_off": spool.tell(), "size": s, "rel": name,
                                             "group": classify(name, s, chunk[:65536])}
                            spool.write(chunk)
                        stats["rebuilt"] += 1
                    prog.done += b["r"]
                    tick(detail=f"{i + 1}/{len(ar.blocks)}. blokk")
                spool.flush()

                new_meta = _pack(out, _plan_blocks(units, level), level, ar.cipher, workers, prog, tick, cancel,
                                 first_index=len(meta))
                entries = []
                for e in ar.entries:
                    e = dict(e)
                    if e["t"] == "f" and e["s"]:
                        if e["b"] in renum:
                            e["b"] = renum[e["b"]]
                        else:
                            u = units[(e["b"], e["o"])]
                            e["b"], e["o"] = u["block"], u["boff"]
                    entries.append(e)
                _write_index(out, meta + new_meta, entries, ar.cipher, ar.created)
                out.flush()
                os.fsync(out.fileno())
        os.replace(tmp_path, archive_path)
    finally:
        for p in (tmp_path, spool_path):
            if os.path.exists(p):
                os.remove(p)

    tick(stage="Kész", detail="")
    return {"before": before, "after": os.path.getsize(archive_path),
            "seconds": time.time() - prog.started, **stats}


def _codec_stats(meta):
    s = {}
    for b in meta:
        n = C.CODEC_NAMES[b["c"]] + C.FILTER_NAMES[b["f"]]
        s[n] = s.get(n, 0) + 1
    return s


def _best(group, data, level, cancel):
    """Kipróbálja a jelölteket és a legkisebb eredményt adja vissza."""
    cands = C.candidates(group, len(data), level)
    # Nagy blokknál előbb egy mintán szűkítünk, csak a 2 legjobbal tömörítünk teljesen
    if len(cands) > 2 and len(data) > 24 * MB:
        step = len(data) // 6
        sample = b"".join(data[i:i + 2 * MB] for i in range(0, len(data), step))
        scored = sorted(cands, key=lambda c: len(C.compress(c[0], c[1], sample, c[2])))
        cands = scored[:2]
    best = None
    for codec, flt, params in cands:
        if cancel.is_set():
            raise Cancelled("Megszakítva")
        comp = C.compress(codec, flt, data, params)
        if best is None or len(comp) < len(best[3]):
            best = (codec, flt, params, comp)
    if len(best[3]) >= len(data):
        best = (C.STORE, C.F_NONE, 0, data)
    return best


def _write_block(out, codec, flt, params, raw, comp, cipher):
    if cipher:
        hdr_aad = BLOCK_HDR.pack(codec, flt, params, raw, 0)
        comp = cipher.seal(comp, hdr_aad)
    out.write(BLOCK_HDR.pack(codec, flt, params, raw, len(comp)))
    out.write(comp)


# ---------------------------------------------------------------- olvasás

class Archive:
    def __init__(self, path, password=None):
        self.path = path
        self.f = open(path, "rb")
        head = self.f.read(6)
        if head[:4] != MAGIC:
            raise ZarError("Ez nem ZAR archívum")
        if head[4] > VERSION:
            raise ZarError(f"Újabb formátumverzió ({head[4]}), frissítsd a programot")
        self.encrypted = bool(head[5] & FLAG_ENCRYPTED)
        self.cipher = None
        if self.encrypted:
            salt = self.f.read(16)
            logn, r, p = self.f.read(3)
            check = self.f.read(16)
            if not password:
                raise WrongPassword("Az archívum jelszóval védett")
            key = _derive_key(password, salt, logn, r, p)
            if _key_check(key) != check:
                raise WrongPassword("Hibás jelszó")
            self.cipher = _Cipher(key)
        self.header_len = self.f.tell()
        self.f.seek(-FOOTER.size, os.SEEK_END)
        idx_off, magic = FOOTER.unpack(self.f.read(FOOTER.size))
        self.idx_off = idx_off
        if magic != FOOTER_MAGIC:
            raise ZarError("Az archívum csonka vagy sérült (hiányzó lábléc)")
        meta = json.loads(self._read_block_at(idx_off))
        self.blocks = meta["blocks"]
        self.entries = meta["entries"]
        self.created = meta.get("created")
        self._cache = {}

    def close(self):
        self.f.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _read_block_at(self, off):
        self.f.seek(off)
        codec, flt, params, raw, stored = BLOCK_HDR.unpack(self.f.read(BLOCK_HDR.size))
        data = self.f.read(stored)
        if len(data) != stored:
            raise ZarError("Az archívum csonka")
        if self.cipher:
            data = self.cipher.open(data, BLOCK_HDR.pack(codec, flt, params, raw, 0))
        out = C.decompress(codec, flt, data, raw, params)
        if len(out) != raw:
            raise ZarError("Sérült blokk (méreteltérés)")
        return out

    def block(self, i):
        if i not in self._cache:
            self._cache.clear()  # egyszerre csak egy blokkot tartunk memóriában
            self._cache[i] = self._read_block_at(self.blocks[i]["o"])
        return self._cache[i]

    def raw_block(self, i):
        """A blokk tárolt bájtjai (fejléccel) változatlanul - optimalizáláskor másoláshoz."""
        self.f.seek(self.blocks[i]["o"])
        hdr = self.f.read(BLOCK_HDR.size)
        return hdr + self.f.read(BLOCK_HDR.unpack(hdr)[4])

    def space(self):
        """Felülírt/törölt, de még helyet foglaló adatok."""
        live = _live_ranges(self.entries)
        dead_raw, reclaimable = 0, 0
        for i, b in enumerate(self.blocks):
            dead = b["r"] - sum(t - s for s, t in live.get(i, []))
            if dead > 0:
                dead_raw += dead
                # becslés: a blokk tömörített méretének arányos része
                reclaimable += int(b["z"] * dead / b["r"]) if b["r"] else b["z"]
        return {"dead_raw": dead_raw, "reclaimable": reclaimable}

    def read(self, entry):
        if entry["s"] == 0:
            return b""
        b = self.block(entry["b"])
        return b[entry["o"]:entry["o"] + entry["s"]]

    def stats(self):
        files = [e for e in self.entries if e["t"] == "f"]
        return {"files": len(files), "dirs": len(self.entries) - len(files),
                "unpacked": sum(e["s"] for e in files), "packed": os.path.getsize(self.path),
                "blocks": len(self.blocks), "encrypted": self.encrypted,
                "codecs": _codec_stats(self.blocks), **self.space()}

    def extract(self, dest, names=None, progress=None, cancel=None, overwrite=True):
        """names: ha megadva, csak ezek (vagy az ezekkel kezdődő mappák tartalma) bontódnak ki."""
        cancel = cancel or threading.Event()
        sel = self._select(names)
        prog = Progress(total=sum(e.get("s", 0) for e in sel), stage="Kibontás")
        # Blokk szerint rendezve, hogy minden blokkot csak egyszer kelljen kitömöríteni
        sel.sort(key=lambda e: (e.get("b", -2), e.get("o", 0)))
        dirs = []
        for e in sel:
            if cancel.is_set():
                raise Cancelled("Megszakítva")
            target = _safe_join(dest, e["p"])
            if e["t"] == "d":
                os.makedirs(target, exist_ok=True)
                dirs.append((target, e["m"]))
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if not overwrite and os.path.exists(target):
                continue
            data = self.read(e)
            if hashlib.blake2b(data, digest_size=16).hexdigest() != e["h"]:
                raise ZarError(f"Ellenőrzőösszeg-hiba: {e['p']}")
            with open(target, "wb") as f:
                f.write(data)
            os.utime(target, (e["m"], e["m"]))
            prog.done += e["s"]
            prog.detail = e["p"]
            if progress:
                progress(prog)
        for d, m in dirs:
            try:
                os.utime(d, (m, m))
            except OSError:
                pass
        return len(sel)

    def test(self, progress=None, cancel=None):
        """Minden fájl kitömörítése a memóriába és ellenőrzőösszeg-vizsgálat. -> hibás fájlok listája"""
        cancel = cancel or threading.Event()
        files = sorted([e for e in self.entries if e["t"] == "f"], key=lambda e: (e["b"], e["o"]))
        prog = Progress(total=sum(e["s"] for e in files), stage="Ellenőrzés")
        bad = []
        for e in files:
            if cancel.is_set():
                raise Cancelled("Megszakítva")
            try:
                ok = hashlib.blake2b(self.read(e), digest_size=16).hexdigest() == e["h"]
            except ZarError:
                ok = False
            if not ok:
                bad.append(e["p"])
            prog.done += e["s"]
            prog.detail = e["p"]
            if progress:
                progress(prog)
        return bad

    def _select(self, names):
        if not names:
            return list(self.entries)
        names = [n.replace("\\", "/").rstrip("/") for n in names]
        return [e for e in self.entries
                if any(e["p"] == n or e["p"].startswith(n + "/") for n in names)]


def is_encrypted(path):
    with open(path, "rb") as f:
        h = f.read(6)
    return h[:4] == MAGIC and bool(h[5] & FLAG_ENCRYPTED)
