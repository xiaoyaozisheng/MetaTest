"""公开仓库卫生门禁测试：敏感信息扫描必须真的能拦。

这组测试守着两件事：

1. **当前仓库可公开**：``scripts/scan_sensitive.py`` 对已跟踪文件跑出 0 条阻断项；
2. **扫描器不失效**：本机路径、密钥、内部代号、误跟踪产物、超大文件都能命中——
   否则门禁会「一直绿」，等于没有。
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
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

    def test_package_fixture_dotdir_is_not_junk(self):
        """包内 `.metatest/` 夹具是发布物，不是本地产物——否则一入库就被门禁拦。"""
        rel = "metatest/metatests/py_equivalent_manual/.metatest/equivalents.yaml"
        found = scanner.scan_blob(rel, b"equivalents:\n  - 'src/norm.py:3:statement_deletion'\n")
        assert not [f for f in found if f["rule"] == "tracked-junk"]
        # 运行目录本身仍按产物处理
        assert [f for f in scanner.scan_blob(".metatest/equivalents.yaml", b"equivalents: []\n")
                if f["rule"] == "tracked-junk"]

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


class TestNoSilentDegradation:
    """git 用不了时必须「喊」，不能悄悄换一种扫法、给出错误结论。

    真实踩过的坑：CI/受限 PATH 下 `git` 起不来，扫描器静默退化为遍历磁盘工作区，
    于是 `.vscode/`、`*.egg-info/`、`.metatest/` 全被当成「已跟踪的产物」，仓库莫名
    变红；反过来敏感文件若不在遍历结果里，还会被放过。两种都必须变成显式失败。
    """

    @staticmethod
    def _break_git(monkeypatch):
        def boom(*args, **kwargs):
            raise FileNotFoundError(2, "系统找不到指定的文件。", "git")

        monkeypatch.setattr(scanner.subprocess, "run", boom)

    def test_git_repo_without_git_raises(self, tmp_path, monkeypatch):
        (tmp_path / ".git").mkdir()
        (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
        self._break_git(monkeypatch)
        with pytest.raises(scanner.ScanUnavailable):
            scanner.scan(tmp_path)

    def test_unavailable_is_not_reported_as_pass(self, tmp_path, monkeypatch, capsys):
        """退出码 2 = 未能判定；绝不能是 0（那就成了假装绿的门禁）。"""
        (tmp_path / ".git").mkdir()
        self._break_git(monkeypatch)
        assert scanner.main(["--root", str(tmp_path)]) == 2
        err = capsys.readouterr().err
        assert "未能判定" in err and "没有生效" in err

    def test_plain_directory_walk_ignores_local_only_dirs(self, tmp_path):
        """没有 .git 的目录（解压的发布包）里，本地产物目录不该被算成误跟踪。"""
        for rel in (".vscode/settings.json", "metatest.egg-info/SOURCES.txt",
                    ".metatest/report.html", "htmlcov/index.html"):
            p = tmp_path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("{}", encoding="utf-8")
        (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")

        report = scanner.scan(tmp_path)
        assert not [f for f in report["fails"] if f["rule"] == "tracked-junk"], report["fails"]
        assert report["ok"]
        assert [p.name for p in report["files"]] == ["ok.py"]

    def test_real_findings_still_surface_in_plain_directory(self, tmp_path):
        """跳过产物目录不能顺手把真问题一起跳过。"""
        leak = tmp_path / "docs" / "deploy.md"
        leak.parent.mkdir(parents=True)
        leak.write_text("home: /home/alice/proj\n", encoding="utf-8")
        report = scanner.scan(tmp_path)
        assert [f["rule"] for f in report["fails"]] == ["personal-path"]


class TestPackagedFixtureData:
    """安装冒烟测出的真实发布缺陷：点目录夹具没进 wheel，pip 用户的 selftest 会挂。

    另一条更隐蔽的同类缺陷（2026-12-06 CI 六个测试作业集体失败）：夹具在本地
    磁盘上存在、却因 `.gitignore` 的 `.metatest/` 规则从未入库，干净克隆里没有。
    所以断言必须是「已跟踪」，不能是「文件存在」——后者在开发机上永远为真。
    """

    def test_pyproject_ships_hidden_metatest_dir(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        assert '"**/.metatest/*.yaml"' in text, "package-data 需显式包含 .metatest 点目录"

    def test_equivalent_fixture_exists(self):
        fixture = (ROOT / "metatest" / "metatests" / "py_equivalent_manual"
                   / ".metatest" / "equivalents.yaml")
        assert fixture.exists(), "等价变异基准缺少 .metatest/equivalents.yaml"

    def test_equivalent_fixture_is_tracked(self):
        rel = "metatest/metatests/py_equivalent_manual/.metatest/equivalents.yaml"
        tracked = _git(ROOT, "ls-files", "--", rel).stdout.strip()
        assert tracked == rel, f"{rel} 未入库：干净克隆里没有它，selftest 会失败"
        ignored = _git(ROOT, "check-ignore", "--no-index", "-v", rel, check=False)
        assert ignored.returncode != 0, f"{rel} 被 .gitignore 挡住：{ignored.stdout.strip()}"

    def test_all_package_dotdir_fixtures_are_tracked(self):
        """包内 `*/.metatest/*.yaml` 全部必须入库——构建产物依赖它们，不能只靠本地文件。"""
        found = sorted((ROOT / "metatest").rglob(".metatest/*.yaml"))
        assert found, "未找到任何包内点目录夹具"
        tracked = set(_git(ROOT, "ls-files", "metatest").stdout.splitlines())
        missing = [
            p.relative_to(ROOT).as_posix() for p in found
            if p.relative_to(ROOT).as_posix() not in tracked
        ]
        assert not missing, f"以下夹具存在但未入库：{missing}"


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    # 显式 utf-8：git 与钩子都输出 UTF-8，Windows runner 默认按 cp1252 解码，
    # 中文提示会变成乱码（甚至解码异常），断言就永远匹配不上。
    return subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=check,
    )


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "hook@example.com")
    _git(repo, "config", "user.name", "hook test")
    _git(repo, "config", "commit.gpgsign", "false")
    return repo


class TestStagedScan:
    """pre-commit 必须看 index，而不是工作区——否则改回干净内容就能绕过。"""

    def test_staged_personal_path_blocks(self, git_repo):
        (git_repo / "notes.md").write_text("home: C:/Users/bob/Desktop/x\n", encoding="utf-8")
        _git(git_repo, "add", "notes.md")
        report = scanner.scan_staged(git_repo)
        assert not report["ok"]
        assert [f["rule"] for f in report["fails"]] == ["personal-path"]

    def test_index_wins_over_working_tree(self, git_repo):
        notes = git_repo / "notes.md"
        notes.write_text("home: C:/Users/bob/Desktop/x\n", encoding="utf-8")
        _git(git_repo, "add", "notes.md")
        notes.write_text("home: examples/python_demo\n", encoding="utf-8")  # 只改工作区
        assert not scanner.scan_staged(git_repo)["ok"], "暂存区内容仍含本机路径，必须拦住"

    def test_clean_index_passes(self, git_repo):
        (git_repo / "notes.md").write_text("home: examples/python_demo\n", encoding="utf-8")
        _git(git_repo, "add", "notes.md")
        report = scanner.scan_staged(git_repo)
        assert report["ok"] and report["scanned"] == 1

    def test_staged_junk_and_secret(self, git_repo):
        junk = git_repo / "node_modules" / "pkg" / "a.js"
        junk.parent.mkdir(parents=True)
        junk.write_text("x\n", encoding="utf-8")
        (git_repo / "conf.py").write_text("token = 'ghp_" + "A" * 24 + "'\n", encoding="utf-8")
        _git(git_repo, "add", ".")
        rules = {f["rule"] for f in scanner.scan_staged(git_repo)["fails"]}
        assert rules == {"tracked-junk", "secret"}

    def test_deleted_files_are_not_scanned(self, git_repo):
        (git_repo / "keep.txt").write_text("clean\n", encoding="utf-8")
        _git(git_repo, "add", "keep.txt")
        _git(git_repo, "commit", "-q", "-m", "init")
        (git_repo / "keep.txt").unlink()
        _git(git_repo, "add", "-A")
        report = scanner.scan_staged(git_repo)
        assert report["ok"] and report["scanned"] == 0


class TestPreCommitHook:
    def test_hook_scans_staged(self):
        text = (ROOT / ".githooks" / "pre-commit").read_text(encoding="utf-8")
        assert text.startswith("#!/bin/sh")
        assert "scan_sensitive.py" in text and "--staged" in text
        assert "--root" in text

    def test_hook_is_tracked_executable(self):
        out = _git(ROOT, "ls-files", "-s", ".githooks/pre-commit").stdout.strip()
        assert out, "钩子未入库：git add .githooks/pre-commit"
        assert out.startswith("100755"), f"钩子缺少可执行位：{out}"

    def test_installer_wires_and_blocks_bad_commit(self, git_repo):
        """端到端：装钩子 → 暂存含本机路径的文件 → git commit 必须失败。"""
        shutil.copytree(ROOT / "scripts", git_repo / "scripts")
        shutil.copytree(ROOT / ".githooks", git_repo / ".githooks")
        install = subprocess.run(
            [sys.executable, str(git_repo / "scripts" / "install_hooks.py")],
            cwd=str(git_repo), capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=True,
        )
        assert "已启用" in (install.stdout or ""), f"安装器输出异常：{install.stdout!r}"
        assert _git(git_repo, "config", "core.hooksPath").stdout.strip() == ".githooks"

        (git_repo / "notes.md").write_text("home: C:/Users/bob/Desktop/x\n", encoding="utf-8")
        _git(git_repo, "add", "notes.md")
        blocked = _git(git_repo, "commit", "-m", "bad", check=False)
        blocked_out = (blocked.stdout or "") + (blocked.stderr or "")
        assert blocked.returncode != 0, f"钩子没有拦住提交：{blocked_out[:800]}"
        assert "提交被拦截" in blocked_out, f"拦截提示缺失：{blocked_out[:800]}"

        bypass = _git(git_repo, "commit", "--no-verify", "-m", "bad", check=False)
        assert bypass.returncode == 0, bypass.stderr
