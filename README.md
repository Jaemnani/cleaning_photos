# Cleaning Photos

사진 폴더를 고르면 하위 사진을 모두 색인해, 같은 날 찍은 비슷한 사진 중 남길 것을 추천하고
태그와 기간(일/주/월)으로 모아 보여주는 로컬 웹앱입니다. 사진은 외부로 전송되지 않습니다.

## 실행

Python 3.11 이상이 필요합니다.

```bash
pip install .
```

```bash
cleaning-photos
```

브라우저에서 http://localhost:8420 이 열리면 **폴더 추가**로 사진 폴더를 선택합니다.
`ffmpeg`가 설치되어 있으면 동영상 촬영 시각과 썸네일도 읽습니다.

### 시놀로지

**PC에서**: NAS의 사진 폴더를 네트워크 드라이브(SMB)로 연결하고 그 경로를 추가합니다.

**NAS에서** (Container Manager / Docker): 저장소를 NAS에 두고 `.env`를 만든 뒤 실행합니다.

```
CLEANING_PHOTOS_PASSWORD=원하는-비밀번호
PHOTOS_DIR=/volume1/photo
PUID=1026
PGID=100
```

```bash
mkdir -p data && docker compose up -d --build
```

`data` 폴더와 사진 폴더 모두 `PUID` 사용자가 쓸 수 있어야 합니다.
`http://NAS주소:8420`에 사용자 이름 `photos`로 로그인하고 `/photos`를 추가합니다.
HTTP라서 비밀번호가 암호화되지 않으니 내부망에서만 쓰거나 DSM 역방향 프록시로 HTTPS를 붙이세요.

- 공유 공간은 보통 `/volume1/photo`, 개인 공간은 `/volume1/homes/사용자/Photos`입니다.
- `@eaDir`, `#recycle`, `#snapshot`은 색인하지 않습니다.
- Synology Photos의 앨범·태그는 읽거나 바꾸지 않습니다. 정리 후 Synology Photos에 반영되지 않으면 다시 색인하세요.

### 아이폰·안드로이드

휴대폰에 직접 연결하지는 않습니다. 사진을 폴더로 복사하거나 Synology Photos 등으로 백업한 뒤 그 폴더를 추가합니다.
정리 결과는 그 폴더에만 적용되고 휴대폰의 사진은 지워지지 않습니다.
**자동 백업이 켜져 있으면** 버린 사진이 다시 올라올 수 있습니다.

## 정리 화면

왼쪽은 날짜별 묶음, 오른쪽은 고정된 큰 사진과 그 아래 묶음별 썸네일 줄입니다.
위아래로 스크롤하면 묶음이, 좌우로 스크롤(마우스는 Shift+휠)하거나 스와이프하면 사진이 바뀝니다. 남김/버림 표시를 누르면 바뀝니다.
결정은 묶음마다, 하루치씩, 또는 전체를 한 번에 할 수 있고 되돌리기가 됩니다.

| 키 | 동작 |
|---|---|
| ← → | 묶음 안에서 사진 이동 |
| ↑ ↓ | 묶음 이동 |
| Space | 남김/버림 전환 |
| Enter | 결정하고 다음 묶음 |
| Z | 되돌리기 |

## 동작 방식

- **촬영 시각**: EXIF/동영상 정보 → 파일명(`IMG_20240102_030405` 등) → 파일 수정 시각 순으로 씁니다.
- **비슷한 사진**: 같은 날 사진끼리 지각 해시와 색을 비교합니다. 2분 이내에 찍었으면 기준이 느슨해집니다. 완전히 같은 파일은 날짜가 달라도 묶습니다.
- **추천**: 선명도 60%, 해상도 25%, 노출 15%. 눈을 감았는지, 표정이 좋은지는 판단하지 못합니다.
- **함께 움직이는 파일**: 라이브 포토의 MOV, `.AAE`/`.XMP`, 같은 이름의 RAW는 사진과 같이 버리고 복원합니다.
- **태그**: 폴더 이름, 스크린샷, 셀카, 파노라마, 카카오톡, 라이브 포토, 동영상은 자동으로 붙고, 나머지는 여러 장을 선택해 직접 붙입니다. 태그는 색인 DB에만 저장되며 원본 파일은 수정하지 않습니다.
- **휴지통**: 버린 사진은 사진 폴더 안 `.cleaning_photos_trash`로 옮겨집니다. **휴지통 비우기**를 해야 실제로 지워지고 공간이 확보됩니다.

색인 DB와 썸네일은 `~/.cleaning-photos`에 있습니다.

| 옵션 | 환경 변수 | 기본값 |
|---|---|---|
| `--host` | `CLEANING_PHOTOS_HOST` | `127.0.0.1` |
| `--port` | `CLEANING_PHOTOS_PORT` | `8420` |
| `--data` | `CLEANING_PHOTOS_DATA` | `~/.cleaning-photos` |
| `--trash` | `CLEANING_PHOTOS_TRASH` | 사진 폴더 안 |
| | `CLEANING_PHOTOS_PASSWORD` | 외부 접속을 열 때 필수 |

## 개발

```bash
pip install -e ".[dev]"
```

```bash
pytest
```

- `media.py` 파일 분석, `scanner.py` 색인, `grouping.py` 묶기와 추천, `trash.py` 파일 이동, `app.py` API, `static/` 화면
- 얼굴 인식이나 사물 태그를 추가한다면 `media.analyze_photo`에서 `Analysis.tags`에 넣으면 됩니다.
