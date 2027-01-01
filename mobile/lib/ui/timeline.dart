import 'dart:math' as math;

import 'package:material_ui/material_ui.dart';

import '../core/sweeper.dart';
import 'look.dart';

/// 전체 기간. 정리 순서와 상관없이 왼쪽이 과거다. 막대 높이는 사진 수, 진한 부분은 정리가 끝난 몫이다.
class Timeline extends StatelessWidget {
  const Timeline(this.sweeper, {super.key});
  final Sweeper sweeper;

  @override
  Widget build(BuildContext context) => LayoutBuilder(
    builder: (context, box) {
      final months = sweeper.months;
      if (months.isEmpty) return const SizedBox.shrink();
      final per = math.max(1, (months.length / (box.maxWidth / 7)).ceil());
      final bins = [for (var i = 0; i < months.length; i += per) months.sublist(i, math.min(i + per, months.length))];
      final now = sweeper.target ?? sweeper.current?.day;
      final at = now == null ? -1 : bins.indexWhere((b) => b.any((m) => monthKey(m.date) == monthKey(now)));
      void pick(double x) {
        final bin = bins[(x / box.maxWidth * bins.length).floor().clamp(0, bins.length - 1)];
        sweeper.jump(bin.where((m) => m.open + m.waiting > 0).firstOrNull ?? bin.first);
      }

      return Semantics(
        label: '전체 기간 타임라인',
        child: GestureDetector(
          behavior: HitTestBehavior.opaque,
          onTapUp: (d) => pick(d.localPosition.dx),
          child: CustomPaint(size: Size(box.maxWidth, 38), painter: _Bars(bins, at, Look.of(context))),
        ),
      );
    },
  );
}

class _Bars extends CustomPainter {
  _Bars(this.bins, this.at, this.look);
  final List<List<Month>> bins;
  final int at;
  final Look look;

  @override
  void paint(Canvas canvas, Size size) {
    final counts = [for (final b in bins) b.fold(0, (n, m) => n + m.photos)];
    final top = math.sqrt(math.max(1, counts.reduce(math.max)));
    final step = size.width / bins.length, base = size.height - 4;
    for (final (i, bin) in bins.indexed) {
      final x = i * step, width = math.min(step * 0.8, 28.0);
      final left = x + (step - width) / 2;
      if (i == at) {
        canvas.drawRect(Rect.fromLTWH(x, 0, step, base), Paint()..color = look.soft);
      }
      final height = math.max(3.0, math.sqrt(counts[i]) / top * (base - 4));
      final bar = RRect.fromRectAndRadius(Rect.fromLTWH(left, base - height, width, height), const Radius.circular(2));
      canvas.drawRRect(bar, Paint()..color = look.todo);
      final left0 = bin.fold(0, (n, m) => n + m.open + m.waiting);
      final done = counts[i] == 0 ? 0.0 : 1 - left0 / counts[i];
      if (done > 0) {
        canvas.save();
        canvas.clipRRect(bar);
        canvas.drawRect(Rect.fromLTWH(left, base - height * done, width, height * done), Paint()..color = look.text);
        canvas.restore();
      }
      if (i == at) {
        canvas.drawRect(Rect.fromLTWH(x, base, step, 4), Paint()..color = look.text);
      }
    }
    canvas.drawRect(Rect.fromLTWH(0, base, size.width, 1), Paint()..color = look.line);
  }

  @override
  bool shouldRepaint(_Bars old) => true;
}
