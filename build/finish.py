"""A PyInstaller után: Windows 11 menübővítmény (DLL + csomagleíró) a dist\\Zalar mappába, majd ZIP.

A DLL neve verziószámot tartalmaz (ZalarShell-1.4.0.dll): az Intéző betöltve tarthatja a régit,
így frissítéskor az új verzió új fájlnévre kerül, és a telepítő nem akad el zárolt fájlon.
"""
import glob
import os
import shutil
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from zalar import __version__  # noqa: E402

dist = os.path.join(ROOT, "dist", "Zalar")
dll_name = f"ZalarShell-{__version__}.dll"
for old in glob.glob(os.path.join(dist, "ZalarShell*.dll")):
    os.remove(old)
shutil.copy2(os.path.join(ROOT, "shellext", "target", "release", "ZalarShell.dll"), os.path.join(dist, dll_name))

src = os.path.join(ROOT, "build", "msix")
dst = os.path.join(dist, "msix")
shutil.rmtree(dst, ignore_errors=True)
shutil.copytree(os.path.join(src, "Assets"), os.path.join(dst, "Assets"))
with open(os.path.join(src, "AppxManifest.xml"), encoding="utf-8") as f:
    manifest = f.read().replace("{VERSION}", __version__ + ".0").replace("{DLL}", dll_name)
with open(os.path.join(dst, "AppxManifest.xml"), "w", encoding="utf-8") as f:
    f.write(manifest)

# Aláírt csomag (Zalar.msix): a saját „CN=Zalar” tanúsítvánnyal; így Fejlesztői mód nélkül telepíthető,
# ha a gépen megbízható a tanúsítvány (a telepítő egy UAC-kérdéssel berakja a TrustedPeople tárba).
# A titkos kulcs a fejlesztő felhasználói tanúsítványtárában van (Cert:\CurrentUser\My), sosem kerül a csomagba.
import hashlib  # noqa: E402
import subprocess  # noqa: E402

tools = os.path.join(ROOT, "build", "tools", "sdk-x64")
cer = os.path.join(ROOT, "build", "installer", "Zalar.cer")
if os.path.exists(os.path.join(tools, "makeappx.exe")) and os.path.exists(cer):
    with open(cer, "rb") as f:
        thumb = hashlib.sha1(f.read()).hexdigest().upper()
    msix = os.path.join(dst, "Zalar.msix")
    # külön munkamappából csomagolunk, hogy egy korábbi Zalar.msix / .cer ne kerüljön bele
    layout = os.path.join(ROOT, "build", "_work", "msix_layout")
    shutil.rmtree(layout, ignore_errors=True)
    shutil.copytree(os.path.join(dst, "Assets"), os.path.join(layout, "Assets"))
    shutil.copy2(os.path.join(dst, "AppxManifest.xml"), layout)
    subprocess.run([os.path.join(tools, "makeappx.exe"), "pack", "/d", layout, "/p", msix, "/nv", "/o"],
                   check=True, stdout=subprocess.DEVNULL)
    subprocess.run([os.path.join(tools, "signtool.exe"), "sign", "/fd", "SHA256", "/sha1", thumb, "/s", "My", msix],
                   check=True, stdout=subprocess.DEVNULL)
    shutil.copy2(cer, os.path.join(dst, "Zalar.cer"))
    with open(os.path.join(ROOT, "build", "_work", "cert_thumb.txt"), "w") as f:
        f.write(thumb)
    print(f"Aláírt csomag: {msix} (tanúsítvány: {thumb})")
else:
    print("Figyelem: aláíró eszközök vagy tanúsítvány nélkül csak Fejlesztői módban regisztrálható csomag készül")

zip_base = os.path.join(ROOT, "dist", f"Zalar-{__version__}-win64")
shutil.make_archive(zip_base, "zip", os.path.join(ROOT, "dist"), "Zalar")
print(f"Kész: {dist}  +  {zip_base}.zip")
