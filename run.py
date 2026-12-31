"""WildWard Listen: python run.py [folder of recordings] [--te 16] [--port 8790] [--app]

With a folder, it opens (or scans) that survey. Without one, pick a folder in the app.
--app opens Listen in its own desktop window (with folder pickers and drag and drop) instead of
the web browser. The installers' launchers use it.
Results are saved in <folder>/.wildward/ so closing the app never loses work.
"""
import argparse
import json
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path


class WindowApi:
    """Called from the page as window.pywebview.api.* when Listen runs in its own window."""

    def __init__(self):
        self._window = None   # underscore: pywebview must not expose the native window to the page

    def pick_folder(self, title: str = "Choose a folder"):
        import webview
        res = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        return res[0] if res else None


def small_screen() -> bool:
    """Would the window at its normal size stick out behind the taskbar? Then it opens maximised."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes
    r, user = wintypes.RECT(), ctypes.windll.user32
    try:
        user.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)   # the screen without the taskbar
        scale = user.GetDpiForSystem() / 96
    except (OSError, AttributeError):   # an older Windows
        return False
    return (r.right - r.left) / scale < 1290 or (r.bottom - r.top) / scale < 900


def name_the_button(window: int) -> None:
    """Tell the Windows taskbar what this window is. Otherwise its button is called Python, and a pinned Listen starts Python with nothing.
    window: its handle. If it does not work, it costs only the name."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import POINTER, byref, c_void_p, wintypes
    from uuid import UUID

    class Key(ctypes.Structure):
        _fields_ = [("group", ctypes.c_byte * 16), ("number", wintypes.DWORD)]

    class Value(ctypes.Structure):   # a PROPVARIANT that holds text
        _fields_ = [("kind", ctypes.c_ushort), ("empty", ctypes.c_ushort * 3), ("text", ctypes.c_wchar_p), ("rest", c_void_p)]
    try:
        here, python = Path(__file__).resolve().parent, Path(sys.executable).with_name("pythonw.exe")   # pythonw: no console, like the shortcut
        open_store = ctypes.WinDLL("shell32").SHGetPropertyStoreForWindow
        open_store.argtypes, open_store.restype = [wintypes.HWND, c_void_p, POINTER(c_void_p)], ctypes.HRESULT
        store, kind = c_void_p(), (ctypes.c_byte * 16).from_buffer_copy(UUID("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99").bytes_le)
        open_store(window, kind, byref(store))
        functions = ctypes.cast(store, POINTER(POINTER(c_void_p))).contents
        release = ctypes.WINFUNCTYPE(wintypes.ULONG, c_void_p)(functions[2])
        set_value = ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, POINTER(Key), POINTER(Value))(functions[6])
        commit = ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p)(functions[7])
        try:
            group = (ctypes.c_byte * 16).from_buffer_copy(UUID("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3").bytes_le)
            for number, text in ((2, f'"{python if python.exists() else sys.executable}" "{here / "run.py"}" "--app"'),
                                 (3, f'{here / "listen" / "ui" / "icon.ico"},0'),   # the first picture in it. Without the 0, no folder may have a comma in its name
                                 (4, "WildWard Listen"), (5, "WildWard.Listen")):
                set_value(store, byref(Key(group, number)), byref(Value(kind=31, text=text)))
            commit(store)
        finally:
            release(store)
    except Exception:
        traceback.print_exc()


def run_window(url: str, server, app) -> None:
    """A native desktop window around the local page (WebView2 on Windows, WebKit on macOS)."""
    import webview
    from webview.dom import DOMEventHandler

    if sys.platform == "win32":
        import ctypes
        # a name of its own, or the taskbar shows the picture of any other Python program on this computer
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("WildWard.Listen")
        from webview.platforms import winforms
        if not winforms.is_chromium:   # it would open an empty window and say nothing
            say_it_failed("Microsoft's WebView2, which draws the window, is missing on this computer. Install it from\n"
                          "https://go.microsoft.com/fwlink/p/?LinkId=2124703\nand start WildWard Listen again.")
            sys.exit(1)
    api = WindowApi()
    window = webview.create_window("WildWard Listen", url, js_api=api, width=1280, height=860, min_size=(420, 520), maximized=small_screen(),
                                   background_color="#0a1510", text_select=True)
    api._window = window

    def on_drop(e):
        # a dropped folder opens as a survey (or library); a dropped recording opens its folder
        files = (e.get("dataTransfer") or {}).get("files") or []
        paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
        if paths:
            p = Path(paths[0])
            folder = p if p.is_dir() else p.parent
            window.evaluate_js(f"window.onDropFolder && onDropFolder({json.dumps(str(folder))})")

    def bind():
        noop = lambda e: None
        window.dom.document.events.dragenter += DOMEventHandler(noop, True, True)
        window.dom.document.events.dragover += DOMEventHandler(noop, True, True)
        window.dom.document.events.drop += DOMEventHandler(on_drop, True, True)

    # Labels wait in the page while Listen learns from the one before. When the window closes, WebView2 ends the page at once,
    # and in 8 of 50 tries its "pagehide" did not get through. So first fetch what is waiting, then let the window close.
    held, asked = [], threading.Event()

    def closing():
        if asked.is_set() or not window.events.loaded.is_set():
            return True
        threading.Thread(target=ask, daemon=True).start()
        return False

    def ask():
        waiting = "survey && Q.pending.size ? {survey: survey.id, passes: [...Q.pending.keys()], labels: [...Q.pending.values()]} : null"
        t = threading.Thread(target=lambda: held.append(window.evaluate_js(waiting)), daemon=True)
        t.start()
        t.join(10)   # a page that hangs must not keep the window open
        asked.set()
        window.destroy()

    def on_windows():
        def shutdown(_, e):   # "not yet" would hold up Windows itself, with a screen that names Listen as the obstacle
            if str(e.CloseReason) == "WindowsShutDown":
                e.Cancel = False

        def ready(view, e):   # keep the settings, but not every folder and name that was ever typed
            if e.IsSuccess:
                view.CoreWebView2.Settings.IsGeneralAutofillEnabled = False
        window.native.FormClosing += shutdown
        window.native.webview.CoreWebView2InitializationCompleted += ready
        name_the_button(window.native.Handle.ToInt64())

    window.events.loaded += bind
    window.events.closing += closing
    if sys.platform == "win32":
        window.events.before_show += on_windows
    icon = Path(__file__).parent / "listen" / "ui" / "icon.ico"
    # not private, or the page forgets the language and "Play each pass automatically"
    webview.start(icon=str(icon) if icon.exists() else None, private_mode=False, storage_path=str(Path.home() / ".wildward-listen-window"))
    survey = app.survey
    if survey:
        survey.suggest = lambda: None   # nobody is left to see new suggestions
    time.sleep(0.4)     # what the page sent last may still be on its way
    with app.lock:      # everything is saved before anything stops
        for h in held:
            if h and survey and survey.id == h["survey"]:
                try:
                    survey.label(h["passes"], None, h["labels"])
                except Exception as e:
                    traceback.print_exc()
                    say_it_failed(f"The last {len(h['passes'])} labels could not be saved. Please give them again next time.\n\n{e}")
        server.shutdown()


def quiet_console() -> None:
    """Started without a console (pythonw, the desktop shortcut): send output to a log file instead."""
    if sys.stdout is None or sys.stderr is None:
        log = open(Path.home() / ".wildward-listen.log", "a", encoding="utf8", buffering=1)
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log


def full_speed() -> None:
    """Windows runs programs without a visible window on the slow cores. A scan can take hours and people put the window
    away, so ask for normal speed. Everything works without it."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    class Throttling(ctypes.Structure):
        _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]
    try:
        k = ctypes.WinDLL("kernel32")
        k.GetCurrentProcess.restype = wintypes.HANDLE
        k.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        t = Throttling(1, 1, 0)   # power throttling of execution speed: not wanted
        k.SetProcessInformation(k.GetCurrentProcess(), 4, ctypes.byref(t), ctypes.sizeof(t))
    except (OSError, AttributeError):
        pass   # an older Windows


def say_it_failed(what: str) -> None:
    """The desktop shortcut has no console, so without this a broken installation would just do nothing."""
    print(what)
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, what, "WildWard Listen", 0x10)


def main() -> None:
    ap = argparse.ArgumentParser(description="Offline bat call review")
    ap.add_argument("folder", type=Path, nargs="?")
    ap.add_argument("--te", type=int, help="time-expansion factor if files are stored slowed down (often 10 or 16). "
                                           "Without it: as the survey was read before, or real time for a new one")
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--rescan", action="store_true", help="ignore saved results and scan again")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--app", action="store_true", help="open in a desktop window instead of the browser")
    a = ap.parse_args()
    quiet_console()
    full_speed()
    from listen.server import App, serve   # here and not at the top: if a part is missing, the user gets a message

    app = App()
    if a.folder:
        res = app.open(str(a.folder), a.te, a.rescan)
        if "error" in res:
            print(res["error"])
    try:
        server = serve(app, a.port)
    except OSError:   # port taken, e.g. Listen is already open: use any free one
        server = serve(app, 0)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    if a.app:
        try:
            import webview  # noqa: F401
        except ImportError:
            print("Desktop window not available (pywebview missing), opening in the browser instead.")
            a.app = False
    if a.app:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"WildWard Listen is running in its own window ({url}). Close the window to stop.")
        run_window(url, server, app)
        return
    print(f"WildWard Listen is running at {url}  (Ctrl+C to stop)")
    if not a.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception as e:
        traceback.print_exc()
        say_it_failed(f"WildWard Listen could not start.\n\n{type(e).__name__}: {e}\n\nRunning \"Install WildWard Listen.bat\" again "
                      "usually repairs it. If not, please send the file .wildward-listen.log from your user folder to wildward.org@gmail.com.")
        sys.exit(1)
