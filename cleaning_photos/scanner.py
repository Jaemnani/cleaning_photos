"""폴더를 재귀적으로 훑어 DB와 맞춘다. 바뀐 파일만 다시 분석한다."""

import json
import os
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from . import media
from .db import Database, add_tag, prune_tags

TRASH_DIR = ".cleaning_photos_trash"
# @eaDir: 시놀로지 썸네일/메타데이터, #recycle: DSM 휴지통, #snapshot: 스냅샷
SKIP_DIRS = {"@eadir", "#recycle", "#snapshot", "@tmp", "$recycle.bin",
             "system volume information", "lost+found", "__macosx"}

MAX_LIVE_VIDEO_BYTES = 20 * 1024 * 1024
MAX_PAIR_GAP_NS = 60 * 10**9
PRIMARY_EXTS = media.PHOTO_EXTS + media.RAW_EXTS + media.VIDEO_EXTS


@dataclass
class FoundFile:
    rel_path: str
    size: int
    mtime_ns: int
    companions: list[str] = field(default_factory=list)

    @property
    def ext(self) -> str:
        return os.path.splitext(self.rel_path)[1].lower()

    @property
    def kind(self) -> str:
        return "video" if self.ext in media.VIDEO_EXTS else "photo"


def _pair_companions(files: list[FoundFile]) -> list[FoundFile]:
    """한 폴더 안에서 라이브 포토 영상·RAW·보정 정보를 대표 사진에 붙인다.

    번호가 우연히 겹친 진짜 동영상이 사진과 함께 지워지면 안 되므로,
    영상과 RAW는 수정 시각이 비슷할 때만(영상은 크기도 작을 때만) 짝으로 본다.
    """
    by_stem = defaultdict(list)
    for f in files:
        by_stem[os.path.splitext(f.rel_path)[0].lower()].append(f)

    primaries = []
    for stem, members in by_stem.items():
        members.sort(key=lambda f: PRIMARY_EXTS.index(f.ext) if f.ext in PRIMARY_EXTS else 999)
        head = members[0]
        if head.ext in media.SIDECAR_EXTS:
            # photo.jpg.xmp 형식이면 photo.jpg에 붙이고, 주인 없는 보정 파일은 건드리지 않는다
            owner = next((f for f in files if f.rel_path.lower() == stem), None)
            if owner:
                owner.companions += [m.rel_path for m in members]
            continue
        primaries.append(head)
        head_is_image = head.ext in media.PHOTO_EXTS
        for f in members[1:]:
            near = abs(f.mtime_ns - head.mtime_ns) <= MAX_PAIR_GAP_NS
            if (f.ext in media.SIDECAR_EXTS
                    or (head_is_image and f.ext in media.RAW_EXTS and near)
                    or (head_is_image and f.ext in (".mov", ".mp4") and near
                        and f.size <= MAX_LIVE_VIDEO_BYTES)):
                head.companions.append(f.rel_path)
            else:
                primaries.append(f)
    return primaries


def walk(root: Path, trash_dir: Path | None = None) -> tuple[list[FoundFile], list[str], int]:
    """(파일 목록, 읽지 못한 폴더의 상대 경로, 이름을 처리할 수 없는 파일 수)"""
    found, unreadable, bad_names = [], [], 0
    wanted = set(PRIMARY_EXTS + media.SIDECAR_EXTS)
    trash = os.path.abspath(trash_dir) if trash_dir else None

    def rel(path: str) -> str:
        r = os.path.relpath(path, root).replace(os.sep, "/")
        return "" if r == "." else r

    def on_error(exc: OSError) -> None:
        unreadable.append(rel(exc.filename))

    for folder, dirs, names in os.walk(root, onerror=on_error):
        dirs[:] = [d for d in dirs
                   if d.lower() not in SKIP_DIRS and d != TRASH_DIR
                   and os.path.join(os.path.abspath(folder), d) != trash]
        in_folder = []
        for name in names:
            if name.startswith("._") or os.path.splitext(name)[1].lower() not in wanted:
                continue
            path = os.path.join(folder, name)
            try:
                path.encode("utf-8")
            except UnicodeEncodeError:
                bad_names += 1
                continue
            try:
                if os.path.islink(path):
                    continue
                st = os.stat(path)
            except OSError:
                unreadable.append(rel(path))
                continue
            in_folder.append(FoundFile(rel(path), st.st_size, st.st_mtime_ns))
        found += _pair_companions(in_folder)
    return found, unreadable, bad_names


@dataclass
class Progress:
    running: bool = False
    library_id: int | None = None
    phase: str = ""
    done: int = 0
    total: int = 0
    error: str | None = None
    summary: dict | None = None


class Scanner:
    def __init__(self, db: Database, thumbs: Path, workers: int | None = None,
                 trash_dir: Path | None = None):
        self.db = db
        self.thumbs = thumbs
        self.trash_dir = trash_dir
        self.workers = workers or min(4, os.cpu_count() or 1)
        self.progress = Progress()
        # 스캔과 파일 이동이 겹치면 색인이 어긋나므로 이 락을 함께 쓴다
        self.lock = threading.Lock()

    def thumb_path(self, photo_id: int) -> Path:
        return self.thumbs / f"{photo_id % 256:02x}" / f"{photo_id}.jpg"

    def preview_path(self, photo_id: int) -> Path:
        return self.thumbs / f"{photo_id % 256:02x}" / f"{photo_id}_large.jpg"

    def start(self, library_id: int) -> bool:
        if not self.lock.acquire(blocking=False):
            return False
        self.progress = Progress(running=True, library_id=library_id, phase="파일 찾는 중")
        threading.Thread(target=self._run_locked, args=(library_id,), daemon=True).start()
        return True

    def _run_locked(self, library_id: int) -> None:
        try:
            self.progress.summary = self.scan(library_id)
        except Exception as exc:
            self.progress.error = str(exc)
        finally:
            self.progress.running = False
            self.lock.release()

    def status(self) -> dict:
        return asdict(self.progress)

    def scan(self, library_id: int) -> dict:
        with self.db.connect() as con:
            root = Path(con.execute("SELECT path FROM libraries WHERE id = ?",
                                    (library_id,)).fetchone()["path"])
        if not root.is_dir():
            # NAS 연결이 끊긴 상태를 "전부 삭제됨"으로 오해하지 않는다
            raise RuntimeError(f"폴더에 접근할 수 없습니다: {root}")
        found, unreadable, bad_names = walk(root, self.trash_dir)
        with self.db.connect() as con:
            has_active = con.execute(
                "SELECT 1 FROM photos WHERE library_id = ? AND status = 'active' LIMIT 1",
                (library_id,)).fetchone()
        if has_active and not found:
            raise RuntimeError("폴더가 비어 있습니다. 드라이브나 NAS가 연결되어 있는지 확인하세요. "
                               "기존 색인은 그대로 두었습니다.")

        todo, moved, missing = self._sync_rows(library_id, found, unreadable)
        self.progress.phase, self.progress.total = "사진 분석 중", len(todo)
        errors = 0
        with ThreadPoolExecutor(self.workers) as pool:
            futures = {pool.submit(self._analyze, root, pid, f): (pid, f) for pid, f in todo}
            batch = []
            for future in as_completed(futures):
                pid, f = futures.pop(future)
                result = future.result()
                errors += result.error is not None
                batch.append((pid, f, result))
                self.progress.done += 1
                if len(batch) >= 50:
                    self._save(batch)
                    batch = []
            self._save(batch)

        self.progress.phase = "중복 파일 확인 중"
        self._hash_same_size(library_id, root)
        with self.db.connect() as con:
            con.execute("UPDATE libraries SET scanned_at = ? WHERE id = ?",
                        (datetime.now().isoformat(timespec="seconds"), library_id))
            prune_tags(con)
        return {"total": len(found), "analyzed": len(todo), "moved": moved, "missing": missing,
                "errors": errors, "unreadable": len(unreadable) + bad_names}

    def _sync_rows(self, library_id: int, found: list[FoundFile], unreadable: list[str]):
        by_path = {f.rel_path: f for f in found}
        moved = 0
        with self.db.connect() as con:
            rows = {r["rel_path"]: r for r in con.execute(
                "SELECT * FROM photos WHERE library_id = ? AND status IN ('active', 'missing')",
                (library_id,))}

            def under_unreadable(path: str) -> bool:
                return any(u == "" or path == u or path.startswith(u + "/") for u in unreadable)

            gone = {p: r for p, r in rows.items() if p not in by_path and not under_unreadable(p)}

            # 폴더만 옮긴 사진은 태그와 검토 상태를 이어받는다
            gone_by_identity = defaultdict(list)
            for path, r in gone.items():
                gone_by_identity[(os.path.basename(path), r["size"], r["mtime_ns"])].append(r)
            new_by_identity = defaultdict(list)
            for f in found:
                if f.rel_path not in rows:
                    new_by_identity[(os.path.basename(f.rel_path), f.size, f.mtime_ns)].append(f)
            for key, files in new_by_identity.items():
                old = gone_by_identity.get(key, [])
                if len(files) == len(old) == 1:
                    path, row = files[0].rel_path, old[0]
                    con.execute("UPDATE photos SET rel_path = ? WHERE id = ?", (path, row["id"]))
                    rows[path] = row
                    del gone[row["rel_path"]]
                    moved += 1

            con.executemany("UPDATE photos SET status = 'missing' WHERE id = ?",
                            [(r["id"],) for r in gone.values()])

            todo = []
            for path, f in by_path.items():
                row = rows.get(path)
                if row and row["size"] == f.size and row["mtime_ns"] == f.mtime_ns:
                    con.execute("UPDATE photos SET status = 'active', companions = ? WHERE id = ?",
                                (json.dumps(f.companions), row["id"]))
                    # 분석이 끝나기 전에 중단된 행은 date_source가 비어 있다
                    if row["date_source"] == "":
                        todo.append((row["id"], f))
                    continue
                if row:
                    # 내용이 바뀐 파일은 다시 검토 대상이 된다
                    con.execute("UPDATE photos SET date_source = '', kept = 0 WHERE id = ?",
                                (row["id"],))
                    todo.append((row["id"], f))
                    continue
                pid = con.execute(
                    "INSERT INTO photos (library_id, rel_path, kind, size, mtime_ns, taken_at, "
                    "date_source, companions) VALUES (?, ?, ?, ?, ?, ?, '', ?)",
                    (library_id, path, f.kind, f.size, f.mtime_ns,
                     datetime.fromtimestamp(f.mtime_ns / 1e9).isoformat(timespec="seconds"),
                     json.dumps(f.companions))).lastrowid
                todo.append((pid, f))
        return todo, moved, len(gone)

    def _analyze(self, root: Path, photo_id: int, f: FoundFile) -> media.Analysis:
        self.preview_path(photo_id).unlink(missing_ok=True)
        analyze = media.analyze_video if f.kind == "video" else media.analyze_photo
        result = analyze(root / f.rel_path, f.rel_path, f.mtime_ns, self.thumb_path(photo_id))
        if any(c.lower().endswith((".mov", ".mp4")) for c in f.companions):
            result.tags.append("라이브 포토")
        return result

    def _save(self, batch) -> None:
        with self.db.connect() as con:
            for pid, f, a in batch:
                con.execute(
                    "UPDATE photos SET status = 'active', size = ?, mtime_ns = ?, taken_at = ?, "
                    "date_source = ?, width = ?, height = ?, camera = ?, phash = ?, colors = ?, "
                    "sharpness = ?, exposure = ?, is_screenshot = ?, error = ?, companions = ?, "
                    "sha256 = NULL WHERE id = ?",
                    (f.size, f.mtime_ns, a.taken_at.isoformat(timespec="seconds"), a.date_source,
                     a.width, a.height, a.camera, a.phash, a.colors, a.sharpness, a.exposure,
                     a.is_screenshot, a.error, json.dumps(f.companions), pid))
                con.execute("DELETE FROM photo_tags WHERE photo_id = ? AND source = 'auto'", (pid,))
                for tag in a.tags:
                    add_tag(con, [pid], tag, "auto")

    def _hash_same_size(self, library_id: int, root: Path) -> None:
        with self.db.connect() as con:
            rows = con.execute(
                "SELECT id, rel_path FROM photos p WHERE library_id = ? AND status = 'active' "
                "AND sha256 IS NULL AND size > 0 AND EXISTS (SELECT 1 FROM photos q "
                "WHERE q.library_id = p.library_id AND q.size = p.size AND q.id != p.id "
                "AND q.status = 'active')", (library_id,)).fetchall()
        self.progress.done, self.progress.total = 0, len(rows)
        for row in rows:
            try:
                digest = media.sha256_file(root / row["rel_path"])
            except OSError:
                continue
            finally:
                self.progress.done += 1
            with self.db.connect() as con:
                con.execute("UPDATE photos SET sha256 = ? WHERE id = ?", (digest, row["id"]))
