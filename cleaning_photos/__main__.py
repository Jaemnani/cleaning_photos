import argparse
import os
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

from .app import create_app


def main() -> None:
    env = os.environ.get
    parser = argparse.ArgumentParser(prog="cleaning-photos", description="사진 정리 웹앱을 실행합니다")
    parser.add_argument("--host", default=env("CLEANING_PHOTOS_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(env("CLEANING_PHOTOS_PORT", "8420")))
    parser.add_argument("--data", type=Path,
                        default=Path(env("CLEANING_PHOTOS_DATA", "~/.cleaning-photos")),
                        help="색인 DB와 썸네일을 둘 폴더")
    parser.add_argument("--trash", type=Path, default=env("CLEANING_PHOTOS_TRASH"),
                        help="휴지통 폴더 (기본: 사진 폴더 안의 .cleaning_photos_trash)")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    # 명령줄 인자는 프로세스 목록에 보이므로 비밀번호는 환경 변수로만 받는다
    password = env("CLEANING_PHOTOS_PASSWORD") or None
    local = args.host in ("127.0.0.1", "localhost", "::1")
    if not local and not password:
        sys.exit("다른 기기에서 접속할 수 있게 하려면 CLEANING_PHOTOS_PASSWORD 환경 변수를 설정하세요.")

    app = create_app(args.data.expanduser().resolve(), password,
                     Path(args.trash).expanduser().resolve() if args.trash else None)
    url = f"http://{'localhost' if local else args.host}:{args.port}"
    print(f"Cleaning Photos: {url}")
    if local and not args.no_browser:
        threading.Timer(1, webbrowser.open, [url]).start()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
