"""Tests for installing, starting and closing Listen. Nothing is downloaded: the installers run from start to end with
stand-ins for uv, TensorFlow and the sound model, and their shortcut goes to a made-up desktop. The tests of the app's
window need Windows and pywebview, and keep the window hidden.

Run with:  python -m pytest tests      or      python tests/test_start.py
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import run  # noqa: E402
from listen import embed, server  # noqa: E402
from test_scan import folder, recording, scan, wait  # noqa: E402   it also puts a stand-in in the place of the sound model

WINDOWS = sys.platform == "win32"
HIDDEN = 0x08000000 if WINDOWS else 0   # no console window


# ---------- run.py and the model ----------

def start(*args) -> server.App:
    """run.py with these arguments, up to the point where it would wait for the browser."""
    made, real, argv = [], server.serve, sys.argv
    server.serve = lambda app, port: made.append(app) or types.SimpleNamespace(server_address=("127.0.0.1", port), serve_forever=lambda: None)
    sys.argv = ["run.py", "--no-browser", "--port", "0", *map(str, args)]
    try:
        run.main()
    finally:
        server.serve, sys.argv = real, argv
    wait(made[0])
    return made[0]


def test_a_time_expanded_survey_opens_without_saying_the_factor_again():
    import soundfile as sf
    d = Path(tempfile.mkdtemp())
    x, sr = sf.read(recording(d / "x.wav", [(.5, 60)]))
    sf.write(d / "x.wav", x, sr // 10, subtype="PCM_16")
    assert start(d, "--te", 10).survey.time_expansion == 10
    app = start(d)
    assert app.survey and app.survey.time_expansion == 10 and len(app.survey.passes) == 1, app.log
    app.survey.label([0], "Myotis muricola")
    app = start(d, "--rescan")
    assert app.survey.time_expansion == 10 and [p["label"] for p in app.survey.passes] == ["Myotis muricola"]


def test_the_model_is_asked_for_in_the_version_that_is_looked_for():
    asked, there = [], []

    def load(path):
        if not there:
            raise OSError("no such folder")
        return types.SimpleNamespace(signatures={"serving_default": path})
    fake = {"tensorflow": types.SimpleNamespace(saved_model=types.SimpleNamespace(load=load)),
            "kagglehub": types.SimpleNamespace(model_download=lambda handle, force_download: asked.append(handle) or there.append(1))}
    real = {k: sys.modules.get(k) for k in fake}
    sys.modules.update(fake)
    try:
        path = embed._load()[1]
    finally:
        embed._model = None
        for k, v in real.items():
            sys.modules.pop(k) if v is None else sys.modules.update({k: v})
    # a name without a version means the newest one, and that would lie in another folder
    assert asked == ["google/bird-vocalization-classifier/tensorFlow2/perch_v2_cpu/1"] and Path(path).as_posix().endswith(asked[0]), (asked, path)


# ---------- the installers ----------

def app_folder(where: Path) -> Path:
    """What the user unzips, with stand-ins for everything the installer fetches or runs."""
    app = where / "WildWard Listen"
    files = {
        "requirements.txt": "",
        "tensorflow.py": "",
        "listen/__init__.py": "",
        "listen/embed.py": "def _load():\n    import tensorflow\n    print('model there')\n",
        "listen/selftest.py": "print('self-test passed')",
        "run.py": "import os, sys, pathlib; pathlib.Path('started.txt').write_text('|'.join([os.getcwd(), *sys.argv]), encoding='utf8')",
        # uv's two commands. Like the real uv, 'venv' refuses a folder that is there, and 'pip' needs a Python that runs
        "uv/venv": "import shutil, sys, pathlib\n"
                   "v = pathlib.Path(sys.argv[1])\n"
                   "if v.exists() and '--allow-existing' not in sys.argv: sys.exit('error: A virtual environment already exists')\n"
                   "shutil.copytree(pathlib.Path(__file__).parent / 'new', v, dirs_exist_ok=True)\n",
        "uv/pip": "import subprocess, sys\nsys.exit(subprocess.run([sys.argv[sys.argv.index('--python') + 1], '-c', 'pass']).returncode)\n",
    }
    for name, text in files.items():
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        (app / name).write_text(text, encoding="utf8")
    for name in ("install.ps1", "install-mac.command", "WildWard Listen.bat", "WildWard Listen.command"):
        shutil.copy2(ROOT / name, app / name)
    if WINDOWS:   # the small program every venv has as python.exe starts the Python named in pyvenv.cfg, also when it is called uv.exe
        import venv
        launcher = Path(venv.__file__).parent / "scripts" / "nt"
        for target, name in ((".tools/uv.exe", "python.exe"), ("uv/new/Scripts/python.exe", "python.exe"), ("uv/new/Scripts/pythonw.exe", "pythonw.exe")):
            (app / target).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(launcher / name, app / target)
        for f in (".tools/pyvenv.cfg", "uv/new/pyvenv.cfg"):
            (app / f).write_text(f"home = {sys.base_prefix}\n", encoding="utf8")
    return app


def hidden(command: list, cwd: Path, **env) -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"} | env   # PowerShell 7 leaves its own modules in there, which 5.1 cannot load
    r = subprocess.run([str(c) for c in command], cwd=cwd, env=env, input=b"\n", capture_output=True, timeout=120, creationflags=HIDDEN)   # Enter closes them
    return r.returncode, " ".join((r.stdout + r.stderr).decode("utf8", "replace").split())


def install(app: Path, desktop: Path, **env) -> tuple[int, str]:
    return hidden(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", app / "install.ps1", "-Desktop", desktop],
                  app / "uv", PYTHONPATH=str(app), **env)


def test_the_shortcut_works_for_every_user_name():
    if not WINDOWS:
        return print("skipped: Windows only")
    for user in ("Tony", "Gyűrű Ernő", "Trần Thị Hương", "สมหญิง ใจดี", "O'Neil & co (1)"):
        home = Path(tempfile.mkdtemp()) / user
        (home / "Desktop").mkdir(parents=True); (home / "Temp").mkdir()
        app = app_folder(home)
        code, said = install(app, home / "Desktop", TEMP=str(home / "Temp"), TMP=str(home / "Temp"))
        assert code == 0 and "'WildWard Listen' on your desktop" in said, (user, code, said)
        os.startfile(home / "Desktop" / "WildWard Listen.lnk")   # a double-click
        for _ in range(200):
            if (app / "started.txt").exists() and (app / "started.txt").stat().st_size:
                break
            time.sleep(.05)
        at, what, how = (app / "started.txt").read_text(encoding="utf8").split("|")   # Windows may write C:/Users/RUNNER~1 for the same folder
        assert (Path(at).resolve(), Path(what).resolve(), how) == (app.resolve(), (app / "run.py").resolve(), "--app"), user


def test_without_a_shortcut_the_setup_still_ends_well():
    if not WINDOWS:
        return print("skipped: Windows only")
    app = app_folder(Path(tempfile.mkdtemp()))
    code, said = install(app, app / "no such folder")
    assert code == 0 and "self-test passed" in said and "Done." in said and "'WildWard Listen.bat' in the folder" in said, (code, said)


def test_a_moved_app_folder_is_repaired():
    """Its Python is still there after the move, but looks for the old place and does not run."""
    if not WINDOWS:
        return print("skipped: Windows only")
    app = app_folder(Path(tempfile.mkdtemp()))
    bat = app / "WildWard Listen.bat"
    bat.write_text(bat.read_text().replace('start ""', "echo STARTS"))
    assert install(app, app)[0] == 0
    package = app / ".venv" / "Lib" / "package.txt"
    package.parent.mkdir(); package.write_text("a big download")
    (app / ".venv" / "pyvenv.cfg").write_text(f"home = {app.parent / 'where it was before'}\n", encoding="utf8")
    code, said = hidden(["cmd", "/c", bat], app)
    assert code == 1 and "moved" in said and "Install WildWard Listen.bat" in said and "STARTS" not in said, (code, said)
    code, said = install(app, app)
    assert code == 0 and "self-test passed" in said and package.exists(), (code, said)
    code, said = hidden(["cmd", "/c", bat], app)
    assert code == 0 and "STARTS" in said, (code, said)


def test_the_missing_c_runtime_is_named():
    if not WINDOWS:
        return print("skipped: Windows only")
    app = app_folder(Path(tempfile.mkdtemp()))
    (app / "tensorflow.py").write_text("raise ImportError(\"Could not find the DLL(s) 'msvcp140.dll or msvcp140_1.dll'. TensorFlow requires that ...\")")
    code, said = install(app, app)
    assert code == 1 and "vc_redist.x64.exe" in said and "internet" not in said and "model there" not in said, (code, said)


def test_the_mac_installer_repairs_a_moved_folder_too():
    bash = shutil.which("bash") if not WINDOWS else "C:/Program Files/Git/bin/bash.exe"
    if not bash or not Path(bash).exists():
        return print("skipped: no bash")
    app = app_folder(Path(tempfile.mkdtemp()))
    for name, text in {".tools/uv": 'if [ "$1" = venv ]; then\n'
                                    '  if [ -e "$2" ] && [ "$5" != --allow-existing ]; then echo "error: A virtual environment already exists"; exit 2; fi\n'
                                    '  printf \'#!/bin/bash\\necho "python $*"\\n\' > "$2/bin/python"\n'
                                    'else "$4" -c pass; fi\n',
                       ".venv/bin/python": ""}.items():
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        (app / name).write_text(("#!/bin/bash\n" if text else "#!/the/old/place/python\n") + text, encoding="utf8", newline="\n")
        (app / name).chmod(0o755)
    code, said = hidden([bash, app / "install-mac.command"], app)
    assert code == 0 and "python -m listen.selftest" in said and "Done." in said, (code, said)


# ---------- the app's own window ----------

def window(home: Path, do: str, *args) -> str:
    """run.py --app in a process of its own with a hidden window. do: Python that acts as the user, with js() for the page
    and send() for what Windows tells the window. Then the X is pressed. Returns what do has printed."""
    code, said = hidden([sys.executable, __file__, "--window", do, *args], ROOT, USERPROFILE=str(home), PYTHONIOENCODING="utf-8")
    assert code == 0, said
    return said


def window_child(do: str) -> None:
    import ctypes
    import webview
    real = webview.create_window
    webview.create_window = lambda *a, **k: real(*a, **k, hidden=True)

    def user():
        try:
            while not webview.windows:
                time.sleep(.05)
            w = webview.windows[0]
            w.events.loaded.wait(30)
            at = ctypes.c_void_p(w.native.Handle.ToInt64())
            exec(do, {"js": w.evaluate_js, "time": time, "send": lambda *m: ctypes.windll.user32.SendMessageW(at, *m)})
            sys.stdout.flush()
            ctypes.windll.user32.PostMessageW(at, 0x0112, 0xF060, 0)   # what the X sends: WM_SYSCOMMAND, SC_CLOSE
        except BaseException as e:
            print(e, flush=True); os._exit(1)
    threading.Thread(target=user, daemon=True).start()
    run.main()
    sys.stdout.flush(); os._exit(0)   # taking .NET down would need some more seconds


def no_window() -> bool:
    try:
        import webview  # noqa: F401
    except ImportError:
        return True
    return not WINDOWS


def test_the_installer_asks_to_unzip_first():
    """Windows shows the inside of a ZIP like a folder. A double-click there copies out only the .bat."""
    if not WINDOWS:
        return print("skipped: Windows only")
    alone = Path(shutil.copy(ROOT / "Install WildWard Listen.bat", tempfile.mkdtemp()))
    r = subprocess.run(["cmd", "/c", str(alone)], capture_output=True, text=True, stdin=subprocess.DEVNULL, creationflags=HIDDEN, timeout=60)
    assert r.returncode == 1 and "unzip the whole folder first" in r.stdout, r.stdout + r.stderr


def test_the_window_fits_on_a_small_screen():
    assert run.small_screen() in (True, False)
    if not WINDOWS:
        return print("skipped: Windows only")
    import ctypes
    for wide, high, dpi, small in ((1366, 728, 96, True), (1920, 1040, 96, False), (1920, 1032, 144, True), (3840, 2088, 192, False)):
        class User32:
            def SystemParametersInfoW(self, what, a, r, b): r._obj.right, r._obj.bottom = wide, high
            def GetDpiForSystem(self): return dpi
        real, ctypes.windll = ctypes.windll, type("W", (), {"user32": User32()})
        try:
            assert run.small_screen() is small, (wide, high, dpi)
        finally:
            ctypes.windll = real


def test_closing_the_window_loses_no_label():
    """While Listen learns from one label, the next ones wait in the page. The window is closed at that moment."""
    if no_window():
        return print("skipped: needs Windows and pywebview")
    d, home = folder(*[(f"{i}.wav", dict(bats=[(.5, 40 + 15 * i)])) for i in range(4)]), Path(tempfile.mkdtemp())
    scan(d)
    window(home, """
from listen import engine
learn = engine.Survey.suggest
engine.Survey.suggest = lambda self: (time.sleep(2), learn(self))
js("navigator.sendBeacon = () => false; 1")   # the page's own last try does not always get through
while not js("!!document.querySelector('.qr')"):
    time.sleep(.1)
for key in "NXNX":
    js(f"document.body.dispatchEvent(new KeyboardEvent('keydown', {{ key: '{key}', code: 'Key{key}', bubbles: true }})); 1")
    time.sleep(.1)
""", d, "--port", 0)
    passes = json.loads((d / ".wildward" / "survey.json").read_text(encoding="utf8"))["passes"]
    assert sorted((str(p["label"]), bool(p["looked"])) for p in passes) == [("Not a bat", True)] * 2 + [("Unknown (not in library)", True)] * 2, passes
    shutil.rmtree(home, ignore_errors=True)


def test_an_open_window_does_not_hold_up_windows():
    """When the computer shuts down, Windows asks every window (WM_QUERYENDSESSION). The answer 0 would stop it."""
    if no_window():
        return print("skipped: needs Windows and pywebview")
    home = Path(tempfile.mkdtemp())
    assert "answer 1" in window(home, "print('answer', send(0x0011, 0, 0))", "--port", 0)
    shutil.rmtree(home, ignore_errors=True)


def test_the_window_remembers_its_settings():
    if no_window():
        return print("skipped: needs Windows and pywebview")
    home = Path(tempfile.mkdtemp())
    with socket.socket() as s:   # the page's storage belongs to its address, so both starts need the same port
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    window(home, "js(\"const l = document.querySelector('#lang'); l.value = 'hu'; l.dispatchEvent(new Event('change')); 1\")", "--port", port)
    said = window(home, "print('language', js('document.documentElement.lang'))", "--port", port)
    assert "language hu" in said, said
    assert [f.name for f in home.iterdir() if f.name != "AppData"] == [".wildward-listen-window"]   # the README says to delete what starts like this
    shutil.rmtree(home, ignore_errors=True)


def test_own_name_in_the_taskbar():
    """Without a name of its own, Listen gets the picture of any other Python program on the computer in the taskbar."""
    if not WINDOWS:
        return print("skipped: needs Windows")
    import ctypes

    class Stop(Exception):
        pass
    names = []

    def create_window(*_, **__):   # the name has to be there before the first window
        name = ctypes.c_wchar_p()
        found = ctypes.windll.shell32.GetCurrentProcessExplicitAppUserModelID(ctypes.byref(name)) == 0
        names.append(name.value if found else None)
        raise Stop
    fake = {n: types.ModuleType(n) for n in ("webview", "webview.dom", "webview.platforms")}
    fake["webview"].create_window = create_window
    fake["webview.dom"].DOMEventHandler = None
    fake["webview.platforms"].winforms = types.SimpleNamespace(is_chromium=True)
    before = {n: sys.modules.get(n) for n in fake}
    sys.modules.update(fake)
    try:
        run.run_window("http://127.0.0.1/", None, None)
    except Stop:
        pass
    finally:
        for n, module in before.items():
            sys.modules.pop(n) if module is None else sys.modules.__setitem__(n, module)
    assert names == ["WildWard.Listen"], names


def taskbar_says(window: int) -> dict:
    """What the taskbar reads from a window: {number: text}."""
    import ctypes
    from ctypes import POINTER, byref, c_void_p
    from uuid import UUID
    raw = lambda s: ctypes.create_string_buffer(UUID(s).bytes_le, 16)
    get, store = ctypes.WinDLL("shell32").SHGetPropertyStoreForWindow, c_void_p()
    get.argtypes, get.restype = [c_void_p, c_void_p, POINTER(c_void_p)], ctypes.HRESULT
    get(window, raw("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), byref(store))
    functions, said = ctypes.cast(store, POINTER(POINTER(c_void_p))).contents, {}
    for number in (2, 3, 4, 5):
        key, value = ctypes.create_string_buffer(raw("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3").raw + number.to_bytes(4, "little"), 20), (ctypes.c_uint64 * 3)()
        ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, c_void_p, c_void_p)(functions[5])(store, key, value)
        said[number] = ctypes.wstring_at(value[1]) if value[0] & 0xffff == 31 else None
        clear = ctypes.WinDLL("ole32").PropVariantClear; clear.argtypes = [c_void_p]; clear(value)
    ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)(functions[2])(store)
    return said


def test_the_taskbar_button_is_called_listen():
    """And when it is pinned there, it starts Listen and not Python with nothing."""
    if not WINDOWS:
        return print("skipped: needs Windows")
    import ctypes
    user = ctypes.WinDLL("user32")
    user.CreateWindowExW.argtypes = [ctypes.c_ulong, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_ulong] + [ctypes.c_int] * 4 + [ctypes.c_void_p] * 4
    user.CreateWindowExW.restype, user.DestroyWindow.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
    window = user.CreateWindowExW(0, "STATIC", "hidden", 0, 0, 0, 10, 10, None, None, None, None)
    try:
        assert set(taskbar_says(window).values()) == {None}
        run.name_the_button(window)
        said = taskbar_says(window)
    finally:
        user.DestroyWindow(window)
    python = Path(sys.executable).with_name("pythonw.exe")
    assert python.exists() and said == {2: f'"{python}" "{ROOT / "run.py"}" "--app"', 3: str(ROOT / "listen" / "ui" / "icon.ico") + ",0", 4: "WildWard Listen", 5: "WildWard.Listen"}, said
    icon = ctypes.create_unicode_buffer("C:\\Bats, 2026\\icon.ico" + said[3][-2:], 260)   # what Windows makes of it when a folder has a comma in its name
    ctypes.WinDLL("shlwapi").PathParseIconLocationW(icon)
    assert icon.value == "C:\\Bats, 2026\\icon.ico", icon.value


def test_a_taskbar_that_says_no_costs_only_the_name():
    run.name_the_button(0)   # there is no such window
    python, sys.executable = sys.executable, None   # Python does not always know where it is
    try:
        run.name_the_button(0)
    finally:
        sys.executable = python


def test_the_window_of_listen_has_its_name():
    if no_window():
        return print("skipped: needs Windows and pywebview")
    home = Path(tempfile.mkdtemp())
    said = window(home, "import test_start, webview; print('button', test_start.taskbar_says(webview.windows[0].native.Handle.ToInt64()))", "--port", 0)
    assert "'WildWard Listen'" in said and "'WildWard.Listen'" in said, said
    shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    only = sys.argv[1:]
    if only[:1] == ["--window"]:
        do, sys.argv = only[1], ["run.py", "--app", *only[2:]]
        window_child(do)
        sys.exit()
    for name, fn in list(globals().items()):
        if name.startswith("test_") and (not only or any(o in name for o in only)):
            fn()
            print("ok ", name)
