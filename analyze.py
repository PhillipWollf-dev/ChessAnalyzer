"""Analyze a PGN from the command line: python analyze.py game.pgn"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from chess_analyzer import pgn_io
from chess_analyzer.analysis import PRESETS, AnalysisJob, EngineNotFound, find_stockfish

MARKS = {"great": "!", "inaccuracy": "?!", "mistake": "?", "blunder": "??"}


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze a chess game from a PGN file with Stockfish.")
    parser.add_argument("pgn", type=Path)
    parser.add_argument("--game", type=int, default=1, help="which game in the file (default: 1)")
    parser.add_argument("--depth", default="standard", help="quick, standard, deep, or a number (default: standard)")
    parser.add_argument("--engine", help="path to the Stockfish program")
    parser.add_argument("--explain", action="store_true", help="explain every move, not only the notable ones")
    parser.add_argument("-o", "--output", type=Path, help="write an annotated PGN here")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    try:
        depth = PRESETS.get(args.depth) or int(args.depth)
        if not 1 <= depth <= 40:
            raise ValueError
    except ValueError:
        parser.error("--depth must be quick, standard, deep, or a number from 1 to 40")
    try:
        pgn = pgn_io.scan(pgn_io.decode(args.pgn.read_bytes()))
        game = pgn_io.load_game(pgn, args.game - 1)
        job = AnalysisJob(game, find_stockfish(args.engine), depth).start()
    except (OSError, pgn_io.PgnError, EngineNotFound) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if warning := pgn_io.problem(game):
        print(f"Warning: {warning}", file=sys.stderr)
    while (state := job.snapshot())["status"] == "running":
        if sys.stderr.isatty():
            print(f"\rAnalyzing position {state['done']}/{state['total']}", end="", file=sys.stderr, flush=True)
        time.sleep(0.2)
    if sys.stderr.isatty():
        print("\r" + " " * 40 + "\r", end="", file=sys.stderr)
    if state["status"] != "done":
        print(f"Error: {state['error']}", file=sys.stderr)
        return 1

    meta = pgn.games[args.game - 1]
    print(f"{meta['white']} vs {meta['black']}  {meta['result']}   (depth {depth})\n")
    for played, verdict, after in zip(job.info["moves"], job.moves, job.positions[1:]):
        number = f"{played['number']}{'.' if played['color'] == 'white' else '...'}"
        mark = MARKS.get(verdict["label"], "")
        note = f"  {verdict['comment']}" if mark else ""
        if mark or args.explain:
            note += "".join(f"\n{'':19}- {reason}" for reason in verdict["why"])
        print(f"{number:>6} {played['san'] + mark:<9} {after['score']['text']:>7}{note}")
    print()
    for color in ("white", "black"):
        side = state["summary"][color]
        if side["accuracy"] is None:
            continue
        counts = ", ".join(f"{side['counts'].get(k, 0)} {k}" for k in ("inaccuracy", "mistake", "blunder"))
        print(f"{meta[color]}: {side['accuracy']}% accuracy, {side['acpl']} average centipawn loss ({counts})")
    if args.output:
        args.output.write_text(pgn_io.annotated_pgn(pgn, args.game - 1, job.positions, job.moves), encoding="utf-8")
        print(f"\nAnnotated PGN written to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
