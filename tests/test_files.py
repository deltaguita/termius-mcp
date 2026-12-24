"""put_file / get_file / run_script, against a tab whose commands really run in /bin/sh.

The "remote host" here is this machine, so these exercise the actual command strings
the server types -- base64 spellings, the md5 fallback, wc -c, the marker framing --
not a model of a shell that could agree with a bug.
"""
import hashlib
import os
import re
from pathlib import Path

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
    typed = [c for c in term(sh).ran if "printf '%s'" in c]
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
                        "printf '{start}\\n'; {read} | head -c 40; printf '\\n{end}\\n'")
    with pytest.raises(RuntimeError, match="came back; treat this as a failed read"):
        run(server.get_file(str(src), session=TAB, max_bytes=100_000, timeout=20))


def test_get_file_compares_md5_not_just_the_length(sh, tmp_path, monkeypatch):
    """base64 is decoded with validate=False, so a character the terminal mangled is
    dropped silently. A corruption that keeps the length has to be caught by a checksum,
    which is what put_file already does."""
    src = tmp_path / "same-length"
    src.write_bytes(b"A" * 64)
    monkeypatch.setattr(server, "B64_READ",                    # 64 B's instead of 64 A's
                        "printf '{start}\\n'; printf 'B%.0s' $(seq 64) | base64; "
                        "printf '{end}\\n'")
    with pytest.raises(RuntimeError, match="does not match the host"):
        run(server.get_file(str(src), session=TAB, max_bytes=1000, timeout=20))


def test_get_file_checksums_the_first_n_bytes_so_a_growing_log_still_works(sh, tmp_path):
    """A log is appended to between the size and the read. Only the first n bytes are
    ever read or checksummed, so the bytes that arrived later cannot fail the transfer."""
    src = tmp_path / "live.log"
    src.write_text("first\n")
    t = term(sh)
    orig = t._submit

    def grow(typed):
        if "wc -c" in typed:
            orig(typed)
            with src.open("a") as f:
                f.write("appended after the size was taken\n")
            return
        orig(typed)
    t._submit = grow
    out = run(server.get_file(str(src), session=TAB, max_bytes=1000, timeout=20))
    assert "6 bytes" in out                                    # only "first\n" came back


# ---- modes and leftovers ----------------------------------------------------

def test_a_file_is_created_unreadable_to_other_accounts(sh, tmp_path):
    """The payload may be a key or a config. The host's default umask is usually 022, so
    the write has to narrow it; a `mode` the caller asked for is applied after."""
    dst = tmp_path / "secret.conf"
    run(server.put_file(str(dst), content="token=abc\n", session=TAB, timeout=10))
    assert oct(dst.stat().st_mode & 0o777) == oct(0o600)


def test_the_staging_file_is_not_readable_by_other_accounts_either(sh, tmp_path):
    """The base64 staging file in /tmp holds the whole payload while the transfer runs."""
    t = term(sh)
    modes = []
    orig = t._submit

    def watch(typed):
        orig(typed)
        for m in re.findall(r"/tmp/\.kc-[0-9a-f]+\.b64", typed):
            if Path(m).exists():
                modes.append(oct(Path(m).stat().st_mode & 0o777))
    t._submit = watch
    run(server.put_file(str(tmp_path / "x"), content="payload here", session=TAB,
                        timeout=10))
    assert modes and set(modes) == {oct(0o600)}


def test_an_explicit_mode_still_wins(sh, tmp_path):
    dst = tmp_path / "hook.sh"
    run(server.put_file(str(dst), content="#!/bin/sh\ntrue\n", session=TAB, mode="755",
                        timeout=10))
    assert oct(dst.stat().st_mode & 0o777) == oct(0o755)


def test_a_tab_that_never_connects_does_not_keep_this_calls_claim(sh, tmp_path,
                                                                  monkeypatch):
    """`host=` opens and claims. If the tab never comes up, the call fails -- and used to
    leave its own claim sitting on the tab for the next quarter of an hour, because the
    check ran before the block that releases it."""
    tab = {"id": "bbbb2222-0000-0000-0000-000000000002", "name": "web-1",
           "connected": False}

    async def never_connects(host, **kw):
        server._write_claim(tab["id"])
        return {"kind": "opened", "s": tab, "new_claim": True, "trouble": "nothing answered"}
    monkeypatch.setattr(server, "_connect_tab", never_connects)
    with pytest.raises(RuntimeError, match="never connected"):
        run(server.put_file(str(tmp_path / "x"), content="y", host="web-1", timeout=10))
    assert server._read_claim(tab["id"]) is None


def _staged(b, suffix):
    """The temp paths this call actually used, read back out of the commands it typed --
    globbing /tmp would also find what an earlier run left there."""
    return {m for c in b.terms[TAB].ran
            for m in re.findall(r"/tmp/\.kc-[0-9a-f]+" + re.escape(suffix), c)}


def test_a_failed_decode_leaves_no_payload_behind_on_the_host(sh, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "B64_DEC", "false")
    with pytest.raises(RuntimeError, match="decoding on the host failed"):
        run(server.put_file(str(tmp_path / "x"), content="payload", session=TAB, timeout=10))
    staged = _staged(sh, ".b64")
    assert staged and not [f for f in staged if Path(f).exists()]


def test_a_script_that_could_not_be_uploaded_is_not_left_on_the_host(sh, monkeypatch):
    monkeypatch.setattr(server, "B64_DEC", "false")
    with pytest.raises(RuntimeError):
        run(server.run_script(script="#!/bin/sh\necho hi\n", session=TAB, timeout=10))
    scripts = _staged(sh, ".sh")
    assert scripts and not [f for f in scripts if Path(f).exists()]


def test_a_step_whose_marker_never_came_back_is_a_failure_not_a_pass(sh, tmp_path,
                                                                     monkeypatch):
    """Without a code there is no evidence the step worked, and "md5 verified on both
    sides" would be a claim about nothing."""
    monkeypatch.setattr(server, "_rc_suffix", lambda mark: "")   # no marker is ever asked for
    with pytest.raises(RuntimeError, match="none came back"):
        run(server.put_file(str(tmp_path / "f"), content="x", session=TAB, timeout=10))


def test_a_step_that_is_done_but_carries_no_code_is_a_failure(sh, monkeypatch):
    """L5: `done` with rc None must not pass. The marker-based _exec makes this nearly
    unreachable, which is exactly why the old test (no marker requested) never exercised
    it -- it failed earlier, on status, and would still pass if rc None were accepted."""
    async def fake_exec(p, s, command, timeout, sudo=False):
        return {"status": "done", "rc": None, "body": ["x"]}
    monkeypatch.setattr(server, "_exec", fake_exec)
    with pytest.raises(RuntimeError, match="none came back"):
        run(server._step(None, {"id": "t", "name": "t"}, "true", 5, "testing"))


@pytest.mark.parametrize("kwargs", [
    {"remote_path": "/tmp/a\nrm -rf /", "content": "x"},
    {"remote_path": "/tmp/a", "content": "x", "mode": "755\nid"},
])
def test_put_file_refuses_a_newline_in_a_parameter(sh, kwargs):
    with pytest.raises(ValueError, match="single line"):
        run(server.put_file(session=TAB, **kwargs))


@pytest.mark.parametrize("kwargs", [{"args": "a\nid"}, {"interpreter": "sh\nid"}])
def test_run_script_refuses_a_newline_in_a_parameter(sh, kwargs):
    with pytest.raises(ValueError, match="single line"):
        run(server.run_script(script="echo hi\n", session=TAB, **kwargs))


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
    # PATH is the fake directory ONLY. Including /usr/bin or /bin would find a real
    # md5sum (it is in /sbin on this machine, but /usr/bin on Linux), the md5sum branch
    # would be taken, and the branch under test would never run.
    r = subprocess.run(["/bin/sh", "-c", server.MD5.format(src=str(target))],
                       capture_output=True, text=True, env={"PATH": str(fake_bin)})
    assert r.returncode == 0
    assert r.stdout.strip() == "deadbeefcafe", f"no checksum came back: {r.stdout!r}"


def test_the_md5_branch_is_really_chosen_by_what_the_host_has(tmp_path):
    """The reverse case, so the test above cannot pass by accident: with md5sum present,
    its answer is the one that comes back."""
    import subprocess
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "md5sum").write_text('#!/bin/sh\nprintf "%s  -\\n" "feedfacefeed"\n')
    (fake_bin / "md5").write_text('#!/bin/sh\nprintf "%s\\n" "deadbeefcafe"\n')
    for name in ("md5sum", "md5"):
        os.chmod(fake_bin / name, 0o755)
    target = tmp_path / "f"
    target.write_text("hello")
    # fake_bin first, so the fake md5sum shadows the real one; the rest of PATH is there
    # because this branch pipes through `cut`.
    r = subprocess.run(["/bin/sh", "-c", server.MD5.format(src=str(target))],
                       capture_output=True, text=True,
                       env={"PATH": f"{fake_bin}:/usr/bin:/bin"})
    assert r.stdout.strip() == "feedfacefeed"


def test_the_base64_decode_falls_back_to_the_bsd_spelling(sh, tmp_path, monkeypatch):
    """GNU decodes with -d, BSD with -D. The `||` fallback is the only thing that makes
    the same command work on both, and nothing exercised it on a host that has -d."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    real = "/usr/bin/base64"
    (fake_bin / "base64").write_text(
        '#!/bin/sh\n'
        'if [ "$1" = "-d" ]; then echo "base64: illegal option -- d" >&2; exit 1; fi\n'
        # GNU has no -D, so this passes on Linux too
        f'if [ "$1" = "-D" ]; then shift; exec {real} -d "$@"; fi\n'
        f'exec {real} "$@"\n')
    os.chmod(fake_bin / "base64", 0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}:{os.environ['PATH']}")
    dst = tmp_path / "viaD.txt"
    body = "decoded by the BSD spelling\n"
    run(server.put_file(str(dst), content=body, session=TAB, timeout=20))
    assert dst.read_text() == body
    assert any("-D" in c for c in term(sh).ran)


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


def test_run_script_takes_an_interpreter_with_a_flag(sh):
    """`interpreter="python3 -u"` is a command and a flag. Quoting the whole string looks
    for a file called "python3 -u" and gets exit 127."""
    out = run(server.run_script(script="print('unbuffered')\n", interpreter="python3 -u",
                                session=TAB, timeout=30))
    assert "unbuffered" in out and "exit=0" in out


class TwoLinePromptTerm(ShellTerm):
    """A tab whose prompt takes two rows, as powerlevel10k, starship and Kali's default
    do. The first row is part of the prompt, not output."""

    def _submit(self, typed):
        super()._submit(typed)
        self.lines[-1:] = ["|--(user@host)-[~]", self.prompt + " "]


@pytest.fixture
def sh2(monkeypatch, lockdir, tmp_path):
    term = TwoLinePromptTerm(TAB, name="web-1", protocol="ssh", prompt="|-$")
    b = FakeBridge([term])
    monkeypatch.setattr(server, "Page", lambda: b)
    monkeypatch.setattr(server, "XFER_DIR", tmp_path / "down")
    server._write_claim(TAB)
    return b


def test_a_two_line_prompt_does_not_reach_the_transfer_as_data(sh2, tmp_path):
    """The row above the cursor is still prompt. Read back as data it became the host's
    md5 in put_file and the file size in get_file, so both reported failure on a file
    that was perfectly fine."""
    dst = tmp_path / "framed.txt"
    body = "written under a framed prompt\n"
    out = run(server.put_file(str(dst), content=body, session=TAB, timeout=20))
    assert dst.read_text() == body and "verified" in out
    back = run(server.get_file(str(dst), session=TAB, max_bytes=1000, timeout=20))
    assert f"{len(body.encode())} bytes" in back


def test_a_two_line_prompt_is_not_returned_as_output(sh2):
    out = run(server.run_command("echo hi", session=TAB, timeout=10))
    assert out.splitlines()[-1] == "hi"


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


def _unfinished_script(monkeypatch):
    """The script line hangs; everything else really runs."""
    real = server._run_one

    async def one(p, s, typed, timeout, sudo_mark=None):
        if typed.startswith("sh /tmp/.kc-"):
            return {"status": "timeout", "rc": None, "body": ["step 1 done"]}
        return await real(p, s, typed, timeout, sudo_mark)
    monkeypatch.setattr(server, "_run_one", one)


def test_a_script_that_times_out_returns_its_output_and_where_it_is(sh, monkeypatch):
    """The cleanup rm hit the blocked tab and its error replaced everything printed."""
    _unfinished_script(monkeypatch)
    out = run(server.run_script(script="echo hi\n", session=TAB, timeout=5))
    left = Path(re.search(r"/tmp/\.kc-\w+\.sh", out).group())
    try:
        assert "step 1 done" in out and "status=timeout" in out
        assert "may still be running" in out and left.exists()
        assert not any(c.startswith("rm -f") and str(left) in c for c in term(sh).ran)
        assert server._dirty_reason(TAB)            # still blocked until ctrl-c
    finally:
        left.unlink(missing_ok=True)


def _hang(monkeypatch, needle):
    """Commands containing `needle` never finish; everything else really runs."""
    real = server._run_one

    async def one(p, s, typed, timeout, sudo_mark=None):
        if needle in typed:
            return {"status": "timeout", "rc": None, "body": []}
        return await real(p, s, typed, timeout, sudo_mark)
    monkeypatch.setattr(server, "_run_one", one)


def _named(text, ext):
    return Path(re.search(rf"/tmp/\.kc-\w+\.{ext}", text).group())


def test_a_cleanup_that_fails_does_not_hide_the_result(sh, monkeypatch):
    real = server._run_one

    async def one(p, s, typed, timeout, sudo_mark=None):
        if typed.startswith("rm -f") and typed.endswith(".sh"):
            return {"status": "done", "rc": 1, "body": ["rm: denied"]}
        return await real(p, s, typed, timeout, sudo_mark)
    monkeypatch.setattr(server, "_run_one", one)
    out = run(server.run_script(script="echo hi\nexit 3\n", session=TAB, timeout=20))
    left = _named(out, "sh")
    assert left.exists()
    left.unlink()
    assert "exit=3" in out and "hi" in out and "the script finished" in out
    assert "The tab is blocked" not in out


def test_an_upload_that_hangs_names_the_staging_file_not_the_script(sh, monkeypatch):
    """The payload sits in the .b64; the .sh was never created, so naming it is wrong."""
    _hang(monkeypatch, "printf '%s'")
    with pytest.raises(RuntimeError, match="writing chunk 1/1 failed") as e:
        run(server.run_script(script="echo hi\n", session=TAB, timeout=5))
    text = str(e.value)
    assert _named(text, "b64") and ".sh" not in text
    assert f"send_key('ctrl-c', session='{TAB[:8]}')" in text
    assert f"claim_terminal('{TAB[:8]}')" in text


def test_a_hang_while_decoding_names_both_files(sh, monkeypatch):
    _hang(monkeypatch, "base64 -d")
    with pytest.raises(RuntimeError, match="decoding on the host failed") as e:
        run(server.run_script(script="echo hi\n", session=TAB, timeout=5))
    _named(str(e.value), "b64").unlink(missing_ok=True)
    assert _named(str(e.value), "sh")


def test_put_file_never_offers_to_remove_the_destination(sh, monkeypatch, tmp_path):
    _hang(monkeypatch, "base64 -d")
    with pytest.raises(RuntimeError) as e:
        run(server.put_file(str(tmp_path / "mine.conf"), content="x", session=TAB, timeout=5))
    _named(str(e.value), "b64").unlink(missing_ok=True)
    assert "mine.conf" not in str(e.value)


def test_an_already_blocked_tab_claims_nothing_was_left(sh):
    server._mark_dirty(TAB, "an earlier command")
    with pytest.raises(RuntimeError, match="Nothing was typed") as e:
        run(server.run_script(script="echo hi\n", session=TAB, timeout=5))
    assert "still on the host" not in str(e.value) and term(sh).ran == []


def test_cleanup_waits_for_the_prompt_to_come_back(sh, monkeypatch):
    """After a refused sudo password the ctrl-c takes a moment; one try left the script."""
    real, tries = server._exec, []

    async def busy(p, s, command, timeout, sudo=False):
        if sudo:
            raise server.SudoRefused("sudo could not be authorised.")
        if command.startswith("rm -f") and command.endswith(".sh"):
            tries.append(command)
            if len(tries) < 3:
                raise RuntimeError("cursor is not at a shell prompt")
        return await real(p, s, command, timeout, sudo)
    monkeypatch.setattr(server, "_exec", busy)
    with pytest.raises(server.SudoRefused):
        run(server.run_script(script="echo hi\n", session=TAB, timeout=5, sudo=True))
    assert len(tries) == 3 and not Path(tries[0].split()[-1]).exists()
