"""Start the chess analyzer and open it in the browser: python app.py"""

from __future__ import annotations

import argparse
import webbrowser

from chess_analyzer.server import Server


def main() -> None:
    parser = argparse.ArgumentParser(description="Review chess games from PGN files with Stockfish.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--engine", help="path to the Stockfish program")
    parser.add_argument("--no-browser", action="store_true", help="don't open a browser window")
    args = parser.parse_args()

    try:
        server = Server(args.port, args.engine)
    except OSError:
        server = Server(0, args.engine)  # Port taken: let the system pick a free one.
    url = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"Chess analyzer is running at {url}\nPress Ctrl+C to stop.", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.state.stop()
        server.server_close()


if __name__ == "__main__":
    main()
