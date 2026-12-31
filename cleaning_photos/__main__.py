import argparse
import os
import secrets
import socket
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

from .app import create_app


def lan_address() -> str:
    """같은 공유기의 기기가 이 컴퓨터를 부를 주소. UDP connect는 실제로 아무것도 보내지 않는다."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return "이-컴퓨터의-IP"


def saved_password(data: Path) -> str:
    """처음 한 번 만들어 계속 쓴다. 휴대폰에서 치기 쉽게 헷갈리는 글자는 뺀다."""
    file = data / "phone-password"
    if not file.is_file():
        data.mkdir(parents=True, exist_ok=True)
        file.touch(mode=0o600)
        file.write_text("".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(10)))
    return file.read_text().strip()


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
    parser.add_argument("--phone", action="store_true",
                        help="같은 와이파이의 휴대폰에서도 접속할 수 있게 엽니다")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    # 명령줄 인자는 프로세스 목록에 보이므로 비밀번호는 환경 변수로만 받는다
    password = env("CLEANING_PHOTOS_PASSWORD") or None
    data = args.data.expanduser().resolve()
    if args.phone:
        args.host = "0.0.0.0"
        password = password or saved_password(data)
    local = args.host in ("127.0.0.1", "localhost", "::1")
    if not local and not password:
        sys.exit("다른 기기에서 접속할 수 있게 하려면 CLEANING_PHOTOS_PASSWORD 환경 변수를 설정하세요.")

    app = create_app(data, password,
                     Path(args.trash).expanduser().resolve() if args.trash else None)
    url = f"http://{'localhost' if local or args.phone else args.host}:{args.port}"
    print(f"Cleaning Photos: {url}", flush=True)
    if args.phone:
        print(f"휴대폰(같은 와이파이): http://{lan_address()}:{args.port}\n"
              f"사용자 이름: photos\n비밀번호: {password}", flush=True)
    if (local or args.phone) and not args.no_browser:
        threading.Timer(1, webbrowser.open, [url]).start()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
