const $ = (selector) => document.querySelector(selector);

/** DOM 생성. 문자열은 항상 텍스트 노드가 되므로 파일명·태그에 HTML이 있어도 안전하다. */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value == null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "class") node.className = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter((c) => c != null && c !== false));
  return node;
}

async function api(path, { method = "GET", body, ...query } = {}) {
  const params = new URLSearchParams(Object.entries(query).filter(([, v]) => v != null && v !== ""));
  const response = await fetch(`/api/${path}${params.size ? `?${params}` : ""}`, {
    method,
    headers: { "X-App": "1", ...(body && { "Content-Type": "application/json" }) },
    body: body && JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(typeof data.detail === "string" ? data.detail : `요청 실패 (${response.status})`);
  }
  return data;
}
const post = (path, body) => api(path, { method: "POST", body: body ?? {} });

const state = {
  libraries: [], library: null, tab: "browse",
  period: "month", bucket: null, tag: null,
  sensitivity: "normal", keep: 1, exactOnly: false,
};
let photos = [];                 // 현재 화면에 보이는 사진 (크게 보기의 이전/다음 순서)
const selected = new Set();
const overrides = new Map();     // 정리 탭에서 추천과 다르게 고른 사진: id -> 남김 여부
let renderToken = 0;             // 늦게 도착한 이전 화면의 응답을 버리기 위한 번호
let scanTimer = null;

// ---------------------------------------------------------------- 표시 도우미

const number = (n) => n.toLocaleString("ko-KR");
function bytes(n) {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1000 && i < units.length - 1) { n /= 1000; i++; }
  return `${n < 10 && i ? n.toFixed(1) : Math.round(n)} ${units[i]}`;
}
const fmtDate = (options) => {
  const f = new Intl.DateTimeFormat("ko-KR", options);
  return (iso) => f.format(new Date(`${iso}T00:00:00`));
};
const longDay = fmtDate({ year: "numeric", month: "long", day: "numeric", weekday: "short" });
const shortDay = fmtDate({ month: "numeric", day: "numeric" });
function bucketLabel(bucket) {
  if (state.period === "month") return `${bucket.slice(0, 4)}년 ${+bucket.slice(5)}월`;
  if (state.period === "day") return longDay(bucket);
  const end = new Date(`${bucket}T12:00:00`);
  end.setDate(end.getDate() + 6);
  return `${bucket.slice(0, 4)}년 ${shortDay(bucket)} ~ ${shortDay(end.toISOString().slice(0, 10))}`;
}
const fileName = (photo) => photo.path.split("/").pop();
const DATE_SOURCE = { exif: "", video: "", filename: " (파일명 기준)", mtime: " (파일 수정 시각 기준)" };

function toast(message) {
  const box = $("#toast");
  box.textContent = message;
  box.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { box.hidden = true; }, 5000);
}
/** 이벤트 핸들러의 실패를 화면에 알린다. */
const guard = (fn) => async (event) => {
  event?.preventDefault?.();
  try { await fn(event); } catch (error) { toast(error.message); }
};
function report(result, verb) {
  const failed = result.errors.length;
  toast(`${number(result.done.length)}장을 ${verb}` +
    (failed ? `. ${number(failed)}장은 실패: ${result.errors[0].message}` : ""));
}

function image(photo) {
  const fallback = () => el("span", { class: "noimg" }, fileName(photo));
  if (photo.error) return fallback();
  const img = el("img", {
    src: `/api/photos/${photo.id}/thumb?v=${photo.version}`, loading: "lazy", alt: fileName(photo),
  });
  img.addEventListener("error", () => img.replaceWith(fallback()));
  return img;
}
function badge(photo) {
  if (photo.kind === "video") return "동영상";
  if (photo.companions.some((c) => /\.(mov|mp4)$/i.test(c))) return "LIVE";
  return null;
}

// ---------------------------------------------------------------- 사진 격자와 선택

let lastPicked = null;
function tile(photo) {
  const box = el("input", {
    type: "checkbox", "aria-label": `${fileName(photo)} 선택`,
    onclick: (event) => {
      const ids = photos.map((p) => p.id);
      const from = ids.indexOf(lastPicked);
      const to = ids.indexOf(photo.id);
      const range = event.shiftKey && from >= 0
        ? ids.slice(Math.min(from, to), Math.max(from, to) + 1) : [photo.id];
      select(range, box.checked);
      lastPicked = photo.id;
    },
  });
  box.checked = selected.has(photo.id);
  const mark = badge(photo);
  return el("div", { class: "tile", "data-id": photo.id },
    el("button", { "aria-label": `${fileName(photo)} 크게 보기`, onclick: () => openViewer(photo) }, image(photo)),
    box, mark && el("span", { class: "badge" }, mark));
}
function select(ids, on) {
  for (const id of ids) on ? selected.add(id) : selected.delete(id);
  for (const node of document.querySelectorAll(".tile")) {
    node.querySelector("input").checked = selected.has(+node.dataset.id);
  }
  renderSelection();
}
function renderSelection() {
  const bar = $("#selection");
  const count = selected.size;
  bar.hidden = !count;
  $("#view").classList.toggle("selecting", count > 0);
  if (!count) return;
  const ids = () => [...selected];
  const label = el("strong", {}, `${number(count)}장 선택`);
  const cancel = el("button", { class: "quiet", onclick: () => select(ids(), false) }, "선택 해제");
  if (state.tab === "trash") {
    bar.replaceChildren(label,
      el("button", { class: "primary", onclick: guard(() => restore(ids())) }, "복원"),
      el("button", { class: "danger", onclick: guard(() => purge(ids())) }, "영구 삭제"), cancel);
    return;
  }
  const input = el("input", { placeholder: "태그 이름", list: "tag-names", maxlength: 50, "aria-label": "태그 이름" });
  const change = (action, verb) => guard(async () => {
    const name = input.value.trim();
    if (!name) return input.focus();
    await post(`tags/${action}`, { ids: ids(), name });
    toast(`${number(count)}장${verb(name)}`);
    selected.clear();
    await render();
  });
  bar.replaceChildren(label,
    el("form", { onsubmit: change("add", (n) => `에 '${n}' 태그를 달았습니다`) },
      input, el("button", { class: "primary" }, "태그 달기")),
    el("button", { onclick: change("remove", (n) => `에서 '${n}' 태그를 뗐습니다`) }, "태그 떼기"),
    el("button", { class: "danger", onclick: guard(async () => {
      report(await post("trash", { ids: ids() }), "휴지통으로 옮겼습니다");
      selected.clear();
      await render();
    }) }, "휴지통으로"), cancel);
}

// ---------------------------------------------------------------- 둘러보기

async function renderBrowse(view, token) {
  const library_id = state.library;
  const [periods, tags] = await Promise.all([
    api("periods", { library_id, period: state.period, tag: state.tag }),
    api("tags", { library_id }),
  ]);
  if (token !== renderToken) return;

  const go = (change) => () => { Object.assign(state, change); selected.clear(); render(); };
  const item = (label, count, current, change) => el("button",
    { class: "item", "aria-current": current && "true", onclick: go(change), title: label },
    el("span", {}, label), el("span", {}, number(count)));
  const total = periods.reduce((sum, p) => sum + p.count, 0);
  const side = el("aside", { class: "side" },
    el("h3", {}, "주제"),
    item("모든 주제", state.libraries.find((l) => l.id === library_id).photos, !state.tag, { tag: null, bucket: null }),
    tags.map((t) => item(t.name, t.count, state.tag === t.name, { tag: t.name, bucket: null })),
    el("h3", {}, "기간"),
    el("div", { class: "segmented" }, [["day", "일"], ["week", "주"], ["month", "월"]].map(([value, label]) =>
      el("button", { "aria-pressed": String(state.period === value), onclick: go({ period: value, bucket: null }) }, label))),
    item("전체 기간", total, !state.bucket, { bucket: null }),
    periods.map((p) => item(bucketLabel(p.bucket), p.count, state.bucket === p.bucket, { bucket: p.bucket })));
  const content = el("section");
  const sentinel = el("div", { style: "height:1px" });
  view.replaceChildren(el("div", { class: "browse" }, side, el("div", {}, content, sentinel)),
    el("datalist", { id: "tag-names" }, tags.map((t) => el("option", { value: t.name }))));

  photos = [];
  if (!periods.length) {
    content.append(el("p", { class: "muted" }, "표시할 사진이 없습니다. 폴더에 사진을 추가했다면 다시 스캔하세요."));
    return;
  }
  const counts = new Map(periods.map((p) => [p.bucket, p.count]));
  let grid = null, current = null, loading = false, finished = false;
  async function more() {
    if (loading || finished) return;
    loading = true;
    try {
      const last = photos.at(-1);
      const page = await api("photos", {
        library_id, period: state.period, bucket: state.bucket, tag: state.tag,
        before: last?.taken_at, before_id: last?.id, limit: 200,
      });
      if (token !== renderToken) { finished = true; return; }
      finished = page.length < 200;
      for (const photo of page) {
        if (photo.bucket !== current) {
          const bucket = current = photo.bucket;
          grid = el("div", { class: "grid" });
          content.append(el("div", { class: "section-head" }, el("h2", {}, bucketLabel(bucket)),
            el("span", { class: "muted" }, `${number(counts.get(bucket) ?? 0)}장`),
            el("button", { class: "quiet", onclick: guard(() => selectBucket(bucket)) }, "모두 선택")), grid);
        }
        photos.push(photo);
        grid.append(tile(photo));
      }
    } finally { loading = false; }
  }
  /** 아직 화면에 불러오지 않은 사진까지 그 기간 전체를 선택한다. */
  async function selectBucket(bucket) {
    const ids = [];
    let last = null;
    for (;;) {
      const page = await api("photos", { library_id, period: state.period, bucket, tag: state.tag,
        before: last?.taken_at, before_id: last?.id, limit: 1000 });
      ids.push(...page.map((p) => p.id));
      last = page.at(-1);
      if (page.length < 1000) break;
    }
    if (token === renderToken) select(ids, true);
  }
  await more();
  const observer = new IntersectionObserver(guard(async () => {
    if (token !== renderToken) return observer.disconnect();
    // 한 페이지로 화면이 안 차면 교차 상태가 바뀌지 않으므로 직접 이어서 불러온다
    while (!finished && !loading && sentinel.getBoundingClientRect().top < innerHeight + 800) await more();
  }), { rootMargin: "800px" });
  observer.observe(sentinel);
}

// ---------------------------------------------------------------- 정리
// 왼쪽은 날짜별 묶음 목록, 오른쪽은 고정된 큰 사진과 그 아래로 스크롤되는 묶음 줄(feed)이다.
// 지금 고른 묶음은 항상 feed의 맨 위에, 고른 사진은 그 줄의 가운데에 붙는다.

const undoStack = [];            // { token, groups, restore, unkeep }
let clean = null;                // 지금 떠 있는 정리 화면

const dropCount = (groups) => groups.reduce((n, g) => n + [...g.keeps.values()].filter((k) => !k).length, 0);

async function renderClean(view, token) {
  const query = { library_id: state.library, sensitivity: state.sensitivity, keep: state.keep, exact_only: state.exactOnly };
  const first = await api("groups", { ...query, limit: 60 });
  if (token !== renderToken) return;
  const c = clean = {
    token, query, groups: [], days: new Map(), current: null, busy: false,
    total: first.total, removable: first.removable, bytes: first.removable_bytes,
    waiting: [], finished: false,
    summary: el("span"), list: el("div", { class: "list" }), detail: el("section", { class: "detail", tabindex: -1, "aria-label": "크게 비교" }),
    head: el("div", { class: "detail-head" }), stage: el("div", { class: "stage" }),
    caption: el("div", { class: "muted caption" }), actions: el("div", { class: "actions" }),
    feed: el("div", { class: "feed" }),
    undo: el("button", { onclick: guard(undo), title: "Z" }, "되돌리기"),
  };
  const option = (value, label, now) => el("option", { value, selected: String(now) === String(value) }, label);
  const change = (key, read) => (event) => { state[key] = read(event.target); overrides.clear(); render(); };
  const exact = el("input", { type: "checkbox", onchange: change("exactOnly", (t) => t.checked) });
  exact.checked = state.exactOnly;
  view.replaceChildren(
    el("div", { class: "bar" }, c.summary, el("span", { class: "push" }), c.undo,
      el("details", { class: "settings" }, el("summary", {}, "설정"), el("div", {},
        el("label", {}, "비슷함 기준", el("select", { onchange: change("sensitivity", (t) => t.value) },
          option("strict", "엄격 (거의 같은 사진만)", state.sensitivity), option("normal", "보통", state.sensitivity),
          option("loose", "느슨 (많이 묶기)", state.sensitivity))),
        el("label", {}, "묶음마다 남길 장수", el("select", { onchange: change("keep", (t) => +t.value) },
          [1, 2, 3, 5].map((n) => option(n, `${n}장`, state.keep)))),
        el("label", { class: "check" }, exact, " 완전히 같은 파일만"),
        el("button", { onclick: guard(async () => {
          await post(`libraries/${state.library}/reset-reviews`);
          await render();
        }) }, "검토한 묶음 다시 보기"),
        el("p", { class: "muted" }, "단축키: ← → 사진, ↑ ↓ 묶음, Space 남김/버림, Enter 결정, Z 되돌리기"))),
      c.total > 0 && el("button", { onclick: guard(applyAll) }, "추천대로 모두 정리")),
    c.total ? el("div", { class: "clean" }, c.list, c.detail)
      : el("p", { class: "empty" }, "정리할 비슷한 사진이 없습니다."));
  paintSummary();
  if (!c.total) return;

  const sentinel = el("div", { style: "height:1px" });
  c.list.append(sentinel);
  c.feed.append(el("div", { class: "feed-end" }));  // 마지막 묶음도 맨 위까지 올라올 수 있게 하는 여백
  c.detail.append(c.head, c.stage, c.caption, c.actions, c.feed);
  followFeed(c);
  accept(first);
  await loadGroups(false);
  if (clean !== c || token !== renderToken) return;
  focusGroup(c.groups[0]);
  c.detail.focus();  // 방금 누른 버튼에 포커스가 남으면 Space, Enter가 그 버튼을 다시 누른다
  const observer = new IntersectionObserver(guard(async () => {
    // 좁은 화면에서는 목록이 숨겨져 있고, 이때는 focusGroup이 이어서 불러온다
    while (clean === c && !c.finished && c.list.offsetParent && sentinel.getBoundingClientRect().top < innerHeight + 600) await loadGroups();
    if (clean !== c || c.finished) observer.disconnect();
  }), { root: c.list, rootMargin: "600px" });
  observer.observe(sentinel);
}

const openGroups = () => clean.groups.filter((g) => !g.done);

function accept(page) {
  const c = clean;
  // 정리하는 동안 서버 목록이 당겨지므로 이미 받은 묶음은 거른다
  const known = new Set([...c.groups, ...c.waiting].flatMap((g) => g.items.map((p) => p.id)));
  const fresh = page.groups.filter((g) => !g.items.some((p) => known.has(p.id)));
  c.waiting.push(...fresh);
  c.finished = !page.groups.length || c.waiting.length + openGroups().length >= page.total;
}
/** 하루가 중간에 잘리면 '이 날' 버튼이 일부만 처리하므로, 다 받은 날짜만 목록에 올린다. */
function loadGroups(fetchFirst = true) {
  const c = clean;
  c.loading ??= (async () => {
    try {
      const splitDay = () => c.waiting.length > 0 && c.waiting[0].day === c.waiting.at(-1).day;
      while (!c.finished && (fetchFirst || !c.waiting.length || splitDay())) {
        fetchFirst = false;
        const page = await api("groups", { ...c.query, offset: openGroups().length + c.waiting.length, limit: 60 });
        if (clean !== c) return;
        accept(page);
      }
      const last = c.waiting.at(-1)?.day;
      const ready = c.finished ? c.waiting : c.waiting.filter((g) => g.day !== last);
      c.waiting = c.finished ? [] : c.waiting.filter((g) => g.day === last);
      ready.forEach(addGroup);
    } finally { c.loading = null; }
  })();
  return c.loading;
}

function addGroup(group) {
  const c = clean;
  let day = c.days.get(group.day);
  if (!day) {
    const button = el("button", { onclick: guard(() => resolve(day.groups.filter((g) => !g.done))) });
    day = { groups: [], button, node: el("section", { class: "day" },
      el("div", { class: "day-head" }, el("h2", {}, longDay(group.day)), button)) };
    c.days.set(group.day, day);
    c.list.lastChild.before(day.node);
  }
  group.keeps = new Map(group.items.map((p) => [p.id, overrides.get(p.id) ?? p.keep]));
  group.tiles = group.items.map((photo, index) => pickTile(group, index));
  group.node = el("div", { class: "strip" }, group.tiles.map((t) => t.node));
  group.index = 0;
  group.rowTiles = group.items.map((photo, index) => pickTile(group, index));
  group.strip = el("div", { class: "strip" }, group.rowTiles.map((t) => t.node));
  group.count = el("span", { class: "muted" });
  group.row = el("div", { class: "row" },
    el("div", { class: "row-head" }, el("strong", {}, longDay(group.day)), group.count), group.strip);
  followStrip(group);
  c.feed.lastChild.before(group.row);
  day.groups.push(group);
  day.node.append(group.node);
  c.groups.push(group);
  paintGroup(group);
}

/** 사진을 누르면 크게 보이고, 모서리의 표시를 누르면 남김/버림이 바뀐다. */
function pickTile(group, index) {
  const photo = group.items[index];
  const mark = el("button", { class: "mark", "data-keys": true, onclick: () => setKeep(group, [photo.id], !group.keeps.get(photo.id)) });
  const node = el("div", { class: "pick" },
    el("button", { class: "shot", "data-keys": true, "aria-label": `${fileName(photo)} 크게 비교`,
      onclick: () => focusGroup(group, index) }, image(photo)), mark);
  return { node, paint(active) {
    const keep = group.keeps.get(photo.id);
    node.classList.toggle("keep", keep);
    node.classList.toggle("active", active);
    mark.textContent = keep ? "남김" : "버림";
    mark.setAttribute("aria-label", `${fileName(photo)} ${keep ? "남김, 버림으로 바꾸기" : "버림, 남김으로 바꾸기"}`);
  } };
}

function setKeep(group, ids, keep) {
  for (const id of ids) { group.keeps.set(id, keep); overrides.set(id, keep); }
  if (clean.current !== group) focusGroup(group, group.items.findIndex((p) => p.id === ids[0]));
  else { paintGroup(group); paintDetail(); }
}

function paintGroup(group) {
  const c = clean;
  group.node.classList.toggle("current", c.current === group);
  group.node.hidden = Boolean(group.done);
  group.row.classList.toggle("current", c.current === group);
  group.row.hidden = Boolean(group.done);
  for (const tiles of [group.tiles, group.rowTiles]) {
    tiles.forEach((t, i) => t.paint(c.current === group && group.index === i));
  }
  const dropped = dropCount([group]);
  group.count.textContent = `${group.exact ? "같은 파일" : "비슷한 사진"} ${group.items.length}장 중 ${group.items.length - dropped}장 남김`;
  const day = c.days.get(group.day);
  const left = day.groups.filter((g) => !g.done);
  day.node.hidden = !left.length;
  const drop = dropCount(left);
  day.button.textContent = drop ? `이 날 ${number(drop)}장 버리기` : "이 날 모두 남기기";
}
function paintSummary() {
  const c = clean;
  c.summary.textContent = c.total
    ? `남은 묶음 ${number(c.total)}개. 추천대로 하면 ${number(c.removable)}장, ${bytes(c.bytes)}를 줄입니다.` : "";
  c.undo.disabled = !undoStack.length;
}

/** align: 스크롤로 고른 경우에는 사용자가 움직이는 중인 축을 건드리지 않는다. */
function focusGroup(group, index = group.index, align = { row: true, strip: true }) {
  const c = clean, before = c.current;
  c.current = group;
  group.index = index;
  photos = group.items;
  if (before && before !== group) paintGroup(before);
  paintGroup(group);
  if (c.list.offsetParent) group.node.scrollIntoView({ block: "nearest" });
  if (align.row) c.feed.scrollTop = group.row.offsetTop;
  if (align.strip) centerStrip(group);
  paintDetail();
  if (!c.finished && c.groups.indexOf(group) >= c.groups.length - 8) guard(() => loadGroups())();
}

const onFrame = (fn) => {
  let queued = false;
  return () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; fn(); });
  };
};
/** 스크롤이 멈췄을 때. scrollend가 없는 브라우저는 잠시 잠잠해지면 멈춘 것으로 본다. */
function onScrollEnd(node, fn) {
  if ("onscrollend" in window) return node.addEventListener("scrollend", fn);
  let timer;
  node.addEventListener("scroll", () => { clearTimeout(timer); timer = setTimeout(fn, 180); });
}

/** 세로: 지금 줄이 30% 넘게 밀려 올라가면 다음 묶음으로 넘어가고, 멈추면 그 줄이 맨 위에 붙는다. */
function followFeed(c) {
  const { feed, stage } = c;
  let lastTop = 0;
  const track = () => {
    if (clean !== c || !c.current) return;
    const top = feed.scrollTop;
    if (Math.abs(top - lastTop) < 1) return;
    const edge = top > lastTop ? 0.3 : 0.7;
    lastTop = top;
    const open = openGroups();
    const next = open.find((g) => g.row.offsetTop + g.row.offsetHeight * edge > top) ?? open.at(-1);
    if (next && next !== c.current) focusGroup(next, next.index, { strip: true });
  };
  feed.addEventListener("scroll", onFrame(track));
  onScrollEnd(feed, () => {
    track();  // scrollend는 예약된 track보다 먼저 올 수 있다
    if (clean !== c || !c.current || c.current.done) return;
    const target = c.current.row.offsetTop;
    if (Math.abs(feed.scrollTop - target) > 1) feed.scrollTo({ top: target, behavior: "smooth" });
  });
  // 큰 사진 위에서 휠을 돌려도 같은 동작을 한다
  stage.addEventListener("wheel", (event) => {
    if (!c.current || event.ctrlKey) return;
    event.preventDefault();
    const unit = event.deltaMode === 1 ? 20 : 1;
    const [x, y] = event.shiftKey && !event.deltaX ? [event.deltaY, 0] : [event.deltaX, event.deltaY];
    if (Math.abs(x) > Math.abs(y)) c.current.strip.scrollBy({ left: x * unit });
    else feed.scrollBy({ top: y * unit });
  }, { passive: false });
  new ResizeObserver(() => {
    if (clean !== c || !c.current || c.current.done) return;
    feed.scrollTop = c.current.row.offsetTop;
    centerStrip(c.current);
  }).observe(feed);
}

function centerStrip({ strip, rowTiles, index }) {
  const { node } = rowTiles[index];
  strip.scrollLeft = node.offsetLeft + node.offsetWidth / 2 - strip.clientWidth / 2;
}
/** 가로: 줄의 가운데에 온 사진이 선택된다. 칸 맞춤은 CSS scroll-snap이 한다. */
function followStrip(group) {
  const { strip } = group;
  let touched = false;  // 화면 배치 때문에 생긴 스크롤로 다른 묶음이 선택되지 않게 한다
  for (const type of ["wheel", "pointerdown", "touchstart"]) {
    strip.addEventListener(type, (event) => {
      touched = type !== "wheel" || event.shiftKey || Math.abs(event.deltaX) > Math.abs(event.deltaY);
    }, { passive: true });
  }
  strip.addEventListener("scroll", onFrame(() => {
    if (!clean || group.done || !strip.isConnected || (clean.current !== group && !touched)) return;
    const center = strip.scrollLeft + strip.clientWidth / 2;
    const gap = ({ node }) => Math.abs(node.offsetLeft + node.offsetWidth / 2 - center);
    const index = group.rowTiles.reduce((best, t, i, all) => gap(t) < gap(all[best]) ? i : best, 0);
    if (clean.current !== group) focusGroup(group, index, { row: true });
    else if (index !== group.index) focusGroup(group, index, {});
  }));
}

function paintDetail() {
  const c = clean, group = c.current, photo = group.items[group.index];
  const ids = group.items.map((p) => p.id);
  const drop = dropCount([group]), keep = ids.length - drop;
  const kept = group.keeps.get(photo.id);
  if (c.shown !== photo.id) {
    c.shown = photo.id;
    c.stage.style.backgroundImage = `url("/api/photos/${photo.id}/thumb?v=${photo.version}")`;
    c.stage.replaceChildren();
    // 빠르게 넘기는 동안에는 썸네일만 보여주고, 머무르면 원본을 불러온다
    clearTimeout(c.loadFull);
    c.loadFull = setTimeout(() => {
      const src = `/api/photos/${photo.id}/full?v=${photo.version}`;
      const full = photo.kind === "video" ? el("video", { src, controls: true }) : el("img", { src, alt: fileName(photo) });
      full.addEventListener("error", () => full.remove());
      c.stage.replaceChildren(full);
    }, 120);
  }
  c.stage.classList.toggle("keep", kept);
  c.head.replaceChildren(
    el("strong", {}, `${ids.length}장 중 ${group.index + 1}번째`),
    photo.reasons.length > 0 && el("span", {}, photo.reasons.join(", ")) || "",
    el("button", { class: `keep-toggle ${kept ? "keep" : ""}`, "aria-pressed": String(kept),
      onclick: () => setKeep(group, [photo.id], !kept) }, kept ? "남김" : "버림"));
  c.caption.textContent = [photo.path, photo.taken_at.slice(11), photo.width && `${photo.width}×${photo.height}`, bytes(photo.size), badge(photo)].filter(Boolean).join(" · ");
  c.actions.replaceChildren(
    el("button", { class: "danger", onclick: () => setKeep(group, ids, false) }, "전부 버림"),
    el("button", { onclick: () => setKeep(group, ids, true) }, "전부 남김"),
    el("button", { class: "primary push", onclick: guard(() => resolve([group])) },
      !drop ? `${keep}장 모두 남기고 다음` : !keep ? `${drop}장 모두 버리고 다음` : `${keep}장 남기고 ${drop}장 버리기`));
}

/** 다음(1)이나 이전(-1) 묶음으로. 끝까지 갔으면 건너뛴 첫 묶음으로 돌아온다. */
async function step(direction) {
  const c = clean;
  const at = c.groups.indexOf(c.current);
  const seek = () => direction > 0
    ? c.groups.slice(at + 1).find((g) => !g.done) : c.groups.slice(0, at).findLast((g) => !g.done);
  while (direction > 0 && !seek() && !c.finished) {
    await loadGroups();
    if (clean !== c) return;
  }
  const next = seek() ?? (direction > 0 || c.current.done ? openGroups()[0] : null);
  if (next) focusGroup(next);
  else if (c.current.done) await render();
}

const tally = (groups, sign) => {
  const drops = groups.flatMap((g) => g.items.filter((p) => !p.keep));
  clean.total += sign * groups.length;
  clean.removable += sign * drops.length;
  clean.bytes += sign * drops.reduce((sum, p) => sum + p.size, 0);
};

async function resolve(groups) {
  const c = clean;
  if (c.busy || !groups.length) return;
  const empty = groups.filter((g) => ![...g.keeps.values()].includes(true)).length;
  if (empty && !confirm(groups.length > 1
    ? `한 장도 남지 않는 묶음이 ${empty}개 있습니다. 계속할까요?` : "이 묶음의 사진을 한 장도 남기지 않습니다. 계속할까요?")) return;
  c.busy = true;
  try {
    const pick = (value) => groups.flatMap((g) => [...g.keeps].filter(([, k]) => k === value).map(([id]) => id));
    const result = await post("groups/resolve", { keep: pick(true), trash: pick(false) });
    undoStack.push({ token: c.token, groups, restore: result.done, unkeep: result.newly_kept });
    for (const id of groups.flatMap((g) => [...g.keeps.keys()])) overrides.delete(id);
    if (clean !== c || c.token !== renderToken) return;
    if (result.errors.length) { report(result, "휴지통으로 옮겼습니다"); return await render(); }
    for (const g of groups) { g.done = true; paintGroup(g); }
    tally(groups, -1);
    paintSummary();
    if (c.current.done) await step(1);
    c.detail.focus();
  } finally { c.busy = false; }
}

async function undo() {
  const c = clean;
  if (c.busy || !undoStack.length) return;
  c.busy = true;
  try {
    const last = undoStack.pop();
    const result = await post("groups/undo", { restore: last.restore, unkeep: last.unkeep });
    toast(result.errors.length ? `${result.errors.length}장은 되돌리지 못했습니다: ${result.errors[0].message}` : "되돌렸습니다");
    if (clean !== c || c.token !== renderToken) return;
    if (last.token !== c.token || !last.groups || result.errors.length) return await render();
    for (const g of last.groups) {
      g.done = false;
      for (const [id, keep] of g.keeps) overrides.set(id, keep);
      paintGroup(g);
    }
    tally(last.groups, 1);
    paintSummary();
    focusGroup(last.groups[0]);
    c.detail.focus();
  } finally { c.busy = false; }
}

async function applyAll() {
  const c = clean;
  if (c.busy || !confirm("아직 화면에 불러오지 않은 묶음까지 포함해, 모든 묶음의 나머지 사진을 휴지통으로 옮깁니다. 계속할까요?")) return;
  c.busy = true;
  try {
    const pick = (value) => [...overrides].filter(([, keep]) => keep === value).map(([id]) => id);
    const result = await post("groups/resolve-all", { ...c.query, override_keep: pick(true), override_trash: pick(false) });
    undoStack.push({ restore: result.done, unkeep: result.newly_kept });
    report(result, "휴지통으로 옮겼습니다");
    overrides.clear();
    await render();
  } finally { c.busy = false; }
}

document.addEventListener("keydown", guardKeys);
function guardKeys(event) {
  if (state.tab !== "clean" || !clean?.current || event.altKey || document.querySelector("dialog[open]")) return;
  const control = event.target.closest?.("button, input, select, summary, video");
  if (control?.matches("input, select, video")) return;
  if (control && !control.hasAttribute("data-keys") && [" ", "Enter"].includes(event.key)) return;
  const mod = event.ctrlKey || event.metaKey;
  const group = clean.current, { index } = group;
  const move = (by) => group.items[index + by] && focusGroup(group, index + by);
  const actions = {
    ArrowLeft: () => move(-1), ArrowRight: () => move(1),
    ArrowUp: () => step(-1), ArrowDown: () => step(1),
    " ": () => setKeep(group, [group.items[index].id], !group.keeps.get(group.items[index].id)),
    Enter: () => !event.repeat && resolve([group]),
    z: () => !event.repeat && undo(),
  };
  const key = event.key === "ㅋ" || event.code === "KeyZ" ? "z" : event.key;
  if (!actions[key] || (mod && key !== "z") || clean.busy) return;
  event.preventDefault();
  guard(async () => actions[key]())();
}

// ---------------------------------------------------------------- 휴지통

async function restore(ids) {
  report(await post("trash/restore", { ids }), "복원했습니다");
  selected.clear();
  await render();
}
async function purge(ids) {
  if (!confirm(`${number(ids.length)}장을 영구 삭제합니다. 되돌릴 수 없습니다. 계속할까요?`)) return;
  report(await post("trash/purge", { ids }), "영구 삭제했습니다");
  selected.clear();
  await render();
}
async function renderTrash(view, token) {
  const items = await api("trash", { library_id: state.library });
  if (token !== renderToken) return;
  photos = items;
  const ids = items.map((p) => p.id);
  view.replaceChildren(
    el("div", { class: "bar" },
      el("span", {}, items.length ? `${number(items.length)}장, ${bytes(items.reduce((s, p) => s + p.size, 0))}. 비우기 전까지는 디스크 공간이 줄지 않습니다.` : "휴지통이 비어 있습니다."),
      items.length > 0 && el("button", { class: "push", onclick: guard(() => restore(ids)) }, "모두 복원"),
      items.length > 0 && el("button", { class: "danger", onclick: guard(() => purge(ids)) }, "휴지통 비우기")),
    el("div", { class: "grid" }, items.map(tile)));
}

// ---------------------------------------------------------------- 크게 보기

function openViewer(photo) {
  const viewer = $("#viewer");
  const index = photos.findIndex((p) => p.id === photo.id);
  const src = `/api/photos/${photo.id}/full?v=${photo.version}`;
  const media = photo.kind === "video" ? el("video", { src, controls: true, autoplay: true }) : el("img", { src, alt: fileName(photo) });
  media.addEventListener("error", () => media.replaceWith(el("p", {}, "브라우저에서 이 파일을 열 수 없습니다.")));
  const move = (step) => photos[index + step] && openViewer(photos[index + step]);
  const row = (label, value) => value ? [el("dt", {}, label), el("dd", {}, value)] : [];
  viewer.replaceChildren(
    el("div", { class: "stage" }, media),
    el("div", { class: "info" },
      el("div", { class: "row" },
        el("button", { onclick: () => move(-1), disabled: index <= 0 }, "이전"),
        el("button", { onclick: () => move(1), disabled: index >= photos.length - 1 }, "다음"),
        el("button", { onclick: () => viewer.close() }, "닫기")),
      el("dl", {},
        row("촬영", photo.taken_at.replace("T", " ") + (DATE_SOURCE[photo.date_source] ?? "")),
        row("파일", photo.path), row("함께 관리되는 파일", photo.companions.join(", ")),
        row("크기", [photo.width && `${photo.width}×${photo.height}`, bytes(photo.size)].filter(Boolean).join(" · ")),
        row("카메라", photo.camera), row("문제", photo.error),
        photo.tags.length ? [el("dt", {}, "태그"), el("dd", { class: "chips" }, photo.tags.map((t) =>
          el("button", { class: "chip", onclick: () => {
            viewer.close();
            Object.assign(state, { tab: "browse", tag: t, bucket: null });
            selected.clear();
            render();
          } }, t)))] : [])));
  viewer.onkeydown = (event) => {
    if (event.target.tagName === "VIDEO") return;
    if (event.key === "ArrowLeft") move(-1);
    if (event.key === "ArrowRight") move(1);
  };
  if (!viewer.open) viewer.showModal();
}
$("#viewer").addEventListener("close", () => $("#viewer").replaceChildren());
$("#viewer").addEventListener("click", (event) => { if (event.target.classList.contains("stage")) $("#viewer").close(); });

// ---------------------------------------------------------------- 폴더 선택

async function showFolder(path) {
  const data = await api("browse", { path });
  $("#picker-path").value = data.path;
  $("#picker-ok").disabled = !data.path;
  const entry = (label, target) => el("button", { onclick: guard(() => showFolder(target)) }, label);
  $("#picker-list").replaceChildren(
    ...(data.parent != null ? [entry("상위 폴더로", data.parent)] : []),
    ...data.dirs.map((d) => entry(d.name, d.path)));
}
$("#add-library").onclick = guard(openPicker);
async function openPicker() {
  if (!$("#picker").open) $("#picker").showModal();
  await showFolder("");
}
$("#picker-form").onsubmit = guard(() => showFolder($("#picker-path").value));
$("#picker-cancel").onclick = () => $("#picker").close();
$("#picker-ok").onclick = guard(async () => {
  const { id } = await post("libraries", { path: $("#picker-path").value });
  $("#picker").close();
  switchLibrary(id);
  await loadLibraries();
  await startScan();
});

// ---------------------------------------------------------------- 스캔과 전체 화면

function switchLibrary(id) {
  Object.assign(state, { library: id, tag: null, bucket: null });
  selected.clear();
  overrides.clear();
  undoStack.length = 0;
}
async function loadLibraries() {
  state.libraries = await api("libraries");
  if (!state.libraries.some((l) => l.id === state.library)) switchLibrary(state.libraries[0]?.id ?? null);
  const pick = $("#library");
  pick.replaceChildren(...state.libraries.map((l) => el("option", { value: l.id }, `${l.path} (${number(l.photos)})`)));
  pick.value = state.library ?? "";
  for (const id of ["#library", "#scan", "#remove-library"]) $(id).hidden = !state.library;
}
async function startScan() {
  await post(`libraries/${state.library}/scan`);
  await pollScan();
}
async function pollScan() {
  clearTimeout(scanTimer);
  let status;
  try {
    status = await api("scan");
  } catch {
    scanTimer = setTimeout(pollScan, 3000);
    return;
  }
  const bar = $("#progress");
  bar.hidden = !status.running;
  $("#scan").disabled = status.running;
  if (status.running) {
    pollScan.active = true;
    const meter = bar.querySelector("progress");
    if (status.total) { meter.max = status.total; meter.value = status.done; } else meter.removeAttribute("value");
    bar.querySelector("span").textContent = status.phase + (status.total ? ` ${number(status.done)} / ${number(status.total)}` : "");
    scanTimer = setTimeout(pollScan, 700);
  } else if (pollScan.active) {
    pollScan.active = false;
    const s = status.summary;
    toast(status.error ?? `스캔 완료: ${number(s.total)}개 중 ${number(s.analyzed)}개 분석` +
      (s.errors ? `, ${number(s.errors)}개는 미리보기 불가` : "") + (s.unreadable ? `, ${number(s.unreadable)}곳은 읽지 못함` : ""));
    await render();
  }
}
$("#scan").onclick = guard(startScan);
$("#library").onchange = (event) => { switchLibrary(+event.target.value); render(); };
$("#remove-library").onclick = guard(async () => {
  if (!confirm("이 폴더의 색인과 직접 단 태그를 지웁니다. 사진 파일은 그대로 남습니다. 계속할까요?")) return;
  await api(`libraries/${state.library}`, { method: "DELETE" });
  await render();
});
for (const button of document.querySelectorAll("#tabs button")) {
  button.onclick = () => { state.tab = button.dataset.tab; selected.clear(); render(); };
}

async function render() {
  const token = ++renderToken;
  const view = $("#view");
  clean = null;
  document.body.classList.toggle("fit", state.tab === "clean");
  for (const button of document.querySelectorAll("#tabs button")) {
    button.toggleAttribute("aria-current", button.dataset.tab === state.tab);
  }
  try {
    await loadLibraries();
    if (token !== renderToken) return;
    renderSelection();
    if (!state.library) {
      view.replaceChildren(el("div", { class: "empty" },
        el("h2", {}, "정리할 사진 폴더를 추가하세요"),
        el("p", { class: "muted" }, "하위 폴더까지 모두 색인합니다. 스캔은 사진 파일을 바꾸지 않습니다."),
        el("button", { class: "primary", onclick: guard(openPicker) }, "폴더 추가")));
      return;
    }
    await { browse: renderBrowse, clean: renderClean, trash: renderTrash }[state.tab](view, token);
  } catch (error) { toast(error.message); }
}

pollScan();
render();
