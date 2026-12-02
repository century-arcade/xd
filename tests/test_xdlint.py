"""Tests for xdlint.py.

Layout:
    helpers          - rebus parsing, slot enumeration, answer validation
    parser           - section detection, auto-recovery, clue parsing edge cases
    rules            - one positive case for each rule, plus key negative cases
                       for rules whose semantics changed in the recent review
    fixers           - per-fixer behavior plus pipeline / idempotence
    cli              - argument-driven active-set construction and exit gating

Each test prefers building findings via run_checks() with an explicit
active-codes set, so unrelated rules don't pollute the assertion.
"""
import io
import sys
import textwrap
from contextlib import redirect_stdout, redirect_stderr

import pytest

import xdlint


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _clear_slot_cache():
    """The module-level slot cache is keyed on id(ctx); ids may collide
    across tests, so wipe between tests."""
    xdlint._SLOT_CACHE.clear()
    yield
    xdlint._SLOT_CACHE.clear()


def make_ctx(text, filename="t.xd"):
    parsed = xdlint.parse(text)
    return xdlint.Ctx(filename=filename, text=text, parsed=parsed)


def run_rule(code, text, filename="t.xd"):
    """Run a single rule by code and return its findings."""
    ctx = make_ctx(text, filename)
    fn = next(f for (c, _s, _n, _e, f) in xdlint.RULES if c == code)
    return list(fn(ctx))


def codes_emitted(text, active=None, filename="t.xd"):
    ctx = make_ctx(text, filename)
    return [f.code for f in xdlint.run_checks(ctx, active)]


# A small valid puzzle used as a base for negative tests. Slots are
# A1=ABC, A3=FGH, D1=ADF, D2=CEH (3x3 with one block at (1,1)).
SIMPLE = textwrap.dedent("""\
    Title: T
    Author: A
    Date: 2024-01-01


    ABC
    D#E
    FGH


    A1. First ~ ABC
    A3. Second ~ FGH

    D1. Down one ~ ADF
    D2. Down two ~ CEH
""")


def test_simple_puzzle_is_clean():
    """SIMPLE is the negative-case baseline; if it ever stops being clean,
    every test in this file built on top of it is suspect."""
    findings = codes_emitted(SIMPLE, filename="src2024-01-01.xd")
    # XD107/XD108/XD106 etc. are warnings about missing/duplicate headers;
    # SIMPLE has Title/Author/Date so they shouldn't fire. XD202 is order;
    # the headers are in canonical order. No grid/clue issues either.
    assert findings == [], f"SIMPLE not clean: {findings}"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class TestRebusParsing:
    def test_plain_value(self):
        r = xdlint.parse_rebus_value("ONE")
        assert r.across == ["ONE"]
        assert r.down == ["ONE"]
        assert not r.is_directional

    def test_directional(self):
        r = xdlint.parse_rebus_value("IE/EI")
        assert r.across == ["IE"]
        assert r.down == ["EI"]
        assert r.is_directional

    def test_schrodinger(self):
        r = xdlint.parse_rebus_value("A|B")
        assert r.across == ["A", "B"]
        assert r.down == ["A", "B"]
        assert not r.is_directional
        assert r.is_schrodinger(0)
        assert r.is_schrodinger(1)

    def test_directional_with_schrodinger_in_one_half(self):
        r = xdlint.parse_rebus_value("SE/S|E")
        assert r.across == ["SE"]
        assert r.down == ["S", "E"]
        assert r.is_directional

    def test_literal_slash_when_one_half_empty(self):
        # '/' with empty before is a literal '/' cell, not a directional split.
        r = xdlint.parse_rebus_value("/")
        assert r.across == ["/"]
        assert r.down == ["/"]

    def test_one_sided_half_reads_nothing_that_way(self):
        # 'PERP/' reads PERP across and nothing down; '/CON' the reverse.
        r = xdlint.parse_rebus_value("PERP/")
        assert r.across == ["PERP"]
        assert r.down == [""]
        assert r.is_directional
        r = xdlint.parse_rebus_value("/CON")
        assert r.across == [""]
        assert r.down == ["CON"]

    def test_pipe_with_one_part_is_literal(self):
        # 'A|' has an empty part, so it's not a Schrödinger operator.
        r = xdlint.parse_rebus_value("A|")
        assert r.across == ["A|"]

    def test_parse_rebus_header(self):
        m = xdlint.parse_rebus_header("1=ONE 2=TWO 3=A/B")
        assert set(m) == {"1", "2", "3"}
        assert m["1"].across == ["ONE"]
        assert m["3"].across == ["A"]
        assert m["3"].down == ["B"]

    def test_parse_rebus_header_skips_garbage(self):
        # A multi-char key, a no-equals token, and an empty piece all skipped.
        m = xdlint.parse_rebus_header("1=ONE bare 22=BAD =EMPTY")
        assert set(m) == {"1"}

    def test_parse_rebus_header_tolerates_commas(self):
        # XD109 flags the comma form, but the parser must still extract
        # the entries so XD006/XD007 don't degenerate on those files.
        m = xdlint.parse_rebus_header("1=ONE,2=TWO,3=A/B")
        assert set(m) == {"1", "2", "3"}
        assert m["1"].across == ["ONE"]
        assert m["3"].across == ["A"] and m["3"].down == ["B"]

    def test_parse_rebus_header_mixed_separators(self):
        # Comma + space combinations also tolerated.
        m = xdlint.parse_rebus_header("1=ONE, 2=TWO  3=THREE")
        assert set(m) == {"1", "2", "3"}


class TestEnumerateSlots:
    def test_simple_3x3(self):
        grid = [
            xdlint.GridRow(line=1, cells="ABC"),
            xdlint.GridRow(line=2, cells="D#E"),
            xdlint.GridRow(line=3, cells="FGH"),
        ]
        slots = xdlint.enumerate_slots(grid)
        positions = {(d, n): cells for (d, n, _r, _c, cells) in slots}
        assert (("A", 1) in positions and len(positions[("A", 1)]) == 3)
        assert (("D", 1) in positions and len(positions[("D", 1)]) == 3)
        assert (("D", 2) in positions and len(positions[("D", 2)]) == 3)
        assert (("A", 3) in positions and len(positions[("A", 3)]) == 3)

    def test_skips_length_one_slots(self):
        grid = [
            xdlint.GridRow(line=1, cells="A#B"),
            xdlint.GridRow(line=2, cells="###"),
            xdlint.GridRow(line=3, cells="C#D"),
        ]
        # No slot is longer than 1 cell; nothing should be emitted.
        assert xdlint.enumerate_slots(grid) == []

    def test_empty_grid(self):
        assert xdlint.enumerate_slots([]) == []


class TestAnswerValidation:
    def _validate(self, answer, slot_cells, grid_rows, rebus, direction_idx=0):
        grid = [xdlint.GridRow(line=i + 1, cells=row)
                for i, row in enumerate(grid_rows)]
        return xdlint._validate_answer_against_slot(
            answer, slot_cells, grid, rebus, direction_idx,
        )

    def test_plain_match(self):
        result = self._validate("ABC", [(0, 0), (0, 1), (0, 2)], ["ABC"], {})
        assert result is None

    def test_too_short(self):
        result = self._validate("AB", [(0, 0), (0, 1), (0, 2)], ["ABC"], {})
        assert result is not None and result[0] == "XD006"

    def test_too_long(self):
        result = self._validate("ABCD", [(0, 0), (0, 1), (0, 2)], ["ABC"], {})
        assert result is not None and result[0] == "XD006"

    def test_letter_mismatch(self):
        result = self._validate("AXC", [(0, 0), (0, 1), (0, 2)], ["ABC"], {})
        assert result is not None and result[0] == "XD007"

    def test_wildcard_accepts_anything(self):
        result = self._validate("AZC", [(0, 0), (0, 1), (0, 2)], ["A.C"], {})
        assert result is None

    def test_rebus_plain(self):
        rebus = {"1": xdlint.RebusExpansion(across=["ONE"], down=["ONE"])}
        result = self._validate("ONEB", [(0, 0), (0, 1)], ["1B"], rebus, 0)
        assert result is None

    def test_rebus_directional_quantum_form(self):
        # 1=IE/EI; an across clue can declare the across reading 'IE'
        # alone (the "quantum" form — single full spelling using one
        # direction's alt). The down reading 'EI' is also accepted
        # because the validator unions across+down at each cell.
        rebus = {"1": xdlint.RebusExpansion(across=["IE"], down=["EI"])}
        assert self._validate("IE", [(0, 0)], ["1"], rebus, 0) is None
        assert self._validate("EI", [(0, 0)], ["1"], rebus, 0) is None

    def test_rebus_schrodinger_spelled_out_form(self):
        # Both readings on the clue line, separated by ' / ' (with spaces).
        rebus = {"1": xdlint.RebusExpansion(across=["IE"], down=["EI"])}
        assert self._validate("IE / EI", [(0, 0)], ["1"], rebus, 0) is None

    def test_rebus_inline_embed_form_rejected(self):
        # The deprecated inline-embed form 'IE/EI' (no surrounding spaces
        # around the slash) is no longer accepted: after consuming 'IE'
        # at the rebus cell, the trailing '/EI' has no slot to match.
        rebus = {"1": xdlint.RebusExpansion(across=["IE"], down=["EI"])}
        result = self._validate("IE/EI", [(0, 0)], ["1"], rebus, 0)
        assert result is not None and result[0] == "XD006"

    def test_rebus_multichar_kitkat_style(self):
        # Real-world example: every rebus cell reads KIT across, KAT down.
        # Quantum form picks one; spelled-out form lists both.
        rebus = {"1": xdlint.RebusExpansion(across=["KIT"], down=["KAT"])}
        assert self._validate("KIT", [(0, 0)], ["1"], rebus, 0) is None
        assert self._validate("KAT", [(0, 0)], ["1"], rebus, 0) is None
        assert self._validate("KIT / KAT", [(0, 0)], ["1"], rebus, 0) is None

    def test_rebus_full_schrodinger_answer(self):
        # CLINTON/BOBDOLE-style: every cell is Schrödinger, but the
        # alternatives are inter-dependent so only two spellings are
        # legal. Validator just checks each declared spelling cell-by-cell.
        rebus = {
            "C": xdlint.RebusExpansion(across=["C", "P"], down=["C", "P"]),
            "I": xdlint.RebusExpansion(across=["I", "E"], down=["I", "E"]),
            "G": xdlint.RebusExpansion(across=["G", "N"], down=["G", "N"]),
            "A": xdlint.RebusExpansion(across=["A", "I"], down=["A", "I"]),
            "R": xdlint.RebusExpansion(across=["R", "S"], down=["R", "S"]),
        }
        cells = [(0, 0), (0, 1), (0, 2), (0, 3), (0, 4)]
        grid_row = "CIGAR"  # rebus keys placed in order
        assert self._validate("CIGAR / PENIS", cells, [grid_row], rebus, 0) is None
        # Either reading alone is also fine.
        assert self._validate("CIGAR", cells, [grid_row], rebus, 0) is None
        assert self._validate("PENIS", cells, [grid_row], rebus, 0) is None

    def test_rebus_quantum_unequal_length_alts(self):
        # Real-world example: PH/F where every across clue at the rebus
        # cell reads 'PH' and every down cross reads 'F'. Longest-first
        # alt matching handles the asymmetry without backtracking.
        rebus = {"1": xdlint.RebusExpansion(across=["PH"], down=["F"])}
        # Across slot: G R A {1} → "GRAPH"
        assert self._validate("GRAPH", [(0, 0), (0, 1), (0, 2), (0, 3)],
                              ["GRA1"], rebus, 0) is None
        # Down slot: O {1} → "OF"
        assert self._validate("OF", [(0, 0), (1, 0)],
                              ["O", "1"], rebus, 1) is None
        # Spelled-out Schrödinger form across the same cell.
        assert self._validate("GRAPH / GRAF",
                              [(0, 0), (0, 1), (0, 2), (0, 3)],
                              ["GRA1"], rebus, 0) is None

    def test_rebus_schrodinger_with_asymmetric_down_expansion(self):
        # Real-world: 1=E|A/EA. Across is Schrödinger over single chars
        # E or A; down expands the cell to BOTH letters, making the down
        # cross one cell shorter than its declared answer.
        # Example: across = STATIONERY / STATIONARY, down = TEARS.
        rebus = {"1": xdlint.RebusExpansion(across=["E", "A"], down=["EA"])}
        # Across, spelled-out form (10-cell slot).
        across_cells = [(0, i) for i in range(10)]
        across_grid = ["STATION1RY"]
        assert self._validate("STATIONERY / STATIONARY",
                              across_cells, across_grid, rebus, 0) is None
        # Down, single 5-char answer in a 4-cell slot (rebus consumes 2).
        down_cells = [(0, 0), (1, 0), (2, 0), (3, 0)]
        down_grid = ["T", "1", "R", "S"]
        assert self._validate("TEARS", down_cells, down_grid, rebus, 1) is None

    def test_rebus_adjacent_schrodinger_cells_backtrack(self):
        # nyt2018-01-07: 1=E|A/EA 2=A|I/AI side by side under DEALAMEAL /
        # DAILYMAIL. Longest-first alone lets cell 1 swallow 'EA' and
        # strands cell 2 on 'L'; the walk must back up and take 'E'.
        rebus = {"1": xdlint.RebusExpansion(across=["E", "A"], down=["EA"]),
                 "2": xdlint.RebusExpansion(across=["A", "I"], down=["AI"])}
        cells = [(0, i) for i in range(4)]
        assert self._validate("DEAL", cells, ["D12L"], rebus, 0) is None
        assert self._validate("DAIL", cells, ["D12L"], rebus, 0) is None
        assert self._validate("DEAL / DAIL", cells, ["D12L"], rebus, 0) is None
        # Down through cell 1 still takes both letters.
        assert self._validate("UNEASY", [(i, 0) for i in range(5)],
                              ["U", "N", "1", "S", "Y"], rebus, 1) is None
        # A genuine mismatch still reports where the greedy walk failed.
        result = self._validate("DEXL", cells, ["D12L"], rebus, 0)
        assert result is not None and result[0] == "XD007"

    def test_rebus_literal_slash_cell_unaffected(self):
        # Rebus value '1=/' means the cell content is a literal '/'.
        # Splitting the declared answer on ' / ' must NOT split on the
        # bare '/' inside the answer.
        rebus = {"1": xdlint.RebusExpansion(across=["/"], down=["/"])}
        # 3-cell across slot: I, /, O — declared "I/O".
        assert self._validate("I/O", [(0, 0), (0, 1), (0, 2)],
                              ["I1O"], rebus, 0) is None

    def test_one_sided_rebus_across_letters_down_empty(self):
        # Row SU10ACS with 1=PERP/ 0=: across reads SUPERPACS, and a down
        # through cell 1 or cell 0 reads nothing there.
        rebus = {"1": xdlint.parse_rebus_value("PERP/"),
                 "0": xdlint.parse_rebus_value("")}
        row = ["SU10ACS"]
        assert self._validate("SUPERPACS", [(0, i) for i in range(7)],
                              row, rebus, 0) is None
        grid = ["T", "I", "1", "0", "E"]
        assert self._validate("TIE", [(i, 0) for i in range(5)],
                              grid, rebus, 1) is None

    def test_rebus_variable_length_alts_match_longest_first(self):
        """Regression test for the alt-by-length sort fix.
        With alts ['A','AB'] for a Schrödinger cell, declared answer 'AB'
        must match the longer alt; greedy short-first would consume only
        'A' and then misalign the rest of the slot."""
        rebus = {"1": xdlint.RebusExpansion(across=["A", "AB"], down=["A", "AB"])}
        # Single-cell slot, declared "AB" must match the AB alt cleanly.
        result = self._validate("AB", [(0, 0)], ["1"], rebus, 0)
        assert result is None


class TestGetHeaderAndGridGet:
    def test_get_header_case_insensitive(self):
        parsed = xdlint.parse("Title: T\nauthor: A\n\n\nAB\n\n\nA1. x ~ AB\n")
        assert xdlint.get_header(parsed, "title") == "T"
        assert xdlint.get_header(parsed, "AUTHOR") == "A"
        assert xdlint.get_header(parsed, "missing") is None

    def test_grid_get_out_of_bounds_is_block(self):
        grid = [xdlint.GridRow(line=1, cells="AB")]
        assert xdlint.grid_get(grid, -1, 0) == "#"
        assert xdlint.grid_get(grid, 1, 0) == "#"
        assert xdlint.grid_get(grid, 0, 5) == "#"
        assert xdlint.grid_get(grid, 0, 0) == "A"


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class TestParser:
    def test_implicit_mode_basic(self):
        parsed = xdlint.parse(SIMPLE)
        assert parsed.section_mode == "implicit"
        assert {h.key for h in parsed.headers} == {"Title", "Author", "Date"}
        assert len(parsed.grid) == 3
        assert len(parsed.clues) == 4

    def test_explicit_mode_detected(self):
        text = (
            "## Metadata\n"
            "Title: T\n"
            "## Grid\n"
            "ABC\n"
            "## Clues\n"
            "A1. x ~ ABC\n"
        )
        parsed = xdlint.parse(text)
        assert parsed.section_mode == "explicit"
        assert len(parsed.grid) == 1
        assert len(parsed.clues) == 1

    def test_unspaced_tilde_in_answer_uses_spaced_separator(self):
        """Regression: when both ' ~ ' and a bare '~' appear, the spaced
        form should be the answer separator. Without the fix, rfind('~')
        would split inside the answer."""
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            "A1. body ~ ANS~WER",
        )
        parsed = xdlint.parse(text)
        a1 = next(c for c in parsed.clues if c.pos == "A1")
        assert a1.body == "body"
        assert a1.answer == "ANS~WER"

    def test_bare_tilde_falls_back(self):
        text = SIMPLE.replace("A1. First ~ ABC", "A1. body~ABC")
        parsed = xdlint.parse(text)
        a1 = next(c for c in parsed.clues if c.pos == "A1")
        assert a1.body == "body"
        assert a1.answer == "ABC"

    def test_implicit_recovery_metadata_to_grid(self):
        """Missing 2-blank separator between metadata and grid: parser
        should auto-advance and emit XD019."""
        text = (
            "Title: T\n"
            "Date: 2024-01-01\n"
            "ABC\n"
            "D#E\n"
            "FGH\n"
            "\n"
            "\n"
            "A1. x ~ ABC\n"
            "A3. y ~ FGH\n"
            "D1. z ~ ADF\n"
            "D2. w ~ CEH\n"
        )
        parsed = xdlint.parse(text)
        assert any(f.code == "XD019" for f in parsed.parse_errors)
        assert len(parsed.grid) == 3

    def test_explicit_unknown_section_recorded_not_in_notes(self):
        """_unknown sections should populate ParsedXd.unknown_sections,
        not silently land in notes_text. (Regression for the original
        comment vs. behavior mismatch.)"""
        text = (
            "## Metadata\n"
            "Title: T\n"
            "## Foo\n"
            "this content should not become notes\n"
            "## Notes\n"
            "actual notes\n"
        )
        parsed = xdlint.parse(text)
        assert ("this content should not become notes"
                not in parsed.notes_text)
        assert "actual notes" in parsed.notes_text
        assert any(name == "Foo" for _, name in parsed.unknown_sections)

    def test_clue_metadata_anchored(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC\n",
            "A1. First ~ ABC\nA1 ^Refs: D1\n",
        )
        parsed = xdlint.parse(text)
        a1 = next(c for c in parsed.clues if c.pos == "A1")
        assert a1.metadata.get("refs") == "D1"

    def test_clue_metadata_misplaced_emits_xd021(self):
        text = "## Clues\nA9 ^Refs: D1\n"  # no preceding clue
        parsed = xdlint.parse(text)
        assert any(f.code == "XD021" for f in parsed.parse_errors)

    def test_clue_with_no_dot_emits_xd012(self):
        text = (
            "## Metadata\nTitle: T\n## Grid\nAB\n## Clues\n"
            "this is not a clue line ~ ANSWER\n"
        )
        parsed = xdlint.parse(text)
        assert any(f.code == "XD012" for f in parsed.parse_errors)


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

class TestErrorRules:
    def test_xd001_non_rectangular(self):
        text = SIMPLE.replace("D#E", "D#")
        f = run_rule("XD001", text)
        assert any("row width" in finding.message for finding in f)

    def test_xd001_clean_grid_silent(self):
        assert run_rule("XD001", SIMPLE) == []

    def test_xd002_unrecognized_grid_char(self):
        text = SIMPLE.replace("D#E", "D@E")  # '@' not a known cell char
        f = run_rule("XD002", text)
        assert any("'@'" in x.message for x in f)

    def test_xd002_silent_on_declared_rebus(self):
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=ONE\n\n\n"
            "1B\n\n\n"
            "A1. x ~ ONEB\n"
        )
        # '1' is a declared rebus key; XD002 must not fire on it.
        f = run_rule("XD002", text)
        assert f == []

    def test_unfilled_cells_are_not_errors(self):
        # '?' is v4's unfilled cell: a square whose letter isn't known (a
        # contest's held-back answers, a book printed without its key). Its
        # answers have '?' in the same places.
        text = (SIMPLE.replace("ABC\nD#E", "A?C\n?#E")
                      .replace("~ ABC", "~ A?C").replace("~ ADF", "~ A?F"))
        assert not {"XD002", "XD006", "XD007", "XD205"} & set(codes_emitted(text))

    def test_declared_question_mark_is_still_a_rebus_key(self):
        # v3 allowed '?' as a rebus key; declared, it reads as one.
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: ?=ONE\n\n\n"
            "?B\n\n\n"
            "A1. x ~ ONEB\n"
        )
        assert not {"XD002", "XD006", "XD007"} & set(codes_emitted(text))

    def test_xd003_rebus_key_unused(self):
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=ONE 2=TWO\n\n\n"
            "1B\n\n\n"
            "A1. x ~ ONEB\n"
        )
        f = run_rule("XD003", text)
        assert any("'2'" in x.message for x in f)

    def test_xd004_clue_with_no_slot(self):
        text = SIMPLE + "A99. extra ~ XXX\n"
        f = run_rule("XD004", text)
        assert any("A99" in x.message for x in f)

    def test_xd005_count_match_clean(self):
        """SIMPLE has 4 slots and 4 distinct clue positions; no finding."""
        assert run_rule("XD005", SIMPLE) == []

    def test_xd005_does_not_bail_on_cluegroup_clue(self):
        """Regression: a single non-A/D clue used to skip XD005 entirely.
        Now XD005 should still compare A/D positions to slot count."""
        # Add an X1 cluegroup clue, then *also* drop a real D clue so the
        # count actually mismatches. Without the fix, the X1 clue would
        # silence the rule.
        text = SIMPLE.replace("D2. Down two ~ CEH\n", "")
        text += "X1. cluegroup ~ XXX\n"
        f = run_rule("XD005", text)
        assert len(f) == 1
        assert "3" in f[0].message and "4" in f[0].message  # 3 positions vs 4 slots

    def test_xd006_too_short_answer(self):
        text = SIMPLE.replace("A1. First ~ ABC", "A1. First ~ AB")
        f = run_rule("XD006", text)
        assert any("A1" in x.message for x in f)

    def test_xd007_letter_mismatch(self):
        text = SIMPLE.replace("A1. First ~ ABC", "A1. First ~ AXC")
        f = run_rule("XD007", text)
        assert any("A1" in x.message for x in f)

    def test_xd008_duplicate_clue_position(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            "A1. First ~ ABC\nA1. duplicate ~ ABC",
        )
        f = run_rule("XD008", text)
        assert any("A1" in x.message and "duplicat" in x.message for x in f)

    def test_xd008_allowed_for_schrodinger(self):
        """Two clues at the same position are legal when the slot has a
        Schrödinger cell in that direction."""
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=A|B\n\n\n"
            "1XY\n\n\n"
            "A1. reading one ~ AXY\n"
            "A1. reading two ~ BXY\n"
            "D1. d one ~ A\n"
        )
        # Note: D1 is length 1 so won't be a slot; pretend it's there for clue count
        # but XD008 itself shouldn't flag the A1 duplication.
        f = run_rule("XD008", text)
        assert f == []

    def test_xd701_filename_date_mismatch(self):
        f = run_rule("XD701", SIMPLE, filename="puz2018-01-01.xd")
        assert any("2018" in x.message and "2024" in x.message for x in f)

    def test_xd701_silent_when_dates_match(self):
        f = run_rule("XD701", SIMPLE, filename="puz2024-01-01.xd")
        assert f == []

    def test_xd010_c1_codepoint(self):
        text = SIMPLE.replace("Title: T", "Title: Tfoo")
        f = run_rule("XD010", text)
        assert any("U+0091" in x.message for x in f)

    def test_xd010_finding_lists_both_candidates(self):
        # Finding should show cp1252 and Mac Roman candidates so the
        # user can pick when --fix declines to auto-fix.
        text = SIMPLE.replace("Title: T", "Title: Tfoo")
        f = run_rule("XD010", text)
        assert any("cp1252:" in x.message and "Mac Roman:" in x.message
                   for x in f)

    def test_xd010_finding_undefined_cp1252(self):
        # U+009D is undefined in cp1252; finding should say so but
        # still show the Mac Roman candidate.
        text = SIMPLE.replace("Title: T", "Title: Tfoo")
        f = run_rule("XD010", text)
        assert any("cp1252: undefined" in x.message
                   and "Mac Roman:" in x.message for x in f)

    def test_xd011_html_entity(self):
        text = SIMPLE.replace("Title: T", "Title: T &amp; U")
        f = run_rule("XD011", text)
        assert any("&amp;" in x.message for x in f)

    def test_xd014_broken_ref(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC\n",
            "A1. First ~ ABC\nA1 ^Refs: D99\n",
        )
        f = run_rule("XD014", text)
        assert any("D99" in x.message for x in f)

    def test_xd016_no_letters_in_grid(self):
        text = SIMPLE.replace("ABC\nD#E\nFGH", "###\n###\n###")
        f = run_rule("XD016", text)
        assert any("no answer cells" in x.message for x in f)

    def test_xd017_malformed_clue_position(self):
        text = SIMPLE.replace("A1. First ~ ABC", "A1x. First ~ ABC")
        f = run_rule("XD017", text)
        assert any("A1x" in x.message for x in f)

    def test_xd020_missing_required_section(self):
        text = "Title: T\nDate: 2024-01-01\n"  # no grid, no clues
        f = run_rule("XD020", text)
        msgs = " ".join(x.message for x in f)
        assert "no grid" in msgs and "no clues" in msgs


class TestWarningRules:
    def test_xd015_answer_word_in_clue(self):
        """Only fires when answer has explicit '|' word splits."""
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            "A1. The first abc letter ~ A|BC",
        )
        # Need a real word match: replace ABC slot with something that
        # has a real word.
        text = (
            "Title: T\nDate: 2024-01-01\n\n\n"
            "ABCDE\n\n\n"
            "A1. The cat sat ~ THE|CAT|SAT\n"
            "D1. _ ~ A\n"
            "D2. _ ~ B\n"
            "D3. _ ~ C\n"
            "D4. _ ~ D\n"
            "D5. _ ~ E\n"
        )
        f = run_rule("XD015", text)
        assert any("'cat'" in x.message or "'the'" in x.message
                   or "'sat'" in x.message for x in f)

    def test_xd018_multiple_tilde(self):
        text = SIMPLE.replace("A1. First ~ ABC", "A1. body ~ extra ~ ABC")
        f = run_rule("XD018", text)
        assert len(f) == 1

    def test_xd023_unclosed_parenthetical_flags_real_defect(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            'A1. "__ Soleil" (The Sun King ~ ABC',
        )
        f = run_rule("XD023", text)
        assert len(f) == 1
        assert "A1" in f[0].message

    def test_xd023_balanced_parens_clean(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            "A1. Word (with aside) here ~ ABC",
        )
        f = run_rule("XD023", text)
        assert f == []

    def test_xd023_smiley_not_flagged(self):
        # ':-(' has '(' glued to '-', not preceded by space — should be ignored.
        text = SIMPLE.replace("A1. First ~ ABC", "A1. Sad face :-( ~ ABC")
        f = run_rule("XD023", text)
        assert f == []

    def test_xd023_trailing_paren_not_flagged(self):
        # Bare trailing '(' as last char of body is ignored (likely smiley).
        text = SIMPLE.replace("A1. First ~ ABC", "A1. Frown ( ~ ABC")
        f = run_rule("XD023", text)
        assert f == []

    def test_xd023_paren_then_punct_not_flagged(self):
        # '(' followed by ',' or '.' — clue cues the literal paren character.
        text1 = SIMPLE.replace("A1. First ~ ABC", "A1. (, for example ~ ABC")
        text2 = SIMPLE.replace("A1. First ~ ABC", "A1. (. shapewise ~ ABC")
        assert run_rule("XD023", text1) == []
        assert run_rule("XD023", text2) == []

    def test_xd023_parenthetical_starting_with_quote(self):
        # Real parenthetical that opens with a quoted title: still flagged
        # when unclosed.
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            'A1. clue ("Moon River ~ ABC',
        )
        f = run_rule("XD023", text)
        assert len(f) == 1

    def test_xd023_fixer_appends_close_paren(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            'A1. "__ Soleil" (The Sun King ~ ABC',
        )
        new, n = xdlint.FIXERS["XD023"][1](text)
        assert n == 1
        assert 'A1. "__ Soleil" (The Sun King) ~ ABC\n' in new

    def test_xd023_fixer_skips_balanced(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            "A1. Word (with aside) here ~ ABC",
        )
        new, n = xdlint.FIXERS["XD023"][1](text)
        assert n == 0
        assert new == text

    def test_xd023_fixer_skips_wrong_bracket_type(self):
        # 'Seeped (through}' has unclosed '(' AND orphan '}'; fixer should
        # leave it alone since the right edit is ambiguous.
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            "A1. Seeped (through} ~ ABC",
        )
        new, n = xdlint.FIXERS["XD023"][1](text)
        assert n == 0
        assert new == text

    def test_xd023_fixer_idempotent(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            'A1. "__ Soleil" (The Sun King ~ ABC',
        )
        once, n1 = xdlint.FIXERS["XD023"][1](text)
        twice, n2 = xdlint.FIXERS["XD023"][1](once)
        assert n1 == 1
        assert n2 == 0
        assert once == twice

    def test_xd023_fixer_skips_multiple_unclosed(self):
        # opens=2, closes=0: ambiguous, leave alone.
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            "A1. (one (two ~ ABC",
        )
        new, n = xdlint.FIXERS["XD023"][1](text)
        assert n == 0
        assert new == text

    def test_xd101_backslash_in_clue(self):
        text = SIMPLE.replace("A1. First ~ ABC", "A1. has\\bs ~ ABC")
        f = run_rule("XD101", text)
        assert len(f) == 1
        assert "col" in f[0].message

    def test_xd101_column_uses_original_line_offset(self):
        """Regression: col was previously reported relative to the stripped
        clue, so leading whitespace shifted the value. Now it uses the
        original line."""
        # Spec doesn't allow leading whitespace on clue lines, but the
        # parser handles it; the rule's col should still be correct.
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            "    A1. has\\bs ~ ABC",
        )
        f = run_rule("XD101", text)
        assert len(f) == 1
        # 'col' should account for the 4 leading spaces. The '\' is at
        # index 11 in the original line ("    A1. has\bs..."), so col=12.
        assert "col 12" in f[0].message

    def test_xd102_extra_blank_lines(self):
        # Implicit mode auto-advances past 2 blanks in clues, so this rule
        # only meaningfully fires under explicit '## Clues' markers.
        text = (
            "## Metadata\nTitle: T\n"
            "## Grid\nABC\n"
            "## Clues\n"
            "A1. one ~ ABC\n"
            "\n\n\n"
            "A3. two ~ ABC\n"
        )
        f = run_rule("XD102", text)
        assert len(f) >= 1

    def test_xd103_editor_folded_into_author(self):
        text = SIMPLE.replace("Author: A", "Author: A / Ed. B")
        f = run_rule("XD103", text)
        assert len(f) == 1

    def test_xd104_non_standard_special(self):
        text = SIMPLE.replace("Author: A", "Author: A\nSpecial: weird")
        f = run_rule("XD104", text)
        assert any("'weird'" in x.message for x in f)

    def test_xd105_non_iso_date(self):
        text = SIMPLE.replace("Date: 2024-01-01", "Date: 1/1/2024")
        f = run_rule("XD105", text)
        assert len(f) == 1

    def test_xd106_missing_date(self):
        text = SIMPLE.replace("Date: 2024-01-01\n", "")
        f = run_rule("XD106", text)
        assert len(f) == 1

    def test_xd107_duplicate_header(self):
        text = SIMPLE.replace("Author: A", "Author: A\nAuthor: B")
        f = run_rule("XD107", text)
        assert any("Author" in x.message for x in f)

    def test_xd108_missing_title(self):
        text = SIMPLE.replace("Title: T\n", "")
        f = run_rule("XD108", text)
        assert len(f) == 1

    def test_xd109_comma_separated_rebus_header(self):
        text = SIMPLE.replace(
            "Title: T",
            "Title: T\nRebus: 1=ONE,2=TWO",
        )
        f = run_rule("XD109", text)
        assert any("comma" in x.message.lower() for x in f), f

    def test_xd109_silent_on_canonical_rebus_header(self):
        text = SIMPLE.replace(
            "Title: T",
            "Title: T\nRebus: 1=ONE 2=TWO",
        )
        f = run_rule("XD109", text)
        assert f == []

    def test_xd703_fires_on_inline_embed(self):
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=J/P\n\n\n"
            "1OKER\n\n\n"
            "A1. card game ~ J/POKER\n"
        )
        f = run_rule("XD703", text)
        assert any("J/POKER" in x.message and "JOKER / POKER" in x.message for x in f), f

    def test_xd703_silent_without_directional_rebus(self):
        # Same shape but rebus is non-directional — no firing.
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=ONE\n\n\n"
            "ONE12\n\n\n"  # 5-cell slot using 1=ONE plus literals
            "A1. clue ~ ONEONETWO\n"
        )
        f = run_rule("XD703", text)
        assert f == []

    def test_xd703_silent_on_canonical_spelled_out(self):
        # Already in canonical form — no firing.
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=J/P\n\n\n"
            "1OKER\n\n\n"
            "A1. card game ~ JOKER / POKER\n"
        )
        f = run_rule("XD703", text)
        assert f == []

    def test_xd703_silent_on_multi_alt_schrodinger(self):
        # Multi-alt rebus (1=A|B) doesn't trigger the precondition.
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=A|B\n\n\n"
            "1XY\n\n\n"
            "A1. one reading ~ AXY\n"
        )
        f = run_rule("XD703", text)
        assert f == []

    def test_xd704_fires_on_inline_embed(self):
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=J/P\n\n\n"
            "1OKER\n\n\n"
            "A1. card game ~ J/POKER\n"
        )
        f = run_rule("XD704", text)
        assert any("J/POKER" in x.message and "JOKER" in x.message for x in f), f

    def test_xd704_silent_on_spelled_out(self):
        # Already-expanded answer is skipped (collapse should be applied
        # to original inline-embed only).
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=J/P\n\n\n"
            "1OKER\n\n\n"
            "A1. card game ~ JOKER / POKER\n"
        )
        f = run_rule("XD704", text)
        assert f == []

    def test_xd110_indented_section_header(self):
        text = "  ## Metadata\nTitle: T\n## Grid\nAB\n## Clues\nA1. x ~ AB\n"
        f = run_rule("XD110", text)
        assert len(f) == 1

    def test_xd111_non_canonical_header(self):
        text = SIMPLE.replace("Author: A", "Author: A\nFoo: bar")
        f = run_rule("XD111", text)
        assert any("'Foo'" in x.message for x in f)


class TestInfoRules:
    def test_xd013_missing_refs_metadata(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            "A1. See 3-Across ~ ABC",
        )
        f = run_rule("XD013", text)
        assert len(f) == 1

    def test_xd013_silent_with_refs(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            "A1. See 3-Across ~ ABC\nA1 ^Refs: A3",
        )
        f = run_rule("XD013", text)
        assert f == []

    def test_xd201_trailing_whitespace(self):
        text = SIMPLE.replace("Title: T\n", "Title: T   \n")
        f = run_rule("XD201", text)
        assert len(f) == 1

    def test_xd202_headers_out_of_order(self):
        text = (
            "Date: 2024-01-01\n"
            "Title: T\n"
            "\n\n"
            "AB\n"
            "\n\n"
            "A1. x ~ AB\n"
        )
        f = run_rule("XD202", text)
        assert any("Title" in x.message for x in f)

    def test_xd203_leading_whitespace_grid(self):
        text = SIMPLE.replace("ABC\nD#E\nFGH", "  ABC\n  D#E\n  FGH")
        f = run_rule("XD203", text)
        assert len(f) == 3

    def test_xd204_tab_character(self):
        text = SIMPLE.replace("Title: T", "Title:\tT")
        f = run_rule("XD204", text)
        assert len(f) == 1

    def test_xd205_limited_charset(self):
        text = (
            "Title: T\nDate: 2024-01-01\n\n\n"
            "AAA\nA#A\nAAA\n\n\n"
            "A1. x ~ AAA\n"
            "A3. y ~ AAA\n"
            "D1. z ~ AAA\n"
            "D2. w ~ AAA\n"
        )
        f = run_rule("XD205", text)
        assert any("1 distinct" in x.message for x in f)

    def test_xd206_unrecognized_clue_meta_key(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC\n",
            "A1. First ~ ABC\nA1 ^Hnt: a hint\n",
        )
        f = run_rule("XD206", text)
        assert any("'hnt'" in x.message for x in f)

    def test_xd206_hint_easy_hard_recognized(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC\n",
            "A1. First ~ ABC\nA1 ^Hint: a hint\nA1 ^Easy: easier\nA1 ^Hard: harder\n",
        )
        assert run_rule("XD206", text) == []

    def test_xd207_unknown_section(self):
        text = (
            "## Metadata\nTitle: T\n"
            "## Mystery\ncontent\n"
            "## Grid\nAB\n"
            "## Clues\nA1. x ~ AB\n"
        )
        f = run_rule("XD207", text)
        assert any("Mystery" in x.message for x in f)

    def test_xd208_curly_quotes_flagged(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            "A1. “First” ~ ABC",
        )
        f = run_rule("XD208", text)
        assert len(f) == 2
        assert any("U+201C" in x.message for x in f)
        assert any("U+201D" in x.message for x in f)

    def test_xd208_ellipsis_and_nbsp_flagged(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            "A1. First… ~ ABC",
        ).replace("Title: T", "Title: T")
        f = run_rule("XD208", text)
        codes = [x.message for x in f]
        assert any("U+2026" in m for m in codes)
        assert any("U+00A0" in m for m in codes)

    def test_xd208_em_dash_not_flagged(self):
        # Em dash (U+2014) is corpus convention for FITB markers; intentional
        # exception per docs/character-encoding.md §9 step 7.
        text = SIMPLE.replace("A1. First ~ ABC", "A1. — marker ~ ABC")
        f = run_rule("XD208", text)
        assert f == []

    def test_xd208_clean_on_simple(self):
        f = run_rule("XD208", SIMPLE)
        assert f == []

    def test_xd209_double_space_in_clue_text_is_xd210s(self):
        text = SIMPLE.replace("A1. First ~ ABC", "A1. First  word ~ ABC")
        assert run_rule("XD209", text) == []
        f = run_rule("XD210", text)
        assert len(f) == 1
        assert "2 spaces" in f[0].message

    def test_xd209_clue_syntax_runs_flagged(self):
        for clue in ("A1.  First ~ ABC", "A1. First  ~ ABC", "A1. First ~  ABC", "A1.  ~ ABC"):
            text = SIMPLE.replace("A1. First ~ ABC", clue)
            assert len(run_rule("XD209", text)) == 1, clue
            assert run_rule("XD210", text) == [], clue

    def test_xd209_metadata_syntax_runs_flagged(self):
        text = SIMPLE.replace("A1. First ~ ABC\n", "A1. First ~ ABC\nA1 ^Hint:  a  b\n")
        f209 = run_rule("XD209", text)
        f210 = run_rule("XD210", text)
        assert len(f209) == 1 and len(f210) == 1
        assert f209[0].line == f210[0].line

    def test_xd210_header_value_run(self):
        text = SIMPLE.replace("Title: T", "Title: T  U")
        assert run_rule("XD209", text) == []
        assert len(run_rule("XD210", text)) == 1

    def test_xd210_clean_on_simple(self):
        assert run_rule("XD210", SIMPLE) == []

    def test_xd209_double_space_in_header_flagged(self):
        text = SIMPLE.replace("Title: T", "Title:  T")
        f = run_rule("XD209", text)
        assert len(f) == 1

    def test_xd209_grid_rows_skipped(self):
        # Internal whitespace in a grid row is XD002's domain (unrecognized
        # grid char), not XD209's. Use explicit-mode so the contrived row
        # doesn't break the implicit-mode section detector.
        text = (
            "## Metadata\nTitle: T\nDate: 2024-01-01\n"
            "## Grid\nA C\nD#E\nFGH\n"
            "## Clues\n"
            "A1. x ~ AC\n"
            "A3. y ~ FGH\n"
            "D1. z ~ ADF\n"
            "D2. w ~ CEH\n"
        )
        f = run_rule("XD209", text)
        assert f == []

    def test_xd209_trailing_run_not_flagged(self):
        # XD201 owns trailing whitespace; XD209 only catches interior runs.
        text = SIMPLE.replace("Title: T\n", "Title: T   \n")
        f = run_rule("XD209", text)
        assert f == []

    def test_xd209_clean_on_simple(self):
        f = run_rule("XD209", SIMPLE)
        assert f == []


class TestFeatureDetectionRules:
    """XD3xx rules: announce feature usage so the corpus can be searched.
    Each rule fires once per file when the feature is present, never on
    SIMPLE (which uses no special features)."""

    def test_simple_emits_no_feature_findings(self):
        for code in ("XD301", "XD302", "XD303", "XD304", "XD305",
                     "XD306", "XD307", "XD309"):
            assert run_rule(code, SIMPLE) == [], f"{code} fired on SIMPLE"

    def test_xd301_uses_rebus(self):
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=ONE\n\n\n"
            "1B\n\n\n"
            "A1. x ~ ONEB\n"
        )
        f = run_rule("XD301", text)
        assert len(f) == 1 and "Rebus" in f[0].message

    def test_xd302_uses_special(self):
        text = SIMPLE.replace("Author: A\n", "Author: A\nSpecial: shaded\n")
        f = run_rule("XD302", text)
        assert len(f) == 1 and "Special" in f[0].message

    def test_xd303_uses_clue_metadata(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC\n",
            "A1. First ~ ABC\nA1 ^Refs: A3\n",
        )
        f = run_rule("XD303", text)
        assert len(f) == 1 and "clue-metadata" in f[0].message

    def test_xd304_uses_clue_markup(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            "A1. {/italic/} clue ~ ABC",
        )
        f = run_rule("XD304", text)
        assert len(f) == 1 and "{/italic/}" in f[0].message

    @pytest.mark.parametrize("body,span", [
        ("{*bold*} clue", "{*bold*}"),
        ("H{~2~}O", "{~2~}"),
        ("E=mc{^2^}", "{^2^}"),
        ("{=Small caps=}", "{=Small caps=}"),
        ("See {@this | href: https://example.com@}", "{@this | href: https://example.com@}"),
        ("{!Whale | src: 'data:image/png;base64,AA=='!}", "{!Whale | src: 'data:image/png;base64,AA=='!}"),
        (r"What {\~\} means", r"{\~\}"),
        (r"One{\\}two", r"{\\}"),
        ("Captain in {/{*Moby-Dick*}/}", "{/{*Moby-Dick*}/}"),
    ])
    def test_xd304_v4_markup(self, body, span):
        text = SIMPLE.replace("A1. First ~ ABC", f"A1. {body} ~ ABC")
        f = run_rule("XD304", text)
        assert len(f) == 1 and repr(span) in f[0].message

    @pytest.mark.parametrize("body", ["Open {^ brace", "{/mismatched*}", "{ spaced }"])
    def test_xd304_not_markup(self, body):
        text = SIMPLE.replace("A1. First ~ ABC", f"A1. {body} ~ ABC")
        assert run_rule("XD304", text) == []

    def test_v4_markup_raises_no_warnings(self):
        """v4-draft clue markup is accepted: no rule warns on it."""
        bodies = [
            "H{~2~}O and E=mc{^2^}", "{=Small caps=}",
            "See {@the notes | href: https://example.com/a?b=1@}",
            "Pictured: {!A whale | src: 'data:image/png;base64,iVBORw0KGgo='; display: block!}",
            r"What {\~\} means in {\{}\}{\\}next line",
            "The {#red | x-color: #c00000#} planet", "Captain in {/{*Moby-Dick*}/}",
        ]
        for body in bodies:
            text = SIMPLE.replace("A1. First ~ ABC", f"A1. {body} ~ ABC")
            ctx = make_ctx(text, filename="src2024-01-01.xd")
            loud = [f for f in xdlint.run_checks(ctx, None)
                    if f.severity.rank >= xdlint.Severity.WARNING.rank]
            assert loud == [], (body, loud)

    def test_xd305_uses_cluegroup_via_header(self):
        text = SIMPLE.replace(
            "Author: A\n",
            "Author: A\nCluegroup: X=Theme\n",
        )
        f = run_rule("XD305", text)
        assert len(f) == 1 and "Cluegroup" in f[0].message

    def test_xd306_uses_quantum_rebus_directional(self):
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=IE/EI\n\n\n"
            "1B\n\n\n"
            "A1. x ~ IEB\n"
        )
        f = run_rule("XD306", text)
        assert len(f) == 1 and "directional" in f[0].message

    def test_xd306_uses_quantum_rebus_schrodinger(self):
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=A|B\n\n\n"
            "1XY\n\n\n"
            "A1. r1 ~ AXY\n"
        )
        f = run_rule("XD306", text)
        assert len(f) == 1 and "Schr" in f[0].message

    def test_xd307_uses_notes(self):
        text = (
            "## Metadata\nTitle: T\n## Grid\nAB\n## Clues\nA1. x ~ AB\n"
            "## Notes\nsome notes content\n"
        )
        f = run_rule("XD307", text)
        assert len(f) == 1

    # XD309: cryptic detection. Lattice grid: 3-row, 5-col with all middle
    # row blocked. 6 across singletons + 6 down singletons = 12 grid signal.
    _CRYPTIC_GRID = (
        "Title: T\nDate: 2024-01-01\n\n\n"
        "A#B#C\n#####\nD#E#F\n\n\n"
    )
    # Dense 5x5 grid with no singletons (5 across slots of length 5, same for
    # down). Used to isolate the clue-signal path.
    _DENSE_GRID = (
        "Title: T\nDate: 2024-01-01\n\n\n"
        "ABCDE\nFGHIJ\nKLMNO\nPQRST\nUVWXY\n\n\n"
    )

    def test_xd309_high_confidence_cryptic(self):
        """Both signals strong: lattice grid + cryptic length annotations."""
        text = self._CRYPTIC_GRID + (
            "A1. anagram (1) ~ A\n"
            "A2. clue body (3,4) ~ B\n"
            "A3. clue body (5) ~ C\n"
            "A4. clue body (2) ~ D\n"
            "A5. clue body (4) ~ E\n"
            "A6. clue body (6) ~ F\n"
        )
        f = run_rule("XD309", text)
        assert len(f) == 1
        assert "high" in f[0].message
        assert "grid_singletons=12" in f[0].message

    def test_xd309_grid_signal_only_review(self):
        """Lattice grid but no length-annotated clues -> review."""
        text = self._CRYPTIC_GRID + (
            "A1. plain clue ~ A\n"
            "A2. plain clue ~ B\n"
            "A3. plain clue ~ C\n"
            "A4. plain clue ~ D\n"
            "A5. plain clue ~ E\n"
            "A6. plain clue ~ F\n"
        )
        f = run_rule("XD309", text)
        assert len(f) == 1
        assert "review" in f[0].message

    def test_xd309_clue_signal_only_review(self):
        """Regular dense grid + cryptic-style length annotations -> review."""
        text = self._DENSE_GRID + (
            "A1. one (5) ~ ABCDE\n"
            "A6. two (5) ~ FGHIJ\n"
            "A7. three (5) ~ KLMNO\n"
            "A8. four (5) ~ PQRST\n"
            "A9. five (5) ~ UVWXY\n"
        )
        f = run_rule("XD309", text)
        assert len(f) == 1
        assert "review" in f[0].message

    def test_xd309_no_flag_when_signals_below_threshold(self):
        """A few singletons or hints below the threshold should not flag."""
        # 2x2 grid with just one singleton; one length-annotated clue.
        text = (
            "Title: T\nDate: 2024-01-01\n\n\n"
            "A#\n#B\n\n\n"
            "A1. plain (1) ~ A\n"
        )
        assert run_rule("XD309", text) == []

    def test_xd309_year_annotation_not_counted_as_length_hint(self):
        """Clues ending in '(YYYY)' (publication year etc.) must NOT count
        as cryptic length hints; the regex caps numbers at 2 digits."""
        text = self._DENSE_GRID + (
            "A1. memoir (2010) ~ ABCDE\n"
            "A6. memoir (1984) ~ FGHIJ\n"
            "A7. memoir (2018) ~ KLMNO\n"
            "A8. memoir (2003) ~ PQRST\n"
            "A9. memoir (1978) ~ UVWXY\n"
        )
        # Dense grid -> grid_signal = 0; year annotations -> clue_signal = 0.
        # No flag.
        assert run_rule("XD309", text) == []


class TestSeverityChanges:
    """Lock in the severity changes from this round so they can't drift."""

    def test_xd101_is_debug(self):
        sev = next(s for (c, s, _, _, _) in xdlint.RULES if c == "XD101")
        assert sev == xdlint.Severity.DEBUG

    def test_xd018_is_debug(self):
        sev = next(s for (c, s, _, _, _) in xdlint.RULES if c == "XD018")
        assert sev == xdlint.Severity.DEBUG

    def test_xd103_is_info(self):
        sev = next(s for (c, s, _, _, _) in xdlint.RULES if c == "XD103")
        assert sev == xdlint.Severity.INFO

    def test_xd111_is_info(self):
        sev = next(s for (c, s, _, _, _) in xdlint.RULES if c == "XD111")
        assert sev == xdlint.Severity.INFO

    def test_xd204_is_warning(self):
        sev = next(s for (c, s, _, _, _) in xdlint.RULES if c == "XD204")
        assert sev == xdlint.Severity.WARNING

    def test_xd205_is_warning(self):
        sev = next(s for (c, s, _, _, _) in xdlint.RULES if c == "XD205")
        assert sev == xdlint.Severity.WARNING

    def test_debug_rank_below_info(self):
        assert (xdlint.Severity.DEBUG.rank
                < xdlint.Severity.INFO.rank
                < xdlint.Severity.WARNING.rank
                < xdlint.Severity.ERROR.rank)


# ---------------------------------------------------------------------------
# Fixers
# ---------------------------------------------------------------------------

class TestFixers:
    def test_xd010_mojibake(self):
        # U+0091 (cp1252 left single quote U+2018) — the canonical mojibake.
        text = "Title: T\n"
        new, n = xdlint.FIXERS["XD010"][1](text)
        assert n == 1
        assert "‘" in new
        assert "" not in new

    def test_xd010_fix_macroman_e_acute(self):
        # U+008E is Mac Roman é, not cp1252 Ž. Override produces é.
        text = "Czanne\n"
        new, n = xdlint.FIXERS["XD010"][1](text)
        assert n == 1
        assert new == "Cézanne\n"

    def test_xd010_fix_utf8_trailer_smart_quote(self):
        # U+0080 followed by another C1 control = trailing bytes of
        # \xe2\x80\xXX. Reconstruct the original UTF-8 character.
        text = "say hi\n"
        new, n = xdlint.FIXERS["XD010"][1](text)
        assert n == 2
        assert new == "say “hi”\n"

    def test_xd010_fix_skips_ambiguous_single(self):
        # U+0080 alone: cp1252 says € but corpus shows °/$/÷ too.
        # Leave for manual fix; finding still surfaces.
        text = "90 on a compass\n"
        new, n = xdlint.FIXERS["XD010"][1](text)
        assert n == 0
        assert text == new

    def test_xd010_fix_orphan_smart_quote_trailer(self):
        # U+009C/U+009D after a straight " is a stray UTF-8 trailer
        # byte from a smart quote whose lead bytes were already turned
        # into the straight ". Strip the trailer.
        text = '"Beyond the Sea" singer\n'
        new, n = xdlint.FIXERS["XD010"][1](text)
        assert n == 1
        assert new == '"Beyond the Sea" singer\n'

    def test_xd010_fix_orphan_open_quote_trailer(self):
        # U+009C is the trailer for left curly quote; same pattern.
        text = '"hello"\n'
        new, n = xdlint.FIXERS["XD010"][1](text)
        assert n == 2
        assert new == '"hello"\n'

    def test_xd010_fix_does_not_strip_lone_u009d(self):
        # U+009D NOT preceded by a straight " is unusual; leave it alone
        # so the finding stays visible for manual review.
        text = 'foobar\n'
        new, n = xdlint.FIXERS["XD010"][1](text)
        assert n == 0
        assert new == text

    def test_xd009_fix_latin1_utf8_mojibake(self):
        # 'Ãª' = UTF-8 \xc3\xaa misread as latin-1 -> should
        # round-trip back to 'ê'.
        text = 'D18. "___ tÃªte" lyric\n'
        new, n = xdlint.FIXERS["XD009"][1](text)
        assert n == 1
        assert new == 'D18. "___ tête" lyric\n'

    def test_xd009_fix_multiple_mojibake_in_one_line(self):
        text = "MÃ¡laga and CafÃ©\n"
        new, n = xdlint.FIXERS["XD009"][1](text)
        assert n == 2
        assert new == "Málaga and Café\n"

    def test_xd009_fix_leaves_real_a_circumflex_alone(self):
        # 'Âge' with ASCII 'g' is not in U+0080-U+00BF so the
        # regex doesn\'t match. No false positives on real French.
        text = "Âge moyen\n"
        new, n = xdlint.FIXERS["XD009"][1](text)
        assert n == 0
        assert new == text

    def test_xd009_fix_a_grave_with_flattened_nbsp(self):
        # UTF-8 'à' read as latin-1 is 'Ã' + NBSP; with the NBSP already
        # flattened only 'Ã ' is left. gxd crossynergy/philadelphia clues.
        text = ("A45. Pied-Ã -terre in Bangkok? ~ THAIPAD\n"
                "D113. Show off Ã la Mr. Universe ~ FLEX\n"
                "A121. Not lÃ ~ ICI\n")
        new, n = xdlint.FIXERS["XD009"][1](text)
        assert n == 3
        assert new == ("A45. Pied-à-terre in Bangkok? ~ THAIPAD\n"
                       "D113. Show off à la Mr. Universe ~ FLEX\n"
                       "A121. Not là ~ ICI\n")

    def test_xd009_a_grave_flagged_but_not_after_a_capital(self):
        f = run_rule("XD009", "A1. Vis-Ã -vis ~ ASTO\n")
        assert len(f) == 1 and "'à'" in f[0].message
        # Real Portuguese: 'Ã ' ending an uppercase word.
        assert run_rule("XD009", "A1. IRMÃ DULCE ~ NUN\n") == []
        new, n = xdlint.FIXERS["XD009"][1]("A1. IRMÃ DULCE ~ NUN\n")
        assert n == 0

    def test_xd024_replacement_character(self):
        # gxd indie/agard/gfp-169.xd A34, newsday/2014/nw2014-03-02.xd A30
        f = run_rule("XD024", "A34. Not to be @#$� with ~ TAMPERRESISTANT\n"
                              "A30. Vicuï¿½as' habitat ~ ANDES\n")
        assert [x.line for x in f] == [1, 2]
        assert all(x.severity == xdlint.Severity.ERROR for x in f)
        assert run_rule("XD024", "A1. Café ~ BISTRO\n") == []

    def test_xd011_html_entity_unescape(self):
        text = "Title: A &amp; B\n"
        new, n = xdlint.FIXERS["XD011"][1](text)
        assert n == 1
        assert "&" in new and "&amp;" not in new

    def test_xd208_flatten_typography(self):
        text = "A1. “Hello” … ~ ABC\n"
        new, n = xdlint.FIXERS["XD208"][1](text)
        assert n == 3
        assert new == 'A1. "Hello" ... ~ ABC\n'

    def test_xd208_flatten_nbsp(self):
        text = "Title: A\xa0B\n"
        new, n = xdlint.FIXERS["XD208"][1](text)
        assert n == 1
        assert new == "Title: A B\n"
        assert "\xa0" not in new

    def test_xd208_idempotent(self):
        text = "A1. “x” ~ ABC\n"
        new1, _ = xdlint.FIXERS["XD208"][1](text)
        new2, n = xdlint.FIXERS["XD208"][1](new1)
        assert n == 0
        assert new1 == new2

    def test_xd209_collapse_syntax_run_only(self):
        text = SIMPLE.replace("A1. First ~ ABC", "A1.  R O C _   A _ D  ~ ABC")
        new, n = xdlint.FIXERS["XD209"][1](text)
        assert n == 2
        assert "A1. R O C _   A _ D ~ ABC" in new

    def test_xd210_is_unsafe_and_collapses_text_runs(self):
        unsafe, fn = xdlint.FIXERS["XD210"]
        assert unsafe
        text = SIMPLE.replace("A1. First ~ ABC", "A1.  R O C _   A _ D ~ ABC")
        new, n = fn(text)
        assert n == 1
        assert "A1.  R O C _ A _ D ~ ABC" in new
        assert fn(new)[1] == 0

    def test_xd209_preserves_grid(self):
        # Grid rows must not be collapsed even when they contain (malformed)
        # internal whitespace.
        text = (
            "## Metadata\nTitle: T\nDate: 2024-01-01\n"
            "## Grid\nA C\nD#E\nFGH\n"
            "## Clues\nA1. x ~ AC\nA3. y ~ FGH\n"
            "D1. z ~ ADF\nD2. w ~ CEH\n"
        )
        new, n = xdlint.FIXERS["XD209"][1](text)
        assert n == 0
        assert "A C" in new

    def test_xd209_preserves_trailing_whitespace(self):
        # Trailing runs are XD201's domain; XD209 must leave them alone.
        text = "Title: T   \n"
        new, n = xdlint.FIXERS["XD209"][1](text)
        assert n == 0
        assert new == text

    def test_xd209_idempotent(self):
        text = SIMPLE.replace("A1. First ~ ABC", "A1. First   word ~ ABC")
        new1, _ = xdlint.FIXERS["XD209"][1](text)
        new2, n = xdlint.FIXERS["XD209"][1](new1)
        assert n == 0
        assert new1 == new2

    def test_xd110_dedent_section_header(self):
        text = "  ## Metadata\nTitle: T\n"
        new, n = xdlint.FIXERS["XD110"][1](text)
        assert n == 1
        assert new.startswith("## Metadata")

    def test_xd203_dedent_grid_row(self):
        text = SIMPLE.replace("ABC\nD#E\nFGH", "  ABC\n  D#E\n  FGH")
        new, n = xdlint.FIXERS["XD203"][1](text)
        assert n == 3
        assert "  ABC" not in new

    def test_xd204_tabs_to_spaces(self):
        text = "Title:\tT\n"
        new, n = xdlint.FIXERS["XD204"][1](text)
        assert n == 1
        assert "\t" not in new

    def test_xd201_trim_trailing_whitespace(self):
        text = "Title: T   \n"
        new, n = xdlint.FIXERS["XD201"][1](text)
        assert n == 1
        assert new == "Title: T\n"

    def test_xd201_preserves_crlf(self):
        text = "Title: T   \r\n"
        new, _ = xdlint.FIXERS["XD201"][1](text)
        assert new == "Title: T\r\n"

    def test_xd107_drop_duplicate_keeps_first(self):
        text = "Title: First\nTitle: Second\n\n\nAB\n\n\nA1. x ~ AB\n"
        new, n = xdlint.FIXERS["XD107"][1](text)
        assert n == 1
        assert "First" in new and "Second" not in new

    def test_xd109_comma_to_space_basic(self):
        text = "Title: T\nRebus: 1=ONE,2=TWO,3=A/B\n\n\nABC\n\n\nA1. x ~ ABC\n"
        new, n = xdlint.FIXERS["XD109"][1](text)
        assert n == 1
        assert "Rebus: 1=ONE 2=TWO 3=A/B\n" in new

    def test_xd109_collapses_comma_with_padding(self):
        # Comma followed by a space already would naively double the space;
        # fixer collapses '\s*,\s*' to a single space.
        text = "Title: T\nRebus: 1=ONE, 2=TWO , 3=A/B\n\n\nABC\n\n\nA1. x ~ ABC\n"
        new, n = xdlint.FIXERS["XD109"][1](text)
        assert n == 1
        assert "Rebus: 1=ONE 2=TWO 3=A/B\n" in new

    def test_xd109_idempotent_on_canonical(self):
        text = "Title: T\nRebus: 1=ONE 2=TWO\n\n\nABC\n\n\nA1. x ~ ABC\n"
        new, n = xdlint.FIXERS["XD109"][1](text)
        assert n == 0
        assert new == text

    def test_xd703_fixer_expands_inline_embed_across(self):
        # 'SUPIE/EINEL' → 'SUPIENEL / SUPEINEL' (left=IE, right=EI).
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=IE/EI\n\n\n"
            "SUP1NEL\n\n\n"
            "A1. clue ~ SUPIE/EINEL\n"
        )
        new, n = xdlint.FIXERS["XD703"][1](text)
        assert n == 1
        assert "A1. clue ~ SUPIENEL / SUPEINEL\n" in new

    def test_xd703_fixer_expands_direction_agnostic(self):
        # Down slot through the same rebus produces the same expansion.
        # The expanded form lists both spellings; the human classifies
        # quantum vs Schrödinger downstream.
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=IE/EI\n\n\n"
            "S\nU\nP\n1\nN\nE\nL\n\n\n"
            "D1. clue ~ SUPIE/EINEL\n"
        )
        new, n = xdlint.FIXERS["XD703"][1](text)
        assert n == 1
        assert "D1. clue ~ SUPIENEL / SUPEINEL\n" in new

    def test_xd703_fixer_expands_two_inline_embeds_in_one_slot(self):
        # User's VIVIENLEIGH example: two rebus cells, paired left/right.
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=IE/EI 2=EI/IE\n\n\n"
            "VIV1NL2GH\n\n\n"
            "A1. actress ~ VIVIE/EINLEI/IEGH\n"
        )
        new, n = xdlint.FIXERS["XD703"][1](text)
        assert n == 1
        assert "A1. actress ~ VIVIENLEIGH / VIVEINLIEGH\n" in new

    def test_xd703_fixer_expands_short_inline_embed(self):
        # 'J/POKER' shape: rebus at slot start, short across alt.
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=J/P\n\n\n"
            "1OKER\n\n\n"
            "A1. clue ~ J/POKER\n"
        )
        new, n = xdlint.FIXERS["XD703"][1](text)
        assert n == 1
        assert "A1. clue ~ JOKER / POKER\n" in new

    def test_xd703_fixer_skips_multi_alt_schrodinger(self):
        # Multi-alt Schrödinger (1=A|B) never has the inline-embed form;
        # precondition fails and the fixer leaves it alone.
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=A|B\n\n\n"
            "1XY\n\n\n"
            "A1. one reading ~ AXY\n"
        )
        new, n = xdlint.FIXERS["XD703"][1](text)
        assert n == 0
        assert new == text

    def test_xd703_fixer_idempotent_on_already_expanded(self):
        # Already in spelled-out form — leave alone.
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=IE/EI\n\n\n"
            "SUP1NEL\n\n\n"
            "A1. clue ~ SUPIENEL / SUPEINEL\n"
        )
        new, n = xdlint.FIXERS["XD703"][1](text)
        assert n == 0
        assert new == text

    def test_xd703_fixer_idempotent_on_canonical_single(self):
        # Already in single canonical form — no inline-embed found, no rewrite.
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=IE/EI\n\n\n"
            "SUP1NEL\n\n\n"
            "A1. clue ~ SUPIENEL\n"
        )
        new, n = xdlint.FIXERS["XD703"][1](text)
        assert n == 0
        assert new == text

    def test_xd703_fixer_leaves_genuine_letter_mismatch_alone(self):
        # Answer doesn't match the grid for non-rebus reasons; walking
        # fails, fixer leaves the clue untouched.
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=IE/EI\n\n\n"
            "ABC1DEF\n\n\n"
            "A1. clue ~ AXCIEDEF\n"  # second char wrong: X instead of B
        )
        new, n = xdlint.FIXERS["XD703"][1](text)
        assert n == 0
        assert new == text

    def test_xd704_fixer_collapses_across_to_left_half(self):
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=J/P\n\n\n"
            "1OKER\n\n\n"
            "A1. card game ~ J/POKER\n"
        )
        new, n = xdlint.FIXERS["XD704"][1](text)
        assert n == 1
        assert "A1. card game ~ JOKER\n" in new

    def test_xd704_fixer_collapses_down_to_right_half(self):
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=J/P\n\n\n"
            "1\nO\nK\nE\nR\n\n\n"
            "D1. card game ~ J/POKER\n"
        )
        new, n = xdlint.FIXERS["XD704"][1](text)
        assert n == 1
        assert "D1. card game ~ POKER\n" in new

    def test_xd704_fixer_handles_multi_rebus_slot(self):
        # User's VIVIENLEIGH example, collapsed (across keeps left at every cell).
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=IE/EI 2=EI/IE\n\n\n"
            "VIV1NL2GH\n\n\n"
            "A1. actress ~ VIVIE/EINLEI/IEGH\n"
        )
        new, n = xdlint.FIXERS["XD704"][1](text)
        assert n == 1
        assert "A1. actress ~ VIVIENLEIGH\n" in new

    def test_xd704_fixer_skips_already_expanded(self):
        # Spelled-out form (XD703 already applied) is left alone — the
        # collapse fix is for the original inline-embed input only.
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=J/P\n\n\n"
            "1OKER\n\n\n"
            "A1. card game ~ JOKER / POKER\n"
        )
        new, n = xdlint.FIXERS["XD704"][1](text)
        assert n == 0
        assert new == text

    def test_xd703_then_xd704_default_fix_order_expands(self):
        # When both XD703 and XD704 are in the active set (default --fix
        # without --enable-only), XD703 runs first and expands. XD704
        # then sees ' / ' and is a no-op. Verifies the order safety net.
        text = (
            "Title: T\nDate: 2024-01-01\nRebus: 1=J/P\n\n\n"
            "1OKER\n\n\n"
            "A1. card game ~ J/POKER\n"
        )
        new, counts = xdlint.apply_fixes(text, codes=None, unsafe_ok=False)
        assert "A1. card game ~ JOKER / POKER\n" in new
        assert counts.get("XD703", 0) >= 1
        assert counts.get("XD704", 0) == 0  # XD704 saw ' / ' and skipped

    def test_xd102_collapse_blank_runs_in_clues(self):
        # Explicit mode so the parser preserves the run inside clues.
        text = (
            "## Metadata\nTitle: T\n"
            "## Grid\nABC\n"
            "## Clues\n"
            "A1. one ~ ABC\n"
            "\n\n\n"
            "A3. two ~ ABC\n"
        )
        new, n = xdlint.FIXERS["XD102"][1](text)
        assert n == 1
        assert "\n\n\n" not in new
        assert "A1. one ~ ABC\n\nA3. two" in new

    def test_xd013_synthesize_refs(self):
        text = SIMPLE.replace(
            "A1. First ~ ABC",
            "A1. See 3-Across ~ ABC",
        )
        new, n = xdlint.FIXERS["XD013"][1](text)
        assert n == 1
        assert "A1 ^Refs: A3" in new

    def test_xd202_reorder_headers(self):
        text = (
            "Date: 2024-01-01\n"
            "Title: T\n"
            "\n\nAB\n\n\nA1. x ~ AB\n"
        )
        new, _ = xdlint.FIXERS["XD202"][1](text)
        # Title should now come before Date.
        title_pos = new.index("Title:")
        date_pos = new.index("Date:")
        assert title_pos < date_pos


class TestXD103Fixer:
    """The XD103 fixer is the trickiest one: it splits 'Author: X / Ed. Y'
    and also has to delete sibling Author lines itself (the previously
    buggy XD107 interaction)."""

    def test_simple_split(self):
        text = SIMPLE.replace("Author: A", "Author: Smith / Ed. Jones")
        new, _ = xdlint.FIXERS["XD103"][1](text)
        assert "Author: Smith" in new
        assert "Editor: Jones" in new

    def test_dirty_author_first_with_plain_sibling(self):
        text = SIMPLE.replace(
            "Author: A",
            "Author: Smith / Ed. Jones\nAuthor: Plain Other",
        )
        new, _ = xdlint.FIXERS["XD103"][1](text)
        assert "Author: Smith" in new
        assert "Editor: Jones" in new
        # The plain sibling Author should be deleted by the fixer itself.
        assert "Author: Plain Other" not in new

    def test_dirty_author_not_first_keeps_cleaned_one(self):
        """The headline regression: if XD107 ran after XD103 and the dirty
        Author wasn't the first one, XD107 would keep the wrong line."""
        text = SIMPLE.replace(
            "Author: A",
            "Author: Plain First\nAuthor: Smith / Ed. Jones",
        )
        new, _ = xdlint.FIXERS["XD103"][1](text)
        assert "Author: Smith" in new
        assert "Editor: Jones" in new
        # The plain first Author must be removed; the cleaned one must
        # survive.
        assert "Author: Plain First" not in new

    def test_existing_editor_with_different_value_skipped(self):
        text = SIMPLE.replace(
            "Author: A",
            "Author: Smith / Ed. Jones\nEditor: Existing",
        )
        new, n = xdlint.FIXERS["XD103"][1](text)
        # Conservative: don't clobber a non-matching existing Editor.
        assert n == 0
        assert new == text

    def test_existing_editor_matching_value_still_runs(self):
        text = SIMPLE.replace(
            "Author: A",
            "Author: Smith / Ed. Jones\nEditor: Jones",
        )
        new, n = xdlint.FIXERS["XD103"][1](text)
        # Author gets cleaned; Editor stays.
        assert n >= 1
        assert "Author: Smith" in new
        assert "Editor: Jones" in new


class TestApplyFixesPipeline:
    def test_idempotent_on_clean_file(self):
        new, counts = xdlint.apply_fixes(SIMPLE, None, unsafe_ok=False)
        assert new == SIMPLE
        assert counts == {}

    def test_idempotence_after_fix(self):
        text = SIMPLE.replace("Title: T", "  ## Metadata\nTitle: T   ")
        # First pass should fix; second pass should be a no-op.
        once, _ = xdlint.apply_fixes(text, None, unsafe_ok=False)
        twice, counts = xdlint.apply_fixes(once, None, unsafe_ok=False)
        assert once == twice
        assert counts == {}

    def test_xd103_then_xd107_pipeline(self):
        """End-to-end: dirty Author not first, with both fixers running.
        After the pipeline we want one Author (the cleaned one), one Editor,
        no duplicates."""
        text = SIMPLE.replace(
            "Author: A",
            "Author: Plain First\nAuthor: Smith / Ed. Jones",
        )
        new, _ = xdlint.apply_fixes(text, None, unsafe_ok=False)
        # Exactly one Author: line; it should be the cleaned one.
        author_lines = [ln for ln in new.splitlines() if ln.startswith("Author:")]
        assert author_lines == ["Author: Smith"]
        assert any(ln.startswith("Editor: Jones") for ln in new.splitlines())

    def test_pipeline_respects_active_codes(self):
        text = "Title: T   \n\n\nAB\n\n\nA1. x ~ AB\n"
        # Restrict to XD201 only.
        new, counts = xdlint.apply_fixes(text, {"XD201"}, unsafe_ok=False)
        assert "XD201" in counts
        assert "Title: T\n" in new


# ---------------------------------------------------------------------------
# CLI / driver
# ---------------------------------------------------------------------------

def run_main(args):
    """Invoke xdlint.main() with custom argv. Returns (exit_code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    saved_argv = sys.argv
    sys.argv = ["xdlint"] + list(args)
    try:
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = xdlint.main()
            except SystemExit as e:
                code = e.code or 0
    finally:
        sys.argv = saved_argv
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def tmp_xd_file(tmp_path):
    """Write SIMPLE to a tmp .xd file and return its path."""
    p = tmp_path / "src2024-01-01.xd"
    p.write_text(SIMPLE, encoding="utf-8")
    return str(p)


class TestCLI:
    def test_clean_file_exits_zero(self, tmp_xd_file):
        code, _out, _err = run_main([tmp_xd_file])
        assert code == 0

    def test_error_in_file_exits_one(self, tmp_path):
        # Non-rectangular grid => XD001 (error) => exit 1 at default gate.
        bad = SIMPLE.replace("D#E", "D#")
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(bad, encoding="utf-8")
        code, out, _err = run_main([str(p)])
        assert code == 1
        assert "XD001" in out

    def test_max_severity_warning_gates_warnings(self, tmp_path):
        text = SIMPLE.replace("Date: 2024-01-01", "Date: 1/1/2024")
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(text, encoding="utf-8")
        # Default gate (warning): a warning trips it.
        code, _, _ = run_main([str(p)])
        assert code == 1
        # Loosened to error gate: warnings stop tripping it.
        code, _, _ = run_main([str(p), "--max-severity", "error"])
        assert code == 0

    def test_disable_preserves_parser_findings(self, tmp_path):
        """Regression: --disable used to silence parser-level findings
        because they aren't in RULES. The fix unions PARSER_LEVEL_FINDINGS
        codes back into the active set."""
        # Missing 2-blank separator triggers XD019 from the parser.
        text = (
            "Title: T\nDate: 2024-01-01\n"
            "ABC\nD#E\nFGH\n"
            "\n\n"
            "A1. x ~ ABC\nA3. y ~ FGH\n"
            "D1. z ~ ADF\nD2. w ~ CEH\n"
        )
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(text, encoding="utf-8")
        # Disable an unrelated rule; XD019 should still appear.
        code, out, _ = run_main([str(p), "--disable", "XD201"])
        assert "XD019" in out

    def test_no_experimental_preserves_parser_findings(self, tmp_path):
        """Regression: --no-experimental had the same silencing bug as
        --disable. Fixed in the same way."""
        text = (
            "Title: T\nDate: 2024-01-01\n"
            "ABC\nD#E\nFGH\n"
            "\n\n"
            "A1. x ~ ABC\nA3. y ~ FGH\n"
            "D1. z ~ ADF\nD2. w ~ CEH\n"
        )
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(text, encoding="utf-8")
        code, out, _ = run_main([str(p), "--no-experimental"])
        assert "XD019" in out

    def test_enable_only_restricts(self, tmp_path):
        text = SIMPLE.replace("Title: T\n", "Title: T   \n")
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(text, encoding="utf-8")
        # --enable-only XD201: only trailing whitespace should fire.
        # XD201 is INFO so we also need to lower the gate from the
        # default (warning) to surface it in output.
        # (Other rules might want to fire but should be filtered.)
        code, out, _ = run_main([str(p), "--enable-only", "XD201",
                                 "--max-severity", "info"])
        assert "XD201" in out
        # Pick a rule that *would* fire if active (XD202 would fire only
        # if headers were out of order; it shouldn't matter here either way).
        # Use XD110 as a sentinel: not present in this file, so absent
        # regardless. Better: verify only XD201 codes appear.
        emitted = set()
        for line in out.splitlines():
            for tok in line.split("\t"):
                if tok.startswith("XD"):
                    emitted.add(tok)
        assert emitted <= {"XD201"}

    def test_list_rules_mentions_parser_level(self, capsys):
        code, out, _ = run_main(["--list-rules"])
        assert code == 0
        assert "XD019" in out  # parser-level
        assert "XD001" in out  # rule-level

    def test_default_gate_suppresses_info_in_output(self, tmp_path):
        """With the default --max-severity=warning, INFO-level findings
        should be filtered from stdout (in addition to not tripping the
        exit gate)."""
        text = SIMPLE.replace("Author: A\n", "Author: A\nSpecial: shaded\n")
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(text, encoding="utf-8")
        code, out, _ = run_main([str(p)])
        # XD302 (uses-special) is INFO; should not print at default gate.
        assert "XD302" not in out
        # ...but should appear at info gate.
        code, out, _ = run_main([str(p), "--max-severity", "info"])
        assert "XD302" in out

    def test_fix_with_enable_only_no_fixer_errors(self, tmp_path):
        # XD014 (broken-ref) has no fixer; --fix becomes a no-op for the
        # whole run, so we error out.
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(SIMPLE, encoding="utf-8")
        code, _out, err = run_main(
            [str(p), "--fix", "--enable-only", "XD014"]
        )
        assert code != 0
        assert "no fixer" in err.lower() or "XD014" in err

    def test_fix_with_enable_only_some_have_fixer_warns(self, tmp_path):
        # Mixed selection: XD023 has a (safe-once-enabled) fixer, XD014
        # has none. With --unsafe-fixes provided, XD023 is runnable, so
        # the run proceeds with a warning naming XD014.
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(SIMPLE, encoding="utf-8")
        code, _out, err = run_main(
            [str(p), "--fix", "--enable-only", "XD023,XD014",
             "--unsafe-fixes"]
        )
        assert "XD014" in err
        assert "no fixer" in err.lower()

    def test_fix_with_enable_only_unsafe_fixer_without_flag_errors(self, tmp_path):
        # XD023 has an unsafe fixer; without --unsafe-fixes the run is a
        # silent no-op, so we error instead.
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(SIMPLE, encoding="utf-8")
        code, _out, err = run_main(
            [str(p), "--fix", "--enable-only", "XD023"]
        )
        assert code != 0
        assert "XD023" in err
        assert "unsafe" in err.lower()

    def test_fix_with_enable_only_unsafe_fixer_with_flag_runs(self, tmp_path):
        # Same selection plus --unsafe-fixes: validation should pass.
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(SIMPLE, encoding="utf-8")
        _code, _out, err = run_main(
            [str(p), "--fix", "--enable-only", "XD023", "--unsafe-fixes"]
        )
        assert "no fixer" not in err.lower()
        assert "skipping unsafe" not in err.lower()

    def test_quiet_suppresses_check_summary(self, tmp_path):
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(SIMPLE, encoding="utf-8")
        _code, _out, err = run_main([str(p), "--quiet"])
        assert "checked" not in err
        assert "finding(s)" not in err

    def test_quiet_suppresses_fix_summary(self, tmp_path):
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(SIMPLE, encoding="utf-8")
        _code, _out, err = run_main(
            [str(p), "--fix", "--quiet"]
        )
        assert "fixed" not in err
        assert "remaining finding(s)" not in err

    def test_default_emits_check_summary(self, tmp_path):
        # Negative case for --quiet: default mode prints the summary.
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(SIMPLE, encoding="utf-8")
        _code, _out, err = run_main([str(p)])
        assert "checked" in err

    def test_debug_gate_surfaces_debug_findings(self, tmp_path):
        text = SIMPLE.replace("A1. First ~ ABC", "A1. body ~ extra ~ ABC")
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(text, encoding="utf-8")
        # XD018 is DEBUG; not visible at default warning gate.
        code, out, _ = run_main([str(p)])
        assert "XD018" not in out
        # Surfaces at debug gate.
        code, out, _ = run_main([str(p), "--max-severity", "debug"])
        assert "XD018" in out

    def test_decode_findings_for_non_utf8(self, tmp_path):
        p = tmp_path / "src2024-01-01.xd"
        # Write raw bytes that include an invalid UTF-8 byte.
        p.write_bytes(b"Title: T\xff\n\n\nAB\n\n\nA1. x ~ AB\n")
        code, out, _ = run_main([str(p)])
        assert "XD022" in out

    def test_progress_auto_silent_on_non_tty(self, tmp_xd_file):
        # run_main redirects stderr to StringIO (no isatty); auto should
        # produce no progress lines, only the closing summary.
        _, _, err = run_main([tmp_xd_file, "--progress", "auto"])
        assert "elapsed" not in err
        assert "checked 1 file" in err

    def test_progress_always_renders(self, tmp_xd_file):
        _, _, err = run_main([tmp_xd_file, "--progress", "always"])
        assert "[1/1]" in err
        assert "elapsed" in err

    def test_progress_never_silent(self, tmp_xd_file):
        _, _, err = run_main([tmp_xd_file, "--progress", "never"])
        assert "elapsed" not in err


class TestFixCLI:
    """End-to-end coverage for the --fix runner: writes to disk, --diff,
    --show-fixes, and the XD022-decode-skip safety check."""

    def test_fix_writes_to_disk(self, tmp_path):
        text = SIMPLE.replace("Title: T\n", "Title: T   \n")
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(text, encoding="utf-8")
        code, _, err = run_main([str(p), "--fix"])
        assert "Title: T   " not in p.read_text(encoding="utf-8")
        assert "Title: T" in p.read_text(encoding="utf-8")
        assert "fixed" in err

    def test_fix_diff_mode_does_not_write(self, tmp_path):
        text = SIMPLE.replace("Title: T\n", "Title: T   \n")
        p = tmp_path / "src2024-01-01.xd"
        original_bytes = text.encode("utf-8")
        p.write_bytes(original_bytes)
        code, out, _err = run_main([str(p), "--diff"])
        # File on disk unchanged.
        assert p.read_bytes() == original_bytes
        # Diff printed to stdout.
        assert "---" in out and "+++" in out
        # Diff mode exits 1 when there are changes.
        assert code == 1

    def test_fix_diff_clean_file_exits_zero(self, tmp_xd_file):
        code, out, _ = run_main([tmp_xd_file, "--diff"])
        assert code == 0
        assert out == ""

    def test_fix_show_fixes_lists_codes(self, tmp_path):
        text = SIMPLE.replace("Title: T\n", "Title: T   \n")
        p = tmp_path / "src2024-01-01.xd"
        p.write_text(text, encoding="utf-8")
        code, _out, err = run_main([str(p), "--fix", "--show-fixes"])
        assert "XD201" in err

    def test_fix_skips_files_with_xd022(self, tmp_path):
        p = tmp_path / "src2024-01-01.xd"
        p.write_bytes(b"Title: T\xff\n\n\nAB\n\n\nA1. x ~ AB\n")
        code, _out, err = run_main([str(p), "--fix"])
        # File on disk should still contain the bad byte.
        assert b"\xff" in p.read_bytes()
        assert "skip" in err

    def test_fix_incompatible_with_base(self, tmp_xd_file):
        code, _out, err = run_main([tmp_xd_file, "--fix", "--base", "HEAD"])
        # argparse.error exits with status 2 and prints to stderr.
        assert code != 0
        assert "incompatible" in err


class TestNonUtf8Decode:
    """The _decode_with_findings helper round-trips into ParsedXd's
    parse_errors so the rest of the linter can keep running."""

    def test_pure_utf8_no_findings(self):
        text, findings = xdlint._decode_with_findings(b"Title: T\n")
        assert findings == []
        assert text == "Title: T\n"

    def test_invalid_byte_emits_xd022(self):
        text, findings = xdlint._decode_with_findings(b"Title: T\xff\n")
        assert len(findings) == 1
        assert findings[0].code == "XD022"
        assert "�" in text  # replacement char


# ---------------------------------------------------------------------------
# --profile gxd
# ---------------------------------------------------------------------------

GXD_CODES = {"XD801", "XD802", "XD803", "XD804", "XD805", "XD806", "XD807",
             "XD808", "XD809", "XD810", "XD812"}


def gxd_findings(text, filename="t.xd", is_new=False, code=None):
    ctx = make_ctx(text, filename)
    ctx.profile = "gxd"
    ctx.is_new = is_new
    found = list(xdlint.run_checks(ctx, None))
    return [f for f in found if code is None or f.code == code]


def plain_findings(text, filename="t.xd"):
    return list(xdlint.run_checks(make_ctx(text, filename), None))


# Headers like a nightly import's, plus the problems the gxd rules look for.
GXD_DIRTY = textwrap.dedent("""\
    Title: October 06, 2026
    Author: by Byron Walden & Ben Tausig
    Copyright: (c) AV Club; Edited by Ben Tausig
    Date: 2026-10-06
    Meta: Name a rapper ~ DRAKE


    ABC
    D#E
    FGH


    A1. First [sic] ~ ABC
    A3. [XXX] ~ FGH

    D1. Down {/one/} ~ ADF
    D2. Down two ~ CEH
""")


class TestGxdRules:
    def test_rules_are_registered_under_the_profile(self):
        assert {c for c, p in xdlint.RULE_PROFILE.items() if p == "gxd"} == GXD_CODES
        for code in GXD_CODES:
            assert code in xdlint.RULE_DOC
            sev = next(s for (c, s, _, _, _) in xdlint.RULES if c == code)
            assert sev != xdlint.Severity.ERROR

    def test_xd801_by_prefix(self):
        text = SIMPLE.replace("Author: A", "Author: By Mike Shenk")
        assert [f.severity for f in gxd_findings(text, code="XD801")] == [
            xdlint.Severity.WARNING]
        assert gxd_findings(SIMPLE.replace("Author: A", "Author: Byron Walden"),
                            code="XD801") == []

    def test_xd801_fixer(self):
        text = SIMPLE.replace("Author: A", "Author: by Matt Gaffney")
        new, n = xdlint.FIXERS["XD801"][1](text)
        assert n == 1 and "Author: Matt Gaffney\n" in new
        assert xdlint.FIXERS["XD801"][1](new) == (new, 0)

    def test_xd103_is_warning_under_profile(self):
        text = SIMPLE.replace("Author: A", "Author: Amanda Rafkin; edited by Kelsey Dixon")
        assert [f.severity for f in gxd_findings(text, code="XD103")] == [
            xdlint.Severity.WARNING]
        assert [f.severity for f in plain_findings(text) if f.code == "XD103"] == [
            xdlint.Severity.INFO]

    def test_xd103_profile_also_matches_semicolon_ed(self):
        text = SIMPLE.replace("Author: A", "Author: By Alfio Micci; Ed. By Charles Preston")
        assert len(gxd_findings(text, code="XD103")) == 1
        assert [f for f in plain_findings(text) if f.code == "XD103"] == []
        new, _ = xdlint.apply_fixes(text, {"XD103"}, False, profile="gxd")
        assert "Author: Alfio Micci\nEditor: Charles Preston\n" in new
        assert xdlint.apply_fixes(text, {"XD103"}, False) == (text, {})

    def test_xd103_fixer_on_nightly_bylines(self):
        for byline, author, editor in [
            ("by Byron Walden, edited by Ben Tausig", "Byron Walden", "Ben Tausig"),
            ("Amanda Rafkin; edited by Kelsey Dixon", "Amanda Rafkin", "Kelsey Dixon"),
            ("S.N., edited by Stanley Newman", "S.N.", "Stanley Newman"),
        ]:
            text = SIMPLE.replace("Author: A", f"Author: {byline}")
            new, _ = xdlint.apply_fixes(text, {"XD103", "XD801"}, False, profile="gxd")
            assert f"Author: {author}\nEditor: {editor}\n" in new, byline

    def test_xd802_editor_in_copyright(self):
        text = SIMPLE.replace("Author: A", "Author: A\nCopyright: (c) AV Club; Edited by Ben Tausig")
        assert len(gxd_findings(text, code="XD802")) == 1
        new, n = xdlint.FIXERS["XD802"][1](text)
        assert n == 1
        assert "Author: A\nEditor: Ben Tausig\nCopyright: (c) AV Club\n" in new
        assert xdlint.FIXERS["XD802"][1](new) == (new, 0)

    def test_xd802_no_false_positive_on_reserved(self):
        text = SIMPLE.replace("Author: A", "Author: A\nCopyright: (c) 2024 X. All rights reserved.")
        assert gxd_findings(text, code="XD802") == []

    def test_xd802_fixer_keeps_conflicting_editor(self):
        text = SIMPLE.replace(
            "Author: A", "Author: A\nEditor: Someone Else\nCopyright: Edited by Ben Tausig")
        assert xdlint.FIXERS["XD802"][1](text) == (text, 0)

    def test_xd802_fixer_skips_unclear_name(self):
        text = SIMPLE.replace(
            "Author: A", "Author: A\nCopyright: Edited by the staff of the magazine")
        assert len(gxd_findings(text, code="XD802")) == 1
        assert xdlint.FIXERS["XD802"][1](text) == (text, 0)

    @pytest.mark.parametrize("fn,number,hits", [
        ("cc-0948.xd", None, 1),
        ("cc-0948.xd", "948", 0),
        ("cc-0948.xd", "No. 948", 0),
        ("cc-0948.xd", "#0948", 0),
        ("cc-0948.xd", "949", 1),
        ("nediger-219_5.xd", "219.5", 0),
        ("dab-279a.xd", "279", 0),
        ("dab-279a.xd", None, 1),
        ("nytpack-16023.xd", None, 0),       # an NYT id, not a series number
        ("cc-unshelved-ab12-x.xd", None, 0),  # provisional name
        ("nyt2024-01-01.xd", None, 0),       # dated, not numbered
    ])
    def test_xd803_numbered_xdid(self, fn, number, hits):
        text = SIMPLE if number is None else SIMPLE.replace(
            "Author: A", f"Author: A\nNumber: {number}")
        assert len(gxd_findings(text, filename=f"gxd/x/{fn}", code="XD803")) == hits

    def test_xd804_meta_answer_in_notes(self):
        meta = SIMPLE.replace("Author: A", "Author: A\nMeta: Name a rapper ~ DRAKE")
        assert gxd_findings(meta + "\n\nThe answer is Drake.\n", code="XD804")
        assert gxd_findings(meta + "\n\nName a rapper.\n", code="XD804") == []
        # A Notes: header counts as notes too.
        assert gxd_findings(meta.replace("Meta:", "Notes: drake!\nMeta:"), code="XD804")
        # Whole words only; short answers and answers in the prompt skipped.
        assert gxd_findings(meta + "\n\nDrakes are ducks.\n", code="XD804") == []
        short = SIMPLE.replace("Author: A", "Author: A\nMeta: Pick one ~ ONE")
        assert gxd_findings(short + "\n\nOne of these.\n", code="XD804") == []
        joke = SIMPLE.replace(
            "Author: A",
            "Author: A\nMeta: The meta answer is a three-word phrase. ~ THE META ANSWER")
        assert gxd_findings(joke + "\n\nThe meta answer is a three-word phrase.\n",
                            code="XD804") == []

    def test_xd805_markup_outside_clues(self):
        text = SIMPLE.replace("Title: T", "Title: {/T/}") + "\n\n{*Notepad:*} hi\n"
        f = gxd_findings(text, code="XD805")
        assert [x.line for x in f] == [1, len(text.splitlines())]
        # Markup in clues is fine.
        clue = SIMPLE.replace("A1. First", "A1. {/First/}")
        assert gxd_findings(clue, code="XD805") == []

    def test_xd806_sic_is_info(self):
        text = SIMPLE.replace("A1. First", "A1. First [SIC]")
        assert [f.severity for f in gxd_findings(text, code="XD806")] == [
            xdlint.Severity.INFO]

    def test_xd807_placeholder_without_notes(self):
        text = SIMPLE.replace("A1. First", "A1. [XXX]").replace("A3. Second", "A3. [XXX]")
        f = gxd_findings(text, code="XD807")
        assert len(f) == 1 and "1 more" in f[0].message
        assert gxd_findings(text + "\n\nTwo clues were illegible.\n", code="XD807") == []

    def test_xd808_provenance(self):
        for note in ["Litzed by Jim", "OCR errors possible", "Downloaded from x.com",
                     "converted by puz2xd", "Scanned by me"]:
            f = gxd_findings(SIMPLE + "\n\n" + note + "\n", code="XD808")
            assert [x.severity for x in f] == [xdlint.Severity.INFO], note
        assert gxd_findings(SIMPLE + "\n\nA theme about color.\n", code="XD808") == []

    def test_xd809_ampersand_new_only(self):
        text = SIMPLE.replace("Author: A", "Author: A & B")
        assert gxd_findings(text, code="XD809") == []
        assert len(gxd_findings(text, is_new=True, code="XD809")) == 1

    @pytest.mark.parametrize("title,hits", [
        ("Tuesday, October 6, 2026", 0),
        ("October 06, 2026", 1),
        ("October 6, 2026", 1),
        ("Tue, Oct 6, 2026", 1),
        ("Tuesday, October  6, 2026", 1),
        ("10/6/2026", 1),
        # Outlet label + date: an open question in EDITORIAL.md, and a
        # label can't be told from a puzzle name, so not flagged.
        ("The Crossword: Tuesday, October 6, 2026", 0),
        ("LA Times, Tue, Oct 6, 2026", 0),
        ("Palme d'Or, Tue. Oct. 6, 2026", 0),
        ("The Crossword: Tuesday, October 13, 2026 - Everybody's invited", 0),
        ("Flights of Fancy", 0),
        ("Judge's Crossword Puzzle No. 67", 0),
    ])
    def test_xd810_date_title(self, title, hits):
        text = SIMPLE.replace("Title: T", f"Title: {title}").replace(
            "Date: 2024-01-01", "Date: 2026-10-06")
        assert len(gxd_findings(text, is_new=True, code="XD810")) == hits
        assert gxd_findings(text, is_new=False, code="XD810") == []

    def test_xd810_suggests_title_from_date(self):
        text = SIMPLE.replace("Title: T", "Title: October 06, 2026").replace(
            "Date: 2024-01-01", "Date: 2026-10-06")
        (f,) = gxd_findings(text, is_new=True, code="XD810")
        assert "'Tuesday, October 6, 2026'" in f.message

    def test_xd016_is_info_under_profile(self):
        blank = SIMPLE.replace("ABC\nD#E\nFGH", "...\n.#.\n...")
        assert [f.severity for f in gxd_findings(blank, code="XD016")] == [
            xdlint.Severity.INFO]
        assert [f.severity for f in plain_findings(blank) if f.code == "XD016"] == [
            xdlint.Severity.ERROR]

    def test_no_profile_runs_no_gxd_rules(self):
        assert not {f.code for f in plain_findings(GXD_DIRTY, "gxd/x/cc-0948.xd")} & GXD_CODES
        ctx = make_ctx(GXD_DIRTY, "gxd/x/cc-0948.xd")
        ctx.is_new = True
        assert not {f.code for f in xdlint.run_checks(ctx, None)} & GXD_CODES

    def test_profile_finds_everything_in_dirty_sample(self):
        codes = {f.code for f in gxd_findings(GXD_DIRTY, "gxd/x/cc-0948.xd", is_new=True)}
        assert {"XD801", "XD802", "XD803", "XD806", "XD807",
                "XD809", "XD810"} <= codes
        # Its markup is in a clue, which is allowed.
        assert "XD805" not in codes

    def test_no_profile_fix_does_not_run_gxd_fixers(self):
        text = SIMPLE.replace("Author: A", "Author: By Mike Shenk\nCopyright: Edited by Ben Tausig")
        new, counts = xdlint.apply_fixes(text, None, False)
        assert "Author: By Mike Shenk" in new and "Edited by" in new
        assert not set(counts) & GXD_CODES
        new, counts = xdlint.apply_fixes(text, None, False, profile="gxd")
        assert "Author: Mike Shenk" in new and "Editor: Ben Tausig" in new


class TestAuthorHelperParity:
    """xdlint.py keeps its own copy of the byline cleanup (it must stay
    standalone); the converters use xdfile.utils. They must agree."""

    def test_same_answers(self):
        utils = pytest.importorskip("xdfile.utils")
        cases = [
            "by Byron Walden, edited by Ben Tausig",
            "Amanda Rafkin; edited by Kelsey Dixon",
            "By Mike Shenk/Edited by Mike Shenk",
            "Kyle Dolan / Ed. Patti Varol",
            "Jeff Stillman / Ed Rich Norris",
            "S.N., edited by Stanley Newman",
            "John Smith Jr., edited by X",
            "By Alfio Micci; Ed. By Charles Preston",
            "Edited by Will Shortz",
            "By CJ Tan", "by by Matt Gaffney", "Ed Sessa", "Byron Walden", "By", "",
        ]
        for s in cases:
            assert xdlint._clean_author(s, "") == utils.split_author_editor(s, ""), s
            assert xdlint._strip_by_prefix(s) == utils.strip_by_prefix(s), s
            assert (bool(xdlint._AUTHOR_EDITOR_RE_GXD.search(s))
                    == utils.has_editor_credit(s)), s
        assert xdlint._AUTHOR_EDITOR_RE_GXD.pattern == utils._AUTHOR_EDITOR_RE.pattern
        assert xdlint._CLEAN_AUTHOR_RE.pattern == utils._CLEAN_AUTHOR_RE.pattern
        assert xdlint._BY_PREFIX_RE.pattern == utils._BY_PREFIX_RE.pattern


class TestGxdProfileCLI:
    def _write(self, tmp_path, name, text):
        p = tmp_path / name
        p.write_text(text, encoding="utf-8")
        return str(p)

    def test_output_without_profile_unchanged(self, tmp_path):
        """Without --profile, the output is exactly the plain catalog's
        findings at their own severities: no gxd rule, no override."""
        p = self._write(tmp_path, "cc-0948.xd", GXD_DIRTY)
        _, out, _ = run_main([p, "--max-severity", "debug", "-q"])
        assert not any(f"\t{c}\t" in out for c in GXD_CODES)
        path = p.replace("\\", "/")
        ctx = make_ctx(GXD_DIRTY, path)
        want = "".join(xdlint.format_finding(path, f) + "\n"
                       for f in xdlint._run_checks_raw(ctx, None)
                       if f.code not in GXD_CODES)
        assert out == want

    def test_profile_path_mode_skips_new_only_rules(self, tmp_path):
        p = self._write(tmp_path, "cc-0948.xd", GXD_DIRTY)
        _, out, _ = run_main([p, "--profile", "gxd", "--max-severity", "info", "-q"])
        assert "\tXD801\t" in out and "\tXD803\t" in out
        assert "\tXD809\t" not in out and "\tXD810\t" not in out
        _, out, _ = run_main([p, "--profile", "gxd", "--new-imports",
                              "--max-severity", "info", "-q"])
        assert "\tXD809\t" in out and "\tXD810\t" in out

    def test_profile_gate_on_errors_only(self, tmp_path):
        """gxd CI gates on errors: no gxd rule may fail it."""
        p = self._write(tmp_path, "cc-0948.xd", GXD_DIRTY)
        code, out, _ = run_main([p, "--profile", "gxd", "--new-imports",
                                 "--max-severity", "error", "-q"])
        assert code == 0 and out == ""

    def test_xd016_does_not_fail_ci_under_profile(self, tmp_path):
        blank = SIMPLE.replace("ABC\nD#E\nFGH", "...\n.#.\n...")
        p = self._write(tmp_path, "src2024-01-01.xd", blank)
        assert run_main([p, "--max-severity", "error", "-q"])[0] == 1
        assert run_main([p, "--profile", "gxd", "--max-severity", "error", "-q"])[0] == 0

    def test_enable_only_gxd_rule_needs_profile(self, tmp_path):
        p = self._write(tmp_path, "cc-0948.xd", GXD_DIRTY)
        code, _, err = run_main([p, "--enable-only", "XD801"])
        assert code == 2 and "--profile gxd" in err
        code, out, _ = run_main([p, "--profile", "gxd", "--enable-only", "XD801", "-q"])
        assert code == 1 and "\tXD801\t" in out

    def test_new_imports_rejected_in_diff_mode(self):
        code, _, _ = run_main(["--base", "HEAD", "--new-imports"])
        assert code == 2

    def test_list_rules(self):
        _, plain, _ = run_main(["--list-rules"])
        assert not any(c in plain for c in GXD_CODES)
        assert "XD016    error" in plain
        _, prof, _ = run_main(["--list-rules", "--profile", "gxd"])
        assert all(c in prof for c in GXD_CODES)
        assert "XD016    info" in prof and "XD103    warning" in prof
        assert "EDITORIAL.md" in prof

    def test_fix_with_profile(self, tmp_path):
        text = SIMPLE.replace("Author: A", "Author: by Byron Walden, edited by Ben Tausig")
        p = self._write(tmp_path, "src2024-01-01.xd", text)
        run_main([p, "--fix", "-q"])
        # Plain --fix: XD103 splits the Author, as before.
        assert "Author: Byron Walden\nEditor: Ben Tausig\n" in open(p, encoding="utf-8").read()
        p2 = self._write(tmp_path, "src2024-01-02.xd",
                         SIMPLE.replace("Author: A", "Author: By CJ Tan"))
        run_main([p2, "--fix", "-q"])
        assert "Author: By CJ Tan" in open(p2, encoding="utf-8").read()
        run_main([p2, "--fix", "--profile", "gxd", "-q"])
        assert "Author: CJ Tan\n" in open(p2, encoding="utf-8").read()

    def test_diff_mode_new_only_applies_to_added_files(self, tmp_path, monkeypatch):
        import shutil
        import subprocess
        if shutil.which("git") is None:
            pytest.skip("git not available")
        monkeypatch.chdir(tmp_path)

        def git(*a):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t",
                            "-c", "commit.gpgsign=false", *a],
                           check=True, capture_output=True)

        amp = SIMPLE.replace("Author: A", "Author: A & B")
        git("init", "-q")
        (tmp_path / "old2024-01-01.xd").write_text(SIMPLE, encoding="utf-8")
        git("add", ".")
        git("commit", "-q", "-m", "base")
        (tmp_path / "old2024-01-01.xd").write_text(amp, encoding="utf-8")
        (tmp_path / "new2024-01-01.xd").write_text(amp, encoding="utf-8")
        git("add", ".")
        git("commit", "-q", "-m", "head")
        _, out, _ = run_main(["--base", "HEAD~1", "--profile", "gxd",
                              "--max-severity", "info", "-q"])
        hits = [line.split("\t")[0] for line in out.splitlines() if "\tXD809\t" in line]
        assert hits == ["new2024-01-01.xd:2"]


# ---------------------------------------------------------------------------
# XD812 name-not-canonical (gxd): names tables, Byline as printed
# ---------------------------------------------------------------------------

_NAMES_HEAD = ("byline\tperson\tkind\tstatus\tpub\trole\tstart\tend\tqid\t"
               "source\tnote\n")


def _names_row(byline, person, kind="variant", status="confirmed", pub="",
               role="", start="", end=""):
    return "\t".join([byline, person, kind, status, pub, role, start, end,
                      "", "", ""]) + "\n"


PUZZMO_ROWS = [
    _names_row("brooke", "Brooke Husic"),
    _names_row("./orta", "Orta Therox"),
    _names_row("Ann", "Ann Hagerty", role="editor"),
    _names_row("alex", "Alex Briñas", pub="pzmo", start="2025-06-06",
               end="2025-06-06"),
    _names_row("dylan", "Dylan Somebody", status="likely"),
]


@pytest.fixture
def names_shelf(tmp_path):
    """A gxd-like checkout (.git marks the root) with puzzmo/names.tsv."""
    xdlint._NAMES_TABLES.clear()
    (tmp_path / ".git").mkdir()
    shelf = tmp_path / "puzzmo" / "2025"
    shelf.mkdir(parents=True)
    (tmp_path / "puzzmo" / "names.tsv").write_text(
        _NAMES_HEAD + "".join(PUZZMO_ROWS), encoding="utf-8")
    yield shelf
    xdlint._NAMES_TABLES.clear()


def _puzzmo(author, editor="Chris Piuma", extra="", date="2025-06-06"):
    return SIMPLE.replace(
        "Author: A\nDate: 2024-01-01\n",
        f"Author: {author}\nEditor: {editor}\nCopyright: © 2025 x\n"
        f"Date: {date}\n{extra}")


class TestXD812Names:
    def _fix(self, text, path):
        return xdlint.apply_fixes(text, {"XD812"}, False, profile="gxd",
                                  path=str(path))

    def test_flags_names_a_table_resolves(self, names_shelf):
        text = _puzzmo("brooke and ./orta", editor="Ann")
        f = run_rule("XD812", text, str(names_shelf / "pzmo2025-06-06.xd"))
        assert [x.line for x in f] == [2, 3]
        assert "Brooke Husic and Orta Therox" in f[0].message

    def test_fix_rewrites_and_adds_byline_last(self, names_shelf):
        text = _puzzmo("brooke and ./orta", extra="Special: circle\n")
        new, counts = self._fix(text, names_shelf / "pzmo2025-06-06.xd")
        assert counts == {"XD812": 1}
        head = new.split("\n\n\n")[0].splitlines()
        assert head[1] == "Author: Brooke Husic and Orta Therox"
        assert head[-1] == "Byline: brooke and ./orta"
        assert head[-2] == "Special: circle"
        assert self._fix(new, names_shelf / "pzmo2025-06-06.xd") == (new, {})

    def test_editor_change_adds_no_byline(self, names_shelf):
        text = _puzzmo("Rob Dubbin", editor="Ann")
        new, _ = self._fix(text, names_shelf / "pzmo2025-06-06.xd")
        assert "Editor: Ann Hagerty" in new and "Byline:" not in new

    def test_byline_never_holds_editor_text(self, names_shelf):
        text = _puzzmo("brooke", editor="Ann")
        new, counts = self._fix(text, names_shelf / "pzmo2025-06-06.xd")
        assert counts == {"XD812": 2}
        assert "Byline: brooke\n" in new and "Ann\n" not in new

    def test_existing_byline_is_kept(self, names_shelf):
        text = _puzzmo("brooke", extra="Byline: By brooke\n")
        new, _ = self._fix(text, names_shelf / "pzmo2025-06-06.xd")
        assert "Author: Brooke Husic" in new
        assert new.count("Byline:") == 1 and "Byline: By brooke" in new

    def test_role_scope(self, names_shelf):
        text = _puzzmo("Ann", editor="Ann")
        new, _ = self._fix(text, names_shelf / "pzmo2025-06-06.xd")
        assert "Author: Ann\n" in new and "Editor: Ann Hagerty" in new

    def test_pub_and_date_scope(self, names_shelf):
        ok = self._fix(_puzzmo("alex and brooke"),
                       names_shelf / "pzmo2025-06-06.xd")[0]
        assert "Author: Alex Briñas and Brooke Husic" in ok
        other_day = _puzzmo("alex and brooke", date="2025-06-07")
        new = self._fix(other_day, names_shelf / "pzmo2025-06-07.xd")[0]
        assert "Author: alex and Brooke Husic" in new
        other_pub = self._fix(_puzzmo("alex"),
                              names_shelf / "pzmomini2025-06-06.xd")
        assert other_pub[1] == {}

    def test_likely_and_unknown_names_kept(self, names_shelf):
        text = _puzzmo("dylan and Rob Dubbin")
        assert self._fix(text, names_shelf / "pzmo2025-06-06.xd") == (text, {})

    def test_crlf(self, names_shelf):
        text = _puzzmo("brooke").replace("\n", "\r\n")
        new, _ = self._fix(text, names_shelf / "pzmo2025-06-06.xd")
        assert "Byline: brooke\r\n" in new and "\n" not in new.replace("\r\n", "")

    def test_no_path_or_profile_no_change(self, names_shelf):
        text = _puzzmo("brooke")
        assert xdlint.apply_fixes(text, {"XD812"}, False, profile="gxd") == (text, {})
        assert xdlint.apply_fixes(text, {"XD812"}, False,
                                  path=str(names_shelf / "pzmo2025-06-06.xd")) == (text, {})

    def test_cli_fix(self, names_shelf):
        p = names_shelf / "pzmo2025-06-06.xd"
        p.write_text(_puzzmo("brooke"), encoding="utf-8")
        code, _out, _err = run_main(["--profile", "gxd", "--enable-only", "XD812",
                                     "--fix", "-q", str(p)])
        assert code == 0
        new = p.read_text(encoding="utf-8")
        assert "Author: Brooke Husic" in new and "Byline: brooke" in new

    def test_pubid_from_file_name(self):
        assert xdlint._file_pubid("x/pzmobig2025-01-13.xd") == "pzmobig"
        assert xdlint._file_pubid("club72-2020-01-01.xd") == "club72"
        assert xdlint._file_pubid("cc-0948.xd") == "cc"


class TestNamesHelperParity:
    """xdlint.py keeps its own copy of xdfile/names.py (it must stay
    standalone). They must agree."""

    def test_same_answers(self, names_shelf):
        names = pytest.importorskip("xdfile.names")
        names._TABLES.clear()
        for s in ["Erik Agard", "Julie Bérubé", "William A. Lewis, Jr.",
                  "./orta", "", "  S.N.  "]:
            assert xdlint._name_key(s) == names.name_key(s)
        ours = xdlint._load_names(str(names_shelf))
        theirs = names.load_names(str(names_shelf))
        assert ours == theirs
        assert xdlint._names_table_paths(str(names_shelf)) == \
            names.table_paths(str(names_shelf))
        for value in ["brooke and ./orta", "Ann", "alex, brooke & dylan",
                      "Rob Dubbin", ""]:
            for pub, role, date in [("pzmo", "author", "2025-06-06"),
                                    ("pzmo", "editor", "2025-06-07"),
                                    ("pzmomini", "author", None)]:
                assert xdlint._normalize_names(value, ours, pub, role, date) \
                    == names.normalize(value, theirs, pub, role, date)


# ---------------------------------------------------------------------------
# .xdlint.toml: per-file ignores
# ---------------------------------------------------------------------------

# A1's answer is one letter too long for its slot: XD006.
LONG_A1 = SIMPLE.replace("A1. First ~ ABC", "A1. First ~ ABCX")


def _git_in(tmp_path):
    import shutil
    import subprocess
    if shutil.which("git") is None:
        pytest.skip("git not available")

    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t",
                        "-c", "commit.gpgsign=false", *a],
                       check=True, capture_output=True, cwd=tmp_path)
    return git


class TestPerFileIgnores:
    ONE = """\
        [per-file-ignores]
        # the answer says what the puzzle means
        "pub/2024/pub2024-01-01.xd" = ["XD006"]
        """

    def _corpus(self, root, config, files=None):
        files = files or {"pub/2024/pub2024-01-01.xd": LONG_A1}
        for rel, text in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        if config is not None:
            (root / ".xdlint.toml").write_text(textwrap.dedent(config),
                                               encoding="utf-8")
        return root

    def _codes(self, out):
        return [line.split("\t")[2] for line in out.splitlines() if line]

    def test_without_config_the_finding_shows(self, tmp_path):
        root = self._corpus(tmp_path, None)
        code, out, _ = run_main([str(root)])
        assert code == 1 and self._codes(out) == ["XD006"]

    def test_ignored_finding_is_dropped_and_counted(self, tmp_path):
        root = self._corpus(tmp_path, self.ONE)
        code, out, err = run_main([str(root)])
        assert code == 0 and out == ""
        assert ("0 finding(s) at or above 'warning' "
                "(1 more ignored by .xdlint.toml)") in err

    def test_other_files_still_report(self, tmp_path):
        root = self._corpus(tmp_path, self.ONE, files={
            "pub/2024/pub2024-01-01.xd": LONG_A1,
            "pub/2024/pub2024-01-02.xd": LONG_A1})
        _, out, _ = run_main([str(root), "--enable-only", "XD006"])
        assert len(out.splitlines()) == 1 and "pub2024-01-02.xd" in out

    def test_other_codes_still_report(self, tmp_path):
        text = LONG_A1.replace("Date: 2024-01-01\n", "")
        root = self._corpus(tmp_path, self.ONE,
                            files={"pub/2024/pub2024-01-01.xd": text})
        _, out, _ = run_main([str(root)])
        assert self._codes(out) == ["XD106"]

    @pytest.mark.parametrize("key", ["pub/*", "pub/2024/*.xd",
                                     "pub2024-01-01.xd", "pub2024-*"])
    def test_globs_and_bare_file_names(self, tmp_path, key):
        root = self._corpus(tmp_path, f'[per-file-ignores]\n"{key}" = ["XD006"]\n')
        assert run_main([str(root)])[0] == 0

    def test_keys_are_relative_to_the_config(self, tmp_path):
        # A key with a '/' must match from the config's folder, not the end.
        root = self._corpus(tmp_path, '[per-file-ignores]\n"2024/*" = ["XD006"]\n')
        assert run_main([str(root)])[0] == 1

    def test_nearest_config_above_the_file(self, tmp_path, monkeypatch):
        root = self._corpus(tmp_path, self.ONE)
        monkeypatch.chdir(root / "pub")
        assert run_main(["2024/pub2024-01-01.xd"])[0] == 0

    def test_unused_entry_is_reported(self, tmp_path):
        root = self._corpus(tmp_path, """\
            [per-file-ignores]
            "pub/2024/pub2024-01-01.xd" = ["XD006", "XD007"]
            """)
        code, out, _ = run_main([str(root)])
        assert code == 1 and self._codes(out) == ["XD901"]
        assert "XD007 is ignored for this file" in out
        assert "'pub/2024/pub2024-01-01.xd'" in out

    @pytest.mark.parametrize("flags", [["--no-experimental"],
                                       ["--disable", "XD007"],
                                       ["--disable", "XD901"]])
    def test_unused_entry_needs_the_rule_to_have_run(self, tmp_path, flags):
        # XD007 is experimental: when it didn't run, its silence proves nothing.
        root = self._corpus(tmp_path, """\
            [per-file-ignores]
            "pub/2024/pub2024-01-01.xd" = ["XD006", "XD007"]
            """)
        assert run_main([str(root)] + flags)[0] == 0

    def test_unused_profile_rule_without_the_profile(self, tmp_path):
        # XD803 runs only under --profile gxd.
        root = self._corpus(tmp_path, """\
            [per-file-ignores]
            "pub/2024/pub2024-01-01.xd" = ["XD006", "XD803"]
            """)
        assert run_main([str(root)])[0] == 0

    def test_no_config_shows_everything(self, tmp_path):
        root = self._corpus(tmp_path, self.ONE)
        code, out, err = run_main([str(root), "--no-config"])
        assert code == 1 and self._codes(out) == ["XD006"]
        assert "ignored" not in err

    def test_ignored_below_the_gate_isnt_counted(self, tmp_path):
        root = self._corpus(tmp_path, self.ONE)
        _, _, err = run_main([str(root), "--max-severity", "error"])
        assert "ignored" not in err

    @pytest.mark.parametrize("config, message", [
        ('[per-file-ignore]\n"x.xd" = ["XD006"]\n', "unknown key"),
        ('[per-file-ignores]\n"x.xd" = ["XD999"]\n', "unknown rule code"),
        ('[per-file-ignores]\n"x.xd" = []\n', "list of rule codes"),
        ('[per-file-ignores\n', ".xdlint.toml"),
    ])
    def test_bad_config_is_an_error(self, tmp_path, config, message):
        root = self._corpus(tmp_path, config)
        code, out, err = run_main([str(root)])
        assert code == 2 and out == ""
        assert message in err

    def test_fix_leaves_ignored_codes_alone(self, tmp_path):
        # XD201 (trailing whitespace) has a fixer; an ignore keeps it off.
        text = SIMPLE.replace("Title: T", "Title: T  ")
        root = self._corpus(tmp_path, '[per-file-ignores]\n"a.xd" = ["XD201"]\n',
                            files={"a.xd": text, "b.xd": text})
        run_main([str(root), "--fix", "-q"])
        assert (root / "a.xd").read_text(encoding="utf-8") == text
        assert (root / "b.xd").read_text(encoding="utf-8") == SIMPLE

    def test_diff_mode_reads_config_from_head_commit(self, tmp_path, monkeypatch):
        git = _git_in(tmp_path)
        monkeypatch.chdir(tmp_path)
        git("init", "-q")
        self._corpus(tmp_path, None, files={"pub/a2024-01-01.xd": SIMPLE})
        git("add", ".")
        git("commit", "-q", "-m", "base")
        self._corpus(tmp_path, '[per-file-ignores]\n"pub/a2024-01-01.xd" = ["XD006"]\n',
                     files={"pub/a2024-01-01.xd": LONG_A1})
        git("add", ".")
        git("commit", "-q", "-m", "head")
        # The working tree's copy doesn't count, only the head commit's.
        (tmp_path / ".xdlint.toml").write_text("not toml [", encoding="utf-8")
        code, out, err = run_main(["--base", "HEAD~1"])
        assert code == 0 and out == ""
        assert "(1 more ignored by .xdlint.toml)" in err
        code, out, _ = run_main(["--base", "HEAD~1", "--no-config"])
        assert code == 1 and self._codes(out) == ["XD006"]

    def test_diff_mode_without_config(self, tmp_path, monkeypatch):
        git = _git_in(tmp_path)
        monkeypatch.chdir(tmp_path)
        git("init", "-q")
        self._corpus(tmp_path, None, files={"a2024-01-01.xd": SIMPLE})
        git("add", ".")
        git("commit", "-q", "-m", "base")
        self._corpus(tmp_path, None, files={"a2024-01-01.xd": LONG_A1})
        git("add", ".")
        git("commit", "-q", "-m", "head")
        code, out, _ = run_main(["--base", "HEAD~1"])
        assert code == 1 and self._codes(out) == ["XD006"]

    def test_glob_over_several_files_is_never_stale(self, tmp_path):
        # Only one of the three files has an XD006; the glob mustn't
        # report the other two as stale (removing it would un-ignore the one).
        root = self._corpus(tmp_path, '[per-file-ignores]\n"pub/*" = ["XD006"]\n',
                            files={"pub/a2024-01-01.xd": LONG_A1,
                                   "pub/b2024-01-01.xd": SIMPLE,
                                   "pub/c2024-01-01.xd": SIMPLE})
        code, out, err = run_main([str(root)])
        assert code == 0 and out == ""
        assert "(1 more ignored by .xdlint.toml)" in err

    def test_key_naming_the_file_is_checked_beside_a_glob(self, tmp_path):
        root = self._corpus(tmp_path, """\
            [per-file-ignores]
            "pub/*" = ["XD007"]
            "pub/2024/pub2024-01-01.xd" = ["XD006", "XD007"]
            """)
        code, out, _ = run_main([str(root)])
        assert code == 1 and self._codes(out) == ["XD901"]
        assert "XD007" in out and "'pub/2024/pub2024-01-01.xd'" in out

    def test_no_xd901_when_the_file_has_an_error(self, tmp_path):
        # A ragged grid (XD001) keeps XD007 from checking anything.
        text = LONG_A1.replace("D#E\n", "D#\n")
        root = self._corpus(tmp_path, """\
            [per-file-ignores]
            "pub/2024/pub2024-01-01.xd" = ["XD007"]
            """, files={"pub/2024/pub2024-01-01.xd": text})
        _, out, _ = run_main([str(root)])
        assert "XD001" in self._codes(out) and "XD901" not in self._codes(out)

    def test_leading_dot_slash_in_key(self, tmp_path):
        root = self._corpus(tmp_path, """\
            [per-file-ignores]
            "./pub/2024/pub2024-01-01.xd" = ["XD006"]
            """)
        assert run_main([str(root)])[0] == 0

    def test_byte_order_mark_is_fine(self, tmp_path):
        root = self._corpus(tmp_path, None)
        (root / ".xdlint.toml").write_bytes(
            b"\xef\xbb\xbf" + textwrap.dedent(self.ONE).encode("utf-8"))
        assert run_main([str(root)])[0] == 0

    def test_non_utf8_config_is_a_config_error(self, tmp_path):
        root = self._corpus(tmp_path, None)
        (root / ".xdlint.toml").write_bytes(
            b"# caf\xe9\n" + textwrap.dedent(self.ONE).encode("utf-8"))
        code, out, err = run_main([str(root)])
        assert code == 2 and out == "" and "not UTF-8" in err

    def test_diff_mode_reports_keys_naming_no_file(self, tmp_path, monkeypatch):
        git = _git_in(tmp_path)
        monkeypatch.chdir(tmp_path)
        git("init", "-q")
        self._corpus(tmp_path, None, files={"pub/a2024-01-01.xd": SIMPLE})
        git("add", ".")
        git("commit", "-q", "-m", "base")
        self._corpus(tmp_path, """\
            [per-file-ignores]
            "pub/a2024-01-01.xd" = ["XD006"]
            "pub/typo2024-01-01.xd" = ["XD006"]
            "pub/*.xd" = ["XD007"]
            """, files={"pub/a2024-01-01.xd": LONG_A1})
        git("add", ".")
        git("commit", "-q", "-m", "head")
        code, out, _ = run_main(["--base", "HEAD~1"])
        assert code == 1
        assert out.splitlines() == [
            ".xdlint.toml\twarning\tXD901\tper-file-ignores key "
            "'pub/typo2024-01-01.xd' names no file in HEAD; fix or remove it"]
        assert run_main(["--base", "HEAD~1", "--disable", "XD901"])[0] == 0

    def test_xd901_is_in_the_catalog(self):
        _, out, _ = run_main(["--list-rules"])
        assert any(line.startswith("XD901") and "unused-per-file-ignore" in line
                   for line in out.splitlines())
