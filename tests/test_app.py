import io
import os
import sqlite3
import struct
import time
import zipfile
from datetime import datetime

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageFilter

from cleaning_photos import media, peek
from cleaning_photos.__main__ import saved_password
from cleaning_photos.app import create_app
from cleaning_photos.media import date_from_filename, path_tags


def scene(seed, size=(1200, 900)):
    """저주파 구조와 질감이 있는, 시드마다 다른 가짜 풍경."""
    rng = np.random.default_rng(seed)
    base = Image.fromarray(rng.integers(0, 256, (6, 8, 3), dtype=np.uint8)).resize(size, Image.Resampling.BICUBIC)
    noise = Image.fromarray(rng.integers(0, 256, (225, 300, 3), dtype=np.uint8)).resize(size)
    return Image.blend(base, noise, 0.15)


def save(path, im, when=None, **options):
    path.parent.mkdir(parents=True, exist_ok=True)
    if when:
        exif = Image.Exif()
        exif[0x0110] = "iPhone 15"
        exif.get_ifd(0x8769)[0x9003] = when
        options["exif"] = exif
    im.save(path, **options)
    return path


class Client:
    def __init__(self, root, data, **kwargs):
        self.root = root
        self.http = TestClient(create_app(data, **kwargs), base_url="http://localhost",
                               headers={"X-App": "1"})
        self.lib = self.post("libraries", path=str(root))["id"]

    def get(self, path, **params):
        r = self.http.get(f"/api/{path}", params=params)
        assert r.status_code == 200, r.text
        return r.json()

    def post(self, path, /, **body):
        r = self.http.post(f"/api/{path}", json=body)
        assert r.status_code == 200, r.text
        return r.json()

    def scan(self):
        self.post(f"libraries/{self.lib}/scan")
        for _ in range(600):
            status = self.get("scan")
            if not status["running"]:
                return status
            time.sleep(0.02)
        raise AssertionError("scan timeout")

    def photos(self, **params):
        return {p["path"]: p for p in self.get("photos", library_id=self.lib, **params)}

    def groups(self, **params):
        return self.get("groups", library_id=self.lib, **params)


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "photos"
    folder.mkdir()
    return folder


@pytest.fixture
def app(root, tmp_path):
    return Client(root, tmp_path / "data")


def burst(root):
    im = scene(1)
    save(root / "a_sharp.jpg", im, "2024:05:01 10:00:00", quality=92)
    save(root / "b_blur.jpg", im.filter(ImageFilter.GaussianBlur(6)), "2024:05:01 10:00:02", quality=92)
    save(root / "c_other.jpg", scene(2), "2024:05:01 10:00:04", quality=92)


@pytest.mark.parametrize("name, expected", [
    ("IMG_20240102_030405.jpg", datetime(2024, 1, 2, 3, 4, 5)),
    ("20240102_030405.jpg", datetime(2024, 1, 2, 3, 4, 5)),
    ("Screenshot_20240102-030405_Chrome.png", datetime(2024, 1, 2, 3, 4, 5)),
    ("KakaoTalk_20240102_030405123.jpg", datetime(2024, 1, 2, 3, 4, 5)),
    ("IMG-20240102-WA0001.jpg", datetime(2024, 1, 2)),
    ("IMG_1234.HEIC", None),
    ("IMG_20249902.jpg", None),
])
def test_filename_dates(name, expected):
    assert date_from_filename(name) == expected


def test_path_tags():
    assert path_tags("2024/제주 여행/IMG_1.jpg") == ["제주 여행"]
    for generic in ("DCIM/100APPLE/a.jpg", "2024/05/a.jpg", "Camera/a.jpg", "a.jpg"):
        assert path_tags(generic) == []


def test_recommends_sharp_photo_and_trash_roundtrip(app, root):
    burst(root)
    app.scan()
    data = app.groups()
    assert data["total"] == 1
    items = data["groups"][0]["items"]
    assert [(i["path"], i["keep"]) for i in items] == [("a_sharp.jpg", True), ("b_blur.jpg", False)]
    assert "덜 선명함" in items[1]["reasons"]

    result = app.post("groups/resolve", groups=[{"keep": [items[0]["id"]], "trash": [items[1]["id"]]}])
    assert result["errors"] == []
    assert not (root / "b_blur.jpg").exists()
    app.scan()  # 휴지통 폴더는 다시 색인되지 않는다
    assert set(app.photos()) == {"a_sharp.jpg", "c_other.jpg"}
    assert app.groups()["total"] == 0

    trashed = app.get("trash", library_id=app.lib)
    app.post("trash/restore", ids=[trashed[0]["id"]])
    assert (root / "b_blur.jpg").exists()
    assert app.groups()["total"] == 0  # 남기기로 한 사진들은 다시 묻지 않는다
    app.post(f"libraries/{app.lib}/reset-reviews")
    assert app.groups()["total"] == 1


def test_similar_photos_on_different_days_stay_separate(app, root):
    save(root / "a.jpg", scene(1), "2024:05:01 10:00:00", quality=90)
    save(root / "b.jpg", scene(1), "2024:05:02 10:00:00", quality=70)
    app.scan()
    assert app.groups()["total"] == 0


def test_exact_duplicates_across_days_and_apply_all(app, root):
    burst(root)
    copy = root / "backup" / "a_sharp (1).jpg"
    copy.parent.mkdir()
    copy.write_bytes((root / "a_sharp.jpg").read_bytes())
    app.scan()
    exact = app.groups(exact_only=True)
    assert exact["total"] == 1 and exact["groups"][0]["exact"]
    app.post("groups/resolve-all", library_id=app.lib, exact_only=True)
    assert not copy.exists() and (root / "a_sharp.jpg").exists()
    assert app.groups()["total"] == 1  # 유사 사진 검토는 그대로 남는다


def test_apply_all_respects_user_overrides(app, root):
    burst(root)
    app.scan()
    ids = {p: d["id"] for p, d in app.photos().items()}
    app.post("groups/resolve-all", library_id=app.lib,
             override_keep=[ids["b_blur.jpg"]], override_trash=[ids["a_sharp.jpg"]])
    assert (root / "b_blur.jpg").exists() and not (root / "a_sharp.jpg").exists()


def test_undo_returns_group_to_review(app, root):
    burst(root)
    app.scan()
    before = app.groups()
    done = app.post("groups/resolve-all", library_id=app.lib)
    assert app.groups()["total"] == 0
    app.post("groups/undo", restore=done["done"], unkeep=done["newly_kept"],
             reviews=done["reviews"])
    assert app.groups() == before
    assert (root / "b_blur.jpg").exists()


def test_progress_covers_whole_period_and_survives_undo(app, root):
    burst(root)                                                      # 2024-05: 묶음 하나
    for k, name in enumerate("de"):
        save(root / f"{name}.jpg", scene(5), f"2024:08:01 10:00:0{k}", quality=90 - k * 20)
    save(root / "old.jpg", scene(3), "2023:12:31 09:00:00")          # 묶음이 없는 첫 달
    app.scan()

    def progress():
        return app.get("progress", library_id=app.lib)

    def counts():
        return {m["month"]: (m["done"], m["remaining"]) for m in progress()["months"]
                if m["done"] or m["remaining"]}
    months = [m["month"] for m in progress()["months"]]
    assert (months[0], months[-1], len(months)) == ("2023-12", "2024-08", 9)
    assert counts() == {"2024-05": (0, 1), "2024-08": (0, 1)}
    assert [g["day"] for g in app.groups()["groups"]] == ["2024-05-01", "2024-08-01"]

    group = app.groups(month="2024-05")["groups"]
    assert len(group) == 1
    ids = [i["id"] for i in group[0]["items"]]
    done = app.post("groups/resolve", groups=[{"keep": ids, "trash": []}])
    assert counts() == {"2024-05": (1, 0), "2024-08": (0, 1)}
    app.post(f"libraries/{app.lib}/reset-reviews")                   # 모두 남긴 묶음은 다시 남음으로
    assert counts()["2024-05"] == (0, 1)
    done = app.post("groups/resolve", groups=[{"keep": ids[:1], "trash": ids[1:]}])
    app.post("groups/undo", restore=done["done"], unkeep=done["newly_kept"], reviews=done["reviews"])
    assert counts()["2024-05"] == (0, 1)

    app.post("settings", clean_order="desc")
    assert [m["month"] for m in progress()["months"]] == months[::-1]
    assert app.groups()["groups"][0]["day"] == "2024-08-01"


def test_stray_dates_do_not_stretch_the_period(app, root):
    for i in range(60):
        save(root / f"n{i}.jpg", scene(i, (60, 45)), f"2024:{5 + i % 2:02d}:{1 + i % 28:02d} 10:00:00")
    save(root / "reset.jpg", scene(99), "2000:01:01 00:03:00")
    app.scan()
    result = app.get("progress", library_id=app.lib)
    assert [m["month"] for m in result["months"]] == ["2024-05", "2024-06"]
    assert result["strays"] == [{"month": "2000-01", "photos": 1}]

    # 정리할 묶음이 있는 달은 오래됐어도 남기고, 사이의 빈 구간만 뺀다
    save(root / "reset2.jpg", scene(99), "2000:01:01 00:03:01", quality=60)
    app.scan()
    result = app.get("progress", library_id=app.lib)
    assert [m["month"] for m in result["months"]] == ["2000-01", "2024-05", "2024-06"]
    assert result["strays"] == []


def test_uncertain_dates_can_be_listed(app, root):
    save(root / "exif.jpg", scene(1), "2024:05:01 10:00:00")
    save(root / "20240502_100000.jpg", scene(2))
    save(root / "nodate.jpg", scene(3))
    app.scan()
    assert app.get("libraries")[0]["uncertain"] == 1
    query = {"library_id": app.lib, "uncertain": True}
    assert [p["path"] for p in app.get("photos", **query)] == ["nodate.jpg"]
    assert sum(p["count"] for p in app.get("periods", **query)) == 1
    assert len(app.get("photos", library_id=app.lib)) == 3


def test_unknown_dates_are_reviewed_as_one_day(app, root):
    burst(root)                                                      # 날짜를 아는 묶음 하나
    for i, (seed, day) in enumerate([(5, 1), (5, 20), (6, 3)]):      # 수정일이 달라도 서로 비교한다
        path = root / f"copy{i}.jpg"
        save(path, scene(seed), quality=90 - i * 10)
        when = datetime(2025, 3, day).timestamp()
        os.utime(path, (when, when))
    app.scan()

    def unknown():
        return next(m for m in app.get("progress", library_id=app.lib)["months"]
                    if m["month"] == "unknown")
    result = app.get("progress", library_id=app.lib)
    assert [m["month"] for m in result["months"]] == ["2024-05", "unknown"]
    assert [g["day"] for g in app.groups()["groups"]] == ["2024-05-01", "unknown", "unknown"]
    groups = app.groups(month="unknown")["groups"]
    assert sorted(len(g["items"]) for g in groups) == [1, 2]

    single = next(g for g in groups if len(g["items"]) == 1)["items"][0]
    assert single["keep"]
    app.post("groups/resolve-all", library_id=app.lib)               # 짝이 없는 사진은 남아 있다
    assert (unknown()["done"], unknown()["remaining"]) == (1, 1)
    done = app.post("groups/resolve", groups=[{"keep": [single["id"]], "trash": []}])
    assert (unknown()["done"], unknown()["remaining"]) == (2, 0)
    app.post("groups/undo", restore=done["done"], unkeep=done["newly_kept"], reviews=done["reviews"])
    assert (unknown()["done"], unknown()["remaining"]) == (1, 1)
    app.post(f"libraries/{app.lib}/reset-reviews")
    assert (unknown()["done"], unknown()["remaining"]) == (0, 2)     # 남은 두 장이 다시 나온다


def test_favorites_are_kept_and_downloaded(app, root):
    burst(root)
    save(root / "다른 폴더" / "IMG_0001.JPG", scene(9), "2024:07:01 10:00:00")
    save(root / "또" / "img_0001.jpg", scene(10), "2024:07:02 10:00:00")
    app.scan()
    group = app.groups()["groups"][0]["items"]
    kept = [p["id"] for p in group if p["keep"]]
    dropped = next(p for p in group if not p["keep"])
    app.post("favorites", ids=[dropped["id"]], on=True)
    again = app.groups()["groups"][0]["items"]
    assert {p["id"] for p in again if p["keep"]} == {*kept, dropped["id"]}  # 다른 사진의 추천은 그대로
    app.post("groups/resolve-all", library_id=app.lib)
    assert dropped["path"] in app.photos()

    def fetch(path, **params):
        r = app.http.get(f"/api/{path}", params=params)
        return r, r.headers.get("content-disposition", "")
    one, name = fetch("favorites/download", library_id=app.lib)      # 한 장이면 ZIP으로 묶지 않는다
    assert one.content == (root / dropped["path"]).read_bytes() and "attachment" in name

    others = [p["id"] for path, p in app.photos().items() if "/" in path]
    app.post("favorites", ids=others, on=True)
    assert app.get("libraries")[0]["favorites"] == 3
    assert len(app.photos(favorite=True)) == 3
    many, name = fetch("favorites/download", library_id=app.lib)
    archive = zipfile.ZipFile(io.BytesIO(many.content))
    assert archive.testzip() is None and ".zip" in name
    names = archive.namelist()
    assert "IMG_0001.JPG" in names and "img_0001 (2).jpg" in names
    assert archive.read("IMG_0001.JPG") == (root / "다른 폴더" / "IMG_0001.JPG").read_bytes()

    (root / "또" / "img_0001.jpg").unlink()                           # 빠진 파일은 압축 파일 안에 적힌다
    archive = zipfile.ZipFile(io.BytesIO(fetch("favorites/download", library_id=app.lib)[0].content))
    assert "img_0001.jpg" in archive.read("받지 못한 파일.txt").decode()
    may = fetch("favorites/download", library_id=app.lib, bucket="2024-05")[0]
    assert may.content == (root / dropped["path"]).read_bytes()
    app.post("favorites", ids=[dropped["id"], *others], on=False)
    assert fetch("favorites/download", library_id=app.lib)[0].status_code == 404


def test_old_index_gains_favorites(root, tmp_path):
    save(root / "a.jpg", scene(1), "2024:05:01 10:00:00")
    app = Client(root, tmp_path / "old")
    app.scan()
    con = sqlite3.connect(tmp_path / "old" / "index.db")
    con.execute("ALTER TABLE photos DROP COLUMN favorite")
    con.commit()
    con.close()
    assert not Client(root, tmp_path / "old").photos()["a.jpg"]["favorite"]


def test_reviewed_groups_follow_to_another_device(app, root):
    burst(root)
    app.scan()
    group = app.groups()["groups"][0]
    draft = {"day": group["day"], "exact": group["exact"], "items": [
        {"id": p["id"], "version": p["version"], "keep": p["keep"], "chosen": not p["keep"]}
        for p in group["items"]]}
    key = ",".join(map(str, sorted(p["id"] for p in group["items"])))

    def saved():
        return app.get("drafts", library_id=app.lib)
    app.post("drafts", library_id=app.lib, save=[draft])
    found = saved()[0]["items"]
    assert [p["chosen"] for p in found] == [not p["keep"] for p in group["items"]] and found[0]["path"]
    app.post("drafts", library_id=app.lib, remove=[key])
    assert saved() == []

    app.post("drafts", library_id=app.lib, save=[draft])
    app.post("groups/resolve", groups=[{"keep": [p["id"] for p in group["items"]], "trash": []}])
    assert saved() == []                                             # 적용하면 사라진다
    app.post("drafts", library_id=app.lib, save=[draft])
    app.post("trash", ids=[group["items"][0]["id"]])
    assert saved() == []                                             # 그 사이 버린 사진이 있으면 쓰지 않는다
    app.post("drafts", library_id=app.lib, save=[
        {**draft, "items": [{**i, "version": i["version"] + 1} for i in draft["items"][1:]]}])
    assert saved() == []                                             # 번호만 같은 다른 파일이면 쓰지 않는다


def test_phone_password_is_kept(tmp_path):
    first = saved_password(tmp_path / "data")
    assert len(first) == 10 and saved_password(tmp_path / "data") == first


def camera_photo(path, im, when, orientation=1):
    """휴대폰처럼 미리보기를 넣은 사진. orientation이 6이면 센서 방향으로 누워 저장된다."""
    if orientation == 6:
        im = im.transpose(Image.Transpose.ROTATE_90)
    exif = Image.Exif()
    exif[0x0110], exif[0x0112] = "Phone", orientation
    exif.get_ifd(0x8769)[0x9003] = when
    noisy = Image.blend(im.resize((2016, 1512) if im.width > im.height else (1512, 2016)), Image.fromarray(
        np.random.default_rng(1).integers(0, 256, (1512, 2016, 3) if im.width > im.height else (2016, 1512, 3),
                                          dtype=np.uint8)), 0.12)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".heic":
        noisy.save(path, quality=85, exif=exif, thumbnails=[320])
        return path
    small = noisy.copy()
    small.thumbnail((160, 160))
    thumb = io.BytesIO()
    small.save(thumb, "JPEG", quality=80)
    # Pillow는 IFD1을 쓰지 못하므로 TIFF 구조에 직접 붙인다
    tiff = bytearray(exif.tobytes()[6:])
    order = "<" if tiff[:2] == b"II" else ">"
    ifd = struct.unpack_from(order + "I", tiff, 4)[0]
    count = struct.unpack_from(order + "H", tiff, ifd)[0]
    struct.pack_into(order + "I", tiff, ifd + 2 + count * 12, len(tiff))
    start = len(tiff) + 2 + 24 + 4
    tiff += struct.pack(order + "H HHII HHII I", 2, 0x0201, 4, 1, start, 0x0202, 4, 1,
                        len(thumb.getvalue()), 0) + thumb.getvalue()
    noisy.save(path, quality=92, exif=b"Exif\0\0" + bytes(tiff))
    return path


@pytest.mark.parametrize("name", ["a.jpg", "a.heic"])
@pytest.mark.parametrize("orientation", [1, 6])
def test_glance_reads_little_and_agrees_with_full_analysis(tmp_path, monkeypatch, name, orientation):
    path = camera_photo(tmp_path / name, scene(3), "2024:05:01 10:00:00", orientation)
    size = path.stat().st_size
    assert size > media.PEEK_MIN
    count = []
    monkeypatch.setattr(peek, "open", lambda *a, **k: Counted(*a, count=count), raising=False)
    quick = media.glance_photo(path, name, 0, tmp_path / "q.jpg", size)
    assert quick and quick.rough and sum(count) < 256_000 < size
    full = media.analyze_photo(path, name, 0, tmp_path / "f.jpg", size)
    for field in ("taken_at", "date_source", "width", "height", "camera"):
        assert getattr(quick, field) == getattr(full, field)
    bits = np.unpackbits(np.frombuffer(quick.phash, np.uint8) ^ np.frombuffer(full.phash, np.uint8)).sum()
    assert bits <= 8
    with Image.open(tmp_path / "q.jpg") as a, Image.open(tmp_path / "f.jpg") as b:
        assert abs(a.width / a.height - b.width / b.height) < 0.05


class Counted(io.FileIO):
    def __init__(self, path, mode, buffering=0, count=None):
        super().__init__(path, mode)
        self.count = count

    def read(self, n=-1):
        data = super().read(n)
        self.count.append(len(data))
        return data


def test_only_compared_photos_are_read_in_full(app, root):
    when = "2024:05:01 10:00:0"
    camera_photo(root / "a1.jpg", scene(1), when + "0")
    camera_photo(root / "a2.jpg", scene(1).filter(ImageFilter.GaussianBlur(3)), when + "2")
    camera_photo(root / "alone.jpg", scene(2), when + "4")
    app.scan()
    assert all(p["rough"] for p in app.photos().values())
    skipped = app.post("groups/resolve-all", library_id=app.lib)     # 선명도를 모르는 채로 버리지 않는다
    assert skipped["skipped"] == 1 and skipped["done"] == []
    assert app.groups(month="2024-05").get("waiting") == 2
    for _ in range(200):
        status = app.get("refining")
        if not status["left"]:
            break
        time.sleep(0.02)
    assert status["error"] is None
    items = app.groups(month="2024-05")["groups"][0]["items"]
    assert len(items) == 2 and not any(p["rough"] for p in items)
    alone = app.photos()["alone.jpg"]
    assert alone["rough"]                                            # 비교할 것이 없으면 원본을 읽지 않는다
    assert app.http.get(f"/api/photos/{alone['id']}/thumb", params={"sharp": True}).status_code == 200
    assert not app.photos()["alone.jpg"]["rough"]


def test_lost_connection_is_resumed(app, root, monkeypatch):
    for i in range(30):
        save(root / f"{i:02d}.jpg", scene(i, (120, 90)), "2024:05:01 10:00:00")
    read, away = media.Path.read_bytes, root.with_name("away")

    def drop(path):
        if path.name == "10.jpg" and root.exists():
            root.rename(away)                                        # NAS 연결이 끊긴다
        return read(path)
    monkeypatch.setattr(media.Path, "read_bytes", drop)
    status = app.scan()
    assert "끊겼습니다" in status["error"]
    monkeypatch.undo()
    away.rename(root)
    summary = app.scan()["summary"]
    assert 0 < summary["analyzed"] < 30 and summary["errors"] == 0    # 끝낸 사진은 다시 하지 않는다
    assert not any(p["error"] for p in app.photos().values())


def test_scan_can_stop_and_resume(app, root, monkeypatch):
    for i in range(60):
        save(root / f"{i:02d}.jpg", scene(i, (120, 90)), "2024:05:01 10:00:00")
    analyze = media.analyze_photo

    def slow(*args):
        if args[0].name == "05.jpg":
            app.post("scan/stop")
        return analyze(*args)
    monkeypatch.setattr(media, "analyze_photo", slow)
    first = app.scan()["summary"]
    monkeypatch.undo()
    assert first["stopped"] and first["analyzed"] + first["remaining"] == 60 and first["remaining"] > 0
    second = app.scan()["summary"]
    assert not second["stopped"] and second["analyzed"] == first["remaining"]


def test_synology_preview_is_used_only_when_it_matches(tmp_path):
    photo = save(tmp_path / "a.jpg", scene(1), "2024:05:01 10:00:00")
    preview = tmp_path / "@eaDir" / "a.jpg" / "SYNOPHOTO_THUMB_XL.jpg"
    save(preview, scene(1, (1280, 960)))
    mtime = photo.stat().st_mtime_ns

    def analyze(use):
        return media.analyze_photo(photo, "a.jpg", mtime, tmp_path / "t.jpg", 1, use)
    original = analyze(None)
    found = media.synology_preview(photo, mtime)
    light = analyze(found)
    assert found == preview and light.sha256 is None and original.sha256
    assert (light.width, light.height, light.date_source) == (1200, 900, "exif")
    distance = np.unpackbits(np.frombuffer(light.phash, np.uint8) ^ np.frombuffer(original.phash, np.uint8)).sum()
    assert distance <= 4
    save(preview, scene(2, (960, 1280)))                             # 방향이 다르면 원본을 쓴다
    assert analyze(preview).phash == original.phash
    assert media.synology_preview(photo, preview.stat().st_mtime_ns + 1) is None


def test_failed_group_is_not_counted_as_done(app, root):
    burst(root)
    app.scan()
    items = app.groups()["groups"][0]["items"]
    (root / items[1]["path"]).unlink()
    result = app.post("groups/resolve", groups=[{"keep": [items[0]["id"]], "trash": [items[1]["id"]]}])
    assert result["errors"] and result["reviews"] == []


def test_live_photo_moves_as_one_but_real_video_does_not(app, root):
    photo = save(root / "IMG_1.HEIC", scene(1), "2024:05:01 10:00:00", format="HEIF")
    (root / "IMG_1.MOV").write_bytes(b"live")
    (root / "IMG_1.AAE").write_bytes(b"edit")
    other = save(root / "IMG_2.JPG", scene(2), "2024:05:01 11:00:00")
    (root / "IMG_2.MOV").write_bytes(b"another device's video")
    now = photo.stat().st_mtime
    os.utime(root / "IMG_1.MOV", (now, now))
    os.utime(root / "IMG_2.MOV", (now - 86400, now - 86400))
    os.utime(other, (now, now))
    app.scan()
    photos = app.photos()
    assert set(photos) == {"IMG_1.HEIC", "IMG_2.JPG", "IMG_2.MOV"}
    assert photos["IMG_1.HEIC"]["date_source"] == "exif"
    assert "라이브 포토" in photos["IMG_1.HEIC"]["tags"]
    full = app.http.get(f"/api/photos/{photos['IMG_1.HEIC']['id']}/full")
    assert Image.open(io.BytesIO(full.content)).format == "JPEG"

    app.post("trash", ids=[photos["IMG_1.HEIC"]["id"], photos["IMG_2.JPG"]["id"]])
    assert sorted(p.name for p in root.glob("*.*") if p.is_file()) == ["IMG_2.MOV"]
    app.post("trash/restore", ids=[photos["IMG_1.HEIC"]["id"]])
    assert (root / "IMG_1.MOV").read_bytes() == b"live" and (root / "IMG_1.AAE").exists()


def test_skips_synology_folders_and_survives_corrupt_files(app, root):
    save(root / "ok.jpg", scene(1), "2024:05:01 10:00:00")
    save(root / "@eaDir" / "ok.jpg" / "SYNOPHOTO_THUMB_XL.jpg", scene(1))
    save(root / "#recycle" / "old.jpg", scene(1))
    (root / "broken.jpg").write_bytes(b"not an image")
    status = app.scan()
    assert status["error"] is None and status["summary"]["errors"] == 1
    assert set(app.photos()) == {"ok.jpg", "broken.jpg"}


def test_disconnected_drive_keeps_index(app, root):
    burst(root)
    app.scan()
    root.rename(root.with_name("away"))
    assert app.scan()["error"]
    root.mkdir()  # 마운트 지점만 남은 경우
    assert app.scan()["error"]
    assert len(app.photos()) == 3


def test_moved_file_keeps_manual_tags_and_periods(app, root):
    burst(root)
    save(root / "june.jpg", scene(3), "2024:06:12 09:00:00")
    app.scan()
    pid = app.photos()["june.jpg"]["id"]
    app.post("tags/add", ids=[pid], name="가족")
    (root / "moved").mkdir()
    (root / "june.jpg").rename(root / "moved" / "june.jpg")
    app.scan()
    photo = app.photos(tag="가족")["moved/june.jpg"]
    assert photo["id"] == pid

    def buckets(period, **kw):
        return [(b["bucket"], b["count"]) for b in app.get("periods", library_id=app.lib, period=period, **kw)]
    assert buckets("month") == [("2024-06", 1), ("2024-05", 3)]
    assert buckets("week", tag="가족") == [("2024-06-10", 1)]
    assert buckets("day")[1] == ("2024-05-01", 3)


def test_changed_file_is_not_trashed(app, root):
    burst(root)
    app.scan()
    pid = app.photos()["a_sharp.jpg"]["id"]
    save(root / "a_sharp.jpg", scene(9))
    assert app.post("trash", ids=[pid])["errors"]
    assert (root / "a_sharp.jpg").exists()


def test_restore_never_overwrites(app, root):
    burst(root)
    app.scan()
    pid = app.photos()["a_sharp.jpg"]["id"]
    app.post("trash", ids=[pid])
    (root / "a_sharp.jpg").write_bytes(b"new file")
    app.scan()
    assert app.post("trash/restore", ids=[pid])["errors"]
    assert (root / "a_sharp.jpg").read_bytes() == b"new file"
    app.post("trash/purge", ids=[pid])
    assert app.get("trash", library_id=app.lib) == []


def test_request_guards(app, root, tmp_path):
    assert app.http.post("/api/trash", json={"ids": []}, headers={"X-App": ""}).status_code == 403
    assert app.http.get("/api/libraries", headers={"Host": "evil.example"}).status_code == 403
    locked = TestClient(create_app(tmp_path / "d2", password="비밀"), base_url="http://nas.local")
    assert locked.get("/").status_code == 401
    import base64
    token = base64.b64encode("photos:비밀".encode()).decode()
    assert locked.get("/", headers={"Authorization": f"Basic {token}"}).status_code == 200
