"""put_file / get_file / run_script, against a tab whose commands really run in /bin/sh.

The "remote host" here is this machine, so these exercise the actual command strings
the server types -- base64 spellings, the md5 fallback, wc -c, the marker framing --
not a model of a shell that could agree with a bug.
"""
import hashlib
import os

import pytest

import server
from conftest import FakeBridge, ShellTerm, run

TAB = "aaaa1111-0000-0000-0000-000000000001"


@pytest.fixture
def sh(monkeypatch, lockdir, tmp_path):
    term = ShellTerm(TAB, name="web-1", protocol="ssh", prompt="u@h $")
    b = FakeBridge([term])
    monkeypatch.setattr(server, "Page", lambda: b)
    monkeypatch.setattr(server, "XFER_DIR", tmp_path / "down")
    server._write_claim(TAB)                    # these tools need a claimed tab
    return b


def term(b):
    return b.terms[TAB]


# ---- put_file ---------------------------------------------------------------

def test_put_file_writes_the_bytes_and_verifies_md5_on_both_sides(sh, tmp_path):
    dst = tmp_path / "hello.txt"
    body = "line one\nline two\n"
    out = run(server.put_file(str(dst), content=body, session=TAB, timeout=10))
    assert dst.read_text() == body
    assert hashlib.md5(body.encode()).hexdigest() in out and "verified" in out
    assert f"{len(body.encode())} bytes" in out


def test_put_file_handles_the_quoting_that_breaks_hand_written_heredocs(sh, tmp_path):
    dst = tmp_path / "nasty.py"
    body = ("from __future__ import annotations\n"
            "name = 'it\\'s here'\n"
            'other = "a $VAR and `backticks` and \'quotes\'"\n'
            "# 中文註解與 emoji 🙂\n")
    run(server.put_file(str(dst), content=body, session=TAB, timeout=10))
    assert dst.read_text() == body              # byte for byte, no escaping by the caller


def test_put_file_chunks_a_payload_larger_than_one_typed_line(sh, tmp_path):
    dst = tmp_path / "big.txt"
    body = "x" * (server.XFER_CHUNK * 3)
    run(server.put_file(str(dst), content=body, session=TAB, timeout=20))
    assert dst.read_text() == body
    typed = [c for c in term(sh).ran if c.startswith("printf '%s'")]
    assert len(typed) >= 4 and sum(c.count(">>") for c in typed) == len(typed) - 1


def test_put_file_can_read_from_a_local_file_and_set_a_mode(sh, tmp_path):
    src = tmp_path / "src.sh"
    src.write_text("#!/bin/sh\necho hi\n")
    dst = tmp_path / "dst.sh"
    out = run(server.put_file(str(dst), local_path=str(src), session=TAB,
                              mode="755", timeout=10))
    assert dst.read_text() == src.read_text() and "mode 755" in out
    assert oct(os.stat(dst).st_mode)[-3:] == "755"


def test_put_file_removes_its_staging_file(sh, tmp_path):
    run(server.put_file(str(tmp_path / "f"), content="x", session=TAB, timeout=10))
    staged = [c for c in term(sh).ran if c.startswith("rm -f")]
    assert len(staged) == 1
    path = staged[0].split()[-1].strip("'")
    assert not os.path.exists(path)


def test_put_file_refuses_a_payload_over_the_cap_before_typing_anything(sh, tmp_path):
    with pytest.raises(ValueError, match="over the"):
        run(server.put_file(str(tmp_path / "f"), content="x" * (server.XFER_MAX + 1),
                            session=TAB, timeout=10))
    assert term(sh).ran == []


def test_put_file_wants_exactly_one_source(sh, tmp_path):
    with pytest.raises(ValueError, match="exactly one of content"):
        run(server.put_file(str(tmp_path / "f"), session=TAB))
    with pytest.raises(ValueError, match="exactly one of content"):
        run(server.put_file(str(tmp_path / "f"), content="a", local_path="/etc/hosts",
                            session=TAB))


def test_a_corrupted_arrival_is_reported_not_called_verified(sh, tmp_path, monkeypatch):
    """Mutation-style: if the host's md5 does not match, say so instead of 'verified'."""
    monkeypatch.setattr(server, "MD5", "printf '%s\\n' deadbeef")
    with pytest.raises(RuntimeError, match="arrived corrupted"):
        run(server.put_file(str(tmp_path / "f"), content="x", session=TAB, timeout=10))


# ---- get_file ---------------------------------------------------------------

def test_get_file_returns_a_local_path_not_the_contents(sh, tmp_path):
    src = tmp_path / "remote.log"
    body = "\n".join(f"line {i}" for i in range(400)) + "\n"
    src.write_text(body)
    out = run(server.get_file(str(src), session=TAB, max_bytes=100_000, timeout=20))
    local = out.split(" -> ")[1].split(" (")[0]
    assert open(local).read() == body
    assert "line 399" not in out                    # the file did not land in the output
    assert hashlib.md5(body.encode()).hexdigest() in out
    assert oct(os.stat(local).st_mode)[-3:] == "600"


def test_get_file_can_inline_a_small_text_file(sh, tmp_path):
    src = tmp_path / "small.txt"
    src.write_text("just this\n")
    out = run(server.get_file(str(src), session=TAB, inline=True, timeout=10))
    assert "just this" in out


def test_get_file_round_trips_bytes_that_are_not_text(sh, tmp_path):
    src = tmp_path / "blob.bin"
    data = bytes(range(256)) * 8
    src.write_bytes(data)
    out = run(server.get_file(str(src), session=TAB, inline=True, timeout=20))
    local = out.split(" -> ")[1].split(" (")[0]
    assert open(local, "rb").read() == data
    assert "not text" in out


def test_get_file_refuses_a_file_over_max_bytes_without_reading_it(sh, tmp_path):
    src = tmp_path / "huge.log"
    src.write_text("y" * 5000)
    with pytest.raises(ValueError, match="over max_bytes"):
        run(server.get_file(str(src), session=TAB, max_bytes=1000, timeout=10))
    assert not any(c.startswith("printf 'kcb64") for c in term(sh).ran)


def test_get_file_rejects_a_truncated_read_instead_of_returning_part(sh, tmp_path,
                                                                    monkeypatch):
    """A payload that scrolled out of the terminal buffer would decode cleanly and be
    short -- silently half a file is worse than an error."""
    src = tmp_path / "log"
    src.write_text("\n".join(f"line {i}" for i in range(300)))
    # truncate the FILE, not the base64: GNU base64 wraps at 76 columns and BSD does not,
    # so cutting the encoded stream would mean something different on each platform
    monkeypatch.setattr(server, "B64_READ",
                        "printf '{start}\\n'; head -c 64 {src} | base64; printf '{end}\\n'")
    with pytest.raises(RuntimeError, match="came back; treat this as a failed read"):
        run(server.get_file(str(src), session=TAB, max_bytes=100_000, timeout=20))


def test_the_md5_check_still_works_on_a_host_without_md5sum(tmp_path):
    """BSD and the old userlands have `md5 -q`, not md5sum. The command must not be a
    pipeline whose status comes from `cut`: that exits 0 with empty output and makes an
    unchecked transfer look verified."""
    import subprocess
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "md5").write_text('#!/bin/sh\nshift; printf "%s\\n" "deadbeefcafe"\n')
    os.chmod(fake_bin / "md5", 0o755)
    target = tmp_path / "f"
    target.write_text("hello")
    r = subprocess.run(["/bin/sh", "-c", server.MD5.format(src=str(target))],
                       capture_output=True, text=True,
                       env={"PATH": f"{fake_bin}:/usr/bin:/bin"})
    assert r.returncode == 0
    assert r.stdout.strip() == "deadbeefcafe", f"no checksum came back: {r.stdout!r}"


def test_get_file_reports_a_missing_file_clearly(sh, tmp_path):
    with pytest.raises(RuntimeError, match="could not read the size|sizing"):
        run(server.get_file(str(tmp_path / "nope"), session=TAB, timeout=10))


# ---- run_script -------------------------------------------------------------

def test_run_script_runs_a_multi_line_script_and_returns_output_and_exit_code(sh):
    out = run(server.run_script(script="echo one\necho two\nexit 3\n",
                                session=TAB, timeout=20))
    assert "one" in out and "two" in out and "exit=3" in out


def test_run_script_leaves_no_file_behind(sh):
    out = run(server.run_script(script="echo hi\n", session=TAB, timeout=20))
    rm = [c for c in term(sh).ran if c.startswith("rm -f")]
    path = rm[-1].split()[-1].strip("'")
    assert "hi" in out and not os.path.exists(path)


def test_run_script_honours_a_shebang(sh):
    out = run(server.run_script(script="#!/bin/sh\necho from-shebang\n",
                                session=TAB, timeout=20))
    assert "from-shebang" in out
    assert any(c.startswith("chmod 700") for c in term(sh).ran)


def test_run_script_takes_an_interpreter_and_arguments(sh):
    out = run(server.run_script(script="import sys; print('args:', sys.argv[1:])\n",
                                interpreter="python3", args="a b", session=TAB, timeout=30))
    assert "args: ['a', 'b']" in out and "exit=0" in out


def test_run_script_never_echoes_the_script_text_back(sh):
    body = "echo marker-only\n# a very long comment " + "z" * 500 + "\n"
    out = run(server.run_script(script=body, session=TAB, timeout=20))
    assert "marker-only" in out
    assert "zzzz" not in out                        # the script is not paid for twice


def test_run_script_rejects_an_empty_script(sh):
    with pytest.raises(ValueError, match="empty"):
        run(server.run_script(script="   \n", session=TAB))


def test_run_script_wants_exactly_one_source(sh):
    with pytest.raises(ValueError, match="exactly one of script"):
        run(server.run_script(session=TAB))


# ---- targeting --------------------------------------------------------------

def test_a_tool_needs_exactly_one_of_host_or_session(sh, tmp_path):
    with pytest.raises(ValueError, match="exactly one of host"):
        run(server.put_file(str(tmp_path / "f"), content="x"))
    with pytest.raises(ValueError, match="exactly one of host"):
        run(server.put_file(str(tmp_path / "f"), content="x", host="web-1", session=TAB))


def test_an_unclaimed_tab_is_refused(sh, tmp_path):
    server._claim_path(TAB).unlink()
    with pytest.raises(RuntimeError, match="not claimed"):
        run(server.put_file(str(tmp_path / "f"), content="x", session=TAB))
    assert term(sh).ran == []
