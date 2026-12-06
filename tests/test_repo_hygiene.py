"""公开仓库卫生门禁测试：敏感信息扫描必须真的能拦。

这组测试守着两件事：

1. **当前仓库可公开**：``scripts/scan_sensitive.py`` 对已跟踪文件跑出 0 条阻断项；
2. **扫描器不失效**：本机路径、密钥、内部代号、误跟踪产物、超大文件都能命中——
   否则门禁会「一直绿」，等于没有。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_spec = importlib.util.spec_from_file_location(
    "scan_sensitive", ROOT / "scripts" / "scan_sensitive.py")
scanner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scanner)


class TestRepositoryIsPublishable:
    def test_no_blocking_findings(self):
        report = scanner.scan(ROOT)
        assert report["scanned"] > 100, "扫描文件数异常偏少，可能 ls-files 失效"
        detail = "\n".join(
            f"{f['path']}:{f['line']} {f['rule']} {f['detail']}" for f in report["fails"]
        )
        assert report["ok"], f"仓库存在阻断级敏感信息：\n{detail}"

    def test_no_tracked_build_junk(self):
        report = scanner.scan(ROOT)
        junk = [f for f in report["fails"] if f["rule"] == "tracked-junk"]
        assert not junk, junk


class TestPersonalPathRule:
    @pytest.mark.parametrize("line", [
        "path = 'C:/Users/alice/Desktop/proj'",
        r"path = 'C:\Users\alice\work'",
        'log: "/home/bob/project/.metatest/app.log"',
        "mac: /Users/carol/code/proj/report.html",
    ])
    def test_detects_local_paths(self, line):
        found = scanner.scan_text("doc.md", line)
        assert [f["rule"] for f in found] == ["personal-path"]

    @pytest.mark.parametrize("line", [
        "path = 'C:/Users/runner/work/repo'",
        "/home/user/project and /Users/shared/cache",
        "https://example.com/home/user/doc",
    ])
    def test_allows_placeholder_users(self, line):
        assert not [f for f in scanner.scan_text("ci.yml", line) if f["rule"] == "personal-path"]


class TestSecretRule:
    @pytest.mark.parametrize("line", [
        "OPENAI='sk-" + "a" * 32 + "'",
        "token: ghp_" + "b" * 36,
        "aws = 'AKIA" + "Q" * 16 + "'",
        "slack = 'xoxb-" + "1234567890-abc'",
        "-----BEGIN RSA PRIVATE KEY-----",
        'password = "hunter2hunter2"',
    ])
    def test_detects_secret_shapes(self, line):
        found = [f for f in scanner.scan_text("cfg.py", line) if f["rule"] == "secret"]
        assert found, f"未命中: {line}"

    def test_ignores_short_or_placeholder_values(self):
        for line in ("password = 'xxx'", "token = ''", "api_key: ${API_KEY}"):
            assert not [f for f in scanner.scan_text("cfg.py", line) if f["rule"] == "secret"]


class TestInternalNameRule:
    def test_env_supplied_names(self, monkeypatch):
        monkeypatch.setenv("METATEST_SENSITIVE_NAMES", "AcmePay, SecretSvc")
        names = scanner.internal_names(ROOT)
        found = scanner.scan_text("notes.md", "deploy for AcmePay is pending", names)
        assert found and found[0]["rule"] == "internal-name"

    def test_local_names_file(self, tmp_path, monkeypatch):
        monkeypatch.delenv("METATEST_SENSITIVE_NAMES", raising=False)
        (tmp_path / ".sensitive-names").write_text("# 内部代号\nAcmePay\n", encoding="utf-8")
        assert scanner.internal_names(tmp_path) == ["AcmePay"]

    def test_no_names_means_no_noise(self, monkeypatch):
        monkeypatch.delenv("METATEST_SENSITIVE_NAMES", raising=False)
        assert not [f for f in scanner.scan_text("a.md", "AcmePay", []) if f["rule"] == "internal-name"]


class TestFileLevelRules:
    def test_tracked_junk_is_blocking(self, tmp_path):
        for rel in ("node_modules/pkg/a.js", "target/x.class", "dist/app.exe",
                    ".metatest/report.html", "debug.log", ".env"):
            p = tmp_path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x", encoding="utf-8")
            found = scanner.scan_path(p, tmp_path)
            assert any(f["rule"] == "tracked-junk" and f["level"] == "FAIL" for f in found), rel

    def test_big_file_is_warning_only(self, tmp_path):
        p = tmp_path / "big.bin"
        p.write_bytes(b"0" * (scanner.BIG_FILE_BYTES + 1024))
        found = scanner.scan_path(p, tmp_path)
        big = [f for f in found if f["rule"] == "big-file"]
        assert big and big[0]["level"] == "WARN"

    def test_binary_content_is_not_text_scanned(self, tmp_path):
        p = tmp_path / "blob.bin"
        p.write_bytes(b"\x00\x01C:/Users/alice/Desktop\x00")
        assert not [f for f in scanner.scan_path(p, tmp_path) if f["rule"] == "personal-path"]

    def test_allowlisted_fixture_skips_text_rules_only(self, tmp_path):
        """放行名单只关文本规则，产物检查照旧——否则等于给该文件开了全免。"""
        fake = "path = 'C:/Users/alice/proj'\n"
        allowed = tmp_path / "tests" / "test_repo_hygiene.py"
        allowed.parent.mkdir(parents=True)
        allowed.write_text(fake, encoding="utf-8")
        assert not scanner.scan_path(allowed, tmp_path)

        other = tmp_path / "other.py"
        other.write_text(fake, encoding="utf-8")
        assert scanner.scan_path(other, tmp_path)


class TestPackagedFixtureData:
    """安装冒烟测出的真实发布缺陷：点目录夹具没进 wheel，pip 用户的 selftest 会挂。"""

    def test_pyproject_ships_hidden_metatest_dir(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        assert '"**/.metatest/*.yaml"' in text, "package-data 需显式包含 .metatest 点目录"

    def test_equivalent_fixture_exists(self):
        fixture = (ROOT / "metatest" / "metatests" / "py_equivalent_manual"
                   / ".metatest" / "equivalents.yaml")
        assert fixture.exists(), "等价变异基准缺少 .metatest/equivalents.yaml"
