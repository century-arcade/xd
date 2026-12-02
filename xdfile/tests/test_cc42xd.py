# -*- coding: utf-8 -*-
"""Crossword Compiler 4 (.CC4) -> .xd, on a made-up file.

The fixture is written here byte by byte, following the layout in cc42xd's
docstring; no real puzzle is used. The grid:

    C A T      A1 Feline ~ CAT        D1 Taxi ~ CAB
    A # O      A3 Honey maker ~ BEE   D2 Foot digit ~ TOE
    B E E

The block holds a leftover X, the A of row 1 carries a colour record, A3's
clue is RTF with a bold run, and D2's stored length is wrong (4 for TOE).
"""

import struct

import pytest

from xdfile.cc42xd import parse_cc4, read_cc4, rtf_to_markup, CC4Error, NO_COLOUR, SIGNATURE


def u32(n):
    return struct.pack('<I', n)


def pstr(s):
    b = s.encode('cp1252')
    return u32(len(b)) + b


def clue(text, enumeration, rtf=False):
    return bytes([0 if rtf else 1]) + pstr(text) + pstr(enumeration) + u32(0) + b'\x00'


def cell(char, attr=0, across=None, down=None, colour=None):
    flags = (1 if across else 0) | (2 if down else 0) | (4 if colour else 0)
    mask = (2 if across else 0) | (1 if down else 0)
    out = struct.pack('<H', flags) + bytes([ord(char) if isinstance(char, str) else char, attr]) + bytes(2) + bytes([mask])
    if colour:
        out += colour
    if across:
        out += across
    if down:
        out += down
    return out


BOLD_RTF = ('{\r\n{\\colortbl\\red0\\green0\\blue0;}\r\n\\deflang1033\\pard\\plain\\f2\\fs22\\cf0'
            '\\b Honey\\plain\\f2\\fs22\\cf0  maker\r\n\\par }\r\n')


def cc4(cells, width=3, height=3, strings=('', 'Test Title', 'by Ann Example', '\xa9 2001 Example', ''),
        settings=b'\x01\x00\x00\x00' + pstr('Across') + pstr('Down') + u32(2) + u32(0x20000000) * 2):
    return (SIGNATURE + u32(4) + u32(width) + u32(height) + settings
            + b'\x0c\x00\x00\x00' + bytes(8)
            + b''.join(pstr(s) for s in strings)
            + u32(1) + pstr('froman Times New Roman;')
            + b''.join(cells) + bytes(4))


CELLS = [
    cell('C', across=clue('Feline', '3'), down=clue('Taxi', '3')),
    cell('A', colour=NO_COLOUR),
    cell('T', down=clue('Foot digit', '4')),
    cell('A'),
    cell('X', attr=1),
    cell('O'),
    cell('B', across=clue(BOLD_RTF, '3', rtf=True)),
    cell('E'),
    cell('E'),
]


def test_converts():
    xd = parse_cc4(cc4(CELLS), 'test.CC4')
    assert xd.grid == ['CAT', 'A#O', 'BEE']
    assert xd.get_header('Title') == 'Test Title'
    assert xd.get_header('Author') == 'Ann Example'
    assert xd.get_header('Copyright') == '\xa9 2001 Example'
    assert [c for c in xd.clues if c[0][0]] == [
        (('A', 1), 'Feline', 'CAT'),
        (('A', 3), '{*Honey*} maker', 'BEE'),
        (('D', 1), 'Taxi', 'CAB'),
        (('D', 2), 'Foot digit', 'TOE'),
    ]
    assert not xd.notes


def test_read_parts():
    cc = read_cc4(cc4(CELLS))
    assert (cc['width'], cc['height']) == (3, 3)
    assert cc['fonts'] == ['froman Times New Roman;']
    block = cc['cells'][4]
    assert block['letter'] is None and block['stale'] == 'X'
    assert cc['cells'][1]['colour'] == NO_COLOUR


def test_marker_bytes_inside_settings():
    # the strings marker's bytes also occur earlier, where no strings follow
    decoy = b'\x0c\x00\x00\x00' + bytes(8) + u32(0x7fffffff)
    xd = parse_cc4(cc4(CELLS, settings=decoy), 'test.CC4')
    assert xd.grid == ['CAT', 'A#O', 'BEE']


def test_unknown_strings_go_to_notes():
    xd = parse_cc4(cc4(CELLS, strings=('Some notes', 'T', 'A', 'C', '')), 'test.CC4')
    assert xd.notes.strip() == 'Some notes'


def test_not_cc4():
    assert parse_cc4(b'<?xml version="1.0"?><x/>', 'test.CC4') is None


@pytest.mark.parametrize('cells, message', [
    ([cell('A', attr=2)] + CELLS[1:], 'unknown attr'),
    ([cell('a')] + CELLS[1:], 'not a letter'),
    (CELLS + [cell('Z')], 'after the last cell'),
])
def test_bad_files_raise(cells, message):
    with pytest.raises(CC4Error, match=message):
        parse_cc4(cc4(cells), 'test.CC4')


def test_truncated():
    with pytest.raises(CC4Error):
        parse_cc4(cc4(CELLS)[:-30], 'test.CC4')


@pytest.mark.parametrize('rtf, text', [
    ('{\\rtf1{\\fonttbl{\\f0 Arial;}}\\i New Yorker\\i0  cartoonist}', '{/New Yorker/} cartoonist'),
    ('{\\b\\i both} plain', '{/{*both*}/} plain'),
    ('{caf\\\'e9 \\{x\\}}', 'caf\xe9 {x}'),
    ('{\\plain\\i Uno\\plain  plus \\plain\\i dos\\plain \r\n\\par }', '{/Uno/} plus {/dos/}'),
])
def test_rtf_to_markup(rtf, text):
    assert rtf_to_markup(rtf) == text
