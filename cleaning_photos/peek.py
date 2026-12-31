"""사진 파일을 다 읽지 않고 촬영 정보와 카메라가 넣어 둔 작은 미리보기만 꺼낸다.

네트워크 드라이브의 수만 장을 처음 훑을 때 원본을 모두 내려받지 않기 위한 것이다.
구조가 예상과 다르면 None을 돌려주고, 부르는 쪽이 원본을 다 읽는다."""

import io
import struct
from dataclasses import dataclass
from pathlib import Path

from PIL import ExifTags, Image

HEAD = 128 * 1024
MAX_ITEM = 1024 * 1024


@dataclass
class Peek:
    header: io.BytesIO    # 크기와 EXIF만 읽을 수 있는 껍데기. 풀면 깨진 그림이 나온다
    preview: io.BytesIO
    upright: bool         # 미리보기에 회전이 이미 적용되어 있는지


def peek(path: Path, size: int) -> Peek | None:
    """파일을 읽지 못하면 OSError를 낸다."""
    with open(path, "rb", buffering=0) as file:
        head = file.read(HEAD)
        try:
            if head[:2] == b"\xff\xd8":
                return _jpeg(head)
            if head[4:8] == b"ftyp":
                return _heif(file, head, size)
        except (ValueError, KeyError, struct.error, SyntaxError, Image.UnidentifiedImageError):
            pass
    return None


def _jpeg(head: bytes) -> Peek | None:
    with Image.open(io.BytesIO(head)) as im:
        raw = im.info.get("exif", b"")
        ifd = im.getexif().get_ifd(ExifTags.IFD.IFD1)
    start, length = ifd[0x0201] + 6, ifd[0x0202]  # 6: "Exif\0\0"
    preview = raw[start:start + length]
    if preview[:2] != b"\xff\xd8":
        return None
    return Peek(io.BytesIO(head), io.BytesIO(preview), False)


# ---------------------------------------------------------------- HEIF (ISO/IEC 23008-12)

def _boxes(data: bytes, start: int, end: int):
    while start + 8 <= end:
        length, kind = struct.unpack_from(">I4s", data, start)
        if length < 8 or start + length > end:
            raise ValueError("box")
        yield kind, start + 8, start + length
        start += length


def _locations(data: bytes, at: int) -> dict[int, list[tuple[int, int]]]:
    """iloc: 항목 번호 -> 파일 안의 (위치, 길이)들"""
    version = data[at]
    sizes = struct.unpack_from(">H", data, at + 4)[0]
    offset_size, length_size, base_size, index_size = (sizes >> s & 15 for s in (12, 8, 4, 0))
    at += 6

    def number(n: int) -> int:
        nonlocal at
        at += n
        return int.from_bytes(data[at - n:at], "big")
    wide = 4 if version == 2 else 2
    items = {}
    for _ in range(number(wide)):
        item = number(wide)
        method = number(2) & 15 if version else 0
        number(2)
        base = number(base_size)
        extents = []
        for _ in range(number(2)):
            if version and index_size:
                number(index_size)
            offset = number(offset_size)
            extents.append((base + offset, number(length_size)))
        if method == 0:  # 나머지는 앞부분(meta 상자) 안에 들어 있다
            items[item] = extents
    return items


def _heif(file, head: bytes, size: int) -> Peek | None:
    top = 0
    while True:  # meta 상자를 찾는다
        length, kind = struct.unpack_from(">I4s", head, top)
        if kind == b"meta":
            break
        if length < 8:
            return None
        top += length
    if top + length > len(head):
        return None
    inside = {kind: (start, end) for kind, start, end in _boxes(head, top + 12, top + length)}

    pitm = inside[b"pitm"][0]
    wide = ">H" if head[pitm] == 0 else ">I"
    primary = struct.unpack_from(wide, head, pitm + 4)[0]
    if wide == ">I":
        return None

    iref, iref_end = inside[b"iref"]
    if head[iref] != 0:
        return None
    thumb = None
    for kind, start, _ in _boxes(head, iref + 4, iref_end):
        source, count = struct.unpack_from(">HH", head, start)
        if kind == b"thmb" and primary in struct.unpack_from(f">{count}H", head, start + 4):
            thumb = source, start - 4
    if thumb is None:
        return None

    # 필요한 조각만 제자리에 채운 껍데기 파일을 만든다
    places = _locations(head, inside[b"iloc"][0])
    infe, infe_end = inside[b"iinf"]
    needed = {thumb[0]}
    for kind, start, end in _boxes(head, infe + (6 if head[infe] == 0 else 8), infe_end):
        if kind == b"infe" and head[start] == 2 and head[start + 8:start + 12] == b"Exif":
            needed.add(struct.unpack_from(">H", head, start + 4)[0])
    shell = bytearray(size)
    shell[:len(head)] = head
    for item in needed:
        for offset, length in places[item]:
            if length > MAX_ITEM or offset + length > size:
                return None
            if offset + length > len(head):
                file.seek(offset)
                while length and (part := file.read(length)):
                    shell[offset:offset + len(part)] = part
                    offset, length = offset + len(part), length - len(part)

    # 미리보기를 대표 그림으로 바꿔 적으면 큰 그림을 건드리지 않고 풀 수 있다
    swapped = bytearray(shell)
    struct.pack_into(">H", swapped, pitm + 4, thumb[0])
    swapped[thumb[1]:thumb[1] + 4] = b"skip"
    return Peek(io.BytesIO(shell), io.BytesIO(swapped), True)
