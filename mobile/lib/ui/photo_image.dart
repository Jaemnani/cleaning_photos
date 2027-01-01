import 'dart:ui' as ui;

import 'package:flutter/foundation.dart';
import 'package:flutter/widgets.dart';

import '../core/photo.dart';

/// 사진첩의 사진을 필요한 크기로 받는다. 받은 것은 Flutter의 이미지 캐시가 관리한다.
@immutable
class PhotoImage extends ImageProvider<PhotoImage> {
  const PhotoImage(this.source, this.photo, this.size);
  final PhotoSource source;
  final Photo photo;
  final int size;

  @override
  Future<PhotoImage> obtainKey(ImageConfiguration configuration) => SynchronousFuture(this);

  @override
  ImageStreamCompleter loadImage(PhotoImage key, ImageDecoderCallback decode) =>
      OneFrameImageStreamCompleter(_load(decode));

  Future<ImageInfo> _load(ImageDecoderCallback decode) async {
    final bytes = await source.image(photo.id, size);
    if (bytes == null) {
      PaintingBinding.instance.imageCache.evict(this);
      throw StateError('사진을 불러오지 못했습니다');
    }
    final codec = await decode(await ui.ImmutableBuffer.fromUint8List(bytes));
    return ImageInfo(image: (await codec.getNextFrame()).image);
  }

  @override
  bool operator ==(Object other) =>
      other is PhotoImage && other.photo.id == photo.id && other.photo.modified == photo.modified && other.size == size;
  @override
  int get hashCode => Object.hash(photo.id, photo.modified, size);
}
