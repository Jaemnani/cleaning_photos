import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../core/grouping.dart';
import '../core/photo.dart';
import '../core/sweeper.dart';
import 'look.dart';
import 'photo_image.dart';
import 'timeline.dart';

class CleanView extends StatelessWidget {
  const CleanView(this.sweeper, {super.key});
  final Sweeper sweeper;

  Future<void> _apply(BuildContext context) async {
    final messenger = ScaffoldMessenger.of(context);
    String text;
    try {
      final (result, trashed) = await sweeper.apply();
      text = switch (result) {
        ApplyResult.nothing => '',
        ApplyResult.cancelled => '취소했습니다. 바뀐 것은 없습니다.',
        ApplyResult.done when trashed == 0 => '모두 남겼습니다.',
        ApplyResult.done => "${number(trashed)}장을 지웠습니다. 사진 앱의 '최근 삭제된 항목'에서 되살릴 수 있습니다.",
      };
    } on Object catch (e) {
      text = '적용하지 못했습니다: $e';
    }
    if (text.isNotEmpty) _toast(messenger, text);
  }

  static void _toast(ScaffoldMessengerState messenger, String text) => messenger
    ..hideCurrentSnackBar()
    ..showSnackBar(SnackBar(content: Text(text), behavior: SnackBarBehavior.floating));

  void _next(BuildContext context) {
    HapticFeedback.selectionClick();
    if (!sweeper.confirmAndNext()) {
      _toast(
        ScaffoldMessenger.of(context),
        sweeper.analyzing ? '다음 사진을 비교하는 중입니다.' : "목록 끝입니다. 아래 버튼으로 검토한 것을 한꺼번에 적용하세요.",
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final s = sweeper, look = Look.of(context);
    final (groups, trash) = s.pending;
    final item = s.photo;
    return Padding(
      padding: const EdgeInsets.fromLTRB(8, 4, 8, 8),
      child: Column(
        children: [
          _Header(s),
          const SizedBox(height: 8),
          Expanded(
            flex: 3,
            child: Panel(
              child: Column(
                children: [
                  Expanded(child: item == null ? const _Waiting() : _Stage(s, item, onNext: () => _next(context))),
                  Padding(
                    padding: const EdgeInsets.all(8),
                    child: Column(
                      children: [
                        Row(
                          spacing: 6,
                          children: [
                            Expanded(
                              child: item != null && s.keeps(item)
                                  ? Btn('남김', onTap: s.toggle, fill: look.keep, ink: look.onKeep)
                                  : Btn('버림', onTap: item == null ? null : s.toggle),
                            ),
                            Expanded(
                              child: Btn(
                                item?.photo.favorite ?? false ? '★' : '☆',
                                semantics: item?.photo.favorite ?? false ? '즐겨찾기 해제' : '즐겨찾기',
                                ink: item?.photo.favorite ?? false ? look.star : null,
                                onTap: item == null ? null : s.toggleFavorite,
                              ),
                            ),
                            Expanded(child: Btn('전부 버림', onTap: item == null ? null : () => s.setAll(false))),
                            Expanded(child: Btn('전부 남김', onTap: item == null ? null : () => s.setAll(true))),
                          ],
                        ),
                        const SizedBox(height: 6),
                        Row(
                          spacing: 6,
                          children: [
                            Expanded(child: Btn('다음', onTap: item == null ? null : () => _next(context))),
                            Expanded(
                              flex: 2,
                              child: Btn(
                                groups == 0
                                    ? '검토한 묶음 없음'
                                    : '검토한 ${number(groups)}묶음 적용${trash > 0 ? ' (${number(trash)}장 삭제)' : ''}',
                                fill: look.text,
                                ink: look.onText,
                                onTap: groups == 0 || s.applying ? null : () => _apply(context),
                              ),
                            ),
                          ],
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 8),
          Expanded(flex: 1, child: Panel(child: _GroupList(s))),
        ],
      ),
    );
  }
}

class _Waiting extends StatelessWidget {
  const _Waiting();
  @override
  Widget build(BuildContext context) => const Center(child: Text('사진을 비교하는 중입니다'));
}

class _Header extends StatelessWidget {
  const _Header(this.s);
  final Sweeper s;

  @override
  Widget build(BuildContext context) {
    final look = Look.of(context);
    final muted = TextStyle(fontSize: 13, color: look.muted);
    final all = s.doneGroups + s.groups.length;
    final now = s.target ?? s.current?.day;
    return Panel(
      padding: const EdgeInsets.fromLTRB(12, 6, 6, 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      now == null ? '사진 정리' : monthLabel(now),
                      style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w700),
                    ),
                    Text(
                      [
                        '묶음 ${number(all)}개 중 ${number(s.doneGroups)}개 완료',
                        if (s.analyzing) '비교 중 ${(s.analyzed * 100 / s.total).floor()}%',
                        if (!s.analyzing && s.failed > 0) '${number(s.failed)}장은 불러오지 못함',
                      ].join(' · '),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: muted,
                    ),
                  ],
                ),
              ),
              IconButton(
                tooltip: '설정',
                icon: const Icon(Icons.tune),
                onPressed: () => showModalBottomSheet<void>(
                  context: context,
                  backgroundColor: look.panel,
                  showDragHandle: true,
                  builder: (_) => _Settings(s),
                ),
              ),
            ],
          ),
          if (s.access == Access.limited)
            GestureDetector(
              onTap: s.pickMore,
              child: Padding(
                padding: const EdgeInsets.symmetric(vertical: 6),
                child: Text('선택한 사진만 보고 있습니다. 더 고르기', style: muted.copyWith(decoration: TextDecoration.underline)),
              ),
            ),
          const SizedBox(height: 4),
          Padding(padding: const EdgeInsets.only(right: 6), child: Timeline(s)),
        ],
      ),
    );
  }
}

class _Settings extends StatelessWidget {
  const _Settings(this.s);
  final Sweeper s;

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: s,
    builder: (context, _) => SafeArea(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(20, 0, 20, 20),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('정리 순서', style: TextStyle(fontWeight: FontWeight.w600)),
            const SizedBox(height: 8),
            _choices([
              ('과거부터', !s.store.newestFirst, () => s.setOrder(newestFirst: false)),
              ('최신부터', s.store.newestFirst, () => s.setOrder(newestFirst: true)),
            ], context),
            const SizedBox(height: 20),
            const Text('비슷한 정도', style: TextStyle(fontWeight: FontWeight.w600)),
            const SizedBox(height: 8),
            _choices([
              for (final (label, v) in [
                ('거의 같은 것만', Sensitivity.strict),
                ('보통', Sensitivity.normal),
                ('넓게', Sensitivity.loose),
              ])
                (label, s.sensitivity == v, () => s.setSensitivity(v)),
            ], context),
          ],
        ),
      ),
    ),
  );

  Widget _choices(List<(String, bool, VoidCallback)> items, BuildContext context) {
    final look = Look.of(context);
    return Row(
      spacing: 6,
      children: [
        for (final (label, on, tap) in items)
          Expanded(
            child: Btn(label, onTap: tap, fill: on ? look.text : null, ink: on ? look.onText : null),
          ),
      ],
    );
  }
}

/// 크게 보는 사진. 좌우로 밀면 묶음 안의 다른 사진, 위로 밀면 검토하고 다음 묶음.
class _Stage extends StatelessWidget {
  const _Stage(this.s, this.item, {required this.onNext});
  final Sweeper s;
  final GroupItem item;
  final VoidCallback onNext;

  @override
  Widget build(BuildContext context) {
    final look = Look.of(context), keep = s.keeps(item);
    return GestureDetector(
      behavior: HitTestBehavior.opaque,
      onTap: () =>
          Navigator.of(context).push(PageRouteBuilder<void>(pageBuilder: (_, _, _) => _Zoom(s.source, item.photo))),
      onHorizontalDragEnd: (d) {
        final v = d.primaryVelocity ?? 0;
        if (v.abs() > 80) s.stepPhoto(v < 0 ? 1 : -1);
      },
      onVerticalDragEnd: (d) {
        final v = d.primaryVelocity ?? 0;
        if (v < -80) onNext();
        if (v > 80) s.stepGroup(-1);
      },
      child: ColoredBox(
        color: look.stage,
        child: Stack(
          fit: StackFit.expand,
          children: [
            AnimatedOpacity(
              duration: const Duration(milliseconds: 120),
              opacity: keep ? 1 : 0.45,
              child: BigPhoto(s.source, item.photo, 1600),
            ),
            Positioned(
              left: 8,
              right: 8,
              top: 8,
              child: Wrap(
                spacing: 6,
                runSpacing: 6,
                children: [
                  _pill(look, '${number(s.current!.items.length)}장 중 ${s.photoIndex + 1}번째'),
                  if (item.reasons.isNotEmpty) _pill(look, item.reasons.join(', ')),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _pill(Look look, String text) => Container(
    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
    decoration: BoxDecoration(color: look.panel.withValues(alpha: 0.92), borderRadius: BorderRadius.circular(20)),
    child: Text(text, style: const TextStyle(fontSize: 13, fontWeight: FontWeight.w600)),
  );
}

/// 작은 그림을 먼저 보여주고 큰 그림으로 덮는다.
class BigPhoto extends StatelessWidget {
  const BigPhoto(this.source, this.photo, this.size, {super.key});
  final PhotoSource source;
  final Photo photo;
  final int size;

  @override
  Widget build(BuildContext context) => Stack(
    key: ValueKey(photo.id),
    fit: StackFit.expand,
    children: [
      for (final px in [300, size])
        Image(
          image: PhotoImage(source, photo, px),
          fit: BoxFit.contain,
          errorBuilder: (_, _, _) => px == size ? const SizedBox() : const Center(child: Text('미리보기를 불러오지 못했습니다')),
        ),
    ],
  );
}

class _Zoom extends StatelessWidget {
  const _Zoom(this.source, this.photo);
  final PhotoSource source;
  final Photo photo;

  @override
  Widget build(BuildContext context) => Scaffold(
    backgroundColor: Look.of(context).stage,
    body: GestureDetector(
      behavior: HitTestBehavior.opaque,
      onTap: () => Navigator.pop(context),
      child: InteractiveViewer(maxScale: 8, child: BigPhoto(source, photo, 3200)),
    ),
  );
}

const _thumb = 68.0;
double _rowHeight(BuildContext context) => _thumb + 16 + MediaQuery.textScalerOf(context).scale(20);

/// 정리할 묶음 목록. 밀어 올려 맨 위에 온 묶음이 선택된다.
class _GroupList extends StatefulWidget {
  const _GroupList(this.s);
  final Sweeper s;
  @override
  State<_GroupList> createState() => _GroupListState();
}

class _GroupListState extends State<_GroupList> {
  final _scroll = ScrollController();
  Group? _shown;
  bool _byHand = false;
  double _row = 104;

  @override
  void dispose() {
    _scroll.dispose();
    super.dispose();
  }

  void _follow() {
    final s = widget.s, now = s.current;
    if (!mounted || now == null || !_scroll.hasClients || _byHand) return;
    final to = math.max(0, s.groups.indexOf(now)) * _row;
    if ((_scroll.offset - to).abs() < 1) return;
    final near = now != _shown && (_scroll.offset - to).abs() < _row * 3;
    _shown = now;
    near
        ? unawaited(_scroll.animateTo(to, duration: const Duration(milliseconds: 180), curve: Curves.easeOut))
        : _scroll.jumpTo(to);
  }

  bool _onScroll(ScrollNotification n) {
    if (n.metrics.axis != Axis.vertical) return false;
    final s = widget.s;
    if (n is UserScrollNotification && n.direction != ScrollDirection.idle) _byHand = true;
    if (_byHand && s.groups.isNotEmpty && n is ScrollUpdateNotification) {
      s.select(s.groups[(n.metrics.pixels / _row).round().clamp(0, s.groups.length - 1)]);
    }
    if (n is ScrollEndNotification && _byHand) {
      _byHand = false;
      WidgetsBinding.instance.addPostFrameCallback((_) => _follow());
    }
    return false;
  }

  @override
  Widget build(BuildContext context) {
    final s = widget.s;
    _row = _rowHeight(context);
    WidgetsBinding.instance.addPostFrameCallback((_) => _follow());
    return LayoutBuilder(
      builder: (context, box) => NotificationListener<ScrollNotification>(
        onNotification: _onScroll,
        child: ListView.builder(
          controller: _scroll,
          itemExtent: _row,
          padding: EdgeInsets.only(bottom: math.max(0, box.maxHeight - _row)),
          itemCount: s.groups.length,
          itemBuilder: (context, i) => _Row(s, s.groups[i], key: ValueKey(s.groups[i].items.first.photo.id)),
        ),
      ),
    );
  }
}

class _Row extends StatelessWidget {
  const _Row(this.s, this.group, {super.key});
  final Sweeper s;
  final Group group;

  @override
  Widget build(BuildContext context) {
    final look = Look.of(context), now = group == s.current;
    return Container(
      color: now ? look.soft : null,
      padding: const EdgeInsets.fromLTRB(10, 5, 0, 5),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Padding(
            padding: const EdgeInsets.only(right: 10),
            child: Row(
              children: [
                Expanded(
                  child: Text(
                    dayLabel(group.day),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 13, fontWeight: now ? FontWeight.w700 : FontWeight.w500),
                  ),
                ),
                Text(
                  '${s.reviewed(group) ? '✓ 검토함 · ' : ''}${group.items.length}장 중 ${s.keepCount(group)}장 남김',
                  style: TextStyle(fontSize: 12, color: look.muted),
                ),
              ],
            ),
          ),
          const Spacer(),
          SizedBox(height: _thumb, child: _Strip(s, group, now ? s.photoIndex : -1)),
        ],
      ),
    );
  }
}

class _Strip extends StatefulWidget {
  const _Strip(this.s, this.group, this.index);
  final Sweeper s;
  final Group group;
  final int index;
  @override
  State<_Strip> createState() => _StripState();
}

class _StripState extends State<_Strip> {
  final _scroll = ScrollController();

  @override
  void dispose() {
    _scroll.dispose();
    super.dispose();
  }

  @override
  void didUpdateWidget(_Strip old) {
    super.didUpdateWidget(old);
    if (widget.index < 0 || widget.index == old.index) return;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted || !_scroll.hasClients) return;
      final p = _scroll.position, left = widget.index * (_thumb + 6);
      final to = (left - p.viewportDimension / 2 + _thumb / 2).clamp(0.0, p.maxScrollExtent);
      unawaited(_scroll.animateTo(to, duration: const Duration(milliseconds: 180), curve: Curves.easeOut));
    });
  }

  @override
  Widget build(BuildContext context) {
    final look = Look.of(context), s = widget.s;
    return ListView.builder(
      controller: _scroll,
      scrollDirection: Axis.horizontal,
      itemExtent: _thumb + 6,
      itemCount: widget.group.items.length,
      itemBuilder: (context, i) {
        final item = widget.group.items[i], keep = s.keeps(item);
        return Semantics(
          button: true,
          selected: i == widget.index,
          label: '${i + 1}번째 사진, ${keep ? '남김' : '버림'}',
          excludeSemantics: true,
          child: GestureDetector(
            onTap: () => s.select(widget.group, i),
            child: Container(
              margin: const EdgeInsets.only(right: 6),
              foregroundDecoration: BoxDecoration(
                borderRadius: BorderRadius.circular(8),
                border: i == widget.index ? Border.all(color: look.text, width: 3) : null,
              ),
              clipBehavior: Clip.antiAlias,
              decoration: BoxDecoration(borderRadius: BorderRadius.circular(8), color: look.stage),
              child: Stack(
                fit: StackFit.expand,
                children: [
                  Opacity(
                    opacity: keep ? 1 : 0.35,
                    child: Image(
                      image: PhotoImage(s.source, item.photo, 300),
                      fit: BoxFit.cover,
                      errorBuilder: (_, _, _) => const SizedBox(),
                    ),
                  ),
                  if (keep)
                    Positioned(
                      right: 5,
                      bottom: 5,
                      child: CircleAvatar(
                        radius: 9,
                        backgroundColor: look.keep,
                        child: Icon(Icons.check, size: 13, color: look.onKeep),
                      ),
                    ),
                  if (item.photo.favorite)
                    const Positioned(left: 4, top: 4, child: Icon(Icons.star, size: 16, color: Color(0xffffd24a))),
                ],
              ),
            ),
          ),
        );
      },
    );
  }
}
