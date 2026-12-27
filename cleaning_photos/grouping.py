"""같은 날 찍힌 비슷한 사진을 묶고, 그중 남길 사진을 추천한다.

DB에 저장된 해시만 쓰므로 민감도를 바꿔도 사진을 다시 읽지 않는다.
"""

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache

import numpy as np

NEAR_SECONDS = 120


@dataclass(frozen=True)
class Threshold:
    near: int    # 2분 이내에 찍은 사진끼리 허용할 해시 차이 (128bit 중)
    far: int     # 같은 날이지만 시간이 떨어져 있거나 시각을 믿을 수 없을 때
    color: int   # 4x4 평균색 차이 (0-255)


SENSITIVITY = {
    "strict": Threshold(near=20, far=8, color=14),
    "normal": Threshold(near=34, far=14, color=22),
    "loose": Threshold(near=44, far=22, color=32),
}
SCREENSHOT_LIMIT = 2  # 채팅·문서 캡처는 내용이 달라도 구도가 같다

UNKNOWN_DAY = "unknown"  # 촬영일을 모르는 사진은 모두 이 하루에 찍은 것처럼 다룬다
MAX_CLUSTER = 5000       # 비교 횟수가 장수의 제곱이라 이보다 많으면 나눠서 비교한다

_COPY_NAME = re.compile(r"\(\d+\)|copy|복사본|사본|_\d$| \d$", re.IGNORECASE)


_CLUSTER_FIELDS = ("phash", "colors", "taken_at", "date_source", "is_screenshot")


@lru_cache(maxsize=20_000)  # 화면이 달마다 묶음을 요청하므로 바뀌지 않은 날은 다시 비교하지 않는다
def _cluster_day(items: tuple[tuple, ...], limit: Threshold) -> list[list[int]]:
    """하루치 사진의 인덱스 묶음. 모든 구성원과 어느 정도 비슷해야 들어갈 수 있어서
    조금씩 다른 사진이 사슬처럼 이어져 하나로 뭉치는 것을 막는다."""
    n = len(items)
    items = [dict(zip(_CLUSTER_FIELDS, values)) for values in items]
    hashes = np.frombuffer(b"".join(r["phash"] for r in items), dtype=np.uint64).reshape(n, 2)
    colors = np.frombuffer(b"".join(r["colors"] for r in items), dtype=np.uint8)
    colors = colors.reshape(n, 48).astype(np.int16)
    times = np.array([datetime.fromisoformat(r["taken_at"]).timestamp() for r in items])
    timed = np.array([r["date_source"] != "mtime" and not r["taken_at"].endswith("T00:00:00")
                      for r in items])
    shots = np.array([bool(r["is_screenshot"]) for r in items])

    labels = np.zeros(n, dtype=np.int64)
    clusters: list[list[int]] = []
    for i in range(n):
        if i:
            distance = np.bitwise_count(hashes[:i] ^ hashes[i]).sum(axis=1).astype(np.int64)
            near = timed[:i] & timed[i] & (np.abs(times[:i] - times[i]) <= NEAR_SECONDS)
            allowed = np.where(near, limit.near, limit.far)
            allowed = np.where(shots[:i] | shots[i], SCREENSHOT_LIMIT, allowed)
            close_color = np.abs(colors[:i] - colors[i]).mean(axis=1) <= limit.color
            ratio = np.where(close_color, distance / allowed, np.inf)
            matches = np.flatnonzero(ratio <= 1)
            for j in matches[np.argsort(ratio[matches], kind="stable")]:
                label = labels[j]
                if ratio[clusters[label]].max() <= 1.4:
                    clusters[label].append(i)
                    labels[i] = label
                    break
            else:
                labels[i] = len(clusters)
                clusters.append([i])
        else:
            clusters.append([0])
    return clusters


def _rank(members: list[sqlite3.Row]) -> list[dict]:
    """좋은 순서로 정렬하고 각 사진의 판단 근거를 붙인다."""
    top_sharp = max((m["sharpness"] or 0) for m in members) or 1
    top_pixels = max((m["width"] or 0) * (m["height"] or 0) for m in members) or 1

    scored = []
    for m in members:
        # 제곱근: 라플라시안 분산은 제곱 단위라 차이가 과장된다
        sharp = ((m["sharpness"] or 0) / top_sharp) ** 0.5
        pixels = (m["width"] or 0) * (m["height"] or 0) / top_pixels
        score = 0.6 * sharp + 0.25 * pixels ** 0.5 + 0.15 * (m["exposure"] or 0)
        stem = m["rel_path"].rsplit("/", 1)[-1].rsplit(".", 1)[0]
        order = (-m["kept"], -round(score, 4), m["date_source"] == "mtime",
                 bool(_COPY_NAME.search(stem)), -len(m["companions"]), -m["size"], m["rel_path"])
        reasons = []
        if sharp < 0.75:
            reasons.append("덜 선명함")
        if pixels < 0.7:
            reasons.append("해상도 낮음")
        if (m["exposure"] or 1) < 0.75:
            reasons.append("노출 손실")
        scored.append((order, m, round(score, 3), reasons))
    scored.sort(key=lambda s: s[0])

    ranked, seen = [], set()
    for _, m, score, reasons in scored:
        duplicate = m["sha256"] is not None and m["sha256"] in seen
        if m["sha256"]:
            seen.add(m["sha256"])
        if duplicate:
            reasons = ["완전히 같은 파일"]
        ranked.append({"row": m, "score": score, "reasons": reasons, "duplicate": duplicate})
    return ranked


def day_of(members: list[sqlite3.Row]) -> str:
    """묶음의 날짜. 파일 수정일은 믿을 수 없으므로 날짜로 치지 않는다."""
    return min((m["taken_at"][:10] for m in members if m["date_source"] != "mtime"),
               default=UNKNOWN_DAY)


def build_groups(con: sqlite3.Connection, library_id: int, sensitivity: str = "normal",
                 keep: int = 1, exact_only: bool = False,
                 newest_first: bool = False) -> list[dict]:
    """정리할 묶음. 촬영일을 모르는 사진은 비슷한 짝이 없어도 한 장짜리 묶음으로 넣어,
    날짜로 찾을 수 없는 사진을 빠짐없이 훑어볼 수 있게 한다."""
    limit = SENSITIVITY[sensitivity]
    rows = con.execute("SELECT * FROM photos WHERE library_id = ? AND status = 'active' "
                       "AND date_source != '' ORDER BY taken_at, id", (library_id,)).fetchall()

    # 완전히 같은 파일은 날짜가 달라도 먼저 하나로 합친다
    nodes: dict[object, list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        nodes[r["sha256"] or r["id"]].append(r)

    by_day, groups = defaultdict(list), []
    for members in nodes.values():
        members.sort(key=lambda m: m["date_source"] == "mtime")  # 날짜를 아는 사본이 대표가 된다
        head = members[0]
        if exact_only or head["phash"] is None:
            groups.append(members)
        else:
            by_day[day_of(members)].append(members)
    for day_nodes in by_day.values():
        for start in range(0, len(day_nodes), MAX_CLUSTER):
            part = day_nodes[start:start + MAX_CLUSTER]
            keys = tuple(tuple(m[0][f] for f in _CLUSTER_FIELDS) for m in part)
            for cluster in _cluster_day(keys, limit):
                groups.append([m for i in cluster for m in part[i]])

    result = []
    for members in groups:
        # 전부 남기기로 확정한 묶음은 새 사진이 섞이기 전까지 다시 묻지 않는다
        if all(m["kept"] for m in members):
            continue
        day = day_of(members)
        if len(members) < 2 and (day != UNKNOWN_DAY or exact_only):
            continue
        ranked = _rank(members)
        survivors = 0
        for item in ranked:
            item["keep"] = bool(item["row"]["kept"]) or (
                not item["duplicate"] and survivors < keep)
            survivors += item["keep"]
            # 즐겨찾기는 덤으로 남긴다. 장수에 넣으면 이미 남기기로 본 다른 사진이 버림으로 바뀐다
            item["keep"] = item["keep"] or bool(item["row"]["favorite"])
        result.append({
            "day": day,
            "exact": len({m["sha256"] or m["id"] for m in members}) == 1,
            "items": ranked,
        })
    result.sort(key=lambda g: (g["day"], g["items"][0]["row"]["taken_at"]), reverse=newest_first)
    result.sort(key=lambda g: g["day"] == UNKNOWN_DAY)  # 어느 순서로 정리하든 맨 뒤
    return result
