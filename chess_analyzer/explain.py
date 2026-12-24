"""Plain-language reasons why a move was good, bad or neutral.

Every sentence is a fact read off the board or off Stockfish's own lines.
When no rule applies, the text shows the engine's line rather than guessing.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

import chess

VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 100}
CENTER = (chess.D4, chess.E4, chess.D5, chess.E5)
HORIZON = 8  # Plies of a line to trust when counting material.
MAX_REASONS = 3
BAD = ("inaccuracy", "mistake", "blunder")
SLIDERS = (chess.BISHOP, chess.ROOK, chess.QUEEN)


def explain(board: chess.Board, move: chess.Move, label: str, before: dict, after: dict) -> list[str]:
    """Up to three sentences about `move`, played on `board`."""
    best = _moves(board, before)
    following = board.copy()
    following.push(move)
    replies = _moves(following, after)
    if following.is_checkmate():
        king = chess.square_name(following.king(following.turn))
        return [f"The king on {king} is in check and has no way out."]
    if label in BAD:
        reasons = _why_bad(board, move, following, best, replies, before["score"], after["score"])
    else:
        reasons = _why_fine(board, move, label, following, best, replies, before, after["score"])
    return reasons[:MAX_REASONS]


def standing(win: float) -> str:
    """Describe winning chances (0-100) from the player's own side."""
    for limit, text in ((15, "losing"), (35, "clearly worse"), (45, "slightly worse"), (55, "about equal"),
                        (65, "slightly better"), (85, "clearly better")):
        if win < limit:
            return text
    return "winning"


# --- Bad moves --------------------------------------------------------------

def _why_bad(board, move, following, best, replies, before, after) -> list[str]:
    us, them = _side(board.turn), _side(not board.turn)
    mate_before, mate_after = _mate(before, board.turn), _mate(after, board.turn)
    reasons = []
    best_san = board.san(best[0]) if best else ""
    best_explained = False

    if mate_after < 0 <= mate_before and replies:
        if mate_after == -1:
            reasons.append(f"{them} has {following.variation_san(replies[:1])}, which is checkmate.")
        else:
            reasons.append(f"{them} can force mate: {following.variation_san(replies[:-2 * mate_after - 1])}.")
    elif mate_before > 0 >= mate_after and best:
        reasons.append(f"There was a forced mate: {board.variation_san(best[:2 * mate_before - 1])}.")
        best_explained = True

    played, ideal = _settle(board, [move, *replies], after), _settle(board, best, before)
    lost_material = False
    if not reasons:
        if played.net < 0 <= ideal.net:
            reasons.append(f"{them} wins {_deal(played.lost, played.won)}: "
                           f"{following.variation_san(replies[:played.plies - 1])}.")
            lost_material = True
        elif ideal.net > 0 and ideal.net > played.net:
            reasons.append(f"{best_san} would have won {_deal(ideal.won, ideal.lost)}: "
                           f"{board.variation_san(best[:ideal.plies])}.")
            best_explained = True

    if replies and mate_after >= 0:
        reasons += _punishment(board, move, following, replies, after, lost_material)

    reasons += [_sentence(d) for d in _drawbacks(board, move, following)]
    if best and not best_explained:
        if merits := _merits(board, best[0], best, before, skip=("gives check",)):
            better = f"{best_san} was better: it {merits[0]}."
            # Always leave room for what should have been played instead.
            reasons = reasons[:MAX_REASONS - 1] + [better]
    if not reasons and replies and best:
        reasons.append(f"The trouble is in the follow-up: after {following.variation_san(replies[:3])}, "
                       f"{us} is worse off than after {best_san}.")
    return reasons


def _punishment(board, move, following, replies, after, lost_material) -> list[str]:
    """What the opponent's best reply exploits."""
    us, them = _side(board.turn), _side(not board.turn)
    reply, san, square = replies[0], following.san(replies[0]), replies[0].to_square
    taken = _captured(following, reply)
    if taken and square == move.to_square and VALUE[_captured(board, move) or chess.PAWN] >= VALUE[taken]:
        if board.is_capture(move):
            return []  # Just the second half of a trade.
    answered = following.copy()
    answered.push(reply)
    if taken and not any(answered.is_capture(m) and m.to_square == square for m in answered.legal_moves):
        name = f"{chess.piece_name(taken)} on {chess.square_name(square)}"
        guard = chess.piece_name(board.piece_type_at(move.from_square))
        left = (square != move.to_square and move.from_square in board.attackers(board.turn, square)
                and move.to_square not in following.attackers(board.turn, square))
        if lost_material:
            return [f"The {guard} had been guarding the {name}."] if left else []
        return [f"{san} takes the {name}, and {us} can't take back."
                + (f" The {guard} had been guarding it." if left else "")]
    dull = ("moves the", "takes back", "steps out", "blocks the", "removes the", "gives check")
    merits = _merits(following, reply, replies, after, skip=dull, material=not lost_material)
    if not merits:
        return []
    # A threat alone can look harmless, so show where it leads.
    line = "" if "(" in merits[0] or len(replies) < 3 else f" ({following.variation_san(replies[:5])})"
    return [f"{them}'s best reply, {san}, {merits[0]}{line}."]


def _drawbacks(board, move, following) -> list[str]:
    us, piece = board.turn, board.piece_at(move.from_square)
    found = []
    if board.has_castling_rights(us) and not following.has_castling_rights(us) and not board.is_castling(move):
        found.append("gives up the right to castle")
    if piece.piece_type == chess.PAWN:
        file = chess.square_file(move.to_square)
        if file != chess.square_file(move.from_square) and _pawns_on_file(following, us, file) > 1:
            found.append(f"leaves doubled pawns on the {chess.FILE_NAMES[file]}-file")
        king = board.king(us)
        near_home = chess.square_rank(king) in ((0, 1) if us else (6, 7))
        if (near_home and board.queens and file not in (3, 4)
                and abs(chess.square_file(king) - chess.square_file(move.from_square)) <= 1):
            found.append("loosens the pawns around the king")
    elif (piece.piece_type != chess.KING and board.fullmove_number <= 10 and not board.is_capture(move)
            and any(m.to_square == move.from_square for m in board.move_stack[-2::-2])
            and len(_undeveloped(following, us)) >= 2):
        found.append(f"moves the same {chess.piece_name(piece.piece_type)} again while other pieces are undeveloped")
    return found


# --- Good and neutral moves -------------------------------------------------

def _why_fine(board, move, label, following, best, replies, before, after) -> list[str]:
    us = _side(board.turn)
    mate_before, mate_after = _mate(before["score"], board.turn), _mate(after, board.turn)
    reasons = []
    if label == "forced" and board.is_check():
        reasons.append("The king was in check, and this was the only way out.")
    if mate_after > 0:
        # `after` counts from the opponent's turn, so this many replies remain.
        line = [move, *replies][:2 * mate_after + 1]
        reasons.append(f"Forces mate: {board.variation_san(line)}.")
        return reasons
    if mate_before < 0 and mate_after < 0:
        reasons.append(f"{us} is being mated by force, and no move prevents it.")
        return reasons
    if mate_after < 0:
        tail = "." if label == "forced" else ", but the game was already lost."
        reasons.append(f"Allows mate in {-mate_after}{tail}")
        return reasons
    if label == "great" and len(before["lines"]) > 1:
        second = before["lines"][1]
        reasons.append(f"The next best move, {second['moves'][0]['san']}, would leave {us} "
                       f"{standing(_chances(second['score'], board.turn))} ({second['score']['text']} "
                       f"instead of {before['score']['text']}).")

    ahead = _chances(after, board.turn)
    # A forced reply to check has already been explained above.
    skip = ("steps out", "blocks the", "removes the") if reasons and label == "forced" else ()
    merits = _merits(board, move, [move, *replies], after, skip=skip)
    reasons += [_sentence(m) for m in merits[:2]]
    if label in ("good", "excellent") and best and best[0] != move:
        best_san, best_merits = board.san(best[0]), _merits(board, best[0], best, before["score"], skip=("gives check",))
        if label == "good":
            tail = f": it {best_merits[0]}" if best_merits and best_merits[0] not in merits else ""
            reasons.append(f"{best_san} was a little stronger ({before['score']['text']} "
                           f"instead of {after['text']}){tail}.")
        elif not merits:
            reasons.append(f"A quiet move. {best_san} was about as good.")
    if not reasons:
        reasons.append(f"A quiet move that keeps {us} {standing(ahead)} ({after['text']}).")
    return reasons


def _merits(board, move, line, score: dict, skip: tuple[str, ...] = (), material: bool = True) -> list[str]:
    """What a move accomplishes, most important first, as phrases like 'attacks the queen on c5'.

    `line` starts with the move and `score` is the evaluation it leads to.
    """
    return [m for m in _all_merits(board, move, line, score, material) if not m.startswith(skip or ("\0",))]


def _all_merits(board, move, line, score, material) -> list[str]:
    us, them = board.turn, not board.turn
    piece = board.piece_at(move.from_square)
    kind, name = piece.piece_type, chess.piece_name(piece.piece_type)
    after = board.copy()
    after.push(move)
    if board.is_castling(move):
        return ["brings the king to safety and the rook into play"]
    to, where = move.to_square, chess.square_name(move.to_square)
    found = []

    if move.promotion:
        found.append(f"promotes to a {chess.piece_name(move.promotion)}")

    # Material
    taken = _captured(board, move)
    result = _settle(board, line, score)
    ahead = _chances(score, us)
    behind = _balance(board, us)
    wins = "wins back" if behind < 0 and behind + result.net <= 0 else "wins"
    gain = f"{wins} {_deal(result.won, result.lost)}" if material and result.net > 0 else ""
    if gain and (not taken or result.plies > 2):
        gain += f" ({board.variation_san(line[:result.plies])})"
    if taken:
        target = f"the {chess.piece_name(taken)} on {where}"
        last = board.peek() if board.move_stack else None
        retaken = len(line) > 1 and after.is_capture(line[1]) and line[1].to_square == to
        if last and last.to_square == to and _was_capture(board):
            found.append(f"takes back on {where}")
        elif gain:
            found.append(gain)
        elif retaken and VALUE[taken] == VALUE[kind]:
            swap = f"trades {name}s" if taken == kind else f"trades the {name} for a {chess.piece_name(taken)}"
            if ahead >= 75 and taken != chess.PAWN:
                swap += " while ahead, which makes the win simpler"
            found.append(swap)
        else:
            found.append(f"takes {target}")
    elif gain and not move.promotion:
        found.append(gain)
    if len(line) > 1 and after.is_capture(line[1]) and line[1].to_square == to and not board.is_check():
        raw = _settle(board, line)
        if raw.net <= -2 and ahead >= 50:
            found.append(f"gives up {_deal(raw.lost, raw.won)}, and the position is worth it")
        elif not taken and kind != chess.PAWN and after.piece_type_at(line[1].from_square) == kind and raw.net == 0:
            found.append(f"offers to trade {name}s")

    # Getting out of trouble
    if board.is_check():
        if kind == chess.KING:
            found.append("steps out of check")
        elif not taken:
            found.append("blocks the check")
        else:
            found.append("removes the checking piece")
    elif kind not in (chess.KING, chess.PAWN) and not taken:
        attacker = _threat_to(board, move.from_square)
        if attacker is not None and _threat_to(after, to) is None:
            found.append(f"moves the {name} away from the attack by the {_at(board, attacker)}")

    # Threats
    found += _threats(board, move, after)
    for square in after.attacks(to):
        friend = after.piece_at(square)
        if (friend and friend.color == us and friend.piece_type != chess.KING and square != to
                and board.piece_at(square) == friend and board.attackers(them, square)
                and not board.attackers(us, square) and after.attackers(them, square)):
            found.append(f"protects the {_at(after, square)}")
            break

    # Position
    opening = board.fullmove_number <= 12
    if kind in (chess.KNIGHT, chess.BISHOP) and opening and move.from_square in _undeveloped(board, us):
        covered = [chess.square_name(s) for s in CENTER if s in after.attacks(to)]
        found.append(f"develops the {name}" + (f" and covers {_join(covered)}" if covered else ""))
    elif kind == chess.PAWN:
        if _is_passed(after, to, us):
            found.append("pushes a passed pawn" if not taken else "creates a passed pawn")
        if opening and to in CENTER and not taken:
            found.append("takes space in the center")
        elif opening and not taken and any(s in CENTER for s in after.attacks(to)):
            found.append("fights for the center")
        if opening:
            for square in _undeveloped(board, us):
                if (board.piece_type_at(square) == chess.BISHOP and not _free_squares(board, square, us)
                        and _free_squares(after, square, us)):
                    found.append(f"opens a path for the bishop on {chess.square_name(square)}")
                    break
    elif kind == chess.ROOK:
        file = chess.square_file(to)
        if file != chess.square_file(move.from_square) and not _pawns_on_file(after, us, file):
            state = "half-open" if _pawns_on_file(after, them, file) else "open"
            found.append(f"puts the rook on the {state} {chess.FILE_NAMES[file]}-file")
    elif kind == chess.KING and not board.is_check() and _is_endgame(board):
        if min(chess.square_distance(to, c) for c in CENTER) < min(
                chess.square_distance(move.from_square, c) for c in CENTER):
            found.append("brings the king toward the center, where it helps in the endgame")

    if not found and after.is_check():
        found.append("gives check")
    return found


def _threats(board, move, after) -> list[str]:
    us, to = board.turn, move.to_square
    kind = after.piece_type_at(to)
    old = board.attacks(move.from_square)
    found = []
    if after.is_check() and to not in after.checkers():
        found.append("gives a discovered check")

    targets = []
    for square in after.attacks(to):
        enemy = after.piece_at(square)
        if not enemy or enemy.color == us:
            continue
        loose = not after.attackers(not us, square)
        if enemy.piece_type == chess.KING or VALUE[enemy.piece_type] > VALUE[kind] or (
                loose and enemy.piece_type != chess.PAWN):
            targets.append((square, enemy.piece_type, square not in old))
    targets.sort(key=lambda t: -VALUE[t[1]])
    if any(new for _, _, new in targets):
        names = ["the king" if k == chess.KING else f"the {_at(after, s)}" for s, k, _ in targets]
        if len(targets) > 1:
            verb = "forks" if _threat_to(after, to) is None else "attacks"
            found.append(f"{verb} {_join(names)}")
        elif targets[0][1] != chess.KING:
            found.append(f"attacks {names[0]}")

    already = {front for front, _ in _pins(board, move.from_square)}
    for front, back in _pins(after, to):
        if front not in already:
            rear = "king" if after.piece_type_at(back) == chess.KING else _at(after, back)
            found.append(f"pins the {_at(after, front)} to the {rear}")
    return found


def _pins(board, square) -> list[tuple[int, int]]:
    """(pinned square, square behind it) for each pin made by the piece on `square`."""
    kind, us = board.piece_type_at(square), board.color_at(square)
    found = []
    if kind in SLIDERS:
        for front in board.attacks(square):
            shield = board.piece_at(front)
            if not shield or shield.color == us or shield.piece_type in (chess.PAWN, chess.KING):
                continue
            through = board.copy(stack=False)
            through.remove_piece_at(front)
            for back in through.attacks(square):
                behind = board.piece_at(back)
                if (behind and behind.color != us and front in chess.SquareSet(chess.between(square, back))
                        and VALUE[behind.piece_type] > max(VALUE[shield.piece_type], VALUE[kind])):
                    found.append((front, back))
    return found


# --- Material ---------------------------------------------------------------

@dataclass
class Outcome:
    """Material change over a line, from the side to move's view."""
    net: int = 0
    won: Counter = field(default_factory=Counter)
    lost: Counter = field(default_factory=Counter)
    plies: int = 0


def _settle(board: chess.Board, line: list[chess.Move], score: dict | None = None) -> Outcome:
    """Count material where the line has calmed down, not halfway through a trade.

    With a `score`, a change the evaluation doesn't back up counts as no change:
    a gambit pawn that gets won back isn't "winning a pawn".
    """
    us = board.turn
    start = {color: _count(board, color) for color in chess.COLORS}
    position, result = board.copy(stack=False), Outcome()
    for i, move in enumerate(line[:HORIZON]):
        position.push(move)
        if i + 1 < len(line):
            calm = not position.is_capture(line[i + 1]) and not line[i + 1].promotion
        else:
            calm = not any(position.is_capture(m) and _threat_to(position, m.to_square) is not None
                           for m in position.legal_moves if not position.is_en_passant(m))
        if not calm:
            continue
        # Promotions make a count go up, which is a gain for that side.
        ours, theirs = _count(position, us), _count(position, not us)
        won = (start[not us] - theirs) + (ours - start[us])
        lost = (start[us] - ours) + (theirs - start[not us])
        won, lost = _cancel(won, lost)
        if (won, lost) != (result.won, result.lost):
            net = sum(VALUE[k] * n for k, n in won.items()) - sum(VALUE[k] * n for k, n in lost.items())
            result = Outcome(net, won, lost, i + 1)
    if score is not None and result.net:
        winner = us if result.net > 0 else not us
        lead = _balance(board, winner) + abs(result.net)
        pawns = 99 if score["cp"] is None else abs(score["cp"]) / 100
        if _chances(score, winner) < 50:
            pawns = -pawns
        if lead > 0 and pawns < lead / 2:
            return Outcome()
    return result


def _balance(board, color) -> int:
    ours, theirs = _count(board, color), _count(board, not color)
    return sum(VALUE[k] * (ours[k] - theirs[k]) for k in ours)


def _count(board, color) -> Counter:
    return Counter({k: len(board.pieces(k, color)) for k in (1, 2, 3, 4, 5)})


def _cancel(won: Counter, lost: Counter) -> tuple[Counter, Counter]:
    """Remove even trades, treating a bishop and a knight as equal."""
    common = won & lost
    won, lost = won - common, lost - common
    for a, b in ((chess.KNIGHT, chess.BISHOP), (chess.BISHOP, chess.KNIGHT)):
        swapped = min(won[a], lost[b])
        won, lost = won - Counter({a: swapped}), lost - Counter({b: swapped})
    return won, lost


def _deal(got: Counter, gave: Counter) -> str:
    minor = (Counter({chess.KNIGHT: 1}), Counter({chess.BISHOP: 1}))
    if got == Counter({chess.ROOK: 1}) and gave in minor:
        return f"the exchange (a rook for {_pieces(gave)})"
    return _pieces(got) + (f" for {_pieces(gave)}" if gave else "")


def _pieces(counter: Counter) -> str:
    words = {1: "a", 2: "two", 3: "three", 4: "four"}
    return _join([f"{words.get(n, n)} {chess.piece_name(kind)}{'s' if n > 1 else ''}"
                  for kind, n in sorted(counter.items(), reverse=True) if n])


# --- Helpers ----------------------------------------------------------------

def _moves(board: chess.Board, position: dict) -> list[chess.Move]:
    if not position["lines"]:
        return []
    copy, moves = board.copy(stack=False), []
    for step in position["lines"][0]["moves"]:
        move = chess.Move.from_uci(step["uci"])
        if not copy.is_legal(move):
            break
        copy.push(move)
        moves.append(move)
    return moves


def _captured(board, move) -> int | None:
    if not board.is_capture(move):
        return None
    return chess.PAWN if board.is_en_passant(move) else board.piece_type_at(move.to_square)


def _was_capture(board) -> bool:
    previous = board.copy(stack=1)
    return previous.is_capture(previous.pop())


def _threat_to(board, square) -> int | None:
    """An enemy piece that could profitably take what stands on `square`."""
    piece = board.piece_at(square)
    attackers = board.attackers(not piece.color, square)
    if not attackers:
        return None
    cheapest = min(attackers, key=lambda s: VALUE[board.piece_type_at(s)])
    defended = bool(board.attackers(piece.color, square))
    if VALUE[board.piece_type_at(cheapest)] < VALUE[piece.piece_type]:
        return cheapest
    if not defended:
        return cheapest
    return None


def _undeveloped(board, color) -> list[int]:
    rank = 0 if color else 7
    homes = ((1, chess.KNIGHT), (6, chess.KNIGHT), (2, chess.BISHOP), (5, chess.BISHOP))
    return [chess.square(f, rank) for f, kind in homes
            if board.piece_at(chess.square(f, rank)) == chess.Piece(kind, color)]


def _free_squares(board, square, color) -> int:
    return len([s for s in board.attacks(square) if board.color_at(s) != color])


def _pawns_on_file(board, color, file) -> int:
    return len(board.pieces(chess.PAWN, color) & chess.SquareSet(chess.BB_FILES[file]))


def _is_passed(board, square, color) -> bool:
    file, rank = chess.square_file(square), chess.square_rank(square)
    return not any(
        abs(chess.square_file(s) - file) <= 1 and (chess.square_rank(s) > rank if color else chess.square_rank(s) < rank)
        for s in board.pieces(chess.PAWN, not color))


def _is_endgame(board) -> bool:
    return all(sum(VALUE[k] * len(board.pieces(k, c)) for k in (2, 3, 4, 5)) <= 13 for c in chess.COLORS)


def _at(board, square) -> str:
    return f"{chess.piece_name(board.piece_type_at(square))} on {chess.square_name(square)}"


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def _side(color: chess.Color) -> str:
    return "White" if color else "Black"


def _mate(score: dict, color: chess.Color) -> int:
    return (score["mate"] or 0) * (1 if color else -1)


def _chances(score: dict, color: chess.Color) -> float:
    return score["win"] if color else 100 - score["win"]


def _sentence(phrase: str) -> str:
    return phrase[0].upper() + phrase[1:] + "."
