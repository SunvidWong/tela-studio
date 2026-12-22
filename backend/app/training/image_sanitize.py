"""Strip metadata from images served to blind reviewers.

Training/ComfyUI PNGs commonly embed a ``tEXt``/``zTXt``/``iTXt`` prompt and
workflow (including LoRA/candidate names), and JPEGs may carry EXIF/XMP/IPTC
blocks. Serving the original bytes would leak which side is the candidate.
This module rewrites the container without touching pixel data:

* PNG: whitelist critical/rendering chunks
  (``IHDR``/``PLTE``/``IDAT``/``IEND``/``tRNS``); drop everything else and
  trailing bytes.
* JPEG: whitelist marker segments (``SOF0``–``SOF15`` except ``DHT``/``JPG``/
  ``DAC``, plus ``DHT``/``DAC``/``DQT``/``DNL``/``DRI``/``SOS``); drop all
  other length-prefixed markers (every ``APPn`` including EXIF/XMP/ICC/IPTC,
  ``COM``, ``JPGn`` and unknown/reserved markers) anywhere in the stream; copy
  entropy-coded scans verbatim and stop at the first real ``EOI`` so bytes
  appended after the image are never forwarded.
* WebP: whitelist rendering chunks (``VP8 ``/``VP8L``/``VP8X``/``ALPH``);
  drop every other RIFF chunk (``EXIF``/``XMP ``/``ICCP``/unknown), clear the
  corresponding feature bits in ``VP8X``, and copy pixel chunks verbatim.

All functions operate on bytes and raise ``ValueError`` on malformed input; the
caller fails closed rather than serving unsanitized bytes.
"""

from __future__ import annotations

import struct

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_KEEP_CHUNKS = frozenset({b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS"})
JPEG_SOI = b"\xff\xd8"
# SOF0-SOF15 except DHT (C4), JPG (C8) and DAC (CC), plus the tables/markers
# required to decode a JPEG scan.  APPn (E0-EF), COM (FE), JPGn (F5 etc.) and
# any unknown/reserved length-prefixed markers are dropped.
JPEG_KEEP_MARKERS = frozenset(
    {
        0xC0,
        0xC1,
        0xC2,
        0xC3,
        0xC5,
        0xC6,
        0xC7,
        0xC9,
        0xCA,
        0xCB,
        0xCD,
        0xCE,
        0xCF,
        0xC4,  # DHT
        0xCC,  # DAC
        0xDB,  # DQT
        0xDC,  # DNL
        0xDD,  # DRI
        0xDA,  # SOS (handled before this check)
    }
)
WEBP_KEEP_CHUNKS = frozenset({b"VP8 ", b"VP8L", b"VP8X", b"ALPH"})
WEBP_PIXEL_CHUNKS = frozenset({b"VP8 ", b"VP8L"})


def sanitize_png(data: bytes) -> bytes:
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("not a PNG")
    position = len(PNG_SIGNATURE)
    out = bytearray(PNG_SIGNATURE)
    saw_ihdr = False
    saw_iend = False
    while position + 8 <= len(data):
        length = int.from_bytes(data[position : position + 4], "big")
        chunk_type = data[position + 4 : position + 8]
        chunk_end = position + 12 + length
        if length < 0 or chunk_end > len(data):
            raise ValueError("truncated PNG chunk")
        if chunk_type in PNG_KEEP_CHUNKS:
            out.extend(data[position:chunk_end])
        if chunk_type == b"IHDR":
            if saw_ihdr:
                raise ValueError("duplicate PNG IHDR")
            saw_ihdr = True
        elif chunk_type == b"IEND":
            saw_iend = True
            position = chunk_end
            break
        position = chunk_end
    if not saw_ihdr or not saw_iend:
        raise ValueError("incomplete PNG")
    return bytes(out)


def sanitize_jpeg(data: bytes) -> bytes:
    if not data.startswith(JPEG_SOI):
        raise ValueError("not a JPEG")
    out = bytearray(JPEG_SOI)
    position = 2
    while position < len(data):
        if data[position] != 0xFF:
            raise ValueError("invalid JPEG marker")
        while position < len(data) and data[position] == 0xFF:
            position += 1
        if position >= len(data):
            raise ValueError("truncated JPEG marker")
        marker = data[position]
        position += 1
        if marker == 0xD9:
            out.extend(b"\xff\xd9")
            # Trailing bytes after EOI are never copied.
            return bytes(out)
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            out.extend(bytes([0xFF, marker]))
            continue
        if position + 2 > len(data):
            raise ValueError("truncated JPEG segment")
        length = int.from_bytes(data[position : position + 2], "big")
        if length < 2 or position + length > len(data):
            raise ValueError("invalid JPEG segment length")
        segment = data[position : position + length]
        if marker == 0xDA:
            # Start of scan: copy the header, then copy entropy-coded data
            # until the next real marker. Stuffed FF00 and RSTn markers are
            # part of the scan; any other marker (including EOI) exits the
            # scan so the outer loop can handle multi-scan JPEGs and stop at
            # EOI (discarding trailing data).
            out.extend(b"\xff\xda")
            out.extend(segment)
            position += length
            while True:
                ff_index = data.find(b"\xff", position)
                if ff_index < 0:
                    raise ValueError("JPEG scan missing EOI")
                out.extend(data[position:ff_index])
                next_index = ff_index
                while next_index < len(data) and data[next_index] == 0xFF:
                    next_index += 1
                if next_index >= len(data):
                    raise ValueError("truncated JPEG marker")
                next_byte = data[next_index]
                if next_byte == 0x00:
                    out.extend(b"\xff\x00")
                    position = next_index + 1
                    continue
                if 0xD0 <= next_byte <= 0xD7:
                    out.extend(bytes([0xFF, next_byte]))
                    position = next_index + 1
                    continue
                position = ff_index
                break
            continue
        # True marker whitelist: keep only decoding-critical segments and
        # drop APPn/COM/JPGn/unknown/reserved segments.
        if marker in JPEG_KEEP_MARKERS:
            out.extend(bytes([0xFF, marker]))
            out.extend(segment)
        position += length
    raise ValueError("incomplete JPEG")


def sanitize_webp(data: bytes) -> bytes:
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("not a WebP")
    position = 12
    chunks: list[tuple[bytes, bytes]] = []
    while position + 8 <= len(data):
        fourcc = data[position : position + 4]
        size = int.from_bytes(data[position + 4 : position + 8], "little")
        start = position + 8
        end = start + size
        if end > len(data):
            raise ValueError("truncated WebP chunk")
        payload = data[start:end]
        position = end + (size & 1)
        if fourcc not in WEBP_KEEP_CHUNKS:
            continue
        if fourcc == b"VP8X" and len(payload) >= 1:
            # Clear ICC (0x20), EXIF (0x08) and XMP (0x04) feature flags.
            flags = payload[0] & ~0x2C
            payload = bytes([flags]) + payload[1:]
        chunks.append((fourcc, payload))
    if not any(fourcc in WEBP_PIXEL_CHUNKS for fourcc, _ in chunks):
        raise ValueError("WebP has no pixel chunk")
    body = bytearray(b"WEBP")
    for fourcc, payload in chunks:
        body.extend(fourcc)
        body.extend(struct.pack("<I", len(payload)))
        body.extend(payload)
        if len(payload) & 1:
            body.append(0)
    return b"RIFF" + struct.pack("<I", len(body)) + bytes(body)


def sanitize_image_bytes(data: bytes, suffix: str) -> bytes:
    suffix = suffix.lower()
    if suffix == ".png":
        return sanitize_png(data)
    if suffix in (".jpg", ".jpeg"):
        return sanitize_jpeg(data)
    if suffix == ".webp":
        return sanitize_webp(data)
    raise ValueError(f"unsupported image suffix: {suffix}")
