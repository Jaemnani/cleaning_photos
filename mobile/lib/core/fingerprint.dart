import 'dart:convert';
import 'dart:math' as math;
import 'dart:typed_data';

/// 사진끼리 비교하는 데 쓰는 값. 작은 이미지 한 장에서 한 번만 구해 저장한다.
class Fingerprint {
  const Fingerprint({
    required this.hashA,
    required this.hashB,
    required this.flat,
    required this.colors,
    required this.sharpness,
    required this.exposure,
  });

  final int hashA, hashB; // 가로, 세로 방향의 밝기 변화 (각 64비트)
  final bool flat; // 거의 단색이라 해시를 믿을 수 없다
  final Uint8List colors; // 4x4 평균색 (48바이트)
  final double sharpness, exposure;

  List<Object> toJson() => [
    hashA.toString(),
    hashB.toString(),
    flat ? 1 : 0,
    base64Encode(colors),
    sharpness,
    exposure,
  ];

  factory Fingerprint.fromJson(List<dynamic> j) => Fingerprint(
    hashA: int.parse(j[0] as String),
    hashB: int.parse(j[1] as String),
    flat: j[2] == 1,
    colors: base64Decode(j[3] as String),
    sharpness: (j[4] as num).toDouble(),
    exposure: (j[5] as num).toDouble(),
  );
}

int _popcount(int v) {
  v = v - ((v >>> 1) & 0x5555555555555555);
  v = (v & 0x3333333333333333) + ((v >>> 2) & 0x3333333333333333);
  v = (v + (v >>> 4)) & 0x0f0f0f0f0f0f0f0f;
  return (v * 0x0101010101010101) >>> 56;
}

int hashDistance(Fingerprint a, Fingerprint b) => _popcount(a.hashA ^ b.hashA) + _popcount(a.hashB ^ b.hashB);

double colorDistance(Fingerprint a, Fingerprint b) {
  var total = 0;
  for (var i = 0; i < 48; i++) {
    total += (a.colors[i] - b.colors[i]).abs();
  }
  return total / 48;
}

/// rgba는 width*height*4 바이트. 별도 isolate에서도 부를 수 있는 순수 함수다.
Fingerprint fingerprintOf(Uint8List rgba, int width, int height) {
  final gray = Float32List(width * height);
  var clipped = 0;
  for (var i = 0, p = 0; i < gray.length; i++, p += 4) {
    final y = 0.299 * rgba[p] + 0.587 * rgba[p + 1] + 0.114 * rgba[p + 2];
    gray[i] = y;
    if (y <= 4 || y >= 251) clipped++;
  }

  final wide = _average(gray, width, height, 9, 8);
  final tall = _average(gray, width, height, 8, 9);
  var hashA = 0, hashB = 0;
  for (var y = 0; y < 8; y++) {
    for (var x = 0; x < 8; x++) {
      hashA = (hashA << 1) | (wide[y * 9 + x + 1] > wide[y * 9 + x] ? 1 : 0);
      hashB = (hashB << 1) | (tall[(y + 1) * 8 + x] > tall[y * 8 + x] ? 1 : 0);
    }
  }

  final colors = Uint8List(48);
  for (var c = 0; c < 3; c++) {
    final channel = Float32List(width * height);
    for (var i = 0; i < channel.length; i++) {
      channel[i] = rgba[i * 4 + c].toDouble();
    }
    final cells = _average(channel, width, height, 4, 4);
    for (var i = 0; i < 16; i++) {
      colors[i * 3 + c] = cells[i].round().clamp(0, 255);
    }
  }
  return Fingerprint(
    hashA: hashA,
    hashB: hashB,
    flat: math.sqrt(_variance(wide)) < 4,
    colors: colors,
    sharpness: _sharpness(gray, width, height),
    exposure: 1 - clipped / gray.length,
  );
}

double _variance(List<double> v) {
  if (v.isEmpty) return 0;
  final mean = v.reduce((a, b) => a + b) / v.length;
  return v.fold(0.0, (s, x) => s + (x - mean) * (x - mean)) / v.length;
}

/// 구역 평균으로 줄인다.
Float64List _average(Float32List src, int w, int h, int cols, int rows) {
  final out = Float64List(cols * rows);
  for (var r = 0; r < rows; r++) {
    final y0 = r * h ~/ rows, y1 = math.max(y0 + 1, (r + 1) * h ~/ rows);
    for (var c = 0; c < cols; c++) {
      final x0 = c * w ~/ cols, x1 = math.max(x0 + 1, (c + 1) * w ~/ cols);
      var total = 0.0;
      for (var y = y0; y < y1; y++) {
        for (var x = x0; x < x1; x++) {
          total += src[y * w + x];
        }
      }
      out[r * cols + c] = total / ((y1 - y0) * (x1 - x0));
    }
  }
  return out;
}

/// 라플라시안 분산. 흐린 배경에 끌려가지 않도록 16구역 중 선명한 6곳만 본다.
double _sharpness(Float32List g, int w, int h) {
  if (w < 16 || h < 16) return 0;
  final tiles = <double>[];
  for (var r = 0; r < 4; r++) {
    for (var c = 0; c < 4; c++) {
      var n = 0;
      var sum = 0.0, squares = 0.0;
      for (var y = 1 + r * (h - 2) ~/ 4; y < 1 + (r + 1) * (h - 2) ~/ 4; y++) {
        for (var x = 1 + c * (w - 2) ~/ 4; x < 1 + (c + 1) * (w - 2) ~/ 4; x++) {
          final i = y * w + x;
          final lap = g[i - w] + g[i + w] + g[i - 1] + g[i + 1] - 4 * g[i];
          n++;
          sum += lap;
          squares += lap * lap;
        }
      }
      tiles.add(squares / n - (sum / n) * (sum / n));
    }
  }
  tiles.sort();
  return tiles.sublist(10).reduce((a, b) => a + b) / 6;
}
