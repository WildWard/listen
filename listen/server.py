"""Local review server. Only listens on 127.0.0.1, so nothing is reachable from the network."""
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import traceback
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import guano, report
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

    def progress(self, msg: str) -> None:
        with self.lock:
            self.log = (self.log + [msg])[-50:]

    def open(self, folder: str, te: int, rescan: bool) -> dict:
        path = Path(folder).expanduser()
        if not folder or not path.is_dir():
            return {"error": f"Folder not found: {folder}"}
        if self.state == "scanning":
            return {"error": "A scan is already running."}
        if other := self._open_elsewhere(path):
            return {"error": f"This survey is already open in another WildWard Listen window ({other}). Close it there first."}
        try:
            survey = Survey(path, te)
        except ValueError as e:
            if not rescan:
                return {"error": str(e)}
            raise
        left = survey.unfinished()
        again = rescan or not survey.passes or bool(left and left.get("again"))
        if again:   # a fresh scan uses what the user picked now; an unfinished one goes on as it was started
            survey.time_expansion = te if rescan or not left else int(left.get("te") or te)
        news = [] if again else survey.pending()
        self._release()
        self.survey, self.progress_now = survey, None
        self._claim(path)
        if not again and not news and not left:
            self.state, self.log = "ready", [f"Opened saved results for {path}"]
            return {"ok": True}
        self.state = "scanning"
        self.log = [f"Scanning {path}"] if again else [f"{len(news)} new recordings found, scanning only those"]

        def run():
            try:
                survey.scan(progress=self.progress, again=again, report=self._report)
                if survey.stop:   # what was there before is still on disk, untouched
                    fresh = Survey(path, te)
                    self.survey = fresh if fresh.passes else None
                    self.progress("Scan stopped. Open the folder again and it goes on where it was.")
                    self.state = "ready" if fresh.passes else "error"
                else:
                    self.state = "ready"
            except Exception as e:  # show the problem in the browser instead of dying silently
                self.progress(f"Scan failed: {e}")
                traceback.print_exc()
                self.state = "error"

        threading.Thread(target=run, daemon=True).start()
        return {"ok": True}

    def _report(self, done: int, total: int, left: float) -> None:
        self.progress_now = {"done": done, "total": total, "seconds_left": round(left)}

    def stop(self) -> dict:
        if self.survey and self.state == "scanning":
            self.survey.stop = True
        return {"ok": True}

    # Two windows on one survey would overwrite each other's labels. Each server leaves its address in the folder.
    def _open_elsewhere(self, path: Path) -> str | None:
        try:
            port = int(json.loads((path / ".wildward" / "open.json").read_text(encoding="utf8"))["port"])
            if port == self.port:
                return None
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=1.5) as r:
                there = json.loads(r.read()).get("folder")
            return f"127.0.0.1:{port}" if there and Path(there).resolve() == path.resolve() else None
        except (OSError, ValueError, KeyError, TypeError):
            return None   # no note, or nobody answers there any more

    def _claim(self, path: Path) -> None:
        try:
            (path / ".wildward").mkdir(exist_ok=True)
            (path / ".wildward" / "open.json").write_text(json.dumps({"port": self.port}), encoding="utf8")
            self.claimed = path / ".wildward" / "open.json"
        except OSError:
            self.claimed = None

    def _release(self) -> None:
        if self.claimed:
            self.claimed.unlink(missing_ok=True)
            self.claimed = None

    def learn_reference(self, folder: str, te: int) -> dict:
        if not self.survey or self.state != "ready":
            return {"error": "Open a survey first."}
        path = Path(folder).expanduser() if folder else None
        if path is not None and not path.is_dir():
            return {"error": f"Folder not found: {folder}"}
        survey = self.survey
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
        path = Path(folder).expanduser() if folder else None
        if path is not None and not path.is_dir():
            return {"error": f"Folder not found: {folder}"}
        survey = self.survey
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
        with self.lock:
            return {"state": self.state, "log": self.log[-8:], "progress": self.progress_now if self.state == "scanning" else None,
                    "folder": str(self.survey.folder) if self.survey else None}


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the console quiet
            pass

        def _send(self, body: bytes, ctype: str, code: int = 200):
            self.send_response(code)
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

        def _ready(self) -> bool:
            if app.state != "ready" or not app.survey:
                self._json({"error": "No survey is ready yet.", "status": app.status()}, 409)
                return False
            return True

        def _get(self):
            if self.path in ("/", "/index.html"):
                return self._send(UI.read_bytes(), "text/html; charset=utf-8")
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
                return self._ready() and self._json(app.survey.summary())
            if self.path.startswith("/big/") and app.survey:
                try:
                    pid = int(Path(self.path[len("/big/"):]).stem)
                    f = app.survey.big_spectrogram(pid) if 0 <= pid < len(app.survey.passes) else None
                except (ValueError, OSError):
                    f = None
                if f:
                    return self._send(f.read_bytes(), "image/png")
            if self.path.startswith("/media/") and app.survey:
                name = Path(self.path[len("/media/"):]).name  # no directory tricks
                f = app.survey.media / name
                if f.exists():
                    return self._send(f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream")
            return self._json({"error": "not found"}, 404)

        def _post(self):
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n) or b"{}")
            if self.path == "/api/open":
                res = app.open(str(body.get("folder", "")), int(body.get("te") or 1), bool(body.get("rescan")))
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
                if not self._ready():
                    return
                ids = [int(i) for i in body.get("passes", []) if 0 <= int(i) < len(app.survey.passes)]
                with app.lock:   # one retrain at a time: quick review sends labels back to back
                    labels = body.get("labels")
                    app.survey.label(ids, body.get("label"), labels if labels and len(labels) == len(ids) else None)
                    return self._json(app.survey.summary())
            if self.path == "/api/context":
                if not self._ready():
                    return
                with app.lock:
                    app.survey.set_context(body.get("site") or None, body.get("context") or {})
                    return self._json(app.survey.summary())
            if self.path == "/api/export":
                return self._ready() and self._json(report.export(app.survey))
            if self.path == "/api/open_results":   # show the results folder in Explorer or Finder
                if not self._ready():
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
                if not self._ready():
                    return
                with app.lock:
                    return self._json(guano.export_labelled(app.survey))
            return self._json({"error": "not found"}, 404)

    return Handler


def serve(app: App, port: int = 8790) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    app.port = server.server_address[1]
    if app.survey:
        app._claim(app.survey.folder)
    return server
