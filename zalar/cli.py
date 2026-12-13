"""Parancssoros felület.

  zalar a archivum.zar fajl1 mappa2 ...   [-l 1|2|3] [-p JELSZÓ]
      Ha az archívum már létezik, a fájlok HOZZÁADÓDNAK (újratömörítés nélkül):
      [-d CÉLMAPPA] [-u replace|skip|newer]   (-n: inkább új archívum, felülírással)
  zalar a archivum.zip fajl1 mappa2 ...   [-l 1|2|3] [-p JELSZÓ] [--compat]
      ZIP: fájlonként a legjobb LZMA/PPMd/Deflate (7-Zip/WinRAR bontja ki); --compat: csak Deflate, ezt a
      Windows is kibontja. Jelszó: AES-256. A többi parancs (x, l, t, d, hozzáadás) ZIP-re is működik.
  zalar x archivum.zar [-o CÉL] [fájlok...]
  zalar l archivum.zar
  zalar t archivum.zar
  zalar d archivum.zar fájl/mappa ...  [-o]   törlés (-o: utána hely visszanyerése)
  zalar o archivum.zar [-l 1|2|3]            optimalizálás (törölt/felülírt adatok helye)
"""
import argparse
import getpass
import sys
import time

import os

from . import (Cancelled, ZarError, WrongPassword, append, create, create_zip, delete, optimize, is_encrypted,
               is_zip, open_any, LEVELS, CONFLICT_MODES)


def human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024


def _bar():
    last = [0.0]

    def cb(p):
        now = time.time()
        if now - last[0] < 0.2 and p.done < p.total:
            return
        last[0] = now
        pct = 100 * p.done / p.total if p.total else 100
        name = (p.detail or "")[-50:]
        sys.stderr.write(f"\r{p.stage:<11} {pct:5.1f}%  {name:<50}")
        sys.stderr.flush()
    return cb


def _password(args, path=None, confirm=False):
    if args.password:
        return args.password
    if path and not is_encrypted(path):
        return None
    if path or confirm:
        pw = getpass.getpass("Jelszó: ")
        if confirm and getpass.getpass("Jelszó újra: ") != pw:
            sys.exit("A két jelszó nem egyezik")
        return pw
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="zalar", description="Zalar archiváló")
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("a", help="archívum létrehozása / fájlok hozzáadása meglévőhöz")
    a.add_argument("archive", help="a .zip végű név ZIP-et készít, minden más .zar-t")
    a.add_argument("inputs", nargs="+")
    a.add_argument("-l", "--level", type=int, choices=[1, 2, 3], default=3,
                   help="1=gyors, 2=normál, 3=maximum (alapértelmezett)")
    a.add_argument("-p", "--password")
    a.add_argument("-e", "--encrypt", action="store_true", help="jelszó bekérése")
    a.add_argument("-j", "--threads", type=int)
    a.add_argument("-d", "--dest", default="", help="célmappa az archívumon belül (hozzáadásnál)")
    a.add_argument("-u", "--update", choices=CONFLICT_MODES, default="replace",
                   help="azonos nevű elemnél: replace=felülír, skip=kihagy, newer=csak ha frissebb")
    a.add_argument("-n", "--new", action="store_true", help="meglévő archívum felülírása új archívummal")
    a.add_argument("--compat", action="store_true",
                   help="ZIP-nél csak Deflate: nagyobb, de a Windows saját kicsomagolója is megnyitja")

    x = sub.add_parser("x", help="kibontás")
    x.add_argument("archive")
    x.add_argument("names", nargs="*")
    x.add_argument("-o", "--output", default=".")
    x.add_argument("-p", "--password")

    for c, h in (("l", "tartalom listázása"), ("t", "integritás ellenőrzése")):
        s = sub.add_parser(c, help=h)
        s.add_argument("archive")
        s.add_argument("-p", "--password")

    d = sub.add_parser("d", help="fájlok/mappák törlése az archívumból")
    d.add_argument("archive")
    d.add_argument("names", nargs="+")
    d.add_argument("-p", "--password")
    d.add_argument("-o", "--optimize", action="store_true", help="utána a hely visszanyerése is")
    d.add_argument("-l", "--level", type=int, choices=[1, 2, 3], default=3)

    o = sub.add_parser("o", help="optimalizálás: törölt/felülírt adatok helyének visszanyerése")
    o.add_argument("archive")
    o.add_argument("-p", "--password")
    o.add_argument("-l", "--level", type=int, choices=[1, 2, 3], default=3,
                   help="az újratömörítendő részek szintje")

    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except AttributeError:
            pass
    try:
        if args.cmd == "a":
            zip_ = args.archive.lower().endswith(".zip")
            if not zip_ and not args.archive.lower().endswith(".zar"):
                args.archive += ".zar"
            zmode = "compat" if args.compat else "strong"
            if os.path.exists(args.archive) and not args.new:
                before = os.path.getsize(args.archive)
                r = append(args.archive, args.inputs, password=_password(args, args.archive), level=args.level,
                           dest=args.dest, on_conflict=args.update, workers=args.threads, progress=_bar(),
                           **({"zip_mode": zmode} if zip_ else {}))
                print(f"\n{r['files']} fájl hozzáadva ({human(r['input'])}), az archívum "
                      f"{human(before)} -> {human(r['output'])}, {r['seconds']:.1f} mp")
                if r["replaced"]:
                    print(f"Felülírva: {len(r['replaced'])} elem")
                if r["skipped"]:
                    print(f"Kihagyva (már szerepel): {len(r['skipped'])} elem")
            else:
                pw = args.password or (_password(args, confirm=True) if args.encrypt else None)
                if zip_:
                    r = create_zip(args.archive, args.inputs, level=args.level, password=pw, mode=zmode,
                                   workers=args.threads, progress=_bar())
                else:
                    r = create(args.archive, args.inputs, level=args.level, password=pw,
                               workers=args.threads, progress=_bar())
                ratio = 100 * r["output"] / r["input"] if r["input"] else 0
                print(f"\n{r['files']} fájl: {human(r['input'])} -> {human(r['output'])} "
                      f"({ratio:.2f}%), {r['seconds']:.1f} mp")
            if r["dup_saved"]:
                print(f"Duplikált tartalom kiszűrve: {human(r['dup_saved'])}")
            if r["codecs"]:
                print(("Tömörítés: " if zip_ else "Új blokkok: ") + ", ".join(f"{k} x{v}" for k, v in r["codecs"].items()))

        elif args.cmd == "x":
            with open_any(args.archive, _password(args, args.archive)) as ar:
                n = ar.extract(args.output, args.names or None, progress=_bar())
            print(f"\n{n} elem kibontva ide: {args.output}")

        elif args.cmd == "l":
            with open_any(args.archive, _password(args, args.archive)) as ar:
                for e in ar.entries:
                    t = time.strftime("%Y-%m-%d %H:%M", time.localtime(e["m"]))
                    size = human(e["s"]) if e["t"] == "f" else "<MAPPA>"
                    print(f"{t}  {size:>10}  {e['p']}")
                s = ar.stats()
                print(f"\n{s['files']} fájl, {s['dirs']} mappa, {human(s['unpacked'])} -> {human(s['packed'])}"
                      f"{'  [titkosított]' if s['encrypted'] else ''}")
                if s["reclaimable"]:
                    print(f"Felszabadítható (törölt/felülírt adat): kb. {human(s['reclaimable'])}"
                          f"  ->  zalar o {args.archive}")

        elif args.cmd in ("d", "o"):
            if args.cmd == "o" and is_zip(args.archive):
                print("ZIP-nél nincs mit optimalizálni: a törlés azonnal felszabadítja a helyet.")
                return 0
            pw = _password(args, args.archive)
            if args.cmd == "d":
                r = delete(args.archive, args.names, password=pw)
                print(f"Törölve: {r['files']} fájl, {r['dirs']} mappa.")
            if (args.cmd == "o" or args.optimize) and not is_zip(args.archive):
                r = optimize(args.archive, password=pw, level=args.level, progress=_bar())
                if r["before"] == r["after"] and not r["dropped"] and not r["rebuilt"]:
                    print("Nincs felszabadítható hely, az archívum már optimális.")
                else:
                    print(f"\nOptimalizálva: {human(r['before'])} -> {human(r['after'])} "
                          f"(-{human(r['before'] - r['after'])}), {r['seconds']:.1f} mp")
                    print(f"Blokkok: {r['copied']} változatlanul átmásolva, {r['rebuilt']} újratömörítve, "
                          f"{r['dropped']} elhagyva")
            elif r["reclaimable"]:
                print(f"A hely (kb. {human(r['reclaimable'])}) optimalizálással szabadítható fel: zalar o {args.archive}")

        elif args.cmd == "t":
            with open_any(args.archive, _password(args, args.archive)) as ar:
                bad = ar.test(progress=_bar())
            if bad:
                print(f"\n{len(bad)} HIBÁS fájl:")
                for b in bad:
                    print("  " + b)
                return 2
            print("\nMinden fájl rendben.")
    except WrongPassword as e:
        sys.exit(f"Hiba: {e}")
    except Cancelled:
        sys.exit("\nMegszakítva")
    except (ZarError, OSError) as e:
        sys.exit(f"\nHiba: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
