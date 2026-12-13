"""Tömörítő motorok és szűrők. Minden blokkra több jelöltet próbálunk, a legkisebb nyer."""
import lzma
import zlib

import brotli
import pyppmd
import zstandard

# Kodek azonosítók (a fájlformátumban tárolódnak, NE változtasd meg őket)
STORE = 0
LZMA2 = 1
PPMD8 = 2
ZSTD = 3
BROTLI = 4

# Szűrők (LZMA2 előtt alkalmazva)
F_NONE = 0
F_X86 = 1      # x86/x64 futtatható kód (BCJ)
F_DELTA2 = 2   # 16 bites hang/kép adat
F_DELTA4 = 3   # 32 bites (RGBA, sztereó 16 bit)
F_ARM64 = 4

CODEC_NAMES = {STORE: "Tárolás", LZMA2: "LZMA2", PPMD8: "PPMd", ZSTD: "Zstd", BROTLI: "Brotli"}
FILTER_NAMES = {F_NONE: "", F_X86: "+x86", F_DELTA2: "+delta2", F_DELTA4: "+delta4", F_ARM64: "+arm64"}

PPMD_ORDER = 32
MB = 1 << 20


def _ppmd_mem(size):
    # Nagyobb modellmemória = jobb tömörítés, de a kibontáshoz is ennyi kell
    return max(16 * MB, min(1024 * MB, size * 4))


def _lzma_dict(size):
    d = 1 * MB
    while d < size and d < 1536 * MB:
        d <<= 1
    return d


def _lzma_filters(flt, size, lc=3, lp=0, pb=2):
    main = {"id": lzma.FILTER_LZMA2, "preset": 9 | lzma.PRESET_EXTREME,
            "dict_size": _lzma_dict(size), "lc": lc, "lp": lp, "pb": pb,
            "nice_len": 273, "mf": lzma.MF_BT4, "depth": 0}
    pre = {
        F_X86: [{"id": lzma.FILTER_X86}],
        F_ARM64: [{"id": getattr(lzma, "FILTER_ARM64", lzma.FILTER_ARMTHUMB)}],
        F_DELTA2: [{"id": lzma.FILTER_DELTA, "dist": 2}],
        F_DELTA4: [{"id": lzma.FILTER_DELTA, "dist": 4}],
    }.get(flt, [])
    return pre + [main]


# Az LZMA2 paramétereit (lc/lp/pb) is a fejlécben tároljuk, mert a raw formátum nem tartalmazza
def compress(codec, flt, data, params=0):
    if codec == STORE:
        return data
    if codec == LZMA2:
        lc, lp, pb = params & 0xF, (params >> 4) & 0xF, (params >> 8) & 0xF
        return lzma.compress(data, format=lzma.FORMAT_RAW, filters=_lzma_filters(flt, len(data), lc, lp, pb))
    if codec == PPMD8:
        enc = pyppmd.Ppmd8Encoder(PPMD_ORDER, _ppmd_mem(len(data)), pyppmd.PPMD8_RESTORE_METHOD_RESTART)
        return enc.encode(data) + enc.flush(endmark=False)
    if codec == ZSTD:
        p = zstandard.ZstdCompressionParameters.from_level(22, source_size=len(data), enable_ldm=True,
                                                           window_log=min(31, max(10, len(data).bit_length())))
        return zstandard.ZstdCompressor(compression_params=p).compress(data)
    if codec == BROTLI:
        return brotli.compress(data, quality=11, lgwin=24)
    raise ValueError(f"Ismeretlen kodek: {codec}")


def decompress(codec, flt, data, raw_size, params=0):
    if codec == STORE:
        return data
    if codec == LZMA2:
        lc, lp, pb = params & 0xF, (params >> 4) & 0xF, (params >> 8) & 0xF
        return lzma.decompress(data, format=lzma.FORMAT_RAW, filters=_lzma_filters(flt, raw_size, lc, lp, pb))
    if codec == PPMD8:
        dec = pyppmd.Ppmd8Decoder(PPMD_ORDER, _ppmd_mem(raw_size), pyppmd.PPMD8_RESTORE_METHOD_RESTART)
        out = bytearray(dec.decode(data, raw_size))
        while len(out) < raw_size:
            chunk = dec.decode(b"", raw_size - len(out))
            if not chunk:
                break
            out += chunk
        return bytes(out)
    if codec == ZSTD:
        return zstandard.ZstdDecompressor(max_window_size=1 << 31).decompress(data, max_output_size=raw_size)
    if codec == BROTLI:
        return brotli.decompress(data)
    raise ValueError(f"Ismeretlen kodek: {codec}")


def lzma_params(lc=3, lp=0, pb=2):
    return lc | (lp << 4) | (pb << 8)


def is_incompressible(data):
    """Gyors próba: ha a minták zlib-bel sem csökkennek, felesleges keményen próbálkozni."""
    if len(data) < 4096:
        return False
    step = max(1, len(data) // 8)
    sample = b"".join(data[i:i + 32768] for i in range(0, len(data), step))[:262144]
    return len(zlib.compress(sample, 6)) > len(sample) * 0.98


def candidates(group, size, level):
    """Mely (kodek, szűrő, paraméter) kombinációkat próbáljuk az adott fájlcsoportra."""
    if group == "stored":
        return [(STORE, F_NONE, 0)]
    if level == 1:
        return [(ZSTD, F_NONE, 0)]
    lz = lambda f, *p: (LZMA2, f, lzma_params(*p))
    if group == "text":
        c = [(PPMD8, F_NONE, 0), lz(F_NONE, 4, 0, 0)]
        if level >= 3:
            c += [lz(F_NONE), (BROTLI, F_NONE, 0)]
    elif group == "exe":
        c = [lz(F_X86)]
        if level >= 3:
            c += [lz(F_NONE), lz(F_X86, 0, 2, 2), (ZSTD, F_NONE, 0)]
    elif group == "pcm":
        c = [lz(F_DELTA2, 0, 1, 1), lz(F_DELTA4, 0, 2, 2)]
        if level >= 3:
            c += [lz(F_NONE), (PPMD8, F_NONE, 0)]
    else:  # általános bináris
        c = [lz(F_NONE)]
        if level >= 3:
            c += [(PPMD8, F_NONE, 0), lz(F_NONE, 0, 2, 2), (ZSTD, F_NONE, 0)]
    # A PPMd memóriaigénye nagy fájloknál túl sok lenne
    if size > 256 * MB:
        c = [x for x in c if x[0] != PPMD8] or [lz(F_NONE)]
    return c
