"""Atomic saving of the user's real file (enye.recovery.atomic_write_bytes)."""
import errno
import os
import stat

import pytest

from enye.recovery import (SaveError, apply_eol, atomic_write_bytes,
                           detect_eol, encode_text, save_text_atomically)


def leftovers(directory):
    return [n for n in os.listdir(directory) if n.endswith(".enye-tmp")]


def test_replaces_content(tmp_path):
    target = tmp_path / "novel.md"
    target.write_text("old")
    atomic_write_bytes(str(target), "nueva versión\n".encode())
    assert target.read_text() == "nueva versión\n"
    assert leftovers(tmp_path) == []


def test_creates_new_file_with_umask_mode(tmp_path):
    target = tmp_path / "new.md"
    old = os.umask(0o027)
    try:
        atomic_write_bytes(str(target), b"x")
    finally:
        os.umask(old)
    assert target.read_bytes() == b"x"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640


@pytest.mark.parametrize("failing", ["write", "fsync", "replace"])
def test_disk_full_leaves_original_intact(tmp_path, monkeypatch, failing):
    target = tmp_path / "novel.md"
    original = "Capítulo 1\n" * 1000
    target.write_text(original)
    real = getattr(os, failing)

    def boom(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(os, failing, boom)
    with pytest.raises(SaveError, match="No space left"):
        atomic_write_bytes(str(target), b"truncated")
    monkeypatch.setattr(os, failing, real)
    assert target.read_text() == original
    assert leftovers(tmp_path) == []


def test_partial_write_then_failure(tmp_path, monkeypatch):
    """The disk fills up in the middle of the data."""
    target = tmp_path / "novel.md"
    target.write_bytes(b"A" * 10000)
    real_write = os.write
    calls = {"n": 0}

    def short_then_fail(fd, data):
        calls["n"] += 1
        if calls["n"] == 1:
            return real_write(fd, bytes(data[:100]))
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(os, "write", short_then_fail)
    with pytest.raises(SaveError):
        atomic_write_bytes(str(target), b"B" * 10000)
    monkeypatch.setattr(os, "write", real_write)
    assert target.read_bytes() == b"A" * 10000
    assert leftovers(tmp_path) == []


def test_unwritable_directory_is_clear_error(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root ignores permissions")
    sub = tmp_path / "ro"
    sub.mkdir()
    target = sub / "novel.md"
    target.write_text("keep me")
    sub.chmod(0o555)
    try:
        with pytest.raises(SaveError, match="Permission denied"):
            atomic_write_bytes(str(target), b"new")
    finally:
        sub.chmod(0o755)
    assert target.read_text() == "keep me"


@pytest.mark.parametrize("mode", [0o600, 0o640, 0o644, 0o664, 0o755])
def test_permissions_preserved(tmp_path, mode):
    target = tmp_path / "novel.md"
    target.write_text("x")
    target.chmod(mode)
    atomic_write_bytes(str(target), b"y")
    assert stat.S_IMODE(target.stat().st_mode) == mode
    assert target.read_bytes() == b"y"


def test_symlink_written_through(tmp_path):
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    real = real_dir / "novel.md"
    real.write_text("old")
    real.chmod(0o640)
    link = tmp_path / "link.md"
    link.symlink_to(os.path.relpath(real, tmp_path))
    written = atomic_write_bytes(str(link), b"new")
    assert written == str(real)
    assert link.is_symlink()
    assert real.read_bytes() == b"new"
    assert stat.S_IMODE(real.stat().st_mode) == 0o640
    # temp file was created next to the target, not next to the link
    assert leftovers(tmp_path) == [] and leftovers(real_dir) == []


def test_symlink_chain(tmp_path):
    real = tmp_path / "real.md"
    real.write_text("old")
    (tmp_path / "a.md").symlink_to("real.md")
    (tmp_path / "b.md").symlink_to("a.md")
    atomic_write_bytes(str(tmp_path / "b.md"), b"new")
    assert real.read_bytes() == b"new"
    assert (tmp_path / "b.md").is_symlink() and (tmp_path / "a.md").is_symlink()


def test_dangling_symlink_creates_target(tmp_path):
    (tmp_path / "link.md").symlink_to("target.md")
    atomic_write_bytes(str(tmp_path / "link.md"), b"new")
    assert (tmp_path / "target.md").read_bytes() == b"new"
    assert (tmp_path / "link.md").is_symlink()


def test_refuses_non_regular(tmp_path):
    with pytest.raises(SaveError):
        atomic_write_bytes(str(tmp_path), b"x")


def test_fsyncs_file_and_directory(tmp_path, monkeypatch):
    target = tmp_path / "novel.md"
    target.write_text("old")
    synced = []
    real_fsync = os.fsync

    def spy(fd):
        synced.append(os.readlink(f"/proc/self/fd/{fd}"))
        return real_fsync(fd)
    monkeypatch.setattr(os, "fsync", spy)
    atomic_write_bytes(str(target), b"new")
    assert any(p.endswith(".enye-tmp") for p in synced)   # the data
    assert str(tmp_path) in synced                        # the rename


def test_line_endings_kept():
    assert detect_eol("a\r\nb\r\n") == "\r\n"
    assert detect_eol("a\nb\n") == "\n"
    assert detect_eol("") == "\n"
    # lines typed in the editor end in \n: converted for CRLF files
    assert apply_eol("a\r\nb\nc", "\r\n") == "a\r\nb\r\nc"
    assert apply_eol("a\r\nb\nc", "\n") == "a\r\nb\nc"   # untouched


def test_encoding_kept_or_utf8_fallback():
    data, used = encode_text("canción", "ISO-8859-1", "\n")
    assert used == "ISO-8859-1" and data == "canción".encode("latin-1")
    data, used = encode_text("canción ✓", "ISO-8859-1", "\n")
    assert used == "UTF-8" and data == "canción ✓".encode()


def test_save_text_atomically_crlf_file(tmp_path):
    target = tmp_path / "dos.md"
    target.write_bytes(b"uno\r\ndos\r\n")
    save_text_atomically(str(target), "uno\r\ndos\r\ntres\n", "UTF-8", "\r\n")
    assert target.read_bytes() == b"uno\r\ndos\r\ntres\r\n"
