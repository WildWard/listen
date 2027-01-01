"""Local review server. Only listens on 127.0.0.1, so nothing is reachable from the network."""
import json
import mimetypes
import os
import platform
import re
import socket
import subprocess
import sys
import threading
import traceback
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, guano, report
from .engine import Survey

UI = Path(__file__).parent / "ui" / "index.html"


class App:
    """Holds the open survey and the state of a scan running in the background."""

    def __init__(self, survey: Survey | None = None):
        self.survey = survey
        self.state = "ready" if survey and survey.passes else "idle"
        self.log: list[str] = []
        self.lock = threading.Lock()
        self.progress_now: dict | None = None
        self.port = 0
        self.claimed: Path | None = None
        self.opening = threading.Lock()

    def progress(self, msg: str) -> None:
        with self.lock:
            self.log = (self.log + [msg])[-50:]

    def open(self, folder: str, te: int | None, rescan: bool) -> dict:
        """te None: what the survey was read with, or real time for a new one."""
        path = Path(folder := folder.strip().strip('"')).expanduser()
        if not folder or not path.is_dir():
            return {"error": f"Folder not found: {folder}"}
        with self.opening:   # two quick clicks must not start two scans
            if self.state == "scanning":
                return {"error": "A scan is already running."}
            if other := self._open_elsewhere(path):
                return {"error": f"This survey is already open in another WildWard Listen window ({other}). Close it there first."}
            with self.lock:   # labels still being saved go first, or this would read the survey from before them
                try:
                    survey = Survey(path, te or 1)
                except Exception as e:
                    if not rescan:
                        return {"error": str(e) if isinstance(e, ValueError) else f"The saved results cannot be read ({e}). Tick \"Read every recording again\": your labels are kept."}
                    survey = Survey(path, te or 1, labels_only=True)
                survey.follow_moves()
            left, saved = survey.unfinished(), survey.time_expansion
            if te and te != saved and (survey.passes or survey.lost) and not rescan:
                return {"error": f"This survey was read as {'real time' if saved == 1 else f'time-expanded {saved}x'}. "
                                 "To change that, tick \"Read every recording again\": your labels are kept."}
            again = rescan or not survey.passes or bool(left and left.get("again"))
            if again:   # what the user picked now; an unfinished scan goes on as it was started unless they picked something else
                te = te or (int(left["te"]) if left and left.get("te") else saved)
            news = [] if again else survey.pending()
            with self.lock:   # labels still being saved in the survey that is open now go first
                self._release()
                self.survey, self.progress_now = survey, None
            if elsewhere := self._claim(path):
                survey.notice = f"This survey was last opened on the computer {elsewhere}. If it is still open there, close it there first, or one of you overwrites the other's labels."
            if not again and not news and not left and not survey.relearn:
                self.state, self.log = "ready", [f"Opened saved results for {path}"]
                self._tell(survey)
                return {"ok": True}
            self.state = "scanning"
            self.log = [f"Scanning {path}"] if again else [f"{len(news)} new recordings found, scanning only those"] if news or left else [f"Opening {path}"]

        def run():
            try:
                if survey.relearn:   # the library changed, or this version measures calls differently
                    self.progress(f"Learning species from {survey.reference_path}")
                    try:
                        survey.set_reference(Path(survey.reference_path), survey.reference_te, progress=self.progress, save=False)
                    except Exception as e:
                        self.progress(f"Reference library failed: {e}")
                    survey.relearn = False
                if again or news or left:
                    survey.scan(progress=self.progress, again=again, report=self._report, te=te if again else None)
                if survey.stop:   # what was there before is still on disk, untouched
                    fresh = Survey(path, te or 1)
                    if fresh.passes and not again:
                        fresh.notice = f"The scan was stopped. {len(fresh.pending())} new recordings are not in these results yet. Open the folder again and it goes on where it was."
                        if n := fresh.waiting():
                            fresh.notice = f"The scan was stopped. {len(fresh.pending())} new recordings are not in these results yet, and {n} of your labels wait for them. Open the folder again and it goes on where it was."
                    self.survey = fresh if fresh.passes else None
                    self.progress("Scan stopped. Open the folder again and it goes on where it was.")
                    self.state = "ready" if fresh.passes else "error"
                else:
                    self._tell(survey)
                    self.state = "ready"
            except Exception as e:  # show the problem in the browser instead of dying silently
                self.progress(f"Scan failed: {e}")
                traceback.print_exc()
                try:
                    fresh = Survey(path, te or 1)
                except Exception:
                    fresh = None
                if fresh and fresh.passes:   # what was there before is still on disk, untouched
                    fresh.notice = f"The scan failed: {e}. Your saved results are open and unchanged."
                    if n := fresh.waiting():
                        fresh.notice = f"The scan failed: {e}. Your saved results are open. {n} of your labels wait for recordings that have to be read first. Open the folder again to read them."
                    self.survey, self.state = fresh, "ready"
                else:
                    self.state = "error"

        threading.Thread(target=run, daemon=True).start()
        return {"ok": True}

    @staticmethod
    def _tell(survey: Survey) -> None:
        """What the user should know about the recordings of a survey, unless there is something more important to say."""
        if n := survey.changed():
            survey.notice = survey.notice or f"{n} recordings were replaced by others while this survey was open. Open it again to read them."
        if n := survey.missing():
            survey.notice = survey.notice or f"{n} recordings of this survey are no longer in the folder. Their passes still count. Read every recording again to leave them out."

    def _report(self, done: int, total: int, left: float) -> None:
        self.progress_now = {"done": done, "total": total, "seconds_left": round(left)}

    def stop(self) -> dict:
        if self.survey and self.state == "scanning":
            self.survey.stop = True
        return {"ok": True}

    # Two windows on one survey would overwrite each other's labels. Each server leaves its address in the folder.
    def _open_elsewhere(self, path: Path) -> str | None:
        note = self._note(path)
        if not note or note.get("computer", platform.node()) != platform.node():
            return None
        port = int(note["port"])
        if port == self.port:
            return None
        try:
            # straight there: the proxy of a university or an office knows nothing about this computer
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://127.0.0.1:{port}/api/status", timeout=4) as r:
                there = json.loads(r.read()).get("folder")
            return f"127.0.0.1:{port}" if there and Path(there).resolve() == path.resolve() else None
        except (TimeoutError, socket.timeout):
            return f"127.0.0.1:{port}"   # somebody is there and busy
        except urllib.error.URLError as e:
            return f"127.0.0.1:{port}" if isinstance(e.reason, (TimeoutError, socket.timeout)) else None
        except (OSError, ValueError):
            return None   # nobody answers there any more

    @staticmethod
    def _note(path: Path) -> dict | None:
        try:
            note = json.loads((path / ".wildward" / "open.json").read_text(encoding="utf8"))
            return note if int(note["port"]) else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _claim(self, path: Path) -> str | None:
        """Leave this window's note in the folder. Returns the name of another computer whose note was still there."""
        before = self._note(path) or {}
        try:
            (path / ".wildward").mkdir(exist_ok=True)
            (path / ".wildward" / "open.json").write_text(json.dumps({"port": self.port, "computer": platform.node()}), encoding="utf8")
            self.claimed = path / ".wildward" / "open.json"
        except OSError:
            self.claimed = None
        other = before.get("computer")
        return other if other and other != platform.node() else None

    def _release(self) -> None:
        if self.claimed:
            try:
                self.claimed.unlink(missing_ok=True)
            except OSError:   # the memory card was taken out
                pass
            self.claimed = None

    def learn_reference(self, folder: str, te: int) -> dict:
        if not self.survey or self.state != "ready":
            return {"error": "Open a survey first."}
        path = Path(folder := folder.strip().strip('"')).expanduser() if folder else None
        if path is not None and not path.is_dir():
            return {"error": f"Folder not found: {folder}"}
        survey = self.survey
        self.progress_now = None   # that bar belonged to the last scan
        self.state, self.log = "scanning", [f"Learning species from {path}" if path else "Removing reference library"]

        def run():
            try:
                survey.set_reference(path, te, progress=self.progress)
                self.state = "ready"
            except Exception as e:
                self.progress(f"Reference library failed: {e}")
                traceback.print_exc()
                self.state = "ready"  # the survey itself is still fine

        threading.Thread(target=run, daemon=True).start()
        return {"ok": True}

    def second_opinion(self, folder: str) -> dict:
        """Run the optional BSG-BAT second opinion in the background (or forget it with an empty folder)."""
        if not self.survey or self.state != "ready":
            return {"error": "Open a survey first."}
        path = Path(folder := folder.strip().strip('"')).expanduser() if folder else None
        if path is not None and not path.is_dir():
            return {"error": f"Folder not found: {folder}"}
        survey = self.survey
        self.progress_now = None   # that bar belonged to the last scan
        self.state, self.log = "scanning", ["Asking BSG-BAT for a second opinion" if path else "Removing the second opinion"]

        def run():
            try:
                survey.set_second_opinion(path, progress=self.progress)
            except Exception as e:
                self.progress(f"Second opinion failed: {e}")
                traceback.print_exc()
            self.state = "ready"   # the survey itself is still fine

        threading.Thread(target=run, daemon=True).start()
        return {"ok": True}

    def status(self) -> dict:
        # no lock: this has to answer at once, also while a label is being learned
        return {"state": self.state, "log": self.log[-8:], "progress": self.progress_now if self.state == "scanning" else None,
                "folder": str(self.survey.folder) if self.survey else None}


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the console quiet
            pass

        def _send(self, body: bytes, ctype: str, code: int = 200, parts: bool = False):
            """parts: the browser may ask for a piece of it. Without that nobody can jump in a sound."""
            want, whole = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "") if parts else None, len(body)
            if want and int(want[1]) <= (last := min(int(want[2] or whole), whole - 1)):
                body, code = body[int(want[1]):last + 1], 206
            self.send_response(code)
            if parts:
                self.send_header("Accept-Ranges", "bytes")
            if code == 206:
                self.send_header("Content-Range", f"bytes {want[1]}-{last}/{whole}")
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200):
            self._send(json.dumps(obj).encode("utf8"), "application/json", code)

        def _allowed(self) -> bool:
            """Only this computer's own page may talk to Listen. Without this, any web page open in the browser
            could change labels, or read the survey, by calling this address."""
            here = {f"127.0.0.1:{app.port}", f"localhost:{app.port}"}
            origin = self.headers.get("Origin")
            ok = self.headers.get("Host") in here and (origin is None or origin.removeprefix("http://") in here)
            if ok and self.command == "POST":
                ok = (self.headers.get("Content-Type") or "").split(";")[0].strip() == "application/json"
            if not ok:
                if self.command == "POST":   # read what was sent, or the sender sees a broken connection instead of the answer
                    self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1 << 20))
                self._json({"error": "not allowed"}, 403)
            return ok

        def _safely(self, answer) -> None:
            if not self._allowed():
                return
            try:
                answer()
            except (BrokenPipeError, ConnectionError):
                pass   # the page went away
            except Exception as e:   # tell the page what went wrong instead of leaving it waiting
                traceback.print_exc()
                self._json({"error": f"{e or type(e).__name__}"}, 500)

        def do_GET(self):
            self._safely(self._get)

        def do_POST(self):
            self._safely(self._post)

        def _ready(self, body: dict | None = None) -> bool:
            if app.state != "ready" or not app.survey:
                self._json({"error": "No survey is ready yet.", "status": app.status()}, 409)
                return False
            if body and body.get("survey") not in (None, app.survey.id):   # a page that still shows the one before
                self._json({"error": "Another survey was opened in the meantime. This page shows the old one: reload it."}, 409)
                return False
            return True

        def _get(self):
            if self.path in ("/", "/index.html"):
                return self._send(UI.read_bytes().replace(b"{{version}}", __version__.encode()), "text/html; charset=utf-8")
            if re.fullmatch(r"/i18n(_[a-z]{2,3})?\.js", self.path):   # i18n.js and one file per extra language
                f = UI.parent / self.path[1:]
                if f.is_file():
                    return self._send(f.read_bytes(), "text/javascript; charset=utf-8")
            if re.fullmatch(r"/(fonts/[a-z-]+\.(woff2|css)|logo\.png)", self.path):   # local look, no internet needed
                f = UI.parent / self.path[1:]
                if f.is_file():
                    kind = {".woff2": "font/woff2", ".css": "text/css; charset=utf-8", ".png": "image/png"}[f.suffix]
                    return self._send(f.read_bytes(), kind)
            if self.path == "/api/status":
                return self._json(app.status())
            if self.path == "/api/survey":
                if not self._ready():
                    return
                with app.lock:
                    return self._json(app.survey.summary())
            if self.path.startswith("/big/") and app.survey:
                try:
                    pid = int(Path(self.path[len("/big/"):]).stem)
                    f = app.survey.big_spectrogram(pid) if 0 <= pid < len(app.survey.passes) else None
                except ValueError:
                    f = None
                except (OSError, RuntimeError):   # the recording is gone, or another one has its name: the small picture was made when it was read
                    f = app.survey.media / f"{app.survey.picture(pid)}.png"
                if f and f.exists():
                    return self._send(f.read_bytes(), "image/png")
            if self.path.startswith("/media/") and app.survey:
                name = Path(self.path[len("/media/"):]).name  # no directory tricks
                if (n := Path(name)).stem.isdecimal() and int(n.stem) < len(app.survey.passes):
                    name = app.survey.picture(int(n.stem)) + n.suffix
                f = app.survey.media / name
                if f.exists():
                    return self._send(f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream", parts=True)
            return self._json({"error": "not found"}, 404)

        def _post(self):
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n) or b"{}")
            if self.path == "/api/open":
                res = app.open(str(body.get("folder", "")), int(body["te"]) if body.get("te") else None, bool(body.get("rescan")))
                return self._json(res, 400 if "error" in res else 200)
            if self.path == "/api/stop":
                return self._json(app.stop())
            if self.path == "/api/reference":
                res = app.learn_reference(str(body.get("folder") or ""), int(body.get("te") or 1))
                return self._json(res, 400 if "error" in res else 200)
            if self.path == "/api/second_opinion":
                res = app.second_opinion(str(body.get("folder") or ""))
                return self._json(res, 400 if "error" in res else 200)
            if self.path == "/api/label":
                if not self._ready(body):
                    return
                ids = [int(i) for i in body.get("passes", []) if 0 <= int(i) < len(app.survey.passes)]
                with app.lock:   # one retrain at a time: quick review sends labels back to back
                    labels, looked = ([*v] if isinstance(v, list) and len(v) == len(ids) else None for v in (body.get("labels"), body.get("looked")))
                    app.survey.label(ids, body.get("label"), labels, looked)
                    return self._json(app.survey.summary())
            if self.path == "/api/context":
                if not self._ready(body):
                    return
                with app.lock:
                    app.survey.set_context(body.get("site") or None, body.get("context") or {})
                    return self._json(app.survey.summary())
            if self.path == "/api/export":
                if not self._ready(body):
                    return
                with app.lock:
                    return self._json(report.export(app.survey))
            if self.path == "/api/open_results":   # show the results folder in Explorer or Finder
                if not self._ready(body):
                    return
                folder = app.survey.results
                if not folder.is_dir():
                    return self._json({"error": "Nothing has been exported yet."}, 400)
                if sys.platform == "win32":
                    os.startfile(folder)
                else:
                    subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])
                return self._json({"ok": True})
            if self.path == "/api/export_guano":   # separate from Export: this one copies recordings
                if not self._ready(body):
                    return
                with app.lock:
                    return self._json(guano.export_labelled(app.survey))
            return self._json({"error": "not found"}, 404)

    return Handler


class Server(ThreadingHTTPServer):
    # On Windows "reuse" lets two programs share one port, and the first one gets all the requests
    allow_reuse_address = sys.platform != "win32"


def serve(app: App, port: int = 8790) -> ThreadingHTTPServer:
    server = Server(("127.0.0.1", port), make_handler(app))
    app.port = server.server_address[1]
    if app.survey:
        app._claim(app.survey.folder)
    return server
