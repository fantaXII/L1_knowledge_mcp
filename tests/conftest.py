"""시험 공용 도우미. 모든 파일은 tmp_path에 만든다."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent


def example_config() -> dict:
    """저장소의 config.yaml(spec §2.1 예시)을 시험의 출발점으로 쓴다."""
    return yaml.safe_load((REPO / "config.yaml").read_text(encoding="utf-8"))


@pytest.fixture
def config_file(tmp_path):
    """paths와 백업 폴더가 tmp_path를 가리키는 config.yaml을 만든다."""
    def write(data=None):
        if data is None:
            data = example_config()
            data["paths"] = {"kb_data": "kb-data", "data": "data", "mirrors": "mirrors"}
            data["backup"]["target_dir"] = str(tmp_path / "backup")
        path = tmp_path / "config.yaml"
        path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
        return path
    return write


@pytest.fixture
def kb_data(tmp_path):
    target = tmp_path / "kb-data"
    shutil.copytree(REPO / "tests" / "fixtures" / "kb_data", target)
    return target


def run_cli(*args):
    """실제 `python -m ...` 실행. 상속 환경(실제 API 키 등)은 넘기지 않는다."""
    return subprocess.run([sys.executable, "-m", *args], cwd=REPO, env={"PATH": "/usr/bin:/bin"},
                          capture_output=True, text=True, timeout=60)
