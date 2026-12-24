# Chess analyzer

Review your chess games with Stockfish, in your browser, on your own computer. Pull games straight from
Chess.com or import a PGN file, and see which moves were good, which were bad, and why.

![The analyzer showing a mistake, the better move and the evaluation graph](docs/screenshot.jpg)

- **Every move rated and explained**, from great to blunder, with the reply that punishes it and the better move
- **Import by Chess.com username**, PGN file or pasted moves
- **Accuracy report** for both players and a graph of winning chances
- **Interactive board** with Stockfish's lines to step through
- **Annotated PGN export**, and a command-line version

Built with Python, plain JavaScript and Stockfish. The only Python dependency is
[python-chess](https://github.com/niklasf/python-chess).

## Start

Double-click `start.bat`, or run:

    python -m venv .venv
    .venv\Scripts\pip install -r requirements.txt
    .venv\Scripts\python app.py

Your browser opens the analyzer. Type your Chess.com username to list your games, newest first, and click
one. To find a particular game, pick its month and paste its link into the filter. This uses Chess.com's public API,
which needs no login. Only the username is sent, and a game that just finished can take a while to appear.

Or drop a `.pgn` file on the page, choose one, or paste the moves.
Files with many games show a list to pick from.

You need Python 3.11 or newer, and Stockfish: `winget install Stockfish.Stockfish`. If Stockfish is
somewhere unusual, set `STOCKFISH_PATH` or pass `--engine path\to\stockfish.exe`.

## Using it

| Key | Action |
| --- | --- |
| Left / Right | Previous / next move |
| Home / End | Start / end of the game |
| F | Flip the board |
| Esc | Leave an engine line |

- Each move comes with the reasons behind its rating, such as a fork, a piece left unguarded, or what the
  better move would have done. They are worked out from the board and Stockfish's lines.
- Click the graph to jump to a move, or a number in the report to go through those moves.
- Click a move in Stockfish's lines to play the line out on the board.
- **Export PGN** saves the game with evaluations, marks and better lines for other chess programs.

Standard depth suits most games. Quick can miss deeper tactics, and Deep takes several times longer.

## Command line

    .venv\Scripts\python analyze.py game.pgn --game 1 --depth deep -o analyzed.pgn

Add `--explain` to print the reasons for every move, not only the notable ones.

## How moves are rated

Evaluations become winning chances (0 to 100%), and a move is rated by how much it gives up:
5 points is an inaccuracy, 10 a mistake, 15 a blunder. These are Lichess's cut-offs, so losing a pawn
in an even game counts for more than losing one when already winning. "Great" means the only move
that keeps the game from slipping. Accuracy follows Lichess's published method, but the numbers
won't match Lichess or Chess.com exactly, since depth and engine version differ.

## How it works

| File | Job |
| --- | --- |
| `chess_analyzer/analysis.py` | Runs several Stockfish processes in parallel, one position each, then rates moves and computes accuracy |
| `chess_analyzer/explain.py` | Turns the board and engine lines into plain-language reasons: forks, pins, material, development |
| `chess_analyzer/pgn_io.py` | Reads and checks PGN files, and writes the annotated export |
| `chess_analyzer/chesscom.py` | Fetches games from Chess.com's public API |
| `chess_analyzer/server.py` | Local web server built on the standard library, streaming results to the page as they arrive |
| `chess_analyzer/static/` | The interface, with no framework or build step |

A claim such as "wins a pawn" is only shown when the position has settled and Stockfish's evaluation agrees,
so a gambit or a half-finished trade isn't reported as won material.

## Security

The server listens on this computer only and refuses requests from other websites. Input is validated and
size-limited, text from game files is cleaned before use, and a strict Content Security Policy blocks injected
scripts. It is not designed to be hosted on the public internet.

## Tests

    .venv\Scripts\python -m unittest discover tests

## License

[GPL-3.0-or-later](LICENSE), the license python-chess uses. The piece images come from python-chess.
Stockfish is a separate program, also under GPL-3.0, and isn't included here.
