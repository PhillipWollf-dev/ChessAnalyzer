"""Fetch a player's games from Chess.com's public, read-only API (no login needed)."""

from __future__ import annotations

import gzip
import json
import re
import threading
import urllib.error
import urllib.request
import zlib
from datetime import datetime

from .pgn_io import PgnFile, scan

API = "https://api.chess.com/pub/player"
MAX_RESPONSE = 100 * 1024 * 1024
MONTH = re.compile(r"[0-9]{4}/(?:0[1-9]|1[0-2])")
SUPPORTED = ("chess", "chess960")
_one_at_a_time = threading.Lock()  # Chess.com allows unlimited requests, but only in series.


class ChessComError(RuntimeError):
    """Something went wrong with Chess.com. The message is written for the user."""


def clean_username(text: str) -> str:
    """Accept a username or a link to a profile."""
    text = text.strip()
    if len(text) > 200:
        raise ChessComError("Enter a Chess.com username, for example hikaru.")
    if re.search(r"chess\.com/.*\bgame\b", text):
        raise ChessComError("Chess.com can't look up a single game by its link. Enter your username here, "
                            "then paste the link into the filter above the game list.")
    if link := re.search(r"chess\.com/(?:member|players?)/([^/?#\s]+)", text):
        text = link[1]
    text = text.removeprefix("@")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,50}", text):
        raise ChessComError("Enter a Chess.com username, for example hikaru.")
    return text.lower()


def list_months(username: str) -> list[str]:
    """Months with games, newest first, as 'YYYY/MM'."""
    archives = _get(f"{API}/{username}/games/archives", f"Chess.com has no player named {username}.")["archives"]
    months = ["/".join(url.rsplit("/", 2)[1:]) for url in archives]
    months = [month for month in months if MONTH.fullmatch(month)]
    if not months:
        raise ChessComError(f"{username} hasn't finished any games on Chess.com yet.")
    return months[::-1]


def month_games(username: str, month: str) -> PgnFile:
    """One month of games, newest first. Variants Stockfish can't play are left out."""
    if not MONTH.fullmatch(month):
        raise ChessComError("That month isn't valid.")
    games = _get(f"{API}/{username}/games/{month}", f"Chess.com has no games for {username} in that month.")["games"]
    result, parts, offset = PgnFile(""), [], 0
    for game in sorted(games, key=lambda g: g.get("end_time", 0), reverse=True):
        if game.get("rules") not in SUPPORTED or not game.get("pgn"):
            continue
        text = game["pgn"].replace("\r\n", "\n").strip() + "\n\n"
        details = scan(text, check=False).games[0]
        kind = game.get("time_class", "").capitalize()
        details.update(index=len(result.games), url=game.get("url", ""),
                       event=" ".join(filter(None, [kind, "" if game.get("rated", True) else "(unrated)"])))
        if game.get("end_time"):  # Daily games take days, and the list is in finishing order.
            details["date"] = datetime.fromtimestamp(game["end_time"]).strftime("%Y.%m.%d")
        result.games.append(details)
        result.offsets.append(offset)
        parts.append(text)
        offset += len(text)
    result.text = "".join(parts)
    return result


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Only ever talk to api.chess.com, wherever an answer points."""

    def redirect_request(self, *args):
        return None


_opener = urllib.request.build_opener(_NoRedirects)


def _get(url: str, missing: str) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "chess-analyzer/1.0", "Accept-Encoding": "gzip"})
    try:
        with _one_at_a_time, _opener.open(request, timeout=20) as response:
            stream = gzip.GzipFile(fileobj=response) if response.headers.get("Content-Encoding") == "gzip" else response
            body = stream.read(MAX_RESPONSE + 1)  # Limits the unpacked size too.
        if len(body) > MAX_RESPONSE:
            raise ChessComError("That month has too many games to load.")
        return json.loads(body)
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 410):
            raise ChessComError(missing) from exc
        if exc.code == 429:
            raise ChessComError("Chess.com is asking for a pause. Wait a minute and try again.") from exc
        raise ChessComError(f"Chess.com answered with an error ({exc.code}). Try again later.") from exc
    except (OSError, ValueError, EOFError, zlib.error) as exc:
        raise ChessComError("Couldn't reach Chess.com. Check your internet connection and try again.") from exc
