import 'package:material_ui/material_ui.dart';

/// PC 화면과 같은 색. 강한 색은 '남김'의 초록 하나만 쓴다.
class Look extends ThemeExtension<Look> {
  const Look({
    required this.brightness,
    required this.bg,
    required this.panel,
    required this.soft,
    required this.raised,
    required this.stage,
    required this.line,
    required this.text,
    required this.muted,
    required this.onText,
    required this.keep,
    required this.onKeep,
    required this.star,
    required this.todo,
  });

  final Brightness brightness;
  final Color bg, panel, soft, raised, stage, line, text, muted, onText, keep, onKeep, star, todo;

  static const light = Look(
    brightness: Brightness.light,
    bg: Color(0xffeeeef1),
    panel: Color(0xffffffff),
    soft: Color(0xfff4f4f6),
    raised: Color(0xffffffff),
    stage: Color(0xffe6e6ea),
    line: Color(0xffdcdce1),
    text: Color(0xff18181b),
    muted: Color(0xff5f5f68),
    onText: Color(0xffffffff),
    keep: Color(0xff15803d),
    onKeep: Color(0xffffffff),
    star: Color(0xffc27803),
    todo: Color(0xffd3d3da),
  );
  static const dark = Look(
    brightness: Brightness.dark,
    bg: Color(0xff35363b),
    panel: Color(0xff42434a),
    soft: Color(0xff4b4c54),
    raised: Color(0xff5b5c65),
    stage: Color(0xff35363b),
    line: Color(0xff5c5d67),
    text: Color(0xfff1f1f3),
    muted: Color(0xffc5c6ce),
    onText: Color(0xff27282c),
    keep: Color(0xff6fd399),
    onKeep: Color(0xff0b2e1a),
    star: Color(0xffffd24a),
    todo: Color(0xff73747f),
  );

  static Look of(BuildContext context) => Theme.of(context).extension<Look>()!;

  @override
  Look copyWith() => this;
  @override
  Look lerp(Look? other, double t) => t < 0.5 || other == null ? this : other;
}

ThemeData lookTheme(Look look) => ThemeData(
  brightness: look.brightness,
  scaffoldBackgroundColor: look.bg,
  colorScheme: ColorScheme.fromSeed(
    seedColor: look.text,
    brightness: look.brightness,
  ).copyWith(primary: look.text, onPrimary: look.onText, surface: look.panel, onSurface: look.text),
  extensions: [look],
);

class Panel extends StatelessWidget {
  const Panel({required this.child, this.padding = EdgeInsets.zero, super.key});
  final Widget child;
  final EdgeInsets padding;

  @override
  Widget build(BuildContext context) {
    final look = Look.of(context);
    return Container(
      clipBehavior: Clip.antiAlias,
      padding: padding,
      decoration: BoxDecoration(
        color: look.panel,
        border: Border.all(color: look.line),
        borderRadius: BorderRadius.circular(14),
      ),
      child: child,
    );
  }
}

class Btn extends StatelessWidget {
  const Btn(this.label, {this.onTap, this.fill, this.ink, this.semantics, super.key});
  final String label;
  final VoidCallback? onTap;
  final Color? fill, ink;
  final String? semantics;

  @override
  Widget build(BuildContext context) {
    final look = Look.of(context);
    return Semantics(
      button: true,
      enabled: onTap != null,
      label: semantics ?? label,
      excludeSemantics: true,
      child: Opacity(
        opacity: onTap == null ? 0.45 : 1,
        child: Material(
          color: fill ?? look.raised,
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(10),
            side: BorderSide(color: fill ?? look.line),
          ),
          clipBehavior: Clip.antiAlias,
          child: InkWell(
            onTap: onTap,
            child: Container(
              height: 46,
              padding: const EdgeInsets.symmetric(horizontal: 6),
              alignment: Alignment.center,
              child: FittedBox(
                fit: BoxFit.scaleDown,
                child: Text(
                  label,
                  style: TextStyle(color: ink ?? look.text, fontSize: 15, fontWeight: FontWeight.w600),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

const _weekdays = ['월', '화', '수', '목', '금', '토', '일'];
String dayLabel(DateTime d) => '${d.year}년 ${d.month}월 ${d.day}일 ${_weekdays[d.weekday - 1]}';
String monthLabel(DateTime d) => '${d.year}년 ${d.month}월';
String number(int n) => n.toString().replaceAllMapped(RegExp(r'\B(?=(\d{3})+$)'), (_) => ',');
