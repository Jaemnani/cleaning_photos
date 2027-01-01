import 'dart:isolate';
import 'dart:ui' as ui;

import 'package:flutter/services.dart';
import 'package:photo_manager/photo_manager.dart';

import 'fingerprint.dart';
import 'photo.dart';

const _screenshot = 1 << 2; // PHAssetMediaSubtypePhotoScreenshot

class PhoneLibrary implements PhotoSource {
  final Map<String, AssetEntity> _assets = {};

  @override
  Future<Access> access({bool ask = false}) async {
    const option = PermissionRequestOption();
    final state = ask
        ? await PhotoManager.requestPermissionExtend(requestOption: option)
        : await PhotoManager.getPermissionState(requestOption: option);
    return switch (state) {
      PermissionState.authorized => Access.full,
      PermissionState.limited => Access.limited,
      PermissionState.notDetermined => Access.unknown,
      _ => Access.denied,
    };
  }

  @override
  Future<void> openSettings() => PhotoManager.openSetting();

  @override
  Future<void> pickMore() => PhotoManager.presentLimited(type: RequestType.image);

  @override
  Future<List<Photo>> list() async {
    final albums = await PhotoManager.getAssetPathList(onlyAll: true, type: RequestType.image);
    final photos = <Photo>[];
    _assets.clear();
    for (final album in albums) {
      final count = await album.assetCountAsync;
      for (var start = 0; start < count; start += 2000) {
        for (final a in await album.getAssetListRange(start: start, end: start + 2000)) {
          if (_assets.containsKey(a.id)) continue;
          _assets[a.id] = a;
          photos.add(
            Photo(
              id: a.id,
              taken: a.createDateTime,
              modified: a.modifiedDateSecond ?? 0,
              width: a.width,
              height: a.height,
              favorite: a.isFavorite,
              screenshot: a.subtype & _screenshot != 0,
            ),
          );
        }
      }
    }
    return photos;
  }

  @override
  Future<Uint8List?> image(String id, int size, {bool exact = false}) async => _assets[id]?.thumbnailDataWithOption(
    ThumbnailOption.ios(
      size: ThumbnailSize.square(size),
      quality: 90,
      deliveryMode: exact || size > 600 ? DeliveryMode.highQualityFormat : DeliveryMode.opportunistic,
      resizeMode: exact ? ResizeMode.exact : ResizeMode.fast,
    ),
  );

  @override
  Future<bool> delete(List<String> ids) async => (await PhotoManager.editor.deleteWithIds(ids)).isNotEmpty;

  @override
  Future<void> setFavorite(String id, bool value) async {
    final asset = _assets[id];
    if (asset == null) return;
    _assets[id] = await PhotoManager.editor.darwin.favoriteAsset(entity: asset, favorite: value);
  }

  @override
  void onChange(void Function() callback) {
    PhotoManager.addChangeCallback((MethodCall _) => callback());
    PhotoManager.startChangeNotify();
  }
}

/// JPEG를 풀어 비교 값을 구한다. 계산은 화면을 막지 않도록 다른 isolate에서 한다.
Future<Fingerprint?> fingerprintJpeg(Uint8List jpeg) async {
  final codec = await ui.instantiateImageCodec(jpeg);
  final image = (await codec.getNextFrame()).image;
  final width = image.width, height = image.height;
  final data = await image.toByteData();
  image.dispose();
  codec.dispose();
  if (data == null) return null;
  final pixels = TransferableTypedData.fromList([data.buffer.asUint8List()]);
  return Isolate.run(() => fingerprintOf(pixels.materialize().asUint8List(), width, height));
}
