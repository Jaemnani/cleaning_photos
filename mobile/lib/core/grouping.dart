import 'dart:math' as math;

import 'fingerprint.dart';
import 'photo.dart';

enum Sensitivity {
  strict(near: 20, far: 8, color: 14),
  normal(near: 34, far: 14, color: 22),
  loose(near: 44, far: 22, color: 32);

  const Sensitivity({required this.near, required this.far, required this.color});
  final int near; // 2분 안에 찍은 사진끼리 허용할 해시 차이 (128비트 중)
  final int far; // 같은 날이지만 시간이 떨어진 사진
  final int color; // 4x4 평균색 차이 (0-255)
}

const _near = Duration(seconds: 120);
const _screenshotLimit = 2; // 대화나 문서 캡처는 내용이 달라도 구도가 같다

class GroupItem {
  GroupItem(this.photo, this.recommended, this.reasons);
  final Photo photo;
  final bool recommended; // 남기기를 추천하는지
  final List<String> reasons;
}

class Group {
  Group(this.day, this.items);
  final DateTime day;
  final List<GroupItem> items;
  Iterable<String> get ids => items.map((i) => i.photo.id);
}

/// 하루치 사진에서 정리할 묶음을 찍은 순서대로 만든다.
List<Group> groupDay(
  DateTime day,
  List<Photo> photos,
  Map<String, Fingerprint> prints,
  Sensitivity limit,
  Set<String> kept,
) {
  final usable = [
    for (final p in photos)
      if (prints[p.id] case final f? when !f.flat) p,
  ];
  // 구성원 모두와 어느 정도 비슷해야 들어갈 수 있다.
  // 조금씩 다른 사진이 사슬처럼 이어져 하나로 뭉치는 것을 막는다.
  final clusters = <List<Photo>>[];
  for (final photo in usable) {
    List<Photo>? best;
    var bestRatio = double.infinity;
    for (final cluster in clusters) {
      var closest = double.infinity, farthest = 0.0;
      for (final other in cluster) {
        final r = _ratio(photo, other, prints, limit);
        closest = math.min(closest, r);
        farthest = math.max(farthest, r);
        if (farthest > 1.4) break;
      }
      if (farthest <= 1.4 && closest <= 1 && closest < bestRatio) {
        best = cluster;
        bestRatio = closest;
      }
    }
    best == null ? clusters.add([photo]) : best.add(photo);
  }
  return [
    for (final c in clusters)
      if (c.length > 1 && !c.every((p) => kept.contains(p.id))) Group(day, _rank(c, prints, kept)),
  ];
}

double _ratio(Photo a, Photo b, Map<String, Fingerprint> prints, Sensitivity limit) {
  final fa = prints[a.id]!, fb = prints[b.id]!;
  final allowed = a.screenshot || b.screenshot
      ? _screenshotLimit
      : a.taken.difference(b.taken).abs() <= _near
      ? limit.near
      : limit.far;
  final ratio = hashDistance(fa, fb) / allowed;
  if (ratio > 1.4) return ratio;
  return colorDistance(fa, fb) <= limit.color ? ratio : double.infinity;
}

/// 좋은 순서로 늘어놓고 한 장을 추천한다. 이미 남기기로 한 사진과 즐겨찾기는 늘 남긴다.
List<GroupItem> _rank(List<Photo> photos, Map<String, Fingerprint> prints, Set<String> kept) {
  final topSharp = math.max(1e-6, photos.map((p) => prints[p.id]!.sharpness).reduce(math.max));
  final topPixels = math.max(1, photos.map((p) => p.width * p.height).reduce(math.max));
  final scored = [
    for (final p in photos)
      (
        photo: p,
        sharp: math.sqrt(prints[p.id]!.sharpness / topSharp),
        pixels: p.width * p.height / topPixels,
        exposure: prints[p.id]!.exposure,
      ),
  ];
  double score(({Photo photo, double sharp, double pixels, double exposure}) s) =>
      0.6 * s.sharp + 0.25 * math.sqrt(s.pixels) + 0.15 * s.exposure;
  scored.sort((a, b) {
    final k = (kept.contains(b.photo.id) ? 1 : 0) - (kept.contains(a.photo.id) ? 1 : 0);
    if (k != 0) return k;
    final s = score(b).compareTo(score(a));
    return s != 0 ? s : a.photo.taken.compareTo(b.photo.taken);
  });
  return [
    for (final (i, s) in scored.indexed)
      GroupItem(s.photo, i == 0 || kept.contains(s.photo.id) || s.photo.favorite, [
        if (s.sharp < 0.75) '덜 선명함',
        if (s.pixels < 0.7) '해상도 낮음',
        if (s.exposure < 0.75) '노출 손실',
      ]),
  ];
}
