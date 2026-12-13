"""Windows Intéző integráció (csak HKCU, nem kell rendszergazda).

WinRAR-szerű „Zalar ▸” almenü a jobb klikkes menüben:
  fájlokon/mappákon:  Hozzáadás az archívumhoz... | Gyors tömörítés (azonos néven .zar / .zip)
  .zar/.zip fájlokon: Megnyitás | Kibontás ide | Kibontás mappába | Kibontás... | Ellenőrzés
                      (a .zip alapértelmezett megnyitója nem változik, csak a Zalar almenü kerül rá)
Windows 11-en a klasszikus menüben jelenik meg („További lehetőségek megjelenítése” / Shift + jobb klikk).
"""
import os
import sys
import winreg

PROGID = "Zalar.Archive"
CLASSES = r"Software\Classes"

ADD_ITEMS = [
    ("01add", "Hozzáadás az archívumhoz...", "--add"),
    ("02quick", "Gyors tömörítés: azonos nevű .zar", "--add-quick"),
    ("03quickzip", "Gyors tömörítés: azonos nevű .zip", "--add-quick-zip"),
]
ZAR_ITEMS = [
    ("01open", "Megnyitás a Zalarral", ""),
    ("02here", "Kibontás ide", "--extract-here"),
    ("03to", "Kibontás azonos nevű mappába", "--extract-to"),
    ("04ask", "Kibontás...", "--extract"),
    ("05test", "Archívum ellenőrzése", "--test"),
]
# Ide kerül a menü (és innen is töröljük eltávolításkor)
ADD_TARGETS = ["*", "Directory"]
ZAR_TARGET = r"SystemFileAssociations\.zar"
ZIP_TARGET = r"SystemFileAssociations\.zip"
ARCHIVE_TARGETS = [ZAR_TARGET, ZIP_TARGET]


def _launcher():
    if getattr(sys, "frozen", False):  # PyInstaller exe
        return f'"{sys.executable}"', sys.executable
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Zalar.pyw")
    icon = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "zalar.ico")
    return f'"{pyw}" "{script}"', icon


# A Microsoft Store-ból telepített Python csomagolt alkalmazásként fut: a registry-írásai (és az általa
# indított folyamatoké, pl. reg.exe) egy privát, virtualizált nézetbe kerülnek, amit az Intéző NEM lát.
# Ilyenkor nem teszünk úgy, mintha sikerült volna: érthető hibát adunk. (Az exe-t ez nem érinti.)
_VIRTUALIZED = not getattr(sys, "frozen", False) and "WindowsApps" in sys.executable
_VIRTUALIZED_MSG = ("A Microsoft Store-ból telepített Python virtualizálja a registryt, így innen az Intéző menü "
                    "nem állítható be (az Intéző nem látná). Használd a Zalar.exe-t (telepítő vagy dist\\Zalar), "
                    "vagy a python.org-ról telepített Pythont.")


def _set(path, value, name=""):
    if _VIRTUALIZED:
        raise OSError(_VIRTUALIZED_MSG)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, CLASSES + "\\" + path) as k:
        winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)


def _delete_tree(path):
    full = CLASSES + "\\" + path
    if _VIRTUALIZED:
        raise OSError(_VIRTUALIZED_MSG)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, full, 0, winreg.KEY_ALL_ACCESS) as k:
            while True:
                try:
                    sub = winreg.EnumKey(k, 0)
                except OSError:
                    break
                _delete_tree(path + "\\" + sub)
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, full)
    except FileNotFoundError:
        pass


def _menu(base, items, run, icon, applies_to=None):
    _set(base, "Zalar", "MUIVerb")
    _set(base, "", "SubCommands")  # üres érték = a lenti shell\ kulcsok almenüt alkotnak
    _set(base, icon, "Icon")
    if applies_to:
        _set(base, applies_to, "AppliesTo")
    for key, text, flag in items:
        _set(rf"{base}\shell\{key}", text, "MUIVerb")
        _set(rf"{base}\shell\{key}\command", f'{run} {flag} "%1"'.replace("  ", " "))


def install_assoc():
    """Csak a .zar társítás (dupla klikk = megnyitás a Zalarral, ikon), menü nélkül."""
    run, icon = _launcher()
    uninstall(notify=False)  # régi bejegyzések törlése
    _set(".zar", PROGID)
    _set(PROGID, "Zalar archívum")
    _set(PROGID + r"\DefaultIcon", f"{icon},0" if icon.endswith(".exe") else icon)
    _set(PROGID + r"\shell\open\command", f'{run} "%1"')
    _notify()


def install():
    run, icon = _launcher()
    install_assoc()
    for target in ADD_TARGETS:
        # .zar fájlokon a kibontó menü jelenik meg helyette
        _menu(rf"{target}\shell\Zalar", ADD_ITEMS, run, icon,
              applies_to='NOT System.FileExtension:=".zar" AND NOT System.FileExtension:=".zip"'
              if target == "*" else None)
    for target in ARCHIVE_TARGETS:
        _menu(rf"{target}\shell\Zalar", ZAR_ITEMS, run, icon)
    _notify()


def uninstall(notify=True):
    for target in ADD_TARGETS:
        _delete_tree(rf"{target}\shell\Zalar")
    for target in ARCHIVE_TARGETS:
        _delete_tree(rf"{target}\shell\Zalar")
    _delete_tree(PROGID)
    _delete_tree(".zar")
    if notify:
        _notify()


def is_installed():
    try:
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, CLASSES + r"\*\shell\Zalar\shell").Close()
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- Windows 11 felső szintű menü

PKG_NAME = "Zalar.Archiver"


def _app_dir():
    return os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else None


def modern_available():
    """Windows 11 + a kész (exe) csomag mellett ott a ZalarShell.dll és a csomagleíró."""
    import glob
    d = _app_dir()
    return bool(d and sys.getwindowsversion().build >= 22000
                and glob.glob(os.path.join(d, "ZalarShell*.dll"))
                and os.path.exists(os.path.join(d, "msix", "AppxManifest.xml")))


def developer_mode():
    """Csak olvassuk: be van-e kapcsolva a Fejlesztői mód (aláíratlan csomag regisztrálásához kell)."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock") as k:
            return winreg.QueryValueEx(k, "AllowDevelopmentWithoutDevLicense")[0] == 1
    except OSError:
        return False


def _powershell(script):
    import subprocess
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=0x08000000)  # CREATE_NO_WINDOW
    return r.returncode, (r.stdout + r.stderr).strip()


def modern_installed():
    code, out = _powershell(f"(Get-AppxPackage -Name {PKG_NAME}).InstallLocation")
    return code == 0 and bool(out)


# --- aláírt csomag: saját „CN=Zalar” tanúsítvány, amit a gépen megbízhatóvá kell tenni (TrustedPeople)

def _msix_file(name):
    d = _app_dir()
    p = d and os.path.join(d, "msix", name)
    return p if p and os.path.exists(p) else None


def signed_package():
    return _msix_file("Zalar.msix") if _msix_file("Zalar.cer") else None


def cert_thumbprint():
    import hashlib
    cer = _msix_file("Zalar.cer")
    if not cer:
        return None
    with open(cer, "rb") as f:
        return hashlib.sha1(f.read()).hexdigest().upper()


def cert_trusted():
    """Benne van-e a tanúsítvány a gép TrustedPeople tárában (csak olvasás)."""
    thumb = cert_thumbprint()
    if not thumb:
        return False
    try:
        winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                       rf"SOFTWARE\Microsoft\SystemCertificates\TrustedPeople\Certificates\{thumb}").Close()
        return True
    except OSError:
        return False


def trust_cert():
    """A tanúsítvány megbízhatóvá tétele: rendszergazdai jóváhagyást (UAC) kér."""
    cer = _msix_file("Zalar.cer")
    code, out = _powershell(
        "try { $p = Start-Process certutil.exe -ArgumentList '-addstore','TrustedPeople',"
        f"'\"{cer}\"' -Verb RunAs -Wait -PassThru -WindowStyle Hidden; exit $p.ExitCode }} catch {{ exit 1223 }}")
    if code == 1223:
        raise OSError("A rendszergazdai jóváhagyás elmaradt, a tanúsítvány nem lett megbízható.")
    if code != 0 or not cert_trusted():
        raise OSError(out or f"A tanúsítvány importálása nem sikerült ({code})")


def modern_ready():
    """Telepíthető-e most a Windows 11 menü további kérdés nélkül."""
    return (bool(signed_package()) and cert_trusted()) or developer_mode()


def install_modern(allow_elevation=True):
    d = _app_dir()
    msix = signed_package()
    if msix and not cert_trusted() and not developer_mode():
        if not allow_elevation:
            raise OSError("A Zalar tanúsítványa nem megbízható ezen a gépen")
        trust_cert()
    if modern_installed():
        uninstall_modern()  # régi verzió / másik mappa / fejlesztői regisztráció
    if msix and cert_trusted():
        code, out = _powershell(f"Add-AppxPackage -Path '{msix}' -ExternalLocation '{d}'")
    else:  # aláíratlan: csak Fejlesztői módban
        manifest = os.path.join(d, "msix", "AppxManifest.xml")
        code, out = _powershell(f"Add-AppxPackage -Register '{manifest}' -ExternalLocation '{d}'")
    if code != 0:
        raise OSError(out or f"Add-AppxPackage hiba ({code})")


def uninstall_modern():
    code, out = _powershell(f"Get-AppxPackage -Name {PKG_NAME} | Remove-AppxPackage")
    if code != 0:
        raise OSError(out or f"Remove-AppxPackage hiba ({code})")


def cli(args):
    """A telepítő hívja, ablak nélkül:
         --register-shell [assoc] [classic] [modern]   a kért állapot beállítása (ami nincs felsorolva, kikapcsol)
         --unregister-shell                            minden Intéző-bejegyzés és a Windows 11 csomag eltávolítása
    Kilépési kód: 0 = rendben, 1 = hiba, 3 = a Windows 11 menü kimaradt (a tanúsítvány nem megbízható és nincs
    Fejlesztői mód, vagy nem Windows 11). A tanúsítványt a telepítő teszi megbízhatóvá, itt nem kérünk UAC-t."""
    try:
        if args[0] == "--unregister-shell":
            uninstall(notify=False)
            if modern_installed():
                uninstall_modern()
            _notify()
            return 0
        what = set(args[1:]) or {"classic"}
        if "classic" in what:
            install()
        elif "assoc" in what:
            install_assoc()
        else:
            uninstall()
        if "modern" in what:
            if not (modern_available() and modern_ready()):
                return 3
            install_modern(allow_elevation=False)
        elif modern_installed():
            uninstall_modern()
        return 0
    except OSError:
        return 1


def _notify():
    import ctypes
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED
