import 'dart:async';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';
import 'package:path_provider/path_provider.dart';

import 'core/phone_library.dart';
import 'core/store.dart';
import 'core/sweeper.dart';
import 'ui/home.dart';
import 'ui/look.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  await SystemChrome.setPreferredOrientations([DeviceOrientation.portraitUp]);
  final folder = await getApplicationSupportDirectory();
  final sweeper = Sweeper(PhoneLibrary(), Store(Directory('${folder.path}/sweep')), fingerprintJpeg);
  runApp(SweepApp(sweeper));
  unawaited(sweeper.start());
}

class SweepApp extends StatelessWidget {
  const SweepApp(this.sweeper, {super.key});
  final Sweeper sweeper;

  @override
  Widget build(BuildContext context) => MaterialApp(
    title: '사진 정리',
    debugShowCheckedModeBanner: false,
    theme: lookTheme(Look.light),
    darkTheme: lookTheme(Look.dark),
    home: Home(sweeper),
  );
}
