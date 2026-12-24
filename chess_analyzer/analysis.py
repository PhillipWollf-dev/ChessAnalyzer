"""Stockfish evaluation, move classification and accuracy.

Scores are always stored from White's point of view.
"""

from __future__ import annotations

import glob
import math
import os
import shutil
import statistics
import threading
import uuid
from pathlib import Path

import chess
import chess.engine
import chess.pgn

from .explain import explain, standing

PRESETS = {"quick": 12, "standard": 16, "deep": 20}
MAX_SECONDS_PER_POSITION = 15
LINES_PER_POSITION = 2
PV_LENGTH = 10
CP_CAP = 1000

# Win-chance points (0-100) the mover gave up. Same cut-offs Lichess uses.
INACCURACY, MISTAKE, BLUNDER = 5, 10, 15
# A "great" move is the only one that keeps the game from slipping away: the
# runner-up costs this much and leaves the mover without a clear edge.
GREAT_GAP, GREAT_ALTERNATIVE = BLUNDER, 55


class EngineNotFound(RuntimeError):
    pass


def find_stockfish(explicit: str | None = None) -> str:
    """Look at --engine, STOCKFISH_PATH, PATH, ./stockfish, then winget."""
    chosen = explicit or os.environ.get("STOCKFISH_PATH")
    if chosen:
        if Path(chosen).is_file():
            return chosen
        raise EngineNotFound(f"There is no Stockfish program at {chosen}")
    if found := shutil.which("stockfish"):
        return found
    root = Path(__file__).resolve().parent.parent
    patterns = [str(root / "stockfish" / "**" / "stockfish*.exe")]
    if local := os.environ.get("LOCALAPPDATA"):
        patterns.append(os.path.join(local, "Microsoft", "WinGet", "Packages", "Stockfish*", "**", "stockfish*.exe"))
    for pattern in patterns:
        if matches := glob.glob(pattern, recursive=True):
            return matches[0]
    raise EngineNotFound(
        "Stockfish isn't installed. Run: winget install Stockfish.Stockfish "
        "(or set STOCKFISH_PATH to the program)."
    )


# --- Scores -----------------------------------------------------------------

def win_percent(cp: int) -> float:
    """White's winning chances for a centipawn score (Lichess's fitted curve)."""
    cp = max(-CP_CAP, min(CP_CAP, cp))
    return 100 / (1 + math.exp(-0.00368208 * cp))


def make_score(score: chess.engine.PovScore) -> dict:
    white = score.white()
    mate = white.mate()
    if mate is not None:
        return {"cp": None, "mate": mate, "win": 100.0 if mate > 0 else 0.0, "text": f"#{mate}"}
    cp = white.score()
    return {"cp": cp, "mate": None, "win": round(win_percent(cp), 2), "text": f"{cp / 100:+.2f}" if cp else "0.00"}


DRAW = {"cp": 0, "mate": None, "win": 50.0, "text": "0.00"}


def finished_score(board: chess.Board, is_last: bool) -> dict | None:
    """Score for a position where the game is over, so no search is needed."""
    if board.is_checkmate():
        white_won = board.turn == chess.BLACK
        return {"cp": None, "mate": 0, "win": 100.0 if white_won else 0.0, "text": "1-0" if white_won else "0-1"}
    if board.is_stalemate() or board.is_insufficient_material():
        return dict(DRAW)
    if is_last and (board.is_repetition(3) or board.halfmove_clock >= 100):
        return dict(DRAW)
    return None


def expand_line(board: chess.Board, moves: list[chess.Move]) -> list[dict]:
    board = board.copy(stack=False)
    line = []
    for move in moves[:PV_LENGTH]:
        san, uci = board.san(move), move.uci()
        board.push(move)
        line.append({"san": san, "uci": uci, "fen": board.fen()})
    return line


def evaluate(engine: chess.engine.SimpleEngine, board: chess.Board, depth: int, is_last: bool) -> dict:
    over = finished_score(board, is_last)
    if over:
        return {"score": over, "depth": 0, "lines": []}
    # A fresh `game` clears the hash, so results don't depend on which worker
    # happened to pick up which position.
    infos = engine.analyse(
        board,
        chess.engine.Limit(depth=depth, time=MAX_SECONDS_PER_POSITION),
        multipv=LINES_PER_POSITION,
        game=object(),
    )
    lines = [{"score": make_score(i["score"]), "moves": expand_line(board, i["pv"])} for i in infos if i.get("pv")]
    if not lines:
        raise chess.engine.EngineError("Stockfish returned no move for a position.")
    return {"score": lines[0]["score"], "depth": infos[0].get("depth", depth), "lines": lines}


# --- Moves ------------------------------------------------------------------

def judge_move(board: chess.Board, move: chess.Move, before: dict, after: dict) -> dict:
    """Compare the move played with Stockfish's choice in the same position."""
    white = board.turn == chess.WHITE

    def chances(score: dict) -> float:
        return score["win"] if white else 100 - score["win"]

    best_line = before["lines"][0]["moves"] if before["lines"] else []
    is_best = bool(best_line) and best_line[0]["uci"] == move.uci()
    mates = board.gives_checkmate(move)
    loss = 0.0 if is_best or mates else max(0.0, chances(before["score"]) - chances(after["score"]))

    if board.legal_moves.count() == 1:
        label = "forced"
    elif is_best or mates:
        label = "best"
        if len(before["lines"]) > 1 and not mates and not _is_recapture(board, move):
            second = chances(before["lines"][1]["score"])
            if chances(before["score"]) - second >= GREAT_GAP and second <= GREAT_ALTERNATIVE:
                label = "great"
    elif loss >= BLUNDER:
        label = "blunder"
    elif loss >= MISTAKE:
        label = "mistake"
    elif loss >= INACCURACY:
        label = "inaccuracy"
    elif loss >= 2:
        label = "good"
    else:
        label = "excellent"

    cp_loss = 0
    if not is_best and not mates:
        cp_loss = max(0, (_capped_cp(before["score"]) - _capped_cp(after["score"])) * (1 if white else -1))

    return {
        "label": label,
        "loss": round(loss, 1),
        "cpLoss": cp_loss,
        "accuracy": round(move_accuracy(loss), 1),
        "bestLine": [] if is_best or mates else best_line,
        "comment": _comment(label, white, mates, best_line, before["score"], after["score"]),
        "why": explain(board, move, label, before, after),
    }


def _is_recapture(board: chess.Board, move: chess.Move) -> bool:
    if not board.move_stack or not board.is_capture(move):
        return False
    previous = board.copy(stack=1)
    last = previous.pop()
    return last.to_square == move.to_square and previous.is_capture(last)


def _capped_cp(score: dict) -> int:
    if score["cp"] is None:
        return CP_CAP if score["win"] == 100 else -CP_CAP
    return max(-CP_CAP, min(CP_CAP, score["cp"]))


def _comment(label: str, white: bool, mates: bool, best_line: list[dict], before: dict, after: dict) -> str:
    if mates:
        return "Checkmate."
    if label == "forced":
        return "The only legal move."
    if label == "great":
        return "The only strong move here. Every alternative is much worse."
    if label == "best":
        return "Stockfish's first choice."

    sign = 1 if white else -1
    mate_before = (before["mate"] or 0) * sign
    mate_after = (after["mate"] or 0) * sign
    best = f"Best was {best_line[0]['san']}." if best_line else ""
    if mate_after < 0 and mate_before >= 0:
        what = f"Allows mate in {-mate_after}."
    elif mate_before > 0 and mate_after <= 0:
        what = f"Misses mate in {mate_before}."
    elif label in ("inaccuracy", "mistake", "blunder"):
        was, now = (standing(s["win"] if white else 100 - s["win"]) for s in (before, after))
        side = "White" if white else "Black"
        change = f"{side} goes from {was} to {now}" if was != now else f"{side} is still {now}, but gives up ground"
        what = f"{change} ({before['text']} to {after['text']})."
    elif label == "good":
        what = "A reasonable move, with a slightly better one available."
    else:
        what = "About as good as the top choice."
    return f"{what} {best}".strip()


# --- Accuracy ---------------------------------------------------------------

def move_accuracy(loss: float) -> float:
    if loss <= 0:
        return 100.0
    return max(0.0, min(100.0, 103.1668 * math.exp(-0.04354 * loss) - 3.1669 + 1))


def summarize(positions: list[dict], moves: list[dict]) -> dict:
    """Per-player accuracy, using Lichess's method.

    Moves in volatile stretches count more, and the harmonic mean keeps a few
    bad moves from being averaged away.
    """
    wins = [p["score"]["win"] for p in positions]
    size = min(max(2, min(8, len(moves) // 10)), len(wins))
    windows = [wins[:size]] * (size - 2) + [wins[i:i + size] for i in range(len(wins) - size + 1)]
    weights = [max(0.5, min(12.0, statistics.pstdev(w))) for w in windows]

    summary = {}
    for color in ("white", "black"):
        mine = [(m, w) for m, w in zip(moves, weights) if m["color"] == color]
        counts: dict[str, int] = {}
        for move, _ in mine:
            counts[move["label"]] = counts.get(move["label"], 0) + 1
        accuracy = acpl = None
        if mine:
            values = [m["accuracy"] for m, _ in mine]
            weighted = sum(m["accuracy"] * w for m, w in mine) / sum(w for _, w in mine)
            harmonic = len(values) / sum(1 / max(v, 0.01) for v in values)
            accuracy = round((weighted + harmonic) / 2, 1)
            acpl = round(sum(m["cpLoss"] for m, _ in mine) / len(mine))
        summary[color] = {"accuracy": accuracy, "acpl": acpl, "counts": counts}
    return summary


# --- Whole games ------------------------------------------------------------

def describe_moves(game: chess.pgn.Game) -> dict:
    """Everything about the game that is known before the engine runs."""
    board = game.board()
    start_fen, moves = board.fen(), []
    for node in game.mainline():
        moves.append({
            "san": board.san(node.move),
            "uci": node.move.uci(),
            "color": "white" if board.turn else "black",
            "number": board.fullmove_number,
            "clock": node.clock(),
        })
        board.push(node.move)
        moves[-1]["fen"] = board.fen()
    return {"startFen": start_fen, "moves": moves}


class AnalysisJob:
    """Analyzes one game with several single-threaded engines in parallel."""

    def __init__(self, game: chess.pgn.Game, engine_path: str, depth: int, workers: int | None = None):
        self.id = uuid.uuid4().hex
        self.depth = depth
        self.error: str | None = None
        self.summary: dict | None = None
        self.status = "running"
        self.info = describe_moves(game)
        self.events: list[dict] = []

        self._path = engine_path
        self._boards = [game.board()]
        self._played = list(game.mainline_moves())
        for move in self._played:
            board = self._boards[-1].copy()
            board.push(move)
            self._boards.append(board)
        self.positions: list[dict | None] = [None] * len(self._boards)
        self.moves: list[dict | None] = [None] * len(self._played)

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._next = 0
        count = workers or max(1, min(8, (os.cpu_count() or 2) // 2))
        self._threads = [
            threading.Thread(target=self._work, daemon=True) for _ in range(min(count, len(self._boards)))
        ]

    def start(self) -> "AnalysisJob":
        self._running = len(self._threads)
        for thread in self._threads:
            thread.start()
        return self

    def cancel(self) -> None:
        with self._lock:
            if self.status == "running":
                self.status = "cancelled"
        self._stop.set()

    def wait(self, timeout: float | None = None) -> None:
        for thread in self._threads:
            thread.join(timeout)

    def snapshot(self, since: int = 0) -> dict:
        with self._lock:
            return {
                "status": self.status,
                "error": self.error,
                "done": sum(p is not None for p in self.positions),
                "total": len(self.positions),
                "events": self.events[max(0, since):],
                "summary": self.summary,
            }

    def _work(self) -> None:
        try:
            with chess.engine.SimpleEngine.popen_uci(self._path, timeout=30) as engine:
                engine.configure({"Threads": 1, "Hash": 64})
                while not self._stop.is_set():
                    with self._lock:
                        index = self._next
                        self._next += 1
                    if index >= len(self._boards):
                        break
                    last = index == len(self._boards) - 1
                    self._record(index, evaluate(engine, self._boards[index], self.depth, last))
        except Exception as exc:  # Anything here must reach the user, not die with the thread.
            with self._lock:
                if self.status == "running":
                    self.status = "error"
                    self.error = f"Stockfish stopped working: {exc or type(exc).__name__}"
            self._stop.set()
        finally:
            with self._lock:
                self._running -= 1
                if self._running == 0 and self.status == "running":
                    self.summary = summarize(self.positions, self.moves)
                    self.status = "done"

    def _record(self, index: int, position: dict) -> None:
        with self._lock:
            self.positions[index] = position
            self.events.append({"type": "position", "index": index, **position})
            # A move can be judged once the positions on both sides of it are in.
            for m in (index - 1, index):
                if 0 <= m < len(self.moves) and self.positions[m] and self.positions[m + 1]:
                    verdict = judge_move(self._boards[m], self._played[m], self.positions[m], self.positions[m + 1])
                    self.moves[m] = {"color": self.info["moves"][m]["color"], **verdict}
                    self.events.append({"type": "move", "index": m, **self.moves[m]})
