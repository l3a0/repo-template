"""The build board's page, run rather than read.

The board's page is checked in under ``.claude/skills/update-build-board``,
which holds no skill since the skill moved into the ``l3a0`` plugin, and
a GitHub Action publishes it on GitHub Pages beside ``board.json``, which the
same Action builds from GitHub. The page fetches that file on a timer. It
carries no copy of the board, so when it has no live data it must say so and
draw nothing that reads as data. A stale copy drawn as if it were current is
the failure this file exists to catch.

A parse check would not catch it. A page that draws stale cards parses, and a
banner sentence that renders perfectly can still say something false. So each
test executes the page's script under a JavaScript engine, with
``dom-stub.js`` standing in for the browser and a fake fetch serving
``board.json``, and reads what the page rendered. The driver serves one
response per poll and fires the page's timer between them.

Provenance: ported from ``tests/test_build_board.py`` in
l3a0/quantitative-trading at commit ``6da0ee3``, with the fixtures under
``tests/fixtures/build_board/``, landed here by the pull request that closes
l3a0/repo-template#24. On the way the fixture board gained ``state.repo`` and
``state.title`` and lost that repository's labels and titles, the tests of
the cut "Waiting on data" column were rewritten for a kind no reason names,
tests were added for the links, the title and the Show all key the page now
takes from the board, and docstrings citing that repository's history were
restated as the rules they protect. The pull request that closes
l3a0/repo-template#40 brought the column back for a board holding a ``data``
card, with the ``data`` cases of the same file at l3a0/quantitative-trading
commit ``4755ac62``. The pull request that closes l3a0/repo-template#45 added
the milestone selector's tests, porting the default and stored-choice cases
of ``tests/component/test_board_page.py`` in l3a0/marketlake at commit
``cc9d3432``, and taught the driver to read a select's value and change it.
The pull request that closes l3a0/repo-template#46 added the cases of a board
ranked by order lines alone, from the same file at the same commit.

The engine is ``node`` where it is installed, which it is on GitHub's runners,
and ``osascript -l JavaScript`` otherwise, which is JavaScriptCore and ships
with macOS. With neither, the tests skip rather than pass.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import struct
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO_ROOT / ".claude" / "skills" / "update-build-board"
PAGE = SKILL_DIR / "board.html"
STUB = SKILL_DIR / "dom-stub.js"
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "build_board"
SECTIONS = ("state", "prs", "working", "planned", "next", "tracker")

# What the page renders into when it has data. With none, all three are hidden.
CONTENT = ("flightsec", "ordersec", "foot")


def _engine() -> list[str]:
    """The command that runs a script file, or a skip naming what is missing."""
    node = shutil.which("node")
    if node:
        return [node]
    osascript = shutil.which("osascript")
    if osascript:
        return [osascript, "-l", "JavaScript"]
    pytest.skip("no JavaScript engine: neither node nor osascript is installed")


def _page_script(page: Path) -> str:
    """The page's one inline script, as the l3a0 plugin's harness extracts it."""
    text = page.read_text(encoding="utf-8")
    start = text.find("<script>")
    assert start >= 0, f"{page} has no inline script"
    start += len("<script>")
    end = text.find("</script>", start)
    assert end >= 0, f"{page} never closes its script"
    return text[start:end]


# The driver. The prelude below hands the page a fake fetch answering with the
# current step's response, and records the page's timers. The page fetches once
# on load, which takes the first response. The driver then fires the page's
# fetch timer once per further response, as two minutes passing would, and
# prints what the page drew and every fetch it made. A comment planted in the
# build order after the first draw survives only if no later fetch redraws it,
# which is how a test sees whether the page drew again. The result arrives after
# the script's last line, so it is printed rather than returned: through
# `console.log` in node and osascript, and through `print` in a bare
# JavaScriptCore shell, which has no console. When the prelude names a milestone
# in `__SELECT`, the driver sets the milestone selector to it and fires its
# change, as a reader picking an option does. When the prelude names a card in
# `__CLICK`, the driver clicks it after that, which is the only way the chain
# bar renders anything but its hint. A page whose storage shim keeps its writes
# in `__STORED` reports what it stored.
FETCH_DRIVER = """
var __flush = async function () { for (var i = 0; i < 50; i++) { await null; } };
var __MARK = "<!--first draw-->";
(async function () {
  var out = { error: null, ids: {}, fetches: __FETCHES, redrawn: null, title: null,
              stored: null };
  try {
    await __flush();
    document.getElementById("board").innerHTML += __MARK;
    for (var k = 1; k < __RESP.length; k++) {
      __CUR = k;
      __TIMERS.forEach(function (t) { if (t.ms !== 60000) { t.fn(); } });
      await __flush();
    }
    for (var h = 0; h < __HELD.length; h++) { __HELD[h](); await __flush(); }
    if (typeof __SELECT === "string") {
      store.mssel.value = __SELECT;
      store.mssel.onchange();
      await __flush();
    }
    if (typeof __CLICK === "number") {
      store.board.onclick({ target: { closest: function (sel) {
        return sel === ".tk" ? { dataset: { n: String(__CLICK) } } : null; } } });
    }
  } catch (e) { out.error = String(e && e.stack || e); }
  var __board = document.getElementById("board");
  out.redrawn = __board.innerHTML.indexOf(__MARK) < 0;
  __board.innerHTML = __board.innerHTML.replace(__MARK, "");
  out.title = typeof document.title === "string" ? document.title : null;
  if (typeof __STORED === "object") { out.stored = __STORED; }
  Object.keys(store).forEach(function (id) {
    out.ids[id] = { html: store[id].innerHTML, hidden: store[id].hidden === true,
                    classes: store[id].classList.names.slice(), value: store[id].value };
  });
  var line = "BOARD_RESULT " + JSON.stringify(out);
  if (typeof console !== "undefined" && console.log) { console.log(line); } else { print(line); }
})();
void 0;
"""


def _fetch_prelude(
    responses: list[dict], click: int | None = None, select: str | None = None
) -> str:
    """A fake fetch serving ``responses`` in turn, and a timer list to fire.

    Each response is ``{"status": n, "body": text}``, or ``{"throw": true}``
    for a network failure. One carrying ``"hold": true`` stays unanswered
    until every other response has been served, which is a slow answer
    arriving after a later poll's. One carrying ``"never": true`` is never
    answered, which is a page still waiting for its first board.
    """
    lines = [
        "var setTimeout = function () { return 0; };",
        "var __TIMERS = [];",
        "setInterval = function (fn, ms) { __TIMERS.push({ fn: fn, ms: ms }); return 0; };",
        f"var __RESP = {json.dumps(responses)};",
        "var __CUR = 0;",
        "var __FETCHES = [];",
        "var __HELD = [];",
        "var __answer = function (r) {",
        "  if (r.throw) { return Promise.reject(new Error('offline')); }",
        "  return Promise.resolve({ ok: r.status >= 200 && r.status < 300, status: r.status,",
        "    text: function () { return Promise.resolve(r.body); } });",
        "};",
        "var fetch = function (url, opts) {",
        "  __FETCHES.push({ url: url, cache: opts && opts.cache });",
        "  var r = __RESP[__CUR];",
        "  if (r.never) { return new Promise(function () {}); }",
        "  if (!r.hold) { return __answer(r); }",
        "  return new Promise(function (ok, no) {",
        "    __HELD.push(function () { __answer(r).then(ok, no); }); });",
        "};",
    ]
    if click is not None:
        lines.append(f"var __CLICK = {int(click)};")
    if select is not None:
        lines.append(f"var __SELECT = {json.dumps(select)};")
    return "\n".join(lines) + "\n"


def run_page(
    tmp_path: Path,
    responses: list[dict],
    *,
    page: Path = PAGE,
    click: int | None = None,
    select: str | None = None,
) -> dict:
    """Execute the page on fetched responses, returning the driver's whole result."""
    script = (
        STUB.read_text(encoding="utf-8")
        + _fetch_prelude(responses, click, select)
        + _page_script(page)
        + FETCH_DRIVER
    )
    return _execute(tmp_path, script)


def run_fetch_page(
    tmp_path: Path, responses: list[dict], *, page: Path = PAGE, click: int | None = None
) -> tuple[dict, list[dict]]:
    """Execute the page on fetched responses, returning what it drew and fetched."""
    result = run_page(tmp_path, responses, page=page, click=click)
    return result["ids"], result["fetches"]


def draw(
    tmp_path: Path,
    docs: dict,
    *,
    page: Path = PAGE,
    click: int | None = None,
    select: str | None = None,
) -> dict:
    """What the page draws from one board.json holding ``docs``."""
    return run_page(tmp_path, [served(docs)], page=page, click=click, select=select)["ids"]


def run_without_fetch(tmp_path: Path) -> dict:
    """What the page draws on a host with no fetch, such as osascript."""
    script = (
        STUB.read_text(encoding="utf-8")
        + "var setTimeout = function () { return 0; };\nvar fetch = undefined;\n"
        + "var __RESP = []; var __FETCHES = []; var __HELD = [];\n"
        + _page_script(PAGE)
        + FETCH_DRIVER
    )
    return _execute(tmp_path, script)["ids"]


def fetch_redraws(tmp_path: Path, responses: list[dict]) -> bool:
    """Whether any fetch after the first drew the board again."""
    script = (
        STUB.read_text(encoding="utf-8")
        + _fetch_prelude(responses)
        + _page_script(PAGE)
        + FETCH_DRIVER
    )
    return _execute(tmp_path, script)["redrawn"]


def served(board: dict, status: int = 200) -> dict:
    """A board.json response as the fake fetch serves it."""
    return {"status": status, "body": json.dumps(board)}


def _execute(tmp_path: Path, script: str) -> dict:
    """Run a script under the JavaScript engine and return the driver's result."""
    runner = tmp_path / "run.js"
    runner.write_text(script, encoding="utf-8")
    done = subprocess.run(
        [*_engine(), str(runner)], capture_output=True, text=True, timeout=60, check=False
    )
    output = done.stdout + done.stderr
    assert done.returncode == 0, output
    found = [line for line in output.splitlines() if line.startswith("BOARD_RESULT ")]
    assert len(found) == 1, output
    result = json.loads(found[0][len("BOARD_RESULT ") :])
    assert result["error"] is None, result["error"]
    return result


def text(ids: dict, element: str) -> str:
    """An element's rendered text, tags dropped and whitespace collapsed."""
    raw = ids.get(element, {}).get("html", "")
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw))).strip()


def cards(ids: dict, element: str) -> set[int]:
    """The issue numbers drawn as cards inside one element."""
    raw = ids.get(element, {}).get("html", "")
    return {int(n) for n in re.findall(r'data-n="(\d+)"', raw)}


def fixture_docs() -> dict[str, dict]:
    """The six hand-built sections, as board.json holds them."""
    return {
        name: json.loads((FIXTURE / f"{name}.json").read_text(encoding="utf-8"))
        for name in SECTIONS
    }


def assert_no_board_data(ids: dict) -> None:
    """Nothing but the banner is drawn, so nothing renders as if it were data.

    The milestone selector is hidden too, since its counts are figures about
    the tracker. The repository's note is checked here rather than in
    ``CONTENT``, because a live board must show everything in ``CONTENT`` and
    a board with no note keeps the note hidden.
    """
    for element in (*CONTENT, "msbar"):
        assert ids.get(element, {}).get("hidden"), f"{element} is not hidden"
    assert ids.get("repnote", {}).get("hidden"), "the note is not hidden"
    for element in ("strip", "flow", "board", "foot"):
        assert text(ids, element) == "", f"{element} drew {text(ids, element)!r}"
    assert not ids["source"]["hidden"], "the banner is hidden"


# ---- What the board names, rather than the page ----


def _storage_page(tmp_path: Path, stored_key: str) -> Path:
    """A copy of the page whose storage answers "1" for one key only."""
    page = tmp_path / "storage.html"
    shim = (
        "var localStorage = { getItem: function (k) { return k === "
        + json.dumps(stored_key)
        + ' ? "1" : null; }, setItem: function () {} };'
    )
    page.write_text(
        PAGE.read_text(encoding="utf-8").replace("<script>", "<script>\n" + shim, 1),
        encoding="utf-8",
    )
    return page


def test_every_link_names_the_repository_the_board_names(tmp_path: Path) -> None:
    """Protects the shared page from linking one repository's numbers to another's.

    Many repositories serve this page, so it carries no repository of its own.
    The issue and pull request links come from ``state.repo``.
    """
    docs = fixture_docs()
    docs["state"]["repo"] = "someone/elsewhere"
    ids = draw(tmp_path, docs)
    page = ids["flow"]["html"] + ids["board"]["html"]
    links = set(re.findall(r'href="https://github\.com/([^/"]+/[^/"]+)/(issues|pull)/', page))
    assert {kind for _, kind in links} == {"issues", "pull"}
    assert {repo for repo, _ in links} == {"someone/elsewhere"}
    assert "github.com/l3a0" not in PAGE.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "repo",
    [None, "", "no-slash", 'a/b"><img src=x onerror=alert(1)>', "a/b/c", "a/b c"],
    ids=["missing", "empty", "no-slash", "markup", "three-parts", "space"],
)
def test_a_state_naming_no_usable_repository_is_refused(tmp_path: Path, repo: str | None) -> None:
    """Protects every link's address from a repository that is not one.

    The repository lands in an ``href`` unescaped, so a value that is not an
    owner and a name is refused with the state rather than drawn.
    """
    docs = fixture_docs()
    if repo is None:
        del docs["state"]["repo"]
    else:
        docs["state"]["repo"] = repo
    ids = draw(tmp_path, docs)
    assert "state section is missing fields" in text(ids, "source")
    assert_no_board_data(ids)


def test_the_heading_and_tab_take_the_boards_title(tmp_path: Path) -> None:
    """Protects the shared page from naming one repository's board everywhere."""
    docs = fixture_docs()
    docs["state"]["title"] = "Octo <b>board</b>"
    script = (
        STUB.read_text(encoding="utf-8")
        + _fetch_prelude([served(docs)])
        + _page_script(PAGE)
        + FETCH_DRIVER
    )
    result = _execute(tmp_path, script)
    assert result["ids"]["title"]["html"] == "Octo &lt;b&gt;board&lt;/b&gt;"
    assert result["title"] == "Octo <b>board</b>"


def test_a_board_with_no_title_keeps_the_pages_own(tmp_path: Path) -> None:
    """Protects the heading from a board an older generator built."""
    docs = fixture_docs()
    del docs["state"]["title"]
    assert draw(tmp_path, docs)["title"]["html"] == "Build board"


def test_the_show_all_choice_is_kept_per_repository(tmp_path: Path) -> None:
    """Protects one board's Show all choice from flipping another's.

    Every board an owner publishes on GitHub Pages shares one origin, and so
    one storage. The page reads and writes its choice under a key naming the
    repository, so a choice stored for another repository is not read.
    """
    page = _storage_page(tmp_path, "board-all:someone/one")
    one, two = fixture_docs(), fixture_docs()
    one["state"]["repo"] = "someone/one"
    two["state"]["repo"] = "someone/two"
    assert text(draw(tmp_path, one, page=page), "more").startswith("Showing all")
    assert text(draw(tmp_path, two, page=page), "more").startswith("Showing the 1 ranked card")


def _column(ids: dict, k: int) -> str:
    """The raw HTML of one build-order column, up to the next one."""
    return ids["board"]["html"].split(f'<div class="col k{k}')[1].split('<div class="col k')[0]


def _data_docs(**fields: object) -> dict:
    """The fixture with issue 90504 carrying the data label, as the generator writes it."""
    return _with_fields(fixture_docs(), 90504, kind="data", labels=["blocked-on-data"], **fields)


def test_a_board_with_no_data_card_draws_three_columns(tmp_path: Path) -> None:
    """Protects every repository that names no data label from a fourth column.

    The fixture board holds no ``data`` card, so the build order draws the
    three depth columns and none of the column's legend entry or note sentence.
    """
    ids = draw(tmp_path, fixture_docs(), page=_show_all_page(tmp_path))
    assert ids["board"]["html"].count('<div class="col k') == 3
    assert "data" not in ids["board"]["classes"]
    assert "Waiting on data" not in ids["board"]["html"]
    assert "waiting on data" not in text(ids, "key")
    assert "fourth column" not in text(ids, "boardnote")


def test_a_data_card_draws_in_a_fourth_column(tmp_path: Path) -> None:
    """Protects the column a repository naming a data label gets.

    Fixture issue 90504 becomes a ``data`` card waiting on 90502, which would
    put it one step behind. A purchase is not a step along the chain, so it
    draws in the fourth column, under "Waiting on data", with its legend entry
    and the board note's sentence about the column. The grid takes four columns
    only through the board's ``data`` class, and the label's chip takes its
    colour from ``LABEL_HUE``.
    """
    ids = draw(tmp_path, _data_docs(needs=[90502]), page=_show_all_page(tmp_path))
    assert ids["board"]["html"].count('<div class="col k') == 4
    assert "data" in ids["board"]["classes"]
    assert '<b style="color:#B60205">blocked-on-data</b>' in _column(ids, 3)
    fourth = _column(ids, 3)
    assert "Waiting on data" in fourth
    assert "not a backlog, a purchase" in fourth
    assert 'data-n="90504"' in fourth
    assert all('data-n="90504"' not in _column(ids, k) for k in range(3))
    assert "waiting on data, so not a backlog" in text(ids, "key")
    assert (
        "The fourth column is not a backlog, because nothing in it is waiting on anyone's time."
        in text(ids, "boardnote")
    )


def _chips(tmp_path: Path, labels: list[str], colours: object) -> str:
    """The raw HTML of every card a board draws, with one card's labels and the state's map.

    Fixture issue 90501 carries ``labels``. ``colours`` is written as
    ``state.labelColors``, as the generator writes it under the reusable
    workflow's ``label-colors`` input.
    """
    docs = _with_fields(fixture_docs(), 90501, labels=labels)
    docs["state"]["labelColors"] = colours
    ids = draw(tmp_path, docs, page=_show_all_page(tmp_path))
    return ids["flow"]["html"] + ids["board"]["html"]


def test_a_label_with_githubs_colour_draws_a_filled_chip(tmp_path: Path) -> None:
    """Protects the chip a caller setting ``label-colors`` gets.

    GitHub's colour is a chip background, so the chip is filled with it and
    lettered in black or white, whichever has the higher contrast. The two
    meet at a relative luminance of 0.179, so ``757575``, at 0.178, letters in
    white and ``767676``, at 0.181, in black. ``006cff``, at 0.1795, letters in
    black, so the threshold is 0.179 rather than 0.18. ``0075dc``, at 0.1789,
    letters in white only because a channel at or below 0.04045 is scaled
    linearly, as WCAG's formula says, rather than raised to the power 2.4.
    Three more sit within a millionth of the threshold, so any change to the
    formula's constants moves one across it. ``488409``, at 0.1789997, and
    ``018901``, at 0.1789996, letter in white. Each has a channel near the
    0.04045 cut-off and its 12.92 divisor. ``0a874b``, at 0.1790048, letters in
    black and moves with red's weight. Pure red, green and blue tell each
    channel's weight apart. Each colour is drawn exactly as the map holds it,
    after a ``#``.
    """
    colours = {
        "enhancement": "a2eeef",
        "bug": "b60205",
        "grey-dark": "757575",
        "grey-light": "767676",
        "just-above": "006cff",
        "low-channel": "0075dc",
        "red": "ff0000",
        "green": "00ff00",
        "blue": "0000ff",
        "near-cut-off": "488409",
        "near-divisor": "018901",
        "near-red-weight": "0a874b",
    }
    drawn = _chips(tmp_path, list(colours), colours)
    ink = {
        "enhancement": "#000",
        "bug": "#fff",
        "grey-dark": "#fff",
        "grey-light": "#000",
        "just-above": "#000",
        "low-channel": "#fff",
        "red": "#000",
        "green": "#000",
        "blue": "#fff",
        "near-cut-off": "#fff",
        "near-divisor": "#fff",
        "near-red-weight": "#000",
    }
    for label, hex_ in colours.items():
        chip = f'<b style="background:#{hex_};border-color:#{hex_};color:{ink[label]}">{label}</b>'
        assert chip in drawn


@pytest.mark.parametrize(
    ("label", "colours", "before"),
    [
        ("test", {"test": "000;background:url(x)"}, "#5319e7"),
        ("test", {"test": "5319E7"}, "#5319e7"),
        ("test", {"test": "fff"}, "#5319e7"),
        ("test", {"test": 5319}, "#5319e7"),
        ("test", {"test": 123456}, "#5319e7"),
        ("test", {"test": "a2eeef;background:url(x)"}, "#5319e7"),
        ("test", {"test": "url(x);a2eeef"}, "#5319e7"),
        ("test", {"other": "a2eeef"}, "#5319e7"),
        ("test", None, "#5319e7"),
        ("0", ["a2eeef"], "var(--faint)"),
        ("0", "a2eeef", "var(--faint)"),
    ],
    ids=[
        "style",
        "upper-case",
        "three-digits",
        "number",
        "six-digit-number",
        "colour-then-style",
        "style-then-colour",
        "no-entry",
        "null",
        "list",
        "string",
    ],
)
def test_a_colour_the_page_cannot_use_draws_the_chip_it_drew_before(
    tmp_path: Path, label: str, colours: object, before: str
) -> None:
    """Protects the style attribute from a value the document should not hold.

    The page writes the colour into a style attribute, so it checks each value
    itself rather than trusting the generator. A value that is not six
    lower-case hex digits, a label the map has no entry for, or a map that is
    null or not an object draws the ``LABEL_HUE`` chip, and the board is not
    refused. Six good digits with style text before or after them fail too,
    because the pattern is anchored at both ends, and so does a number,
    because only a string is a colour. A list or a string has an own key
    ``0``, so the label ``0`` tells a map that is not an object from one that
    is.
    """
    drawn = _chips(tmp_path, [label], colours)
    assert f'<b style="color:{before}">{label}</b>' in drawn
    assert '<b style="background:' not in drawn


@pytest.mark.parametrize("colours", [{"a<b&c": "a2eeef"}, {}], ids=["filled", "fallback"])
def test_a_chip_escapes_its_label(tmp_path: Path, colours: dict) -> None:
    """Protects the page from a label name written as markup.

    Anyone with triage access names a label, and the page writes the name
    into its HTML. Both kinds of chip, filled with GitHub's colour or drawn
    from ``LABEL_HUE``, escape it.
    """
    drawn = _chips(tmp_path, ["a<b&c"], colours)
    assert "a&lt;b&amp;c</b>" in drawn
    assert "a<b&c" not in drawn


@pytest.mark.parametrize("where", ["hidden", "in flight"])
def test_the_fourth_column_follows_the_tracker_rather_than_the_view(
    tmp_path: Path, where: str
) -> None:
    """Protects the layout from shifting when the data card leaves the columns.

    The short view hides 90504, which nothing ranks, and a session holding it
    puts it in the In flight section instead. Either way the tracker still
    holds a ``data`` card, so the column stays, empty, and the note says
    nothing about a column with no card in it.
    """
    docs = _data_docs()
    page = PAGE
    if where == "in flight":
        docs["working"]["items"] = [{"n": 90504, "kind": "build"}]
        page = _show_all_page(tmp_path)
    ids = draw(tmp_path, docs, page=page)
    assert ids["board"]["html"].count('<div class="col k') == 4
    assert "data" in ids["board"]["classes"]
    assert 'data-n="90504"' not in ids["board"]["html"]
    assert '<span class="c">0</span>' in _column(ids, 3)
    assert "fourth column" not in text(ids, "boardnote")


def test_a_view_with_no_fetch_says_it_has_no_copy(tmp_path: Path) -> None:
    """Protects the page on a host that cannot fetch the board.

    The page used to fall back on a copy of the board built into it. That copy
    is gone, so the banner has to say the page carries none rather than drawing
    an empty board as if it were the live one.
    """
    ids = run_without_fetch(tmp_path)
    banner = text(ids, "source")
    assert banner.startswith("Showing no board data.")
    assert "This view cannot reach the live board" in banner
    assert "the page carries no copy of its own" in banner
    assert_no_board_data(ids)


def test_a_board_with_no_sections_says_the_board_is_empty(tmp_path: Path) -> None:
    """Protects the page from a board.json holding none of the six sections.

    Every section missing gets its own sentence rather than a list naming all
    six.
    """
    ids = draw(tmp_path, dict.fromkeys(SECTIONS))
    banner = text(ids, "source")
    assert banner == "Showing no board data. The live board holds no section yet."
    assert_no_board_data(ids)


def test_six_valid_sections_draw_the_live_board(tmp_path: Path) -> None:
    """Protects the path every viewer takes once the file holds a board.

    Fixture issue 90501 has an open pull request, so it belongs in flight and nowhere
    else. Fixture issue 90502 is the one card the fixture ranks, so the default view draws
    it in the build order and hides the other three.
    """
    ids = draw(tmp_path, fixture_docs())
    assert ids["source"]["html"] == ""
    assert ids["source"]["hidden"]
    for element in CONTENT:
        assert not ids[element]["hidden"], f"{element} is hidden on a live board"
    assert text(ids, "strip").startswith("5 open issues")
    assert cards(ids, "flow") == {90501}
    assert cards(ids, "board") == {90502}
    assert "3 other open issues are not in the priority order" in text(ids, "more")


def _card_tag(ids: dict, element: str, n: int) -> str:
    """The opening tag of one card, which carries its classes and its label."""
    raw = ids.get(element, {}).get("html", "")
    found = re.search(r'<div class="tk[^"]*" data-n="' + str(n) + r'"[^>]*>', raw)
    assert found, f"no card for {n} in {element}"
    return found.group(0)


@pytest.mark.parametrize("state", ["merged", "closed"])
def test_a_landed_part_of_pull_request_leaves_its_card_free(tmp_path: Path, state: str) -> None:
    """Protects the free list from a pull request that is no longer open.

    A pull request merged as ``Part of`` leaves its issue open for what it did
    not do. A board note reading any ``prs`` entry as work written and waiting
    on a review would hold such a card back from the free list for a reason
    that is not true of it. Fixture issue 90505 is made ready and ranked here so the default
    view draws it, and fixture issue 90504, a decision, carries the same kind
    of pull request so its kind word can be read. Fixture issue 90503 gets a
    finished plan and one more such pull request. An open branch hides the plan
    marker, and a landed one must not, since the card then sits under "Planned,
    no builder" and a missing marker there would contradict its own column.
    """
    docs = fixture_docs()
    for card in docs["tracker"]["items"]:
        if card["n"] in (90503, 90505):
            card["needs"] = []
    docs["next"]["items"] += [
        {"issue": 90505, "band": 3, "ready": "build", "why": "Its remainder is still to write."},
        {"issue": 90504, "band": 3, "ready": "decide", "why": "Its scope is still the owner's."},
    ]
    docs["planned"]["items"].append({"n": 90503, "passes": 2, "ready": "build"})
    for pr, issue in ((90602, 90505), (90603, 90504), (90604, 90503)):
        docs["prs"]["items"].append(
            {
                "pr": pr,
                "issue": issue,
                "state": state,
                "linked": False,
                "partOf": True,
                "reviewed": True,
                "review": "review posted",
                "rollup": [["test", "success"]],
            }
        )
    ids = draw(tmp_path, docs)

    assert cards(ids, "flow") == {90501, 90503}
    assert {90504, 90505} <= cards(ids, "board")
    note = text(ids, "boardnote")
    assert "#90505" in note.split(" free for a session to take today")[1].split(".")[0]
    assert "waiting on a review" not in note
    assert "a pull request carries it" not in text(ids, "key")
    landed = _card_tag(ids, "board", 90505)
    assert "has-pr" not in landed
    assert f"Pull request 90602 is {state} against it." in landed
    assert "plan-build" in _card_tag(ids, "flow", 90503)
    # The fixture's open branch on 90501 is in flight, so its legend explains
    # the border while no card on the board below draws one.
    assert "a pull request carries it" in text(ids, "flowkey")
    decision = _card_tag(ids, "board", 90504)
    assert "It needs a decision, not a session." in decision
    assert "needs a decision, not a session" in text(ids, "board")
    assert "PR #90602" in text(ids, "board")

    # With the fixture's one open branch gone, nothing in flight is carried by a
    # pull request, so that legend's entry has no card to explain.
    docs["prs"]["items"] = [p for p in docs["prs"]["items"] if p["state"] != "open"]
    ids = draw(tmp_path, docs)
    assert 90503 in cards(ids, "flow")
    assert "a pull request carries it" not in text(ids, "flowkey")


def test_an_open_branch_beside_a_landed_one_still_holds_its_card(tmp_path: Path) -> None:
    """Protects what an open pull request does, from the fix for landed ones.

    Fixture issue 90501 gets a merged ``Part of`` listed ahead of its open
    pull request. The card stays in flight with the border an open branch
    draws, and its label names the open one, which is the branch a reader acts
    on, rather than whichever entry happens to come first in ``prs``. It also
    gets a finished plan, and the open branch alone must hide the plan marker,
    since no session is on the card to hide it instead. The flow note must
    give the open branch's reason for the card and count one branch, not two.
    """
    docs = fixture_docs()
    docs["planned"]["items"].append({"n": 90501, "passes": 2, "ready": "build"})
    landed = {
        "pr": 90605,
        "issue": 90501,
        "state": "merged",
        "linked": False,
        "partOf": True,
        "reviewed": True,
        "review": "review posted",
        "rollup": [["test", "success"]],
    }
    docs["prs"]["items"].insert(0, landed)
    ids = draw(tmp_path, docs)
    assert cards(ids, "flow") == {90501}
    tag = _card_tag(ids, "flow", 90501)
    assert "has-pr" in tag
    assert "plan-" not in tag
    assert "Pull request 90601 is open against it." in tag
    # The merged entry carries a review, so a note reading it would not call
    # the card unreviewed, and counting it as a branch would report two
    # branches racing to merge.
    flownote = text(ids, "flownote")
    assert "#90501 is written and unreviewed" in flownote
    assert "more than one open branch" not in flownote


def _pull(pr: int, issue: int, state: str, *, linked: bool, part_of: bool) -> dict:
    """One ``prs`` entry with a posted review and a green check."""
    return {
        "pr": pr,
        "issue": issue,
        "state": state,
        "linked": linked,
        "partOf": part_of,
        "reviewed": True,
        "review": "review posted",
        "rollup": [["test", "success"]],
    }


def _pr_line(ids: dict, element: str, pr: int) -> str:
    """The text of the line a card draws for one pull request."""
    raw = ids.get(element, {}).get("html", "")
    found = re.search(
        r'<div class="pr">(?:(?!</div>).)*PR #' + str(pr) + r"<(?:(?!</div>).)*</div>", raw, re.S
    )
    assert found, f"no line for PR {pr} in {element}"
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", found.group(0)))).strip()


@pytest.mark.parametrize("linked", [False, True])
def test_a_merged_pull_request_with_no_part_of_holds_its_card_for_a_close_by_hand(
    tmp_path: Path, linked: bool
) -> None:
    """Protects the rule for a pull request merged with no ``Part of``.

    A pull request merged with no ``Part of`` was meant to close its issue, so
    its card has nothing left for a session except a close by hand. Freeing it
    would offer finished work to the next session. That holds whether or not
    GitHub registered the link, since a linked one still drawn means the
    tracker has not caught up. Fixture issue 90505 is ranked and free of
    blockers so the free list can be read for it. Fixture issue 90504, a
    decision, carries one so its kind word can be read. Fixture issue 90503
    has a finished plan, so it would sit under "Planned, no builder", whose
    note calls a card there free for anyone to pick up.
    """
    docs = fixture_docs()
    for card in docs["tracker"]["items"]:
        if card["n"] in (90503, 90505):
            card["needs"] = []
    docs["next"]["items"] += [
        {"issue": 90505, "band": 3, "ready": "build", "why": "Only its close is left."},
        {"issue": 90504, "band": 3, "ready": "decide", "why": "Its scope is still the owner's."},
        {"issue": 90503, "band": 3, "ready": "build", "why": "Only its close is left."},
    ]
    docs["planned"]["items"].append({"n": 90503, "passes": 2, "ready": "build"})
    for pr, issue in ((90602, 90505), (90603, 90504), (90604, 90503)):
        docs["prs"]["items"].append(_pull(pr, issue, "merged", linked=linked, part_of=False))
    ids = draw(tmp_path, docs)

    assert cards(ids, "flow") == {90501}
    assert "free for anyone to pick up" not in text(ids, "flownote")
    note = text(ids, "boardnote")
    free = note.split(" free for a session to take today")[1].split(".")[0]
    assert "#90505" not in free
    assert "#90503" not in free
    assert "have merged and need only closing by hand" in note
    assert "waiting on a review" not in note
    assert "plan-" not in _card_tag(ids, "board", 90503)
    assert "It needs a decision, not a session." not in _card_tag(ids, "board", 90504)
    assert "needs a decision, not a session" not in text(ids, "board")
    assert "merged" in _pr_line(ids, "board", 90602).split()


@pytest.mark.parametrize("part_of", [False, True])
@pytest.mark.parametrize("linked", [False, True])
def test_a_closed_pull_request_says_closed_and_frees_its_card(
    tmp_path: Path, linked: bool, part_of: bool
) -> None:
    """Protects a closed pull request's line from reading as an open one.

    A closed entry stays in ``prs`` while its issue is open. Its line used to
    repeat the review text it carried when it closed, and an unlinked one went
    on saying what merging would do, about a pull request that never will.
    """
    docs = fixture_docs()
    for card in docs["tracker"]["items"]:
        if card["n"] == 90505:
            card["needs"] = []
    docs["next"]["items"].append({"issue": 90505, "band": 3, "ready": "build", "why": "x"})
    docs["prs"]["items"].append(_pull(90602, 90505, "closed", linked=linked, part_of=part_of))
    ids = draw(tmp_path, docs)

    line = _pr_line(ids, "board", 90602)
    assert "closed" in line.split()
    assert "review posted" not in line
    assert "merging" not in line
    assert "stays open" not in line
    note = text(ids, "boardnote")
    assert "#90505" in note.split(" free for a session to take today")[1].split(".")[0]


@pytest.mark.parametrize("kind", ["build", "decompose"])
def test_a_session_beside_a_landed_part_of_is_not_on_a_branch(tmp_path: Path, kind: str) -> None:
    """Protects the label's account of a session from a pull request that merged.

    A session on a card whose ``Part of`` has merged is writing the remainder,
    and no branch of its exists yet. The label said the session was still on
    the branch, or still revising the plan, whenever any ``prs`` entry stood
    against the card.
    """
    docs = fixture_docs()
    for card in docs["tracker"]["items"]:
        if card["n"] == 90505:
            card["needs"] = []
    docs["prs"]["items"].append(_pull(90602, 90505, "merged", linked=False, part_of=True))
    docs["working"]["items"].append({"n": 90505, "kind": kind})
    ids = draw(tmp_path, docs)

    assert 90505 in cards(ids, "flow")
    tag = _card_tag(ids, "flow", 90505)
    session = "build session" if kind == "build" else "decompose loop"
    assert f"A {session} is working it." in tag
    assert "still on the branch" not in tag
    assert "still revising its plan" not in tag


@pytest.mark.parametrize("missing", SECTIONS)
def test_one_missing_section_is_named_and_draws_nothing(tmp_path: Path, missing: str) -> None:
    """Protects a board whose file holds five of the six sections.

    The page goes live only on all six, so a partial set names what is missing
    and draws no board, rather than claiming to show a copy it no longer has.
    """
    docs = fixture_docs()
    docs[missing] = None
    ids = draw(tmp_path, docs)
    banner = text(ids, "source")
    assert banner == f"Showing no board data. The live board is missing {missing}."
    assert_no_board_data(ids)


def test_every_missing_section_is_named(tmp_path: Path) -> None:
    """Protects the banner's list when more than one section is missing.

    An earlier page named only the last section reported absent, so a board
    missing two sections told the reader about one of them.
    """
    docs = fixture_docs()
    docs["prs"] = None
    docs["next"] = None
    ids = draw(tmp_path, docs)
    banner = text(ids, "source")
    assert banner == "Showing no board data. The live board is missing prs and next."
    assert_no_board_data(ids)


def test_a_bad_section_before_any_live_data_draws_nothing(tmp_path: Path) -> None:
    """Protects the shape check when there is no earlier board to keep.

    A tracker item without ``needs`` would crash the redraw, so the section is
    refused. With no live data seen yet, nothing is left to show.
    """
    docs = fixture_docs()
    del docs["tracker"]["items"][0]["needs"]
    ids = draw(tmp_path, docs)
    banner = text(ids, "source")
    assert banner.startswith("Showing no board data.")
    assert "section is missing fields this page needs" in banner
    assert_no_board_data(ids)


def test_a_first_draw_that_throws_leaves_no_board_data(tmp_path: Path) -> None:
    """Protects the strip when the first live draw fails partway.

    ``usableSection`` leaves ``after`` unchecked, so a tracker item with a
    number there passes the check and throws while the build order draws, after
    the strip has drawn. The page rolls back to no data, and the strip must not
    keep that draw's count beside a banner saying no board data is shown.
    """
    docs = fixture_docs()
    docs["tracker"]["items"][0]["after"] = 5
    ids = draw(tmp_path, docs)
    banner = text(ids, "source")
    assert banner.startswith("Live updates stopped (a live section could not be drawn).")
    assert text(ids, "strip") == ""
    # The build order drew part of itself before throwing, inside a section the
    # page then hides, so no viewer sees it.
    for element in CONTENT:
        assert ids[element]["hidden"], f"{element} is not hidden"


def test_live_data_lost_afterwards_stays_on_screen(tmp_path: Path) -> None:
    """Protects the last live board when a section disappears after it drew.

    The board stays drawn, and the banner says updates stopped and that what is
    shown is the last live data.
    """
    lost = fixture_docs()
    lost["state"] = None
    ids, _ = run_fetch_page(tmp_path, [served(fixture_docs()), served(lost)])
    banner = text(ids, "source")
    assert banner.startswith("Live updates stopped (board.json is missing state).")
    assert "What is shown is the last live data" in banner
    assert cards(ids, "flow") == {90501}
    assert not ids["flightsec"]["hidden"]


def test_a_live_board_still_loading_says_so_at_once(tmp_path: Path) -> None:
    """Protects the view between opening the page and the first answer.

    The page carries no copy, so a viewer would see a blank page until the
    fetch answers. The banner says the board has not arrived yet instead.
    """
    ids, _ = run_fetch_page(tmp_path, [{"never": True}])
    assert text(ids, "source") == (
        "Showing no board data. The live board has not arrived yet, "
        "and the page carries no copy of its own."
    )
    assert_no_board_data(ids)


def test_a_draw_that_throws_after_live_data_keeps_the_last_board(tmp_path: Path) -> None:
    """Protects the last good board when a later write breaks the drawing code.

    The banner says what is shown is the last live data, so the board must
    still be drawn rather than hidden behind that claim.
    """
    broken = fixture_docs()["tracker"]
    for item in broken["items"]:
        item["after"] = 7
    board = fixture_docs()
    board["tracker"] = broken
    ids, _ = run_fetch_page(tmp_path, [served(fixture_docs()), served(board)])
    banner = text(ids, "source")
    assert banner.startswith("Live updates stopped (a live section could not be drawn).")
    assert "What is shown is the last live data" in banner
    assert not ids["flightsec"]["hidden"]
    assert cards(ids, "flow") == {90501}


def test_no_tracked_file_links_to_a_claude_artifact() -> None:
    """Protects every machine from a board address only one account can reach.

    A claude.ai artifact belongs to one account, so an address written into
    this repository points every machine at a page that a machine signed in
    elsewhere cannot open, which is how a board kept as an artifact was once
    lost. The board lives on GitHub Pages, and nothing in the repository needs
    an artifact's address. The
    pattern is assembled from pieces so this file does not match itself.
    """
    host = re.escape("claude" + ".ai/")
    pattern = re.compile((host + r"(?:code/|public/)?" + "arti" + r"facts?/").encode())
    listed = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO_ROOT, capture_output=True, check=True
    ).stdout
    hits = []
    for name in filter(None, listed.decode().split("\0")):
        path = REPO_ROOT / name
        if path.is_file() and pattern.search(path.read_bytes()):
            hits.append(name)
    assert hits == []


def test_the_page_links_its_icon_and_the_icon_is_one() -> None:
    """Protects the board's tab from looking like every other page's.

    Several boards are often open side by side, so the board has an icon of
    its own. The link sits in the head, where a browser looks for it, and the
    file beside the page has to be an icon a browser can read at tab size.
    An ICO file opens with a six-byte header, reserved zero then type 1 then
    a count, and a sixteen-byte directory entry per image whose first byte is
    the width, with 0 meaning 256. Each entry ends with the image's size and
    its offset, and a file cut short keeps a whole directory, so each image is
    checked to lie inside the file.
    """
    page = PAGE.read_text(encoding="utf-8")
    head = page.split("</head>", 1)[0]
    assert '<link rel="icon" href="favicon.ico" sizes="any">' in head
    icon = (SKILL_DIR / "favicon.ico").read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", icon, 0)
    assert (reserved, kind) == (0, 1)
    entries = [icon[6 + 16 * i : 22 + 16 * i] for i in range(count)]
    assert sorted(entry[0] or 256 for entry in entries) == [16, 32, 48, 256]
    for entry in entries:
        size, offset = struct.unpack_from("<II", entry, 8)
        assert offset + size <= len(icon)


def test_an_open_branch_still_suppresses_what_it_always_did(tmp_path: Path) -> None:
    """Protects the open-branch half of each condition the landed fix rewrote.

    Fixture issue 90504, a decision, gets a finished plan, an open pull request
    and a build session still on it. Each of the four things an open branch
    decides on a card is read: the kind word and its sentence go, the plan
    marker goes, and the label says the build session is still on the branch.
    """
    docs = fixture_docs()
    docs["planned"]["items"].append({"n": 90504, "passes": 2, "ready": "decide"})
    docs["prs"]["items"].append(_pull(90606, 90504, "open", linked=True, part_of=False))
    docs["working"]["items"].append({"n": 90504, "kind": "build"})
    ids = draw(tmp_path, docs)

    assert 90504 in cards(ids, "flow")
    tag = _card_tag(ids, "flow", 90504)
    assert "It needs a decision, not a session." not in tag
    assert "needs a decision, not a session" not in text(ids, "flow")
    assert "plan-" not in tag
    assert "Its build session is still on the branch." in tag


@pytest.mark.parametrize("state", ["open", "merged"])
def test_the_flow_legend_explains_a_re_measured_plan_only_where_a_card_draws_it(
    tmp_path: Path, state: str
) -> None:
    """Protects the flow legend from glossing a plan marker no card draws.

    Fixture issue 90503 gets a finished plan, a decompose loop on it and a pull
    request, either open or merged with no ``Part of``. Either one suppresses
    the plan marker, so the legend has nothing to explain. It used to ask
    ``PLANNED`` rather than the marker and explained "a second loop re-measuring
    it" anyway. With the pull request gone, the card draws the marker and the
    entry comes back, which shows the test can see it.
    """
    docs = fixture_docs()
    docs["planned"]["items"].append({"n": 90503, "passes": 2, "ready": "build"})
    docs["working"]["items"].append({"n": 90503, "kind": "decompose"})
    docs["prs"]["items"].append(_pull(90602, 90503, state, linked=False, part_of=False))
    ids = draw(tmp_path, docs)

    assert 90503 in cards(ids, "flow")
    assert "plan-" not in _card_tag(ids, "flow", 90503)
    flowkey = text(ids, "flowkey")
    assert "a session is on it now" in flowkey
    assert "a second loop re-measuring it" not in flowkey

    docs["prs"]["items"] = [p for p in docs["prs"]["items"] if p["pr"] != 90602]
    ids = draw(tmp_path, docs)
    assert "plan-build" in _card_tag(ids, "flow", 90503)
    assert "a second loop re-measuring it" in text(ids, "flowkey")


@pytest.mark.parametrize(("state", "part_of"), [("closed", False), ("merged", True)])
def test_the_label_names_the_pull_request_that_holds_the_card(
    tmp_path: Path, state: str, part_of: bool
) -> None:
    """Protects the label from naming a pull request that does not hold the card.

    Fixture issue 90505 gets a closed pull request, or a merged ``Part of``,
    listed ahead of one merged with no ``Part of``. Only that last one holds
    the card for a close by hand, so the label names it, rather than whichever
    entry ``prs`` lists first or the first one that merged.
    """
    docs = fixture_docs()
    for card in docs["tracker"]["items"]:
        if card["n"] == 90505:
            card["needs"] = []
    docs["next"]["items"].append({"issue": 90505, "band": 3, "ready": "build", "why": "x"})
    docs["prs"]["items"] += [
        _pull(90602, 90505, state, linked=False, part_of=part_of),
        _pull(90603, 90505, "merged", linked=False, part_of=False),
    ]
    ids = draw(tmp_path, docs)

    tag = _card_tag(ids, "board", 90505)
    assert "Pull request 90603 is merged against it." in tag
    assert "Pull request 90602" not in tag


def _show_all_page(tmp_path: Path) -> Path:
    """A copy of the page that reads its show-all setting as on.

    The stub has no ``localStorage``, so the page's own lookup fails and it
    draws the short view. A deferred card is in the short view only through
    the ranking, which leaves it out on purpose, so reading one needs this.
    """
    page = tmp_path / "board-all.html"
    shim = 'var localStorage = { getItem: function () { return "1"; }, setItem: function () {} };'
    page.write_text(
        PAGE.read_text(encoding="utf-8").replace("<script>", "<script>\n" + shim, 1),
        encoding="utf-8",
    )
    return page


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("decision", "need a decision rather than a session"),
        ("deferred", "be deferred on purpose"),
        ("parent", "be a parent whose children carry the work"),
    ],
)
def test_a_card_held_for_a_close_by_hand_gives_no_kind_reason(
    tmp_path: Path, kind: str, reason: str
) -> None:
    """Protects the board note's reasons from a kind the card no longer shows.

    Fixture issue 90504 is the only card in the first column, given each kind
    in turn. A pull request merged against it with no ``Part of`` hides its
    kind word, so the note holds it for the close by hand and gives no reason
    drawn from its kind. Without the pull request the kind reason returns,
    which shows the test can see it.
    """
    page = _show_all_page(tmp_path)
    docs = fixture_docs()
    for card in docs["tracker"]["items"]:
        if card["n"] == 90504:
            card["kind"] = kind
    docs["prs"]["items"].append(_pull(90602, 90504, "merged", linked=False, part_of=False))
    ids = draw(tmp_path, docs, page=page)

    note = text(ids, "boardnote")
    assert "out of 1 in the first column" in note
    assert "have merged and need only closing by hand" in note
    assert reason not in note

    docs["prs"]["items"] = [p for p in docs["prs"]["items"] if p["pr"] != 90602]
    ids = draw(tmp_path, docs, page=page)
    assert reason in text(ids, "boardnote")


def test_a_planned_card_held_for_a_close_by_hand_keeps_its_plan_position(
    tmp_path: Path,
) -> None:
    """Protects the sort's decision to read ``PLANNED`` rather than the marker.

    Fixture issues 90503 and 90505 both sit in the first column, and the
    ranking puts 90505 first. 90503 has a finished plan and a pull request
    merged with no ``Part of``, so it draws no plan marker. The sort still
    puts it first, because a card keeps its position whether or not its
    marker is drawn, which the comment on ``landed`` records as accepted.
    """
    docs = fixture_docs()
    for card in docs["tracker"]["items"]:
        if card["n"] in (90503, 90505):
            card["needs"] = []
    docs["next"]["items"] += [
        {"issue": 90505, "band": 2, "ready": "build", "why": "x"},
        {"issue": 90503, "band": 3, "ready": "build", "why": "Only its close is left."},
    ]
    docs["planned"]["items"].append({"n": 90503, "passes": 2, "ready": "build"})
    docs["prs"]["items"].append(_pull(90602, 90503, "merged", linked=False, part_of=False))
    ids = draw(tmp_path, docs)

    raw = ids["board"]["html"]
    assert "plan-" not in _card_tag(ids, "board", 90503)
    assert raw.index('data-n="90503"') < raw.index('data-n="90505"')


def _with_needs(docs: dict, needs: dict[int, list[int]]) -> dict:
    """The fixture with some cards' ``needs`` replaced."""
    for card in docs["tracker"]["items"]:
        if card["n"] in needs:
            card["needs"] = needs[card["n"]]
    return docs


def test_a_card_waiting_on_two_issues_is_not_called_behind_one_thing(tmp_path: Path) -> None:
    """Protects the depth sentence from reading as a count of blockers.

    A card can wait on two open issues that wait on nothing. A note saying
    nothing sits behind more than one thing, under a column saying one thing
    has to land first, then reads as a false count of blockers. Fixture
    issue 90505 is given the same shape here, waiting on 90501 and 90504, and
    90503 is cleared so that no chain runs two steps.
    """
    docs = _with_needs(fixture_docs(), {90503: [], 90505: [90501, 90504]})
    ids = draw(tmp_path, docs, page=_show_all_page(tmp_path))

    note = text(ids, "boardnote")
    assert "more than one thing" not in note
    assert (
        "No card waits on an issue that waits on another, so none is more than 1 step behind."
        in note
    )
    assert "#90505 waits on 2 open issues at once, #90501 and #90504." in note
    board = text(ids, "board")
    assert "one thing has to land first" not in board
    for phrase in (
        "One step behind",
        "what these wait on waits on no open issue",
        "Two steps behind or more",
        "something these wait on waits on another",
    ):
        assert phrase in board
    raw = ids["board"]["html"]
    second = raw.split('<div class="col k1')[1].split('<div class="col k2')[0]
    assert 'data-n="90505"' in second


@pytest.mark.parametrize(
    ("needs", "sentence"),
    [
        ({}, "2 cards wait on an issue that waits on another, and the deepest is 2 steps behind."),
        (
            {90504: [90503]},
            "3 cards wait on an issue that waits on another, and the deepest is 3 steps behind.",
        ),
    ],
)
def test_the_depth_sentence_names_the_longest_chain(
    tmp_path: Path, needs: dict, sentence: str
) -> None:
    """Protects the deep branch from calling two steps the deepest there is.

    The fixture chains 90503 and 90505 behind 90502, which waits on 90501, so
    its longest chain is two steps. Putting 90504 behind 90503 makes it three,
    which the sentence used to call "the deepest the graph goes" at two. The
    short view draws only 90502, so it counts the hidden cards and says so.
    """
    docs = _with_needs(fixture_docs(), needs)
    ids = draw(tmp_path, docs, page=_show_all_page(tmp_path))
    note = text(ids, "boardnote")
    assert sentence in note
    assert "Counting the hidden issues" not in note.split(sentence)[0]

    ids = draw(tmp_path, docs)
    assert "Counting the hidden issues, " + sentence in text(ids, "boardnote")


def test_several_cards_waiting_on_several_issues_are_each_named(tmp_path: Path) -> None:
    """Protects the plural branch and the pointer at cards the short view hides.

    Fixture issues 90503 and 90505 each wait on two open issues here, and the
    short view draws neither, so the note names both and says they are hidden.
    """
    docs = _with_needs(fixture_docs(), {90503: [90502, 90504], 90505: [90501, 90504]})
    ids = draw(tmp_path, docs, page=_show_all_page(tmp_path))
    note = text(ids, "boardnote")
    assert "#90503 and #90505 each wait on more than one open issue." in note
    assert "hidden in this view" not in note

    ids = draw(tmp_path, docs)
    assert "#90503 and #90505 are hidden in this view" in text(ids, "boardnote")


def test_a_board_where_nothing_waits_says_no_depth(tmp_path: Path) -> None:
    """Protects the empty branch, where no card waits on any open issue.

    The second and third columns are then empty, so the note gives no depth at
    all, and the freeing clause is what says nothing waits on anything.
    """
    docs = _with_needs(fixture_docs(), {90502: [], 90503: [], 90505: []})
    ids = draw(tmp_path, docs, page=_show_all_page(tmp_path))
    note = text(ids, "boardnote")
    assert "behind." not in note
    assert "waits on an issue that waits on another" not in note
    assert "No card here is waiting on another" in note


@pytest.mark.parametrize("show_all", [False, True], ids=["short view", "full view"])
def test_a_board_where_nothing_waits_points_at_no_card(tmp_path: Path, show_all: bool) -> None:
    """Protects the two pointers from naming every card when nothing frees anything.

    With every ``needs`` empty, each card frees no other, so the cards tied at
    the top are all of them. The note used to say no card was waiting and then
    point at fixture issue 90501 in flight, and in the short view at 90503,
    90504 and 90505 as hidden, as though each one freed the most. Neither
    pointer names a card here, and the freeing clause still speaks.
    """
    docs = _with_needs(fixture_docs(), {n: [] for n in (90501, 90502, 90503, 90504, 90505)})
    page = _show_all_page(tmp_path) if show_all else PAGE
    note = text(draw(tmp_path, docs, page=page), "boardnote")
    assert "No card here is waiting on another" in note
    assert "rather than in a column here" not in note
    assert "hidden in this view" not in note


@pytest.mark.parametrize("show_all", [False, True], ids=["short view", "full view"])
def test_the_card_freeing_the_most_is_pointed_at_in_flight(tmp_path: Path, show_all: bool) -> None:
    """Protects the in-flight pointer on a board where something waits.

    In the fixture as shipped, issue 90501 has an open branch and frees 90502,
    90503 and 90505, so it frees the most while the In flight section draws
    it. The note names it and says where it is, in either view.
    """
    page = _show_all_page(tmp_path) if show_all else PAGE
    note = text(draw(tmp_path, fixture_docs(), page=page), "boardnote")
    assert "#90501 is the single card whose landing frees the most" in note
    assert "#90501 is in the In flight section above rather than in a column here." in note


@pytest.mark.parametrize("show_all", [False, True], ids=["short view", "full view"])
def test_a_card_freeing_the_most_in_a_column_is_not_pointed_at_in_flight(
    tmp_path: Path, show_all: bool
) -> None:
    """Protects the in-flight pointer from naming a card the columns drew.

    With pull request 90601 taken out of the fixture, issue 90501 has no open
    branch, so a column draws it while it still frees 90502, 90503 and 90505.
    It is also ranked, because the short view draws only ranked cards and would
    otherwise hide it. The note names it as freeing the most and says nothing
    about the In flight section, in either view.
    """
    docs = fixture_docs()
    docs["prs"]["items"] = [p for p in docs["prs"]["items"] if p["issue"] != 90501]
    docs["next"]["items"].append(
        {"issue": 90501, "band": 1, "ready": "build", "why": "Nothing it waits on is open."}
    )
    page = _show_all_page(tmp_path) if show_all else PAGE
    ids = draw(tmp_path, docs, page=page)
    note = text(ids, "boardnote")
    _card_tag(ids, "board", 90501)
    assert "#90501 is the single card whose landing frees the most" in note
    assert "rather than in a column here" not in note


def test_a_shallow_graph_says_when_it_counts_hidden_cards(tmp_path: Path) -> None:
    """Protects the shallow branch's qualifier, which the deep branch already had.

    Fixture issue 90503 waits on 90501 here and nothing else waits on anything.
    The short view draws only 90502, so its second column is empty while a
    hidden card sits one step behind. The sentence says it is counting hidden
    cards, and the freeing clause after it then says it is counting them too.
    The clause naming a card with several blockers can sit between the two, so
    the second says which cards it means rather than "them".
    """
    docs = _with_needs(fixture_docs(), {90502: [], 90503: [90501], 90505: []})
    ids = draw(tmp_path, docs)
    note = text(ids, "boardnote")
    assert (
        "Counting the hidden issues, no card waits on an issue that waits on another, "
        "so none is more than 1 step behind."
    ) in note
    assert "Counting the hidden issues too, #90501" in note

    ids = draw(tmp_path, docs, page=_show_all_page(tmp_path))
    assert "Counting the hidden issues" not in text(ids, "boardnote")


@pytest.mark.parametrize(
    ("needs", "card", "line"),
    [
        ({}, 90503, "#90503 · waits on 1 directly and 2 along the whole chain"),
        ({}, 90501, "#90501 · 1 waiting on it directly and 3 along the whole chain"),
        ({90505: [90501, 90504]}, 90505, "#90505 · waits on 2 Clear"),
    ],
)
def test_the_chain_bar_tells_direct_blockers_from_the_chain(
    tmp_path: Path, needs: dict, card: int, line: str
) -> None:
    """Protects the chain bar from counting a whole chain as blockers.

    The fixture chains 90503 behind 90502 behind 90501, so 90503 waits on one
    issue directly and two along the chain, and 90501 has one card waiting on
    it directly and three in all. The bar used to say "waits on 2" for 90503,
    while its own card named one issue. A card whose blockers wait on nothing
    keeps the bare count, since the two numbers agree.
    """
    docs = _with_needs(fixture_docs(), needs)
    ids = draw(tmp_path, docs, page=_show_all_page(tmp_path), click=card)
    assert line in text(ids, "chainbar")


FREE_CLAIM = "can be taken on its own"


def _with_fields(docs: dict, n: int, **fields: object) -> dict:
    """The fixture with one card's fields replaced."""
    for card in docs["tracker"]["items"]:
        if card["n"] == n:
            card.update(fields)
    return docs


def _picked(tmp_path: Path, docs: dict, card: int) -> str:
    """What the chain bar says once a card is picked.

    One call writes both bars, so the In flight copy has to match the build
    order's. A second path writing only one of them would break that.
    """
    ids = draw(tmp_path, docs, page=_show_all_page(tmp_path), click=card)
    said = text(ids, "chainbar")
    assert said == text(ids, "flowchain")
    return said


def _picked_sentence(tmp_path: Path, docs: dict, card: int) -> str:
    """The chain bar's whole sentence once a card is picked, without its button.

    The sentence is the bar's first ``span``, so reading that span lets a test
    compare the whole sentence without also pinning the Clear button's label.
    """
    ids = draw(tmp_path, docs, page=_show_all_page(tmp_path), click=card)
    assert text(ids, "chainbar") == text(ids, "flowchain")
    found = re.match(r"\s*<span>(.*?)</span>", ids["chainbar"]["html"], re.S)
    assert found, ids["chainbar"]["html"]
    return text({"s": {"html": found.group(1)}}, "s")


def _session_on(docs: dict, n: int, kind: str = "build") -> dict:
    docs["working"]["items"].append({"n": n, "kind": kind})
    return docs


def _planned(docs: dict, n: int, ready: str) -> dict:
    docs["planned"]["items"].append({"n": n, "passes": 2, "ready": ready})
    return docs


def _on_branch(kind: str) -> dict:
    """Fixture issue 90501 with 90502's blocker removed and the given kind.

    90501 carries the fixture's open pull request, so with nothing waiting on
    it the chain bar takes the unlinked branch for a card with a branch open.
    """
    return _with_fields(_with_needs(fixture_docs(), {90502: []}), 90501, kind=kind)


def _merged_whole(docs: dict, n: int) -> dict:
    docs["prs"]["items"].append(_pull(90602, n, "merged", linked=False, part_of=False))
    return docs


@pytest.mark.parametrize(
    ("docs", "card", "reason"),
    [
        (
            _with_fields(fixture_docs(), 90504, kind="decision"),
            90504,
            "it needs a decision rather than a session",
        ),
        (_with_fields(fixture_docs(), 90504, kind="deferred"), 90504, "it is deferred on purpose"),
        (
            _with_fields(fixture_docs(), 90504, kind="parent"),
            90504,
            "it is a parent whose children carry the work",
        ),
        (
            _session_on(_with_fields(fixture_docs(), 90504, kind="ready"), 90504),
            90504,
            "it already has somebody on it",
        ),
        (
            _session_on(_with_fields(fixture_docs(), 90504, kind="ready"), 90504, "decompose"),
            90504,
            "it already has somebody on it",
        ),
        (
            _merged_whole(_with_fields(fixture_docs(), 90504, kind="ready"), 90504),
            90504,
            "it has merged and needs only closing by hand",
        ),
        (
            _with_needs(fixture_docs(), {90502: []}),
            90501,
            "it is already written and waiting on a review",
        ),
        (
            _session_on(_with_fields(fixture_docs(), 90504, kind="deferred"), 90504),
            90504,
            "it is deferred on purpose and already has somebody on it",
        ),
        (_on_branch("decision"), 90501, "it is already written and waiting on a review"),
        (_on_branch("deferred"), 90501, "it is already written and waiting on a review"),
        (_on_branch("parent"), 90501, "it is already written and waiting on a review"),
        (
            _merged_whole(
                _planned(_with_fields(fixture_docs(), 90504, kind="ready"), 90504, "decide"), 90504
            ),
            90504,
            "it has merged and needs only closing by hand",
        ),
        (
            _session_on(
                _planned(_with_fields(fixture_docs(), 90504, kind="ready"), 90504, "decide"),
                90504,
                "decompose",
            ),
            90504,
            "it already has somebody on it",
        ),
    ],
    ids=[
        "decision",
        "deferred",
        "parent",
        "session",
        "loop",
        "close-by-hand",
        "open-branch",
        "deferred-with-session",
        "decision-on-branch",
        "deferred-on-branch",
        "parent-on-branch",
        "owner-plan-merged",
        "owner-plan-under-a-loop",
    ],
)
def test_an_unlinked_card_the_board_holds_back_is_not_called_free(
    tmp_path: Path, docs: dict, card: int, reason: str
) -> None:
    """Protects the chain bar from calling a card free that the board holds back.

    The bar used to say any card with no open ``needs`` either way "can be
    taken on its own", reading nothing but ``needs``. Fixture issue 90504 is
    such a card, and the cases give it a kind word saying not to start it, a
    build session, a decompose loop, or a pull request merged with no ``Part
    of``. With 90502's blocker removed, 90501 is one too and carries its open
    pull request. Each reason is the one the board note's free list holds that
    card back for, in the form a sentence about one card takes, and two reasons
    on one card are joined with "and" because both apply to it.

    A card with an open branch draws no kind word, because the branch already
    answered what kind of work it was. So the three cases with a branch give
    only the branch as the reason, whatever the kind, and the bar gives no
    reason the card itself withholds. A plan whose one question is the owner's
    is a reason only where the card draws that marker, so the last two cases,
    one merged with no ``Part of`` and one under a decompose loop, give only
    the reason each already has.
    """
    said = _picked(tmp_path, docs, card)
    assert FREE_CLAIM not in said
    assert (
        f"#{card} is linked to nothing else here, but it is not free to take, because {reason}."
        in said
    )


def test_an_unlinked_card_with_nothing_holding_it_can_be_taken_on_its_own(
    tmp_path: Path,
) -> None:
    """Protects the free claim where it is true, so a fix cannot simply delete it.

    Fixture issue 90504 as ordinary work, with no session and no pull request,
    is the one card the board note lists as free, and the bar says the same.
    """
    docs = _with_fields(fixture_docs(), 90504, kind="ready")
    ids = draw(tmp_path, docs, page=_show_all_page(tmp_path), click=90504)
    assert "out of 1 in the first column: #90504." in text(ids, "boardnote")
    said = _picked(tmp_path, docs, 90504)
    assert "#90504 is linked to nothing else here, so it can be taken on its own." in said


@pytest.mark.parametrize("kind", ["unlisted", "data"])
def test_an_unlinked_card_of_no_listed_kind_says_only_what_its_links_show(
    tmp_path: Path, kind: str
) -> None:
    """Protects the bar from claiming freedom for a kind the free list never reads.

    A card blocked on data, or of a kind no row of the board's reasons names,
    such as one a later generator adds before the page learns it, is not
    ``ready``, so the free list turns it down, and no reason applies either.
    The bar says what the links show and stops.
    """
    docs = _with_fields(fixture_docs(), 90504, kind=kind)
    said = _picked(tmp_path, docs, 90504)
    assert "#90504 is linked to nothing else here." in said
    assert FREE_CLAIM not in said
    assert "because" not in said


@pytest.mark.parametrize(
    ("ready", "line"),
    [
        ("build", "#90504 is linked to nothing else here, so it can be taken on its own."),
        (
            "decide",
            "#90504 is linked to nothing else here, but it is not free to take, "
            "because it waits on a question only the owner can answer.",
        ),
    ],
    ids=["ready-to-build", "waits-on-the-owner"],
)
def test_a_planned_card_waiting_on_the_owner_is_not_called_free(
    tmp_path: Path, ready: str, line: str
) -> None:
    """Protects the chain bar from contradicting the In flight note on a plan.

    Fixture issue 90504 as ordinary work gets a finished plan and nothing on
    it, so it sits under "Planned, no builder". With one question left for the
    owner, the In flight note says it waits on a question only the owner can
    answer, and the bar used to call it free to take on its own anyway. A plan
    ready to build is the control, where both say the card is free.
    """
    docs = _planned(_with_fields(fixture_docs(), 90504, kind="ready"), 90504, ready)
    said = _picked(tmp_path, docs, 90504)
    assert line in said
    flownote = text(draw(tmp_path, docs), "flownote")
    if ready == "decide":
        assert "#90504 is planned, and waits on a question only the owner can answer" in flownote
    else:
        assert "#90504 is planned and free for anyone to pick up" in flownote


@pytest.mark.parametrize(
    ("kind", "ready", "reason"),
    [
        ("decision", "build", "needs a decision rather than a session"),
        ("deferred", "build", "is deferred on purpose"),
        ("parent", "build", "is a parent whose children carry the work"),
        (
            "deferred",
            "decide",
            "is deferred on purpose and waits on a question only the owner can answer",
        ),
    ],
    ids=["decision", "deferred", "parent", "deferred-and-owner"],
)
def test_a_planned_card_of_a_held_kind_is_not_called_free_in_flight(
    tmp_path: Path, kind: str, ready: str, reason: str
) -> None:
    """Protects the In flight note from calling a planned card free that its kind holds back.

    Fixture issue 90504 gets a kind word saying not to start it, and a finished
    plan with nothing on it. So it sits under "Planned, no builder". The note
    used to read only whether the plan waited on the owner, so it called the
    card "planned and free for anyone to pick up" while the chain bar said it
    was not free to take. The note now gives the reasons
    the bar gives, in the same words, and both are pinned here so neither can
    drift from the other.
    """
    docs = _planned(_with_fields(fixture_docs(), 90504, kind=kind), 90504, ready)
    flownote = text(draw(tmp_path, docs), "flownote")
    assert "free for anyone to pick up" not in flownote
    assert f"#90504 is planned, and {reason}." in flownote
    said = _picked(tmp_path, docs, 90504)
    assert FREE_CLAIM not in said
    assert f"but it is not free to take, because it {reason}." in said


def test_a_planned_card_of_an_unlisted_kind_is_not_called_free_in_flight(tmp_path: Path) -> None:
    """Protects the note for a kind no row of the board's reasons names.

    A card of such a kind with a finished plan and no open blocker sits under
    "Planned, no builder" as well. `takeable` turns it down while no reason
    holds it, so the chain bar says only what its links show. The note says it
    is not free and gives no reason, rather than calling it free.
    """
    docs = _planned(_with_fields(fixture_docs(), 90504, kind="unlisted"), 90504, "build")
    flownote = text(draw(tmp_path, docs), "flownote")
    assert "free for anyone to pick up" not in flownote
    assert "#90504 is planned, and is not free to take." in flownote
    assert FREE_CLAIM not in _picked(tmp_path, docs, 90504)


def test_a_planned_card_blocked_on_data_is_not_called_free_in_flight(tmp_path: Path) -> None:
    """Protects the note for the one kind no row of the board's reasons names.

    A card blocked on data with a finished plan and no open blocker sits under
    "Planned, no builder" as well. `takeable` turns it down while no reason
    holds it, so the chain bar says only what its links show. The note says it
    is not free and gives no reason, rather than calling it free.
    """
    docs = _planned(_with_fields(fixture_docs(), 90504, kind="data"), 90504, "build")
    flownote = text(draw(tmp_path, docs), "flownote")
    assert "free for anyone to pick up" not in flownote
    assert "#90504 is planned, and is not free to take." in flownote
    assert FREE_CLAIM not in _picked(tmp_path, docs, 90504)


def test_planned_cards_held_for_one_reason_share_a_sentence(tmp_path: Path) -> None:
    """Protects the grouping of held planned cards by the reasons that hold them.

    Fixture issue 90504 is a decision, and 90503 and 90505 are deferred. All
    three get a plan ready to build and nothing open ahead of them, so none is
    free. The two deferred cards share one sentence, which says each of them is
    deferred, and that sentence says "too" because the one before it already
    said a card was planned.
    """
    docs = _with_needs(fixture_docs(), {90503: [], 90505: []})
    docs = _with_fields(docs, 90503, kind="deferred")
    docs = _with_fields(docs, 90505, kind="deferred")
    for n in (90503, 90504, 90505):
        docs = _planned(docs, n, "build")
    flownote = text(draw(tmp_path, docs), "flownote")
    assert (
        "#90504 is planned, and needs a decision rather than a session. "
        "#90503 and #90505 are planned too, and each is deferred on purpose." in flownote
    )


@pytest.mark.parametrize("kind", ["unlisted", "data"])
def test_two_planned_cards_held_for_no_named_reason_share_one_sentence(
    tmp_path: Path, kind: str
) -> None:
    """Protects the plural of the sentence that gives no reason.

    Fixture issues 90504 and 90505 are both blocked on data, or of a kind the
    page does not know, with plans ready to build and nothing open ahead of
    them. No reason names either kind. "Each is not free to take" can be read
    as "not every one is free", so the plural says none of them is.
    """
    docs = _with_needs(fixture_docs(), {90505: []})
    for n in (90504, 90505):
        docs = _planned(_with_fields(docs, n, kind=kind), n, "build")
    flownote = text(draw(tmp_path, docs), "flownote")
    assert "#90504 and #90505 are planned, and none of them is free to take." in flownote


def test_the_in_flight_note_joins_free_and_held_planned_cards(tmp_path: Path) -> None:
    """Protects the joins when free and held planned cards share the column.

    Fixture issues 90503 and 90505 are ordinary work and 90504 is deferred.
    All three get a plan ready to build. The free sentence comes first, so the
    held one says "too", and two free cards take the plural.
    """
    docs = _with_needs(fixture_docs(), {90503: [], 90505: []})
    docs = _with_fields(docs, 90503, kind="ready")
    docs = _with_fields(docs, 90505, kind="ready")
    docs = _with_fields(docs, 90504, kind="deferred")
    for n in (90503, 90504, 90505):
        docs = _planned(docs, n, "build")
    flownote = text(draw(tmp_path, docs), "flownote")
    assert (
        "#90503 and #90505 are planned and free for anyone to pick up. "
        "#90504 is planned too, and is deferred on purpose." in flownote
    )


def _card_text(ids: dict, element: str, n: int) -> str:
    """The rendered text of one card, from its opening tag to the next card or column."""
    raw = ids.get(element, {}).get("html", "")
    start = raw.index(f'data-n="{n}"')
    marks = (raw.find('<div class="tk', start), raw.find('<div class="col', start))
    ends = [i for i in marks if i >= 0]
    return text({"c": {"html": raw[start : min(ends, default=len(raw))]}}, "c")


@pytest.mark.parametrize(
    ("kind", "says"),
    [
        ("ready", "is planned and free for anyone to pick up"),
        ("decision", "is planned, and needs a decision rather than a session"),
        ("deferred", "is planned, and is deferred on purpose"),
        ("parent", "is planned, and is a parent whose children carry the work"),
        ("data", "is planned, and is not free to take"),
        ("unlisted", "is planned, and is not free to take"),
    ],
)
def test_a_planned_card_of_a_held_kind_is_not_called_ready_to_build(
    tmp_path: Path, kind: str, says: str
) -> None:
    """Protects the plan marker and its legend from calling a held card ready to build.

    Fixture issue 90504 gets a finished plan with a ``build`` verdict, nothing
    open ahead of it and nobody on it, so it sits under "Planned, no builder".
    Given a kind that holds it, the In flight note and the chain bar said it
    was not free while the marker under the kind word read "ready to build",
    its label said "It is ready to build." and the legend offered it to a
    builder. The card, its label, the legend and the
    note are pinned together here, so none of them can answer the question
    differently from the others. Ordinary work is the control, where all four
    say the card is free.
    """
    docs = _planned(_with_fields(fixture_docs(), 90504, kind=kind), 90504, "build")
    ids = draw(tmp_path, docs)
    assert 90504 in cards(ids, "flow")
    shown = _card_text(ids, "flow", 90504)
    label = _card_tag(ids, "flow", 90504)
    legend = text(ids, "flowkey")
    flownote = text(ids, "flownote")
    assert "plan complete, 2 passes" in shown
    assert f"#90504 {says}." in flownote
    if kind == "ready":
        assert "plan complete, 2 passes, ready to build" in shown
        assert "It is ready to build." in label
        assert "plan run against the code, ready to hand to a builder" in legend
        assert FREE_CLAIM in _picked(tmp_path, docs, 90504)
    else:
        assert "ready to build" not in shown
        assert "ready to build" not in label
        assert "ready to hand to a builder" not in legend
        assert "plan run against the code, on a card that is not free to take" in legend
        assert FREE_CLAIM not in _picked(tmp_path, docs, 90504)


@pytest.mark.parametrize("kind", ["ready", "deferred"])
def test_a_blocked_planned_card_is_glossed_by_its_blocker(tmp_path: Path, kind: str) -> None:
    """Protects the legend's blocker gloss from the held gloss added beside it.

    Fixture issue 90503 waits on 90502, which is open, so with a finished plan
    it stays on the depth board under its "waits on" line. Every card drawing
    the marker there is blocked, so the legend says a blocker is in front of
    it, whether or not its kind holds it as well, and offers it to no builder.
    """
    docs = _planned(_with_fields(fixture_docs(), 90503, kind=kind), 90503, "build")
    ids = draw(tmp_path, docs, page=_show_all_page(tmp_path))
    assert 90503 in cards(ids, "board")
    legend = text(ids, "key")
    assert "plan run against the code, with a blocker still in front of it" in legend
    assert "work a session can take" not in legend.replace("which a session can take once", "")
    assert "ready to hand to a builder" not in legend
    assert "ready to build" not in _card_text(ids, "board", 90503)


def test_a_free_and_a_held_planned_card_send_the_legend_to_each_card(tmp_path: Path) -> None:
    """Protects the legend's gloss when free and held planned cards share a column.

    Fixture issue 90503 is ordinary work and 90504 is deferred, both with a
    finished plan, a ``build`` verdict and nothing open ahead of them, so both
    sit under "Planned, no builder" and draw the same marker. Offering the
    marker to a builder would hand over the deferred card, and calling it not
    free would withhold the other, so the legend sends the reader to each
    card's own line, where only 90503 reads "ready to build".
    """
    docs = _with_needs(fixture_docs(), {90503: []})
    docs = _with_fields(docs, 90503, kind="ready")
    docs = _with_fields(docs, 90504, kind="deferred")
    for n in (90503, 90504):
        docs = _planned(docs, n, "build")
    ids = draw(tmp_path, docs)
    assert {90503, 90504} <= cards(ids, "flow")
    legend = text(ids, "flowkey")
    assert "plan run against the code, ready to build where its card says so" in legend
    assert "ready to hand to a builder" not in legend
    assert "plan complete, 2 passes, ready to build" in _card_text(ids, "flow", 90503)
    assert "ready to build" not in _card_text(ids, "flow", 90504)


def _owner_card(**fields: object) -> dict:
    """Fixture issue 90501 with its pull request reviewed and green, and ``fields`` set.

    With 90502's blocker removed, 90501 is a card in flight with nothing
    waiting on it, and its branch has nothing left to owe, so it sits under
    "Waiting on your review".
    """
    docs = _with_needs(fixture_docs(), {90502: []})
    docs["prs"]["items"] = [_pull(90601, 90501, "open", linked=True, part_of=False)]
    return _with_fields(docs, 90501, **fields)


@pytest.mark.parametrize(
    ("fields", "line", "says"),
    [
        ({}, None, "and waiting on nothing else."),
        ({"needs": [90504]}, "waits on #90504", "but it waits on #90504."),
        (
            {"after": [90504]},
            "nothing blocks it, and it should land after #90504",
            "but it should land after #90504.",
        ),
        (
            {"needs": [90504], "after": [90503]},
            "waits on #90504 it should also land after #90503",
            "but it waits on #90504 and should also land after #90503.",
        ),
    ],
    ids=["nothing", "needs", "after", "both"],
)
def test_the_owner_sentence_names_what_the_card_waits_on(
    tmp_path: Path, fields: dict, line: str | None, says: str
) -> None:
    """Protects the "Waiting on your review" sentence from contradicting the card above it.

    Fixture issue 90501's pull request is reviewed and green with no session
    on it, so the card is the owner's to merge. The note used to say it was
    "waiting on nothing else" whatever the card said, so a card reading "waits
    on #90504" or "it should land after #90504" was invited to merge. Issue
    584 recorded it. The card stays in the owner's column, because nothing is
    left for a session, and the note names what the card's own line names. A
    card waiting on nothing is the control, where both say so.
    """
    ids = draw(tmp_path, _owner_card(**fields))
    assert cards(ids, "flow") == {90501}
    flownote = text(ids, "flownote")
    shown = _card_text(ids, "flow", 90501)
    assert "#90501 is yours" in flownote
    assert says in flownote
    if line is None:
        assert "waits on" not in shown and "land after" not in shown
    else:
        assert line in shown
        assert "waiting on nothing else" not in flownote


@pytest.mark.parametrize(
    ("rollup", "yours"),
    [
        ([["deploy", "skipped"], ["test", "success"]], True),
        ([["deploy", "skipped"]], False),
        ([["deploy", "neutral"], ["test", "success"]], False),
    ],
    ids=["skipped-beside-a-pass", "only-skipped", "neutral-beside-a-pass"],
)
def test_a_skipped_check_beside_a_pass_hands_the_branch_over(
    tmp_path: Path, rollup: list[list[str]], yours: bool
) -> None:
    """Protects a reviewed branch from being held back by a job that never runs on it.

    A job that runs only on the default branch is skipped on every pull
    request. Read as neither way, it kept every reviewed, green branch out of
    the owner's column. Read as settled, it hands the branch over once
    another check passed, and a branch where every check stood aside stays,
    because nothing built it.
    """
    docs = _owner_card()
    docs["prs"]["items"][0]["rollup"] = rollup
    ids = draw(tmp_path, docs)
    assert ("#90501 is yours" in text(ids, "flownote")) is yours
    if not yours:
        assert "its checks have not settled green" in text(ids, "flownote")


def test_the_owner_sentence_joins_a_free_card_and_a_waiting_one(tmp_path: Path) -> None:
    """Protects the join when the owner's column holds both kinds of card.

    Fixture issue 90501 waits on nothing and 90504 should land after 90503,
    and both carry a reviewed, green pull request. The card waiting on nothing
    keeps the sentence saying so, and the other follows it with "too".
    """
    docs = _owner_card()
    docs["prs"]["items"].append(_pull(90602, 90504, "open", linked=True, part_of=False))
    docs = _with_fields(docs, 90504, after=[90503])
    flownote = text(draw(tmp_path, docs), "flownote")
    assert (
        "#90501 is yours , reviewed, checks green, no session listed on it, and waiting on "
        "nothing else. #90504 is yours too , reviewed, checks green and no session listed on "
        "it, but it should land after #90503." in flownote
    )


def test_the_planned_column_subtitle_names_only_what_its_test_reads(tmp_path: Path) -> None:
    """Protects the "Planned, no builder" subtitle from claiming more than its test.

    The column's test reads only ``needs``, so a card with an open ``after`` or
    a held kind can sit under it. "Nothing blocking it" read as a free claim
    over a deferred card, and "no open issue in front of it" over a card that
    should land after an open issue. The subtitle names the open issues the
    card waits on, which is the word its own line uses for ``needs``.
    """
    docs = _with_fields(fixture_docs(), 90504, kind="deferred", after=[90503])
    shown = text(draw(tmp_path, _planned(docs, 90504, "build")), "flow")
    assert "a plan run against the code, nothing open that it waits on, and nobody on it" in shown
    assert "nothing blocking it" not in shown
    assert "no open issue in front of it" not in shown


def test_the_owner_sentence_ignores_an_issue_that_is_not_open(tmp_path: Path) -> None:
    """Protects the owner sentence from naming a blocker the card's line drops.

    Issues 1 and 2 are not open issues on the fixture board, so the card's own
    line names neither, and the note says the card waits on nothing else.
    """
    flownote = text(draw(tmp_path, _owner_card(needs=[1], after=[2])), "flownote")
    assert "#90501 is yours" in flownote
    assert "and waiting on nothing else." in flownote
    assert "#1 " not in flownote and "#2 " not in flownote
    assert "#1." not in flownote and "#2." not in flownote


@pytest.mark.parametrize(
    ("after", "card", "line"),
    [
        (
            {90504: [90502]},
            90504,
            "Nothing here blocks #90504 or waits on it, so it can be taken on its own. "
            "It should land after #90502.",
        ),
        (
            {90503: [90504]},
            90504,
            "Nothing here blocks #90504 or waits on it, so it can be taken on its own. "
            "#90503 should land after it.",
        ),
        (
            {90504: [90502, 90503], 90501: [90504], 90505: [90504]},
            90504,
            "Nothing here blocks #90504 or waits on it, so it can be taken on its own. "
            "It should land after #90502 and #90503. #90501 and #90505 should land after it.",
        ),
    ],
    ids=["holds-after", "named-by-after", "two-each-way"],
)
def test_a_card_tied_by_an_ordering_is_not_called_linked_to_nothing(
    tmp_path: Path, after: dict, card: int, line: str
) -> None:
    """Protects the bar from calling a card with a ``Board after:`` tie unlinked.

    ``after`` is an ordering nothing enforces, so it leaves a card free to
    take, and the board note's free list does not read it. It is still a link,
    though, and the card itself says it should land after the issue it names.
    So the bar names the ordering in both directions rather than saying the
    card is linked to nothing.

    The whole sentence is compared, because a substring passes a bar that adds
    a card to either list. Two targets each way pin the join, which takes
    "and" because every ordering named holds for this one card, and pin that
    no target after the first is dropped. The cards naming 90504 carry
    ``needs`` of their own, which leaves 90504's bar on its unlinked branch,
    since nothing 90504 waits on or feeds is among them.
    """
    docs = _with_fields(fixture_docs(), 90504, kind="ready")
    for n, names in after.items():
        docs = _with_fields(docs, n, after=names)
    assert _picked_sentence(tmp_path, docs, card) == line


def test_an_ordering_on_an_issue_not_on_the_board_is_no_link(tmp_path: Path) -> None:
    """Protects the bar from naming an ordering on an issue the board does not hold.

    Fixture issue 90504 names 99999 in ``after``, an issue that is not open on
    the tracker, as one already closed would not be. The card itself draws no
    ordering for it, so the bar keeps the plain free sentence and says nothing
    about landing after it.
    """
    docs = _with_fields(fixture_docs(), 90504, kind="ready", after=[99999])
    assert (
        _picked_sentence(tmp_path, docs, 90504)
        == "#90504 is linked to nothing else here, so it can be taken on its own."
    )


def test_the_board_note_lists_two_held_cards_reasons_in_table_order(tmp_path: Path) -> None:
    """Protects the note's reasons when two first-column cards are held for different ones.

    Fixture issue 90504 is deferred and 90505, with its blocker removed, needs
    a decision. Both sit in the first column of the Show all view. Each reason
    comes from a different card, so the note offers both as alternatives, in
    the order of the table that holds them. A note that kept only the reasons
    every held card shared would offer neither.
    """
    docs = _with_fields(fixture_docs(), 90504, kind="deferred")
    docs = _with_fields(docs, 90505, kind="decision", needs=[])
    note = text(draw(tmp_path, docs, page=_show_all_page(tmp_path)), "boardnote")
    assert (
        "because a card can need a decision rather than a session or be deferred on purpose, "
        "and depth alone does not say what to pick." in note
    )


def test_counting_too_names_the_hidden_issues_after_a_named_card(tmp_path: Path) -> None:
    """Protects the freeing clause's prefix from pointing at the wrong cards.

    Fixture issue 90505 waits on 90502 and 90504 here, so a clause naming it and
    both blockers sits between the depth sentence and the freeing clause in the
    short view. A bare "Counting them too" there read as counting 90502 and
    90504 rather than the hidden issues.
    """
    docs = _with_needs(fixture_docs(), {90505: [90502, 90504]})
    note = text(draw(tmp_path, docs), "boardnote")
    assert "#90505 waits on 2 open issues at once, #90502 and #90504." in note
    assert "Counting them too" not in note
    assert "Counting the hidden issues too, #90501" in note


def test_only_open_blockers_of_cards_in_the_columns_are_counted(tmp_path: Path) -> None:
    """Protects which blockers and which cards the depth and blocker clauses read.

    Issue numbers 99998 and 99999 are not in the tracker, so they stand for
    closed issues, and neither counts. Fixture issue 90503 waits on one open
    issue and one closed one, so it is not named as waiting on several, and
    90505 waits on two open issues and a closed one, so it is named with two.
    Fixture issue 90504 becomes a data card waiting on two open issues and
    sitting three steps deep. A data card sits in the fourth column, outside
    the chain the sentence measures, so it is neither named nor allowed to
    deepen the chain past 90503's two steps.
    """
    docs = _with_needs(
        fixture_docs(),
        {90503: [90502, 99998], 90505: [90501, 90502, 99999], 90504: [90503, 90505]},
    )
    docs = _with_fields(docs, 90504, kind="data")
    note = text(draw(tmp_path, docs, page=_show_all_page(tmp_path)), "boardnote")
    assert "#90505 waits on 2 open issues at once, #90501 and #90502." in note
    assert "#99999" not in note
    assert "#99998" not in note
    assert "#90503 waits on" not in note
    assert "#90504" not in note.split("free for a session")[1].split("frees the most")[0]
    assert "and the deepest is 2 steps behind." in note


def test_one_deep_card_takes_a_singular_verb(tmp_path: Path) -> None:
    """Protects the verb's agreement when exactly one card is two steps deep."""
    docs = _with_needs(fixture_docs(), {90505: []})
    note = text(draw(tmp_path, docs, page=_show_all_page(tmp_path)), "boardnote")
    assert (
        "1 card waits on an issue that waits on another, and the deepest is 2 steps behind." in note
    )


def test_the_hidden_pointer_lists_top_cards_and_blocked_cards_in_order(tmp_path: Path) -> None:
    """Protects the pointer when it names both kinds of hidden card.

    Fixture issues 90504 and 90505 each free 90503, which waits on both of
    them, and the short view draws none of the three. The pointer names the
    cards that free the most and the card with several blockers together, in
    issue order rather than in the order the two lists were joined.
    """
    docs = _with_needs(fixture_docs(), {90502: [], 90503: [90505, 90504], 90505: []})
    note = text(draw(tmp_path, docs), "boardnote")
    assert "#90503, #90504 and #90505 are hidden in this view" in note


@pytest.mark.parametrize("why", ["in flight", "data"])
def test_a_board_with_nothing_in_the_chain_columns_gives_no_depth(tmp_path: Path, why: str) -> None:
    """Protects the longest chain's floor when no card is in the columns.

    Either a session holds every card, so all of them are in flight, or every
    card but the one in flight becomes a data card. The chain the sentence
    measures then holds no card at all, and its longest is zero rather than an
    empty maximum.
    """
    docs = fixture_docs()
    if why == "in flight":
        docs["working"]["items"] = [
            {"n": card["n"], "kind": "build"} for card in docs["tracker"]["items"]
        ]
    else:
        docs["working"]["items"] = [{"n": 90501, "kind": "build"}]
        for card in docs["tracker"]["items"]:
            if card["n"] != 90501:
                card["kind"] = "data"
    note = text(draw(tmp_path, docs, page=_show_all_page(tmp_path)), "boardnote")
    assert "Infinity" not in note
    assert "behind." not in note


# ---- The board note's pointers when the top cards tie, and their counts of one ----


def _tied_at_one(docs: dict) -> dict:
    """The fixture with 90502 and 90504 each freeing one card and nothing freeing more.

    90502 stops waiting on 90501 and frees 90505, and 90504 frees 90503.
    """
    return _with_needs(docs, {90502: [], 90503: [90504], 90505: [90502]})


def _note(ids: dict) -> str:
    """The board note as a reader sees it, tags dropped without leaving a space.

    ``text`` puts a space where each tag was, which reads a bold sentence as
    "1 other , and". These tests assert whole sentences, so they read the note
    without those spaces.
    """
    raw = ids.get("boardnote", {}).get("html", "")
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", raw))).strip()


def _rank(docs: dict, *issues: int) -> dict:
    """The fixture ranking exactly these issues, so the short view draws only them."""
    docs["next"]["items"] = [
        {"issue": n, "band": 1, "ready": "build", "why": "Ranked for this test."} for n in issues
    ]
    return docs


def test_two_cards_tied_at_the_top_each_free_one_other(tmp_path: Path) -> None:
    """Protects the tie sentence and the singular count inside it.

    The Show all view draws every card, so nothing is hidden, and no pull
    request is open on either tied card. A tie read as a single card would call
    one of the two "the single card", and a fixed plural would read "1 others".
    """
    docs = _tied_at_one(fixture_docs())
    note = _note(draw(tmp_path, docs, page=_show_all_page(tmp_path)))
    assert "#90502 and #90504 each free 1 other, and nothing frees more." in note
    assert "single card" not in note
    assert "Counting the hidden issues" not in note
    assert "hidden in this view" not in note


@pytest.mark.parametrize(
    ("needs", "sentence"),
    [
        (
            {90502: [], 90503: [90504], 90505: []},
            "#90504 is the single card whose landing frees the most, at 1 other.",
        ),
        ({}, "#90501 is the single card whose landing frees the most, at 3 others."),
    ],
    ids=["one other", "three others"],
)
def test_the_single_card_sentence_counts_what_it_frees(
    tmp_path: Path, needs: dict, sentence: str
) -> None:
    """Protects the count in the sentence naming one card at the top, in both forms.

    With 90504 freeing only 90503 and no other card freeing anything, 90504
    stands alone at one. The fixture as shipped has 90501 freeing 90502, 90503
    and 90505, so it stands alone at three.
    """
    docs = _with_needs(fixture_docs(), needs)
    note = _note(draw(tmp_path, docs, page=_show_all_page(tmp_path)))
    assert sentence in note


def test_a_tie_where_one_top_card_frees_a_hidden_card_counts_the_hidden_issues(
    tmp_path: Path,
) -> None:
    """Protects the hidden prefix when only some of the tied cards free a hidden card.

    The short view draws 90502 and 90505, the two ranked cards. 90502 frees
    90505, which the view draws, while 90504 frees 90503, which it hides. One
    tied card freeing a hidden card is enough for the count to include cards
    the reader cannot see, so the prefix speaks. 90504 is the one top card the
    view hides, so the pointer names it alone, in the singular.
    """
    docs = _rank(_tied_at_one(fixture_docs()), 90502, 90505)
    note = _note(draw(tmp_path, docs))
    assert (
        "Counting the hidden issues, #90502 and #90504 each free 1 other, and nothing frees more."
        in note
    )
    assert "#90504 is hidden in this view, so press Show all to see it." in note


def test_two_hidden_top_cards_are_pointed_at_in_the_plural(tmp_path: Path) -> None:
    """Protects the hidden pointer's plural verb and pronoun.

    Nothing is ranked, so the short view draws no column card and hides both
    tied cards. Its second column is then empty while a card sits one step
    behind, so the depth sentence already says it counts the hidden issues, and
    the freeing clause after it says it counts them too.
    """
    docs = _rank(_tied_at_one(fixture_docs()))
    note = _note(draw(tmp_path, docs))
    assert (
        "Counting the hidden issues too, #90502 and #90504 each free 1 other, "
        "and nothing frees more." in note
    )
    assert "#90502 and #90504 are hidden in this view, so press Show all to see them." in note


def test_two_tied_top_cards_in_flight_are_both_pointed_at(tmp_path: Path) -> None:
    """Protects the in-flight pointer's naming of every tied card and its plural verb.

    Open pull requests carry 90502 and 90504, so the In flight section draws
    both while they tie at the top. The pointer names the two of them rather
    than whichever sorted first.
    """
    docs = _tied_at_one(fixture_docs())
    docs["prs"]["items"] += [
        _pull(90602, 90502, "open", linked=True, part_of=False),
        _pull(90603, 90504, "open", linked=True, part_of=False),
    ]
    note = _note(draw(tmp_path, docs, page=_show_all_page(tmp_path)))
    assert "#90502 and #90504 each free 1 other, and nothing frees more." in note
    assert (
        "#90502 and #90504 are in the In flight section above rather than in a column here." in note
    )


def test_a_tie_with_one_card_in_flight_points_at_that_card_alone(tmp_path: Path) -> None:
    """Protects the plural count in the tie sentence and the in-flight pointer's choice of card.

    90501 and 90504 each free 90503 and 90505, so they tie at two. 90501 has
    the fixture's open pull request, so the In flight section draws it, while
    90504 sits in a column. The pointer names 90501 alone rather than every
    tied card.
    """
    docs = _with_needs(fixture_docs(), {90502: [], 90503: [90501, 90504], 90505: [90501, 90504]})
    note = _note(draw(tmp_path, docs, page=_show_all_page(tmp_path)))
    assert "#90501 and #90504 each free 2 others, and nothing frees more." in note
    assert "#90501 is in the In flight section above rather than in a column here." in note


# ---- The lines a caller adds ----

# What the page draws when the board carries none of the three lines, written
# here rather than read from the page, so a change to the page's own text fails.
OWN_SUBTITLE = "what is in flight, and what to take next"
OWN_FOOTER = (
    "Built from GitHub by an Action on most changes and on a schedule, and fetched again "
    "every 2 minutes, so every figure on it is current as of the stamp above rather than live."
)
DESIGN = "https://github.com/octo-org/octo-repo/blob/main/docs/design.md"


def lined_board(**state: object) -> dict:
    """The fixture board with a subtitle, a note and a head, and ``state`` fields on top."""
    lines = {
        "subtitle": "the order of work on the lake",
        "note": [
            {"text": "What each card is for lives in "},
            {"text": "the design doc", "href": DESIGN},
            {"text": "."},
        ],
        "main": "0a1b2c3",
    }
    return fixture_board(**{**lines, **state})


def test_a_board_with_none_of_the_lines_draws_the_pages_own(tmp_path: Path) -> None:
    """Protects every caller that sets no subtitle, note or head.

    Its board carries none of the three keys, and the page draws what it drew
    before they existed.
    """
    ids = draw(tmp_path, fixture_docs())
    assert ids["sub"]["html"] == OWN_SUBTITLE
    assert ids["repnote"]["hidden"]
    assert ids["repnote"]["html"] == ""
    assert text(ids, "foot").startswith(OWN_FOOTER)


def test_the_lines_draw_where_the_caller_asked(tmp_path: Path) -> None:
    """Protects the three inputs on the page: the subtitle, the note and the footer's head.

    The note's link opens in a new tab, as the links of the repositories that
    asked for it did, and the head is set in the mono face.
    """
    ids = draw(tmp_path, lined_board())
    assert ids["sub"]["html"] == "the order of work on the lake"
    assert not ids["repnote"]["hidden"]
    assert ids["repnote"]["html"] == (
        "What each card is for lives in "
        f'<a href="{DESIGN}" target="_blank" rel="noopener">the design doc</a>.'
    )
    assert text(ids, "foot").startswith(
        "Built from GitHub against the default branch at 0a1b2c3 by an Action on most changes "
        "and on a schedule, and fetched again every 2 minutes,"
    )
    assert '<span class="mono">0a1b2c3</span>' in ids["foot"]["html"]


def test_the_subtitle_and_the_note_are_drawn_as_text(tmp_path: Path) -> None:
    """Protects the page from markup a caller's input carries.

    The subtitle and every piece of the note are escaped, the words of a link
    included, and an address that is not https draws as text rather than as a
    link, whatever the generator let through. That covers an http address and
    one that only carries ``https://`` after another scheme.
    """
    ids = draw(
        tmp_path,
        lined_board(
            subtitle="<script>alert(1)</script>",
            note=[
                {"text": "<script>alert(1)</script>"},
                {"text": "click", "href": "javascript:alert(1)"},
                {"text": "quoted", "href": 'https://a"onmouseover="alert(1)'},
                {"text": "smuggled", "href": "javascript:alert(1)//https://a"},
                {"text": "plain", "href": "http://example.com"},
            ],
        ),
    )
    assert ids["sub"]["html"] == "&lt;script&gt;alert(1)&lt;/script&gt;"
    assert ids["repnote"]["html"] == (
        "&lt;script&gt;alert(1)&lt;/script&gt;clickquotedsmuggledplain"
    )
    assert "<a" not in ids["repnote"]["html"]
    ids = draw(tmp_path, lined_board(note=[{"text": "<b>the design</b>", "href": DESIGN}]))
    assert ids["repnote"]["html"] == (
        f'<a href="{DESIGN}" target="_blank" rel="noopener">&lt;b&gt;the design&lt;/b&gt;</a>'
    )
    query = "https://github.com/octo-org/octo-repo/issues?q=a&amp;b"
    ids = draw(tmp_path, lined_board(note=[{"text": "search", "href": query}]))
    drawn = ids["repnote"]["html"]
    assert 'href="https://github.com/octo-org/octo-repo/issues?q=a&amp;amp;b"' in drawn


@pytest.mark.parametrize(
    "note",
    ["a string", {"text": "a dict"}, [{"href": DESIGN}], [{"text": 1}], [None], []],
    ids=["string", "dict", "no-text", "number-text", "null-piece", "empty"],
)
def test_a_note_the_page_cannot_read_is_hidden_and_the_board_still_draws(
    tmp_path: Path, note: object
) -> None:
    """Protects the board from a note in a shape the page does not draw.

    The note says nothing about the tracker, so a note the page cannot read is
    left out rather than refusing the state section and the board with it.
    """
    ids = draw(tmp_path, lined_board(note=note))
    assert ids["repnote"]["hidden"]
    assert ids["source"]["hidden"]
    assert cards(ids, "flow") == {90501}


@pytest.mark.parametrize("head", ["0A1B2C3", "0a1b2c3d", "0a1b2c", "<b>0a1b2c3</b>", 1234567])
def test_a_head_that_is_not_seven_hex_characters_is_not_named(tmp_path: Path, head: object) -> None:
    """Protects the footer from naming something that is not a commit."""
    ids = draw(tmp_path, lined_board(main=head))
    assert text(ids, "foot").startswith(OWN_FOOTER)


def test_a_later_board_without_the_lines_puts_the_pages_own_back(tmp_path: Path) -> None:
    """Protects the page from keeping an earlier board's lines.

    The page draws again on every changed board.json without reloading, so a
    caller that drops an input has to see the page's own line come back.
    """
    later = fixture_board(updatedAt="2026-10-01T12:30:00Z")
    ids, _ = run_fetch_page(tmp_path, [served(lined_board()), served(later)])
    assert ids["sub"]["html"] == OWN_SUBTITLE
    assert ids["repnote"]["hidden"]
    assert text(ids, "foot").startswith(OWN_FOOTER)


def test_the_stopped_banner_names_the_head_the_board_was_built_against(tmp_path: Path) -> None:
    """Protects the age the banner gives for the last live data.

    With the head on the board, the banner says which commit the data shown
    was measured against, as the footer does. Without it, the banner says
    what it said before.
    """
    down = {"status": 503, "body": "busy"}
    ids, _ = run_fetch_page(tmp_path, [served(lined_board(updatedAt=_iso(5))), down])
    assert (
        'What is shown is the last live data, measured 5 min ago against <span class="mono">'
        "0a1b2c3</span>. "
    ) in ids["source"]["html"]
    ids, _ = run_fetch_page(tmp_path, [served(fixture_board(updatedAt=_iso(5))), down])
    assert "What is shown is the last live data, measured 5 min ago. " in text(ids, "source")
    # A head the footer would not name is not named here either.
    upper = lined_board(updatedAt=_iso(5), main="0A1B2C3")
    ids, _ = run_fetch_page(tmp_path, [served(upper), down])
    assert "What is shown is the last live data, measured 5 min ago. " in text(ids, "source")


def test_a_first_draw_that_throws_leaves_no_note(tmp_path: Path) -> None:
    """Protects the "no board data" banner from a note left beside it.

    ``strip`` draws the note before the build order, so a first board that
    breaks the build order has already drawn it when the page rolls back to
    no data.
    """
    broken = lined_board()
    for item in broken["tracker"]["items"]:
        item["after"] = 7
    ids, _ = run_fetch_page(tmp_path, [served(broken)])
    assert text(ids, "source").startswith(
        "Live updates stopped (a live section could not be drawn)."
    )
    assert_no_board_data(ids)
    assert ids["sub"]["html"] == OWN_SUBTITLE


def test_a_page_with_no_board_draws_its_own_subtitle(tmp_path: Path) -> None:
    """Protects the subtitle before any board arrives.

    The markup's span is empty, so the page's own line exists in one place,
    ``SUBTITLE``, and the page has to draw it while no board is drawn.
    """
    ids = run_without_fetch(tmp_path)
    assert ids["sub"]["html"] == OWN_SUBTITLE
    assert '<span class="sub" id="sub"></span>' in PAGE.read_text(encoding="utf-8")


# ---- The fetch path, for the board on GitHub Pages ----


def fixture_board(**state: object) -> dict:
    """The six fixture documents as one board.json, with ``state`` fields added."""
    board = fixture_docs()
    board["state"].update(state)
    return board


def _iso(minutes_ago: float) -> str:
    stamp = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_each_fetch_asks_for_a_url_no_cache_has_seen(tmp_path: Path) -> None:
    """Protects the page from reading a copy Pages' cache kept.

    Pages sends ``cache-control: max-age=600``, so a plain fetch can return a
    board ten minutes old. Each fetch carries a fresh query string and asks the
    browser to store nothing, and the timer fetches again.
    """
    _, fetches = run_fetch_page(tmp_path, [served(fixture_board())] * 3)
    assert len(fetches) == 3
    assert all(re.fullmatch(r"board\.json\?t=\d+", f["url"]) for f in fetches)
    assert all(f["cache"] == "no-store" for f in fetches)


def test_a_fresh_board_from_github_has_an_empty_banner(tmp_path: Path) -> None:
    """Protects a current board from a banner that reads as a warning.

    An older generator listed the fields it did not carry in ``lacks``. Every
    field now comes from GitHub, so a ``lacks`` list left in an old file is
    not read, and the footer says the board is built rather than measured by
    hand.
    """
    board = fixture_board(
        source="github",
        updatedAt=_iso(1),
        longestGapMinutes=30,
        staleAfterMinutes=90,
        lacks=["the priority order"],
    )
    ids, _ = run_fetch_page(tmp_path, [served(board)])
    assert ids["source"]["hidden"]
    assert text(ids, "source") == ""
    foot = text(ids, "foot")
    assert foot.startswith("Built from GitHub by an Action on most changes and on a schedule")
    assert "Measured by hand" not in foot


@pytest.mark.parametrize(("minutes_ago", "stale"), [(89, False), (91, True)])
def test_a_board_older_than_its_threshold_says_it_may_be_stale(
    tmp_path: Path, minutes_ago: int, stale: bool
) -> None:
    """Protects the one warning a failed run leaves the reader.

    A failed run leaves the last board up, and a board hours stale looks
    like a fresh one. The threshold comes from the board, which takes it from
    the workflow's schedule, so the page carries no second copy of it. The
    banner names the gap between scheduled runs and says GitHub can start one
    late or drop it, because GitHub promises no cadence the page could quote as
    a bound.
    """
    board = fixture_board(
        source="github",
        updatedAt=_iso(minutes_ago),
        longestGapMinutes=30,
        staleAfterMinutes=90,
    )
    ids, _ = run_fetch_page(tmp_path, [served(board)])
    banner = text(ids, "source")
    if stale:
        assert banner == (
            "This board may be stale. It was built from GitHub 1h ago. "
            "Scheduled rebuilds are due at most 30 minutes apart, and it is older than that "
            "plus an allowance for GitHub starting one late or dropping it, "
            "so the Action that rebuilds it may be failing."
        )
    else:
        assert banner == ""
        assert ids["source"]["hidden"]


def test_the_banner_names_the_gap_it_was_given(tmp_path: Path) -> None:
    """Protects the banner from working the gap out from the threshold."""
    board = fixture_board(
        source="github", updatedAt=_iso(101), longestGapMinutes=20, staleAfterMinutes=100
    )
    ids, _ = run_fetch_page(tmp_path, [served(board)])
    assert "Scheduled rebuilds are due at most 20 minutes apart," in text(ids, "source")


def test_a_stale_board_with_no_gap_names_no_cadence(tmp_path: Path) -> None:
    """Protects the banner from quoting a cadence the board does not carry."""
    board = fixture_board(source="github", updatedAt=_iso(91), staleAfterMinutes=90)
    ids, _ = run_fetch_page(tmp_path, [served(board)])
    assert text(ids, "source") == (
        "This board may be stale. It was built from GitHub 1h ago. "
        "The Action that rebuilds it may be failing."
    )


def test_a_first_fetch_that_fails_says_there_is_no_board(tmp_path: Path) -> None:
    """Protects a view that cannot fetch the file."""
    ids, _ = run_fetch_page(tmp_path, [{"status": 404, "body": "Not Found"}])
    assert text(ids, "source") == (
        "Showing no board data. This view cannot reach the live board, "
        "and the page carries no copy of its own."
    )
    assert_no_board_data(ids)


def _broken_board(kind: str) -> dict:
    if kind == "status":
        return {"status": 503, "body": "busy"}
    if kind == "offline":
        return {"throw": True}
    if kind == "not json":
        return {"status": 200, "body": "<html>"}
    board = fixture_board()
    if kind == "missing":
        del board["prs"]
    else:
        del board["tracker"]["items"][0]["needs"]
    return served(board)


@pytest.mark.parametrize(
    ("kind", "code"),
    [
        ("status", "board.json answered 503"),
        ("offline", "board.json could not be fetched"),
        ("not json", "board.json is not JSON"),
        ("missing", "board.json is missing prs"),
        ("unreadable", "unreadable tracker"),
    ],
)
def test_a_failed_fetch_keeps_the_last_board_and_recovers(
    tmp_path: Path, kind: str, code: str
) -> None:
    """Protects the last good board when a fetch fails after it drew.

    The board stays drawn, the banner says why updates stopped and that the
    page tries again, and the next good fetch takes the board live again.
    """
    bad = _broken_board(kind)
    ids, _ = run_fetch_page(tmp_path, [served(fixture_board()), bad])
    banner = text(ids, "source")
    assert banner.startswith(f"Live updates stopped ({code}). What is shown is the last live data")
    assert banner.endswith("The page tries again every 2 minutes.")
    assert cards(ids, "flow") == {90501}
    assert not ids["flightsec"]["hidden"]

    ids, _ = run_fetch_page(tmp_path, [served(fixture_board()), bad, served(fixture_board())])
    assert ids["source"]["hidden"]
    assert text(ids, "source") == ""


@pytest.mark.parametrize(
    ("kind", "banner"),
    [
        ("missing", "Showing no board data. The live board is missing prs."),
        ("unreadable", "section is missing fields this page needs"),
    ],
)
def test_a_first_board_the_page_refuses_draws_nothing(
    tmp_path: Path, kind: str, banner: str
) -> None:
    """Protects the first load from drawing half a board."""
    ids, _ = run_fetch_page(tmp_path, [_broken_board(kind)])
    assert banner in text(ids, "source")
    assert_no_board_data(ids)


@pytest.mark.parametrize(
    ("words", "says"),
    [
        (["success", "success"], "checks green"),
        (["success", "neutral"], "1 check reported neither way"),
        (["success", "SUCCESS"], "1 check reported neither way"),
        (["success", "skipped"], "checks green"),
        (["skipped"], "1 check skipped and none ran"),
        (["skipped", "skipped"], "2 checks skipped and none ran"),
        (["skipped", "neutral"], "1 check reported neither way"),
        (["skipped", "running"], "1 check still running"),
        (["skipped", "failure"], "1 check failing"),
        (["FAILURE", "success"], "1 check reported neither way"),
        (["failure", "running"], "1 check failing, 1 check still running"),
    ],
)
def test_only_success_reads_as_green(tmp_path: Path, words: list[str], says: str) -> None:
    """Protects a failing check from reading as a pass.

    The page used to count three words and call every other one green, so a
    state passed through in GitHub's own spelling, such as ``FAILURE``, read as
    a pass. The generator maps every state into the page's five words, and a
    word the page does not know now reads as reported neither way.

    ``skipped`` is settled, so a skipped job beside a passing one reads green.
    A rollup of nothing but skipped jobs is not green, because nothing built
    the branch, as an empty rollup is not. The generator writes ``skipped``
    only for a caller that asks for a settled rollup, so no other caller's
    page changes.
    """
    docs = fixture_docs()
    docs["prs"]["items"][0]["rollup"] = [[f"check {i}", w] for i, w in enumerate(words)]
    ids = draw(tmp_path, docs)
    assert says in _pr_line(ids, "flow", 90601)


@pytest.mark.parametrize(("changed", "redrawn"), [(False, False), (True, True)])
def test_an_unchanged_board_json_is_not_drawn_again(
    tmp_path: Path, changed: bool, redrawn: bool
) -> None:
    """Protects what a reader picked on the board from the two-minute fetch.

    A redraw rebuilds every card, so a card picked to read its chain would be
    dropped each time the timer fired. A file identical to the last one is not
    drawn again, and a changed one is.
    """
    second = fixture_board()
    if changed:
        second["state"]["updatedAt"] = "2026-10-01T12:30:00Z"
    assert fetch_redraws(tmp_path, [served(fixture_board()), served(second)]) is redrawn


def test_a_fetched_board_that_breaks_the_drawing_code_keeps_the_last_board(
    tmp_path: Path,
) -> None:
    """Protects the last good board from a file that passes the shape check.

    ``usableSection`` leaves ``after`` unchecked, so a number there passes and
    throws while the build order draws. The page rolls back to the last good
    board, keeps trying, and the next good file goes live.
    """
    broken = fixture_board()
    for item in broken["tracker"]["items"]:
        item["after"] = 7
    ids, _ = run_fetch_page(tmp_path, [served(fixture_board()), served(broken)])
    banner = text(ids, "source")
    assert banner.startswith("Live updates stopped (a live section could not be drawn).")
    assert banner.endswith("The page tries again every 2 minutes.")
    assert cards(ids, "flow") == {90501}

    ids, _ = run_fetch_page(
        tmp_path, [served(fixture_board()), served(broken), served(fixture_board())]
    )
    assert text(ids, "source") == ""

    # The same broken file served again is still broken. Only a file the page
    # drew counts as the last one, so a repeat is not mistaken for it.
    ids, _ = run_fetch_page(tmp_path, [served(fixture_board()), served(broken), served(broken)])
    assert text(ids, "source").startswith(
        "Live updates stopped (a live section could not be drawn)."
    )


@pytest.mark.parametrize(
    "late",
    [
        {"status": 503, "body": "busy", "hold": True},
        {"throw": True, "hold": True},
        {**served(fixture_board()), "hold": True},
    ],
)
def test_a_slow_answer_from_an_earlier_poll_changes_nothing(tmp_path: Path, late: dict) -> None:
    """Protects a newer board from a poll that answers after a later one.

    The page polls every two minutes with nothing stopping a slow answer from
    outlasting that. Here the second poll answers last. Its failure must not
    mark the live board stopped, and its board must not draw over the third
    poll's newer one, whose open count is 6.
    """
    newer = fixture_board(updatedAt="2026-10-01T12:30:00Z")
    newer["state"]["issues"]["open"] = 6
    ids, fetches = run_fetch_page(tmp_path, [served(fixture_board()), late, served(newer)])
    assert len(fetches) == 3
    assert text(ids, "source") == ""
    assert text(ids, "strip").startswith("6 open issues")


def test_a_copy_older_than_the_board_on_screen_is_not_drawn(tmp_path: Path) -> None:
    """Protects the board from a cache serving an older copy after a newer one.

    The two copies differ in their open count, so the strip shows which one
    the page drew.
    """
    newer = fixture_board(updatedAt="2026-10-01T12:30:00Z")
    newer["state"]["issues"]["open"] = 6
    ids, _ = run_fetch_page(tmp_path, [served(newer), served(fixture_board())])
    assert text(ids, "strip").startswith("6 open issues")
    assert text(ids, "source") == ""


# ---- The milestone selector ----
#
# A board whose state carries ``milestoneDefault`` draws a selector and filters
# both card sections to the chosen milestone. The generator writes that key
# only when its caller names a milestone default, so a board without it is
# every current caller's, and draws what it drew before.

# The key a board with no milestone default leaves out of its state.
NO_DEFAULT = object()


def _ms_docs(
    cards: list[tuple],
    *,
    default: object = "MVP 2",
    ranked: tuple[int, ...] = (),
    flying: tuple[int, ...] = (),
) -> dict:
    """A board of ``cards``, each ``(n, ms, kind, needs)``, naming ``default``.

    ``ranked`` puts cards in the priority order, and ``flying`` gives each an
    open pull request, which draws it in the In flight section.
    """
    docs = fixture_docs()
    docs["tracker"]["items"] = [
        {"n": n, "ms": ms, "label": f"Issue {n}", "kind": kind, "labels": [], "needs": list(needs)}
        for n, ms, kind, needs in cards
    ]
    docs["next"]["items"] = [{"issue": n, "band": 1, "ready": "plan"} for n in ranked]
    docs["prs"]["items"] = [
        {
            "pr": 100 + n,
            "issue": n,
            "state": "open",
            "linked": True,
            "reviewed": False,
            "review": "no review posted",
            "rollup": [["test", "success"]],
        }
        for n in flying
    ]
    docs["state"]["issues"]["open"] = len(cards)
    if default is not NO_DEFAULT:
        docs["state"]["milestoneDefault"] = default
    return docs


def _stored_page(tmp_path: Path, stored: dict[str, str]) -> Path:
    """A copy of the page whose storage starts as ``stored`` and keeps its writes."""
    page = tmp_path / "stored.html"
    shim = (
        f"var __STORED = {json.dumps(stored)};\n"
        "var localStorage = {\n"
        "  getItem: function (k) {\n"
        "    return Object.prototype.hasOwnProperty.call(__STORED, k) ? __STORED[k] : null; },\n"
        "  setItem: function (k, v) { __STORED[k] = String(v); } };"
    )
    page.write_text(
        PAGE.read_text(encoding="utf-8").replace("<script>", "<script>\n" + shim, 1),
        encoding="utf-8",
    )
    return page


def _options(ids: dict) -> list[tuple[str, str]]:
    """The selector's options, as each value and the text it shows."""
    return [
        (html.unescape(v), html.unescape(w))
        for v, w in re.findall(r'<option value="([^"]*)">([^<]*)</option>', ids["mssel"]["html"])
    ]


MS_ALL = ",all"
KEY = "board-ms:octo-org/octo-repo"


def test_a_board_naming_no_milestone_default_draws_no_selector(tmp_path: Path) -> None:
    """Protects every caller that names no milestone default from a change to its page.

    The fixture's state carries no ``milestoneDefault``, so the selector is
    hidden and empty, and every card the fixture draws is drawn, whatever
    milestone it is in.
    """
    ids = draw(tmp_path, fixture_docs())
    assert ids["msbar"]["hidden"]
    assert ids["mssel"]["html"] == ""
    assert ids["mscount"]["html"] == ""
    assert cards(ids, "flow") == {90501}
    assert cards(ids, "board") == {90502}
    assert text(ids, "more") == (
        "Showing the 1 ranked card. 3 other open issues are not in the priority order. Show all 4"
    )


@pytest.mark.parametrize("show_all", [False, True])
def test_the_all_view_draws_what_a_board_with_no_selector_draws(
    tmp_path: Path, show_all: bool
) -> None:
    """Protects the filter from changing anything while every milestone is chosen.

    A board whose default matches nothing opens on All, and every sentence and
    card then reads as it does on a board with no selector at all, including
    the chain bar of a picked card.
    """
    page = _show_all_page(tmp_path) if show_all else PAGE
    plain = draw(tmp_path, fixture_docs(), page=page, click=90502)
    docs = fixture_docs()
    docs["state"]["milestoneDefault"] = None
    chosen = draw(tmp_path, docs, page=page, click=90502)
    assert not chosen["msbar"]["hidden"]
    assert chosen["mssel"]["value"] == MS_ALL
    for element in plain:
        if element not in {"msbar", "mssel", "mscount"}:
            assert chosen[element]["html"] == plain[element]["html"], element


def test_a_board_that_stops_naming_a_default_drops_the_selector(tmp_path: Path) -> None:
    """Protects a live page from a selector the newer board no longer asks for.

    The page sets the selector's visibility on every draw, so the second
    board, with no key, hides it, empties it and draws every milestone again.
    """
    first = _ms_docs([(1, "MVP 2", "ready", ()), (2, "MVP 3", "ready", ())], ranked=(1, 2))
    second = _ms_docs(
        [(1, "MVP 2", "ready", ()), (2, "MVP 3", "ready", ())], ranked=(1, 2), default=NO_DEFAULT
    )
    second["state"]["updatedAt"] = "2026-10-01T12:30:00Z"
    ids, _ = run_fetch_page(tmp_path, [served(first), served(second)])
    assert ids["msbar"]["hidden"]
    assert ids["mssel"]["html"] == ""
    assert ids["mscount"]["html"] == ""
    assert cards(ids, "board") == {1, 2}


def test_a_newer_board_with_other_milestones_rebuilds_the_options(tmp_path: Path) -> None:
    """Protects the selector from listing a milestone the newer board no longer holds.

    The options are kept between draws so a live redraw does not close an open
    select, and rebuilt whenever the set of milestones changes. MVP 3 closes
    and MVP 4 opens between the two boards.
    """
    first = _ms_docs([(1, "MVP 2", "ready", ()), (2, "MVP 3", "ready", ())])
    second = _ms_docs([(1, "MVP 2", "ready", ()), (3, "MVP 4", "ready", ())])
    second["state"]["updatedAt"] = "2026-10-01T12:30:00Z"
    ids, _ = run_fetch_page(tmp_path, [served(first), served(second)])
    assert _options(ids) == [
        (MS_ALL, "All (2)"),
        ("MVP 2", "MVP 2 (1)"),
        ("MVP 4", "MVP 4 (1)"),
    ]


def test_the_selector_lists_each_milestone_with_its_count(tmp_path: Path) -> None:
    """Protects the selector's options and the count beside it.

    All comes first and no milestone last, with the rest sorted by name. The
    empty milestone is a card with none, which the selector names "no
    milestone". Names sort as a reader reads them rather than by character
    code, so a lower-case name sits among the others. The count beside the
    selector reads the chosen milestone against the whole board.
    """
    docs = _ms_docs(
        [
            (1, "MVP 2", "ready", ()),
            (2, "MVP 2", "ready", ()),
            (3, "", "ready", ()),
            (4, "Alpha", "ready", ()),
            (5, "MVP 3", "ready", ()),
            (6, "beta", "ready", ()),
        ]
    )
    ids = draw(tmp_path, docs)
    assert not ids["msbar"]["hidden"]
    assert _options(ids) == [
        (MS_ALL, "All (6)"),
        ("Alpha", "Alpha (1)"),
        ("beta", "beta (1)"),
        ("MVP 2", "MVP 2 (2)"),
        ("MVP 3", "MVP 3 (1)"),
        ("", "no milestone (1)"),
    ]
    assert ids["mssel"]["value"] == "MVP 2"
    assert text(ids, "mscount") == "2 of 6 open"


def test_a_card_with_no_milestone_names_none_in_its_pill(tmp_path: Path) -> None:
    """Protects the pill from drawing empty on a card with no milestone.

    The generator writes ``ms`` as an empty string when an issue has no
    milestone. The selector already names that "no milestone", and the card's
    pill uses the same name rather than drawing a blank box beside the title.
    A milestone's own name is escaped like any other text the page draws.
    """
    docs = _ms_docs(
        [(1, "MVP 2", "ready", ()), (2, "", "ready", ()), (3, 'A&B "x" <i>', "ready", ())],
        ranked=(1, 2, 3),
        default=NO_DEFAULT,
    )
    ids = draw(tmp_path, docs)
    # Each match stays inside one card, so a card without a pill cannot borrow
    # the next card's.
    pill = r'data-n="(\d+)"(?:(?!data-n=).)*?<span class="sl">(.*?)</span>'
    pills = re.findall(pill, ids["board"]["html"], re.S)
    assert [(int(n), name) for n, name in pills] == [
        (1, "MVP 2"),
        (2, "no milestone"),
        (3, "A&amp;B &quot;x&quot; &lt;i&gt;"),
    ]


@pytest.mark.parametrize(
    ("default", "chosen"),
    [("MVP 2", "MVP 2"), (None, MS_ALL), ("MVP 9", MS_ALL), (7, MS_ALL)],
    ids=["named", "none matched", "no card carries it", "not a name"],
)
def test_the_page_opens_on_the_milestone_the_board_names(
    tmp_path: Path, default: object, chosen: str
) -> None:
    """Protects the default, which the generator resolves and the page only reads.

    A default no open card carries, or one that is not a name, opens on All
    rather than on an empty milestone.
    """
    docs = _ms_docs([(1, "MVP 2", "ready", ()), (2, "MVP 3", "ready", ())], default=default)
    assert draw(tmp_path, docs)["mssel"]["value"] == chosen


@pytest.mark.parametrize(
    ("stored", "milestones", "chosen"),
    [
        ({KEY: "MVP 2"}, ["MVP 4", "MVP 4", ""], "MVP 4"),
        ({KEY: "MVP 5"}, ["MVP 4", "MVP 5", ""], "MVP 5"),
        ({KEY: MS_ALL}, ["MVP 4", "MVP 4", ""], MS_ALL),
        ({KEY: ""}, ["MVP 4", "MVP 4", ""], ""),
        ({"board-ms:someone/else": "MVP 5"}, ["MVP 4", "MVP 5", ""], "MVP 4"),
    ],
    ids=[
        "a closed milestone falls back",
        "an open one is kept",
        "All is kept",
        "none is kept",
        "another repository's is not read",
    ],
)
def test_a_stored_choice_wins_while_its_milestone_is_open(
    tmp_path: Path, stored: dict[str, str], milestones: list[str], chosen: str
) -> None:
    """Protects a reader's choice, which is kept per browser and per repository.

    A stored milestone is drawn while an open card carries it, and the default
    otherwise, so a choice of a milestone that has since closed falls back
    without being forgotten. The key names the repository, because every board
    an owner publishes shares one storage.
    """
    docs = _ms_docs([(n, ms, "ready", ()) for n, ms in enumerate(milestones, 1)], default="MVP 4")
    result = run_page(tmp_path, [served(docs)], page=_stored_page(tmp_path, stored))
    assert result["ids"]["mssel"]["value"] == chosen
    assert result["stored"] == stored


def test_choosing_a_milestone_draws_it_and_stores_the_choice(tmp_path: Path) -> None:
    """Protects the reader's pick, which redraws the board and is kept per repository."""
    docs = _ms_docs(
        [(1, "MVP 2", "ready", ()), (2, "MVP 3", "ready", ()), (3, "MVP 3", "ready", ())],
        ranked=(1, 2, 3),
    )
    result = run_page(tmp_path, [served(docs)], page=_stored_page(tmp_path, {}), select="MVP 3")
    ids = result["ids"]
    assert result["stored"] == {KEY: "MVP 3"}
    assert ids["mssel"]["value"] == "MVP 3"
    assert text(ids, "mscount") == "2 of 3 open"
    assert cards(ids, "board") == {2, 3}


# Three ranked cards in two milestones, an unranked one and a parent.
FILTERED = [
    (1, "MVP 2", "ready", ()),
    (2, "MVP 2", "ready", ()),
    (3, "MVP 3", "ready", ()),
    (4, "MVP 2", "parent", ()),
    (5, "MVP 3", "ready", ()),
]


def test_the_build_order_draws_the_chosen_milestone_and_its_parents(tmp_path: Path) -> None:
    """Protects the build order and the line above it under one milestone.

    Only MVP 2's cards are drawn. Its parent shows beside its ranked card,
    because a parent is never ranked and its children name it as what they
    serve, and the line counts it apart from the ranked card. On All no parent
    is shown, as before.
    """
    ids = draw(tmp_path, _ms_docs(FILTERED, ranked=(1, 3)))
    assert cards(ids, "board") == {1, 4}
    assert text(ids, "more") == (
        "Showing the 1 ranked card and 1 parent in MVP 2. 1 other open issue in MVP 2 is not "
        "in the priority order. Show all 3"
    )
    ids = draw(tmp_path, _ms_docs(FILTERED, ranked=(1, 3), default=None))
    assert cards(ids, "board") == {1, 3}
    assert text(ids, "more") == (
        "Showing the 2 ranked cards. 3 other open issues are not in the priority order. Show all 5"
    )
    ids = draw(tmp_path, _ms_docs(FILTERED, ranked=(1, 3)), page=_show_all_page(tmp_path))
    assert cards(ids, "board") == {1, 2, 4}
    assert text(ids, "more") == (
        "Showing all 3 open issues in MVP 2 not in flight. Show only the ranked cards"
    )


def test_a_card_with_no_milestone_is_named_so(tmp_path: Path) -> None:
    """Protects the sentences about the empty milestone from reading "in no milestone"."""
    docs = _ms_docs([(1, "", "ready", ()), (2, "", "ready", ()), (3, "MVP 2", "ready", ())])
    ids = draw(tmp_path, docs, page=_stored_page(tmp_path, {KEY: ""}))
    assert cards(ids, "board") == set()
    assert text(ids, "more") == (
        "Showing the 0 ranked cards with no milestone. 2 other open issues with no milestone "
        "are not in the priority order. Show all 2"
    )
    assert text(ids, "flownote") == (
        "Nothing with no milestone is in flight. Every card with no milestone belongs to the "
        "board below. 2 of them show only with Show all."
    )


def test_the_chain_bar_names_a_link_the_milestone_filter_hides(tmp_path: Path) -> None:
    """Protects the chain bar from sending a reader to Show all for a card it cannot show.

    #1 waits on #3, which is in MVP 3, and on #5, which is in MVP 3 and in
    flight there, and #2 in MVP 2 waits on #1. Show all draws #2 and never
    #3 or #5, so only #2 is counted as hidden in the short view, and the other
    two are named with their milestone and the filter as the reason. A card in
    flight in another milestone is not drawn here, so it is not counted as
    drawn either.
    """
    docs = _ms_docs(
        [
            (1, "MVP 2", "ready", (3, 5)),
            (2, "MVP 2", "ready", (1,)),
            (3, "MVP 3", "ready", ()),
            (5, "MVP 3", "ready", ()),
        ],
        ranked=(1,),
        flying=(5,),
    )
    ids = draw(tmp_path, docs, click=1)
    assert text(ids, "chainbar") == (
        "#1 · waits on 2 · 1 waiting on it · 1 of them hidden, so press Show all to see it · "
        "#3 (MVP 3) and #5 (MVP 3) are in another milestone, so the milestone filter hides "
        "them Clear"
    )
    assert cards(ids, "flow") == set()
    ids = draw(tmp_path, docs, click=1, page=_show_all_page(tmp_path))
    assert text(ids, "chainbar") == (
        "#1 · waits on 2 · 1 waiting on it · #3 (MVP 3) and #5 (MVP 3) are in another "
        "milestone, so the milestone filter hides them Clear"
    )


def test_the_in_flight_section_and_its_note_name_the_chosen_milestone(tmp_path: Path) -> None:
    """Protects the In flight section from drawing, or claiming, another milestone's cards.

    #3 is in flight in MVP 3, so MVP 2 draws nothing in flight and its note
    says so of MVP 2 alone. With #2 in flight in MVP 2 as well, the note's
    closing sentence names MVP 2, because the board below draws no other
    milestone. The flow legend explains only the cards it drew, so #3's
    position chip is explained only on All.
    """
    docs = _ms_docs(FILTERED, ranked=(1, 3), flying=(3,))
    ids = draw(tmp_path, docs)
    assert cards(ids, "flow") == set()
    assert text(ids, "flownote") == (
        "Nothing in MVP 2 is in flight. Every card in MVP 2 belongs to the board below. "
        "1 of them shows only with Show all."
    )
    assert "where it sits in the order" not in text(ids, "flowkey")
    docs = _ms_docs(FILTERED, ranked=(1, 3), flying=(2, 3))
    ids = draw(tmp_path, docs)
    assert cards(ids, "flow") == {2}
    assert text(ids, "flownote").endswith(
        "Every other card in MVP 2 belongs to the board below, where the question is what is "
        "behind what rather than whose move it is."
    )
    ids = draw(tmp_path, _ms_docs(FILTERED, ranked=(1, 3), flying=(2, 3), default=None))
    assert cards(ids, "flow") == {2, 3}
    assert "where it sits in the order" in text(ids, "flowkey")
    assert "Every other card belongs to the board below" in text(ids, "flownote")


def test_the_freeing_sentence_names_only_the_chosen_milestones_cards(tmp_path: Path) -> None:
    """Protects the board note from naming a card the filter hides as freeing the most.

    #3 in MVP 3 frees two cards and #1 in MVP 2 frees one. Under MVP 2 the
    sentence names #1 as the card in MVP 2 that frees the most, since #3 frees
    more, and on All it names #3 with no milestone.
    """
    tracker = [
        (1, "MVP 2", "ready", ()),
        (2, "MVP 2", "ready", (1,)),
        (3, "MVP 3", "ready", ()),
        (4, "MVP 3", "ready", (3,)),
        (5, "MVP 3", "ready", (3,)),
    ]
    page = _show_all_page(tmp_path)
    note = _note(draw(tmp_path, _ms_docs(tracker), page=page))
    assert "#1 is the single card in MVP 2 whose landing frees the most, at 1 other." in note
    assert "Counting" not in note
    note = _note(draw(tmp_path, _ms_docs(tracker, default=None), page=page))
    assert "#3 is the single card whose landing frees the most, at 2 others." in note


@pytest.mark.parametrize(
    ("show_all", "lead"),
    [
        (True, "Counting cards in other milestones, "),
        (False, "Counting the hidden issues and cards in other milestones too, "),
    ],
    ids=["show all", "short view"],
)
def test_the_freeing_sentence_names_cards_the_milestone_filter_hides_apart(
    tmp_path: Path, show_all: bool, lead: str
) -> None:
    """Protects the freeing count from sending a reader to Show all for cards it cannot show.

    #1 and #2 in MVP 2 each free one card in MVP 3, and #6 frees #5 in
    MVP 2, which the short view hides. Show all cannot reveal a card in
    another milestone, so the sentence names those apart from the hidden
    issues, and on a tie it says nothing in MVP 2 frees more.
    """
    tracker = [
        (1, "MVP 2", "ready", ()),
        (2, "MVP 2", "ready", ()),
        (3, "MVP 3", "ready", (1,)),
        (4, "MVP 3", "ready", (2,)),
        (5, "MVP 2", "ready", (6,)),
        (6, "MVP 2", "ready", ()),
    ]
    page = _show_all_page(tmp_path) if show_all else PAGE
    note = _note(draw(tmp_path, _ms_docs(tracker, ranked=(1, 2, 6)), page=page))
    assert f"{lead}#1, #2 and #6 each free 1 other, and nothing in MVP 2 frees more." in note


def test_a_milestone_waiting_on_another_says_nothing_waits_on_it(tmp_path: Path) -> None:
    """Protects the freeing clause from denying a wait the board draws.

    #1 in MVP 2 waits on #3 in MVP 3, so the board draws it one step behind.
    Nothing waits on a card in MVP 2, so the clause says that rather than that
    no card is waiting on another. On All, #3 frees #1.
    """
    tracker = [(1, "MVP 2", "ready", (3,)), (2, "MVP 2", "ready", ()), (3, "MVP 3", "ready", ())]
    page = _show_all_page(tmp_path)
    ids = draw(tmp_path, _ms_docs(tracker), page=page)
    assert "waits on #3" in text(ids, "board")
    note = _note(ids)
    assert "Nothing waits on a card in MVP 2, so landing one frees nothing." in note
    assert "No card here is waiting on another" not in note
    note = _note(draw(tmp_path, _ms_docs(tracker, default=None), page=page))
    assert "#3 is the single card whose landing frees the most, at 1 other." in note


def test_the_footer_warns_only_of_what_the_chosen_milestone_draws_in_flight(
    tmp_path: Path,
) -> None:
    """Protects the footer from warning about an In flight section drawing nothing.

    #3's open pull request and #4's session are in MVP 3. Under MVP 2 the In
    flight section draws nothing, so the footer names no decay. On All it
    names both.
    """
    tracker = [
        (1, "MVP 2", "ready", ()),
        (3, "MVP 3", "ready", ()),
        (4, "MVP 3", "ready", ()),
    ]
    docs = _ms_docs(tracker, flying=(3,))
    docs["working"]["items"] = [{"n": 4, "kind": "build"}]
    foot = text(draw(tmp_path, docs), "foot")
    assert foot.endswith("is current as of the stamp above rather than live.")
    docs["state"]["milestoneDefault"] = None
    foot = text(draw(tmp_path, docs), "foot")
    assert "a session that has ended since then still reads as running" in foot
    assert "a review posted since then still reads as owed" in foot


@pytest.mark.parametrize(
    ("others", "said"),
    [
        (
            [(1, "MVP 2", "ready", (5,)), (5, "MVP 3", "ready", (3,)), (3, "MVP 4", "ready", ())],
            "#3 (MVP 4) and #5 (MVP 3) are in another milestone, so the milestone filter "
            "hides them",
        ),
        (
            [(1, "MVP 2", "ready", (10, 9)), (9, "MVP 3", "ready", ()), (10, "MVP 3", "ready", ())],
            "#9 (MVP 3) and #10 (MVP 3) are in another milestone, so the milestone filter "
            "hides them",
        ),
        (
            [(1, "MVP 2", "ready", (3,)), (3, "MVP 3", "ready", ())],
            "#3 (MVP 3) is in another milestone, so the milestone filter hides it",
        ),
    ],
    ids=["the walk reaches the higher first", "two digits", "one"],
)
def test_the_chain_bar_names_other_milestones_cards_in_number_order(
    tmp_path: Path, others: list[tuple], said: str
) -> None:
    """Protects the order and the number of the cards the chain bar names.

    The walk does not keep number order. #1 waits on #5, which waits on #3,
    so it reaches #5 first, and a sort as text would put #10 before #9. One
    card takes the singular.
    """
    docs = _ms_docs(others, ranked=(1,))
    assert said in text(draw(tmp_path, docs, click=1), "chainbar")


def test_a_milestone_name_is_escaped_wherever_the_page_draws_it(tmp_path: Path) -> None:
    """Protects the page from markup in a milestone's title.

    A milestone's title is anyone with triage access's text, and it lands in
    each option's value, its label and the sentences naming the chosen
    milestone.
    """
    odd = 'A&B "x" <i>'
    docs = _ms_docs([(1, odd, "ready", ()), (2, "MVP 3", "ready", ())], default=odd)
    ids = draw(tmp_path, docs)
    assert '<option value="A&amp;B &quot;x&quot; &lt;i&gt;">' in ids["mssel"]["html"]
    assert ">A&amp;B &quot;x&quot; &lt;i&gt; (1)</option>" in ids["mssel"]["html"]
    assert ids["mssel"]["value"] == odd
    for element in ("more", "flownote"):
        assert "&lt;i&gt;" in ids[element]["html"], element
        assert "<i>" not in ids[element]["html"], element


def test_options_come_back_when_a_board_names_a_default_again(tmp_path: Path) -> None:
    """Protects the selector from staying empty after a board without a default.

    The second board clears the options, so the third has to rebuild them
    rather than find them unchanged from the first.
    """
    rows = [(1, "MVP 2", "ready", ()), (2, "MVP 3", "ready", ())]
    first = _ms_docs(rows)
    second = _ms_docs(rows, default=NO_DEFAULT)
    second["state"]["updatedAt"] = "2026-10-01T12:30:00Z"
    third = _ms_docs(rows)
    third["state"]["updatedAt"] = "2026-10-01T13:00:00Z"
    ids, _ = run_fetch_page(tmp_path, [served(first), served(second), served(third)])
    assert not ids["msbar"]["hidden"]
    assert _options(ids) == [(MS_ALL, "All (2)"), ("MVP 2", "MVP 2 (1)"), ("MVP 3", "MVP 3 (1)")]


def test_a_redraw_with_the_same_milestones_leaves_the_options_alone(tmp_path: Path) -> None:
    """Protects a select the reader has open from a live redraw.

    Writing the options again closes an open select in a browser. A newer
    board with the same milestones redraws the page, and the options are
    written once in all. The copy of the page counts the writes to the
    select's options in an element of its own.
    """
    page = tmp_path / "count.html"
    shim = (
        "(function () {\n"
        '  var el = document.getElementById("mssel"), held = "";\n'
        '  var n = document.getElementById("mssel-writes"); n.innerHTML = "0";\n'
        '  Object.defineProperty(el, "innerHTML", { get: function () { return held; },\n'
        "    set: function (v) { held = v; n.innerHTML = String(+n.innerHTML + 1); } });\n"
        "})();"
    )
    page.write_text(
        PAGE.read_text(encoding="utf-8").replace("<script>", "<script>\n" + shim, 1),
        encoding="utf-8",
    )
    rows = [(1, "MVP 2", "ready", ()), (2, "MVP 3", "ready", ())]
    first, second = _ms_docs(rows), _ms_docs(rows)
    second["state"]["issues"]["open"] = 3
    second["state"]["updatedAt"] = "2026-10-01T12:30:00Z"
    ids, _ = run_fetch_page(tmp_path, [served(first), served(second)], page=page)
    assert text(ids, "strip").startswith("3 open issues")
    assert ids["mssel-writes"]["html"] == "1"


@pytest.mark.parametrize(
    ("kinds", "ranked", "flying", "default", "reason"),
    [
        ({}, (3,), (), "MVP 2", "nothing in MVP 2 is ranked"),
        (
            {1: "deferred"},
            (1, 3),
            (),
            "MVP 2",
            "nothing in MVP 2 left in the ranking is a card anybody can take",
        ),
        (
            {},
            (1, 3),
            (1,),
            "MVP 2",
            "nothing in MVP 2 left in the ranking is a card anybody can take",
        ),
        ({}, (), (), "MVP 2", "nothing left in the ranking is a card anybody can take"),
        (
            {1: "deferred"},
            (1,),
            (),
            "MVP 2",
            "nothing left in the ranking is a card anybody can take",
        ),
        ({1: "deferred"}, (1,), (), None, "nothing left in the ranking is a card anybody can take"),
    ],
    ids=[
        "ranked elsewhere",
        "deferred here, ranked elsewhere",
        "in flight here, ranked elsewhere",
        "nothing ranked",
        "deferred here only",
        "deferred on All",
    ],
)
def test_the_order_note_says_why_no_card_in_the_milestone_carries_a_position(
    tmp_path: Path, kinds: dict, ranked: tuple, flying: tuple, default: object, reason: str
) -> None:
    """Protects the order note's reason from going false under a filter.

    With the only ranked card in MVP 3, free to take there, the old sentence
    said nothing in the ranking could be taken. Under MVP 2 it says nothing in
    MVP 2 is ranked, and nothing in MVP 2 can be taken when MVP 2's ranked
    cards are all deferred or in flight beside a ranked card elsewhere. Every
    other case keeps the sentence it had.
    """
    tracker = [
        (1, "MVP 2", kinds.get(1, "ready"), ()),
        (2, "MVP 2", "ready", ()),
        (3, "MVP 3", "ready", ()),
    ]
    docs = _ms_docs(tracker, ranked=ranked, flying=flying, default=default)
    note = text(draw(tmp_path, docs), "ordernote")
    assert note.endswith(
        f"Priority is not a key today, because {reason}. Pick a card to trace its chain."
    )


# ---- A board ranked by order lines alone ----
#
# A board whose state carries ``ranking: "order"`` ranks cards by their order
# lines alone, so it can rank nothing at all. Its page then draws every card
# rather than an empty build order, and its line above the board and its
# order note say which case holds. The cases are ported from
# ``tests/component/test_board_page.py`` in l3a0/marketlake at commit
# ``cc9d3432``. The generator writes the key only when its caller sets the
# ``ranking`` input, so a board without it is every current caller's, and each
# case below also draws that board, which has to read as it did before.


def _order_docs(cards: list[tuple], **kwargs: object) -> dict:
    """``_ms_docs`` on a board ranked by order lines, where every band is 0."""
    docs = _ms_docs(cards, **kwargs)
    docs["state"]["ranking"] = "order"
    for entry in docs["next"]["items"]:
        entry["band"] = 0
    return docs


def _banded(docs: dict) -> dict:
    """The same board with no ``state.ranking``, as the band rule writes it."""
    plain = json.loads(json.dumps(docs))
    del plain["state"]["ranking"]
    return plain


ORDER_NOTE_END = "Pick a card to trace its chain."


def _why(reason: str) -> str:
    return f"Priority is not a key today, because {reason}. {ORDER_NOTE_END}"


# Two cards in MVP 2, one behind the other, a parent in MVP 2 and a card in MVP 3.
UNRANKED_CARDS = [
    (1, "MVP 2", "ready", ()),
    (2, "MVP 2", "ready", (1,)),
    (3, "MVP 2", "parent", ()),
    (4, "MVP 3", "ready", ()),
]


def test_with_nothing_ranked_every_card_in_the_milestone_is_drawn(tmp_path: Path) -> None:
    """Protects a repository with no band labels from an empty board.

    With nothing ranked, the ranked-only view drew only the milestone's parent
    under a line calling it ranked. Under ``order`` every card in MVP 2 not in
    flight is drawn, the line says why and offers no toggle, and the order note
    says nothing is ranked. With the key absent the page draws what it drew
    before.
    """
    docs = _order_docs(UNRANKED_CARDS)
    ids = draw(tmp_path, docs)
    assert cards(ids, "board") == {1, 2, 3}
    assert text(ids, "more") == (
        "Nothing in MVP 2 is ranked yet, so all 3 open issues in MVP 2 not in flight are showing."
    )
    assert "data-toggle" not in ids["more"]["html"]
    assert text(ids, "ordernote").endswith(_why("nothing is ranked"))
    ids = draw(tmp_path, _banded(docs))
    assert cards(ids, "board") == {3}
    assert text(ids, "more") == (
        "Showing the 0 ranked cards and 1 parent in MVP 2. 2 other open issues in MVP 2 are not "
        "in the priority order. Show all 3"
    )
    assert text(ids, "ordernote").endswith(
        _why("nothing left in the ranking is a card anybody can take")
    )


def test_with_nothing_ranked_on_all_every_card_is_drawn(tmp_path: Path) -> None:
    """Protects the unranked view on a board with no milestone selector."""
    docs = _order_docs(UNRANKED_CARDS, default=NO_DEFAULT)
    ids = draw(tmp_path, docs)
    assert cards(ids, "board") == {1, 2, 3, 4}
    assert text(ids, "more") == (
        "Nothing is ranked yet, so all 4 open issues not in flight are showing."
    )
    ids = draw(tmp_path, _banded(docs))
    assert cards(ids, "board") == set()
    assert text(ids, "more") == (
        "Showing the 0 ranked cards. 4 other open issues are not in the priority order. Show all 4"
    )


def test_a_stored_show_all_choice_changes_nothing_while_nothing_is_ranked(tmp_path: Path) -> None:
    """Protects the line from a toggle that would change nothing."""
    ids = draw(tmp_path, _order_docs(UNRANKED_CARDS), page=_show_all_page(tmp_path))
    assert cards(ids, "board") == {1, 2, 3}
    assert text(ids, "more") == (
        "Nothing in MVP 2 is ranked yet, so all 3 open issues in MVP 2 not in flight are showing."
    )


def test_with_one_card_unranked_the_line_says_it_in_the_singular(tmp_path: Path) -> None:
    ids = draw(tmp_path, _order_docs([(1, "MVP 2", "ready", ())]))
    assert text(ids, "more") == (
        "Nothing in MVP 2 is ranked yet, so the 1 open issue in MVP 2 not in flight is showing."
    )


def test_a_ranked_card_keeps_the_ranked_only_view(tmp_path: Path) -> None:
    """Protects the ranked-only view, which the fallback leaves alone once a card ranks.

    The line reads as it does under the band rule.
    """
    docs = _order_docs(UNRANKED_CARDS, ranked=(1,))
    ids = draw(tmp_path, docs)
    assert cards(ids, "board") == {1, 3}
    line = (
        "Showing the 1 ranked card and 1 parent in MVP 2. 1 other open issue in MVP 2 is not in "
        "the priority order. Show all 3"
    )
    assert text(ids, "more") == line
    assert text(draw(tmp_path, _banded(docs)), "more") == line


IN_FLIGHT = _why("every ranked card in MVP 2 is in the In flight section above")


def test_with_every_ranked_card_in_flight_the_line_and_note_say_so(tmp_path: Path) -> None:
    """Protects the line from saying nothing is ranked while a ranked card is in flight.

    A card in flight can be planned with nobody on it, so the note does not
    call it a card nobody can take. With the key absent the page draws what
    it drew before.
    """
    docs = _order_docs(
        [(1, "MVP 2", "ready", ()), (2, "MVP 2", "ready", ())], ranked=(2,), flying=(2,)
    )
    ids = draw(tmp_path, docs)
    assert cards(ids, "flow") == {2}
    assert cards(ids, "board") == set()
    assert text(ids, "more") == (
        "Every ranked card in MVP 2 is in flight, so no card is showing here. 1 other open "
        "issue in MVP 2 is not in the priority order. Show all 1"
    )
    assert text(ids, "ordernote").endswith(IN_FLIGHT)
    ids = draw(tmp_path, _banded(docs))
    assert text(ids, "more") == (
        "Showing the 0 ranked cards in MVP 2. 1 other open issue in MVP 2 is not in the "
        "priority order. Show all 1"
    )
    assert text(ids, "ordernote").endswith(
        _why("nothing left in the ranking is a card anybody can take")
    )


def test_with_every_ranked_card_in_flight_and_nothing_hidden_the_line_says_why(
    tmp_path: Path,
) -> None:
    """Protects an empty board from reading as one that failed to draw."""
    docs = _order_docs([(2, "MVP 2", "ready", ())], ranked=(2,), flying=(2,))
    ids = draw(tmp_path, docs)
    assert cards(ids, "board") == set()
    assert text(ids, "more") == (
        "Every ranked card in MVP 2 is in flight, so no card is showing here."
    )
    assert text(draw(tmp_path, _banded(docs)), "more") == ""


def test_with_every_ranked_card_in_flight_a_parent_is_not_called_ranked(tmp_path: Path) -> None:
    docs = _order_docs(
        [(1, "MVP 2", "ready", ()), (2, "MVP 2", "ready", ()), (4, "MVP 2", "parent", ())],
        ranked=(2,),
        flying=(2,),
    )
    ids = draw(tmp_path, docs)
    assert cards(ids, "board") == {4}
    assert text(ids, "more") == (
        "Every ranked card in MVP 2 is in flight, so only 1 parent is showing here. 1 other "
        "open issue in MVP 2 is not in the priority order. Show all 2"
    )
    assert text(ids, "ordernote").endswith(IN_FLIGHT)


def test_a_ranked_parent_alone_in_the_ranking_keeps_the_ranked_only_view(
    tmp_path: Path,
) -> None:
    """Protects the fallback from firing while the ranking names a card here."""
    docs = _order_docs([(1, "MVP 2", "ready", ()), (4, "MVP 2", "parent", ())], ranked=(4,))
    ids = draw(tmp_path, docs)
    assert cards(ids, "board") == {4}
    assert text(ids, "more") == (
        "Showing the 1 ranked card in MVP 2. 1 other open issue in MVP 2 is not in the "
        "priority order. Show all 2"
    )


def test_a_deferred_card_alone_in_the_ranking_leaves_the_milestone_unranked(
    tmp_path: Path,
) -> None:
    """Protects the fallback's count of what is ranked from a position no card draws.

    A deferred card draws no position, so it does not count as ranked here
    either, and the note's reason stays true, since the ranking itself says
    nobody should take a deferred card.
    """
    docs = _order_docs([(1, "MVP 2", "deferred", ())], ranked=(1,))
    ids = draw(tmp_path, docs)
    assert cards(ids, "board") == {1}
    assert text(ids, "more") == (
        "Nothing in MVP 2 is ranked yet, so the 1 open issue in MVP 2 not in flight is showing."
    )
    assert text(ids, "ordernote").endswith(
        _why("nothing left in the ranking is a card anybody can take")
    )


def test_a_ranking_in_another_milestone_leaves_this_one_unranked(tmp_path: Path) -> None:
    """Protects the note from calling a free card elsewhere one nobody can take."""
    docs = _order_docs(UNRANKED_CARDS, ranked=(4,))
    ids = draw(tmp_path, docs)
    assert cards(ids, "board") == {1, 2, 3}
    assert text(ids, "more") == (
        "Nothing in MVP 2 is ranked yet, so all 3 open issues in MVP 2 not in flight are showing."
    )
    assert text(ids, "ordernote").endswith(_why("nothing in MVP 2 is ranked"))


def test_a_milestone_with_every_card_in_flight_draws_no_unranked_line(tmp_path: Path) -> None:
    ids = draw(tmp_path, _order_docs([(2, "MVP 2", "ready", ())], flying=(2,)))
    assert cards(ids, "flow") == {2}
    assert text(ids, "more") == ""


def test_a_deferred_card_ranked_here_beside_a_free_one_elsewhere_names_the_milestone(
    tmp_path: Path,
) -> None:
    """Protects the note from saying the whole ranking holds nothing to take.

    #4 is ranked and free in MVP 3, so only the cards ranked in MVP 2 are ones
    nobody can take.
    """
    docs = _order_docs(
        [(1, "MVP 2", "deferred", ()), (2, "MVP 2", "ready", ()), (4, "MVP 3", "ready", ())],
        ranked=(1, 4),
    )
    assert text(draw(tmp_path, docs), "ordernote").endswith(
        _why("nothing in MVP 2 left in the ranking is a card anybody can take")
    )


def test_a_board_ranked_by_order_draws_its_ranked_cards_as_before(tmp_path: Path) -> None:
    """Protects every element the key does not concern from moving.

    On a board with a ranked card in view, free and drawn, the page draws the
    same thing whether or not the board carries ``ranking``.
    """
    docs = _order_docs(UNRANKED_CARDS, ranked=(1, 4), flying=(2,))
    plain = draw(tmp_path, _banded(docs))
    ordered = draw(tmp_path, docs)
    for element in plain:
        assert ordered[element]["html"] == plain[element]["html"], element


SHOW_ALL_KEY = "board-all:octo-org/octo-repo"


def _toggled_page(tmp_path: Path, stored: dict[str, str], *, hits: bool = True) -> Path:
    """A copy of the page that presses the line's handler once the board is drawn.

    Storage starts as ``stored``. ``hits`` says whether the pressed target is
    the toggle button, which the handler asks through ``matches``. The driver
    answers held fetches after every timer, so a function pushed onto
    ``__HELD`` runs on the drawn page, and the storage shim keeps its writes
    in ``__STORED``, which the driver reports.
    """
    page = _stored_page(tmp_path, stored)
    answer = "true" if hits else "false"
    press = (
        "__HELD.push(function () { store.more.onclick("
        f"{{ target: {{ matches: function () {{ return {answer}; }} }} }}); }});\n"
    )
    page.write_text(
        page.read_text(encoding="utf-8").replace("</script>", press + "</script>", 1),
        encoding="utf-8",
    )
    return page


def _toggle_docs(ranking: str | None) -> dict:
    """Three cards in MVP 2 and one in MVP 3, with #1 ranked, under ``ranking``."""
    docs = _ms_docs(UNRANKED_CARDS, ranked=(1,))
    if ranking:
        docs["state"]["ranking"] = ranking
    return docs


@pytest.mark.parametrize("ranking", [None, "order"], ids=["band rule", "order"])
def test_the_show_all_toggle_draws_every_card_and_stores_the_choice(
    tmp_path: Path, ranking: str | None
) -> None:
    """Protects the button above the board, which no other test presses.

    Pressing Show all draws every card in the milestone not in flight, says
    so, and stores the choice under the repository's key. Both rules share the
    one handler.
    """
    page = _toggled_page(tmp_path, {})
    result = run_page(tmp_path, [served(_toggle_docs(ranking))], page=page)
    assert cards(result["ids"], "board") == {1, 2, 3}
    assert text(result["ids"], "more") == (
        "Showing all 3 open issues in MVP 2 not in flight. Show only the ranked cards"
    )
    assert result["stored"] == {SHOW_ALL_KEY: "1"}


@pytest.mark.parametrize("ranking", [None, "order"], ids=["band rule", "order"])
def test_pressing_the_toggle_on_show_all_returns_to_the_ranked_cards(
    tmp_path: Path, ranking: str | None
) -> None:
    """Protects the toggle from only ever turning Show all on.

    A reader who stored Show all and presses again gets the ranked cards back,
    and the stored choice goes back to off.
    """
    page = _toggled_page(tmp_path, {SHOW_ALL_KEY: "1"})
    result = run_page(tmp_path, [served(_toggle_docs(ranking))], page=page)
    assert cards(result["ids"], "board") == {1, 3}
    assert result["stored"] == {SHOW_ALL_KEY: "0"}


@pytest.mark.parametrize("ranking", [None, "order"], ids=["band rule", "order"])
def test_a_press_beside_the_toggle_changes_nothing(tmp_path: Path, ranking: str | None) -> None:
    """Protects the line from flipping the view on a press that missed the button."""
    page = _toggled_page(tmp_path, {}, hits=False)
    result = run_page(tmp_path, [served(_toggle_docs(ranking))], page=page)
    assert cards(result["ids"], "board") == {1, 3}
    assert result["stored"] == {}


def test_with_every_ranked_card_in_flight_two_parents_are_counted_in_the_plural(
    tmp_path: Path,
) -> None:
    """Protects the in-flight line's parent count past one."""
    docs = _order_docs(
        [
            (1, "MVP 2", "ready", ()),
            (2, "MVP 2", "ready", ()),
            (4, "MVP 2", "parent", ()),
            (5, "MVP 2", "parent", ()),
        ],
        ranked=(2,),
        flying=(2,),
    )
    assert text(draw(tmp_path, docs), "more") == (
        "Every ranked card in MVP 2 is in flight, so only 2 parents are showing here. 1 other "
        "open issue in MVP 2 is not in the priority order. Show all 3"
    )


def test_a_ranked_deferred_card_beside_one_in_flight_keeps_the_in_flight_reason(
    tmp_path: Path,
) -> None:
    """Protects the note from calling a ranking with a free card in it untakeable.

    #1 is deferred and #2 is ranked and in flight, so not every ranked card in
    MVP 2 is one nobody should take.
    """
    docs = _order_docs(
        [(1, "MVP 2", "deferred", ()), (2, "MVP 2", "ready", ())], ranked=(1, 2), flying=(2,)
    )
    assert text(draw(tmp_path, docs), "ordernote").endswith(IN_FLIGHT)
