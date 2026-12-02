# -*- coding: utf-8 -*-
"""Crossword Compiler 4 binary (.CC4) -> .xd

There is no published description of this format. The layout below was worked
out from fifteen 15x15 files saved by Crossword Compiler 4 in 2001-2003; files
from other versions, or using features those fifteen don't (rebus squares,
circles, shading, unclued entries), may not read. Anything this reader doesn't
recognise stops the conversion with an error naming the byte offset, rather
than guessing.

All integers are little-endian. A string is a u32 length and that many cp1252
bytes.

  0x00  a5 44 ef 01               signature
  0x04  u32 4                     taken to be the version; only 4 is read
  0x08  u32 4                     meaning unknown
  0x0c  u32 width
  0x10  u32 height
  ...   settings, fonts, labels ("Across", "Down", "%u letter word(s)" ...)
        and a colour table; not read
        u32 0x0c, 8 zero bytes   marks the puzzle's own strings
        string                    unknown; empty in every file seen
        string                    title line
        string                    author ("by ..." as typed)
        string                    copyright
        string                    unknown; empty in every file seen
        u32 n, n strings          RTF font table entries
        width*height cells, row by row
        4 zero bytes              end of file

A cell:

  u16   flags   bit 0: an across entry starts here and has a clue
                bit 1: a down entry starts here and has a clue
                bit 2: a colour record follows
  u8    char    the letter, A-Z; 7 in a block
  u8    attr    1: block (even when char still holds a letter, left over from
                before the square was blacked out); 0: letter; nothing else seen
  2 zero bytes
  u8    mask    2 if an across clue follows, 1 if a down clue does (flags bits
                0 and 1, swapped)
  if flags bit 2, a 14-byte colour record:
        00 00 00 ff ff ff 1f 00 00 00 20 00 00 00
        (perhaps Delphi's clNone and clDefault colours). Every record seen
        is exactly this; it marks nothing visible in the puzzle and is ignored.
        Any other record, most likely a circle or shading, is an error.
  then for each clue that starts here, across first:
        u8 kind (1: plain text, 0: RTF), string clue, string enumeration
        (the entry's length, "5" or "3,4"), u32 0, u8 0

Clues stored as RTF keep their bold, italic and underlined runs as xd markup
({*bold*}, {/italic/}, {_underlined_}); typographic characters (\\rquote,
\\emdash, \\uN ...) become text; fonts, sizes, colours and paragraph layout are
dropped. Any other RTF control word is an error.
"""

import re
import struct

import xdfile
from xdfile.utils import warn
from xdfile.ccxml2xd import TYPOGRAPHY_FLATTEN


MAGIC = b'\xa5\x44\xef\x01'
VERSION = 4
STRINGS_MARK = b'\x0c\x00\x00\x00' + bytes(8)
COLOUR_RECORD_LEN = 14
NO_COLOUR = bytes(3) + b'\xff\xff\xff\x1f' + b'\x00\x00\x00\x20' + bytes(3)
BLOCK_CHAR = 7
MAX_SIDE = 64      # sanity limits, well past any real grid
MAX_STRING = 1 << 16
MAX_FONTS = 64


class CC4Error(ValueError):
    pass


class _Reader:
    def __init__(self, data, pos):
        self.data = data
        self.pos = pos

    def need(self, n):
        if self.pos + n > len(self.data):
            raise CC4Error("file ends at 0x%x, inside a field" % len(self.data))

    def u8(self):
        self.need(1)
        self.pos += 1
        return self.data[self.pos - 1]

    def u16(self):
        self.need(2)
        self.pos += 2
        return struct.unpack_from('<H', self.data, self.pos - 2)[0]

    def u32(self):
        self.need(4)
        self.pos += 4
        return struct.unpack_from('<I', self.data, self.pos - 4)[0]

    def raw(self, n):
        self.need(n)
        self.pos += n
        return self.data[self.pos - n:self.pos]

    def string(self):
        at = self.pos
        n = self.u32()
        if n > MAX_STRING:
            raise CC4Error("string length %d at 0x%x" % (n, at))
        try:
            return self.raw(n).decode('cp1252')
        except UnicodeDecodeError:
            raise CC4Error("string at 0x%x is not cp1252 text" % at)


def is_cc4(data):
    """A Crossword Compiler binary file, of any version."""
    return data[:len(MAGIC)] == MAGIC


def read_cc4(data):
    """The parts of a .CC4 file: dict with width, height, strings (the five
    puzzle strings, in file order), fonts, and cells (row by row; each a dict
    with flags, letter (None for a block), stale (a leftover letter in a
    block) and clues (a list of (direction, text, enumeration), RTF already
    turned into xd markup))."""
    if not is_cc4(data):
        raise CC4Error("not a Crossword Compiler file")
    r = _Reader(data, len(MAGIC))
    version = r.u32()
    if version != VERSION:
        raise CC4Error("Crossword Compiler file version %d; only %d is known" % (version, VERSION))
    r.u32()
    width, height = r.u32(), r.u32()
    if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE):
        raise CC4Error("grid size %dx%d" % (width, height))

    # The settings before the puzzle's strings vary in length and aren't read;
    # find the strings by their marker. Should the marker's bytes also occur
    # inside the settings, the first place from which the rest of the file
    # reads cleanly, to its last byte, wins.
    errors = []
    start = data.find(STRINGS_MARK, r.pos)
    while start >= 0:
        try:
            return _read_from(data, start + len(STRINGS_MARK), width, height)
        except CC4Error as e:
            errors.append("from the marker at 0x%x: %s" % (start, e))
        start = data.find(STRINGS_MARK, start + 1)
    if not errors:
        raise CC4Error("no puzzle strings found")
    raise CC4Error("; ".join(errors))


def _read_from(data, pos, width, height):
    r = _Reader(data, pos)
    strings = [r.string() for _ in range(5)]
    nfonts = r.u32()
    if nfonts > MAX_FONTS:
        raise CC4Error("%d fonts" % nfonts)
    fonts = [r.string() for _ in range(nfonts)]
    cells = [_read_cell(r) for _ in range(width * height)]
    tail = data[r.pos:]
    if tail != bytes(4):
        raise CC4Error("%d bytes after the last cell, expected 4 zero bytes" % len(tail))
    return dict(width=width, height=height, strings=strings, fonts=fonts, cells=cells)


def _read_cell(r):
    at = r.pos
    flags = r.u16()
    char, attr = r.u8(), r.u8()
    pad = r.raw(2)
    mask = r.u8()
    if flags & ~7:
        raise CC4Error("cell at 0x%x: unknown flags 0x%x" % (at, flags))
    if pad != bytes(2):
        raise CC4Error("cell at 0x%x: bytes 4-5 are %s, not zero" % (at, pad.hex()))
    if mask != ((flags & 1) << 1 | (flags & 2) >> 1):
        raise CC4Error("cell at 0x%x: mask %d doesn't match flags 0x%x" % (at, mask, flags))
    if attr == 1:
        letter = None
        stale = chr(char) if 65 <= char <= 90 else None
        if char != BLOCK_CHAR and stale is None:
            raise CC4Error("cell at 0x%x: block holds char 0x%x" % (at, char))
    elif attr == 0:
        if not 65 <= char <= 90:
            raise CC4Error("cell at 0x%x: char 0x%x is not a letter A-Z" % (at, char))
        letter, stale = chr(char), None
    else:
        raise CC4Error("cell at 0x%x: unknown attr %d" % (at, attr))

    if flags & 4:
        colour = r.raw(COLOUR_RECORD_LEN)
        if colour != NO_COLOUR:
            raise CC4Error("cell at 0x%x: colour record %s, not the blank one; "
                           "perhaps a circle or shading, which this reader doesn't know" % (at, colour.hex()))

    clues = []
    for bit, direction in ((1, 'A'), (2, 'D')):
        if not flags & bit:
            continue
        cat = r.pos
        kind = r.u8()
        if kind not in (0, 1):
            raise CC4Error("clue at 0x%x: unknown kind %d" % (cat, kind))
        text = r.string()
        if kind == 0:
            try:
                text = rtf_to_markup(text)
            except CC4Error as e:
                raise CC4Error("clue at 0x%x: %s" % (cat, e))
        enumeration = r.string()
        if r.u32() != 0 or r.u8() != 0:
            raise CC4Error("clue at 0x%x: trailer is not zero" % cat)
        clues.append((direction, text, enumeration))

    return dict(flags=flags, letter=letter, stale=stale, clues=clues)


# RTF groups whose text is not part of the clue
RTF_SKIP_GROUPS = ('fonttbl', 'colortbl', 'stylesheet', 'info', 'pict', '*')
# control words that only set fonts, sizes, colours, languages or paragraph layout
RTF_IGNORED = {
    'rtf', 'ansi', 'ansicpg', 'mac', 'pc', 'pca', 'deff', 'deflang', 'deflangfe',
    'lang', 'langfe', 'langnp', 'pard', 'f', 'fs', 'cf', 'cb', 'highlight',
    'ql', 'qr', 'qc', 'qj', 'li', 'ri', 'fi', 'sa', 'sb', 'sl', 'slmult',
    'nowidctlpar', 'widctlpar', 'viewkind', 'nosupersub', 'red', 'green', 'blue',
}
RTF_CHARS = {
    'lquote': '\u2018', 'rquote': '\u2019', 'ldblquote': '\u201c', 'rdblquote': '\u201d',
    'emdash': '\u2014', 'endash': '\u2013', 'bullet': '\u2022', 'emspace': ' ', 'enspace': ' ',
    'par': ' ', 'line': ' ', 'tab': ' ',
}
RTF_STYLES = {'b': '*', 'i': '/', 'ul': '_'}
RTF_SYMBOLS = {'~': '\xa0', '-': '', '_': '-', '\\': '\\', '{': '{', '}': '}'}
RTF_TOKEN = re.compile(r"\\([a-zA-Z]+)(-?\d+)? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|[\r\n]+|([^\\{}\r\n]+)")


def rtf_to_markup(rtf):
    r"""Plain text of an RTF clue, with bold, italic and underlined runs as xd
    markup. Raises CC4Error on a control word it doesn't know."""
    runs = []              # [text, styles]
    styles = frozenset()
    uc = 1                 # characters that stand in for each \uN
    skip_chars = 0         # fallback characters still to drop after a \uN
    stack = []             # (styles, uc, skipping) at each open group
    skipping = False
    group_start = False    # just after '{', where a destination word may come

    def add(text):
        nonlocal skip_chars
        if skip_chars:
            dropped = min(skip_chars, len(text))
            text, skip_chars = text[dropped:], skip_chars - dropped
        if not text:
            return
        if runs and runs[-1][1] == styles:
            runs[-1][0] += text
        else:
            runs.append([text, styles])

    for m in RTF_TOKEN.finditer(rtf):
        word, param, hexbyte, sym, brace, text = m.groups()
        at_start, group_start = group_start, False
        if brace == '{':
            stack.append((styles, uc, skipping))
            group_start = True
            continue
        if brace == '}':
            if stack:
                styles, uc, skipping = stack.pop()
            skip_chars = 0
            continue
        if word or sym == '*':
            name = word or '*'
            if at_start and name in RTF_SKIP_GROUPS:
                skipping = True
            if skipping or name == '*':
                continue
            on = param != '0'
            if name == 'plain':
                styles = frozenset()
            elif name in RTF_STYLES:
                styles = styles | {name} if on else styles - {name}
            elif name == 'ulnone':
                styles = styles - {'ul'}
            elif name == 'uc':
                uc = int(param or 1)
            elif name == 'u':
                n = int(param or 0)
                add(chr(n + 65536 if n < 0 else n))
                skip_chars = uc
            elif name in RTF_CHARS:
                add(RTF_CHARS[name])
            elif name not in RTF_IGNORED:
                raise CC4Error("RTF control word \\%s is not handled" % name)
            continue
        if skipping:
            continue
        if hexbyte:
            try:
                add(bytes([int(hexbyte, 16)]).decode('cp1252'))
            except UnicodeDecodeError:
                raise CC4Error("RTF character \\'%s is not cp1252" % hexbyte)
        elif sym:
            if sym not in RTF_SYMBOLS:
                raise CC4Error("RTF control symbol \\%s is not handled" % sym)
            add(RTF_SYMBOLS[sym])
        elif text:
            add(text)

    out = []
    for text, run_styles in runs:
        lead = text[:len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()):]
        core = text.strip()
        if core:
            for style in ('ul', 'b', 'i'):
                if style in run_styles:
                    mark = RTF_STYLES[style]
                    core = '{' + mark + core + mark + '}'
        out.append(lead + core + trail if core else text)
    return ''.join(out).strip()


def _flatten(s):
    for k, v in TYPOGRAPHY_FLATTEN.items():
        s = s.replace(k, v)
    return s.strip()


# data is bytes()
def parse_cc4(data, filename):
    if not is_cc4(data):
        return None
    cc = read_cc4(data)
    w, h, cells = cc['width'], cc['height'], cc['cells']

    xd = xdfile.xdfile('', filename)
    unknown0, title, author, copyright, unknown4 = (_flatten(s) for s in cc['strings'])
    if title:
        xd.set_header('Title', title)
    if author:
        xd.set_header('Author', re.sub(r'^by\s+', '', author, flags=re.I))
    if copyright:
        xd.set_header('Copyright', copyright)
    for s in (unknown0, unknown4):
        if s:
            warn("%s: unrecognised header string %r kept in the notes" % (filename, s))
            xd.notes += s + xdfile.EOL

    grid = [cells[y * w:(y + 1) * w] for y in range(h)]
    xd.grid = ["".join(c['letter'] or '#' for c in row) for row in grid]

    stale = sum(1 for c in cells if c['stale'])
    if stale:
        warn("%s: %d blocks still hold a letter; dropped" % (filename, stale))

    def open_(y, x):
        return 0 <= y < h and 0 <= x < w and grid[y][x]['letter'] is not None

    across, down = [], []
    number = 0
    for y in range(h):
        for x in range(w):
            cell = grid[y][x]
            if cell['letter'] is None:
                if cell['clues']:
                    warn("%s: clue in block at row %d col %d dropped" % (filename, y + 1, x + 1))
                continue
            starts = {
                'A': not open_(y, x - 1) and open_(y, x + 1),
                'D': not open_(y - 1, x) and open_(y + 1, x),
            }
            if any(starts.values()):
                number += 1
            stored = dict((d, (t, e)) for d, t, e in cell['clues'])
            for direction, (dy, dx), out in (('A', (0, 1), across), ('D', (1, 0), down)):
                if not starts[direction]:
                    if direction in stored:
                        warn("%s: %s clue at row %d col %d, where no entry starts, dropped: %r" % (
                            filename, direction, y + 1, x + 1, stored[direction][0]))
                    continue
                answer = ""
                yy, xx = y, x
                while open_(yy, xx):
                    answer += grid[yy][xx]['letter']
                    yy, xx = yy + dy, xx + dx
                text, enumeration = stored.get(direction, ('', ''))
                if direction not in stored:
                    warn("%s: %s%d has no clue" % (filename, direction, number))
                lengths = [int(n) for n in re.findall(r'\d+', enumeration)]
                if lengths and sum(lengths) != len(answer):
                    warn("%s: %s%d is stored as length %r but %s has %d letters" % (
                        filename, direction, number, enumeration, answer, len(answer)))
                out.append(((direction, number), _flatten(text), answer))

    xd.clues.extend(across)
    xd.clues.extend(down)
    return xd
