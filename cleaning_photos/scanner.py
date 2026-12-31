"""폴더를 재귀적으로 훑어 DB와 맞춘다. 바뀐 파일만 다시 분석한다."""

import json
import os
import threading
import time
from collections import defaultdict, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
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
GLANCE_EXTS = (".jpg", ".jpeg", ".heic", ".heif")
READERS = 8  # 네트워크 드라이브는 응답을 기다리는 시간이 길어 CPU 수보다 많이 동시에 읽는다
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

    folders = [os.fspath(root)]
    while folders:
        folder = folders.pop()
        try:
            with os.scandir(folder) as listing:
                entries = list(listing)
        except OSError:
            unreadable.append(rel(folder))
            continue
        in_folder, inside = [], []
        for entry in entries:
            name = entry.name
            try:
                if entry.is_symlink() or getattr(entry, "is_junction", bool)():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if (name.lower() not in SKIP_DIRS and name != TRASH_DIR
                            and os.path.abspath(entry.path) != trash):
                        inside.append(entry.path)
                    continue
                if name.startswith("._") or os.path.splitext(name)[1].lower() not in wanted:
                    continue
                try:
                    entry.path.encode("utf-8")
                except UnicodeEncodeError:
                    bad_names += 1
                    continue
                st = entry.stat()  # Windows에서는 폴더 목록에 딸려 온 값이라 파일마다 묻지 않는다
            except OSError:
                unreadable.append(rel(entry.path))
                continue
            in_folder.append(FoundFile(rel(entry.path), st.st_size, st.st_mtime_ns))
        found += _pair_companions(in_folder)
        folders += sorted(inside, reverse=True)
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
    elapsed: float = 0  # 지금 단계에 들인 시간(초). 남은 시간을 어림하는 데 쓴다


class Scanner:
    def __init__(self, db: Database, thumbs: Path, workers: int | None = None,
                 trash_dir: Path | None = None):
        self.db = db
        self.thumbs = thumbs
        self.trash_dir = trash_dir
        self.workers = workers or READERS
        # 푸는 중인 이미지는 장당 수십 MB라, 메모리가 작은 NAS를 위해 CPU 수만큼만 동시에 푼다
        self.decoding = threading.BoundedSemaphore(os.cpu_count() or 1)
        self.stopping = threading.Event()
        self.phase_started = 0.0
        self.preview_folders: dict[Path, bool] = {}
        # 스캔이 끝난 뒤 묶음에 든 사진의 원본을 뒤에서 읽는 일. urgent는 화면이 기다리는 사진
        self.closing = threading.Event()
        self.refine_lock = threading.Lock()
        self.queue: deque[int] = deque()
        self.urgent: set[int] = set()
        self.refining: set[int] = set()
        self.refiners = 0
        self.refine_error: str | None = None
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
        self.stopping.clear()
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

    def stop(self) -> None:
        """하던 파일까지만 끝내고 멈춘다. 다시 스캔하면 남은 파일부터 이어진다."""
        self.stopping.set()

    def close(self) -> None:
        self.closing.set()
        self.stop()

    def refine(self, ids: list[int], urgent: bool = False) -> None:
        """원본을 읽어 선명도까지 채울 사진을 정한다. urgent면 맨 앞에 끼우고, 아니면 새로 짠다."""
        with self.refine_lock:
            self.refine_error = None
            if urgent:
                self.urgent = set(ids)
                self.queue = deque(dict.fromkeys([*ids, *self.queue]))
            else:
                self.queue = deque([i for i in self.queue if i in self.urgent] + ids)
            starting = min(self.workers, len(self.queue)) - self.refiners
            self.refiners += max(0, starting)
        for _ in range(starting):
            threading.Thread(target=self._refine_loop, daemon=True).start()

    def refine_left(self) -> dict:
        with self.refine_lock:
            return {"left": len(self.urgent), "error": self.refine_error}

    def _refine_loop(self) -> None:
        while True:
            while self.progress.running and not self.closing.is_set():
                time.sleep(0.2)
            with self.refine_lock:
                photo_id = next((i for i in iter(lambda: self.queue.popleft() if self.queue else None, None)
                                 if i not in self.refining), None)
                if photo_id is None or self.closing.is_set():
                    self.refiners -= 1
                    return
                self.refining.add(photo_id)
            error = None
            try:
                self.refine_one(photo_id)
            except Exception as exc:
                error = str(exc)
            with self.refine_lock:
                self.refining.discard(photo_id)
                self.urgent.discard(photo_id)
                if error:
                    self.refine_error = error
                    self.queue.clear()
                    self.urgent.clear()

    def refine_one(self, photo_id: int) -> None:
        with self.db.connect() as con:
            row = con.execute("SELECT p.*, l.path AS root FROM photos p JOIN libraries l "
                              "ON l.id = p.library_id WHERE p.id = ? AND p.status = 'active' "
                              "AND p.detail = 0", (photo_id,)).fetchone()
        if row is None:
            return
        root = Path(row["root"])
        f = FoundFile(row["rel_path"], row["size"], row["mtime_ns"], json.loads(row["companions"]))
        _, _, result = self._analyze(root, photo_id, f, glance=False)
        if result is None:
            if not root.is_dir():
                raise RuntimeError(f"폴더에 접근할 수 없습니다: {root}. 다시 연결한 뒤 새로고침하세요.")
            # 이 파일만 못 읽는 것이면 기다리지 않게 하고, 다음 스캔에서 다시 해본다
            with self.db.connect() as con:
                con.execute("UPDATE photos SET detail = 1, error = ? WHERE id = ? AND status = 'active'",
                            (f"{media.UNREADABLE}: 파일을 읽지 못했습니다", photo_id))
            return
        self._save([(photo_id, f, result)])

    def status(self) -> dict:
        return asdict(self.progress) | {"elapsed": time.monotonic() - self.phase_started}

    def _phase(self, name: str, total: int) -> None:
        self.phase_started = time.monotonic()
        self.progress.done, self.progress.total, self.progress.phase = 0, total, name

    def _each(self, items, work):
        """여러 파일을 동시에 처리하고 끝나는 대로 돌려준다. 멈추라고 하면 새로 시작하지 않는다."""
        items, running = iter(items), set()
        with ThreadPoolExecutor(self.workers) as pool:
            while True:
                while len(running) < self.workers * 2 and not self.stopping.is_set():
                    item = next(items, None)
                    if item is None:
                        break
                    running.add(pool.submit(work, item))
                if not running:
                    return
                finished, running = wait(running, return_when=FIRST_COMPLETED)
                for future in finished:
                    self.progress.done += 1
                    yield future.result()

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

        self.preview_folders = {}
        todo, moved, missing = self._sync_rows(library_id, found, unreadable)
        self._phase("사진 분석 중", len(todo))
        errors = analyzed = 0
        batch, lost = [], False
        for pid, f, result in self._each(todo, lambda item: self._analyze(root, *item)):
            if result is None:
                # 연결이 끊긴 동안의 사진을 '열 수 없음'으로 굳히지 않고, 다음 스캔에서 다시 읽는다
                unreadable.append(f.rel_path)
                if not lost and not root.is_dir():
                    lost = True
                    self.stopping.set()
                continue
            errors += result.error is not None
            analyzed += 1
            batch.append((pid, f, result))
            if len(batch) >= 50:
                self._save(batch)
                batch = []
        self._save(batch)
        if lost:
            raise RuntimeError(f"폴더 연결이 끊겼습니다: {root}. {analyzed:,}개까지 저장했습니다. "
                               "다시 연결한 뒤 '다시 스캔'을 누르면 이어서 합니다.")

        self._hash_same_size(library_id, root)
        with self.db.connect() as con:
            con.execute("UPDATE libraries SET scanned_at = ? WHERE id = ?",
                        (datetime.now().isoformat(timespec="seconds"), library_id))
            prune_tags(con)
        return {"total": len(found), "analyzed": analyzed, "remaining": len(todo) - analyzed,
                "stopped": self.stopping.is_set(), "moved": moved, "missing": missing,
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
                    # 전에 못 연 사진은 연결 문제였을 수 있으므로 다시 해본다
                    if row["date_source"] == "" or (row["error"] or "").startswith(media.UNREADABLE):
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

    def _analyze(self, root: Path, photo_id: int, f: FoundFile, glance: bool = True):
        self.preview_path(photo_id).unlink(missing_ok=True)
        path, thumb = root / f.rel_path, self.thumb_path(photo_id)
        try:
            if f.kind == "video":
                with path.open("rb") as file:  # ffmpeg의 실패로는 연결이 끊긴 것을 구별할 수 없다
                    file.read(1)
                result = media.analyze_video(path, f.rel_path, f.mtime_ns, thumb)
            else:
                preview = (media.synology_preview(path, f.mtime_ns)
                           if self._has_previews(path.parent) else None)
                result = None
                if glance and preview is None and f.ext in GLANCE_EXTS:
                    result = media.glance_photo(path, f.rel_path, f.mtime_ns, thumb, f.size)
                if result is None:
                    result = media.analyze_photo(path, f.rel_path, f.mtime_ns, thumb, f.size,
                                                 preview, self.decoding)
        except OSError:
            return photo_id, f, None
        if any(c.lower().endswith((".mov", ".mp4")) for c in f.companions):
            result.tags.append("라이브 포토")
        return photo_id, f, result

    def _has_previews(self, folder: Path) -> bool:
        """사진마다 묻지 않도록 폴더에 @eaDir이 있는지를 기억한다."""
        if folder not in self.preview_folders:
            self.preview_folders[folder] = (folder / "@eaDir").is_dir()
        return self.preview_folders[folder]

    def _save(self, batch) -> None:
        with self.db.connect() as con:
            for pid, f, a in batch:
                con.execute(
                    "UPDATE photos SET status = 'active', size = ?, mtime_ns = ?, taken_at = ?, "
                    "date_source = ?, width = ?, height = ?, camera = ?, phash = ?, colors = ?, "
                    "sharpness = ?, exposure = ?, is_screenshot = ?, error = ?, companions = ?, "
                    "sha256 = ?, detail = ? WHERE id = ? AND status != 'trashed'",
                    (f.size, f.mtime_ns, a.taken_at.isoformat(timespec="seconds"), a.date_source,
                     a.width, a.height, a.camera, a.phash, a.colors, a.sharpness, a.exposure,
                     a.is_screenshot, a.error, json.dumps(f.companions), a.sha256,
                     not a.rough, pid))
                con.execute("DELETE FROM photo_tags WHERE photo_id = ? AND source = 'auto'", (pid,))
                for tag in a.tags:
                    add_tag(con, [pid], tag, "auto")

    def _hash_same_size(self, library_id: int, root: Path) -> None:
        with self.db.connect() as con:
            rows = con.execute(
                "SELECT id, rel_path FROM photos p WHERE library_id = ? AND status = 'active' "
                # 대강 본 사진은 촬영일이 같은 사본과 묶여 원본을 읽을 때 해시를 구한다
                "AND sha256 IS NULL AND size > 0 AND NOT (detail = 0 AND date_source = 'exif') "
                "AND EXISTS (SELECT 1 FROM photos q "
                "WHERE q.library_id = p.library_id AND q.size = p.size AND q.id != p.id "
                "AND q.status = 'active')", (library_id,)).fetchall()
        self._phase("중복 파일 확인 중", len(rows))

        def digest(row):
            try:
                return media.sha256_file(root / row["rel_path"]), row["id"]
            except OSError:
                return None

        for result in self._each(rows, digest):
            if result:
                with self.db.connect() as con:
                    con.execute("UPDATE photos SET sha256 = ? WHERE id = ?", result)
