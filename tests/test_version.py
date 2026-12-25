"""release-it이 올리는 버전 기준들(VERSION, package.json)과 common.version이 어긋나지 않는지."""
import json
import re

from common import version
from tests.conftest import REPO


def test_version_file_matches_package_json_and_common_version():
    text = (REPO / "VERSION").read_text(encoding="utf-8")
    assert text.endswith("\n") and re.fullmatch(r"\d+\.\d+\.\d+(?:-[\w.]+)?", text.strip())
    assert json.loads((REPO / "package.json").read_text(encoding="utf-8"))["version"] == text.strip()
    assert version.get_version() == text.strip() == version.__version__


def test_release_it_config_is_wired_to_version_and_changelog():
    config = json.loads((REPO / ".release-it.json").read_text(encoding="utf-8"))
    assert "@release-it/bumper" not in config["plugins"]  # bumper 대신 after:bump 훅이 VERSION을 쓴다
    hook = config["hooks"]["after:bump"]
    assert "${version}" in hook and hook.rstrip().endswith("> VERSION")
    assert config["plugins"]["@release-it/conventional-changelog"]["infile"] == "CHANGELOG.md"
    assert config["git"]["tagName"] == "v${version}" and config["git"]["requireBranch"] == "main"
    package = json.loads((REPO / "package.json").read_text(encoding="utf-8"))
    assert package["scripts"]["release"] == "release-it"
    assert "@release-it/bumper" not in package.get("devDependencies", {})
