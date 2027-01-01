# 사진 정리 (아이폰 앱)

아이폰 사진첩에서 같은 날 찍은 비슷한 사진을 묶어, 남길 것만 남기고 지웁니다. 사진은 휴대폰 안에서만 비교합니다.

- 좌우로 밀기: 묶음 안의 다른 사진
- 위로 밀기 또는 **다음**: 지금 선택대로 검토한 것으로 하고 다음 묶음
- 아래로 밀기: 이전 묶음
- **검토한 N묶음 적용**: 검토한 묶음에서 버릴 사진을 한꺼번에 지웁니다. 시스템 확인 창이 한 번 뜨고, 지운 사진은 사진 앱의 '최근 삭제된 항목'에서 되살릴 수 있습니다.

iCloud 사진을 쓰면 지운 사진은 같은 계정의 다른 기기에서도 지워집니다.

## TestFlight로 설치

Mac 없이 GitHub Actions가 빌드해서 올립니다.

1. [Certificates, Identifiers & Profiles](https://developer.apple.com/account/resources/identifiers/list)에서 App ID `com.jaemnani.photoSweep`를 등록합니다.
2. [App Store Connect](https://appstoreconnect.apple.com/apps)에서 그 번들 ID로 새 앱을 만듭니다.
3. App Store Connect의 사용자 및 액세스 → 통합 → App Store Connect API에서 **관리(Admin)** 권한의 팀 키를 만듭니다.
4. GitHub 저장소의 Settings → Secrets and variables → Actions에 넣습니다.

| 이름 | 값 |
|---|---|
| `ASC_KEY_ID` | 키 ID |
| `ASC_ISSUER_ID` | Issuer ID |
| `ASC_KEY_P8` | 내려받은 `.p8` 파일의 내용 전체 |
| `APPLE_TEAM_ID` | 개발자 계정의 팀 ID (10자리) |

5. Actions → **iPhone 앱** → Run workflow를 누릅니다.

## 개발

Flutter 3.50.4에서 `flutter test`. `integration_test/`는 사진이 든 시뮬레이터가 필요하며 CI가 준비합니다.

- `lib/core/` 비교(`fingerprint.dart`), 묶기와 추천(`grouping.dart`), 진행과 적용(`sweeper.dart`), 저장(`store.dart`), 사진첩(`phone_library.dart`)
- `lib/ui/` 화면
