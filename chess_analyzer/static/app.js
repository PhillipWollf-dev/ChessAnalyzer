"use strict";

const RATINGS = [
  ["great", "!", "Great"],
  ["best", "★", "Best"],
  ["excellent", "✓", "Excellent"],
  ["good", "·", "Good"],
  ["inaccuracy", "?!", "Inaccuracy"],
  ["mistake", "?", "Mistake"],
  ["blunder", "??", "Blunder"],
  ["forced", "□", "Forced"],
];
const RATING = Object.fromEntries(RATINGS.map(([key, glyph, name]) => [key, { glyph, name }]));
const IN_LIST = new Set(["great", "inaccuracy", "mistake", "blunder"]);
const MAX_LISTED = 300;

const $ = (id) => document.getElementById(id);

let file = null;      // { fileId, games, truncated }, plus { username, month, months } from Chess.com
let game = null;      // The game under review, with results filled in as they arrive
let ply = 0;          // 0 is the starting position
let line = null;      // { index, step } while stepping through an engine line
let flipped = false;

/** Small DOM builder. Text always goes in as text, so PGN headers can't inject HTML. */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== null && value !== undefined) node.setAttribute(key, value);
  }
  node.append(...children.filter((c) => c !== null && c !== undefined));
  return node;
}

function svg(tag, props) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(props)) node.setAttribute(key, value);
  return node;
}

const badge = (label) => el("i", { class: `badge ${label}`, title: RATING[label].name, "aria-label": RATING[label].name }, RATING[label].glyph);

async function api(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("The analyzer isn't responding. Check that its window is still open, then reload this page.");
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Something went wrong.");
  return data;
}

function notify(message) {
  $("notice").textContent = message || "";
  $("notice").hidden = !message;
}

function show(view) {
  for (const id of ["start", "picker", "review"]) $(id).hidden = id !== view;
  $("change-game").hidden = view !== "review" || !file || (file.games.length < 2 && !file.username);
  $("import").hidden = view === "start";
  if (view !== "review") $("export").hidden = true;
}

// --- Import ----------------------------------------------------------------

async function importPgn(body, path = "/api/import") {
  notify("");
  try {
    const result = await api(path, { method: "POST", body });
    stopCurrent();
    file = result;
    $("filter").value = "";
    if (file.games.length === 1) await analyze(0);
    else { listGames(); show("picker"); }
  } catch (error) {
    notify(error.message);
  }
}

async function importChessCom(username, month = null) {
  notify("");
  const controls = [$("chesscom-go"), $("month")];
  for (const control of controls) control.disabled = true;
  $("chesscom-go").textContent = "Loading…";
  try {
    const result = await api("/api/chesscom", { method: "POST", body: JSON.stringify({ username, month }) });
    stopCurrent();
    result.months ??= file.months;
    file = result;
    localStorage.setItem("username", file.username);
    $("username").value = file.username;
    $("filter").value = "";
    $("month").replaceChildren(...file.months.map((m) => el("option", { value: m }, monthName(m))));
    listGames();
    show("picker");
  } catch (error) {
    notify(error.message);
  } finally {
    for (const control of controls) control.disabled = false;
    $("chesscom-go").textContent = "Show games";
    if (file?.username) $("month").value = file.month;
  }
}

function monthName(month) {
  const [year, number] = month.split("/").map(Number);
  return new Date(year, number - 1).toLocaleDateString("en", { month: "long", year: "numeric" });
}

function listGames() {
  const gameId = $("filter").value.match(/chess\.com\/\S*?(\d{5,})/)?.[1];
  const words = $("filter").value.toLowerCase().split(/\s+/).filter(Boolean);
  const matches = file.games.filter((g) => {
    if (gameId) return g.url?.endsWith(`/${gameId}`);
    const text = `${g.white} ${g.black} ${g.event} ${g.date} ${g.opening} ${g.result}`.toLowerCase();
    return words.every((w) => text.includes(w));
  });
  const count = `${file.games.length.toLocaleString()} ${file.games.length === 1 ? "game" : "games"}`;
  $("picker-title").textContent = file.username ? `${count} by ${file.username}` : `${count} in this file`;
  $("month").hidden = !file.username;
  $("games").replaceChildren(...matches.slice(0, MAX_LISTED).map((g) => el("li", {},
    el("button", { onclick: () => analyze(g.index) },
      el("span", {}, `${g.white} – ${g.black}`), el("span", {}, g.result),
      el("small", {}, [g.date, g.event, g.opening].filter(Boolean).join(", "))))));
  const notes = [];
  if (!file.games.length) notes.push("No standard games this month. Other variants can't be analyzed.");
  else if (!matches.length) notes.push(gameId ? "That game isn't in this month. Try the month it was played." : "No games match that filter.");
  if (file.username && file.month === file.months[0]) notes.push("Just finished a game? Chess.com can take a while to list it.");
  if (matches.length > MAX_LISTED) notes.push(`Showing the first ${MAX_LISTED} of ${matches.length.toLocaleString()}. Use the filter to narrow the list.`);
  if (file.truncated) notes.push("This file is very large, so only its first 5,000 games were loaded.");
  $("more").textContent = notes.join(" ");
  $("more").hidden = !notes.length;
}

// --- Analysis --------------------------------------------------------------

function stopCurrent() {
  if (game && game.status === "running") {
    game.status = "cancelled";
    api(`/api/jobs/${game.jobId}/cancel`, { method: "POST" }).catch(() => {});
  }
}

async function analyze(index) {
  notify("");
  stopCurrent();
  try {
    const job = await api("/api/analyze", {
      method: "POST",
      body: JSON.stringify({ fileId: file.fileId, index, preset: $("preset").value }),
    });
    game = {
      ...job,
      meta: file.games[index],
      positions: Array(job.moves.length + 1).fill(null),
      ratings: Array(job.moves.length).fill(null),
      status: "running",
      summary: null,
      seen: 0,
    };
  } catch (error) {
    notify(error.message);
    return;
  }
  if (game.warning) notify(game.warning);
  ply = 0;
  line = null;
  $("export").hidden = true;
  $("change-game").textContent = file.username ? "All games" : "All games in file";
  if (file.username) flipped = game.meta.black.toLowerCase() === file.username;
  const { event, date, opening, result } = game.meta;
  $("game-meta").textContent = [opening, event, date, result !== "*" ? result : ""].filter(Boolean).join(", ");
  show("review");
  buildMoves();
  setProgress(0, game.positions.length);
  render();
  poll(game);
}

async function poll(current) {
  while (current === game && current.status === "running") {
    let state;
    try {
      state = await api(`/api/jobs/${current.jobId}?since=${current.seen}`);
    } catch (error) {
      if (current !== game || current.status !== "running") return;
      current.status = "error";
      notify(error.message);
      break;
    }
    if (current !== game || current.status !== "running") return;
    current.seen += state.events.length;
    for (const event of state.events) {
      if (event.type === "position") current.positions[event.index] = event;
      else { current.ratings[event.index] = event; updateMove(event.index); }
    }
    current.status = state.status;
    current.summary = state.summary;
    if (state.error) notify(state.error);
    setProgress(state.done, state.total);
    render();
    if (state.status === "running") await new Promise((done) => setTimeout(done, 250));
  }
  if (current !== game) return;
  $("progress").hidden = true;
  if (current.status === "done") {
    $("export").href = `/api/jobs/${current.jobId}/pgn`;
    $("export").setAttribute("download", `${current.meta.white} vs ${current.meta.black} analyzed.pgn`.replace(/[\\/:*?"<>|]/g, "-"));
    $("export").hidden = false;
  }
  render();
}

function setProgress(done, total) {
  $("progress").hidden = false;
  $("progress-bar").max = total;
  $("progress-bar").value = done;
  $("progress-label").textContent = done ? `Analyzed ${done} of ${total} positions` : "Starting Stockfish…";
}

// --- Navigation ------------------------------------------------------------

function go(target) {
  if (!game) return;
  ply = Math.max(0, Math.min(game.moves.length, target));
  line = null;
  render();
  const button = document.querySelector(`.moves button[data-ply="${ply}"]`);
  const list = $("moves");
  if (!button) list.scrollTop = 0;
  else {
    const top = button.offsetTop - list.offsetTop;
    if (top < list.scrollTop || top + button.offsetHeight > list.scrollTop + list.clientHeight) list.scrollTop = top - list.clientHeight / 2;
  }
}

function step(direction) {
  if (!game) return;
  if (!line) return go(ply + direction);
  const moves = game.positions[ply].lines[line.index].moves;
  const next = line.step + direction;
  if (next < 0) line = null;
  else line.step = Math.min(moves.length - 1, next);
  render();
}

const jump = {
  first: () => go(0),
  prev: () => step(-1),
  next: () => step(1),
  last: () => go(Infinity),
};

/** Cycle through one player's moves with a given rating. */
function nextRated(color, label) {
  const plies = game.ratings.flatMap((r, i) => (r && r.color === color && r.label === label ? [i + 1] : []));
  if (plies.length) go(plies.find((p) => p > ply) ?? plies[0]);
}

// --- Rendering -------------------------------------------------------------

function render() {
  if (!game) return;
  const position = game.positions[ply];
  const lineMoves = line ? position.lines[line.index].moves : null;
  const shown = lineMoves ? lineMoves[line.step] : ply ? game.moves[ply - 1] : { fen: game.startFen, uci: null };
  const rating = ply ? game.ratings[ply - 1] : null;

  // On a bad move, the arrow shows what should have been played instead.
  const arrow = !line && rating && ["inaccuracy", "mistake", "blunder"].includes(rating.label) && rating.bestLine[0]?.uci;
  renderBoard(shown.fen, shown.uci, arrow || null, !line && rating ? rating.label : null);
  renderEvalBar(line ? position.lines[line.index].score : position?.score);
  renderPlayers();
  renderCurrent(position, rating);
  renderLines(position);
  renderGraph();
  renderReport();

  for (const button of document.querySelectorAll(".moves button")) {
    const on = Number(button.dataset.ply) === ply;
    button.classList.toggle("on", on);
    if (on) button.setAttribute("aria-current", "true"); else button.removeAttribute("aria-current");
  }
  document.querySelector("[data-go=prev]").disabled = document.querySelector("[data-go=first]").disabled = ply === 0 && !line;
  document.querySelector("[data-go=next]").disabled = document.querySelector("[data-go=last]").disabled = ply === game.moves.length && !line;
}

/** Top-left corner of a square, in eighths of the board, as seen on screen. */
function squareAt(name) {
  const x = name.charCodeAt(0) - 97, y = 8 - Number(name[1]);
  return flipped ? [7 - x, 7 - y] : [x, y];
}

function renderBoard(fen, uci, arrow, label) {
  const last = uci ? [uci.slice(0, 2), uci.slice(2, 4)] : [];
  const pieces = {};
  fen.split(" ")[0].split("/").forEach((row, r) => {
    let f = 0;
    for (const c of row) {
      if (/\d/.test(c)) f += Number(c);
      else pieces["abcdefgh"[f++] + (8 - r)] = (c === c.toUpperCase() ? "w" : "b") + c.toUpperCase();
    }
  });
  const nodes = [];
  for (let y = 0; y < 8; y++) {
    for (let x = 0; x < 8; x++) {
      const file = "abcdefgh"[flipped ? 7 - x : x], rank = flipped ? y + 1 : 8 - y, name = file + rank;
      nodes.push(el("div", { class: `sq${(x + y) % 2 ? " dark" : ""}${last.includes(name) ? " last" : ""}` },
        pieces[name] ? el("img", { src: `/pieces/${pieces[name]}.svg`, alt: "", draggable: "false" }) : null,
        x === 0 ? el("em", { class: "rank" }, String(rank)) : null,
        y === 7 ? el("em", { class: "file" }, file) : null));
    }
  }
  if (arrow) nodes.push(drawArrow(arrow));
  if (label && last.length) {
    const [x, y] = squareAt(last[1]);
    const mark = badge(label);
    mark.style.left = `${Math.min(97, (x + 0.9) * 12.5)}%`;
    mark.style.top = `${Math.max(3, (y + 0.1) * 12.5)}%`;
    nodes.push(mark);
  }
  $("board").replaceChildren(...nodes);
  $("board").setAttribute("aria-label", `Chess position, FEN ${fen}`);
}

function drawArrow(uci) {
  const [fx, fy] = squareAt(uci.slice(0, 2)), [tx, ty] = squareAt(uci.slice(2, 4));
  const x1 = fx + 0.5, y1 = fy + 0.5, x2 = tx + 0.5, y2 = ty + 0.5;
  const length = Math.hypot(x2 - x1, y2 - y1), dx = (x2 - x1) / length, dy = (y2 - y1) / length;
  const bx = x2 - dx * 0.4, by = y2 - dy * 0.4;
  const group = svg("g", { class: "arrow" });
  group.append(
    svg("line", { x1: x1 + dx * 0.2, y1: y1 + dy * 0.2, x2: bx, y2: by, "stroke-width": 0.16 }),
    svg("polygon", { points: `${x2},${y2} ${bx - dy * 0.24},${by + dx * 0.24} ${bx + dy * 0.24},${by - dx * 0.24}`, "stroke-width": 0 }));
  const layer = svg("svg", { viewBox: "0 0 8 8", "aria-hidden": "true" });
  layer.append(group);
  return layer;
}

function renderEvalBar(score) {
  const bar = $("evalbar"), text = bar.querySelector("span");
  bar.classList.toggle("flipped", flipped);
  const win = score ? score.win : 50;
  bar.querySelector(".fill").style.height = `${win}%`;
  // The number sits at the end that belongs to whoever is ahead.
  const whiteAhead = win >= 50;
  text.className = `${whiteAhead ? "on-white" : "on-black"} ${whiteAhead !== flipped ? "low" : "high"}`;
  text.textContent = !score ? "" : score.mate ? `M${Math.abs(score.mate)}` : score.mate === 0 ? "#" : (Math.abs(score.cp) / 100).toFixed(1);
  bar.setAttribute("aria-label", score ? `Evaluation ${score.text}` : "Not evaluated yet");
}

function clockText(seconds) {
  const s = Math.floor(seconds), pad = (n) => String(n).padStart(2, "0");
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
  return h ? `${h}:${pad(m)}:${pad(s % 60)}` : `${m}:${pad(s % 60)}`;
}

function renderPlayers() {
  for (const [id, color] of [["player-top", flipped ? "white" : "black"], ["player-bottom", flipped ? "black" : "white"]]) {
    let clock = null;
    for (let i = ply - 1; i >= 0 && clock === null; i--) if (game.moves[i].color === color) clock = game.moves[i].clock;
    const elo = game.meta[`${color}Elo`];
    $(id).replaceChildren(el("i", { class: color }), el("b", {}, game.meta[color]), elo ? el("span", {}, elo) : "",
      clock !== null && clock !== undefined ? el("span", { class: "clock" }, clockText(clock)) : "");
  }
}

const moveNumber = (move) => `${move.number}${move.color === "white" ? "." : "…"}`;

function renderCurrent(position, rating) {
  const move = ply ? game.moves[ply - 1] : null;
  $("current-move").textContent = move ? `${moveNumber(move)} ${move.san}` : "Starting position";
  $("current-label").replaceChildren(...(rating ? [badge(rating.label), RATING[rating.label].name] : []));
  $("current-eval").textContent = position ? position.score.text : "";
  const waiting = game.status === "running" ? "Stockfish hasn't reached this move yet." : "This move wasn't analyzed.";
  $("current-why").replaceChildren(...(rating ? rating.why : []).map((reason) => el("li", {}, reason)));
  $("current-comment").textContent = rating ? rating.comment : move ? waiting : "Use the arrow keys or click a move to step through the game.";
}

function renderLines(position) {
  $("leave-line").hidden = !line;
  const lines = position ? position.lines : [];
  $("lines-title").textContent = position && !lines.length ? "The game is over" : "Stockfish's top lines from here";
  const next = game.moves[ply];
  const start = next || (ply ? game.moves[ply - 1] : { number: 1, color: "white" });
  // Number of the first move in a line played from the current position.
  let whiteFirst = next ? next.color === "white" : start.color === "black";
  let number = next ? next.number : start.number + (start.color === "black" ? 1 : 0);
  $("lines").replaceChildren(...lines.map((pv, index) => {
    let n = number, white = whiteFirst;
    const moves = pv.moves.map((move, i) => {
      const prefix = white ? `${n}. ` : i === 0 ? `${n}… ` : "";
      if (!white) n++;
      white = !white;
      const on = line && line.index === index && line.step === i;
      return el("button", { class: on ? "on" : "", onclick: () => { line = { index, step: i }; render(); } }, prefix + move.san);
    });
    return el("div", { class: line && line.index === index ? "pv open" : "pv" }, el("b", {}, pv.score.text), el("div", {}, ...moves));
  }));
}

function buildMoves() {
  const nodes = [];
  game.moves.forEach((move, i) => {
    if (move.color === "white" || i === 0) nodes.push(el("span", { class: "num" }, `${move.number}.`));
    if (i === 0 && move.color === "black") nodes.push(el("span", {}));
    nodes.push(el("button", { "data-ply": i + 1, onclick: () => go(i + 1) }, move.san));
  });
  $("moves").replaceChildren(...nodes);
  $("moves").scrollTop = 0;
}

function updateMove(index) {
  const rating = game.ratings[index];
  document.querySelector(`.moves button[data-ply="${index + 1}"]`).replaceChildren(
    game.moves[index].san,
    IN_LIST.has(rating.label) ? badge(rating.label) : "",
    el("small", {}, game.positions[index + 1].score.text));
}

// --- Graph -----------------------------------------------------------------

let hoverPly = null;

function renderGraph() {
  const box = $("graph"), width = box.clientWidth, height = box.clientHeight;
  if (!width) return;
  const last = game.positions.length - 1;
  const x = (i) => (i / last) * width;
  const y = (i) => height - (game.positions[i].score.win / 100) * height;
  const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": "White's winning chances after each move. The same numbers are in the move list." });

  // Results can arrive out of order, so draw each finished stretch on its own.
  let run = [];
  const flush = () => {
    if (run.length > 1) {
      const points = run.map((i) => `${x(i)},${y(i)}`).join(" L");
      root.append(svg("path", { class: "area", d: `M${x(run[0])},${height} L${points} L${x(run.at(-1))},${height} Z` }));
    }
    run = [];
  };
  game.positions.forEach((p, i) => { if (p) run.push(i); else flush(); });
  flush();

  root.append(svg("line", { class: "mid", x1: 0, x2: width, y1: height / 2, y2: height / 2 }));
  root.append(svg("line", { class: "now", x1: x(ply), x2: x(ply), y1: 0, y2: height }));
  if (hoverPly !== null) root.append(svg("line", { class: "hover", x1: x(hoverPly), x2: x(hoverPly), y1: 0, y2: height }));
  game.ratings.forEach((r, i) => {
    if (r && (r.label === "mistake" || r.label === "blunder")) {
      const cy = Math.max(7, Math.min(height - 7, y(i + 1)));
      root.append(svg("circle", { class: `dot ${r.label}`, cx: Math.max(7, Math.min(width - 7, x(i + 1))), cy, r: 5 }));
    }
  });

  const nodes = [root];
  if (hoverPly !== null) {
    const p = game.positions[hoverPly], move = hoverPly ? game.moves[hoverPly - 1] : null, r = hoverPly ? game.ratings[hoverPly - 1] : null;
    const tip = el("div", { class: "tip" }, [
      move ? `${moveNumber(move)} ${move.san}` : "Start",
      p ? `${p.score.text} (${Math.round(p.score.win)}%)` : "not analyzed yet",
      r && IN_LIST.has(r.label) ? RATING[r.label].name : "",
    ].filter(Boolean).join("  "));
    if (hoverPly > last / 2) tip.style.right = `${width - x(hoverPly) + 8}px`; else tip.style.left = `${x(hoverPly) + 8}px`;
    nodes.push(tip);
  }
  box.replaceChildren(...nodes);
}

function graphPly(event) {
  const rect = $("graph").getBoundingClientRect();
  const last = game.positions.length - 1;
  return Math.max(0, Math.min(last, Math.round(((event.clientX - rect.left) / rect.width) * last)));
}

// --- Report ----------------------------------------------------------------

function renderReport() {
  const counts = { white: {}, black: {} };
  for (const r of game.ratings) if (r) counts[r.color][r.label] = (counts[r.color][r.label] || 0) + 1;
  const value = (color, key, suffix = "") => {
    const v = game.summary?.[color][key];
    return v === null || v === undefined ? "–" : `${v}${suffix}`;
  };
  const row = (cls, head, cell) => el("tr", { class: cls }, el("th", { scope: "row" }, head), el("td", {}, cell("white")), el("td", {}, cell("black")));
  $("report").replaceChildren(
    el("thead", {}, el("tr", {}, el("td", {}), ...["white", "black"].map((c) => el("th", { scope: "col", title: game.meta[c] }, game.meta[c])))),
    el("tbody", {},
      row("accuracy", "Accuracy", (c) => value(c, "accuracy", "%")),
      row("", el("span", { title: "Average centipawn loss: how much each move gave up, in hundredths of a pawn" }, "Avg. loss (cp)"), (c) => value(c, "acpl")),
      ...RATINGS.map(([key, , name]) => row("", el("span", {}, badge(key), name), (c) => {
        const n = counts[c][key] || 0;
        return n ? el("button", { title: `Go to the next one`, "aria-label": `${n} ${name}, go to the next one`, onclick: () => nextRated(c, key) }, String(n)) : "0";
      }))));
}

// --- Events ----------------------------------------------------------------

const pickFile = () => $("file").click();
$("choose").onclick = pickFile;
$("import").onclick = () => { stopCurrent(); notify(""); show("start"); $("username").focus(); };
$("username").value = localStorage.getItem("username") || "";
$("chesscom-form").onsubmit = (event) => { event.preventDefault(); importChessCom($("username").value); };
$("month").onchange = () => importChessCom(file.username, $("month").value);
$("file").onchange = () => {
  if ($("file").files[0]) importPgn($("file").files[0]);
  $("file").value = "";
};
$("sample").onclick = () => importPgn(null, "/api/sample");
$("paste-form").onsubmit = (event) => {
  event.preventDefault();
  if ($("paste").value.trim()) importPgn($("paste").value);
  else notify("Paste some moves first.");
};
$("filter").oninput = listGames;
$("change-game").onclick = () => { stopCurrent(); notify(""); listGames(); show("picker"); };
$("cancel").onclick = () => { stopCurrent(); $("progress").hidden = true; render(); };
$("preset").onchange = () => { if (game && !$("review").hidden) analyze(game.meta.index); };
$("flip").onclick = () => { flipped = !flipped; render(); };
$("leave-line").onclick = () => { line = null; render(); };
for (const button of document.querySelectorAll("[data-go]")) button.onclick = () => jump[button.dataset.go]();

$("graph").onpointermove = (event) => { if (game) { hoverPly = graphPly(event); renderGraph(); } };
$("graph").onpointerleave = () => { hoverPly = null; if (game) renderGraph(); };
$("graph").onclick = (event) => { if (game) go(graphPly(event)); };
window.addEventListener("resize", () => { if (game && !$("review").hidden) renderGraph(); });

document.addEventListener("keydown", (event) => {
  if ($("review").hidden || event.ctrlKey || event.altKey || event.metaKey || event.target.matches("input, textarea, select")) return;
  const action = {
    ArrowLeft: jump.prev, ArrowRight: jump.next, Home: jump.first, End: jump.last,
    f: () => $("flip").click(), Escape: () => { line = null; render(); },
  }[event.key];
  if (action) { event.preventDefault(); action(); }
});

let dragDepth = 0;
const hasFile = (event) => event.dataTransfer?.types.includes("Files");
document.addEventListener("dragenter", (event) => { if (hasFile(event)) { dragDepth++; $("dropveil").hidden = false; } });
document.addEventListener("dragleave", (event) => { if (hasFile(event) && --dragDepth <= 0) { dragDepth = 0; $("dropveil").hidden = true; } });
document.addEventListener("dragover", (event) => event.preventDefault());
document.addEventListener("drop", (event) => {
  event.preventDefault();
  dragDepth = 0;
  $("dropveil").hidden = true;
  if (event.dataTransfer.files[0]) importPgn(event.dataTransfer.files[0]);
});

api("/api/status").then((s) => { if (s.engineError) notify(s.engineError); }).catch((error) => notify(error.message));
