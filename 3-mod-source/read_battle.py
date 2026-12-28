# -*- coding: utf-8 -*-
"""Prints the content of a .wrrbattle file as JSON:  python read_battle.py <file>"""
from __future__ import print_function
import hashlib
import json
import struct
import sys
import zlib

HEADER = struct.Struct('<4sIII32s')

with open(sys.argv[1], 'rb') as stream:
    data = stream.read()
signature, version, length, packed, digest = HEADER.unpack(data[:HEADER.size])
body = data[HEADER.size:]
if signature != b'WRRB' or len(body) != packed or hashlib.sha256(body).digest() != digest:
    raise SystemExit('This is not a whole battle file.')
text = zlib.decompress(body)
if len(text) != length:
    raise SystemExit('The length does not match.')
print('format version %d' % version)
print(json.dumps(json.loads(text.decode('ascii')), indent=2, sort_keys=True))
