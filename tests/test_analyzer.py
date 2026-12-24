"""Run with: .venv\\Scripts\\python -m unittest discover tests"""

import http.client
import io
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import chess
import chess.pgn

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from chess_analyzer import chesscom, pgn_io
from chess_analyzer.analysis import (
    AnalysisJob, EngineNotFound, finished_score, find_stockfish, judge_move, summarize, win_percent,
)
from chess_analyzer.explain import _pins, _settle, explain
from chess_analyzer.server import Server

try:
    ENGINE = find_stockfish()
except EngineNotFound:
    ENGINE = None
needs_engine = unittest.skipUnless(ENGINE, "Stockfish is not installed")


def cp(value):
    return {"cp": value, "mate": None, "win": win_percent(value), "text": f"{value / 100:+.2f}"}


def mate(value):
    return {"cp": None, "mate": value, "win": 100.0 if value > 0 else 0.0, "text": f"#{value}"}


def position(*lines):
    return {"score": lines[0][1], "depth": 16,
            "lines": [{"score": s, "moves": [{"uci": u, "san": u, "fen": ""}]} for u, s in lines]}


def analyze(text, depth=10, index=0):
    pgn = pgn_io.scan(text)
    job = AnalysisJob(pgn_io.load_game(pgn, index), ENGINE, depth, workers=4).start()
    job.wait(60)
    return pgn, job


class PgnTests(unittest.TestCase):
    def test_sample_games_are_complete(self):
        pgn = pgn_io.scan(pgn_io.decode((ROOT / "sample_games.pgn").read_bytes()))
        self.assertEqual(len(pgn.games), 3)
        for i in range(3):
            game = pgn_io.load_game(pgn, i)
            self.assertEqual(game.errors, [])
            self.assertTrue(game.end().board().is_checkmate())

    def test_decodes_common_encodings_and_line_endings(self):
        self.assertEqual(pgn_io.decode("Jörg\r\n".encode("utf-8-sig")), "Jörg\n")
        self.assertEqual(pgn_io.decode("Jörg".encode("cp1252")), "Jörg")

    def test_moves_without_headers(self):
        self.assertEqual(pgn_io.scan("1. e4 e5 2. Nf3").games[0]["white"], "White")

    def test_rejects_unusable_input(self):
        for text in ("", "hello, not a game", '[Event "x"]\n\n*\n', '[Variant "Atomic"]\n\n1. e4 e5 *',
                     '[FEN "8/8/8/8/8/8/8/K7 w - - 0 1"]\n[SetUp "1"]\n\n1. Kb1 *', "1. e4 -- 2. d4 *"):
            with self.subTest(text), self.assertRaises(pgn_io.PgnError):
                pgn_io.scan(text)

    def test_hostile_headers_are_cleaned(self):
        text = f'[White "\x1b[31mred\u202eevil"]\n[Black "{"A" * 5000}"]\n[Result "<img src=x>"]\n\n1. e4 *'
        game = pgn_io.scan(text).games[0]
        self.assertEqual((game["white"], len(game["black"]), game["result"]), ("[31mredevil", 200, "*"))

    def test_absurdly_long_game_is_refused(self):
        text = " ".join(["1. Nf3 Nf6 2. Ng1 Ng8"] * 400)
        with self.assertRaisesRegex(pgn_io.PgnError, "too long"):
            pgn_io.scan(text)

    def test_illegal_move_keeps_what_came_before(self):
        game = pgn_io.load_game(pgn_io.scan("1. e4 e5 2. Ke5 Nc6 *"), 0)
        self.assertEqual(len(list(game.mainline_moves())), 2)
        self.assertIn("illegal move Ke5", pgn_io.problem(game))


class ChessComTests(unittest.TestCase):
    """Uses canned answers, so the tests work offline."""

    @staticmethod
    def game(white, end, rules="chess", moves="1. e4 {[%clk 0:03:00]} 1... e5 {[%clk 0:02:59.1]} 1-0"):
        link = "https://www.chess.com/openings/Pirc-Defense-Main-Line-6...Na6-7.O-O"
        return {"url": f"https://www.chess.com/game/live/{end}", "end_time": end, "rules": rules, "rated": True,
                "time_class": "blitz",
                "pgn": f'[Event "Live Chess"]\n[White "{white}"]\n[Black "me"]\n[ECOUrl "{link}"]\n\n{moves}\n'}

    def test_usernames(self):
        for text in ("Hikaru", " @hikaru ", "https://www.chess.com/member/hikaru?x=1"):
            self.assertEqual(chesscom.clean_username(text), "hikaru")
        for text in ("", "two words", "../x", "chess.com/" * 20000, "https://www.chess.com/game/live/123456"):
            with self.subTest(text), self.assertRaises(chesscom.ChessComError):
                chesscom.clean_username(text)

    def test_month_is_newest_first_and_each_game_loads(self):
        games = [self.game("old", 10001), self.game("odd", 10002, "bughouse"),
                 self.game("aborted", 10003, moves="1-0"), self.game("new", 10004)]
        with mock.patch.object(chesscom, "_get", return_value={"games": games}):
            pgn = chesscom.month_games("me", "2026/12")
        self.assertEqual([g["white"] for g in pgn.games], ["new", "aborted", "old"])
        self.assertEqual((pgn.games[0]["opening"], pgn.games[0]["event"]), ("Pirc Defense Main Line", "Blitz"))
        self.assertEqual(pgn_io.load_game(pgn, 0).headers["White"], "new")
        self.assertEqual(pgn_io.load_game(pgn, 2).headers["White"], "old")
        with self.assertRaises(pgn_io.PgnError):
            pgn_io.load_game(pgn, 1)

    def test_opening_names(self):
        for slug, name in (("Pirc-Defense-Main-Line-6...Na6-7.O-O", "Pirc Defense Main Line"),
                           ("Modern-Defense-with-1-e4...2.d4", "Modern Defense with 1 e4"), ("", "")):
            self.assertEqual(pgn_io._opening_from_link(f"https://www.chess.com/openings/{slug}" if slug else None), name)

    def test_months_are_newest_first(self):
        archives = {"archives": [f"{chesscom.API}/me/games/2026/{m}" for m in ("11", "12")]}
        with mock.patch.object(chesscom, "_get", return_value=archives):
            self.assertEqual(chesscom.list_months("me"), ["2026/12", "2026/11"])

    def test_bad_months_are_refused(self):
        for month in ("2026/13", "2026/12/../..", "\u0662\u0660\u0662\u0666/12"):
            with self.subTest(month), self.assertRaisesRegex(chesscom.ChessComError, "month"):
                chesscom.month_games("me", month)

    def test_offline_gets_a_readable_error(self):
        with mock.patch.object(chesscom._opener, "open", side_effect=OSError("no network")):
            with self.assertRaisesRegex(chesscom.ChessComError, "internet connection"):
                chesscom.list_months("me")


class JudgeTests(unittest.TestCase):
    e4, start = chess.Move.from_uci("e2e4"), chess.Board()

    def label(self, before, after, best="d2d4"):
        return judge_move(self.start, self.e4, position((best, cp(before))), position(("e7e5", cp(after))))["label"]

    def test_cutoffs(self):
        self.assertEqual(self.label(0, 0), "excellent")
        self.assertEqual(self.label(0, -30), "good")
        self.assertEqual(self.label(0, -70), "inaccuracy")
        self.assertEqual(self.label(0, -130), "mistake")
        self.assertEqual(self.label(0, -200), "blunder")
        self.assertEqual(self.label(0, -200, best="e2e4"), "best")

    def test_same_swing_matters_less_when_already_winning(self):
        self.assertEqual(self.label(1000, 800), "good")

    def test_black_is_judged_from_blacks_side(self):
        board = chess.Board()
        board.push(self.e4)
        move = chess.Move.from_uci("f7f6")
        worse = judge_move(board, move, position(("e7e5", cp(0))), position(("d2d4", cp(200))))
        better = judge_move(board, move, position(("e7e5", cp(0))), position(("d2d4", cp(-200))))
        self.assertEqual((worse["label"], better["label"]), ("blunder", "excellent"))

    def test_mate_comments(self):
        allows = judge_move(self.start, self.e4, position(("d2d4", cp(0))), position(("e7e5", mate(-2))))
        misses = judge_move(self.start, self.e4, position(("d2d4", mate(3))), position(("e7e5", cp(100))))
        self.assertIn("Allows mate in 2", allows["comment"])
        self.assertIn("Misses mate in 3", misses["comment"])

    def test_great_needs_a_costly_alternative(self):
        after = position(("e7e5", cp(200)))
        only = position(("e2e4", cp(200)), ("d2d4", cp(0)))
        easy = position(("e2e4", cp(900)), ("d2d4", cp(400)))
        self.assertEqual(judge_move(self.start, self.e4, only, after)["label"], "great")
        self.assertEqual(judge_move(self.start, self.e4, easy, after)["label"], "best")

    def test_finished_positions(self):
        self.assertEqual(finished_score(chess.Board("7k/5KQ1/8/8/8/8/8/8 b - - 0 1"), True)["win"], 100)
        self.assertEqual(finished_score(chess.Board("7k/5Q2/6K1/8/8/8/8/8 b - - 0 1"), True)["cp"], 0)
        self.assertIsNone(finished_score(chess.Board(), True))

    def test_summary_of_one_move_game(self):
        move = {"color": "white", **judge_move(self.start, self.e4, position(("e2e4", cp(0))), position(("e7e5", cp(0))))}
        result = summarize([position(("e2e4", cp(0))), position(("e7e5", cp(0)))], [move])
        self.assertEqual(result["white"]["accuracy"], 100)
        self.assertIsNone(result["black"]["accuracy"])


class ExplainTests(unittest.TestCase):
    """Positions are set up by hand, so each claim can be checked by eye."""

    def why(self, fen, played, label, best, replies, before=0, after=0):
        board = chess.Board(fen)
        self.assertTrue(board.is_valid(), fen)
        def pos(score, moves):
            steps = [{"uci": u, "san": u, "fen": ""} for u in moves.split()]
            return {"score": score if isinstance(score, dict) else cp(score), "depth": 16,
                    "lines": [{"score": score, "moves": steps}] if steps else []}
        return " ".join(explain(board, chess.Move.from_uci(played), label, pos(before, best), pos(after, replies)))

    def test_piece_left_unguarded(self):
        # The knight on c3 guards e4 and walks away from it.
        text = self.why("4k3/8/5n2/8/4N3/2N5/8/4K3 w - - 0 20", "c3a4", "blunder", "e4f6", "f6e4 e1e2", 300, 0)
        self.assertIn("Black wins a knight: 20... Nxe4.", text)
        self.assertIn("The knight had been guarding the knight on e4.", text)

    def test_fork(self):
        text = self.why("r3k3/8/8/1N6/8/8/8/4K3 w - - 0 30", "b5c7", "best", "b5c7", "e8d7 c7a8", 300, 300)
        self.assertIn("Forks the king and the rook on a8", text)
        self.assertIn("Wins a rook", text)

    def test_attackable_piece_does_not_fork(self):
        text = self.why("r2qk3/8/8/1N6/8/8/8/4K3 w - - 0 30", "b5c7", "excellent", "e1e2", "d8c7", 0, 0)
        self.assertNotIn("Forks", text)

    def test_pin_is_only_new_once(self):
        board = chess.Board("4k3/8/2n5/8/8/8/8/4KB2 w - - 0 20")
        self.assertEqual(_pins(board, chess.F1), [])
        self.assertIn("Pins the knight on c6 to the king", self.why(board.fen(), "f1b5", "best", "f1b5", "e8d7"))
        again = self.why("4k3/8/2n5/1B6/8/8/8/4K3 w - - 0 20", "b5a4", "best", "b5a4", "e8d7")
        self.assertNotIn("Pins", again)

    def test_even_trade_is_not_winning_or_losing(self):
        fen = "4k3/3p4/2n5/8/3N4/8/8/4K3 w - - 0 20"
        self.assertIn("Trades knights", self.why(fen, "d4c6", "best", "d4c6", "d7c6"))
        bad = self.why(fen, "d4c6", "mistake", "e1e2", "d7c6 e1e2", 0, -150)
        self.assertNotIn("can't take back", bad)
        self.assertNotIn("wins", bad)

    def test_gambit_is_not_winning_a_pawn(self):
        # A pawn up on the board, but the evaluation says it isn't an edge.
        board = chess.Board("4k3/8/8/3p4/4P3/8/8/4K3 w - - 0 20")
        line = [chess.Move.from_uci("e4d5"), chess.Move.from_uci("e8e7")]
        self.assertEqual(_settle(board, line, cp(100)).net, 1)
        self.assertEqual(_settle(board, line, cp(10)).net, 0)

    def test_material_is_not_counted_mid_trade(self):
        board = chess.Board("4k3/3p4/2n5/8/3N4/8/8/4K3 w - - 0 20")
        self.assertEqual(_settle(board, [chess.Move.from_uci("d4c6")]).net, 0)

    def test_every_sample_move_gets_a_reason(self):
        """Shape check with no engine lines, so nothing may crash on sparse data."""
        pgn = pgn_io.scan(pgn_io.decode((ROOT / "sample_games.pgn").read_bytes()))
        for i in range(3):
            game = pgn_io.load_game(pgn, i)
            board = game.board()
            for move in game.mainline_moves():
                for label in ("best", "good", "excellent", "blunder", "forced", "great"):
                    bare = {"score": cp(0), "depth": 1, "lines": []}
                    for reason in explain(board, move, label, bare, bare):
                        self.assertRegex(reason, r"^[A-Z].*\.$")
                board.push(move)


@needs_engine
class EngineTests(unittest.TestCase):
    def test_fools_mate(self):
        _, job = analyze("1. f3 e5 2. g4 Qh4# 0-1")
        self.assertEqual(job.status, "done", job.error)
        self.assertEqual(job.moves[2]["label"], "blunder")
        self.assertIn("Allows mate in 1", job.moves[2]["comment"])
        self.assertEqual(job.moves[2]["why"][0], "Black has 2... Qh4#, which is checkmate.")
        self.assertTrue(all(1 <= len(m["why"]) <= 3 for m in job.moves))
        self.assertEqual(job.moves[3]["comment"], "Checkmate.")
        self.assertEqual(job.positions[-1]["score"]["text"], "0-1")

    def test_results_do_not_depend_on_scheduling(self):
        text = "1. e4 e5 2. Nf3 d6 3. d4 Bg4 4. dxe5 Bxf3 5. Qxf3 dxe5 6. Bc4 Nf6 *"
        first, second = analyze(text)[1], analyze(text)[1]
        self.assertEqual(first.positions, second.positions)

    def test_single_move_black_start_chess960_and_repetition(self):
        for text in (
            "1. e4 *",
            '[SetUp "1"]\n[FEN "4k3/8/8/8/8/8/r7/4K2R b - - 0 1"]\n\n1... Ra7 2. Ke2 *',
            '[Variant "Chess960"]\n[SetUp "1"]\n[FEN "1r2k1r1/pppppppp/8/8/8/8/PPPPPPPP/1R2K1R1 w GBgb - 0 1"]\n\n1. O-O O-O-O *',
            "1. Nf3 Nf6 2. Ng1 Ng8 3. Nf3 Nf6 4. Ng1 Ng8 1/2-1/2",
        ):
            with self.subTest(text):
                pgn, job = analyze(text, depth=6)
                self.assertEqual(pgn_io.load_game(pgn, 0).errors, [])
                self.assertEqual(job.status, "done", job.error)
        self.assertEqual(job.positions[-1]["score"]["text"], "0.00")

    def test_export_can_be_read_back_and_keeps_comments(self):
        pgn, job = analyze("1. f3 {my note [%clk 0:01:00]} e5 2. g4 Qh4# 0-1")
        text = pgn_io.annotated_pgn(pgn, 0, job.positions, job.moves)
        game = chess.pgn.read_game(io.StringIO(text))
        nodes = list(game.mainline())
        self.assertEqual(game.errors, [])
        self.assertEqual([n.san() for n in nodes], ["f3", "e5", "g4", "Qh4#"])
        self.assertIn("my note", " ".join(nodes[0].comments))
        self.assertEqual(nodes[0].clock(), 60)
        self.assertIn(4, nodes[2].nags)
        self.assertIsNotNone(nodes[0].eval())
        self.assertIn("which is checkmate", " ".join(nodes[2].comments))
        self.assertGreater(len(nodes[1].variations), 1)

    def test_broken_engine_is_reported(self):
        game = pgn_io.load_game(pgn_io.scan("1. e4 *"), 0)
        job = AnalysisJob(game, str(ROOT / "README.md"), 6).start()
        job.wait(40)
        self.assertEqual(job.status, "error")
        self.assertIn("Stockfish", job.error)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.server = Server(0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.state.stop()
        self.server.shutdown()
        self.server.server_close()

    def call(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, data

    def test_rejects_other_sites(self):
        self.assertEqual(self.call("GET", "/api/status", Host="evil.example")[0], 403)
        self.assertEqual(self.call("POST", "/api/import", b"1. e4", Origin="http://evil.example")[0], 403)

    def test_security_headers(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        connection.request("GET", "/")
        response = connection.getresponse()
        page = response.read().decode()
        connection.close()
        policy = response.getheader("Content-Security-Policy")
        self.assertIn("default-src 'none'", policy)
        self.assertNotIn("unsafe", policy)
        self.assertEqual(response.getheader("X-Frame-Options"), "DENY")
        self.assertNotIn("Python", response.getheader("Server"))
        self.assertNotRegex(page, r"<script>| on[a-z]+=| style=")

    def test_hostile_requests_get_an_error_not_a_crash(self):
        file_id = json.loads(self.call("POST", "/api/import", b"1. e4 e5 *")[1])["fileId"]
        good = {"fileId": file_id, "index": 0, "preset": "quick"}
        for change in ({"fileId": [1]}, {"index": float("inf")}, {"index": "0"}, {"index": True}, {"preset": {}},
                       {"preset": "quick\nquit"}):
            with self.subTest(change):
                self.assertEqual(self.call("POST", "/api/analyze", json.dumps({**good, **change}))[0], 400)
        for body in (b"[" * 60000, b"null", b"\xff"):
            self.assertEqual(self.call("POST", "/api/analyze", body)[0], 400)
        self.assertEqual(self.call("POST", "/api/analyze", b" " * 70000)[0], 413)
        self.assertEqual(self.call("POST", "/api/import", None, **{"Content-Length": b"\xb2"})[0], 400)

    def test_unexpected_errors_do_not_leak_details(self):
        with mock.patch.object(pgn_io, "scan", side_effect=KeyError("C:/secret/path")), mock.patch("sys.stderr"):
            status, data = self.call("POST", "/api/import", b"1. e4")
        self.assertEqual(status, 500)
        self.assertNotIn(b"secret", data)

    def test_serves_only_known_files(self):
        self.assertEqual(self.call("GET", "/")[0], 200)
        self.assertEqual(self.call("GET", "/pieces/wK.svg")[0], 200)
        self.assertEqual(self.call("GET", "/../server.py")[0], 404)

    def test_bad_requests_get_a_readable_error(self):
        for path, body in (("/api/import", b"nonsense"), ("/api/analyze", b"{}"), ("/api/analyze", b"[]"),
                           ("/api/chesscom", b"[]"), ("/api/chesscom", b'{"username": "no good"}')):
            status, data = self.call("POST", path, body)
            self.assertEqual(status, 400)
            self.assertTrue(json.loads(data)["error"])

    @needs_engine
    def test_import_analyze_export_and_replace(self):
        imported = json.loads(self.call("POST", "/api/sample")[1])
        ask = lambda i, preset: json.loads(self.call("POST", "/api/analyze", json.dumps(
            {"fileId": imported["fileId"], "index": i, "preset": preset}))[1])
        slow = ask(2, "deep")
        quick = ask(0, "quick")
        self.assertEqual(json.loads(self.call("GET", f"/api/jobs/{slow['jobId']}")[1])["status"], "cancelled")
        deadline = time.time() + 60
        while (state := json.loads(self.call("GET", f"/api/jobs/{quick['jobId']}")[1]))["status"] == "running":
            self.assertLess(time.time(), deadline)
            time.sleep(0.2)
        self.assertEqual(state["status"], "done")
        self.assertEqual(sum(e["type"] == "move" for e in state["events"]), 33)
        self.assertIn(b"%eval", self.call("GET", f"/api/jobs/{quick['jobId']}/pgn")[1])


if __name__ == "__main__":
    unittest.main()
