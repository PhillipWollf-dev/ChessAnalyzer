"""Reading PGN files and writing annotated ones."""

from __future__ import annotations

import io
import logging
import re
import unicodedata
from dataclasses import dataclass, field

import chess
import chess.engine
import chess.pgn

MAX_GAMES = 5000
MAX_PLIES = 1200  # Longer than any known tournament game; memory grows with the square of this.
MAX_FIELD = 200
RESULTS = ("1-0", "0-1", "1/2-1/2")

# Parsing problems are shown to the user through problem(), not the console.
logging.getLogger("chess.pgn").setLevel(logging.CRITICAL)


class PgnError(ValueError):
    """The PGN can't be analyzed. The message is written for the user."""


@dataclass
class PgnFile:
    text: str
    games: list[dict] = field(default_factory=list)
    offsets: list[int] = field(default_factory=list)
    truncated: bool = False


def decode(raw: bytes) -> str:
    """PGN files in the wild are UTF-8 or a Western single-byte encoding."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def scan(text: str, check: bool = True) -> PgnFile:
    """List the games in a PGN without parsing every move.

    With `check`, a lone game is also parsed, to catch files that aren't PGN.
    """
    result = PgnFile(text)
    handle = io.StringIO(text)
    while True:
        offset = handle.tell()
        headers = chess.pgn.read_headers(handle)
        if headers is None:
            break
        if len(result.games) >= MAX_GAMES:
            result.truncated = True
            break
        result.offsets.append(offset)
        result.games.append({
            "index": len(result.games),
            "white": _clean(headers.get("White")) or "White",
            "black": _clean(headers.get("Black")) or "Black",
            "whiteElo": _clean(headers.get("WhiteElo")),
            "blackElo": _clean(headers.get("BlackElo")),
            "result": headers.get("Result") if headers.get("Result") in RESULTS else "*",
            "date": _clean(headers.get("Date", "").replace(".??", "")),
            "event": _clean(headers.get("Event")),
            "opening": (_clean(headers.get("Opening")) or _opening_from_link(headers.get("ECOUrl"))
                        or _clean(headers.get("ECO"))),
        })
    if not result.games:
        raise PgnError("This file is empty.")
    if check and len(result.games) == 1:
        load_game(result, 0)
    return result


def load_game(pgn: PgnFile, index: int) -> chess.pgn.Game:
    """Parse one game and check that Stockfish can handle it."""
    if not 0 <= index < len(pgn.offsets):
        raise PgnError("That game isn't in this file.")
    handle = io.StringIO(pgn.text)
    handle.seek(pgn.offsets[index])
    game = chess.pgn.read_game(handle)
    try:
        board = game.board()
    except ValueError as exc:
        raise PgnError(f"The game's starting position or variant isn't supported: {_clean(str(exc))}") from exc
    if type(board) is not chess.Board:
        raise PgnError("Stockfish only plays standard chess and Chess960, so this variant can't be analyzed.")
    moves = list(game.mainline_moves())
    if len(moves) > MAX_PLIES:
        raise PgnError(f"This game is too long to analyze. The limit is {MAX_PLIES // 2} moves per side.")
    if not moves:
        detail = f" ({_clean(str(game.errors[0]))})" if game.errors else ""
        raise PgnError(f"No playable moves were found. Is this a PGN file?{detail}")
    if not board.is_valid():
        raise PgnError("The game starts from an illegal position, so it can't be analyzed.")
    if not all(moves):
        raise PgnError("This game contains a null move (--), which can't be analyzed.")
    return game


def problem(game: chess.pgn.Game) -> str | None:
    """A readable note if some of the game's moves had to be skipped."""
    if not game.errors:
        return None
    found = re.match(r"(illegal|ambiguous|invalid) san: '([^']*)'", str(game.errors[0]))
    reason = f"{found[1]} move {_clean(found[2])}" if found else "unreadable text"
    return f"Part of this game couldn't be read ({reason}), so only the moves that could be read are analyzed."


def annotated_pgn(pgn: PgnFile, index: int, positions: list[dict], moves: list[dict]) -> str:
    """The original game plus evals, ?!/?/?? marks, and the better line."""
    game = load_game(pgn, index)
    for node, move, after in zip(list(game.mainline()), moves, positions[1:]):
        score = after["score"]
        if score["mate"] is None:
            node.set_eval(chess.engine.PovScore(chess.engine.Cp(score["cp"]), chess.WHITE), after["depth"] or None)
        elif score["mate"]:
            node.set_eval(chess.engine.PovScore(chess.engine.Mate(score["mate"]), chess.WHITE), after["depth"] or None)
        nag = {"great": 1, "mistake": 2, "blunder": 4, "inaccuracy": 6}.get(move["label"])
        if nag is None:
            continue
        if not node.nags & {1, 2, 3, 4, 5, 6}:
            node.nags.add(nag)
        if move["label"] != "great":
            node.comments.append(" ".join([move["comment"], *move["why"]]))
            line = [chess.Move.from_uci(step["uci"]) for step in move["bestLine"][:6]]
            if line and not node.parent.has_variation(line[0]):
                node.parent.add_line(line)
    return str(game) + "\n"


def _opening_from_link(link: str | None) -> str:
    """Chess.com names the opening only in a link: .../openings/Pirc-Defense-Main-Line-4.f4-Bg7"""
    name = _clean(link).rstrip("/").rsplit("/", 1)[-1]
    return re.split(r"\.\.\.|-\d+\.", name)[0].replace("-", " ").strip()


def _clean(value: str | None) -> str:
    """Text from a file, made safe to show: short, with no control or text-direction characters."""
    value = "".join(c for c in (value or "")[:MAX_FIELD] if unicodedata.category(c)[0] != "C").strip()
    return "" if value.strip("?.- ") == "" else value
