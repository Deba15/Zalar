"""A Zalar ikon megrajzolása (zalar/assets/zalar.ico + zalar.png). Csak buildeléskor kell."""
import os
import sys

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "zalar", "assets")


def draw(size):
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    s = size / 256
    # lekerekített négyzet, kék-lila átmenettel
    g = QLinearGradient(0, 0, size, size)
    g.setColorAt(0, QColor(56, 148, 255))
    g.setColorAt(1, QColor(122, 72, 230))
    path = QPainterPath()
    path.addRoundedRect(QRectF(8 * s, 8 * s, 240 * s, 240 * s), 52 * s, 52 * s)
    p.fillPath(path, g)
    # összenyomást jelző sávok fent és lent
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(255, 255, 255, 70))
    p.drawRoundedRect(QRectF(48 * s, 34 * s, 160 * s, 14 * s), 7 * s, 7 * s)
    p.drawRoundedRect(QRectF(48 * s, 208 * s, 160 * s, 14 * s), 7 * s, 7 * s)
    # vastag „Z” betű
    pen = QPen(QColor(255, 255, 255), 30 * s, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    z = QPainterPath(QPointF(70 * s, 74 * s))
    z.lineTo(186 * s, 74 * s)
    z.lineTo(70 * s, 182 * s)
    z.lineTo(186 * s, 182 * s)
    p.drawPath(z)
    p.end()
    return img


def main():
    app = QGuiApplication(sys.argv)
    os.makedirs(OUT, exist_ok=True)
    big = draw(256)
    big.save(os.path.join(OUT, "zalar.png"))
    # Többméretű ICO kézzel összerakva (PNG-tömörített bejegyzésekkel), hogy minden méret éles legyen
    import io
    import struct
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    sizes = [16, 24, 32, 48, 64, 128, 256]
    blobs = []
    for sz in sizes:
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.WriteOnly)
        draw(sz).save(buf, "PNG")
        blobs.append(bytes(ba))
    out = io.BytesIO()
    out.write(struct.pack("<HHH", 0, 1, len(sizes)))
    offset = 6 + 16 * len(sizes)
    for sz, b in zip(sizes, blobs):
        out.write(struct.pack("<BBBBHHII", sz % 256, sz % 256, 0, 0, 1, 32, len(b), offset))
        offset += len(b)
    for b in blobs:
        out.write(b)
    with open(os.path.join(OUT, "zalar.ico"), "wb") as f:
        f.write(out.getvalue())
    # A Windows 11 menühöz tartozó csomag logói
    msix = os.path.join(os.path.dirname(os.path.abspath(__file__)), "msix", "Assets")
    os.makedirs(msix, exist_ok=True)
    for name, sz in (("StoreLogo", 50), ("Square150x150Logo", 150), ("Square44x44Logo", 44)):
        draw(sz).save(os.path.join(msix, f"{name}.png"))
    # Telepítő varázsló képei (Inno Setup: bal oldali nagy kép és fejléc-kép), 200%-os méretben
    inst = os.path.join(os.path.dirname(os.path.abspath(__file__)), "installer")
    os.makedirs(inst, exist_ok=True)
    wizard_large().convertToFormat(QImage.Format_RGB888).save(os.path.join(inst, "wiz_large.bmp"))
    small = QImage(110, 110, QImage.Format_RGB888)
    small.fill(QColor(255, 255, 255))
    p = QPainter(small)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.drawImage(5, 5, draw(100))
    p.end()
    small.save(os.path.join(inst, "wiz_small.bmp"))
    print("ikon kész:", os.path.abspath(OUT))


def wizard_large():
    w, h = 328, 628
    img = QImage(w, h, QImage.Format_ARGB32)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    g = QLinearGradient(0, 0, w * 0.4, h)
    g.setColorAt(0, QColor(40, 110, 230))
    g.setColorAt(1, QColor(88, 44, 180))
    p.fillRect(0, 0, w, h, g)
    # halvány „összenyomott” sávok a háttérben
    p.setPen(Qt.NoPen)
    for i in range(9):
        p.setBrush(QColor(255, 255, 255, 10 + i * 2))
        p.drawRoundedRect(QRectF(-40, 360 + i * 30, w + 80, 14), 7, 7)
    p.drawImage(int((w - 176) / 2), 70, draw(176))
    p.setPen(QColor(255, 255, 255))
    f = QFont("Segoe UI", 34, QFont.Bold)
    p.setFont(f)
    p.drawText(QRectF(0, 262, w, 60), Qt.AlignHCenter | Qt.AlignVCenter, "Zalar")
    p.setPen(QColor(255, 255, 255, 200))
    p.setFont(QFont("Segoe UI", 14))
    p.drawText(QRectF(0, 318, w, 30), Qt.AlignHCenter | Qt.AlignVCenter, "archiváló")
    p.end()
    return img


if __name__ == "__main__":
    main()
