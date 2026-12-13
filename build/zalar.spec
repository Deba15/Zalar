# PyInstaller build: dist\Zalar\Zalar.exe (felület) + zalar-cli.exe (parancssor), közös könyvtárakkal.
# Futtatás a projekt gyökeréből:  python -m PyInstaller build\zalar.spec --workpath build\_work --distpath dist -y
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
ICON = os.path.join(ROOT, "zalar", "assets", "zalar.ico")
VERSION = os.path.join(SPECPATH, "version_info.txt")
EXCLUDES = ["tkinter", "unittest", "pydoc", "doctest", "test", "pip", "setuptools"]

gui_a = Analysis(
    [os.path.join(ROOT, "Zalar.pyw")],
    pathex=[ROOT],
    datas=[(os.path.join(ROOT, "zalar", "assets"), os.path.join("zalar", "assets"))],
    hiddenimports=["zalar.shell", "zalar.ipc"],
    excludes=EXCLUDES,
)

# A Zalar csak QtCore/QtGui/QtWidgets-et használ: a többi Qt-modul, a szoftveres OpenGL
# és a nem magyar fordítások kb. 50 MB-tal növelnék a csomagot.
DROP = ("opengl32sw", "qt6quick", "qt6qml", "qt6pdf", "qt6opengl", "qt6network", "qt6svg", "qt6virtualkeyboard",
        "qdirect2d", "qminimal", "qoffscreen", "qpdf", "qsvg", "qmltooling", "/tls/", "\\tls\\",
        "networkinformation", "platforminputcontexts")


def keep(entry):
    name = entry[0].replace("/", "\\").lower()
    if any(d.replace("/", "\\") in name for d in DROP):
        return False
    if "\\translations\\" in name:
        return "_hu" in name
    return True


gui_a.binaries = [b for b in gui_a.binaries if keep(b)]
gui_a.datas = [d for d in gui_a.datas if keep(d)]

cli_a = Analysis(
    [os.path.join(ROOT, "zalar_cli.py")],
    pathex=[ROOT],
    excludes=EXCLUDES + ["PySide6", "shiboken6"],
)

gui_exe = EXE(
    PYZ(gui_a.pure), gui_a.scripts, [],
    exclude_binaries=True, name="Zalar", icon=ICON, version=VERSION,
    console=False, upx=False,
)
cli_exe = EXE(
    PYZ(cli_a.pure), cli_a.scripts, [],
    exclude_binaries=True, name="zalar-cli", icon=ICON, version=VERSION,
    console=True, upx=False,
)

COLLECT(
    gui_exe, gui_a.binaries, gui_a.datas,
    cli_exe, cli_a.binaries, cli_a.datas,
    name="Zalar", upx=False,
)
