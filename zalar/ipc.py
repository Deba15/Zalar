"""Több kijelölt fájl összegyűjtése egyetlen műveletbe.

Az Intéző a klasszikus menüből minden kijelölt elemre külön elindítja a programot.
Az elsőként induló példány lesz a "gyűjtő": megnevezett csövön (named pipe) fogadja
a többiek fájljait, és amikor fél másodpercig nem jön újabb, egyben dolgozza fel őket.
A többi példány átadja a fájlját és kilép.
"""
import ctypes
import getpass
import threading
import time
from multiprocessing.connection import Client, Listener

QUIET = 0.5      # ennyi csend után zárjuk a gyűjtést
MAX_WAIT = 8.0   # legfeljebb ennyi ideig gyűjtünk
AUTH = b"zalar-ipc"
ERROR_ALREADY_EXISTS = 183


def _names(action):
    tag = "".join(c for c in f"{action}-{getpass.getuser()}" if c.isalnum() or c in "-_")
    return rf"\\.\pipe\zalar-{tag}", f"Local\\zalar-{tag}"


def gather(action, paths):
    """Visszaadja az összegyűjtött útvonalakat, vagy None-t, ha egy másik példány vette át őket."""
    pipe, mutex_name = _names(action)
    k32 = ctypes.windll.kernel32
    k32.CreateMutexW.restype = ctypes.c_void_p
    mutex = k32.CreateMutexW(None, False, mutex_name)
    leader = ctypes.GetLastError() != ERROR_ALREADY_EXISTS

    if not leader:
        k32.CloseHandle(ctypes.c_void_p(mutex))
        deadline = time.time() + 3
        while time.time() < deadline:
            try:
                with Client(pipe, authkey=AUTH) as c:
                    c.send(list(paths))
                    if c.recv() == "ok":
                        return None
                    break  # a gyűjtő már lezárt: magunk dolgozunk
            except (OSError, EOFError):
                time.sleep(0.05)
        return list(paths)

    items, lock = list(paths), threading.Lock()
    state = {"open": True, "last": time.time()}
    try:
        listener = Listener(pipe, authkey=AUTH)
    except OSError:
        k32.CloseHandle(ctypes.c_void_p(mutex))
        return items

    def serve():
        while True:
            try:
                conn = listener.accept()
            except (OSError, EOFError):
                return
            try:
                msg = conn.recv()
                with lock:
                    if state["open"]:
                        items.extend(p for p in msg if p not in items)
                        state["last"] = time.time()
                        conn.send("ok")
                    else:
                        conn.send("no")
            except (OSError, EOFError):
                pass
            finally:
                conn.close()

    threading.Thread(target=serve, daemon=True).start()
    start = time.time()
    while True:
        time.sleep(0.05)
        with lock:
            if time.time() - state["last"] >= QUIET or time.time() - start >= MAX_WAIT:
                state["open"] = False
                break
    try:
        listener.close()
    except OSError:
        pass
    k32.CloseHandle(ctypes.c_void_p(mutex))
    return items
