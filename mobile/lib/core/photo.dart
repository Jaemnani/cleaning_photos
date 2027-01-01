import 'dart:typed_data';

class Photo {
  Photo({
    required this.id,
    required this.taken,
    required this.modified,
    required this.width,
    required this.height,
    this.favorite = false,
    this.screenshot = false,
  });

  final String id;
  final DateTime taken;
  final int modified; // 편집하면 바뀌므로 비교 값을 다시 구해야 하는지 알 수 있다
  final int width, height;
  final bool screenshot;
  bool favorite;
}

enum Access { unknown, denied, limited, full }

/// 휴대폰 사진첩. 테스트에서는 가짜로 바꿔 끼운다.
abstract class PhotoSource {
  Future<Access> access({bool ask = false});
  Future<void> openSettings();

  /// '선택한 사진만' 허용한 사용자가 보여줄 사진을 더 고른다.
  Future<void> pickMore();
  Future<List<Photo>> list();

  /// 긴 쪽이 size 이하인 JPEG. exact는 비교용으로, 조금 느려도 일정한 화질을 준다.
  Future<Uint8List?> image(String id, int size, {bool exact = false});

  /// 시스템 확인 창을 띄워 '최근 삭제된 항목'으로 보낸다. 사용자가 취소하면 false.
  Future<bool> delete(List<String> ids);
  Future<void> setFavorite(String id, bool value);

  /// 앱 밖에서 사진첩이 바뀌면 부른다.
  void onChange(void Function() callback);
}
