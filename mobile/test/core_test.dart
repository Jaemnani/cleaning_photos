import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:photo_sweep/core/fingerprint.dart';
import 'package:photo_sweep/core/grouping.dart';
import 'package:photo_sweep/core/photo.dart';
import 'package:photo_sweep/core/store.dart';
import 'package:photo_sweep/core/sweeper.dart';

import 'fakes.dart';

void main() {
  late Directory folder;
  setUp(() => folder = Directory.systemTemp.createTempSync('sweep'));
  tearDown(() => folder.deleteSync(recursive: true));

  test('같은 장면은 흐려도 가깝고 다른 장면은 멀다', () {
    expect(hashDistance(scene(1), scene(1)), 0);
    expect(hashDistance(scene(1), scene(1, blur: 2)), lessThan(20));
    expect(hashDistance(scene(1), scene(2)), greaterThan(40));
    expect(scene(1).sharpness, greaterThan(scene(1, blur: 2).sharpness));
  });

  test('비슷한 사진을 묶고 선명한 것과 즐겨찾기를 남기라고 추천한다', () {
    final t = DateTime(2024, 5, 1, 10);
    final photos = [photo('a', t), photo('b', t.add(const Duration(seconds: 2)), favorite: true), photo('c', t)];
    final prints = {'a': scene(1, blur: 2), 'b': scene(1, blur: 3), 'c': scene(1)};
    final group = groupDay(t, photos, prints, Sensitivity.normal, {}).single;
    expect(group.items.first.photo.id, 'c');
    expect({for (final i in group.items) i.photo.id: i.recommended}, {'c': true, 'a': false, 'b': true});
    expect(groupDay(t, photos, prints, Sensitivity.normal, {'a', 'b', 'c'}), isEmpty);
  });

  test('화면 캡처는 거의 똑같을 때만 묶는다', () {
    final t = DateTime(2024, 5, 1, 10);
    List<Group> of(bool shot) => groupDay(
      t,
      [photo('a', t, screenshot: shot), photo('b', t, screenshot: shot)],
      {'a': scene(1), 'b': scene(1, blur: 4)},
      Sensitivity.normal,
      {},
    );
    expect(hashDistance(scene(1), scene(1, blur: 4)), greaterThan(2));
    expect(of(false), hasLength(1));
    expect(of(true), isEmpty);
  });

  test('검토한 묶음만 지우고 남긴 사진은 다시 묻지 않는다', () async {
    final source = FakeSource(album(3));
    final s = await started(source, folder);
    expect(s.groups, hasLength(3));
    expect(s.current!.items.map((i) => i.photo.id), contains('a0-0'));
    expect((await s.apply()).$1, ApplyResult.nothing);

    s.confirmAndNext();
    s.setAll(true);
    expect(s.pending, (2, 2));
    final (result, trashed) = await s.apply();
    expect((result, trashed), (ApplyResult.done, 2));
    expect(source.deleted.single.toSet(), {'a0-1', 'a0-2'});
    expect(s.groups.single.day.month, 3);
    expect(s.current, s.groups.single);
    expect(s.doneGroups, 2);
    expect(s.analyzed, s.total);

    final reads = source.reads;
    final again = await started(source, folder);
    expect(source.reads, reads, reason: '한 번 비교한 사진은 다시 읽지 않는다');
    expect(again.groups, hasLength(1));
    expect(again.doneGroups, 2);
  });

  test('시스템 창에서 취소하면 아무것도 바뀌지 않는다', () async {
    final source = FakeSource(album(2))..confirm = false;
    final s = await started(source, folder);
    s.confirmAndNext();
    expect((await s.apply()).$1, ApplyResult.cancelled);
    expect(s.groups, hasLength(2));
    expect(s.pending, (1, 2));
    expect(s.store.kept, isEmpty);
    expect(s.doneGroups, 0);
  });

  test('검토한 내용은 앱을 다시 켜도 남는다', () async {
    final source = FakeSource(album(2));
    final s = await started(source, folder);
    s.stepPhoto(1);
    s.toggle();
    await s.flush();
    final again = await started(source, folder);
    expect(again.pending, (1, 1));
    expect(again.keepCount(again.groups.first), 2);
  });

  test('불러오지 못한 사진은 묶지 않고 다음에 다시 읽는다', () async {
    final source = FakeSource(album(1))..broken.add('a0-0');
    final s = await started(source, folder);
    expect(s.failed, 1);
    expect(s.groups.single.ids, isNot(contains('a0-0')));
    source.broken.clear();
    final again = await started(source, folder);
    expect(again.groups.single.ids, contains('a0-0'));
  });

  test('순서를 바꾸고 달을 골라 이동한다', () async {
    final s = await started(FakeSource(album(4)), folder);
    expect(s.current!.day.month, 1);
    s.setOrder(newestFirst: true);
    expect(s.current!.day.month, 4);
    expect(s.months.first.date.month, 1);
    s.jump(s.months[1]);
    expect(s.current!.day.month, 2);
    expect(s.stepGroup(1), isTrue);
    expect(s.current!.day.month, 1);
  });

  test('아직 비교하지 않은 달을 고르면 그 달을 먼저 비교한다', () async {
    final source = FakeSource(album(12));
    final s = Sweeper(source, Store(folder), (b) async {
      await Future<void>.delayed(const Duration(milliseconds: 10));
      return fakePrint(b);
    });
    await s.start();
    s.jump(s.months.last);
    while (s.target != null) {
      await Future<void>.delayed(const Duration(milliseconds: 1));
    }
    expect(s.current!.day.month, 12);
    expect(s.analyzing, isTrue);
    s.dispose();
  });

  test('사진첩이 바뀌면 보던 묶음을 지키며 다시 읽는다', () async {
    final source = FakeSource(album(3));
    final s = await started(source, folder);
    s.stepGroup(1);
    source.photos.addAll([photo('a90-0', DateTime(2023, 1, 1)), photo('a90-1', DateTime(2023, 1, 1, 0, 1))]);
    source.changed!();
    await s.resumed();
    while (s.analyzing) {
      await Future<void>.delayed(const Duration(milliseconds: 1));
    }
    await Future<void>.delayed(const Duration(milliseconds: 5));
    expect(s.groups, hasLength(4));
    expect(s.current!.day, DateTime(2024, 2, 3));
  });

  test('깨진 기록이 있어도 시작하고 원본은 남겨 둔다', () async {
    File('${folder.path}/state.json').writeAsStringSync('{"kept":');
    File('${folder.path}/prints.jsonl').writeAsStringSync('["a0-0",1,["12');
    final s = await started(FakeSource(album(1)), folder);
    expect(s.groups, hasLength(1));
    expect(File('${folder.path}/state.json.broken').existsSync(), isTrue);
  });

  test('권한이 없으면 묻고 나서 읽는다', () async {
    final s = Sweeper(FakeSource(album(1))..state = Access.unknown, Store(folder), fakePrint);
    await s.start();
    expect(s.days, isEmpty);
    await s.askAccess();
    expect(s.days, hasLength(1));
  });
}
