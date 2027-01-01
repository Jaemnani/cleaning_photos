import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../core/photo.dart';
import '../core/sweeper.dart';
import 'clean.dart';
import 'look.dart';

class Home extends StatefulWidget {
  const Home(this.sweeper, {super.key});
  final Sweeper sweeper;

  @override
  State<Home> createState() => _HomeState();
}

class _HomeState extends State<Home> with WidgetsBindingObserver {
  bool _away = false; // 시스템 확인 창이 떴다 닫힌 것과 앱을 떠났다 온 것을 구분한다

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.paused) {
      _away = true;
      unawaited(widget.sweeper.flush());
    } else if (state == AppLifecycleState.resumed && _away) {
      _away = false;
      unawaited(widget.sweeper.resumed());
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    body: SafeArea(
      child: ListenableBuilder(
        listenable: widget.sweeper,
        builder: (context, _) {
          final s = widget.sweeper;
          if (!s.ready) return const Center(child: CircularProgressIndicator());
          if (s.error case final e?) {
            return Message(title: '사진첩을 읽지 못했습니다', body: e, action: '다시 시도', onTap: s.reload);
          }
          return switch (s.access) {
            Access.unknown => Message(
              title: '비슷한 사진을 정리합니다',
              body: '같은 날 찍은 비슷한 사진을 묶어 남길 것을 추천합니다. 사진은 이 휴대폰 안에서만 비교하고, 밖으로 보내지 않습니다.',
              action: '사진첩 열기',
              onTap: s.askAccess,
            ),
            Access.denied => Message(
              title: '사진첩을 볼 수 없습니다',
              body: '설정에서 사진 접근을 "전체 접근"으로 바꿔 주세요.',
              action: '설정 열기',
              onTap: s.source.openSettings,
            ),
            _ when s.groups.isEmpty && !s.analyzing => Message(
              title: s.doneGroups > 0 ? '모두 정리했습니다' : '정리할 사진이 없습니다',
              body: s.doneGroups > 0
                  ? '묶음 ${number(s.doneGroups)}개를 정리했습니다. 새 사진이 쌓이면 다시 열어 주세요.'
                  : '같은 날 찍은 비슷한 사진을 찾지 못했습니다.',
              action: s.access == Access.limited ? '사진 더 고르기' : '다시 확인',
              onTap: s.access == Access.limited ? s.pickMore : s.reload,
            ),
            _ => CleanView(s),
          };
        },
      ),
    ),
  );
}

class Message extends StatelessWidget {
  const Message({required this.title, required this.body, required this.action, required this.onTap, super.key});
  final String title, body, action;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final look = Look.of(context);
    return Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(32),
        child: Column(
          children: [
            Text(
              title,
              textAlign: TextAlign.center,
              style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w700),
            ),
            const SizedBox(height: 12),
            Text(
              body,
              textAlign: TextAlign.center,
              style: TextStyle(fontSize: 16, height: 1.5, color: look.muted),
            ),
            const SizedBox(height: 24),
            SizedBox(
              width: 220,
              child: Btn(action, onTap: onTap, fill: look.text, ink: look.onText),
            ),
          ],
        ),
      ),
    );
  }
}
