import 'dart:convert';
import 'dart:io';

import 'fingerprint.dart';

/// 폰 안에만 저장하는 정리 기록. 사진 자체는 저장하지 않는다.
class Store {
  Store(this.folder);
  final Directory folder;

  final Map<String, (int, Fingerprint)> prints = {};
  final Set<String> kept = {}; // 정리를 마치고 남긴 사진
  final Map<String, bool> decisions = {}; // 검토했지만 아직 적용하지 않은 선택
  final Map<String, int> done = {}; // 달(2024-05)마다 정리를 마친 묶음 수
  bool newestFirst = false;
  String sensitivity = 'normal';

  File get _state => File('${folder.path}/state.json');
  File get _prints => File('${folder.path}/prints.jsonl');
  final List<String> _unsaved = [];
  Future<void> _writing = Future.value();

  Future<void> load() async {
    await folder.create(recursive: true);
    if (await _state.exists()) {
      try {
        final j = jsonDecode(await _state.readAsString()) as Map<String, dynamic>;
        kept.addAll((j['kept'] as List).cast<String>());
        decisions.addAll((j['decisions'] as Map).cast<String, bool>());
        done.addAll((j['done'] as Map).cast<String, int>());
        newestFirst = j['newestFirst'] as bool;
        sensitivity = j['sensitivity'] as String;
      } on Object {
        // 읽을 수 없는 기록을 덮어써 없애지 않도록 옆으로 치워 둔다
        await _state.rename('${_state.path}.broken');
      }
    }
    if (await _prints.exists()) {
      final lines = await _prints
          .openRead()
          .transform(const Utf8Decoder(allowMalformed: true))
          .transform(const LineSplitter())
          .toList();
      for (final line in lines) {
        try {
          final j = jsonDecode(line) as List;
          prints[j[0] as String] = (j[1] as int, Fingerprint.fromJson(j[2] as List));
        } on Object {
          continue; // 쓰다가 앱이 꺼져 잘린 줄. 그 사진만 다시 분석한다
        }
      }
    }
  }

  void addPrint(String id, int modified, Fingerprint print) {
    prints[id] = (modified, print);
    _unsaved.add(jsonEncode([id, modified, print.toJson()]));
  }

  /// 겹쳐 쓰지 않도록 차례로 저장한다.
  Future<void> savePrints() => _writing = _writing.then((_) async {
    if (_unsaved.isEmpty) return;
    final text = '${_unsaved.join('\n')}\n';
    _unsaved.clear();
    await _prints.writeAsString(text, mode: FileMode.append, flush: true);
  });

  Future<void> saveState() => _writing = _writing.then((_) async {
    final temp = File('${_state.path}.tmp');
    await temp.writeAsString(
      jsonEncode({
        'kept': kept.toList(),
        'decisions': decisions,
        'done': done,
        'newestFirst': newestFirst,
        'sensitivity': sensitivity,
      }),
      flush: true,
    );
    await temp.rename(_state.path);
  });
}
