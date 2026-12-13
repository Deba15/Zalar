"""Zalar grafikus felület (PySide6)."""
import os
import sys
import tempfile
import threading
import time

from PySide6.QtCore import Qt, QObject, QSettings, QThread, Signal, Slot
from PySide6.QtGui import QAction, QColor, QIcon, QPalette, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QProgressBar, QPushButton, QStyle, QToolBar, QTreeView, QVBoxLayout, QWidget, QAbstractItemView,
)

from . import (Cancelled, ZarError, WrongPassword, append, create, create_zip, delete, optimize, is_encrypted,
               is_zip, open_any, LEVELS, __version__)
from .cli import human


# ---------------------------------------------------------------- háttérfeladat

class _Relay(QObject):
    """A fő szálban élő objektum: a háttérszál jelei rajta keresztül a fő szálon futnak le.
    (Sima Python függvényre kötve a Qt a kibocsátó szálon hívná meg, ami holtpontot okoz.)"""

    def __init__(self, parent, fn):
        super().__init__(parent)
        self.fn = fn

    @Slot(object)
    def call(self, value):
        self.fn(value)


class Worker(QObject):
    progress = Signal(object)
    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.cancel = threading.Event()

    def run(self):
        try:
            self.finished.emit(self.fn(self))
        except Cancelled:
            self.failed.emit("Megszakítva.")
        except (ZarError, OSError) as e:
            self.failed.emit(str(e))
        except Exception as e:  # váratlan hiba se fagyassza le a felületet
            self.failed.emit(f"{type(e).__name__}: {e}")


class ProgressDialog(QDialog):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(520)
        self.setModal(True)
        lay = QVBoxLayout(self)
        self.stage = QLabel("Indítás...")
        self.stage.setStyleSheet("font-weight:600; font-size:14px")
        self.detail = QLabel("")
        self.detail.setStyleSheet("color:#9aa")
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.eta = QLabel("")
        self.btn = QPushButton("Mégse")
        lay.addWidget(self.stage)
        lay.addWidget(self.bar)
        lay.addWidget(self.detail)
        lay.addWidget(self.eta)
        lay.addWidget(self.btn, alignment=Qt.AlignRight)

    def update_progress(self, p):
        frac = p.done / p.total if p.total else 1
        self.stage.setText(p.stage)
        self.bar.setValue(int(frac * 1000))
        d = p.detail or ""
        self.detail.setText(d if len(d) < 80 else "…" + d[-79:])
        el = time.time() - p.started
        if 0.02 < frac < 1 and el > 2:
            self.eta.setText(f"Eltelt: {el:.0f} mp   Hátralévő (becslés): {el / frac - el:.0f} mp")


def run_task(parent, title, fn, on_done, on_fail=None):
    # Rejtett szülőnél (Intéző menüből) önálló ablak legyen, hogy a tálcán is látszódjon
    dlg = ProgressDialog(parent if parent.isVisible() else None, title)
    th = QThread(parent)
    w = Worker(fn)
    w.moveToThread(th)
    th.started.connect(w.run)
    relays = [_Relay(dlg, fn) for fn in (dlg.update_progress, None, None)]
    w.progress.connect(relays[0].call)

    def done(res):
        dlg.accept()
        on_done(res)

    def fail(msg):
        dlg.reject()
        QMessageBox.warning(parent, title, msg)
        if on_fail:
            on_fail(msg)

    relays[1].fn, relays[2].fn = done, fail
    w.finished.connect(relays[1].call)
    w.failed.connect(relays[2].call)
    for s in (w.finished, w.failed):
        s.connect(th.quit)
    th.finished.connect(w.deleteLater)
    dlg.btn.clicked.connect(lambda: (w.cancel.set(), dlg.stage.setText("Megszakítás...")))
    dlg.rejected.connect(w.cancel.set)
    parent._task = (th, w)  # referencia megtartása
    th.start()
    dlg.exec()


# ---------------------------------------------------------------- létrehozás párbeszéd

FORMATS = {
    "zar": dict(ext=".zar", label="Zalar (.zar) – legkisebb méret, titkosítható", filter="Zalar (*.zar)",
                levels={3: "Maximum – legkisebb méret, több algoritmust próbál (lassú)",
                        2: "Normál – nagyon jó arány, gyorsabb", 1: "Gyors – Zstandard"}),
    "zip": dict(ext=".zip", label="ZIP (.zip) – Zalar nélkül is kibontható", filter="ZIP (*.zip)",
                levels={3: "Maximum – fájlonként a legjobb: LZMA, PPMd vagy Deflate (lassú)",
                        2: "Normál – PPMd a szövegekre, LZMA a többire", 1: "Gyors – Deflate"}),
}
ZIP_COMPAT_LEVELS = {3: "Maximum – Zopfli Deflate, a legkisebb ilyen ZIP (lassú)",
                     2: "Normál – Deflate, legerősebb beállítás", 1: "Gyors – Deflate"}
OPEN_FILTER = "Archívumok (*.zar *.zip);;Zalar (*.zar);;ZIP (*.zip)"


def zip_mode():
    return "compat" if _settings().value("zip_compat", False, type=bool) else "strong"


def _settings():
    return QSettings("Zalar", "Zalar")


class CreateDialog(QDialog):
    def __init__(self, parent, inputs):
        super().__init__(parent)
        self.setWindowTitle("Új archívum")
        self.setMinimumWidth(560)
        self.inputs = list(inputs)
        lay = QVBoxLayout(self)
        form = QFormLayout()

        n_files = len(self.inputs)
        names = ", ".join(os.path.basename(p.rstrip("\\/")) for p in self.inputs[:3])
        if n_files > 3:
            names += f" és még {n_files - 3}"
        form.addRow("Tartalom:", QLabel(names))

        self.fmt = QComboBox()
        for key, f in FORMATS.items():
            self.fmt.addItem(f["label"], key)
        fmt = _settings().value("format", "zar")
        self.fmt.setCurrentIndex(max(0, self.fmt.findData(fmt)))
        form.addRow("Formátum:", self.fmt)

        base = self.inputs[0].rstrip("\\/")
        default = (os.path.splitext(base)[0] if n_files == 1 else os.path.join(os.path.dirname(base), "archivum")) \
            + FORMATS[self.format]["ext"]
        row = QHBoxLayout()
        self.path = QLineEdit(default)
        b = QPushButton("Tallózás...")
        b.clicked.connect(self._browse)
        row.addWidget(self.path)
        row.addWidget(b)
        form.addRow("Archívum:", row)

        self.level = QComboBox()
        for lv in (3, 2, 1):
            self.level.addItem("", lv)
        form.addRow("Tömörítés:", self.level)
        self.compat = QCheckBox("Windows-kompatibilis ZIP: csak Deflate (nagyobb, de a Windows is kibontja)")
        self.compat.setChecked(zip_mode() == "compat")
        form.addRow("", self.compat)

        self.pw = QLineEdit()
        self.pw.setEchoMode(QLineEdit.Password)
        self.pw.setPlaceholderText("üresen hagyva nincs titkosítás")
        self.pw2 = QLineEdit()
        self.pw2.setEchoMode(QLineEdit.Password)
        show = QCheckBox("Jelszó mutatása")
        show.toggled.connect(lambda on: [x.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password)
                                         for x in (self.pw, self.pw2)])
        form.addRow("Jelszó:", self.pw)
        form.addRow("Jelszó újra:", self.pw2)
        form.addRow("", show)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setStyleSheet("color:#9aa")
        form.addRow("", self.info)
        lay.addLayout(form)
        self.fmt.currentIndexChanged.connect(self._format_changed)
        self.compat.toggled.connect(self._format_changed)
        self.pw.textChanged.connect(self._format_changed)
        self._format_changed()

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Tömörítés")
        bb.button(QDialogButtonBox.Cancel).setText("Mégse")
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    @property
    def format(self):
        return self.fmt.currentData()

    @property
    def zip_mode(self):
        return "compat" if self.compat.isChecked() else "strong"

    def _format_changed(self):
        f = FORMATS[self.format]
        zip_ = self.format == "zip"
        levels = ZIP_COMPAT_LEVELS if zip_ and self.compat.isChecked() else f["levels"]
        for i in range(self.level.count()):
            self.level.setItemText(i, levels[self.level.itemData(i)])
        p = self.path.text().strip()
        root, ext = os.path.splitext(p)
        if ext.lower() in (".zar", ".zip") and ext.lower() != f["ext"]:
            self.path.setText(root + f["ext"])
        self.compat.setVisible(zip_)
        if not zip_:
            text = "AES-256-GCM titkosítás – a fájlnevek is rejtve maradnak."
        elif not self.compat.isChecked():
            text = ("Kibontáshoz 7-Zip, WinRAR vagy hasonló program kell (a Windows sajátja nem elég). "
                    "Jelszó: AES-256, de a ZIP-ben a fájlnevek látszanak.")
        elif self.pw.text():
            text = "Jelszóval (AES-256) a Windows saját kicsomagolója már nem nyitja meg, csak a 7-Zip, WinRAR és hasonlók."
        else:
            text = "Bármelyik kicsomagoló megnyitja, a Windows is. Jelszó: AES-256, a fájlnevek látszanak."
        self.info.setText(text)

    def _browse(self):
        f = FORMATS[self.format]
        p, _ = QFileDialog.getSaveFileName(self, "Archívum mentése", self.path.text(), f["filter"])
        if p:
            self.path.setText(p)

    def _ok(self):
        if self.pw.text() != self.pw2.text():
            QMessageBox.warning(self, "Jelszó", "A két jelszó nem egyezik.")
            return
        p = self.path.text().strip()
        ext = FORMATS[self.format]["ext"]
        if not p.lower().endswith(ext):
            self.path.setText(p + ext)
        if os.path.exists(self.path.text()) and QMessageBox.question(
                self, "Felülírás", "A fájl már létezik. Felülírod?") != QMessageBox.Yes:
            return
        self.accept()


class AddDialog(QDialog):
    """Fájlok hozzáadása a megnyitott archívumhoz."""

    def __init__(self, parent, inputs, archive_name, target):
        super().__init__(parent)
        self.setWindowTitle("Hozzáadás az archívumhoz")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        names = ", ".join(os.path.basename(p.rstrip("\\/")) for p in inputs[:3])
        if len(inputs) > 3:
            names += f" és még {len(inputs) - 3}"
        form.addRow("Tartalom:", QLabel(names))
        form.addRow("Archívum:", QLabel(archive_name))
        self.dest = QLineEdit(target)
        self.dest.setPlaceholderText("(gyökér)")
        form.addRow("Célmappa:", self.dest)
        self.level = QComboBox()
        if archive_name.lower().endswith(".zip"):
            levels = ZIP_COMPAT_LEVELS if zip_mode() == "compat" else FORMATS["zip"]["levels"]
        else:
            levels = {3: "Maximum – legkisebb méret (lassú)", 2: "Normál – gyorsabb", 1: "Gyors – Zstandard"}
        for lv in (3, 2, 1):
            self.level.addItem(levels[lv], lv)
        form.addRow("Tömörítés:", self.level)
        self.conflict = QComboBox()
        self.conflict.addItem("Felülírás", "replace")
        self.conflict.addItem("Csak ha az új fájl frissebb", "newer")
        self.conflict.addItem("Kihagyás", "skip")
        form.addRow("Azonos nevű elem:", self.conflict)
        info = QLabel("A meglévő tartalom nem tömörítődik újra, csak az új fájlok kerülnek az archívum végére.")
        info.setWordWrap(True)
        info.setStyleSheet("color:#9aa")
        form.addRow("", info)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Hozzáadás")
        bb.button(QDialogButtonBox.Cancel).setText("Mégse")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


# ---------------------------------------------------------------- főablak

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"Zalar {__version__}")
        self.resize(980, 620)
        self.setAcceptDrops(True)
        self.archive = None
        self.password = None
        self._tmpdir = tempfile.mkdtemp(prefix="zar_")

        st = self.style()
        tb = QToolBar()
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        self.addToolBar(tb)

        def act(text, icon, slot, tip):
            a = QAction(st.standardIcon(icon), text, self)
            a.setToolTip(tip)
            a.triggered.connect(slot)
            tb.addAction(a)
            return a

        self.a_add = act("Hozzáadás", QStyle.SP_FileDialogNewFolder, self.add_files, "")
        self.a_folder = act("Mappa", QStyle.SP_DirIcon, self.add_folder, "")
        act("Megnyitás", QStyle.SP_DialogOpenButton, self.open_dialog, "ZAR vagy ZIP archívum megnyitása")
        self.a_close = act("Bezárás", QStyle.SP_DialogCloseButton, self.close_archive, "Archívum bezárása")
        tb.addSeparator()
        self.a_extract = act("Kibontás", QStyle.SP_ArrowDown, self.extract, "Kijelölt vagy összes elem kibontása")
        self.a_test = act("Ellenőrzés", QStyle.SP_DialogApplyButton, self.test, "Integritás ellenőrzése")
        self.a_info = act("Infó", QStyle.SP_MessageBoxInformation, self.info, "Archívum adatai")
        self.a_delete = act("Törlés", QStyle.SP_TrashIcon, self.delete_selected,
                            "Kijelölt elemek törlése az archívumból (Delete)")
        self.a_delete.setShortcut(Qt.Key_Delete)
        self.a_optimize = act("Optimalizálás", QStyle.SP_BrowserReload, self.optimize,
                              "Törölt/felülírt adatok helyének visszanyerése")
        tb.addSeparator()
        act("Intéző menü", QStyle.SP_ComputerIcon, self.shell_integration,
            "Zalar hozzáadása a jobb klikkes menühöz és .zar társítás")

        central = QWidget()
        v = QVBoxLayout(central)
        v.setContentsMargins(8, 8, 8, 8)
        self.drop_hint = QLabel("Húzz ide fájlokat vagy mappákat a tömörítéshez,\nvagy egy .zar / .zip fájlt a megnyitáshoz.\n\n"
                                "Megnyitott archívumra húzva a fájlok hozzáadódnak.")
        self.drop_hint.setAlignment(Qt.AlignCenter)
        self.drop_hint.setStyleSheet("font-size:18px; color:#8a9; border:2px dashed #456; border-radius:12px; padding:60px")
        self.tree = QTreeView()
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setSortingEnabled(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.doubleClicked.connect(self.open_item)
        self.tree.hide()
        self.model = QStandardItemModel()
        self.tree.setModel(self.model)
        v.addWidget(self.drop_hint)
        v.addWidget(self.tree)
        self.setCentralWidget(central)
        self.status = self.statusBar()
        self._update_actions()

    # ---- fogd és vidd
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if len(paths) == 1 and paths[0].lower().endswith((".zar", ".zip")):
            self.open_archive(paths[0])
        elif paths:
            self.add_or_compress(paths)

    # ---- létrehozás
    def add_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Tömörítendő fájlok")
        if files:
            self.add_or_compress(files)

    def add_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Tömörítendő mappa")
        if d:
            self.add_or_compress([d])

    def add_or_compress(self, paths):
        """Megnyitott archívumnál hozzáadás, egyébként új archívum."""
        if self.archive:
            self.add_to_archive(paths)
        else:
            self.compress(paths)

    def _target_folder(self):
        idx = self.tree.currentIndex()
        if not idx.isValid() or not self.tree.selectionModel().isSelected(idx):
            return ""
        it = self.model.itemFromIndex(idx.siblingAtColumn(0))
        path = it.data(Qt.UserRole)
        return path if it.data(Qt.UserRole + 1) == "d" else path.rpartition("/")[0]

    def add_to_archive(self, paths):
        path, pw = self.archive.path, self.password
        dlg = AddDialog(self, paths, os.path.basename(path), self._target_folder())
        if dlg.exec() != QDialog.Accepted:
            return
        dest, level, mode = dlg.dest.text().strip(), dlg.level.currentData(), dlg.conflict.currentData()
        before = os.path.getsize(path)
        self.archive.close()  # a háttérszál ír a fájlba
        self.archive = None

        def job(w):
            return append(path, paths, password=pw, level=level, dest=dest, on_conflict=mode, zip_mode=zip_mode(),
                          progress=w.progress.emit, cancel=w.cancel)

        def done(r):
            self.open_archive(path, pw)
            msg = (f"{r['files']} fájl hozzáadva ({human(r['input'])}).\n\n"
                   f"Archívum mérete:\t{human(before)} → {human(r['output'])}\nIdő:\t\t{r['seconds']:.1f} mp")
            if r["replaced"]:
                msg += f"\nFelülírva:\t{len(r['replaced'])} elem"
            if r["skipped"]:
                msg += f"\nKihagyva:\t{len(r['skipped'])} elem (már szerepel)"
            if r["dup_saved"]:
                msg += f"\nDuplikátumok:\t{human(r['dup_saved'])} kiszűrve"
            QMessageBox.information(self, "Kész", msg)

        run_task(self, "Hozzáadás", job, done, on_fail=lambda _: self.open_archive(path, pw))

    def close_archive(self):
        if self.archive:
            self.archive.close()
        self.archive = self.password = None
        self.model.clear()
        self.tree.hide()
        self.drop_hint.show()
        self.status.clearMessage()
        self.setWindowTitle(f"Zalar {__version__}")
        self._update_actions()

    def compress(self, paths):
        dlg = CreateDialog(self, paths)
        if dlg.exec() != QDialog.Accepted:
            return
        out, level, pw, fmt, zmode = (dlg.path.text(), dlg.level.currentData(), dlg.pw.text() or None, dlg.format,
                                      dlg.zip_mode)
        _settings().setValue("format", fmt)
        if fmt == "zip":
            _settings().setValue("zip_compat", zmode == "compat")

        def job(w):
            if fmt == "zip":
                return create_zip(out, paths, level=level, password=pw, mode=zmode, progress=w.progress.emit,
                                  cancel=w.cancel)
            return create(out, paths, level=level, password=pw, progress=w.progress.emit, cancel=w.cancel)

        def done(r):
            ratio = 100 * r["output"] / r["input"] if r["input"] else 0
            msg = (f"{r['files']} fájl tömörítve\n\n"
                   f"Eredeti méret:\t{human(r['input'])}\nArchívum:\t{human(r['output'])}  ({ratio:.2f}%)\n"
                   f"Megtakarítás:\t{human(r['input'] - r['output'])}\nIdő:\t\t{r['seconds']:.1f} mp")
            if r["dup_saved"]:
                msg += f"\nDuplikátumok:\t{human(r['dup_saved'])} kiszűrve"
            msg += "\n\nHasznált algoritmusok: " + ", ".join(f"{k} ×{v}" for k, v in r["codecs"].items())
            QMessageBox.information(self, "Kész", msg)
            self.open_archive(out, pw)

        run_task(self, "Tömörítés", job, done)

    # ---- megnyitás / böngészés
    def open_dialog(self):
        p, _ = QFileDialog.getOpenFileName(self, "Archívum megnyitása", "", OPEN_FILTER)
        if p:
            self.open_archive(p)

    def open_archive(self, path, password=None):
        try:
            if is_encrypted(path) and not password:
                password, ok = QInputDialog.getText(self, "Jelszó", f"{os.path.basename(path)} jelszava:",
                                                    QLineEdit.Password)
                if not ok:
                    return
            ar = open_any(path, password)
        except WrongPassword as e:
            QMessageBox.warning(self, "Jelszó", str(e))
            return
        except (ZarError, OSError) as e:
            QMessageBox.warning(self, "Hiba", f"Nem nyitható meg:\n{e}")
            return
        if self.archive:
            self.archive.close()
        self.archive, self.password = ar, password
        self._fill_tree()
        s = ar.stats()
        ratio = 100 * s["packed"] / s["unpacked"] if s["unpacked"] else 0
        self.setWindowTitle(f"{os.path.basename(path)} – Zalar")
        msg = f"{s['files']} fájl, {s['dirs']} mappa   •   {human(s['unpacked'])} → {human(s['packed'])} ({ratio:.1f}%)"
        if s["encrypted"]:
            msg += "   •   🔒 titkosított"
        if s["reclaimable"]:
            msg += f"   •   kb. {human(s['reclaimable'])} felszabadítható (Optimalizálás)"
        self.status.showMessage(msg)
        self._update_actions()

    def delete_selected(self):
        names = self._selected()
        if not names:
            QMessageBox.information(self, "Törlés", "Jelöld ki a törlendő fájlokat vagy mappákat.")
            return
        files = [e for e in self.archive._select(names) if e["t"] == "f"]
        listing = "\n".join(names[:12]) + (f"\n… és még {len(names) - 12}" if len(names) > 12 else "")
        if QMessageBox.question(self, "Törlés",
                f"Törlöd az archívumból ezeket ({len(files)} fájl)?\n\n{listing}\n\n"
                "A törlés nem vonható vissza.") != QMessageBox.Yes:
            return
        path, pw = self.archive.path, self.password
        self.archive.close()
        self.archive = None
        try:
            r = delete(path, names, password=pw)
        except (ZarError, OSError) as e:
            QMessageBox.warning(self, "Törlés", str(e))
            self.open_archive(path, pw)
            return
        self.open_archive(path, pw)
        if r["reclaimable"] and QMessageBox.question(self, "Törlés",
                f"Törölve: {r['files']} fájl, {r['dirs']} mappa.\n\n"
                f"A törölt adatok még kb. {human(r['reclaimable'])} helyet foglalnak.\n"
                "Optimalizálod most az archívumot a hely visszanyeréséhez?") == QMessageBox.Yes:
            self.optimize()

    def optimize(self):
        if not self.archive.space()["dead_raw"]:
            QMessageBox.information(self, "Optimalizálás", "Nincs felszabadítható hely, az archívum már optimális.")
            return
        path, pw = self.archive.path, self.password
        level, ok = QInputDialog.getItem(self, "Optimalizálás",
            "A teljesen ép blokkok változatlanul átmásolódnak;\n"
            "csak a részben törölt blokkok maradék tartalma tömörítődik újra.\n\nTömörítési szint ehhez:",
            ["Maximum (lassú)", "Normál", "Gyors"], 0, False)
        if not ok:
            return
        level = {"Maximum (lassú)": 3, "Normál": 2, "Gyors": 1}[level]
        self.archive.close()  # az optimalizálás lecseréli a fájlt
        self.archive = None

        def job(w):
            return optimize(path, password=pw, level=level, progress=w.progress.emit, cancel=w.cancel)

        def done(r):
            self.open_archive(path, pw)
            QMessageBox.information(self, "Optimalizálás",
                f"Archívum mérete:\t{human(r['before'])} → {human(r['after'])}\n"
                f"Felszabadult:\t{human(r['before'] - r['after'])}\nIdő:\t\t{r['seconds']:.1f} mp\n\n"
                f"Blokkok: {r['copied']} változatlanul átmásolva, {r['rebuilt']} újratömörítve, {r['dropped']} elhagyva")

        run_task(self, "Optimalizálás", job, done, on_fail=lambda _: self.open_archive(path, pw))

    def _fill_tree(self):
        self.model.clear()
        self.model.setHorizontalHeaderLabels(["Név", "Méret", "Módosítva"])
        root = self.model.invisibleRootItem()
        nodes = {"": root}
        icon_dir = self.style().standardIcon(QStyle.SP_DirIcon)
        icon_file = self.style().standardIcon(QStyle.SP_FileIcon)

        def node(path):
            if path in nodes:
                return nodes[path]
            parent_path, _, name = path.rpartition("/")
            parent = node(parent_path)
            it = QStandardItem(icon_dir, name)
            it.setData(path, Qt.UserRole)
            it.setData("d", Qt.UserRole + 1)
            parent.appendRow([it, QStandardItem(""), QStandardItem("")])
            nodes[path] = it
            return it

        for e in self.archive.entries:
            if e["t"] == "d":
                node(e["p"])
                continue
            parent_path, _, name = e["p"].rpartition("/")
            it = QStandardItem(icon_file, name)
            it.setData(e["p"], Qt.UserRole)
            it.setData("f", Qt.UserRole + 1)
            size = QStandardItem(human(e["s"]))
            size.setData(e["s"], Qt.UserRole)
            size.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            mod = QStandardItem(time.strftime("%Y-%m-%d %H:%M", time.localtime(e["m"])))
            node(parent_path).appendRow([it, size, mod])
        for it in (root.child(i) for i in range(root.rowCount())):
            self.tree.expand(it.index())
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setStretchLastSection(False)
        self.drop_hint.hide()
        self.tree.show()

    def _selected(self):
        return sorted({i.data(Qt.UserRole) for i in self.tree.selectionModel().selectedRows(0)})

    def open_item(self, index):
        """Fájl megnyitása kibontás nélkül: ideiglenes mappába írjuk és elindítjuk."""
        it = self.model.itemFromIndex(index.siblingAtColumn(0))
        if it.data(Qt.UserRole + 1) != "f":
            return
        path = it.data(Qt.UserRole)
        entry = next(e for e in self.archive.entries if e["p"] == path)
        try:
            target = os.path.join(self._tmpdir, *path.split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as f:
                f.write(self.archive.read(entry))
            os.startfile(target)
        except (ZarError, OSError) as e:
            QMessageBox.warning(self, "Hiba", str(e))

    # ---- műveletek
    def extract(self):
        names = self._selected()
        default = os.path.splitext(self.archive.path)[0]
        dest = QFileDialog.getExistingDirectory(self, "Kibontás ide", os.path.dirname(default))
        if not dest:
            return
        path, pw = self.archive.path, self.password

        def job(w):
            with open_any(path, pw) as ar:  # saját példány: a szál nem osztozik a fájlkezelőn
                return ar.extract(dest, names or None, progress=w.progress.emit, cancel=w.cancel)

        def done(n):
            if QMessageBox.question(self, "Kész", f"{n} elem kibontva.\n\nMegnyitod a mappát?") == QMessageBox.Yes:
                os.startfile(dest)

        run_task(self, "Kibontás", job, done)

    def test(self):
        path, pw = self.archive.path, self.password

        def job(w):
            with open_any(path, pw) as ar:
                return ar.test(progress=w.progress.emit, cancel=w.cancel)

        def done(bad):
            if bad:
                QMessageBox.critical(self, "Ellenőrzés", f"{len(bad)} sérült fájl:\n\n" + "\n".join(bad[:30]))
            else:
                QMessageBox.information(self, "Ellenőrzés", "Minden fájl ép, az ellenőrzőösszegek egyeznek.")

        run_task(self, "Ellenőrzés", job, done)

    def info(self):
        s = self.archive.stats()
        ratio = 100 * s["packed"] / s["unpacked"] if s["unpacked"] else 0
        created = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.archive.created)) if self.archive.created else "?"
        QMessageBox.information(self, "Archívum adatai",
            f"Fájl:\t\t{self.archive.path}\nLétrehozva:\t{created}\n\n"
            f"Fájlok:\t\t{s['files']}\nMappák:\t\t{s['dirs']}\n"
            f"Eredeti méret:\t{human(s['unpacked'])}\nTömörítve:\t{human(s['packed'])} ({ratio:.2f}%)\n"
            + (f"Tömör blokkok:\t{s['blocks']}\n" if s.get("format") != "zip" else "")
            + "Algoritmusok:\t" + ", ".join(f"{k} ×{v}" for k, v in s["codecs"].items()) +
            f"\nTitkosítás:\t{s.get('encryption') or ('AES-256-GCM' if s['encrypted'] else 'nincs')}"
            f"\nFelszabadítható:\t{'kb. ' + human(s['reclaimable']) if s['reclaimable'] else 'nincs'}")

    def shell_integration(self):
        from . import shell
        classic_on = shell.is_installed()
        modern_ok = shell.modern_available()
        modern_on = modern_ok and shell.modern_installed()
        text = ("WinRAR-szerű „Zalar ▸” almenü a jobb klikkes menüben:\n\n"
                "• fájlokon és mappákon: Hozzáadás az archívumhoz..., Hozzáadás ehhez: „név.zar” / „név.zip”\n"
                "• .zar és .zip fájlokon: Megnyitás, Kibontás ide, Kibontás mappába, Kibontás..., Ellenőrzés\n"
                "  (a .zip alapértelmezett megnyitója nem változik)\n\n"
                f"Klasszikus menü (és .zar társítás): {'BE' if classic_on else 'ki'}\n")
        if modern_ok:
            need = "" if shell.modern_ready() else (
                "  (egyszeri rendszergazdai jóváhagyást kér)" if shell.signed_package()
                else "  (a bekapcsoláshoz Fejlesztői mód kell)")
            text += f"Windows 11 felső szintű menü: {'BE' if modern_on else 'ki'}{need}\n"
        else:
            text += "Windows 11 felső szintű menü: csak a Zalar.exe-ből, Windows 11-en érhető el\n"
        text += "\nCsak a saját felhasználódat érinti, rendszergazda jog nem kell."
        box = QMessageBox(self)
        box.setWindowTitle("Intéző integráció")
        box.setText(text)
        b_classic = box.addButton("Klasszikus menü be / frissítés", QMessageBox.AcceptRole)
        b_modern = box.addButton("Windows 11 menü be / frissítés", QMessageBox.AcceptRole) if modern_ok else None
        b_remove = (box.addButton("Mindkettő eltávolítása", QMessageBox.DestructiveRole)
                    if classic_on or modern_on else None)
        box.addButton("Mégse", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        try:
            if clicked is b_classic:
                shell.install()
                QMessageBox.information(self, "Kész", "A klasszikus Intéző menü beállítva.\n"
                                        "Windows 11-en: „További lehetőségek megjelenítése” vagy Shift + jobb klikk.")
            elif b_modern is not None and clicked is b_modern:
                if not shell.signed_package() and not shell.developer_mode():
                    QMessageBox.information(self, "Fejlesztői mód szükséges",
                        "A Windows 11 felső szintű menü egy aláíratlan csomagot regisztrál, ehhez be kell kapcsolni a "
                        "Fejlesztői módot:\n\nGépház → Rendszer → Fejlesztőknek → Fejlesztői mód\n\n"
                        "Utána kattints ide újra.")
                    return
                if not classic_on:
                    shell.install()  # a .zar társítás és a dupla klikkes megnyitás innen jön
                shell.install_modern()
                QMessageBox.information(self, "Kész", "A Windows 11 menü regisztrálva.\n\n"
                                        "Ha még nem látszik, zárd be és nyisd meg újra az Intéző ablakot.")
            elif b_remove is not None and clicked is b_remove:
                if classic_on:
                    shell.uninstall()
                if modern_on:
                    shell.uninstall_modern()
                QMessageBox.information(self, "Kész", "Az Intéző menü eltávolítva.")
        except OSError as e:
            QMessageBox.warning(self, "Hiba", str(e))

    def _update_actions(self):
        on = self.archive is not None
        for a in (self.a_extract, self.a_test, self.a_info, self.a_close, self.a_delete, self.a_optimize):
            a.setEnabled(on)
        if on and is_zip(self.archive.path):
            self.a_optimize.setEnabled(False)  # ZIP-nél a törlés azonnal felszabadítja a helyet
        if on:
            self.a_add.setToolTip("Fájlok hozzáadása a megnyitott archívumhoz (a kijelölt mappába)")
            self.a_folder.setToolTip("Mappa hozzáadása a megnyitott archívumhoz (a kijelölt mappába)")
        else:
            self.a_add.setToolTip("Fájlok tömörítése új archívumba")
            self.a_folder.setToolTip("Mappa tömörítése új archívumba")

    def closeEvent(self, e):
        if self.archive:
            self.archive.close()
        import shutil
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        super().closeEvent(e)


class _DarkTitleBars(QObject):
    """Windows 10/11: sötét címsor minden megjelenő ablakhoz (a téma többi részéhez illően)."""

    def eventFilter(self, obj, event):
        if event.type() == event.Type.Show and isinstance(obj, QWidget) and obj.isWindow():
            try:
                import ctypes
                on = ctypes.c_int(1)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(int(obj.winId()), 20, ctypes.byref(on), 4)
            except (OSError, AttributeError):
                pass
        return False


def dark_palette(app):
    app.setStyle("Fusion")
    p = QPalette()
    bg, base, text, accent = QColor(32, 36, 42), QColor(24, 27, 32), QColor(225, 230, 235), QColor(64, 156, 255)
    for role, c in ((QPalette.Window, bg), (QPalette.WindowText, text), (QPalette.Base, base),
                    (QPalette.AlternateBase, QColor(30, 34, 40)), (QPalette.Text, text),
                    (QPalette.Button, QColor(44, 49, 57)), (QPalette.ButtonText, text),
                    (QPalette.Highlight, accent), (QPalette.HighlightedText, QColor(255, 255, 255)),
                    (QPalette.ToolTipBase, base), (QPalette.ToolTipText, text)):
        p.setColor(role, c)
    p.setColor(QPalette.Disabled, QPalette.Text, QColor(110, 115, 120))
    p.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(110, 115, 120))
    app.setPalette(p)
    if sys.platform == "win32":
        app._dark_titles = _DarkTitleBars(app)
        app.installEventFilter(app._dark_titles)


# ---------------------------------------------------------------- jobb klikkes menü műveletei

CONTEXT_ACTIONS = ("--add", "--add-quick", "--add-quick-zip", "--extract-here", "--extract-to", "--extract", "--test")


def quick_target(paths, ext=".zar"):
    """WinRAR „Hozzáadás ehhez: név.rar” megfelelője: egy elemnél annak neve, többnél a szülőmappáé."""
    paths = [os.path.abspath(p.rstrip("\\/")) for p in paths]
    if len(paths) == 1:
        p = paths[0]
        base = p if os.path.isdir(p) else os.path.splitext(p)[0]
    else:
        parent = os.path.dirname(paths[0])
        base = os.path.join(parent, os.path.basename(parent) or "archivum")
    return base + ext


def _password_for(path):
    """Jelszó bekérése (újrapróbálással). None = nincs jelszó; False = a felhasználó feladta."""
    if not is_encrypted(path):
        return None
    while True:
        pw, ok = QInputDialog.getText(None, "Jelszó", f"{os.path.basename(path)} jelszava:", QLineEdit.Password)
        if not ok:
            return False
        try:
            open_any(path, pw).close()
            return pw
        except WrongPassword:
            QMessageBox.warning(None, "Jelszó", "Hibás jelszó, próbáld újra.")
        except (ZarError, OSError) as e:
            QMessageBox.warning(None, "Hiba", str(e))
            return False


def _single_top_folder(path, pw):
    """Ha az archívum minden eleme egyetlen gyökérmappában van, annak neve (kisbetűvel), különben None."""
    with open_any(path, pw) as ar:
        tops = {e["p"].split("/")[0] for e in ar.entries}
        if len(tops) == 1 and any(e["p"] == next(iter(tops)) and e["t"] == "d" for e in ar.entries):
            return next(iter(tops)).lower()
    return None


def _conflicts(path, pw, dest):
    from .archive import _safe_join
    with open_any(path, pw) as ar:
        return [e["p"] for e in ar.entries if e["t"] == "f" and os.path.exists(_safe_join(dest, e["p"]))]


def run_context(action, files):
    """Az Intéző menüből indított művelet. Visszatérési érték: a program kilépési kódja."""
    w = MainWindow()  # rejtett szülő a párbeszédablakokhoz
    if action == "--add":
        w.show()
        w.compress(files)
        return QApplication.instance().exec()

    if action in ("--add-quick", "--add-quick-zip"):
        zip_ = action == "--add-quick-zip"
        target = quick_target(files, ".zip" if zip_ else ".zar")
        inputs = [f for f in files if os.path.abspath(f) != os.path.abspath(target)]
        pw = _password_for(target) if os.path.exists(target) else None
        if pw is False:
            return 1

        def job(wk):
            if os.path.exists(target):
                return append(target, inputs, password=pw, zip_mode=zip_mode(), progress=wk.progress.emit,
                              cancel=wk.cancel)
            if zip_:
                return create_zip(target, inputs, mode=zip_mode(), progress=wk.progress.emit, cancel=wk.cancel)
            return create(target, inputs, progress=wk.progress.emit, cancel=wk.cancel)

        run_task(w, f"Tömörítés: {os.path.basename(target)}", job, lambda r: None)
        return 0

    ask_dest = None
    if action == "--extract":
        ask_dest = QFileDialog.getExistingDirectory(None, "Kibontás ide", os.path.dirname(os.path.abspath(files[0])))
        if not ask_dest:
            return 1
    for path in files:
        if not path.lower().endswith((".zar", ".zip")):
            continue
        pw = _password_for(path)
        if pw is False:
            continue
        name = os.path.basename(path)
        if action == "--test":
            def job(wk, path=path, pw=pw):
                with open_any(path, pw) as ar:
                    return ar.test(progress=wk.progress.emit, cancel=wk.cancel)

            def done(bad, name=name):
                if bad:
                    QMessageBox.critical(None, "Ellenőrzés", f"{name}: {len(bad)} sérült fájl:\n\n" + "\n".join(bad[:30]))
                else:
                    QMessageBox.information(None, "Ellenőrzés", f"{name}: minden fájl ép.")

            run_task(w, f"Ellenőrzés: {name}", job, done)
            continue

        folder = os.path.dirname(os.path.abspath(path))
        dest = {"--extract-here": folder, "--extract-to": os.path.splitext(os.path.abspath(path))[0]}.get(action, ask_dest)
        if action == "--extract-to" and _single_top_folder(path, pw) == os.path.basename(dest).lower():
            dest = folder  # felesleges mappa elhagyása (nem lesz edge\edge\...), mint a WinRAR-ban
        overwrite = True
        clash = _conflicts(path, pw, dest)
        if clash:
            box = QMessageBox(QMessageBox.Question, "Kibontás",
                              f"{len(clash)} fájl már létezik itt:\n{dest}\n\n" + "\n".join(clash[:8])
                              + ("\n…" if len(clash) > 8 else ""))
            b_yes = box.addButton("Felülírás", QMessageBox.YesRole)
            b_skip = box.addButton("Meglévők kihagyása", QMessageBox.NoRole)
            box.addButton("Mégse", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() not in (b_yes, b_skip):
                continue
            overwrite = box.clickedButton() is b_yes

        def job(wk, path=path, pw=pw, dest=dest, overwrite=overwrite):
            with open_any(path, pw) as ar:
                return ar.extract(dest, progress=wk.progress.emit, cancel=wk.cancel, overwrite=overwrite)

        run_task(w, f"Kibontás: {name}", job, lambda n: None)
    return 0


def main():
    args = sys.argv[1:]
    # Telepítő / eltávolító: Intéző-integráció csendben, ablak nélkül
    if args[:1] in (["--register-shell"], ["--unregister-shell"]):
        from . import shell
        sys.exit(shell.cli(args))
    # A Windows 11 menübővítmény (ZalarShell.dll) nagyon sok kijelölt elemnél listafájlban adja át őket
    if len(args) >= 3 and args[1] == "--from-list":
        try:
            with open(args[2], encoding="utf-8") as f:
                args = [args[0]] + [line.rstrip("\r\n") for line in f if line.strip()]
            os.remove(f.name)
        except OSError:
            args = args[:1]
    if args[:1] == ["--open"]:
        args = args[1:]
    # Intézőből több kijelölt elemnél minden elemre külön példány indul: ezeket egybegyűjtjük
    if args and args[0] in CONTEXT_ACTIONS:
        from . import ipc
        files = ipc.gather(args[0], args[1:])
        if files is None:
            return  # egy másik példány dolgozza fel
        args = [args[0]] + files
    if sys.platform == "win32":
        # Saját tálcaikon-csoport (különben a python.exe ikonja jelenne meg)
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Zalar.Archiver")
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Zalar")
    app.setWindowIcon(QIcon(os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "zalar.png")))
    dark_palette(app)
    if args and args[0] in CONTEXT_ACTIONS:
        if len(args) > 1:
            sys.exit(run_context(args[0], args[1:]))
        return
    w = MainWindow()
    w.show()
    if args and args[0].lower().endswith((".zar", ".zip")):
        w.open_archive(args[0])
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
