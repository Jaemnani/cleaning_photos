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

async function renderClean(view, token, offset = 0) {
  const query = { library_id: state.library, sensitivity: state.sensitivity, keep: state.keep, exact_only: state.exactOnly };
  const data = await api("groups", { ...query, offset, limit: 30 });
  if (token !== renderToken) return;

  if (!offset) {
    photos = [];
    const option = (value, label, now) => el("option", { value, selected: String(now) === String(value) }, label);
    const change = (key, parse = (v) => v) => (event) => {
      state[key] = parse(event.target.value); overrides.clear(); render();
    };
    const exact = el("input", { type: "checkbox", onchange: () => {
      state.exactOnly = exact.checked; overrides.clear(); render();
    } });
    exact.checked = state.exactOnly;
    view.replaceChildren(
      el("div", { class: "bar" },
        el("label", {}, "비슷함 기준 ", el("select", { onchange: change("sensitivity") },
          option("strict", "엄격 (거의 같은 사진만)", state.sensitivity), option("normal", "보통", state.sensitivity),
          option("loose", "느슨 (많이 묶기)", state.sensitivity))),
        el("label", {}, "묶음마다 남길 장수 ", el("select", { onchange: change("keep", Number) },
          [1, 2, 3, 5].map((n) => option(n, `${n}장`, state.keep)))),
        el("label", {}, exact, " 완전히 같은 파일만"),
        el("button", { class: "quiet", onclick: guard(async () => {
          await post(`libraries/${state.library}/reset-reviews`);
          await render();
        }) }, "검토한 묶음 다시 보기"),
        data.total > 0 && el("button", { class: "primary push", onclick: guard(applyAll) }, "추천대로 모두 정리")),
      el("p", {}, data.total
        ? `묶음 ${number(data.total)}개에서 ${number(data.removable)}장, ${bytes(data.removable_bytes)}를 줄일 수 있습니다. 정리한 사진은 휴지통으로 옮겨집니다.`
        : "정리할 비슷한 사진이 없습니다."));
  }
  view.querySelector(".more")?.remove();
  for (const group of data.groups) view.append(groupCard(group));
  photos.push(...data.groups.flatMap((g) => g.items));
  const next = offset + data.groups.length;
  if (next < data.total) {
    view.append(el("button", { class: "more", onclick: guard(() => renderClean(view, renderToken, view.querySelectorAll(".group").length)) },
      `더 보기 (${number(data.total - next)}개 남음)`));
  }

  async function applyAll() {
    if (!confirm("아직 화면에 불러오지 않은 묶음까지 포함해, 모든 묶음의 나머지 사진을 휴지통으로 옮깁니다. 계속할까요?")) return;
    const pick = (value) => [...overrides].filter(([, keep]) => keep === value).map(([id]) => id);
    report(await post("groups/resolve-all", { ...query, override_keep: pick(true), override_trash: pick(false) }), "휴지통으로 옮겼습니다");
    overrides.clear();
    await render();
  }
}

function groupCard(group) {
  const keeps = new Map(group.items.map((p) => [p.id, overrides.get(p.id) ?? p.keep]));
  const apply = el("button", { class: "primary" });
  const sync = () => {
    const drop = [...keeps.values()].filter((k) => !k).length;
    apply.textContent = drop ? `${drop}장 휴지통으로` : "모두 남기기";
  };
  const paints = [];
  const cards = group.items.map((photo) => {
    const toggle = el("button", { class: "toggle", onclick: () => {
      keeps.set(photo.id, !keeps.get(photo.id));
      overrides.set(photo.id, keeps.get(photo.id));
      paint(); sync();
    } });
    const card = el("div", { class: "card" },
      el("button", { class: "shot", "aria-label": `${fileName(photo)} 크게 보기`, onclick: () => openViewer(photo) }, image(photo)),
      toggle,
      el("div", { class: "meta" }, photo.path,
        el("div", { class: "muted" }, [photo.taken_at.slice(11), photo.width && `${photo.width}×${photo.height}`, bytes(photo.size), badge(photo)].filter(Boolean).join(" · ")),
        photo.reasons.length > 0 && el("div", {}, photo.reasons.join(", "))));
    const paint = () => {
      const keep = keeps.get(photo.id);
      card.classList.toggle("keep", keep);
      toggle.textContent = keep ? "남김" : "버림";
      toggle.setAttribute("aria-pressed", String(keep));
    };
    paint();
    paints.push(paint);
    return card;
  });
  const node = el("article", { class: "group" });
  const resolve = guard(async () => {
    const ids = (value) => [...keeps].filter(([, keep]) => keep === value).map(([id]) => id);
    if (!ids(true).length && !confirm("이 묶음의 사진을 한 장도 남기지 않습니다. 계속할까요?")) return;
    node.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    try {
      const result = await post("groups/resolve", { keep: ids(true), trash: ids(false) });
      report(result, "휴지통으로 옮겼습니다");
      for (const id of keeps.keys()) overrides.delete(id);
      node.remove();
      if (result.errors.length || !document.querySelector(".group")) await render();
    } finally {
      node.querySelectorAll("button").forEach((b) => { b.disabled = false; });
    }
  });
  apply.addEventListener("click", resolve);
  sync();
  node.append(el("div", { class: "group-head" },
    el("h2", {}, longDay(group.day)), el("span", { class: "muted" }, `${group.exact ? "같은 파일" : "비슷한 사진"} ${group.items.length}장`),
    el("div", { class: "push" },
      el("button", { class: "danger", onclick: () => {
        for (const id of keeps.keys()) { keeps.set(id, false); overrides.set(id, false); }
        paints.forEach((paint) => paint());
        sync();
      } }, "전부 버림 선택"),
      el("button", { onclick: (event) => { for (const id of keeps.keys()) keeps.set(id, true); resolve(event); } }, "모두 남기기"), apply)),
    el("div", { class: "cards" }, cards));
  return node;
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
