import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:path_provider/path_provider.dart';
import 'package:photo_manager/photo_manager.dart';
import 'package:photo_sweep/core/phone_library.dart';
import 'package:photo_sweep/core/photo.dart';
import 'package:photo_sweep/core/store.dart';
import 'package:photo_sweep/core/sweeper.dart';
import 'package:photo_sweep/main.dart';

/// 시뮬레이터의 실제 사진첩으로 확인한다. CI가 먼저 사진을 넣고 접근을 허용해 두며, 결과는 result.txt에서 읽는다.
void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('사진첩을 읽어 비슷한 사진을 묶고 즐겨찾기를 바꾼다', (tester) async {
    final support = await getApplicationSupportDirectory();
    final result = File('${support.path}/result.txt');
    void log(String line) => result.writeAsStringSync('$line\n', mode: FileMode.append, flush: true);
    log('START');
    try {
      await _check(tester, Directory('${support.path}/test'), log);
      log('PASS');
    } on Object catch (e, stack) {
      log('FAIL $e\n$stack');
      rethrow;
    }
  });
}

Future<void> _check(WidgetTester tester, Directory folder, void Function(String) log) async {
  final s = Sweeper(PhoneLibrary(), Store(folder), fingerprintJpeg);
  await tester.pumpWidget(SweepApp(s));
  await s.start();
  log('access ${s.access} photos ${s.total}');
  expect(s.access, Access.full);
  for (var i = 0; i < 600 && s.analyzing; i++) {
    await tester.pump(const Duration(milliseconds: 100));
  }
  await tester.pump(const Duration(seconds: 1));
  log('analyzed ${s.analyzed} groups ${s.groups.map((g) => '${g.day} ${g.items.length}')} failed ${s.failed}');
  expect(s.analyzing, isFalse);
  expect(s.failed, 0);
  final trio = s.groups.where((g) => g.items.length == 3 && g.day == DateTime(2024, 5, 1));
  expect(trio, hasLength(1), reason: 'CI가 넣은 비슷한 사진 세 장');

  s.select(trio.single);
  final id = s.photo!.photo.id;
  await s.toggleFavorite();
  expect((await AssetEntity.fromId(id))!.isFavorite, isTrue);
  await s.toggleFavorite();
  s.confirmAndNext();
  expect(s.pending.$2, 2);
  s.select(s.groups.firstWhere((g) => g.ids.contains(id)));
  await tester.pump(const Duration(seconds: 2));
  log('SCREENSHOT');
  for (var i = 0; i < 100; i++) {
    await tester.pump(const Duration(milliseconds: 100));
  }
  expect(tester.takeException(), isNull);
}
