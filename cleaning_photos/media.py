"""파일 하나를 읽어 촬영 시각·해시·화질 지표를 뽑는다."""

import hashlib
import io
import json
import re
import shutil
import subprocess
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

import numpy as np
from PIL import ExifTags, Image, ImageOps
from pillow_heif import register_heif_opener

from .peek import peek

register_heif_opener()
Image.MAX_IMAGE_PIXELS = 500_000_000  # 2억 화소 폰 사진까지 허용

# 앞에 있을수록 같은 이름의 파일들 중 대표(짝 파일이 붙는 쪽)가 된다
PHOTO_EXTS = (".heic", ".heif", ".jpg", ".jpeg", ".png", ".webp", ".avif",
              ".gif", ".bmp", ".tif", ".tiff")
RAW_EXTS = (".dng", ".cr2", ".cr3", ".nef", ".arw", ".raf", ".orf", ".rw2")
VIDEO_EXTS = (".mov", ".mp4", ".m4v", ".3gp", ".avi", ".mkv", ".webm")
SIDECAR_EXTS = (".aae", ".xmp")

THUMB_SIZE = 480
ANALYSIS_SIZE = 512
PEEK_MIN = 400 * 1024  # 이보다 작은 파일은 골라 읽는 것이나 다 읽는 것이나 비슷하다
MAX_IN_MEMORY = 100 * 1024 * 1024
UNREADABLE = "이미지를 열 수 없음"


@dataclass
class Analysis:
    taken_at: datetime
    date_source: str
    width: int | None = None
    height: int | None = None
    camera: str | None = None
    phash: bytes | None = None
    colors: bytes | None = None
    sharpness: float | None = None
    exposure: float | None = None
    is_screenshot: bool = False
    error: str | None = None
    sha256: str | None = None
    rough: bool = False  # 작은 미리보기로만 분석해 선명도를 모른다
    tags: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- 촬영 시각

_DATE = r"(?P<y>(?:19|20)\d\d)[-_.]?(?P<m>[01]\d)[-_.]?(?P<d>[0-3]\d)"
_TIME = r"(?P<H>[0-2]\d)[-_.:]?(?P<M>[0-5]\d)[-_.:]?(?P<S>[0-5]\d)"
# IMG_20240102_030405, 20240102_030405, Screenshot_20240102-030405, KakaoTalk_20240102_030405123
_DATETIME_RE = re.compile(rf"(?<!\d){_DATE}[-_ T.]{{0,3}}{_TIME}(?:\d{{3}})?(?!\d)")
# IMG-20240102-WA0001
_DATE_RE = re.compile(rf"(?<!\d){_DATE}(?!\d)")
_EPOCH_MS_RE = re.compile(r"(?<!\d)(1\d{12})(?!\d)")


def _plausible(dt: datetime) -> bool:
    return 1990 <= dt.year and dt <= datetime.now() + timedelta(days=2)


def _utc_to_local(dt: datetime) -> datetime:
    return dt.astimezone().replace(tzinfo=None, microsecond=0)


def date_from_filename(name: str) -> datetime | None:
    for regex in (_DATETIME_RE, _DATE_RE):
        for match in regex.finditer(name):
            parts = match.groupdict()
            try:
                dt = datetime(int(parts["y"]), int(parts["m"]), int(parts["d"]),
                              int(parts.get("H") or 0), int(parts.get("M") or 0),
                              int(parts.get("S") or 0))
            except ValueError:
                continue
            if regex is _DATETIME_RE and name.startswith("PXL_"):
                dt = _utc_to_local(dt.replace(tzinfo=timezone.utc))  # 픽셀은 파일명이 UTC
            if _plausible(dt):
                return dt
    if match := _EPOCH_MS_RE.search(name):
        dt = _utc_to_local(datetime.fromtimestamp(int(match[1]) / 1000, timezone.utc))
        if _plausible(dt):
            return dt
    return None


def _exif_date(exif: Image.Exif, details: dict) -> datetime | None:
    for raw in (details.get(ExifTags.Base.DateTimeOriginal),
                details.get(ExifTags.Base.DateTimeDigitized),
                exif.get(ExifTags.Base.DateTime)):
        try:
            dt = datetime.strptime(str(raw).strip("\0 ")[:19], "%Y:%m:%d %H:%M:%S")
        except ValueError:
            continue
        if _plausible(dt):
            return dt
    return None


def _fallback_date(name: str, mtime_ns: int) -> tuple[datetime, str]:
    if dt := date_from_filename(name):
        return dt, "filename"
    return datetime.fromtimestamp(mtime_ns / 1e9).replace(microsecond=0), "mtime"


# ---------------------------------------------------------------- 자동 태그

_GENERIC_FOLDER = re.compile(
    r"^(dcim|camera( roll)?|photos?( library)?|pictures?|images?|mobilebackup|"
    r"사진|카메라|앨범|albums?|downloads?|다운로드|screenshots?|스크린샷|"
    r"kakaotalk.*|카카오톡.*|\d{3}(apple|andro|media).*|"
    r"iphone.*|ipad.*|galaxy.*|sm-.*|pixel.*|[\d\s._년월일주-]+|.)$",
    re.IGNORECASE,
)
_SCREENSHOT = re.compile(r"screen[ _-]?shot|screen_?capture|스크린샷|화면 ?캡처", re.IGNORECASE)
_KAKAO = re.compile(r"kakaotalk|카카오톡", re.IGNORECASE)


def path_tags(rel_path: str) -> list[str]:
    path = PurePosixPath(rel_path)
    tags = []
    if _KAKAO.search(rel_path):
        tags.append("카카오톡")
    # 사용자가 이름 붙인 폴더("제주 여행")는 그대로 주제가 된다
    if path.parent.name and not _GENERIC_FOLDER.match(path.parent.name):
        tags.append(path.parent.name)
    return tags


# ---------------------------------------------------------------- 분석

def _dhash(gray: Image.Image) -> bytes | None:
    horizontal = np.asarray(gray.resize((9, 8), Image.Resampling.LANCZOS), dtype=np.int16)
    vertical = np.asarray(gray.resize((8, 9), Image.Resampling.LANCZOS), dtype=np.int16)
    if horizontal.std() < 4:
        return None  # 거의 단색이면 해시가 노이즈라 엉뚱한 사진끼리 묶인다
    bits = np.concatenate([(np.diff(horizontal, axis=1) > 0).ravel(),
                           (np.diff(vertical, axis=0) > 0).ravel()])
    return np.packbits(bits).tobytes()


def _sharpness(gray: np.ndarray) -> float:
    """라플라시안 분산. 아웃포커스 배경에 끌려가지 않도록 4x4 구역 중 선명한 쪽만 본다."""
    if min(gray.shape) < 16:
        return 0.0
    lap = (gray[:-2, 1:-1] + gray[2:, 1:-1] + gray[1:-1, :-2] + gray[1:-1, 2:]
           - 4 * gray[1:-1, 1:-1])
    tiles = [t.var() for row in np.array_split(lap, 4) for t in np.array_split(row, 4, axis=1)]
    return float(np.mean(sorted(tiles)[-6:]))


def _exposure(gray: np.ndarray) -> float:
    """1에 가까울수록 날아가거나 뭉개진 영역이 적다."""
    return float(1 - np.mean((gray <= 4) | (gray >= 251)))


def _to_rgb(im: Image.Image) -> Image.Image:
    if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
        rgba = im.convert("RGBA")
        base = Image.new("RGBA", rgba.size, "white")
        return Image.alpha_composite(base, rgba).convert("RGB")
    return im.convert("RGB")


def save_atomic(im: Image.Image, target: Path, quality: int = 82) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    im.save(tmp, "JPEG", quality=quality)
    tmp.replace(target)


def render_jpeg(source: Path, target: Path, size: int) -> None:
    """브라우저가 못 여는 형식(HEIC, TIFF)의 크게 보기용."""
    with Image.open(source) as im:
        im.thumbnail((size, size))
        save_atomic(_to_rgb(ImageOps.exif_transpose(im)), target, 88)


def synology_preview(path: Path, mtime_ns: int) -> Path | None:
    """Synology Photos가 만들어 둔 1280px 미리보기. 원본을 통째로 읽고 푸는 것보다 훨씬 가볍다."""
    preview = path.parent / "@eaDir" / path.name / "SYNOPHOTO_THUMB_XL.jpg"
    try:
        # 사진을 고친 뒤에 다시 만들지 않은 미리보기는 쓰지 않는다
        return preview if preview.stat().st_mtime_ns >= mtime_ns else None
    except OSError:
        return None


def _open_preview(preview, width: int, height: int, orientation: int = 1) -> Image.Image | None:
    """원본과 방향이 다르거나 열리지 않으면 None. width와 height는 회전을 적용한 원본 크기다."""
    try:
        with Image.open(preview) as im:
            im.thumbnail((ANALYSIS_SIZE, ANALYSIS_SIZE))
            small = _to_rgb(ImageOps.exif_transpose(im))
        if turn := _TURNS.get(orientation):
            small = small.transpose(turn)
    except Exception:
        return None
    return small if abs(small.width / small.height / (width / height) - 1) < 0.03 else None


_TURNS = {2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180,
          4: Image.Transpose.FLIP_TOP_BOTTOM, 5: Image.Transpose.TRANSPOSE,
          6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE,
          8: Image.Transpose.ROTATE_90}


def _read_info(im: Image.Image, result: Analysis, rel_path: str) -> int:
    """크기, 촬영일, 기종, 종류 태그를 채우고 EXIF의 회전 값을 돌려준다."""
    width, height = im.size
    exif = im.getexif()
    details = exif.get_ifd(ExifTags.IFD.Exif)
    orientation = exif.get(ExifTags.Base.Orientation, 1)
    if orientation in (5, 6, 7, 8):
        width, height = height, width
    result.width, result.height = width, height
    if dt := _exif_date(exif, details):
        result.taken_at, result.date_source = dt, "exif"
    result.camera = str(exif.get(ExifTags.Base.Model) or "").strip("\0 ") or None
    lens = str(details.get(ExifTags.Base.LensModel) or "").lower()
    comment = details.get(ExifTags.Base.UserComment) or b""
    if isinstance(comment, str):
        comment = comment.encode("utf-8", "ignore")
    result.is_screenshot = bool(_SCREENSHOT.search(rel_path)) or b"Screenshot" in comment
    if result.is_screenshot:
        result.tags.append("스크린샷")
    elif "front" in lens:
        result.tags.append("셀카")
    elif result.camera and max(width, height) >= 2.4 * min(width, height):
        result.tags.append("파노라마")
    return orientation


def _compare_by(small: Image.Image, result: Analysis) -> Image.Image:
    gray = small.convert("L")
    result.phash = _dhash(gray)
    result.colors = np.asarray(small.resize((4, 4), Image.Resampling.BOX)).tobytes()
    return gray


def _save_thumb(small: Image.Image, thumb: Path) -> None:
    small.thumbnail((THUMB_SIZE, THUMB_SIZE))
    try:
        save_atomic(small, thumb)
    except OSError as exc:  # 디스크가 가득 찬 것을 사진을 못 읽은 것으로 넘기면 안 된다
        raise RuntimeError(f"썸네일을 저장할 수 없습니다: {exc}") from exc


def glance_photo(path: Path, rel_path: str, mtime_ns: int, thumb: Path, size: int) -> Analysis | None:
    """파일의 일부만 읽어 분석한다. 쓸 만한 미리보기가 없으면 None.  파일을 읽지 못하면 OSError를 낸다."""
    if size < PEEK_MIN or not (found := peek(path, size)):
        return None
    result = Analysis(*_fallback_date(path.name, mtime_ns), tags=path_tags(rel_path), rough=True)
    try:
        with Image.open(found.header) as im:
            orientation = _read_info(im, result, rel_path)
    except Exception:
        return None
    small = _open_preview(found.preview, result.width, result.height,
                          1 if found.upright else orientation)
    if small is None or max(small.size) < 120:
        return None
    _compare_by(small, result)
    _save_thumb(small, thumb)
    return result


def analyze_photo(path: Path, rel_path: str, mtime_ns: int, thumb: Path, size: int = 0,
                  preview: Path | None = None, decoding=nullcontext()) -> Analysis:
    """decoding은 동시에 푸는 이미지 수를 묶는 세마포어. 파일을 읽지 못하면 OSError를 낸다."""
    taken_at, source = _fallback_date(path.name, mtime_ns)
    result = Analysis(taken_at, source, tags=path_tags(rel_path))
    if path.suffix.lower() in RAW_EXTS:
        result.error = "RAW 단독 파일은 미리보기와 유사도 비교를 지원하지 않습니다"
        return result
    source_file = path
    if preview is None and size <= MAX_IN_MEMORY:
        # 이미지 라이브러리는 64KB씩 나눠 읽어 네트워크 드라이브에서 매우 느리다. 한 번에 읽고,
        # 읽은 김에 해시도 구해 중복 확인 때 다시 읽지 않는다
        data = path.read_bytes()
        result.sha256 = hashlib.sha256(data).hexdigest()
        source_file = io.BytesIO(data)
    try:
        with decoding, Image.open(source_file) as im:
            orientation = _read_info(im, result, rel_path)
            # 180도나 거울 방향은 가로세로 비율로 확인할 수 없으므로 원본을 쓴다
            small = (_open_preview(preview, result.width, result.height)
                     if preview and orientation in (1, 6, 8) else None)
            if small is None:
                im.thumbnail((ANALYSIS_SIZE, ANALYSIS_SIZE))
                small = _to_rgb(ImageOps.exif_transpose(im))
    except Exception as exc:  # 손상 파일 하나가 전체 스캔을 멈추면 안 된다
        result.error = f"{UNREADABLE}: {exc}"[:300]
        return result

    pixels = np.asarray(_compare_by(small, result), dtype=np.float32)
    result.sharpness = _sharpness(pixels)
    result.exposure = _exposure(pixels)
    _save_thumb(small, thumb)
    return result


def analyze_video(path: Path, rel_path: str, mtime_ns: int, thumb: Path) -> Analysis:
    taken_at, source = _fallback_date(path.name, mtime_ns)
    result = Analysis(taken_at, source, tags=[*path_tags(rel_path), "동영상"])
    if ffprobe := shutil.which("ffprobe"):
        try:
            out = subprocess.run(
                [ffprobe, "-v", "error", "-select_streams", "v:0", "-of", "json",
                 "-show_entries", "stream=width,height:format_tags", str(path)],
                capture_output=True, timeout=30, check=True).stdout
            info = json.loads(out)
            stream = (info.get("streams") or [{}])[0]
            result.width, result.height = stream.get("width"), stream.get("height")
            tags = info.get("format", {}).get("tags", {})
            # 애플 태그는 촬영지 현지 시각 + 오프셋, creation_time은 UTC
            if raw := tags.get("com.apple.quicktime.creationdate"):
                dt = datetime.fromisoformat(raw).replace(tzinfo=None, microsecond=0)
            elif raw := tags.get("creation_time"):
                dt = _utc_to_local(datetime.fromisoformat(raw))
            else:
                dt = None
            if dt and _plausible(dt):
                result.taken_at, result.date_source = dt, "video"
        except (subprocess.SubprocessError, OSError, ValueError):
            pass
    if ffmpeg := shutil.which("ffmpeg"):
        thumb.parent.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.run(
                [ffmpeg, "-v", "error", "-y", "-i", str(path), "-frames:v", "1", "-vf",
                 f"scale={THUMB_SIZE}:{THUMB_SIZE}:force_original_aspect_ratio=decrease",
                 str(thumb)],
                capture_output=True, timeout=60, check=True)
        except (subprocess.SubprocessError, OSError):
            pass
    return result


def sha256_file(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()
