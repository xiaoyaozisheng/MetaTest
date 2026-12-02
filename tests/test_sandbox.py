"""沙箱复制：默认排除运行时数据文件，单文件被占用不应中断评估。"""

from __future__ import annotations

from pathlib import Path

import pytest

from metatest.core import sandbox as sandbox_mod
from metatest.core.sandbox import Sandbox


def _project(root: Path) -> Path:
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (root / "backend" / "data").mkdir(parents=True)
    (root / "backend" / "data" / "example_db.mv.db").write_bytes(b"h2")
    (root / "backend" / "data" / "app.sqlite-wal").write_bytes(b"wal")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (root / "target").mkdir()
    (root / "target" / "Calc.class").write_bytes(b"\xca\xfe")
    (root / "keep.log").write_text("log\n", encoding="utf-8")
    return root


class TestSandboxCopy:
    def test_ignores_runtime_db_and_build_dirs(self, tmp_path):
        _project(tmp_path)
        with Sandbox.create(tmp_path) as sb:
            assert (sb.path / "src" / "app.py").is_file()
            assert not (sb.path / "backend" / "data" / "example_db.mv.db").exists()
            assert not (sb.path / "backend" / "data" / "app.sqlite-wal").exists()
            assert not (sb.path / ".git").exists()
            assert not (sb.path / "target").exists()
            assert sb.skipped == []

    def test_empty_dir_kept(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "pkg").mkdir()
        with Sandbox.create(tmp_path) as sb:
            assert (sb.path / "src" / "pkg").is_dir()

    def test_locked_file_skipped_not_fatal(self, tmp_path, monkeypatch):
        _project(tmp_path)
        real = sandbox_mod._copy_entry

        def flaky(src, dst):
            if Path(src).name == "keep.log":
                raise PermissionError(13, "另一个程序已锁定文件的一部分")
            return real(src, dst)

        monkeypatch.setattr(sandbox_mod, "_copy_entry", flaky)
        with Sandbox.create(tmp_path) as sb:
            assert sb.skipped == ["keep.log"]
            assert (sb.path / "src" / "app.py").is_file()

    def test_extra_excludes(self, tmp_path):
        _project(tmp_path)
        with Sandbox.create(tmp_path, extra_excludes=["*.log"]) as sb:
            assert not (sb.path / "keep.log").exists()

    def test_cleanup_removes_tree(self, tmp_path):
        _project(tmp_path)
        sb = Sandbox.create(tmp_path)
        path = sb.path
        assert path.exists()
        sb.cleanup()
        assert not path.exists()

    def test_create_missing_root_raises(self, tmp_path):
        with pytest.raises(OSError):
            Sandbox.create(tmp_path / "nope")
