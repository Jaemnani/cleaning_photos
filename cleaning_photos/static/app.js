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
  period: "month", bucket: null, tag: null, uncertain: false, favorite: false,
  sensitivity: "normal", keep: 1, exactOnly: false,
};
let photos = [];                 // 현재 화면에 보이는 사진 (크게 보기의 이전/다음 순서)
const selected = new Set();
const overrides = new Map();     // 정리 탭에서 추천과 다르게 고른 사진: id -> 남김 여부
const reviewed = new Map();      // 검토만 하고 아직 적용하지 않은 묶음: 사진 id들 -> 묶음. 서버에도 저장해 다른 기기에서 이어진다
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
const UNKNOWN = "unknown";       // 촬영일을 모르는 사진을 모아 둔 날(이자 달). 항상 맨 뒤에 온다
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

const thumbUrl = (photo) => `/api/photos/${photo.id}/thumb?v=${photo.version}${photo.rough ? "r" : ""}`;
// 카메라가 넣어 둔 작은 미리보기로 만든 썸네일은 흐리다. 화면에 머무는 것만 원본으로 다시 만들고,
// 빠르게 지나친 것은 원본을 받지 않는다.
const blurry = new Map();        // 화면에 보이는 흐린 썸네일: img -> 사진
let sharpening = 0;
const blurryWatch = new IntersectionObserver((entries) => {
  for (const { target, isIntersecting } of entries) {
    if (isIntersecting) blurry.set(target, target.photo); else blurry.delete(target);
  }
  clearTimeout(blurryWatch.timer);
  blurryWatch.timer = setTimeout(sharpen, 400);
});
function sharpen() {
  for (const [img, photo] of blurry) {
    if (sharpening >= 3) return;
    blurry.delete(img);
    blurryWatch.unobserve(img);
    if (!img.isConnected) continue;
    sharpening++;
    const sharp = new Image();
    sharp.onload = () => { photo.rough = false; img.src = sharp.src; };
    for (const type of ["load", "error"]) sharp.addEventListener(type, () => { sharpening--; sharpen(); });
    sharp.src = `/api/photos/${photo.id}/thumb?v=${photo.version}&sharp=1`;
  }
}
function image(photo) {
  const fallback = () => el("span", { class: "noimg" }, fileName(photo));
  if (photo.error) return fallback();
  const img = el("img", {
    src: thumbUrl(photo), loading: "lazy", alt: fileName(photo),
  });
  img.addEventListener("error", () => img.replaceWith(fallback()));
  if (photo.rough && state.tab === "browse") { img.photo = photo; blurryWatch.observe(img); }
  return img;
}
function badge(photo) {
  if (photo.kind === "video") return "동영상";
  if (photo.companions.some((c) => /\.(mov|mp4)$/i.test(c))) return "LIVE";
  return null;
}

// ---------------------------------------------------------------- 즐겨찾기와 다운로드

/** 파일 저장은 브라우저에 맡긴다. 큰 파일도 메모리에 올리지 않고 진행 상황이 보인다. */
function download(path, query = {}) {
  const params = new URLSearchParams(Object.entries(query).filter(([, v]) => v != null));
  const link = el("a", { href: `/api/${path}?${params}`, download: true });
  document.body.append(link);
  link.click();
  link.remove();
}
let favoriteQueue = Promise.resolve();  // 빠르게 여러 번 눌러도 누른 순서대로 저장한다
function saveFavorite(ids, on) {
  const saved = favoriteQueue.then(() => post("favorites", { ids, on }));
  favoriteQueue = saved.catch(() => {});
  return saved;
}
async function toggleFavorite(photo, paint) {
  const on = !photo.favorite;
  const set = (value) => { photo.favorite = value; paint(); };
  set(on);
  try { await saveFavorite([photo.id], on); } catch (error) { set(!on); throw error; }
}
const star = (on) => el("span", { class: "star-icon", "aria-hidden": "true" }, on ? "★" : "☆");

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
  return el("div", { class: `tile ${photo.favorite ? "favorite" : ""}`, "data-id": photo.id },
    el("button", { "aria-label": `${fileName(photo)} 크게 보기`, onclick: () => openViewer(photo) }, image(photo)),
    box, mark && el("span", { class: "badge" }, mark), el("span", { class: "star", title: "즐겨찾기" }, "★"));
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
    el("button", { onclick: guard(async () => {
      await saveFavorite(ids(), !state.favorite);
      toast(`${number(count)}장을 즐겨찾기${state.favorite ? "에서 뺐습니다" : "에 넣었습니다"}`);
      selected.clear();
      await render();
    }) }, state.favorite ? "즐겨찾기 해제" : "즐겨찾기"),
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

/** 조건 하나로 둘러보기를 연다. bucket은 달(YYYY-MM)이다. */
function browse({ tag = null, uncertain = false, favorite = false, bucket = null }) {
  Object.assign(state, { tab: "browse", tag, uncertain, favorite, bucket }, bucket && { period: "month" });
  selected.clear();
  render();
}

async function renderBrowse(view, token) {
  const library_id = state.library;
  const [periods, tags] = await Promise.all([
    api("periods", { library_id, period: state.period, tag: state.tag, uncertain: state.uncertain, favorite: state.favorite }),
    api("tags", { library_id }),
  ]);
  if (token !== renderToken) return;

  const go = (change) => () => { Object.assign(state, change); selected.clear(); render(); };
  const item = (label, count, current, change) => el("button",
    { class: "item", "aria-current": current && "true", onclick: go(change), title: label },
    el("span", {}, label), el("span", {}, number(count)));
  const library = state.libraries.find((l) => l.id === library_id);
  const total = periods.reduce((sum, p) => sum + p.count, 0);
  const side = el("aside", { class: "side" },
    el("h3", {}, "주제"),
    item("모든 주제", library.photos, !state.tag && !state.uncertain && !state.favorite, { tag: null, uncertain: false, favorite: false, bucket: null }),
    item("★ 즐겨찾기", library.favorites, state.favorite, { tag: null, uncertain: false, favorite: true, bucket: null }),
    library.uncertain > 0 && item("날짜가 불확실한 사진", library.uncertain, state.uncertain, { tag: null, uncertain: true, favorite: false, bucket: null }),
    tags.map((t) => item(t.name, t.count, state.tag === t.name, { tag: t.name, uncertain: false, favorite: false, bucket: null })),
    el("h3", {}, "기간"),
    el("div", { class: "segmented" }, [["day", "일"], ["week", "주"], ["month", "월"]].map(([value, label]) =>
      el("button", { "aria-pressed": String(state.period === value), onclick: go({ period: value, bucket: null }) }, label))),
    item("전체 기간", total, !state.bucket, { bucket: null }),
    periods.map((p) => item(bucketLabel(p.bucket), p.count, state.bucket === p.bucket, { bucket: p.bucket })));
  const content = el("section");
  const sentinel = el("div", { style: "height:1px" });
  view.replaceChildren(el("div", { class: "browse" }, side, el("div", { class: "photos" }, content, sentinel)),
    el("datalist", { id: "tag-names" }, tags.map((t) => el("option", { value: t.name }))));

  photos = [];
  if (!periods.length) {
    content.append(el("p", { class: "muted none" }, state.favorite
      ? "즐겨찾기한 사진이 없습니다. 정리 화면에서 S를 누르거나, 사진을 크게 보며 '즐겨찾기'를 누르세요."
      : "표시할 사진이 없습니다. 폴더에 사진을 추가했다면 다시 스캔하세요."));
    return;
  }
  if (state.favorite) content.append(el("div", { class: "none row" },
    el("button", { class: "primary", onclick: () => download("favorites/download", { library_id, period: state.period, bucket: state.bucket }) },
      state.bucket ? `${bucketLabel(state.bucket)} 다운로드` : "모두 다운로드"),
    el("span", { class: "muted" }, "원본 그대로 받습니다. 두 장부터는 ZIP 하나로 묶습니다.")));
  if (state.uncertain) content.append(el("p", { class: "muted none" },
    "촬영일 정보가 없어 파일 수정일로 분류한 사진입니다. 실제로 찍은 날과 다를 수 있습니다. 사진을 누르면 파일명을 볼 수 있습니다."));
  const counts = new Map(periods.map((p) => [p.bucket, p.count]));
  let grid = null, current = null, loading = false, finished = false;
  async function more() {
    if (loading || finished) return;
    loading = true;
    try {
      const last = photos.at(-1);
      const page = await api("photos", {
        library_id, period: state.period, bucket: state.bucket, tag: state.tag, uncertain: state.uncertain, favorite: state.favorite,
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
      const page = await api("photos", { library_id, period: state.period, bucket, tag: state.tag, uncertain: state.uncertain, favorite: state.favorite,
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
// 왼쪽은 날짜별 묶음 목록, 오른쪽은 고른 사진의 크게 보기다.
// 목록을 위아래로 스크롤하면 맨 위에 온 묶음이, 줄을 좌우로 스크롤하면 그 줄의 사진이 선택된다.

// 썸네일 한 칸의 너비(간격 8px 포함). 휴대폰에서는 줄여서 큰 사진에 자리를 내준다
const STEP = matchMedia("(max-width: 900px)").matches ? 86 : 118;

const undoStack = [];            // { token, groups, restore, unkeep }
let clean = null;                // 지금 떠 있는 정리 화면

const dropCount = (groups) => groups.reduce((n, g) => n + [...g.keeps.values()].filter((k) => !k).length, 0);

// 검토한 내용은 서버에 저장한다. 휴대폰은 안 보이는 탭을 말없이 닫고, PC와 휴대폰을 오가며 쓰기도 한다
const drafts = { saved: new Map(), timer: null, queue: Promise.resolve() };
const draftOf = (g) => ({ day: g.day, exact: g.exact,
  items: g.items.map(({ id, version, keep }) => ({ id, version, keep, chosen: g.keeps.get(id) })) });
const draftsPending = () => reviewed.size !== drafts.saved.size
  || [...reviewed].some(([key, g]) => drafts.saved.get(key) !== JSON.stringify(draftOf(g)));
function saveDraftsSoon() {
  clearTimeout(drafts.timer);
  drafts.timer = setTimeout(guard(saveDrafts), 400);
}
/** 저장된 것과 달라진 묶음만 보낸다. */
function saveDrafts() {
  clearTimeout(drafts.timer);
  const library_id = state.library, { saved } = drafts;
  const now = new Map([...reviewed].map(([key, g]) => [key, JSON.stringify(draftOf(g))]));
  const task = drafts.queue.then(async () => {
    const save = [...now].filter(([key, text]) => saved.get(key) !== text).map(([, text]) => JSON.parse(text));
    const remove = [...saved.keys()].filter((key) => !now.has(key));
    if (!save.length && !remove.length) return;
    await post("drafts", { library_id, save, remove });
    saved.clear();
    for (const [key, text] of now) saved.set(key, text);
  });
  drafts.queue = task.catch(() => {});
  return task;
}
async function loadDrafts() {
  await saveDrafts();
  const found = await api("drafts", { library_id: state.library });
  reviewed.clear();
  drafts.saved.clear();
  for (const { day, exact, items } of found) {
    const group = { day, exact, items, keeps: new Map(items.map((p) => [p.id, p.chosen])) };
    const key = reviewKey(group);
    reviewed.set(key, group);
    drafts.saved.set(key, JSON.stringify(draftOf(group)));
    for (const [id, keep] of group.keeps) overrides.set(id, keep);
  }
}
addEventListener("visibilitychange", () => { if (document.hidden && state.library) saveDrafts().catch(() => {}); });

async function renderClean(view, token) {
  const query = { library_id: state.library, sensitivity: state.sensitivity, keep: state.keep, exact_only: state.exactOnly };
  await loadDrafts();
  if (token !== renderToken) return;
  const progress = await api("progress", query);
  if (token !== renderToken) return;
  const c = clean = {
    token, query, groups: [], days: new Map(), current: null, busy: false,
    months: progress.months,     // 정리 순서대로 놓인 { month, remaining, done }
    order: progress.order, uncertain: progress.uncertain,
    favorites: state.libraries.find((l) => l.id === state.library).favorites,
    saveAll: el("button", { class: "link", title: "즐겨찾기한 사진의 원본을 내려받습니다", onclick: () => download("favorites/download", { library_id: state.library }) }),
    strays: progress.strays,     // 전체 기간에서 뺀, 몇 장만 동떨어진 달
    removable: progress.removable, bytes: progress.removable_bytes,
    lo: 0, hi: -1,               // 목록에 불러온 달의 범위
    epoch: 0,                    // 목록을 새로 만들 때마다 올려, 늦게 온 응답을 버린다
    loading: null, filling: null, target: null,
    summary: el("span"), list: el("div", { class: "list" }), detail: el("section", { class: "detail", tabindex: -1, "aria-label": "크게 비교" }),
    head: el("div", { class: "detail-head" }), stage: el("div", { class: "stage" }),
    actions: el("div", { class: "actions" }),
    loader: el("p", { class: "muted loader", role: "status" }),
    end: el("div", { class: "list-end" }),  // 마지막 묶음도 맨 위까지 올라올 수 있게 하는 여백
    undo: el("button", { onclick: guard(undo) }, "되돌리기", hint("Z")),
    apply: el("button", { class: "primary", onclick: guard(() => resolve([...reviewed.values()])) }),
  };
  const option = (value, label, now) => el("option", { value, selected: String(now) === String(value) }, label);
  const change = (key, read) => (event) => { state[key] = read(event.target); overrides.clear(); reviewed.clear(); render(); };
  const exact = el("input", { type: "checkbox", onchange: change("exactOnly", (t) => t.checked) });
  exact.checked = state.exactOnly;
  const remaining = sum(c.months, "remaining"), any = remaining + sum(c.months, "done") > 0;
  if (any) buildTimeline(c);
  view.replaceChildren(
    el("div", { class: "bar" }, c.summary, el("span", { class: "push" }), el("div", { class: "tools" },
      el("div", { class: "segmented", role: "group", "aria-label": "정리 순서" }, [["asc", "과거부터"], ["desc", "최신부터"]].map(([value, label]) =>
        el("button", { "aria-pressed": String(c.order === value), onclick: guard(async () => {
          if (c.order === value) return;
          await post("settings", { clean_order: value });
          state.cleanMonth = null;
          await render();
        }) }, label))),
      c.apply, c.undo,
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
        el("p", { class: "muted touch-only" }, "큰 사진을 좌우로 밀면 사진, 위아래로 밀면 묶음이 바뀝니다. 위로 밀거나 '다음'을 누르면 지금 묶음이 '검토함'이 됩니다."),
        el("p", { class: "muted keys-only" }, "단축키: ← → 사진, ↑ ↓ 묶음, Space 남김/버림, E 전부 남김, D 전부 버림, S 즐겨찾기, F 이 묶음 적용, Shift+F 검토한 묶음 모두 적용, Z 되돌리기"))),
      remaining > 0 && el("button", { onclick: guard(applyAll) }, "추천대로 모두 정리"))),
    any && c.timeline.node || "",
    remaining ? el("div", { class: "clean" }, c.list, c.detail)
      : el("p", { class: "empty" }, any ? "비슷한 사진을 모두 정리했습니다." : "정리할 비슷한 사진이 없습니다."));
  paintSummary();
  if (any) drawTimeline();
  if (!remaining) return;

  c.list.append(c.end);
  c.detail.append(c.head, c.stage, c.actions);
  followList(c);
  // 화면을 다시 그릴 때는 보던 달에서, 처음 열 때는 순서상 아직 안 끝난 첫 달에서 시작한다
  const left = c.months.filter((m) => m.remaining > 0);
  await jump(left.find((m) => m.month === state.cleanMonth) ?? left[0]);
  if (clean !== c || token !== renderToken) return;
  c.detail.focus();  // 방금 누른 버튼에 포커스가 남으면 Space, Enter가 그 버튼을 다시 누른다
}

const hint = (key) => el("kbd", { "aria-hidden": "true" }, key);
const reviewKey = (group) => group.items.map((p) => p.id).sort((a, b) => a - b).join();
/** 검토함은 남김/버림을 바꾸거나 ↓로 넘어간 묶음에만 붙는다. 스크롤로 지나친 것은 본 것으로 치지 않는다. */
function setReviewed(group, on) {
  if (on) reviewed.set(reviewKey(group), group); else reviewed.delete(reviewKey(group));
  if (clean.groups.includes(group)) paintGroup(group);
  paintSummary();
}

const openGroups = () => clean.groups.filter((g) => !g.done);
const monthOf = (group) => clean.months.find((m) => m.month === group.day.slice(0, 7));

/** 이미 불러온 달(lo~hi)의 바깥에서 정리할 묶음이 남은 다음 달의 위치 */
function nextMonth(direction) {
  const c = clean;
  for (let i = direction > 0 ? c.hi + 1 : c.lo - 1; c.months[i]; i += direction) if (c.months[i].remaining > 0) return i;
  return -1;
}
/** 한 달의 묶음. 아직 원본을 읽지 않은 달이면 서버가 먼저 읽는 동안 남은 장수를 보여주며 기다린다. */
async function fetchMonth(c, { month }, alive) {
  try {
    for (;;) {
      const { groups, waiting } = await api("groups", { ...c.query, month });
      if (!waiting || !alive()) return groups;
      for (let left = waiting; left > 0 && alive();) {
        c.loader.textContent = `${monthLabel(month)} 원본을 읽어 비교하는 중입니다. ${number(left)}장 남았습니다.`;
        c.end.before(c.loader);
        await new Promise((done) => setTimeout(done, 600));
        const status = await api("refining");
        if (status.error) throw new Error(status.error);
        left = status.left;
      }
    }
  } finally { if (alive()) c.loader.remove(); }
}
/** 목록은 달 단위로 불러온다. 하루가 잘리지 않아 '이 날' 버튼이 항상 하루 전체를 처리한다. */
async function extend(direction) {
  const c = clean, { epoch } = c;
  if (c.loading) return c.loading.catch(() => {});
  const i = nextMonth(direction);
  if (i < 0) return;
  const loading = c.loading = (async () => {
    const groups = await fetchMonth(c, c.months[i], () => clean === c && c.epoch === epoch);
    if (clean !== c || c.epoch !== epoch) return;
    if (direction > 0) c.hi = i; else c.lo = i;
    mountMonth(groups, direction);
  })();
  try { await loading; } finally { if (c.loading === loading) c.loading = null; }
}
/** 지금 묶음의 앞뒤가 비지 않게 이어서 불러온다. */
function fill() {
  const c = clean, { epoch } = c;
  if (c.filling === epoch) return;
  c.filling = epoch;
  guard(async () => {
    try {
      while (clean === c && c.epoch === epoch) {
        const open = openGroups(), at = open.indexOf(c.current);
        if (at < 0) break;
        if (at >= open.length - 8 && nextMonth(1) >= 0) await extend(1);
        else if (at < 4 && nextMonth(-1) >= 0) await extend(-1);
        else break;
      }
    } finally { if (c.filling === epoch) c.filling = null; }
  })();
}

function mountMonth(groups, direction) {
  const c = clean;
  // 정리한 뒤 남은 사진끼리 다시 묶일 수 있으므로 이미 받은 사진이 든 묶음은 거른다
  const known = new Set(c.groups.flatMap((g) => g.items.map((p) => p.id)));
  const fresh = groups.filter((g) => !g.items.some((p) => known.has(p.id)));
  const before = c.list.scrollHeight;
  const anchor = direction > 0 ? c.end : c.list.firstChild;
  fresh.forEach((g) => addGroup(g, anchor));
  c.groups = direction > 0 ? [...c.groups, ...fresh] : [...fresh, ...c.groups];
  // 위에 끼워 넣은 만큼 밀어서 보던 자리를 지킨다
  if (direction < 0) c.list.scrollTop += c.list.scrollHeight - before;
}

/** 그 달의 첫 묶음으로 이동한다. 떨어진 달이면 목록을 그 달부터 새로 만든다. */
async function jump(month, reload = false) {
  const c = clean, i = c.months.indexOf(month);
  c.target = null;
  const loaded = !reload && openGroups().find((g) => monthOf(g) === month);
  if (loaded) return focusGroup(loaded);
  const epoch = ++c.epoch;
  c.loading = null;
  if (month.month !== c.current?.day.slice(0, 7)) {
    // 원본을 읽는 데 오래 걸릴 수 있으므로 앞의 달을 먼저 비워, 어디로 가는 중인지 보이게 한다
    for (const day of c.days.values()) day.node.remove();
    c.days.clear();
    Object.assign(c, { groups: [], current: null, shown: null, lo: i, hi: i - 1, target: month });
    c.list.scrollTop = 0;
    for (const part of [c.head, c.stage, c.actions]) part.replaceChildren();
    c.stage.style.backgroundImage = "";
    markTimeline();
  }
  const groups = await fetchMonth(c, month, () => clean === c && c.epoch === epoch);
  if (clean !== c || c.epoch !== epoch) return;
  if (!groups.length) return render();  // 세어 둔 수와 어긋났으면 다시 센다
  for (const day of c.days.values()) day.node.remove();
  c.days.clear();
  Object.assign(c, { groups: [], current: null, target: null, lo: i, hi: i });
  mountMonth(groups, 1);
  focusGroup(c.groups[0]);
}

// 전체 기간 타임라인. 정리 순서와 상관없이 왼쪽이 과거다.

const monthLabel = (month) => month === UNKNOWN ? "날짜가 불확실한 사진" : `${month.slice(0, 4)}년 ${+month.slice(5)}월`;
const binLabel = (bin) => bin.length > 1 ? `${monthLabel(bin[0].month)} ~ ${monthLabel(bin.at(-1).month)}` : monthLabel(bin[0].month);
const sum = (months, key) => months.reduce((n, m) => n + m[key], 0);
const binStatus = (bin) => {
  const done = sum(bin, "done"), all = done + sum(bin, "remaining");
  return `${binLabel(bin)}: ${all ? `${number(all)}묶음 중 ${number(done)}개 완료` : "정리할 묶음 없음"}`;
};

function buildTimeline(c) {
  const t = c.timeline = {
    now: el("strong"), bars: el("div", { class: "tl-bars" }), years: el("div", { class: "tl-years" }),
    tip: el("div", { class: "tl-tip", hidden: true }), bins: [],
  };
  const plot = el("div", { class: "tl-plot", role: "slider", tabindex: 0, "aria-label": "전체 기간",
    "aria-valuemin": 0, "aria-valuemax": c.months.length - 1 }, t.bars, t.years, t.tip);
  t.plot = plot;
  t.node = el("section", { class: "timeline" },
    el("div", { class: "tl-head" }, t.now,
      el("span", { class: "muted" }, el("i", { class: "key done" }), "완료", el("i", { class: "key" }), "남음"),
      c.saveAll,
      c.uncertain > 0 && el("button", { class: "link", title: "촬영일 정보가 없어 파일 수정일을 썼습니다. 날짜와 상관없이 한곳에 모아 두었습니다. 누르면 하나씩 정리합니다.",
        onclick: guard(async () => {
          const month = c.months.find((m) => m.month === UNKNOWN && m.remaining > 0);
          if (!month) return browse({ uncertain: true });
          if (!c.busy) await jump(month);
          c.detail.focus();
        }) }, `날짜가 불확실한 사진 ${number(c.uncertain)}장`),
      c.strays.length > 0 && el("span", { class: "muted strays", title: "카메라 시계가 맞지 않았을 수 있어 전체 기간에서 뺐습니다. 달을 누르면 사진을 볼 수 있습니다." },
        `동떨어진 날짜 ${number(sum(c.strays, "photos"))}장`,
        c.strays.slice(0, 3).map(({ month }) => el("button", { onclick: () => browse({ bucket: month }) }, monthLabel(month))),
        c.strays.length > 3 && `외 ${c.strays.length - 3}개월`)), plot);

  const binAt = ({ clientX }) => t.bins.findLast((b) => b.node.getBoundingClientRect().left <= clientX) ?? t.bins[0];
  plot.addEventListener("click", guard(async (event) => {
    if (c.busy || event.target.closest(".tl-gap")) return;
    const { months } = binAt(event);
    const month = c.months.find((m) => months.includes(m) && m.remaining > 0);
    if (month) await jump(month);
    else toast(`${binStatus(months)}`);
  }));
  plot.addEventListener("pointermove", (event) => {
    if (event.pointerType === "touch") return;
    t.tip.hidden = false;
    t.tip.textContent = event.target.closest(".tl-gap")?.textContent ? "사진이 없는 기간" : binStatus(binAt(event).months);
    const width = plot.clientWidth, half = t.tip.offsetWidth / 2;
    t.tip.style.left = `${Math.max(half, Math.min(width - half, event.clientX - plot.getBoundingClientRect().left))}px`;
  });
  plot.addEventListener("pointerleave", () => { t.tip.hidden = true; });

  // 휠은 정리 순서대로 한 달씩. 빠르게 돌리는 동안에는 표시만 옮기고 멈추면 불러온다
  let turned = 0;
  const travel = (direction, ordered = c.months) => {
    if (c.busy || !c.current) return;
    let i = ordered.indexOf(c.target ?? monthOf(c.current)) + direction;
    while (ordered[i] && !ordered[i].remaining) i += direction;
    if (!ordered[i]) return;
    c.target = ordered[i];
    markTimeline();
    clearTimeout(c.travel);
    c.travel = setTimeout(guard(async () => { if (clean === c && c.target) await jump(c.target); }), 180);
  };
  plot.addEventListener("wheel", (event) => {
    if (event.ctrlKey) return;
    event.preventDefault();
    const move = Math.abs(event.deltaX) > Math.abs(event.deltaY) ? event.deltaX : event.deltaY;
    turned += move * (event.deltaMode === 1 ? 20 : 1);
    if (Math.abs(turned) < 60) return;
    travel(Math.sign(turned));
    turned = 0;
  }, { passive: false });
  plot.addEventListener("keydown", (event) => {
    const by = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!by) return;
    event.preventDefault();
    event.stopPropagation();
    travel(by, chronological(c));
  });
  new ResizeObserver(() => { if (clean === c) drawTimeline(); }).observe(plot);
}

const dated = (c) => c.months.filter((m) => m.month !== UNKNOWN);
const chronological = (c) => c.order === "asc" ? c.months
  : [...dated(c).reverse(), ...c.months.filter((m) => m.month === UNKNOWN)];

/** 막대가 누를 수 있는 너비보다 얇아지면 3개월, 6개월, 1년… 단위로 묶는다. 서버가 뺀 긴 빈 구간은 ⋯로 끊는다. */
function drawTimeline() {
  const c = clean, t = c.timeline, months = chronological(c);
  const index = (m) => +m.month.slice(0, 4) * 12 + +m.month.slice(5) - 1;
  const unknown = (m) => m.month === UNKNOWN;
  const broken = (i) => i > 0 && (unknown(months[i]) || index(months[i]) - index(months[i - 1]) > 1);
  const width = t.bars.clientWidth - 60 * months.filter(unknown).length - 32 * months.filter((_, i) => broken(i)).length;
  const least = matchMedia("(max-width: 900px)").matches ? 12 : 5;
  const size = [1, 3, 6, 12, 24, 60].find((n) => width / (Math.ceil(months.length / n) + 1) >= least) ?? 120;
  // 묶을 때는 1월, 4월처럼 달력에 맞춰 끊는다
  const slot = (m) => unknown(m) ? UNKNOWN : Math.floor(index(m) / size);
  t.bins = [];
  months.forEach((m, i) => {
    if (broken(i) || t.bins.at(-1)?.slot !== slot(m)) t.bins.push({ slot: slot(m), months: [], gap: broken(i) });
    t.bins.at(-1).months.push(m);
  });
  t.bars.replaceChildren(...t.bins.flatMap((bin) => {
    bin.fill = el("i");
    bin.bar = el("div", {}, bin.fill);
    bin.node = el("div", { class: `tl-bin ${bin.slot === UNKNOWN ? "unknown" : ""}` }, bin.bar);
    return bin.gap ? [el("div", { class: "tl-gap" }, bin.slot === UNKNOWN ? "" : "⋯"), bin.node] : [bin.node];
  }));

  // 자리가 넉넉하면 달마다, 아니면 해가 바뀌는 곳에만 이름을 단다
  const left = t.bars.getBoundingClientRect().left, monthly = size === 1 && width / t.bins.length >= 46;
  const labels = [];
  let last = -Infinity;
  t.bins.forEach(({ node, gap, months: [first] }, i) => {
    const box = node.getBoundingClientRect(), x = box.left - left, year = first.month.slice(0, 4);
    const starts = !i || gap || t.bins[i - 1].months[0].month.slice(0, 4) !== year;
    if (unknown(first)) {
      labels.push(el("span", { class: "mid", style: `left:${x + box.width / 2}px` }, "불확실"));
    } else if (monthly) {
      labels.push(el("span", { class: "mid", style: `left:${x + box.width / 2}px` },
        starts ? `${year}.${+first.month.slice(5)}` : `${+first.month.slice(5)}월`));
    } else if (starts && x - last >= (gap ? 32 : 44) && box.left - left <= width - 32 + 32 * t.bins.slice(0, i + 1).filter((b) => b.gap).length) {
      labels.push(el("span", { style: `left:${x}px` }, year));
      last = x;
    }
  });
  t.years.replaceChildren(...labels);
  paintTimeline();
}
function paintTimeline() {
  const { bins } = clean.timeline;
  const counts = bins.map(({ months }) => [sum(months, "done"), sum(months, "remaining")]);
  // 날짜 없는 사진은 한곳에 몰려 있어, 함께 재면 다른 달의 막대가 보이지 않을 만큼 낮아진다
  const top = Math.max(1, ...counts.filter((_, i) => bins[i].slot !== UNKNOWN).map(([a, b]) => a + b));
  bins.forEach(({ bar, fill }, i) => {
    const [done, remaining] = counts[i], all = done + remaining;
    bar.style.height = all ? `${Math.min(100, Math.max(8, all / top * 100))}%` : "0";
    fill.style.height = all ? `${done / all * 100}%` : "0";
  });
  markTimeline();
}
/** 목록에서 넘기든 타임라인에서 넘기든 같은 달을 가리킨다. */
function markTimeline() {
  const c = clean, t = c.timeline;
  const month = c.target ?? (c.current && !c.current.done ? monthOf(c.current) : null);
  for (const bin of t.bins) bin.node.classList.toggle("now", bin.months.includes(month));
  t.now.textContent = month ? `지금 ${binStatus([month])}` : "모두 정리했습니다";
  if (!month) return;
  t.plot.setAttribute("aria-valuenow", chronological(c).indexOf(month));
  t.plot.setAttribute("aria-valuetext", binStatus([month]));
}

function addGroup(group, anchor) {
  const c = clean;
  let day = c.days.get(group.day);
  if (!day) {
    const button = el("button", { onclick: guard(() => resolve(day.groups.filter((g) => !g.done))) });
    const head = el("div", { class: "day-head" }, el("h2", {}, group.day === UNKNOWN ? "날짜가 불확실한 사진" : longDay(group.day)), button);
    day = { groups: [], button, head, node: el("section", { class: "day" }, head) };
    c.days.set(group.day, day);
    anchor.before(day.node);
  }
  group.keeps = new Map(group.items.map((p) => [p.id, overrides.get(p.id) ?? p.keep]));
  group.tiles = group.items.map((photo, index) => pickTile(group, index));
  group.index = 0;
  for (const [key, old] of reviewed) {
    if (key === reviewKey(group)) reviewed.set(key, group);  // 다시 불러온 묶음으로 바꿔 끼운다
    else if (old.items.some((p) => group.keeps.has(p.id))) reviewed.delete(key);  // 구성이 바뀌었으면 다시 검토한다
  }
  group.head = day.head;
  // 스크롤 폭은 사진 수만큼 두고, 보이는 창은 sticky로 고정한 채 안쪽 줄(reel)만 직접 민다.
  // 그래서 줄이 끝까지 밀린 뒤에도 스크롤이 남아 선택 위치가 오른쪽으로 이동한다.
  group.reel = el("div", { class: "reel" }, group.tiles.map((t) => t.node));
  group.node = el("div", { class: "strip", style: `--step:${STEP}px;--thumb:${STEP - 8}px;--extra:${(group.items.length - 1) * STEP}px` },
    el("div", { class: "track" }, group.items.map((_, i) => el("i", { class: "stop", style: `left:${i * STEP}px` })),
      el("div", { class: "window" }, group.reel,
        el("button", { class: "seen", "data-keys": true, title: "누르면 검토한 묶음에서 뺍니다", onclick: () => setReviewed(group, false) }, "✓ 검토함"))));
  followStrip(group);
  day.groups.push(group);
  day.node.append(group.node);
  paintGroup(group);
}

/** 사진을 누르면 크게 보이고, 모서리의 표시를 누르면 남김/버림이 바뀐다. */
function pickTile(group, index) {
  const photo = group.items[index];
  const mark = el("button", { class: "mark", "data-keys": true, onclick: () => setKeep(group, [photo.id], !group.keeps.get(photo.id)) });
  const node = el("div", { class: "pick" },
    el("button", { class: "shot", "data-keys": true, "aria-label": `${fileName(photo)} 크게 비교`,
      onclick: () => focusGroup(group, index) }, image(photo)), mark, el("span", { class: "star", title: "즐겨찾기" }, "★"));
  return { node, paint(active) {
    const keep = group.keeps.get(photo.id);
    node.classList.toggle("keep", keep);
    node.classList.toggle("active", active);
    node.classList.toggle("favorite", photo.favorite);
    mark.textContent = keep ? "남김" : "버림";
    mark.setAttribute("aria-label", `${fileName(photo)} ${keep ? "남김, 버림으로 바꾸기" : "버림, 남김으로 바꾸기"}`);
  } };
}

function setKeep(group, ids, keep) {
  for (const id of ids) { group.keeps.set(id, keep); overrides.set(id, keep); }
  setReviewed(group, true);
  if (clean.current !== group) focusGroup(group, group.items.findIndex((p) => p.id === ids[0]));
  else { paintGroup(group); paintDetail(); }
}

/** 즐겨찾기한 사진은 남길 사진이므로 버림이었다면 남김으로 바꾼다. */
async function starPhoto(group, photo) {
  const c = clean;
  if (!photo.favorite && !group.keeps.get(photo.id)) setKeep(group, [photo.id], true);
  await toggleFavorite(photo, () => {
    c.favorites += photo.favorite ? 1 : -1;
    if (clean !== c) return;
    if (c.groups.includes(group)) paintGroup(group);
    paintSummary();
    if (c.current === group) paintDetail();
  });
}

function paintGroup(group) {
  const c = clean;
  group.node.classList.toggle("current", c.current === group);
  group.node.classList.toggle("reviewed", reviewed.has(reviewKey(group)));
  group.node.hidden = Boolean(group.done);
  group.tiles.forEach((t, i) => t.paint(c.current === group && group.index === i));
  const day = c.days.get(group.day);
  const left = day.groups.filter((g) => !g.done);
  day.node.hidden = !left.length;
  const drop = dropCount(left);
  const here = group.day === UNKNOWN ? "이 구역" : "이 날";
  day.button.textContent = drop ? `${here} ${number(drop)}장 버리기` : `${here} 모두 남기기`;
}
function paintSummary() {
  const c = clean;
  c.saveAll.hidden = !c.favorites;
  c.saveAll.textContent = `★ 즐겨찾기 ${number(c.favorites)}장 다운로드`;
  const all = chronological(c), done = sum(all, "done"), total = done + sum(all, "remaining");
  c.summary.replaceChildren(...(total ? [
    el("strong", {}, binLabel(dated(c).length ? all.filter((m) => m.month !== UNKNOWN) : all)),
    // 하나라도 남았으면 100%로 올림하지 않는다
    ` 묶음 ${number(total)}개 중 ${number(done)}개 완료 (${Math.floor(done / total * 100)}%)`,
    // 적용 버튼이 나타날 때 줄이 밀리지 않게 자리를 내준다
    c.removable && !reviewed.size ? el("span", { class: "muted saving" }, ` 추천대로 하면 ${number(c.removable)}장, ${bytes(c.bytes)} 감소`) : "",
  ] : []));
  const drop = dropCount([...reviewed.values()]);
  c.apply.hidden = !reviewed.size;
  c.apply.replaceChildren(`검토한 ${number(reviewed.size)}묶음 적용`, el("span", { class: "saving" }, ` (${number(drop)}장 버리기)`), hint("⇧F"));
  c.undo.disabled = !undoStack.length;
  saveDraftsSoon();
}

/** align: 스크롤로 고른 경우에는 사용자가 움직이는 중인 축을 건드리지 않는다. */
function focusGroup(group, index = group.index, align = { row: true, strip: true }) {
  const c = clean, before = c.current;
  c.current = group;
  group.index = index;
  photos = group.items;
  if (before && before !== group) paintGroup(before);
  paintGroup(group);
  if (align.row) c.list.scrollTop = dockTop(group);
  if (align.strip) alignStrip(group);
  paintDetail();
  c.target = null;
  state.cleanMonth = group.day.slice(0, 7);
  markTimeline();
  fill();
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

/** 이 묶음이 맨 위(붙어 있는 날짜 줄에서 8px 아래)에 오는 스크롤 위치 */
const dockTop = (group) => group.node.offsetTop - group.head.offsetHeight - 8;

/** 세로: 지금 줄이 30% 넘게 밀려 올라가면 다음 묶음으로 넘어가고, 멈추면 그 줄이 맨 위에 붙는다. */
function followList(c) {
  const { list, stage } = c;
  let lastTop = 0;
  const track = () => {
    if (clean !== c || !c.current) return;
    const top = list.scrollTop;
    if (Math.abs(top - lastTop) < 1) return;
    const edge = top > lastTop ? 0.3 : 0.7;
    lastTop = top;
    const open = openGroups();
    const next = open.find((g, i) => {
      const from = dockTop(g), to = open[i + 1] ? dockTop(open[i + 1]) : from + g.node.offsetHeight;
      return from + (to - from) * edge > top;
    }) ?? open.at(-1);
    if (next && next !== c.current) focusGroup(next, next.index, { strip: true });
  };
  list.addEventListener("scroll", onFrame(track));
  onScrollEnd(list, (event) => {
    if (event && event.target !== list) return;
    track();  // scrollend는 예약된 track보다 먼저 올 수 있다
    if (clean !== c || !c.current || c.current.done) return;
    const target = dockTop(c.current);
    if (Math.abs(list.scrollTop - target) > 1) list.scrollTo({ top: target, behavior: "smooth" });
  });
  // 큰 사진 위에서 휠을 돌려도 같은 동작을 한다
  let sideways = 0;
  stage.addEventListener("wheel", (event) => {
    const group = c.current;
    if (!group || event.ctrlKey) return;
    event.preventDefault();
    const unit = event.deltaMode === 1 ? 20 : 1;
    const [x, y] = event.shiftKey && !event.deltaX ? [event.deltaY, 0] : [event.deltaX, event.deltaY];
    if (Math.abs(x) <= Math.abs(y)) return list.scrollBy({ top: y * unit });
    sideways += x * unit;  // 트랙패드는 잘게 나눠 보내므로 모아서 한 칸씩 옮긴다
    if (Math.abs(sideways) < 60) return;
    const index = group.index + Math.sign(sideways);
    sideways = 0;
    if (group.items[index]) focusGroup(group, index);
  }, { passive: false });
  // 손가락으로 좌우로 밀면 사진, 위아래로 밀면 묶음이 바뀐다. 확대해 보는 동안에는 화면 이동에 양보한다
  const zoomed = () => (window.visualViewport?.scale ?? 1) > 1.05;
  let from = null;
  stage.addEventListener("pointerdown", (event) => {
    stage.classList.toggle("zoomed", zoomed());
    from = event.pointerType === "touch" && event.isPrimary && !zoomed() && event.target.tagName !== "VIDEO"
      ? { x: event.clientX, y: event.clientY } : null;
  });
  stage.addEventListener("pointercancel", () => { from = null; });
  stage.addEventListener("pointerup", guard(async (event) => {
    if (!from || !event.isPrimary || !c.current || c.busy || zoomed()) return;
    const x = event.clientX - from.x, y = event.clientY - from.y;
    from = null;
    if (Math.max(Math.abs(x), Math.abs(y)) < 40) return;
    if (Math.abs(y) > Math.abs(x)) return y < 0 ? later() : step(-1);
    const index = c.current.index - Math.sign(x);
    if (c.current.items[index]) focusGroup(c.current, index);
  }));
  new ResizeObserver(() => {
    if (clean !== c || !c.current || c.current.done) return;
    openGroups().forEach(placeReel);
    list.scrollTop = dockTop(c.current);
    alignStrip(c.current);
  }).observe(list);
}

function placeReel({ node, reel }) {
  const room = Math.max(0, reel.scrollWidth - reel.parentNode.clientWidth);
  reel.style.transform = `translateX(${-Math.min(node.scrollLeft, room)}px)`;
}
function alignStrip(group) {
  group.node.scrollLeft = group.index * STEP;
  placeReel(group);
}
/** 가로: 스크롤 한 칸이 사진 한 장이다. 칸 맞춤은 CSS scroll-snap이 한다. */
function followStrip(group) {
  const strip = group.node;
  let touched = false;  // 화면 배치 때문에 생긴 스크롤로 다른 묶음이 선택되지 않게 한다
  for (const type of ["wheel", "pointerdown", "touchstart"]) {
    strip.addEventListener(type, (event) => {
      touched = type !== "wheel" || event.shiftKey || Math.abs(event.deltaX) > Math.abs(event.deltaY);
    }, { passive: true });
  }
  strip.addEventListener("scroll", onFrame(() => {
    if (!clean || group.done || !strip.isConnected) return;
    placeReel(group);
    if (clean.current !== group && !touched) return;
    const index = Math.max(0, Math.min(group.items.length - 1, Math.round(strip.scrollLeft / STEP)));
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
    c.stage.style.backgroundImage = `url("${thumbUrl(photo)}")`;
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
    el("strong", {}, ids.length < 2 ? "비슷한 사진 없음" : `${group.exact ? "같은 파일" : "비슷한 사진"} ${ids.length}장 중 ${group.index + 1}번째`),
    el("span", { class: "muted caption" }, [photo.path, photo.date_source === "mtime" ? `수정일 ${photo.taken_at.slice(0, 10)}` : photo.taken_at.slice(11), photo.width && `${photo.width}×${photo.height}`, bytes(photo.size), badge(photo)].filter(Boolean).join(" · ")),
    ...(photo.reasons.length ? [el("span", {}, photo.reasons.join(", "))] : []),
    el("button", { class: "link push", "data-keys": true, title: "이 사진의 원본을 내려받습니다", onclick: () => download(`photos/${photo.id}/download`) }, "다운로드"));
  c.actions.replaceChildren(
    el("button", { class: `keep-toggle ${kept ? "keep" : ""}`, "aria-pressed": String(kept),
      onclick: () => setKeep(group, [photo.id], !kept) }, kept ? "남김" : "버림", hint("Space")),
    el("button", { class: `star-toggle ${photo.favorite ? "on" : ""}`, "data-keys": true, "aria-label": "즐겨찾기", "aria-pressed": String(photo.favorite),
      onclick: guard(() => starPhoto(group, photo)) }, star(photo.favorite), el("span", { class: "word" }, " 즐겨찾기"), hint("S")),
    el("button", { class: "danger", onclick: () => setKeep(group, ids, false) }, "전부 버림", hint("D")),
    el("button", { onclick: () => setKeep(group, ids, true) }, "전부 남김", hint("E")),
    el("button", { class: "later touch-only push", onclick: guard(later) }, "다음"),
    el("button", { class: "primary push", onclick: guard(() => resolve([group])) },
      ids.length < 2 ? (keep ? "남기고 다음" : "버리고 다음") : !drop ? `${keep}장 모두 남기고 다음` : !keep ? `${drop}장 모두 버리고 다음` : `${keep}장 남기고 ${drop}장 버리기`, hint("F")));
}

/** 적용은 나중에 한꺼번에 하기로 하고 다음 묶음으로 */
function later() {
  setReviewed(clean.current, true);
  return step(1);
}
/** 다음(1)이나 이전(-1) 묶음으로. 끝까지 갔으면 건너뛴 첫 묶음으로 돌아온다. */
async function step(direction) {
  const c = clean;
  const at = c.groups.indexOf(c.current);
  const seek = () => direction > 0
    ? c.groups.slice(at + 1).find((g) => !g.done) : c.groups.slice(0, at).findLast((g) => !g.done);
  while (!seek() && nextMonth(direction) >= 0) {
    await extend(direction);
    if (clean !== c) return;
  }
  const next = seek();
  if (next) return focusGroup(next);
  if (direction < 0 && !c.current.done) return;
  if (reviewed.size) toast(`목록 끝입니다. '검토한 ${number(reviewed.size)}묶음 적용'(Shift+F)으로 한꺼번에 정리할 수 있습니다.`);
  const month = c.months.find((m) => m.remaining > 0);
  if (month) await jump(month);
  else await render();
}

const tally = (groups, sign) => {
  const drops = groups.flatMap((g) => g.items.filter((p) => !p.keep));
  for (const g of groups) {
    const month = monthOf(g);
    month.remaining = Math.max(0, month.remaining + sign);
    month.done = Math.max(0, month.done - sign);
  }
  clean.favorites += sign * groups.flatMap((g) => g.items.filter((p) => p.favorite && !g.keeps.get(p.id))).length;
  clean.removable += sign * drops.length;
  clean.bytes += sign * drops.reduce((sum, p) => sum + p.size, 0);
};

async function resolve(groups) {
  const c = clean;
  if (c.busy || !groups.length) return;
  c.busy = true;
  try {
    const pick = (g, value) => [...g.keeps].filter(([, k]) => k === value).map(([id]) => id);
    const result = await post("groups/resolve", { groups: groups.map((g) => ({ keep: pick(g, true), trash: pick(g, false) })) });
    const wasReviewed = groups.filter((g) => reviewed.delete(reviewKey(g)));
    undoStack.push({ token: c.token, groups, reviewed: wasReviewed, restore: result.done, unkeep: result.newly_kept, reviews: result.reviews });
    for (const id of groups.flatMap((g) => [...g.keeps.keys()])) overrides.delete(id);
    if (clean !== c || c.token !== renderToken) return;
    if (result.errors.length) { report(result, "휴지통으로 옮겼습니다"); return await render(); }
    for (const g of groups) {
      g.done = true;
      if (c.groups.includes(g)) paintGroup(g);
    }
    tally(groups, -1);
    paintSummary();
    paintTimeline();
    if (c.current.done) await step(1);
    else focusGroup(c.current);
    c.detail.focus();
  } finally { c.busy = false; }
}

async function undo() {
  const c = clean;
  if (c.busy || !undoStack.length) return;
  c.busy = true;
  try {
    const last = undoStack.pop();
    const result = await post("groups/undo", { restore: last.restore, unkeep: last.unkeep, reviews: last.reviews });
    toast(result.errors.length ? `${result.errors.length}장은 되돌리지 못했습니다: ${result.errors[0].message}` : "되돌렸습니다");
    if (clean !== c || c.token !== renderToken) return;
    if (last.token !== c.token || !last.groups || result.errors.length) return await render();
    const here = last.groups.every((g) => c.groups.includes(g));  // 그 사이 다른 달로 옮겨 갔으면 목록에 없다
    for (const g of last.groups) {
      g.done = false;
      for (const [id, keep] of g.keeps) overrides.set(id, keep);
      if (last.reviewed.includes(g)) reviewed.set(reviewKey(g), g);
    }
    if (here) last.groups.forEach(paintGroup);
    tally(last.groups, 1);
    paintSummary();
    paintTimeline();
    if (here) focusGroup(last.groups[0]);
    else await jump(monthOf(last.groups[0]), true);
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
    undoStack.push({ restore: result.done, unkeep: result.newly_kept, reviews: result.reviews });
    report(result, "휴지통으로 옮겼습니다");
    if (result.skipped) toast(`${number(result.done.length)}장을 휴지통으로 옮겼습니다. ${number(result.skipped)}묶음은 아직 원본을 읽는 중이라 남겨 두었습니다.`);
    overrides.clear();
    reviewed.clear();
    await render();
  } finally { c.busy = false; }
}

document.addEventListener("keydown", guardKeys);
// 아직 서버에 저장되지 않은 내용이 있을 때만 브라우저가 한 번 묻게 한다
addEventListener("beforeunload", (event) => { if (draftsPending()) { saveDrafts().catch(() => {}); event.preventDefault(); } });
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
    ArrowUp: () => step(-1),
    ArrowDown: () => event.repeat ? step(1) : later(),  // 꾹 눌러 훑고 지나간 묶음은 세지 않는다
    d: () => setKeep(group, group.items.map((p) => p.id), false),
    e: () => setKeep(group, group.items.map((p) => p.id), true),
    " ": () => setKeep(group, [group.items[index].id], !group.keeps.get(group.items[index].id)),
    s: () => !event.repeat && starPhoto(group, group.items[index]),
    f: () => !event.repeat && resolve(event.shiftKey ? [...reviewed.values()] : [group]),
    z: () => !event.repeat && undo(),
    Enter: () => {},  // 사진을 누른 뒤의 Enter가 그 버튼을 다시 누르지 않게 막기만 한다
  };
  // 한글 입력 상태에서도 같은 자리의 키로 동작한다
  const key = { KeyZ: "z", KeyE: "e", KeyD: "d", KeyF: "f", KeyS: "s" }[event.code] ?? event.key;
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
    items.length > 0 && el("div", { class: "photos loose" }, el("div", { class: "grid" }, items.map(tile))) || "");
}

// ---------------------------------------------------------------- 크게 보기

function openViewer(photo) {
  const viewer = $("#viewer");
  const index = photos.findIndex((p) => p.id === photo.id);
  const src = `/api/photos/${photo.id}/full?v=${photo.version}`;
  const media = photo.kind === "video" ? el("video", { src, controls: true, autoplay: true }) : el("img", { src, alt: fileName(photo) });
  media.addEventListener("error", () => media.replaceWith(el("p", {}, "브라우저에서 이 파일을 열 수 없습니다.")));
  const move = (step) => photos[index + step] && openViewer(photos[index + step]);
  const favorite = el("button", { onclick: guard(() => toggleFavorite(photo, paintFavorite)) });
  const paintFavorite = () => {
    favorite.className = `star-toggle ${photo.favorite ? "on" : ""}`;
    favorite.setAttribute("aria-pressed", String(photo.favorite));
    favorite.replaceChildren(star(photo.favorite), " 즐겨찾기");
    $(`.tile[data-id="${photo.id}"]`)?.classList.toggle("favorite", photo.favorite);
  };
  paintFavorite();
  const row = (label, value) => value ? [el("dt", {}, label), el("dd", {}, value)] : [];
  viewer.replaceChildren(
    el("div", { class: "stage" }, media),
    el("div", { class: "info" },
      el("div", { class: "row" },
        el("button", { onclick: () => move(-1), disabled: index <= 0 }, "이전"),
        el("button", { onclick: () => move(1), disabled: index >= photos.length - 1 }, "다음"),
        el("button", { onclick: () => viewer.close() }, "닫기")),
      state.tab !== "trash" && el("div", { class: "row" }, favorite,
        el("button", { onclick: () => download(`photos/${photo.id}/download`) }, "다운로드")),
      el("dl", {},
        row("촬영", photo.taken_at.replace("T", " ") + (DATE_SOURCE[photo.date_source] ?? "")),
        row("파일", photo.path), row("함께 관리되는 파일", photo.companions.join(", ")),
        row("크기", [photo.width && `${photo.width}×${photo.height}`, bytes(photo.size)].filter(Boolean).join(" · ")),
        row("카메라", photo.camera), row("문제", photo.error),
        photo.tags.length ? [el("dt", {}, "태그"), el("dd", { class: "chips" }, photo.tags.map((t) =>
          el("button", { class: "chip", onclick: () => {
            viewer.close();
            browse({ tag: t });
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
  await saveDrafts();
  switchLibrary(id);
  await loadLibraries();
  await startScan();
});

// ---------------------------------------------------------------- 스캔과 전체 화면

function switchLibrary(id) {
  Object.assign(state, { library: id, tag: null, uncertain: false, favorite: false, bucket: null, cleanMonth: null });
  selected.clear();
  overrides.clear();
  reviewed.clear();
  drafts.saved = new Map();  // 앞 폴더의 검토 내용은 서버에 그대로 둔다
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
/** 속도가 들쭉날쭉한 초반에는 어림하지 않는다. */
function timeLeft({ done, total, elapsed }) {
  if (done < 30 || elapsed < 15) return "";
  const minutes = Math.ceil((total - done) * elapsed / done / 60);
  return `, 약 ${minutes < 60 ? `${minutes}분` : `${Math.floor(minutes / 60)}시간 ${minutes % 60}분`} 남음`;
}
$("#stop-scan").onclick = guard(async () => {
  await post("scan/stop");
  $("#stop-scan").disabled = true;
});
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
  if (!status.running) $("#stop-scan").disabled = false;
  if (status.running) {
    pollScan.active = true;
    const meter = bar.querySelector("progress");
    if (status.total) { meter.max = status.total; meter.value = status.done; } else meter.removeAttribute("value");
    bar.querySelector("span").textContent = status.phase + (status.total ? ` ${number(status.done)} / ${number(status.total)}${timeLeft(status)}` : "");
    scanTimer = setTimeout(pollScan, 700);
  } else if (pollScan.active) {
    pollScan.active = false;
    const s = status.summary;
    toast(status.error ?? (s.stopped ? `스캔을 멈췄습니다. ${number(s.remaining)}개가 남았고, 다시 스캔하면 이어서 합니다`
      : `스캔 완료: ${number(s.total)}개 중 ${number(s.analyzed)}개 분석`) +
      (s.errors ? `, ${number(s.errors)}개는 미리보기 불가` : "") + (s.unreadable ? `, ${number(s.unreadable)}곳은 읽지 못함` : ""));
    await render();
  }
}
$("#scan").onclick = guard(startScan);
$("#library").onchange = guard(async (event) => {
  await saveDrafts();
  switchLibrary(+event.target.value);
  await render();
});
$("#remove-library").onclick = guard(async () => {
  if (!confirm("이 폴더의 색인과 직접 단 태그를 지웁니다. 사진 파일은 그대로 남습니다. 계속할까요?")) return;
  await api(`libraries/${state.library}`, { method: "DELETE" });
  await render();
});
const paintTheme = () => $("#theme").setAttribute("aria-pressed", String(document.documentElement.dataset.theme === "dark"));
$("#theme").onclick = () => {
  const root = document.documentElement;
  root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
  localStorage.setItem("theme", root.dataset.theme);
  paintTheme();
};
paintTheme();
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
