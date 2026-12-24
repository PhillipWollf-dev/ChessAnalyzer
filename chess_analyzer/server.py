"""Local web server for the analyzer. Standard library only, localhost only."""

from __future__ import annotations

import json
import re
import sys
import threading
import traceback
import uuid
from collections import OrderedDict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import chess
import chess.svg

from . import chesscom, pgn_io
from .analysis import PRESETS, AnalysisJob, EngineNotFound, find_stockfish

STATIC = Path(__file__).resolve().parent / "static"
SAMPLE = Path(__file__).resolve().parent.parent / "sample_games.pgn"
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
MAX_UPLOAD = 50 * 1024 * 1024
MAX_REQUEST = 64 * 1024  # Everything except an uploaded file is tiny.
KEEP = 5
SECURITY_HEADERS = {
    # Only this app's own files may load or run, so injected HTML or scripts do nothing.
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                               "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}


class State:
    """Recent imports and analyses. One analysis runs at a time."""

    def __init__(self, engine: str | None):
        self.engine = engine
        self.lock = threading.Lock()
        self.files: OrderedDict[str, pgn_io.PgnFile] = OrderedDict()
        self.jobs: OrderedDict[str, tuple[AnalysisJob, pgn_io.PgnFile, int]] = OrderedDict()

    def add_file(self, pgn: pgn_io.PgnFile) -> str:
        key = uuid.uuid4().hex
        with self.lock:
            self.files[key] = pgn
            while len(self.files) > KEEP:
                self.files.popitem(last=False)
        return key

    def add_job(self, job: AnalysisJob, pgn: pgn_io.PgnFile, index: int) -> None:
        with self.lock:
            for running, _, _ in self.jobs.values():
                running.cancel()
            self.jobs[job.id] = (job, pgn, index)
            while len(self.jobs) > KEEP:
                self.jobs.popitem(last=False)
            job.start()

    def stop(self) -> None:
        with self.lock:
            jobs = [job for job, _, _ in self.jobs.values()]
        for job in jobs:
            job.cancel()
        for job in jobs:
            job.wait(5)


class ApiError(Exception):
    def __init__(self, message: str, status: int = HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = status


class Handler(BaseHTTPRequestHandler):
    server: "Server"
    protocol_version = "HTTP/1.1"
    timeout = 60  # Drop connections that stall.

    def version_string(self) -> str:
        return "chess-analyzer"

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        self._handle(self._get)

    def do_POST(self) -> None:
        self._handle(self._post)

    def _handle(self, route) -> None:
        try:
            self._check_origin()
            route(urlsplit(self.path))
        except (pgn_io.PgnError, chesscom.ChessComError, EngineNotFound) as exc:
            self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except ApiError as exc:
            self._json({"error": str(exc)}, exc.status)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception:  # Details go to the console, never to the page.
            traceback.print_exc(file=sys.stderr)
            self.close_connection = True
            self._json({"error": "Something went wrong while handling that request."}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def _check_origin(self) -> None:
        """Keep other websites open in the browser from talking to this server."""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        if self.headers.get("Host") not in hosts or (origin and origin not in {f"http://{h}" for h in hosts}):
            self.close_connection = True
            raise ApiError("Requests are only accepted from the analyzer page itself.", HTTPStatus.FORBIDDEN)

    def _get(self, url) -> None:
        state = self.server.state
        if url.path in PAGES:
            name, kind = PAGES[url.path]
            return self._send((STATIC / name).read_bytes(), kind)
        if match := re.fullmatch(r"/pieces/([wb])([PNBRQK])\.svg", url.path):
            piece = chess.Piece(chess.Piece.from_symbol(match[2]).piece_type, match[1] == "w")
            return self._send(chess.svg.piece(piece).encode(), "image/svg+xml", cache=True)
        if url.path == "/api/status":
            try:
                find_stockfish(state.engine)
                return self._json({"engineError": None, "presets": PRESETS})
            except EngineNotFound as exc:
                return self._json({"engineError": str(exc), "presets": PRESETS})
        if match := re.fullmatch(r"/api/jobs/(\w+)(/pgn)?", url.path):
            job, pgn, index = self._job(match[1])
            if match[2]:
                if job.status != "done":
                    raise ApiError("The analysis isn't finished yet.", HTTPStatus.CONFLICT)
                text = pgn_io.annotated_pgn(pgn, index, job.positions, job.moves)
                return self._send(text.encode(), "application/x-chess-pgn; charset=utf-8", download="analyzed.pgn")
            since = parse_qs(url.query).get("since", ["0"])[0]
            return self._json(job.snapshot(int(since) if re.fullmatch(r"[0-9]{1,9}", since) else 0))
        raise ApiError("Not found.", HTTPStatus.NOT_FOUND)

    def _post(self, url) -> None:
        state, body = self.server.state, self._body(MAX_UPLOAD if url.path == "/api/import" else MAX_REQUEST)
        if url.path in ("/api/import", "/api/sample"):
            pgn = pgn_io.scan(pgn_io.decode(SAMPLE.read_bytes() if url.path == "/api/sample" else body))
            return self._json({"fileId": state.add_file(pgn), "games": pgn.games, "truncated": pgn.truncated})
        if url.path == "/api/chesscom":
            request = self._fields(body)
            username, month = request.get("username"), request.get("month")
            if not isinstance(username, str) or not isinstance(month, (str, type(None))):
                raise ApiError("The Chess.com request was malformed.")
            username = chesscom.clean_username(username)
            months = None if month else chesscom.list_months(username)
            month = month or months[0]
            pgn = chesscom.month_games(username, month)
            return self._json({"fileId": state.add_file(pgn), "games": pgn.games, "truncated": False,
                               "username": username, "month": month, "months": months})
        if url.path == "/api/analyze":
            request = self._fields(body)
            file_id, index, preset = request.get("fileId"), request.get("index"), request.get("preset")
            if not isinstance(file_id, str) or type(index) is not int or not isinstance(preset, str) \
                    or preset not in PRESETS:
                raise ApiError("The analysis request was malformed.")
            depth = PRESETS[preset]
            pgn = state.files.get(file_id)
            if pgn is None:
                raise ApiError("That file is no longer loaded. Import it again.", HTTPStatus.NOT_FOUND)
            game = pgn_io.load_game(pgn, index)
            job = AnalysisJob(game, find_stockfish(state.engine), depth)
            state.add_job(job, pgn, index)
            return self._json({
                "jobId": job.id,
                "depth": depth,
                "warning": pgn_io.problem(game),
                **job.info,
            })
        if match := re.fullmatch(r"/api/jobs/(\w+)/cancel", url.path):
            self._job(match[1])[0].cancel()
            return self._json({"ok": True})
        raise ApiError("Not found.", HTTPStatus.NOT_FOUND)

    def _job(self, job_id: str):
        found = self.server.state.jobs.get(job_id)
        if found is None:
            raise ApiError("That analysis is no longer available.", HTTPStatus.NOT_FOUND)
        return found

    @staticmethod
    def _fields(body: bytes) -> dict:
        try:
            data = json.loads(body)
        except (ValueError, RecursionError) as exc:
            raise ApiError("The request wasn't valid JSON.") from exc
        if not isinstance(data, dict):
            raise ApiError("The request was malformed.")
        return data

    def _body(self, limit: int) -> bytes:
        length = self.headers.get("Content-Length", "0")
        if not re.fullmatch(r"[0-9]{1,12}", length) or "Transfer-Encoding" in self.headers:
            self.close_connection = True
            raise ApiError("The request was malformed.")
        if int(length) > limit:
            self.close_connection = True
            raise ApiError(f"That is too large. The limit is {limit // 1024:,} KB.",
                           HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        return self.rfile.read(int(length))

    def _json(self, data: dict, status: int = HTTPStatus.OK) -> None:
        self._send(json.dumps(data).encode(), "application/json", status)

    def _send(self, body: bytes, kind: str, status: int = HTTPStatus.OK, cache: bool = False,
              download: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        self.end_headers()
        self.wfile.write(body)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, address reuse would let two copies share one port silently.
    allow_reuse_address = False

    def __init__(self, port: int, engine: str | None = None):
        self.state = State(engine)
        super().__init__(("127.0.0.1", port), Handler)
