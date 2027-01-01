import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:photo_sweep/core/sweeper.dart';
import 'package:photo_sweep/main.dart';
import 'package:photo_sweep/ui/clean.dart';
import 'package:photo_sweep/ui/timeline.dart';

import 'fakes.dart';

final _dot = base64Decode(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==',
);

void main() {
  late Directory folder;
  setUp(() => folder = Directory.systemTemp.createTempSync('sweep'));
  tearDown(() => folder.deleteSync(recursive: true));

  Future<(Sweeper, FakeSource)> open(WidgetTester tester, {int days = 5, Size size = const Size(390, 844)}) async {
    tester.view.physicalSize = size * 2;
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.reset);
    final source = FakeSource(album(days))..picture = _dot;
    final s = (await tester.runAsync(() => started(source, folder)))!;
    await tester.pumpWidget(SweepApp(s));
    await tester.pumpAndSettle();
    return (s, source);
  }

  Future<void> settle(WidgetTester tester) async {
    await tester.pumpAndSettle();
    await tester.pump(const Duration(seconds: 1));
  }

  testWidgets('밀어서 검토하고 한꺼번에 적용한다', (tester) async {
    final (s, source) = await open(tester);
    final stage = find.byType(BigPhoto);
    await tester.fling(stage, const Offset(-200, 0), 1000);
    await settle(tester);
    expect(s.photoIndex, 1);
    await tester.tap(find.text('버림').first);
    await settle(tester);
    expect(find.text('검토한 1묶음 적용 (1장 삭제)'), findsOneWidget);

    await tester.fling(stage, const Offset(0, -200), 1000);
    await settle(tester);
    expect(s.current, s.groups[1]);
    await tester.tap(find.text('다음'));
    await settle(tester);
    expect(s.current, s.groups[2]);
    await tester.fling(stage, const Offset(0, 200), 1000);
    await settle(tester);
    expect(s.current, s.groups[1]);

    await tester.tap(find.text('검토한 2묶음 적용 (3장 삭제)'));
    for (var i = 0; i < 20; i++) {
      await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 5)));
      await tester.pump(const Duration(milliseconds: 20));
    }
    expect(source.deleted.single, hasLength(3));
    expect(find.textContaining('3장을 지웠습니다'), findsOneWidget);
    expect(find.textContaining('5개 중 2개 완료'), findsOneWidget);
  });

  testWidgets('목록을 밀면 선택이 따라오고, 누르면 그 사진을 본다', (tester) async {
    final (s, _) = await open(tester, days: 12);
    await tester.drag(find.byType(ListView).first, const Offset(0, -230));
    await settle(tester);
    expect(s.groups.indexOf(s.current!), 2);
    expect(s.pending.$1, 0, reason: '훑어본 것은 검토한 것이 아니다');
    await tester.tap(find.bySemanticsLabel(RegExp('^2번째 사진')).first);
    await settle(tester);
    expect(s.photoIndex, 1);
    final line = tester.getRect(find.byType(Timeline));
    await tester.tapAt(Offset(line.right - 3, line.center.dy));
    await settle(tester);
    expect(s.current!.day.month, 12);
  });

  testWidgets('작은 화면과 큰 글자에서도 넘치지 않는다', (tester) async {
    tester.platformDispatcher.textScaleFactorTestValue = 1.6;
    addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
    await open(tester, size: const Size(320, 568));
    await tester.tap(find.byTooltip('설정'));
    await settle(tester);
    expect(find.text('최신부터'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
