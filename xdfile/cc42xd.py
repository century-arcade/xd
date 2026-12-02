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

  0x00  a5 44 ef 01 04 00 00 00   signature (the 4 is taken to be the version)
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
  u8    mask    2 if an across clue follows, 1 if a down clue does (redundant
                with flags)
  if flags bit 2, a 14-byte colour record:
        00 00 00 ff ff ff 1f 00 00 00 20 00 00 00
        (perhaps Delphi's clNone and clDefault colours). Every record seen
        is exactly this; it marks nothing visible in the puzzle and is ignored.
  then for each clue that starts here, across first:
        u8 kind (1: plain text, 0: RTF), string clue, string enumeration
        (the entry's length, "5" or "3,4"), u32 0, u8 0

Clues stored as RTF keep their bold and italic runs as xd markup ({*bold*},
{/italic/}); other formatting is dropped.
"""

import re
import struct

import xdfile
from xdfile.utils import warn
from xdfile.ccxml2xd import TYPOGRAPHY_FLATTEN


SIGNATURE = b'\xa5\x44\xef\x01\x04\x00\x00\x00'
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
    return data[:len(SIGNATURE)] == SIGNATURE


def read_cc4(data):
    """The parts of a .CC4 file: dict with width, height, strings (the five
    puzzle strings, in file order), fonts, and cells (row by row; each a dict
    with flags, letter (None for a block), stale (a leftover letter in a
    block), colour (the colour record's bytes, or None) and clues (a list of
    (direction, text, enumeration), RTF already turned into xd markup))."""
    if not is_cc4(data):
        raise CC4Error("not a Crossword Compiler 4 file")
    r = _Reader(data, 0x0c)
    width, height = r.u32(), r.u32()
    if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE):
        raise CC4Error("grid size %dx%d" % (width, height))

    # The settings before the puzzle's strings vary in length and aren't read;
    # find the strings by their marker. Should the marker's bytes also occur
    # inside the settings, the first place whose strings and font table read
    # cleanly wins.
    errors = []
    start = data.find(STRINGS_MARK, 0x14)
    while start >= 0:
        r = _Reader(data, start + len(STRINGS_MARK))
        try:
            strings = [r.string() for _ in range(5)]
            nfonts = r.u32()
            if nfonts > MAX_FONTS:
                raise CC4Error("%d fonts" % nfonts)
            fonts = [r.string() for _ in range(nfonts)]
            break
        except CC4Error as e:
            errors.append("0x%x: %s" % (start, e))
            start = data.find(STRINGS_MARK, start + 1)
    else:
        raise CC4Error("no puzzle strings found" + (" (%s)" % "; ".join(errors) if errors else ""))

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
    r.u8()  # mask: which clues follow, the same as flags bits 0-1
    if flags & ~7:
        raise CC4Error("cell at 0x%x: unknown flags 0x%x" % (at, flags))
    if pad != bytes(2):
        raise CC4Error("cell at 0x%x: bytes 4-5 are %s, not zero" % (at, pad.hex()))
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

    colour = r.raw(COLOUR_RECORD_LEN) if flags & 4 else None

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
            text = rtf_to_markup(text)
        enumeration = r.string()
        if r.u32() != 0 or r.u8() != 0:
            raise CC4Error("clue at 0x%x: trailer is not zero" % cat)
        clues.append((direction, text, enumeration))

    return dict(flags=flags, letter=letter, stale=stale, colour=colour, clues=clues)


# RTF groups whose text is not part of the clue
RTF_SKIP_GROUPS = ('fonttbl', 'colortbl', 'stylesheet', 'info', 'pict', '*')
RTF_TOKEN = re.compile(r"\\([a-z]+)(-?\d+)? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|[\r\n]+|([^\\{}\r\n]+)")


def rtf_to_markup(rtf):
    r"""Plain text of an RTF clue, with bold and italic runs as xd markup."""
    runs = []            # [text, bold, italic]
    bold = italic = False
    stack = []           # (bold, italic, skipping) at each open group
    skipping = False
    group_start = False  # just after '{', where a destination word may come
    for m in RTF_TOKEN.finditer(rtf):
        word, param, hexbyte, sym, brace, text = m.groups()
        if brace == '{':
            stack.append((bold, italic, skipping))
            group_start = True
            continue
        if brace == '}':
            if stack:
                bold, italic, skipping = stack.pop()
            group_start = False
            continue
        at_start, group_start = group_start, False
        if word or sym == '*':
            name = word or '*'
            if at_start and name in RTF_SKIP_GROUPS:
                skipping = True
            if skipping:
                continue
            on = param != '0'
            if name == 'plain':
                bold = italic = False
            elif name == 'b':
                bold = on
            elif name == 'i':
                italic = on
            elif name in ('par', 'line', 'tab'):
                _add(runs, ' ', bold, italic)
            continue
        if skipping:
            continue
        if hexbyte:
            _add(runs, bytes([int(hexbyte, 16)]).decode('cp1252', 'replace'), bold, italic)
        elif sym:
            _add(runs, {'~': '\xa0', '-': '', '_': '-'}.get(sym, sym), bold, italic)
        elif text:
            _add(runs, text, bold, italic)

    out = []
    for text, b, i in runs:
        lead = text[:len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()):]
        core = text.strip()
        if core and b:
            core = '{*' + core + '*}'
        if core and i:
            core = '{/' + core + '/}'
        out.append(lead + core + trail if core else text)
    return ''.join(out).strip()


def _add(runs, text, bold, italic):
    if runs and runs[-1][1] == bold and runs[-1][2] == italic:
        runs[-1][0] += text
    else:
        runs.append([text, bold, italic])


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
    odd_colours = set(c['colour'].hex() for c in cells if c['colour'] and c['colour'] != NO_COLOUR)
    if odd_colours:
        warn("%s: unseen colour records ignored: %s" % (filename, ", ".join(sorted(odd_colours))))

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
