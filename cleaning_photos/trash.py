"""삭제는 항상 휴지통 폴더로 옮기는 것이고, 비우기를 눌러야만 실제로 지워진다."""

import json
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from .scanner import TRASH_DIR


class TrashError(Exception):
    pass


def _move_all(moves: list[tuple[Path, Path]]) -> None:
    """전부 옮기거나, 실패하면 전부 되돌린다. 기존 파일은 덮어쓰지 않는다."""
    done = []
    try:
        for source, target in moves:
            if target.exists():
                raise TrashError(f"같은 이름의 파일이 이미 있습니다: {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(source, target)
            done.append((source, target))
    except (OSError, TrashError) as exc:
        for source, target in reversed(done):
            shutil.move(target, source)
        raise exc if isinstance(exc, TrashError) else TrashError(str(exc)) from exc


def move_to_trash(con: sqlite3.Connection, photo_id: int, trash_dir: Path | None) -> None:
    row = con.execute("SELECT p.*, l.path AS root FROM photos p JOIN libraries l "
                      "ON l.id = p.library_id WHERE p.id = ? AND p.status = 'active'",
                      (photo_id,)).fetchone()
    if row is None:
        raise TrashError("색인에 없는 사진입니다")
    root = Path(row["root"])
    source = root / row["rel_path"]
    try:
        st = source.stat()
    except OSError as exc:
        raise TrashError(f"파일에 접근할 수 없습니다: {source}") from exc
    if (st.st_size, st.st_mtime_ns) != (row["size"], row["mtime_ns"]):
        raise TrashError(f"색인 후 바뀐 파일입니다. 다시 스캔하세요: {source}")

    # 사진 ID별 폴더를 써서 같은 경로의 파일이 여러 번 버려져도 겹치지 않는다
    base = (trash_dir or root / TRASH_DIR) / str(photo_id)
    files = [row["rel_path"], *json.loads(row["companions"])]
    moves = [(root / f, base / f) for f in files if (root / f).exists()]
    _move_all(moves)
    con.execute("UPDATE photos SET status = 'trashed', kept = 0, trashed_at = ?, trash_moves = ? "
                "WHERE id = ?", (datetime.now().isoformat(timespec="seconds"),
                                 json.dumps([[str(a), str(b)] for a, b in moves]), photo_id))


def _trashed(con: sqlite3.Connection, photo_id: int) -> sqlite3.Row:
    row = con.execute("SELECT * FROM photos WHERE id = ? AND status = 'trashed'",
                      (photo_id,)).fetchone()
    if row is None:
        raise TrashError("휴지통에 없는 사진입니다")
    return row


def _remove_empty_dirs(photo_id: int, trashed: Path) -> None:
    for folder in trashed.parents:
        try:
            folder.rmdir()
        except OSError:
            return
        if folder.name == str(photo_id):
            return


def restore(con: sqlite3.Connection, photo_id: int) -> None:
    row = _trashed(con, photo_id)
    moves = [(Path(b), Path(a)) for a, b in json.loads(row["trash_moves"])]
    _move_all(moves)
    con.execute("DELETE FROM photos WHERE library_id = ? AND rel_path = ? AND status = 'missing'",
                (row["library_id"], row["rel_path"]))
    # 일부러 되살린 사진을 다시 버리라고 추천하지 않는다
    con.execute("UPDATE photos SET status = 'active', kept = 1, trashed_at = NULL, "
                "trash_moves = NULL WHERE id = ?", (photo_id,))
    for trashed, _ in moves:
        _remove_empty_dirs(photo_id, trashed)


def purge(con: sqlite3.Connection, photo_id: int) -> None:
    row = _trashed(con, photo_id)
    for _, trashed in json.loads(row["trash_moves"]):
        try:
            Path(trashed).unlink(missing_ok=True)
        except OSError as exc:
            raise TrashError(str(exc)) from exc
        _remove_empty_dirs(photo_id, Path(trashed))
    con.execute("DELETE FROM photos WHERE id = ?", (photo_id,))
