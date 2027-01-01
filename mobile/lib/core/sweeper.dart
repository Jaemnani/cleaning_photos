import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';

import 'fingerprint.dart';
import 'grouping.dart';
import 'photo.dart';
import 'store.dart';

class Day {
  Day(this.date, this.photos);
  final DateTime date;
  final List<Photo> photos;
  List<Group>? groups; // 아직 비교하지 않았으면 null
}

class Month {
  Month(this.date);
  final DateTime date;
  int photos = 0; // 비교할 사진
  int open = 0; // 아직 정리하지 않은 묶음에 든 사진
  int waiting = 0; // 아직 비교하지 않은 사진
}

String monthKey(DateTime d) => '${d.year}-${d.month.toString().padLeft(2, '0')}';

enum ApplyResult { nothing, done, cancelled }

/// 사진첩을 날짜순으로 비교하면서, 끝난 날부터 바로 정리할 수 있게 한다.
class Sweeper extends ChangeNotifier {
  Sweeper(this.source, this.store, this.fingerprint);

  final PhotoSource source;
  final Store store;
  final Future<Fingerprint?> Function(Uint8List jpeg) fingerprint;

  Access access = Access.unknown;
  bool ready = false;
  String? error;
  List<Day> days = []; // 정리할 순서
  List<Month> months = []; // 늘 과거부터
  List<Group> groups = [];
  Group? current;
  int photoIndex = 0;
  int total = 0, analyzed = 0, failed = 0;
  DateTime? target; // 타임라인에서 눌렀지만 아직 비교가 끝나지 않은 달
  bool applying = false;

  int _run = 0;
  bool _dirty = false, _disposed = false;

  Sensitivity get sensitivity => Sensitivity.values.byName(store.sensitivity);
  bool get analyzing => analyzed < total;
  int get doneGroups => store.done.values.fold(0, (a, b) => a + b);

  Future<void> start() async {
    await store.load();
    source.onChange(() => _dirty = true);
    access = await source.access();
    if (_allowed) {
      await reload();
    } else {
      ready = true;
      notifyListeners();
    }
  }

  bool get _allowed => access == Access.full || access == Access.limited;

  Future<void> askAccess() async {
    access = await source.access(ask: true);
    if (_allowed) await reload();
    notifyListeners();
  }

  Future<void> pickMore() async {
    await source.pickMore();
    await reload();
  }

  /// 다른 앱에서 돌아왔을 때. 권한이나 사진첩이 바뀌었으면 다시 읽는다.
  Future<void> resumed() async {
    if (applying) return;
    final before = access;
    access = await source.access();
    if (_allowed && (_dirty || before != access)) {
      await reload();
    } else if (before != access) {
      notifyListeners();
    }
  }

  Future<void> reload() async {
    _dirty = false;
    final List<Photo> photos;
    try {
      photos = await source.list();
      error = null;
    } on Object catch (e) {
      error = '사진첩을 읽지 못했습니다: $e';
      ready = true;
      notifyListeners();
      return;
    }
    _photos = photos;
    _arrange();
  }

  List<Photo> _photos = [];

  void _arrange() {
    final byDay = <DateTime, List<Photo>>{};
    for (final p in _photos) {
      (byDay[DateTime(p.taken.year, p.taken.month, p.taken.day)] ??= []).add(p);
    }
    days = [
      for (final e in byDay.entries)
        if (e.value.length > 1) Day(e.key, e.value..sort((a, b) => a.taken.compareTo(b.taken))),
    ]..sort((a, b) => a.date.compareTo(b.date));
    if (store.newestFirst) days = days.reversed.toList();
    total = days.fold(0, (n, d) => n + d.photos.length);
    analyzed = failed = 0;
    ready = true;
    _refresh();
    unawaited(_analyze(++_run));
  }

  // ---- 비교

  Future<void> _analyze(int run) async {
    final clock = Stopwatch()..start();
    final shown = Stopwatch()..start();
    bool stale() => run != _run || _disposed;
    while (!stale()) {
      final pending = days.where((d) => d.groups == null);
      // 보고 있던 날, 타임라인에서 누른 달, 나머지 순서로 비교한다
      final day =
          pending.where(_awaited).firstOrNull ??
          pending.where((d) => target != null && monthKey(d.date) == monthKey(target!)).firstOrNull ??
          pending.firstOrNull;
      if (day == null) break;
      final missing = day.photos.where((p) => store.prints[p.id]?.$1 != p.modified).toList();
      var next = 0;
      Future<void> worker() async {
        while (!stale() && next < missing.length) {
          final p = missing[next++];
          Fingerprint? print;
          try {
            final jpeg = await source.image(p.id, 512, exact: true);
            print = jpeg == null ? null : await fingerprint(jpeg);
          } on Object {
            print = null; // iCloud에서 받지 못한 사진 등. 저장하지 않으므로 다음에 다시 해본다
          }
          if (stale()) return;
          print == null ? failed++ : store.addPrint(p.id, p.modified, print);
        }
      }

      await Future.wait([for (var i = 0; i < math.min(4, missing.length); i++) worker()]);
      if (stale()) return;
      day.groups = _group(day);
      analyzed += day.photos.length;
      if (missing.isNotEmpty) unawaited(store.savePrints());
      if (shown.elapsedMilliseconds > 250 ||
          _awaited(day) ||
          day.groups!.isNotEmpty && (current == null || target != null && monthKey(day.date) == monthKey(target!))) {
        _refresh();
        shown.reset();
      }
      if (clock.elapsedMilliseconds > 8) {
        await Future<void>.delayed(Duration.zero); // 화면이 멈추지 않게 쉬어 간다
        clock.reset();
      }
    }
    if (!stale()) _refresh();
  }

  /// 사진첩을 다시 읽은 뒤, 보고 있던 묶음이 든 날인지
  bool _awaited(Day d) => current != null && d.date == current!.day && !groups.contains(current);

  List<Group> _group(Day day) => groupDay(
    day.date,
    day.photos,
    {
      for (final p in day.photos)
        if (store.prints[p.id] case (final m, final f) when m == p.modified) p.id: f,
    },
    sensitivity,
    store.kept,
  );

  void _refresh() {
    if (_disposed) return;
    groups = [for (final d in days) ...?d.groups];
    final byMonth = <String, Month>{};
    for (final d in days) {
      final m = byMonth[monthKey(d.date)] ??= Month(DateTime(d.date.year, d.date.month));
      m.photos += d.photos.length;
      if (d.groups == null) m.waiting += d.photos.length;
      for (final g in d.groups ?? const <Group>[]) {
        m.open += g.items.length;
      }
    }
    months = byMonth.values.toList()..sort((a, b) => a.date.compareTo(b.date));

    // 묶음을 새로 만들었어도 보던 사진을 계속 본다
    final goal = target;
    if (goal != null) {
      final found = groups.where((g) => monthKey(g.day) == monthKey(goal)).firstOrNull;
      if (found != null) {
        target = null;
        _select(found);
      } else if (!days.any((d) => d.groups == null && monthKey(d.date) == monthKey(goal))) {
        target = null;
      }
    }
    if (!groups.contains(current)) {
      final id = photo?.photo.id, old = current;
      final same = id == null ? null : groups.where((g) => g.ids.contains(id)).firstOrNull;
      if (same != null) {
        _select(same, math.max(0, same.items.indexWhere((i) => i.photo.id == id)));
      } else if (!days.any((d) => d.groups == null && _awaited(d))) {
        // 정리해서 사라졌으면 그다음 날짜부터 이어간다
        final sign = store.newestFirst ? -1 : 1;
        _select(
          old == null
              ? groups.firstOrNull
              : groups.where((g) => g.day.compareTo(old.day) * sign >= 0).firstOrNull ?? groups.lastOrNull,
        );
      }
    }
    notifyListeners();
  }

  // ---- 고르기

  GroupItem? get photo => current?.items[photoIndex];
  bool keeps(GroupItem item) => store.decisions[item.photo.id] ?? item.recommended;
  bool reviewed(Group g) => g.ids.every(store.decisions.containsKey);
  Iterable<Group> get reviewedGroups => groups.where(reviewed);
  int keepCount(Group g) => g.items.where(keeps).length;

  void _select(Group? group, [int index = 0]) {
    current = group;
    photoIndex = index;
  }

  void select(Group group, [int index = 0]) {
    if (group == current && index == photoIndex) return;
    target = null;
    _select(group, index);
    notifyListeners();
  }

  void stepPhoto(int by) {
    final g = current;
    if (g == null) return;
    final i = photoIndex + by;
    if (i >= 0 && i < g.items.length) select(g, i);
  }

  /// 목록의 끝이면 false
  bool stepGroup(int by) {
    final now = current == null ? -1 : groups.indexOf(current!), i = now + by;
    if (now < 0 || i < 0 || i >= groups.length) return false;
    select(groups[i]);
    return true;
  }

  /// 지금 보이는 선택 그대로 검토한 것으로 하고 다음 묶음으로 간다.
  bool confirmAndNext() {
    final g = current;
    if (g == null) return false;
    _decide(g, keeps);
    return stepGroup(1);
  }

  void toggle() {
    final item = photo;
    if (item == null) return;
    final value = !keeps(item);
    _decide(current!, (i) => i == item ? value : keeps(i));
  }

  void setAll(bool keep) {
    if (current case final g?) _decide(g, (_) => keep);
  }

  void _decide(Group g, bool Function(GroupItem) keep) {
    store.decisions.addAll({for (final i in g.items) i.photo.id: keep(i)});
    _saveSoon();
    notifyListeners();
  }

  Timer? _timer;
  void _saveSoon() {
    _timer?.cancel();
    _timer = Timer(const Duration(milliseconds: 400), flush);
  }

  Future<void> flush() {
    _timer?.cancel();
    _timer = null;
    return store.saveState();
  }

  Future<void> toggleFavorite() async {
    final item = photo?.photo;
    if (item == null) return;
    final value = !item.favorite;
    await source.setFavorite(item.id, value);
    item.favorite = value;
    if (value && current != null && store.decisions[item.id] == false) {
      store.decisions[item.id] = true; // 즐겨찾기한 사진은 버리지 않는다
      _saveSoon();
    }
    _regroup();
  }

  void jump(Month month) {
    target = month.date;
    _refresh();
  }

  void setOrder({required bool newestFirst}) {
    if (store.newestFirst == newestFirst) return;
    store.newestFirst = newestFirst;
    days = days.reversed.toList();
    _saveSoon();
    _select(null);
    target = null;
    _refresh();
  }

  void setSensitivity(Sensitivity value) {
    store.sensitivity = value.name;
    _saveSoon();
    _regroup();
  }

  void _regroup() {
    for (final d in days) {
      if (d.groups != null) d.groups = _group(d);
    }
    _refresh();
  }

  // ---- 적용

  (int groups, int trash) get pending {
    var n = 0, trash = 0;
    for (final g in reviewedGroups) {
      n++;
      trash += g.items.length - keepCount(g);
    }
    return (n, trash);
  }

  /// 검토한 묶음만 정리한다. 시스템 확인 창에서 취소하면 아무것도 바꾸지 않는다.
  Future<(ApplyResult, int)> apply() async {
    final chosen = reviewedGroups.toList();
    if (applying || chosen.isEmpty) return (ApplyResult.nothing, 0);
    applying = true;
    notifyListeners();
    try {
      final trash = <String>{}, keep = <String>{};
      for (final g in chosen) {
        for (final i in g.items) {
          (keeps(i) ? keep : trash).add(i.photo.id);
        }
      }
      if (trash.isNotEmpty && !await source.delete(trash.toList())) {
        return (ApplyResult.cancelled, 0);
      }
      store.kept.addAll(keep);
      for (final g in chosen) {
        g.ids.forEach(store.decisions.remove);
        store.done.update(monthKey(g.day), (n) => n + 1, ifAbsent: () => 1);
      }
      _photos.removeWhere((p) => trash.contains(p.id));
      for (final d in days) {
        final before = d.photos.length;
        d.photos.removeWhere((p) => trash.contains(p.id));
        total -= before - d.photos.length;
        if (d.groups != null) analyzed -= before - d.photos.length;
      }
      _regroup();
      await flush();
      return (ApplyResult.done, trash.length);
    } finally {
      applying = false;
      if (!_disposed) notifyListeners();
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _timer?.cancel();
    super.dispose();
  }
}
