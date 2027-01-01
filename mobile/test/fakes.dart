import 'dart:io';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:photo_sweep/core/fingerprint.dart';
import 'package:photo_sweep/core/photo.dart';
import 'package:photo_sweep/core/store.dart';
import 'package:photo_sweep/core/sweeper.dart';

/// 장면 번호마다 다른 그림. blur가 크면 흐려진다.
Fingerprint scene(int seed, {int blur = 0}) => fingerprintOf(scenePixels(seed, blur: blur), 96, 72);

Uint8List scenePixels(int seed, {int blur = 0, int w = 96, int h = 72}) {
  final r = math.Random(seed);
  final blocks = List.generate(12 * 9 * 3, (_) => 20 + r.nextInt(215));
  final out = Uint8List(w * h * 4);
  for (var y = 0; y < h; y++) {
    for (var x = 0; x < w; x++) {
      for (var c = 0; c < 3; c++) {
        var total = 0, n = 0;
        for (var dx = -blur; dx <= blur; dx++) {
          final bx = ((x + dx).clamp(0, w - 1)) * 12 ~/ w;
          total += blocks[(y * 9 ~/ h * 12 + bx) * 3 + c];
          n++;
        }
        out[(y * w + x) * 4 + c] = total ~/ n;
      }
      out[(y * w + x) * 4 + 3] = 255;
    }
  }
  return out;
}

Photo photo(String id, DateTime taken, {bool favorite = false, bool screenshot = false}) =>
    Photo(id: id, taken: taken, modified: 1, width: 4000, height: 3000, favorite: favorite, screenshot: screenshot);

/// 사진의 이름이 'a3-1'이면 장면 3의 1만큼 흐린 사진이다.
class FakeSource implements PhotoSource {
  FakeSource(this.photos);
  List<Photo> photos;
  Access state = Access.full;
  bool confirm = true;
  final List<List<String>> deleted = [];
  final Set<String> broken = {};
  int reads = 0;
  void Function()? changed;
  Uint8List? picture;

  @override
  Future<Access> access({bool ask = false}) async => ask ? state = Access.full : state;
  @override
  Future<void> openSettings() async {}
  @override
  Future<void> pickMore() async {}
  @override
  Future<List<Photo>> list() async => [...photos];
  @override
  Future<Uint8List?> image(String id, int size, {bool exact = false}) async {
    if (!exact) return picture;
    reads++;
    return broken.contains(id) ? null : Uint8List.fromList(id.codeUnits);
  }

  @override
  Future<bool> delete(List<String> ids) async {
    if (!confirm) return false;
    deleted.add(ids);
    photos.removeWhere((p) => ids.contains(p.id));
    return true;
  }

  @override
  Future<void> setFavorite(String id, bool value) async {}
  @override
  void onChange(void Function() callback) => changed = callback;
}

Future<Fingerprint?> fakePrint(Uint8List bytes) async {
  final m = RegExp(r'(\d+)-(\d+)').firstMatch(String.fromCharCodes(bytes))!;
  return scene(int.parse(m[1]!), blur: int.parse(m[2]!) * 2);
}

/// 날마다 세 장이 비슷하고 한 장은 다르다.
List<Photo> album(int days) => [
  for (var d = 0; d < days; d++) ...[
    for (var i = 0; i < 3; i++) photo('a$d-$i', DateTime(2024, 1 + d, 3, 10, 0, i)),
    photo('b${d + 500}-0', DateTime(2024, 1 + d, 3, 15)),
  ],
];

Future<Sweeper> started(FakeSource source, Directory folder) async {
  final s = Sweeper(source, Store(folder), fakePrint);
  await s.start();
  while (s.analyzing) {
    await Future<void>.delayed(const Duration(milliseconds: 1));
  }
  await Future<void>.delayed(const Duration(milliseconds: 5));
  return s;
}
