"""서버 버전. 저장소 루트의 VERSION 파일이 기준이다(release 때 .release-it.json의 after:bump 훅이 package.json과 같은 값으로 쓴다)."""
from pathlib import Path

VERSION_FILE = Path(__file__).resolve().parent.parent / "VERSION"


def get_version() -> str:
    """VERSION 파일의 값. 파일이 없으면 빈 문자열."""
    try:
        return VERSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


__version__ = get_version()
