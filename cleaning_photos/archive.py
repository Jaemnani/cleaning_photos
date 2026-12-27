"""여러 파일을 디스크에 임시로 쌓지 않고 ZIP으로 흘려보낸다."""

import zipfile
from collections.abc import Iterable, Iterator
from pathlib import Path

CHUNK = 1 << 20


class _Pipe:
    """ZipFile이 쓴 내용을 모아 두었다가 꺼내 준다. tell이 없어 ZipFile이 스트림으로 다룬다."""

    def __init__(self):
        self.parts: list[bytes] = []

    def write(self, data) -> int:
        self.parts.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        data = b"".join(self.parts)
        self.parts.clear()
        return data


def _unique(name: str, used: set[str]) -> str:
    """다른 폴더의 같은 이름은 번호를 붙인다. 대소문자만 다른 이름은 Windows에서 겹친다."""
    stem, suffix, n, result = Path(name).stem, Path(name).suffix, 1, name
    while result.lower() in used:
        n += 1
        result = f"{stem} ({n}){suffix}"
    used.add(result.lower())
    return result


def stream_zip(paths: Iterable[Path]) -> Iterator[bytes]:
    pipe, used, failed = _Pipe(), set(), []
    # 크기를 미리 적을 수 없는 스트림에서 무압축 항목은 못 여는 프로그램이 있어, 가장 약하게 압축한다
    with zipfile.ZipFile(pipe, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for path in paths:
            try:
                source = path.open("rb")
            except OSError:
                failed.append(str(path))
                continue
            with source:
                info = zipfile.ZipInfo.from_file(path, _unique(path.name, used),
                                                 strict_timestamps=False)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.compress_level = 1
                with archive.open(info, "w") as target:
                    while data := source.read(CHUNK):
                        target.write(data)
                        yield pipe.take()
        if failed:  # 받는 중에는 오류를 알릴 수 없으므로 빠진 파일을 압축 파일 안에 적어 둔다
            archive.writestr(_unique("받지 못한 파일.txt", used), "\n".join(failed))
    yield pipe.take()
