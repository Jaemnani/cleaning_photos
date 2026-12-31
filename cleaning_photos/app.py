"""HTTP API와 정적 화면."""

import base64
import json
import mimetypes
import os
import secrets
import string
from collections import Counter
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import media, trash
from .archive import stream_zip
from .db import Database, add_tag, prune_tags
from .grouping import UNKNOWN_DAY, build_groups, day_of
from .scanner import Scanner

STATIC = Path(__file__).parent / "static"
LONG_GAP = 12        # 이만큼(개월) 넘게 사진이 없으면 타임라인을 끊는다
GROUP_PAGE = 500     # 날짜를 모르는 묶음은 한 번에 이만큼만 보낸다. 정리하면 다음이 이어진다
STRAY_SHARE = 0.02   # 끊어진 구간의 사진이 전체의 이 비율보다 적으면 날짜가 잘못된 것으로 의심한다
BROWSER_IMAGES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]"}
PERIOD_SQL = {
    "day": "substr(taken_at, 1, 10)",
    "week": "date(taken_at, '-6 days', 'weekday 1')",  # 그 주 월요일
    "month": "substr(taken_at, 1, 7)",
}

Period = Literal["day", "week", "month"]
Sensitivity = Literal["strict", "normal", "loose"]


class LibraryIn(BaseModel):
    path: str


class Ids(BaseModel):
    ids: list[int] = Field(max_length=20000)


class FavoriteIn(Ids):
    on: bool


class TagIn(Ids):
    name: str = Field(min_length=1, max_length=50)


class GroupIn(BaseModel):
    keep: list[int]
    trash: list[int]


class ResolveIn(BaseModel):
    groups: list[GroupIn]


class DraftItem(BaseModel):
    id: int
    version: int
    keep: bool      # 추천
    chosen: bool    # 사용자의 결정


class DraftIn(BaseModel):
    day: str
    exact: bool
    items: list[DraftItem] = Field(min_length=1)


class DraftsIn(BaseModel):
    library_id: int
    save: list[DraftIn] = []
    remove: list[str] = []


class SettingsIn(BaseModel):
    clean_order: Literal["asc", "desc"]


class UndoIn(BaseModel):
    restore: list[int]
    unkeep: list[int]
    reviews: list[int] = []


class ResolveAllIn(BaseModel):
    library_id: int
    sensitivity: Sensitivity = "normal"
    keep: int = Field(1, ge=1, le=10)
    exact_only: bool = False
    # 화면에서 사용자가 추천과 다르게 바꿔 둔 사진
    override_keep: list[int] = []
    override_trash: list[int] = []


def draft_key(ids) -> str:
    return ",".join(map(str, sorted(ids)))


def create_app(data_dir: Path, password: str | None = None,
               trash_dir: Path | None = None) -> FastAPI:
    db = Database(data_dir / "index.db")
    scanner = Scanner(db, data_dir / "thumbs", trash_dir=trash_dir)

    @asynccontextmanager
    async def lifespan(_):
        yield
        scanner.close()  # 프로그램을 끌 때 남은 사진을 다 분석할 때까지 기다리지 않는다

    app = FastAPI(title="Cleaning Photos", lifespan=lifespan)
    app.state.scanner = scanner

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if password:
            expected = "Basic " + base64.b64encode(f"photos:{password}".encode()).decode()
            given = request.headers.get("authorization", "")
            if not secrets.compare_digest(given.encode(), expected.encode()):
                return Response(status_code=401, headers={
                    "WWW-Authenticate": 'Basic realm="Cleaning Photos", charset="UTF-8"'})
        else:
            # 비밀번호가 없으면 DNS 리바인딩으로 외부 사이트가 접근하는 것을 막는다
            host = request.headers.get("host", "")
            if (host.rsplit(":", 1)[0] if not host.endswith("]") else host) not in LOCAL_HOSTS:
                return JSONResponse({"detail": "허용되지 않은 호스트"}, 403)
        # 다른 사이트의 폼·스크립트는 이 헤더를 붙일 수 없다 (CSRF 방지)
        if request.method not in ("GET", "HEAD") and request.headers.get("x-app") != "1":
            return JSONResponse({"detail": "잘못된 요청"}, 403)
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @contextmanager
    def exclusive_guard():
        """스캔 중에는 파일을 옮기지 않는다."""
        if not scanner.lock.acquire(timeout=2):
            raise HTTPException(409, "스캔이 끝난 뒤에 다시 시도하세요")
        try:
            yield
        finally:
            scanner.lock.release()

    def each(ids: list[int], action) -> dict:
        """사진마다 따로 커밋해, 중간에 실패해도 파일과 DB 상태가 어긋나지 않게 한다."""
        done, errors = [], []
        for pid in dict.fromkeys(ids):
            try:
                with db.connect() as con:
                    action(con, pid)
                done.append(pid)
            except trash.TrashError as exc:
                errors.append({"id": pid, "message": str(exc)})
        return {"done": done, "errors": errors}

    def describe(con, rows) -> list[dict]:
        ids = [r["id"] for r in rows]
        tags: dict[int, list[str]] = {i: [] for i in ids}
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            for t in con.execute(
                    f"SELECT photo_id, name FROM photo_tags JOIN tags ON tags.id = tag_id "
                    f"WHERE photo_id IN ({','.join('?' * len(chunk))}) ORDER BY name", chunk):
                tags[t["photo_id"]].append(t["name"])
        return [{
            "id": r["id"], "path": r["rel_path"], "kind": r["kind"], "size": r["size"],
            "taken_at": r["taken_at"], "date_source": r["date_source"], "width": r["width"],
            "height": r["height"], "camera": r["camera"], "error": r["error"],
            "companions": json.loads(r["companions"]), "tags": tags[r["id"]],
            "favorite": bool(r["favorite"]), "rough": not r["detail"],
            "version": r["mtime_ns"] % 10**12,
        } for r in rows]

    # ------------------------------------------------------------ 폴더

    @app.get("/api/browse")
    def browse(path: str = ""):
        if not path and os.name == "nt":
            drives = [f"{c}:\\" for c in string.ascii_uppercase if os.path.exists(f"{c}:\\")]
            return {"path": "", "parent": None, "dirs": [{"name": d, "path": d} for d in drives]}
        folder = Path(path).expanduser() if path else Path.home()
        try:
            folder = folder.resolve()
            dirs = [{"name": e.name, "path": e.path} for e in os.scandir(folder)
                    if e.is_dir() and not e.name.startswith((".", "@", "#", "$"))]
        except OSError as exc:
            raise HTTPException(400, f"폴더를 열 수 없습니다: {folder}") from exc
        dirs.sort(key=lambda d: d["name"].lower())
        parent = str(folder.parent) if folder.parent != folder else ("" if os.name == "nt" else None)
        return {"path": str(folder), "parent": parent, "dirs": dirs}

    @app.get("/api/libraries")
    def libraries():
        with db.connect() as con:
            return [dict(r) for r in con.execute(
                "SELECT l.*, COUNT(p.id) AS photos, COALESCE(SUM(p.size), 0) AS size, "
                "COALESCE(SUM(p.date_source = 'mtime'), 0) AS uncertain, "
                "COALESCE(SUM(p.favorite), 0) AS favorites, "
                "COUNT(p.error) AS errors FROM libraries l LEFT JOIN photos p "
                "ON p.library_id = l.id AND p.status = 'active' GROUP BY l.id ORDER BY l.path")]

    @app.post("/api/libraries")
    def add_library(body: LibraryIn):
        path = Path(body.path).expanduser()
        if not path.is_absolute() or not path.is_dir():
            raise HTTPException(400, "존재하는 폴더의 절대 경로를 입력하세요")
        path = path.resolve()
        with db.connect() as con:
            for row in con.execute("SELECT id, path FROM libraries"):
                other = Path(row["path"])
                if other == path:
                    return {"id": row["id"]}
                if other in path.parents or path in other.parents:
                    raise HTTPException(400, f"이미 등록한 폴더와 겹칩니다: {other}")
            return {"id": con.execute("INSERT INTO libraries (path) VALUES (?)",
                                      (str(path),)).lastrowid}

    @app.delete("/api/libraries/{library_id}")
    def remove_library(library_id: int):
        """색인만 지운다. 사진 파일은 그대로 둔다."""
        with exclusive_guard(), db.connect() as con:
            if con.execute("SELECT 1 FROM photos WHERE library_id = ? AND status = 'trashed'",
                           (library_id,)).fetchone():
                raise HTTPException(400, "휴지통에 사진이 남아 있습니다. 먼저 복원하거나 비우세요")
            ids = [r["id"] for r in con.execute(
                "SELECT id FROM photos WHERE library_id = ?", (library_id,))]
            con.execute("DELETE FROM libraries WHERE id = ?", (library_id,))
            prune_tags(con)
            for pid in ids:
                drop_thumbs(pid)
        return {"ok": True}

    @app.post("/api/libraries/{library_id}/scan")
    def scan(library_id: int):
        with db.connect() as con:
            if not con.execute("SELECT 1 FROM libraries WHERE id = ?", (library_id,)).fetchone():
                raise HTTPException(404, "등록되지 않은 폴더입니다")
        if not scanner.start(library_id):
            raise HTTPException(409, "다른 작업이 진행 중입니다")
        return scanner.status()

    @app.post("/api/scan/stop")
    def stop_scan():
        scanner.stop()
        return {"ok": True}

    @app.get("/api/scan")
    def scan_status():
        return scanner.status()

    # ------------------------------------------------------------ 보기

    def filters(library_id: int, tag: str | None, period: str, bucket: str | None,
                uncertain: bool, favorite: bool):
        where, params = ["library_id = ?", "status = 'active'"], [library_id]
        if tag:
            where.append("id IN (SELECT photo_id FROM photo_tags JOIN tags ON tags.id = tag_id "
                         "WHERE name = ?)")
            params.append(tag)
        if uncertain:  # 촬영일을 몰라 파일 수정일을 쓴 사진
            where.append("date_source = 'mtime'")
        if favorite:
            where.append("favorite = 1")
        if bucket:
            where.append(f"{PERIOD_SQL[period]} = ?")
            params.append(bucket)
        return " AND ".join(where), params

    @app.get("/api/periods")
    def periods(library_id: int, period: Period = "month", tag: str | None = None,
                uncertain: bool = False, favorite: bool = False):
        where, params = filters(library_id, tag, period, None, uncertain, favorite)
        with db.connect() as con:
            return [dict(r) for r in con.execute(
                f"SELECT {PERIOD_SQL[period]} AS bucket, COUNT(*) AS count FROM photos "
                f"WHERE {where} GROUP BY bucket ORDER BY bucket DESC", params)]

    @app.get("/api/photos")
    def photos(library_id: int, period: Period = "month", bucket: str | None = None,
               tag: str | None = None, uncertain: bool = False, favorite: bool = False,
               before: str | None = None, before_id: int = 0, limit: int = Query(200, ge=1, le=1000)):
        where, params = filters(library_id, tag, period, bucket, uncertain, favorite)
        if before:
            where += " AND (taken_at, id) < (?, ?)"
            params += [before, before_id]
        with db.connect() as con:
            rows = con.execute(
                f"SELECT *, {PERIOD_SQL[period]} AS bucket FROM photos WHERE {where} "
                "ORDER BY taken_at DESC, id DESC LIMIT ?", [*params, limit]).fetchall()
            return [{**d, "bucket": r["bucket"]} for d, r in zip(describe(con, rows), rows)]

    def find(photo_id: int):
        with db.connect() as con:
            row = con.execute("SELECT p.*, l.path AS root FROM photos p JOIN libraries l "
                              "ON l.id = p.library_id WHERE p.id = ?", (photo_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "없는 사진입니다")
        path = Path(row["root"]) / row["rel_path"]
        if row["status"] == "trashed":
            path = Path(json.loads(row["trash_moves"])[0][1])
        return path

    @app.get("/api/photos/{photo_id}/thumb")
    def thumb(photo_id: int, sharp: bool = False):
        """sharp면 작은 미리보기로 만든 썸네일을 원본으로 다시 만들어 준다."""
        if sharp:
            try:
                scanner.refine_one(photo_id)
            except RuntimeError as exc:
                raise HTTPException(503, str(exc)) from exc
        path = scanner.thumb_path(photo_id)
        if not path.is_file():
            raise HTTPException(404, "미리보기 없음")
        return FileResponse(path, headers={"Cache-Control": "private, max-age=604800"})

    @app.get("/api/photos/{photo_id}/full")
    def full(photo_id: int):
        path = find(photo_id)
        if not path.is_file():
            raise HTTPException(404, "파일을 찾을 수 없습니다")
        ext = path.suffix.lower()
        if ext in BROWSER_IMAGES or ext in media.VIDEO_EXTS:
            kind = "video/mp4" if ext in (".mov", ".m4v") else mimetypes.guess_type(path.name)[0]
            return FileResponse(path, media_type=kind)
        preview = scanner.preview_path(photo_id)
        if not preview.is_file():
            try:
                media.render_jpeg(path, preview, 2560)
            except Exception as exc:
                raise HTTPException(415, "이 형식은 미리 볼 수 없습니다") from exc
        return FileResponse(preview)

    # ------------------------------------------------------------ 즐겨찾기와 다운로드

    @app.post("/api/favorites")
    def favorite(body: FavoriteIn):
        with db.connect() as con:
            con.executemany("UPDATE photos SET favorite = ? WHERE id = ? AND status = 'active'",
                            [(body.on, pid) for pid in body.ids])
        return {"ok": True}

    @app.get("/api/photos/{photo_id}/download")
    def download(photo_id: int):
        path = find(photo_id)
        if not path.is_file():
            raise HTTPException(404, "파일을 찾을 수 없습니다")
        return FileResponse(path, filename=path.name)

    @app.get("/api/favorites/download")
    def download_favorites(library_id: int, period: Period = "month", bucket: str | None = None):
        """원본 그대로 내려보낸다. 한 장이면 그 파일을, 여러 장이면 ZIP을 보낸다."""
        where, params = filters(library_id, None, period, bucket, False, True)
        with db.connect() as con:
            root = con.execute("SELECT path FROM libraries WHERE id = ?", (library_id,)).fetchone()
            rows = con.execute(f"SELECT id, rel_path FROM photos WHERE {where} "
                               "ORDER BY taken_at, id", params).fetchall()
        if not rows:
            raise HTTPException(404, "즐겨찾기한 사진이 없습니다")
        if len(rows) == 1:
            return download(rows[0]["id"])
        return StreamingResponse(
            stream_zip(Path(root["path"]) / r["rel_path"] for r in rows),
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="favorites-{datetime.now():%Y-%m-%d}.zip"'})

    # ------------------------------------------------------------ 태그

    @app.get("/api/tags")
    def tags(library_id: int):
        with db.connect() as con:
            return [dict(r) for r in con.execute(
                "SELECT t.name, COUNT(*) AS count, MAX(pt.source = 'manual') AS manual "
                "FROM tags t JOIN photo_tags pt ON pt.tag_id = t.id JOIN photos p "
                "ON p.id = pt.photo_id WHERE p.library_id = ? AND p.status = 'active' "
                "GROUP BY t.id ORDER BY count DESC, t.name", (library_id,))]

    @app.post("/api/tags/add")
    def tag_add(body: TagIn):
        name = body.name.strip()
        if not name:
            raise HTTPException(400, "태그 이름을 입력하세요")
        with db.connect() as con:
            add_tag(con, body.ids, name, "manual")
        return {"ok": True}

    @app.post("/api/tags/remove")
    def tag_remove(body: TagIn):
        with db.connect() as con:
            con.executemany("DELETE FROM photo_tags WHERE photo_id = ? AND tag_id = "
                            "(SELECT id FROM tags WHERE name = ?)",
                            [(pid, body.name.strip()) for pid in body.ids])
            prune_tags(con)
        return {"ok": True}

    # ------------------------------------------------------------ 정리

    def clean_order(con) -> str:
        row = con.execute("SELECT value FROM settings WHERE key = 'clean_order'").fetchone()
        return row["value"] if row else "asc"

    @app.post("/api/settings")
    def save_settings(body: SettingsIn):
        with db.connect() as con:
            con.execute("INSERT OR REPLACE INTO settings VALUES ('clean_order', ?)",
                        (body.clean_order,))
        return {"ok": True}

    def rough_ids(found: list[dict]) -> list[int]:
        return [i["row"]["id"] for g in found for i in g["items"] if not i["row"]["detail"]]

    @app.get("/api/refining")
    def refining():
        return scanner.refine_left()

    @app.get("/api/progress")
    def progress(library_id: int, sensitivity: Sensitivity = "normal",
                 keep: int = Query(1, ge=1, le=10), exact_only: bool = False):
        """색인된 모든 사진의 기간을 달로 나눠, 달마다 끝낸 묶음과 남은 묶음을 센다.

        오래 비어 있는 구간은 months에서 빠진다. 카메라 시계가 초기화된 사진처럼 묶음 없이
        몇 장만 동떨어진 달은 전체 기간을 늘려 놓으므로 strays로 따로 알린다."""
        with db.connect() as con:
            order = clean_order(con)
            found = build_groups(con, library_id, sensitivity, keep, exact_only)
            # 정리할 순서대로 묶음에 든 사진의 원본을 뒤에서 읽어 둔다
            upcoming = found if not exact_only else build_groups(con, library_id)
            if order == "desc":
                upcoming = sorted(upcoming, key=lambda g: (g["day"] != UNKNOWN_DAY, g["day"]),
                                  reverse=True)
            done = Counter({r["month"]: r["n"] for r in con.execute(
                "SELECT substr(day, 1, 7) AS month, COUNT(*) AS n FROM reviews "
                "WHERE library_id = ? GROUP BY month", (library_id,))})
            photos = {r["month"]: r["n"] for r in con.execute(
                "SELECT substr(taken_at, 1, 7) AS month, COUNT(*) AS n FROM photos "
                "WHERE library_id = ? AND status = 'active' AND date_source != 'mtime' "
                "GROUP BY month", (library_id,))}
            uncertain = con.execute(
                "SELECT COUNT(*) FROM photos WHERE library_id = ? AND status = 'active' "
                "AND date_source = 'mtime'", (library_id,)).fetchone()[0]
        scanner.refine(rough_ids(upcoming))
        remaining = Counter(g["day"][:7] for g in found)
        spans: list[list[int]] = []  # 달을 0년 1월부터 센 번호로 바꿔, 가까운 달끼리 모은다
        for month in sorted({*photos, *done, *remaining} - {UNKNOWN_DAY}):
            index = int(month[:4]) * 12 + int(month[5:]) - 1
            if spans and index - spans[-1][-1] <= LONG_GAP:
                spans[-1].append(index)
            else:
                spans.append([index])
        months, strays = [], []
        few = sum(photos.values()) * STRAY_SHARE
        for span in spans:
            rows = [{"month": m, "photos": photos.get(m, 0), "remaining": remaining[m],
                     "done": done[m]}
                    for i in range(span[0], span[-1] + 1)
                    for m in [f"{i // 12:04d}-{i % 12 + 1:02d}"]]
            if (any(r["remaining"] or r["done"] for r in rows)
                    or sum(r["photos"] for r in rows) >= few):
                months += rows
            else:
                strays += [{"month": r["month"], "photos": r["photos"]}
                           for r in rows if r["photos"]]
        if order == "desc":
            months.reverse()
        if remaining[UNKNOWN_DAY] or done[UNKNOWN_DAY]:
            months.append({"month": UNKNOWN_DAY, "photos": uncertain,
                           "remaining": remaining[UNKNOWN_DAY], "done": done[UNKNOWN_DAY]})
        drop = [i["row"]["size"] for g in found for i in g["items"] if not i["keep"]]
        return {"order": order, "months": months, "strays": strays,
                "uncertain": uncertain,
                "removable": len(drop), "removable_bytes": sum(drop)}

    @app.get("/api/groups")
    def groups(library_id: int, sensitivity: Sensitivity = "normal",
               keep: int = Query(1, ge=1, le=10), exact_only: bool = False,
               month: str | None = None):
        with db.connect() as con:
            found = build_groups(con, library_id, sensitivity, keep, exact_only,
                                 clean_order(con) == "desc")
            if month:
                found = [g for g in found if g["day"][:7] == month]
                if month == UNKNOWN_DAY:
                    found = found[:GROUP_PAGE]
                # 선명도를 모르면 추천할 수 없으므로, 그 달의 원본을 먼저 읽고 다시 묻게 한다
                if waiting := rough_ids(found):
                    scanner.refine(waiting, urgent=True)
                    return {"total": 0, "groups": [], "waiting": len(waiting)}
            page = []
            for g in found:
                items = [{**d, "keep": i["keep"], "score": i["score"], "reasons": i["reasons"]}
                         for d, i in zip(describe(con, [i["row"] for i in g["items"]]), g["items"])]
                page.append({"day": g["day"], "exact": g["exact"], "items": items})
        return {"total": len(found), "groups": page}

    @app.get("/api/drafts")
    def drafts(library_id: int):
        """검토해 둔 묶음. 그 사이 버리거나 바뀐 사진이 들어 있으면 버리고 다시 검토하게 한다."""
        with db.connect() as con:
            saved = {r["key"]: json.loads(r["data"]) for r in con.execute(
                "SELECT key, data FROM drafts WHERE library_id = ?", (library_id,))}
            if not saved:
                return []
            wanted = {i["id"] for d in saved.values() for i in d["items"]}
            rows = [r for r in con.execute("SELECT * FROM photos WHERE library_id = ? "
                                           "AND status = 'active'", (library_id,))
                    if r["id"] in wanted]
            now = {p["id"]: p for p in describe(con, rows)}
            result = []
            for key, d in saved.items():
                if any(i["id"] not in now or now[i["id"]]["version"] != i["version"]
                       for i in d["items"]):
                    con.execute("DELETE FROM drafts WHERE library_id = ? AND key = ?",
                                (library_id, key))
                    continue
                result.append({**d, "items": [{**now[i["id"]], **i, "reasons": []}
                                              for i in d["items"]]})
        return result

    @app.post("/api/drafts")
    def save_drafts(body: DraftsIn):
        with db.connect() as con:
            con.executemany("DELETE FROM drafts WHERE library_id = ? AND key = ?",
                            [(body.library_id, key) for key in body.remove])
            con.executemany("INSERT OR REPLACE INTO drafts VALUES (?, ?, ?)",
                            [(body.library_id, draft_key(i.id for i in d.items),
                              d.model_dump_json()) for d in body.save])
        return {"ok": True}

    def trash_ids(ids: list[int]) -> dict:
        return each(ids, lambda con, pid: trash.move_to_trash(con, pid, trash_dir))

    def resolve_groups(groups: list[GroupIn], mark_kept: bool = True) -> dict:
        """묶음을 정리하고, 문제없이 끝난 묶음만 완료로 기록한다."""
        with db.connect() as con:
            rows = {r["id"]: r for r in con.execute(
                "SELECT id, taken_at, date_source FROM photos WHERE status = 'active'")}
        result = trash_ids([pid for g in groups for pid in g.trash])
        failed = {e["id"] for e in result["errors"]}
        now = datetime.now().isoformat(timespec="seconds")
        with db.connect() as con:
            result["newly_kept"] = [
                pid for g in groups if mark_kept for pid in g.keep if con.execute(
                    "UPDATE photos SET kept = 1 WHERE id = ? AND status = 'active' AND kept = 0",
                    (pid,)).rowcount]
            con.executemany("DELETE FROM drafts WHERE key = ?",
                            [(draft_key(g.keep + g.trash),) for g in groups])
            result["reviews"] = []
            for g in groups:
                members = [rows[pid] for pid in g.keep + g.trash if pid in rows]
                if members and not failed.intersection(g.trash):
                    result["reviews"].append(con.execute(
                        "INSERT INTO reviews (library_id, day, kept, reviewed_at) "
                        "SELECT library_id, ?, ?, ? FROM photos WHERE id = ?",
                        (day_of(members), len(g.keep), now, (g.keep + g.trash)[0])).lastrowid)
        return result

    @app.post("/api/groups/resolve")
    def resolve(body: ResolveIn):
        if ({pid for g in body.groups for pid in g.keep}
                & {pid for g in body.groups for pid in g.trash}):
            raise HTTPException(400, "같은 사진을 남기면서 버릴 수 없습니다")
        with exclusive_guard():
            return resolve_groups(body.groups)

    @app.post("/api/groups/undo")
    def undo(body: UndoIn):
        """resolve가 돌려준 done과 newly_kept를 받아 검토 전 상태로 되돌린다."""
        with exclusive_guard():
            result = each(body.restore, trash.restore)
            with db.connect() as con:
                con.executemany("UPDATE photos SET kept = 0 WHERE id = ? AND status = 'active'",
                                [(pid,) for pid in result["done"] + body.unkeep])
                con.executemany("DELETE FROM reviews WHERE id = ?", [(i,) for i in body.reviews])
            return result

    @app.post("/api/groups/resolve-all")
    def resolve_all(body: ResolveAllIn):
        with exclusive_guard():
            with db.connect() as con:
                found = build_groups(con, body.library_id, body.sensitivity, body.keep,
                                     body.exact_only)
            overrides = dict.fromkeys(body.override_trash, False)
            overrides |= dict.fromkeys(body.override_keep, True)
            decided, skipped = [], 0
            for g in found:
                if rough_ids([g]):
                    skipped += 1
                    continue
                pick = {True: [], False: []}
                for i in g["items"]:
                    pid = i["row"]["id"]
                    pick[overrides.get(pid, i["keep"])].append(pid)
                # 짝이 없는 사진은 추천할 것이 없으므로, 직접 버리기로 고른 것만 처리한다
                if len(g["items"]) < 2 and not pick[False]:
                    continue
                decided.append(GroupIn(keep=pick[True], trash=pick[False]))
            # 완전 중복만 지울 때는 유사 사진 검토가 남아 있으므로 확정 표시를 하지 않는다
            return resolve_groups(decided, mark_kept=not body.exact_only) | {"skipped": skipped}

    @app.post("/api/libraries/{library_id}/reset-reviews")
    def reset_reviews(library_id: int):
        with db.connect() as con:
            con.execute("UPDATE photos SET kept = 0 WHERE library_id = ?", (library_id,))
            # 다시 '남음'으로 나타날 묶음은 완료에서 뺀다. 날짜를 모르면 한 장만 남아도 나타난다
            con.execute("DELETE FROM reviews WHERE library_id = ? AND kept > (day != ?)",
                        (library_id, UNKNOWN_DAY))
        return {"ok": True}

    # ------------------------------------------------------------ 휴지통

    def drop_thumbs(photo_id: int) -> None:
        scanner.thumb_path(photo_id).unlink(missing_ok=True)
        scanner.preview_path(photo_id).unlink(missing_ok=True)

    def purge_one(con, photo_id: int) -> None:
        trash.purge(con, photo_id)
        drop_thumbs(photo_id)

    @app.get("/api/trash")
    def trash_list(library_id: int):
        with db.connect() as con:
            return describe(con, con.execute(
                "SELECT * FROM photos WHERE library_id = ? AND status = 'trashed' "
                "ORDER BY trashed_at DESC, id DESC", (library_id,)).fetchall())

    @app.post("/api/trash")
    def trash_add(body: Ids):
        with exclusive_guard():
            return trash_ids(body.ids)

    @app.post("/api/trash/restore")
    def trash_restore(body: Ids):
        with exclusive_guard():
            return each(body.ids, trash.restore)

    @app.post("/api/trash/purge")
    def trash_purge(body: Ids):
        with exclusive_guard():
            return each(body.ids, purge_one)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
