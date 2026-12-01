#!/usr/bin/env python3

from collections import namedtuple
import sys
import string
import html
import urllib.parse
import warnings
import re
import os

# pip install crossword puzpy

import puz
import crossword


REBUS_SEP = " "
UNKNOWN_CHAR = '?'  # xd v4's unfilled cell (v3 used '.')
BLOCK_CHAR = '#'
OPEN_CHAR = '_'
EOL = '\n'
SECTION_SEP = EOL + EOL
HEADER_ORDER = ['title', 'author', 'editor', 'copyright', 'number', 'date',
                'relation', 'special', 'rebus', 'cluegroup', 'description', 'notes']

NON_ANSWER_CHARS = [BLOCK_CHAR, OPEN_CHAR]  # UNKNOWN_CHAR is a wildcard answer character


# --- C1-control cleanup (kept in lockstep with xdfile.utils.clean_c1_controls
# and the XD010 fixer in xdlint.py). Standalone duplicates this so the script
# can run without the xdfile package. ---
_CP1252_OVERRIDES = {chr(0x8e): "é"}  # cp1252's 'Ž' is wrong in our corpus
_CP1252_SKIP_SINGLE = {chr(0x80), chr(0x98)}  # too ambiguous to auto-decide
_C1_RE = re.compile(r"[\x80-\x9f]")
_UTF8_TRAILER_RE = re.compile(r"â?\x80[\x80-\x9f]")
_ORPHAN_QUOTE_TRAILER_RE = re.compile(r'["\x93\x94“”][\x9c\x9d]')
_LATIN1_UTF8_RE = re.compile(r"[\xc2\xc3][\x80-\xbf]")


def clean_latin1_utf8_mojibake(s):
    def repl(m):
        try:
            return m.group(0).encode('latin-1').decode('utf-8')
        except UnicodeDecodeError:
            return m.group(0)
    return _LATIN1_UTF8_RE.sub(repl, s)


def clean_c1_controls(s):
    def utf8_repl(m):
        s = m.group(0)
        bs = s.encode("latin-1")
        if not bs.startswith(b"\xe2"):
            bs = b"\xe2" + bs
        try:
            return bs.decode("utf-8")
        except UnicodeDecodeError:
            return s
    s = _UTF8_TRAILER_RE.sub(utf8_repl, s)
    s = _ORPHAN_QUOTE_TRAILER_RE.sub(lambda m: m.group(0)[0], s)

    def repl(m):
        ch = m.group(0)
        if ch in _CP1252_OVERRIDES:
            return _CP1252_OVERRIDES[ch]
        if ch in _CP1252_SKIP_SINGLE:
            return ch
        try:
            return ch.encode("latin-1").decode("cp1252")
        except UnicodeDecodeError:
            return ch
    return _C1_RE.sub(repl, s)


def unquote(s):
    # Percent-escaped bytes that aren't UTF-8 would become U+FFFD; read
    # them as latin-1 and run decode() again (see xdfile/puz2xd.py).
    try:
        return urllib.parse.unquote(s, errors='strict')
    except UnicodeDecodeError:
        return decode(urllib.parse.unquote(s, encoding='latin-1'))


def decode(s):
    # 'Â' (U+00C2) before a C1 control: \xc2\xXX UTF-8 misread as latin-1.
    # Strip the orphan 'Â' so clean_c1_controls handles the trailer.
    s = re.sub(r'Â([\x80-\x9f])', r'\1', s)
    # UTF-8 'à' read as latin-1 -> 'Ã\xa0'. Before the NBSP collapse.
    s = s.replace('\xc3\xa0', 'à')
    # UTF-8 NBSP read as latin-1 -> 'Â\xa0'; then any remaining NBSPs.
    s = s.replace('\xc2\xa0', ' ')
    s = s.replace('\xa0', ' ')
    # Stray 'Ã\x82' (puz bytes \xc3\x82 read as latin-1) is known mojibake
    # garbage in this corpus -- not real text. Strip before
    # clean_latin1_utf8_mojibake, which would otherwise re-decode it as 'Â'.
    s = s.replace('\xc3\x82', '')
    # \xc3\xa8 UTF-8 (è) misread as latin-1 -> 'Ã¨'. Targeted replacement.
    s = s.replace('Ã¨', 'è')
    # MacRoman left/right curly double quotes.
    s = s.replace('\xd3', '"')
    s = s.replace('\xd4', '"')
    s = clean_latin1_utf8_mojibake(s)
    s = clean_c1_controls(s)
    # ASCII typography convention (corpus keeps em dash, flattens the rest).
    s = s.translate(str.maketrans({
        '‘': "'", '’': "'",
        '“': '"', '”': '"',
        '…': '...',
    }))
    s = unquote(s)
    s = html.unescape(s)
    # Remove spurious semicolons from invalid HTML entity refs
    # (e.g. html2text converts "B&O" to "B&O;")
    s = re.sub(r'&([A-Za-z0-9]+);', r'&\1', s)
    # Tabs, newlines and no-break spaces become a space; runs of plain
    # spaces are kept as received (xdfile.utils.tidy_space).
    s = s.replace('\xa0', ' ')
    s = re.sub(r'\s*[^\S ]\s*', ' ', s)
    return s.strip()


class xdfile:
    def __init__(self):
        self.headers = {}  # [key] -> value or list of values
        self.grid = []  # list of string rows
        self.clues = []  # list of (("A", 21), "{*Bold*}, {/italic/}, {_underscore_}, or {-overstrike-}", "MARKUP")
        self.notes = ""

    def cell(self, r, c):
        if r < 0 or c < 0 or r >= len(self.grid) or c >= len(self.grid[0]):
            return BLOCK_CHAR
        return self.grid[r][c]

    def rebus(self):
        """returns rebus dict of only special (non A-Z) characters"""
        rebusstr = self.get_header("Rebus")
        r = {}
        if rebusstr:
            for p in rebusstr.split(REBUS_SEP):
                cellchar, _, replstr = p.partition("=")
                assert len(cellchar) == 1, (rebusstr, cellchar)
                replstr = replstr.strip()
                r[cellchar] = replstr

        return r

    # generates: "A" or "D", clue_num, answer, r, c
    def iteranswers_full(self):
        # construct rebus dict with all grid possibilities so that answers are complete
        rebus = {}
        for c in string.ascii_letters:
            assert c not in rebus, c
            rebus[c] = c.upper()
        rebus.update(self.rebus())

        # traverse grid and yield (dir, pos, answer)
        clue_num = 1

        for r, row in enumerate(self.grid):
            for c, cell in enumerate(row):
                # compute number shown in box
                new_clue = False
                if self.cell(r, c - 1) in NON_ANSWER_CHARS:  # across clue start
                    ncells = 0
                    answer = ""
                    while self.cell(r, c + ncells) not in NON_ANSWER_CHARS:
                        cellval = self.cell(r, c + ncells)
                        answer += rebus.get(cellval, cellval)
                        ncells += 1

                    if ncells > 1:
                        new_clue = True
                        yield "A", clue_num, answer, r, c

                if self.cell(r - 1, c) in NON_ANSWER_CHARS:  # down clue start
                    ncells = 0
                    answer = ""
                    while self.cell(r + ncells, c) not in NON_ANSWER_CHARS:
                        cellval = self.cell(r + ncells, c)
                        answer += rebus.get(cellval, cellval)
                        ncells += 1

                    if ncells > 1:
                        new_clue = True
                        yield "D", clue_num, answer, r, c

                if new_clue:
                    clue_num += 1

    def width(self):
        return self.grid and len(self.grid[0]) or 0

    def height(self):
        return len(self.grid)

    # returns (w, h)
    def size(self):
        return (self.width(), self.height())

    def iteranswers(self):
        for direction, clue_num, answer, r, c in self.iteranswers_full():
            yield direction, clue_num, answer

    def set_header(self, fieldname, newvalue=None):
#        if fieldname in self.headers:
#            if newvalue != self.headers.get(fieldname, None):
#                log("%s[%s] '%s' -> '%s'" % (self.filename, fieldname, self.headers[fieldname], newvalue))

        if newvalue:
            newvalue = str(newvalue).strip()
            newvalue = " ".join(newvalue.splitlines())
            newvalue = newvalue.replace("\t", "  ")

            self.headers[fieldname] = newvalue
        else:
            if fieldname in self.headers:
                del self.headers[fieldname]

    def get_header(self, fieldname):
        v = self.headers.get(fieldname)
        assert v is None or isinstance(v, str), v
        return (v or "").strip()

    def iterheaders(self):
        def header_sort_key(item):
            if item[0].lower() not in HEADER_ORDER:
                return 1000

            return HEADER_ORDER.index(item[0].lower())

        for k, v in sorted(list(self.headers.items()), key=header_sort_key):
            yield k, v

    def to_unicode(self, emit_clues=True):
        # headers (section 1)

        r = ""

        if self.headers:
            for k, v in self.iterheaders():
                assert isinstance(v, str), v

                r += "%s: %s" % (k, v)
                r += EOL
        else:
            r += "Title: %s" % parse_pathname(self.filename).base
            r += EOL

        r += SECTION_SEP

        # grid (section 2)
        r += EOL.join(self.grid)
        r += EOL + EOL + EOL

        # clues (section 3)
        if emit_clues:
            prevdir = None
            for pos, clue, answer in self.clues:
                if not answer:
                    r += EOL
                    continue

                cluedir, cluenum = pos
                if prevdir and prevdir != cluedir: # Blank line between cluedirs
                    r += EOL
                prevdir = cluedir

                cluetext = (clue or "[XXX]").strip()
                cluetext = " ".join(cluetext.splitlines())
                r += "%s%s. %s ~ %s" % (cluedir, cluenum, cluetext, answer)
                r += EOL

            if self.notes:
                r += EOL + EOL
                r += self.notes

        r += EOL

        # some Postscript CE encodings can be caught here
        r = r.replace('\x91', "'")
        r = r.replace('\x92', "'")
        r = r.replace('\x93', '"')
        r = r.replace('\x94', '"')
        r = r.replace('\x96', '___')
        r = r.replace('\x85', '...')

        # these are always supposed to be double-quotes
        r = r.replace("''", '"')

        return r


# HTML formatting tags -> xd markup in clues, plain text in headers
# (see xdfile/puz2xd.py html_to_markup).
_HTML_MARKUP = {
    'i': '/', 'em': '/', 'b': '*', 'strong': '*', 'u': '_',
    's': '-', 'strike': '-', 'del': '-', 'sup': '^', 'sub': '~',
}
_HTML_DROPPED = {'span', 'a', 'font', 'small', 'big', 'br', 'p', 'div'}
_HTML_TAG_RE = re.compile(r'<(/?)([a-zA-Z]+)\b[^<>]*>')


def html_to_markup(s, markup=True):
    def repl(m):
        closing, tag = m.group(1), m.group(2).lower()
        if tag in _HTML_MARKUP:
            if not markup:
                return ''
            c = _HTML_MARKUP[tag]
            return c + '}' if closing else '{' + c
        if tag in _HTML_DROPPED:
            return ' ' if tag in ('br', 'p', 'div') else ''
        return m.group(0)
    s = _HTML_TAG_RE.sub(repl, s)
    s = re.sub(r'(\{[/*_\-^~])(\s+)', r'\2\1', s)
    s = re.sub(r'(\s+)([/*_\-^~]\})', r'\2\1', s)
    return re.sub(r'\{([/*_\-^~])\1\}', '', s)


def parse_puz(contents, filename):
    rebus_shorthands = list("zyxwvutsrqponmlkjihgfedcba⚷⚳♇♆⛢♄♃♂♁♀☿♹♸♷♶♵♴♳⅘⅗⅖⅕♚♛♜♝♞♟⚅⚄⚃⚂⚁⚀♣♦♥♠+&%$@?*0987654321")

    try:
        puzobj = puz.load(contents)
        puzzle = crossword.from_puz(puzobj)
    except puz.PuzzleFormatError as e:
        emsg = e.message
        if "<html>" in contents.decode('utf-8').lower():
            emsg += " (looks like html)"
        raise Exception(emsg)

    grid_dict = dict(list(zip(string.ascii_uppercase, string.ascii_uppercase)))

    xd = xdfile()

    xd.set_header("Author", decode(html_to_markup(puzobj.author, markup=False)))
    xd.set_header("Copyright", decode(html_to_markup(puzobj.copyright, markup=False)))
    xd.set_header("Notes", decode(html_to_markup(puzobj.notes, markup=False)))
    #xd.set_header("Postscript", "".join(x for x in puzobj.postscript if ord(x) >= ord(' ')))
    xd.set_header("Preamble", puzobj.preamble)

    xd.set_header("Title", decode(html_to_markup(puzobj.title, markup=False)))

    # Look for a date from filename
    base_filename = os.path.basename(filename) # Get just the filename part, e.g., "Publisher - 20250101.puz"

    # Regex to find a YYYYMMDD pattern in the filename.
    # It looks for:
    # ([12]\d{3})    - Year: 1xxx or 2xxx (e.g., 1999, 2024)
    # (0[1-9]|1[0-2]) - Month: 01-09 or 10-12
    # (0[1-9]|[12]\d|3[01]) - Day: 01-09, 10-29, 30-31 (basic structural check)
    date_match = re.search(r'([12]\d{3})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])', base_filename)

    if date_match:
        year = date_match.group(1)
        month = date_match.group(2)
        day = date_match.group(3)
        iso_date = f"{year}-{month}-{day}"
        xd.set_header("Date", iso_date)

    used_rebuses = {}  # [puz_rebus_gridvalue_as_string] -> our_rebus_gridvalue
    rebus = {}  # [our_rebus_gridvalue] -> full_cell
    r = puzobj.rebus()
    if r.has_rebus():
        grbs = puzobj.extensions[b"GRBS"]
        if sum(x for x in grbs if x != 0) > 0:   # check for an actual rebus
            for pair in puzobj.extensions[b"RTBL"].decode("cp1252").split(";"):
                pair = pair.strip()
                if not pair:
                    continue
                key, value = pair.split(":")
                rebuskey = rebus_shorthands.pop()
                used_rebuses[key] = rebuskey
                rebus[rebuskey] = decode(value)

            rebustr = REBUS_SEP.join([("%s=%s" % (k, v)) for k, v in sorted(rebus.items())])
            xd.set_header("Rebus", rebustr)

    # check for circles and record them if they exist
    circles = []
    if b"GEXT" in puzobj.extensions:
        for i, c in enumerate(puzobj.extensions[b"GEXT"]):
            if c == 0x80:
                circles.append(i)
    if circles:
        xd.set_header("Special", "circle")

    diagramless = puzobj.puzzletype == 0x0401
    for r, row in enumerate(puzzle):
        rowstr = ""
        for c, cell in enumerate(row):
            if puzzle.block is None and cell.solution == '.':
                rowstr += BLOCK_CHAR
            elif cell.solution == puzzle.block:
                rowstr += BLOCK_CHAR
            elif cell.solution == ':':
                # Across Lite marks a diagramless puzzle's black squares
                # with ':' (puzzle type 0x0401); elsewhere ':' is a void cell.
                rowstr += BLOCK_CHAR if diagramless else OPEN_CHAR
            elif cell == puzzle.empty:
                rowstr += UNKNOWN_CHAR
            else:
                n = r * puzobj.width + c
                reb = puzobj.rebus()
                if reb.has_rebus() and n in reb.get_rebus_squares():
                    ch = str(reb.table[n] - 1)
                    rowstr += used_rebuses[ch]
                    cell.solution = rebus[used_rebuses[ch]]
                else:
                    ch = cell.solution
                    if ch not in grid_dict:
                        if ch in rebus_shorthands:
                            cellch = ch
                            rebus_shorthands.remove(ch)
                            warnings.warn("%s: unknown grid character '%s', assuming rebus of itself" % (filename, ch))
                        else:
                            cellch = rebus_shorthands.pop()
                            warnings.warn("%s: unknown grid character '%s', assuming rebus (as '%s')" % (filename, ch, cellch))

                        xd.set_header("Rebus", xd.get_header("Rebus") + " %s=%s" % (cellch, ch))

                        grid_dict[ch] = cellch
                    rowstr += grid_dict[ch].lower() if n in circles else grid_dict[ch]
                    # ^ assumes a cell is never rebus and circle.

        xd.grid.append(rowstr)

    assert xd.size() == (puzzle.width, puzzle.height), "non-matching grid sizes"

    # clues
    answers = {}

    for posdir, posnum, answer in xd.iteranswers():
        answers[posdir[0] + str(posnum)] = answer

    try:
        for number, clue in puzzle.clues.across():
            cluenum = "A" + str(number)
            if cluenum not in answers:
                raise Exception("Clue number doesn't match grid: %s" % cluenum)
            xd.clues.append((("A", number), decode(html_to_markup(clue)), answers.get(cluenum, "")))

        for number, clue in puzzle.clues.down():
            cluenum = "D" + str(number)
            if cluenum not in answers:
                raise Exception("Clue doesn't match grid: %s" % cluenum)
            xd.clues.append((("D", number), decode(html_to_markup(clue)), answers.get(cluenum, "")))
    except KeyError as e:
        raise Exception("Clue doesn't match grid: %s" % e)

    return xd


def parse_pathname(path):
    # Fix to proper split names like file.xml.1
    ext = os.extsep + os.extsep.join(os.path.basename(path).split(os.extsep)[1:])
    path, fn = os.path.split(path)
    ext = ext if fn else ''
    base = os.path.splitext(fn)[0]
    nt = namedtuple('Pathname', 'path base ext filename')
    return nt(path=path, base=base, ext=ext, filename=fn)


def main(fn):
    xd = parse_puz(open(fn, mode='rb').read(), fn)
    print(xd.to_unicode())


for fn in sys.argv[1:]:
    main(fn)
