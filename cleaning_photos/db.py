"""SQLite 저장소. 원본 파일에는 아무것도 쓰지 않고 색인·태그·검토 상태를 모두 여기에 둔다."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS libraries (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    scanned_at TEXT
);
CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY,
    library_id INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    rel_path TEXT NOT NULL,
    kind TEXT NOT NULL,                     -- photo | video
    status TEXT NOT NULL DEFAULT 'active',  -- active | trashed | missing
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    taken_at TEXT NOT NULL,                 -- 현지 시각, YYYY-MM-DDTHH:MM:SS
    date_source TEXT NOT NULL,              -- exif | filename | video | mtime
    width INTEGER, height INTEGER,
    camera TEXT,
    phash BLOB,                             -- 128bit. 너무 밋밋한 이미지는 NULL
    colors BLOB,                            -- 4x4 RGB
    sharpness REAL, exposure REAL,
    is_screenshot INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT,                            -- 분석할 때 원본을 다 읽었거나, 같은 크기의 파일이 있을 때
    companions TEXT NOT NULL DEFAULT '[]',  -- 라이브 포토 MOV, AAE, RAW 등 상대 경로 JSON
    kept INTEGER NOT NULL DEFAULT 0,        -- 사용자가 남기기로 확정
    favorite INTEGER NOT NULL DEFAULT 0,
    detail INTEGER NOT NULL DEFAULT 1,      -- 0: 작은 미리보기로만 분석해 선명도를 모른다
    trashed_at TEXT,
    trash_moves TEXT,                       -- [[원래 절대경로, 휴지통 절대경로], ...]
    error TEXT
);
-- 휴지통에 있는 사진의 원래 경로에 새 파일이 생길 수 있으므로 살아 있는 행끼리만 유일하면 된다
CREATE UNIQUE INDEX IF NOT EXISTS photos_path ON photos (library_id, rel_path)
    WHERE status != 'trashed';
CREATE INDEX IF NOT EXISTS photos_timeline ON photos (library_id, status, taken_at, id);
CREATE INDEX IF NOT EXISTS photos_size ON photos (library_id, size);
-- 정리를 끝낸 묶음. 묶음 자체는 저장하지 않으므로 진행율은 이 기록과 남은 묶음 수로 계산한다
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY,
    library_id INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    day TEXT NOT NULL,                      -- 묶음에서 가장 이른 촬영일
    kept INTEGER NOT NULL,                  -- 남긴 장수
    reviewed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reviews_library ON reviews (library_id, day);
-- 검토만 하고 아직 적용하지 않은 묶음. 다른 기기에서도 이어서 할 수 있게 여기에 둔다
CREATE TABLE IF NOT EXISTS drafts (
    library_id INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    key TEXT NOT NULL,                      -- 사진 id를 작은 순서로 이은 것
    data TEXT NOT NULL,                     -- {day, exact, items: [{id, version, keep, chosen}]}
    PRIMARY KEY (library_id, key)
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE
);
CREATE TABLE IF NOT EXISTS photo_tags (
    photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    source TEXT NOT NULL,                   -- auto | manual
    PRIMARY KEY (photo_id, tag_id)
);
CREATE INDEX IF NOT EXISTS photo_tags_tag ON photo_tags (tag_id);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(SCHEMA)
            columns = {c["name"] for c in con.execute("PRAGMA table_info(photos)")}
            for name, default in (("favorite", 0), ("detail", 1)):
                if name not in columns:
                    con.execute(f"ALTER TABLE photos ADD COLUMN {name} "
                                f"INTEGER NOT NULL DEFAULT {default}")

    @contextmanager
    def connect(self):
        """블록이 정상 종료되면 커밋, 예외면 롤백."""
        con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        try:
            with con:
                yield con
        finally:
            con.close()


def add_tag(con: sqlite3.Connection, photo_ids, name: str, source: str) -> None:
    con.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (name,))
    tag_id = con.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()[0]
    con.executemany(
        "INSERT OR IGNORE INTO photo_tags (photo_id, tag_id, source) "
        "SELECT id, ?, ? FROM photos WHERE id = ?",
        [(tag_id, source, pid) for pid in photo_ids],
    )


def prune_tags(con: sqlite3.Connection) -> None:
    con.execute("DELETE FROM tags WHERE id NOT IN (SELECT tag_id FROM photo_tags)")
