"""One well-formed 1x1 RGBA PNG shared by the suites that upload a picture.

The bytes #32 introduced: signature, IHDR, a 13-byte IDAT that inflates to
five bytes (filter byte + four RGBA samples), and IEND, with every chunk
CRC valid. Tests that assert a decoded image in Chromium rely on this;
the earlier hand-written copies had a bad IDAT CRC and mis-framed chunks,
so decoding failed even though byte-level upload checks passed.
"""
from __future__ import annotations

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99\x3d\x1d"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)
