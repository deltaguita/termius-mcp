"""The tools end to end against a fake Termius: what gets typed, and what is refused."""
import pytest

import server
from conftest import FakeBridge, FakeTerm, _split_rc, foreign_claim, run

LOCAL = "Local Terminal"
WEB = "web-1"


def claim(name=LOCAL):
    return run(server.claim_terminal(name))


# ---- input is refused unless claimed -------------------------------------

def test_run_command_without_claim_sends_nothing(bridge, term):
    with pytest.raises(RuntimeError, match="claim_terminal"):
        run(server.run_command("echo hi", LOCAL))
    assert term.sent == []


def test_send_key_and_send_text_without_claim_send_nothing(bridge, term):
    with pytest.raises(RuntimeError, match="not claimed"):
        run(server.send_key("ctrl-c", LOCAL))
    with pytest.raises(RuntimeError, match="not claimed"):
        run(server.send_text("ls", LOCAL))
    assert term.sent == []


def test_tab_claimed_by_another_session_is_refused(bridge, term):
    foreign_claim(term.id)
    with pytest.raises(RuntimeError, match="claimed by session runtime-other"):
        run(server.run_command("echo hi", LOCAL))
    with pytest.raises(RuntimeError, match="already claimed"):
        claim()
    assert term.sent == []


def test_claim_is_per_tab(bridge, term):
    claim(LOCAL)
    with pytest.raises(RuntimeError, match="not claimed"):
        run(server.send_key("enter", WEB))
    assert bridge.terms[bridge.terms and next(i for i in bridge.terms if i.startswith("bbbb"))].sent == []


def test_release_then_input_is_refused_again(bridge, term):
    claim()
    run(server.release_terminal(LOCAL))
    with pytest.raises(RuntimeError, match="not claimed"):
        run(server.send_key("enter", LOCAL))


def test_cannot_release_someone_elses_claim(bridge, term):
    foreign_claim(term.id)
    with pytest.raises(RuntimeError, match="only its owner can release"):
        run(server.release_terminal(LOCAL))
    assert server._read_claim(term.id) is not None


def test_claim_is_idempotent(bridge):
    claim()
    claim()


def test_claim_listing_shows_owner(bridge, term):
    claim()
    foreign_claim(bridge.terms[next(i for i in bridge.terms if i.startswith("bbbb"))].id)
    out = run(server.list_terminal_sessions())
    assert "claimed by THIS session" in out
    assert "claimed by session runtime-other" in out


# ---- target selection ------------------------------------------------------

def test_input_must_name_the_tab_when_several_are_open(bridge):
    with pytest.raises(RuntimeError, match="Several sessions are open"):
        run(server.claim_terminal(None))


def test_reads_fall_back_to_the_active_tab(bridge):
    assert run(server.read_terminal()).startswith(f"[{LOCAL}]")


def test_session_matches_by_id_prefix_and_ignores_case(bridge):
    assert run(server.read_terminal("AAAA1111")).startswith(f"[{LOCAL}]")
    assert run(server.read_terminal("WEB-1")).startswith(f"[{WEB}]")


def test_ambiguous_or_unknown_session_is_rejected(bridge):
    with pytest.raises(RuntimeError, match="matches no session"):
        run(server.read_terminal("nope"))


def _namesakes(monkeypatch):
    terms = [FakeTerm(f"{i:08x}-0000-0000-0000-000000000000", name=name, protocol="ssh",
                      prompt="me@h $")
             for i, name in enumerate(["dsp 受眾包 server", "adx", "dsp 受眾包 server"])]
    monkeypatch.setattr(server, "Page", lambda: FakeBridge(terms))
    return terms


def test_an_ambiguous_name_lists_only_the_tabs_that_have_it(monkeypatch, lockdir):
    terms = _namesakes(monkeypatch)
    with pytest.raises(RuntimeError, match="2 open tabs match") as e:
        run(server.run_command("uptime", "dsp 受眾包 server"))
    assert "00000000" in str(e.value) and "00000002" in str(e.value)
    assert "adx" not in str(e.value)
    assert all(t.sent == [] for t in terms)


def test_the_one_namesake_this_session_claimed_is_the_one_meant(monkeypatch, lockdir):
    terms = _namesakes(monkeypatch)
    server._write_claim(terms[2].id)
    run(server.send_text("ls", "dsp 受眾包 server"))
    assert terms[2].sent and terms[0].sent == []
    server._write_claim(terms[0].id)               # both ours: a guess again
    with pytest.raises(RuntimeError, match="2 open tabs match"):
        run(server.send_text("ls", "dsp 受眾包 server"))


def test_claim_and_release_never_settle_for_the_namesake_already_held(monkeypatch, lockdir):
    """Asked to take the OTHER one, re-claiming ours would send what follows to the wrong
    host while reporting success."""
    terms = _namesakes(monkeypatch)
    server._write_claim(terms[2].id)
    for call in (server.claim_terminal, server.release_terminal):
        with pytest.raises(RuntimeError, match="2 open tabs match"):
            run(call("dsp 受眾包 server"))
    assert server._mine(server._read_claim(terms[2].id))
    assert terms[0].id[:8] in run(server.claim_terminal(terms[0].id))


def test_a_disconnected_namesake_is_not_preferred(monkeypatch, lockdir):
    terms = _namesakes(monkeypatch)
    server._write_claim(terms[2].id)
    real = FakeBridge._sessions
    monkeypatch.setattr(FakeBridge, "_sessions", lambda self: [
        {**s, "connected": s["id"] != terms[2].id} for s in real(self)])
    with pytest.raises(RuntimeError, match="2 open tabs match"):
        run(server.run_command("uptime", "dsp 受眾包 server"))


def test_a_missing_session_does_not_list_every_open_tab(monkeypatch, lockdir):
    _many_tabs(monkeypatch)
    with pytest.raises(RuntimeError, match="and 12 more") as e:
        run(server.send_text("ls"))
    assert str(e.value).count("host-") == server.HINT_TABS


def test_a_stale_tab_id_says_that_ids_change_on_reconnect(bridge):
    """A tab id from earlier in the conversation still looks valid after Termius
    reconnects the host, and 'matches no session' sends the caller looking for a bug."""
    with pytest.raises(RuntimeError, match="Tab ids change whenever Termius reconnects"):
        run(server.read_terminal("7dc275f4"))


def test_a_plain_wrong_name_is_not_blamed_on_reconnection(bridge):
    with pytest.raises(RuntimeError) as e:
        run(server.read_terminal("web-99"))
    assert "Tab ids change" not in str(e.value)


def _many_tabs(monkeypatch, n=20):
    terms = [FakeTerm(f"{i:08x}-0000-0000-0000-000000000000", name=f"host-{i}",
                      protocol="ssh", prompt=f"me@host-{i} $") for i in range(n)]
    b = FakeBridge(terms)
    monkeypatch.setattr(server, "Page", lambda: b)
    return terms


def test_the_wrong_id_hint_names_a_few_tabs_not_all_of_them(monkeypatch, lockdir):
    """A vault worked for a while has dozens of tabs open. Listing every one of them
    costs more than the mistake it is explaining."""
    _many_tabs(monkeypatch, 20)
    with pytest.raises(RuntimeError) as e:
        run(server.read_terminal("deadbeef"))
    msg = str(e.value)
    assert msg.count("host-") == server.HINT_TABS
    assert "and 12 more (list_terminal_sessions)" in msg


def test_the_hint_puts_this_session_s_own_tabs_first(monkeypatch, lockdir):
    terms = _many_tabs(monkeypatch, 20)
    server._mark_opened(terms[-1].id)                 # ours, and last in the tab list
    with pytest.raises(RuntimeError) as e:
        run(server.read_terminal("deadbeef"))
    assert str(e.value).split("Open: ")[1].startswith("host-19 (")


# ---- run_command ----------------------------------------------------------

def test_run_command_returns_output_and_exit_code_but_not_the_command(bridge, term):
    term.outputs["echo hi"] = ["hi"]
    claim()
    out = run(server.run_command("echo hi", LOCAL, timeout=5))
    assert out == f"[{LOCAL}] exit=0\nhi"            # no "$ echo hi": sent once, paid once
    assert term.ran == ["echo hi"]
    cmd, mark = _split_rc(term.sent[0])
    assert (cmd, term.sent[1]) == ("echo hi", "\r") and mark.startswith("kcrc-")


def test_the_exit_code_marker_is_different_on_every_call(bridge, term):
    """A fixed marker is a string the command's own output can print, and then a command
    that never finished comes back with somebody else's exit code."""
    claim()
    marks = []
    for _ in range(3):
        term.sent.clear()
        run(server.run_command("true", LOCAL, timeout=5))
        marks.append(_split_rc(term.sent[0])[1])
    assert len(set(marks)) == 3


def test_output_that_prints_an_exit_code_marker_is_not_mistaken_for_one(bridge, term):
    """A command echoing a marker-shaped line must not be read as its exit code. Printed
    with THIS call's own marker, which is the only version of this that has any force:
    a made-up marker could never match, so the test would pass whatever the parser did."""
    claim()

    def echo_a_marker(cmd, mark):
        term.ran.append(cmd)
        term.lines += [f"{mark}=99", "still running"]       # the command's own output
        term._finish(mark, 3)                               # the real one, last
    term._execute = echo_a_marker
    out = run(server.run_command("cat log", LOCAL, timeout=5))
    assert "exit=3" in out                                  # the last marker is the code
    assert "=99" in out                                     # the earlier one stays output


def test_run_command_reports_a_failing_exit_code(bridge, term):
    term.outputs["false"] = []
    term.rcs["false"] = 1
    claim()
    assert run(server.run_command("false", LOCAL, timeout=5)) == f"[{LOCAL}] exit=1\n(no output)"


@pytest.mark.parametrize("bad", ["ls -l |", "make all &&", "echo x ||", "echo a \\",
                                 "echo 'oops", 'grep "x',
                                 "echo x |&", "echo x >>&", "echo x <&", "echo x &>",
                                 "echo x &>>"])
def test_a_command_the_shell_could_not_finish_is_refused(bridge, term, bad):
    """Only the unambiguous ones are refused before typing: an unclosed quote or escape,
    a trailing pipeline/AND operator, or a tail that would make the exit-code marker part
    of a pipeline (`|&`) or leave a redirection without a target. Everything else is left
    to the shell; if it does not finish, the tab is blocked until ctrl-c."""
    claim()
    with pytest.raises(ValueError):
        run(server.run_command(bad, LOCAL, timeout=5))
    assert term.sent == []                          # refused before anything was typed


@pytest.mark.parametrize("cmd", ["cat <<EOF", "if true; then echo x",
                                 "for i in 1 2; do echo $i", "while :; do",
                                 "echo $(date", "echo `date", "f() { echo hi",
                                 "echo in", "echo log in", "echo {", "echo $((1<<2))"])
def test_a_command_that_may_not_finish_is_left_to_the_shell(bridge, term, cmd):
    """These used to be rejected by a model of shell grammar, which also rejected valid
    commands (`echo in`, `echo {`, arithmetic `<<`). The marker decides now: if the shell
    waits for more, the call times out and the tab is blocked until ctrl-c."""
    claim()
    run(server.run_command(cmd, LOCAL, timeout=5))
    assert term.ran == [cmd]


def test_a_background_command_still_reports_a_code(bridge, term):
    """`cmd &; printf ...` is a syntax error, so the marker follows `&` without the `;`."""
    term.outputs["sleep 5 &"] = []
    claim()
    out = run(server.run_command("sleep 5 &", LOCAL, timeout=5))
    assert "exit=0" in out
    assert _split_rc(term.sent[0])[0] == "sleep 5 &"


@pytest.mark.parametrize("bad", ["ls # note", "ls #note", "df -h   # check disk"])
def test_a_comment_that_would_swallow_the_marker_is_refused(bridge, term, bad):
    """The comment takes the exit-code suffix with it, and a command with no marker is
    indistinguishable from one that never finished. Refusing says so in one call instead
    of waiting out the timeout and reporting a shrug."""
    claim()
    with pytest.raises(ValueError, match="comment"):
        run(server.run_command(bad, LOCAL, timeout=5))
    assert term.sent == []


@pytest.mark.parametrize("fine", ["echo '# not a comment'", "echo a#b", "grep '#' f",
                                 "echo \"foo # bar\"", "echo \"foo\"#bar",
                                 "echo foo\\;#bar", "echo ${x#pat}"])
def test_a_hash_that_is_not_a_comment_still_runs(bridge, term, fine):
    claim()
    run(server.run_command(fine, LOCAL, timeout=5))
    assert term.ran == [fine]


@pytest.mark.parametrize("complete", ["grep '<<' /etc/hosts", "cat <<< 'x'",
                                      "awk '{print $1}' f", "cut -d' ' -f1 f",
                                      "if true; then echo x; fi", "echo $(date)",
                                      "echo `date`", "f() { echo hi; }; f"])
def test_a_complete_command_is_not_refused_by_the_continuation_check(bridge, term,
                                                                     complete):
    """The check reads the command with quoted spans blanked out, so an operator inside
    quotes is just text. A rule that refused these would be worse than none."""
    claim()
    run(server.run_command(complete, LOCAL, timeout=5))
    assert term.ran == [complete]


def test_a_trailing_semicolon_is_dropped_rather_than_doubled(bridge, term):
    claim()
    run(server.run_command("ls ;", LOCAL, timeout=5))
    assert term.ran == ["ls"]                       # not "ls;;" -- a syntax error


@pytest.mark.parametrize("ps2", ["quote> ", "dquote> ", "heredoc> ", "pipe> ", "cmdand> ",
                                 "> ", ">>> ", ">> ", "continue> "])
def test_a_continuation_prompt_is_not_an_idle_shell(ps2):
    """zsh names its continuation prompt after what it is waiting for; bash and sh just
    print "> ". Each one ends in "> " like a real prompt, and a real PS1 carries
    something of its own."""
    assert not server._is_prompt(ps2.rstrip())
    assert not server._at_prompt({"prompt_line": ps2, "before_cursor": ps2})
    assert server._is_prompt("me@box %")


def test_run_command_reports_no_output(bridge, term):
    claim()
    assert run(server.run_command("true", LOCAL, timeout=5)).endswith("(no output)")


def test_run_command_refuses_while_another_command_is_running(bridge, term):
    term.busy = True
    claim()
    with pytest.raises(RuntimeError, match="not at a shell prompt"):
        run(server.run_command("echo hi", LOCAL))
    assert term.sent == []          # nothing was typed into the running program


def test_run_command_refuses_a_progress_line_that_ends_in_percent(bridge, term):
    """Regression: a running program's last line ('45%') used to pass as a prompt."""
    term.lines[-1] = "Downloading... 45%"
    claim()
    with pytest.raises(RuntimeError, match="not at a shell prompt"):
        run(server.run_command("echo hi", LOCAL))
    assert term.sent == []


def test_run_command_refuses_while_the_screen_is_still_changing(bridge, term):
    """Even if the cursor line looks like a prompt (with trailing space), a screen that
    keeps changing means a program is still drawing."""
    n = {"i": 0}

    def redraw(t):
        n["i"] += 1
        t.lines[-1] = f"progress {n['i']}% "
    term.on_read = redraw
    claim()
    with pytest.raises(RuntimeError, match="still changing"):
        run(server.run_command("echo hi", LOCAL))
    assert term.sent == []


def test_a_command_that_prints_the_prompt_and_keeps_running_is_not_called_done(bridge,
                                                                               term):
    """`printf "$PS1"; sleep 3` puts the current prompt on screen, cursor and all, while
    the command is still in the foreground. Treating a prompt as proof on its own reports
    that as finished, and the next command is typed into the running program."""
    claim()

    def print_the_prompt(cmd, mark):
        term.ran.append(cmd)
        term.lines.append(term.prompt + " ")        # printed by the command, not the shell
    term._execute = print_the_prompt
    out = run(server.run_command('printf "$PS1"; sleep 3', LOCAL, timeout=2))
    assert "status=timeout" in out and "exit=?" in out


def test_run_command_does_not_call_a_stalled_progress_line_done(bridge, term):
    """Regression (found by the live smoke test): a program idling on 'Downloading... 45%'
    for over a second was reported as finished, with its output dropped."""
    state = {"reads": None}
    orig_input = term.input

    def start_download(data):
        if data == "\r":
            term.lines.append("Downloading... 45%")       # running: no new prompt yet
            state["reads"] = 0
        else:
            orig_input(data)
    term.input = start_download

    def tick(t):
        if state["reads"] is not None:
            state["reads"] += 1
            if state["reads"] == 12:                         # ~3 s later the program exits
                mark = _split_rc(t.sent[0])[1]               # the shell prints it, as always
                t.lines += ["finished", "", f"{mark}=0", "me@box % "]
    term.on_read = tick
    claim()
    out = run(server.run_command("dl", LOCAL, timeout=10))
    assert "status:" not in out                              # completed normally
    assert out.splitlines()[-2:] == ["Downloading... 45%", "finished"]


def test_run_command_refuses_when_text_is_already_typed(bridge, term):
    term.lines[-1] = "me@box % rm -rf /tm"
    claim()
    with pytest.raises(RuntimeError, match="not at a shell prompt"):
        run(server.run_command("echo hi", LOCAL))
    assert term.sent == []


def test_run_command_rejects_multiline_commands(bridge, term):
    claim()
    for bad in ("echo a\necho b", "echo a\recho b"):
        with pytest.raises(ValueError, match="one command per call"):
            run(server.run_command(bad, LOCAL))
    assert term.sent == []


def test_run_command_refuses_disconnected_tab(bridge, term, monkeypatch):
    claim()
    orig = bridge._sessions
    monkeypatch.setattr(bridge, "_sessions",
                        lambda: [{**s, "connected": False} for s in orig()])
    with pytest.raises(RuntimeError, match="disconnected"):
        run(server.run_command("echo hi", LOCAL))
    assert term.sent == []


def test_run_command_while_tab_lock_is_held_sends_nothing(bridge, term):
    claim()

    async def go():
        async with server._tab_lock({"id": term.id, "name": LOCAL}):
            await server.run_command("echo hi", LOCAL)
    with pytest.raises(RuntimeError, match="busy"):
        run(go())
    assert term.sent == []


def test_finishing_a_command_never_steals_a_claim_taken_over_meanwhile(bridge, term):
    """If our claim lapsed during a long command and another session claimed the tab,
    the post-command refresh must leave their claim alone."""
    claim()
    orig_input = term.input

    def input_then_lose_claim(data):
        orig_input(data)
        if data == "\r":
            foreign_claim(term.id)
    term.input = input_then_lose_claim
    run(server.run_command("true", LOCAL, timeout=5))
    c = server._read_claim(term.id)
    assert c["session"] == "runtime-other" and not server._mine(c)


# ---- sudo -------------------------------------------------------------------

def test_sudo_validates_first_and_then_runs_the_command_as_root(bridge, term):
    """Two commands: `sudo -v` with the prompt marker in SUDO_PROMPT, answered while
    nothing of the caller's is running, then the command itself under `sudo -n`."""
    term.sudo = "ok"
    term.outputs["tail -1 /var/log/auth.log"] = ["Dec  3 03:44 sudo: sre-wells"]
    claim()
    out = run(server.run_command("tail -1 /var/log/auth.log", LOCAL, timeout=5, sudo=True))
    assert "Dec  3 03:44 sudo: sre-wells" in out and "exit=0" in out
    assert term.ran[0].startswith("SUDO_PROMPT=") and term.ran[0].endswith("sudo -v")
    assert term.ran[-1] == "tail -1 /var/log/auth.log"      # the whole line ran as root
    # the prompt sudo printed for us is not handed back as output
    assert "kcsudo-" not in out


def test_the_sudo_prompt_marker_is_never_put_in_argv(bridge, term):
    """`sudo -p <marker>` is readable by every local user through ps / proc, and a
    program running under that sudo could print the marker and be handed the password.
    SUDO_PROMPT lives in the environment of a setuid binary instead."""
    term.sudo = "ok"
    claim()
    run(server.run_command("id -u", LOCAL, timeout=5, sudo=True))
    typed = " ".join(term.sent)                     # the literal text the server typed
    assert "sudo -p" not in typed and "SUDO_PROMPT=" in typed
    assert "sudo -n --" in typed


def test_the_sudo_prompt_must_be_the_whole_line_not_just_its_end(bridge, term):
    """The marker is not a secret. Anything that can print a line ending with it would
    be handed the password if the test were `endswith`."""
    term.sudo = "ok"
    term.sudo_prompt_prefix = "Enter passphrase for /root/.ssh/id_rsa "
    claim()
    with pytest.raises(RuntimeError, match="could not be authorised"):
        run(server.run_command("id -u", LOCAL, timeout=5, sudo=True))
    assert term.renderer_typed == []                # nothing was typed at the fake prompt


def test_a_line_from_the_command_that_ends_with_the_marker_gets_nothing(bridge, term):
    """Even if the marker leaked, the caller's command runs under `sudo -n`, which never
    prompts, and by then no marker is being watched for at all."""
    term.sudo = "ok"
    claim()
    marks = []
    orig = bridge._typeHostPassword

    def record(tid):
        marks.append(term.sudo_mark)
        return orig(tid)
    bridge._typeHostPassword = record

    def forge_the_prompt(cmd, mark):
        term.ran.append(cmd)
        term.lines.append(f"Enter passphrase {marks[0]}")   # exactly the real marker
        term._finish(mark, 0)
    term._execute = forge_the_prompt
    out = run(server.run_command("deploy.sh", LOCAL, timeout=5, sudo=True))
    assert len(marks) == 1                          # only the validation step answered
    assert term.renderer_typed == [bridge.password]
    assert bridge.password not in out


def test_a_correct_password_is_not_called_refused_just_because_sudo_is_slow(bridge, term):
    """The password is not echoed and the blank line Enter leaves is trimmed away, so
    sudo's prompt stays the last line on screen while PAM is still deciding. Reading that
    as a second prompt refused a CORRECT password on any host slower than one poll."""
    term.sudo = "ok"
    term.sudo_delay = 3                             # PAM takes three polls to accept
    term.outputs["id -u"] = ["0"]
    claim()
    out = run(server.run_command("id -u", LOCAL, timeout=10, sudo=True))
    assert "exit=0" in out and "0" in out
    assert term.renderer_typed == [bridge.password]  # typed once, and accepted
    assert "\x03" not in term.sent                  # nothing was interrupted


def test_a_prompt_this_server_did_not_create_is_interrupted_not_left_waiting(bridge, term):
    """With `passprompt_override` off, or a PAM module asking for an OTP, SUDO_PROMPT
    never appears. Not answering it is right; leaving it on screen is not -- the next
    run_command would type a shell command into whatever is reading."""
    term.sudo = "pam"
    claim()
    with pytest.raises(RuntimeError, match="could not be authorised"):
        run(server.run_command("id -u", LOCAL, timeout=6, sudo=True))
    assert term.renderer_typed == []                # nothing was typed at a foreign prompt
    assert "\x03" in term.sent                      # and it was not left armed


def test_the_password_is_never_typed_by_the_server_or_returned(bridge, term):
    term.sudo = "ok"
    term.outputs["id -u"] = ["0"]
    claim()
    out = run(server.run_command("id -u", LOCAL, timeout=5, sudo=True))
    # the renderer types it inside Termius; the server types the command and Enter only
    assert term.renderer_typed == [bridge.password]
    assert all(bridge.password not in x for x in term.sent)
    assert bridge.password not in out and "0" in out


def test_a_host_with_no_saved_password_is_interrupted_not_left_hanging(bridge, term):
    term.sudo = "ok"
    bridge.no_password = True
    claim()
    with pytest.raises(RuntimeError, match="no password saved"):
        run(server.run_command("id -u", LOCAL, timeout=5, sudo=True))
    assert "\x03" in term.sent                      # ctrl-c, so no prompt is left waiting
    assert term.pending is None


def test_a_rejected_password_is_never_typed_a_second_time(bridge, term):
    term.sudo = "bad"                               # sudo keeps asking
    claim()
    with pytest.raises(RuntimeError, match="was rejected"):
        run(server.run_command("id -u", LOCAL, timeout=20, sudo=True))
    assert "\x03" in term.sent
    assert term.lines.count("Sorry, try again.") == 1


def test_sudo_does_not_answer_a_prompt_from_the_program_it_is_running(bridge, term):
    """Under sudo=true the marker prompt is answered once. If the command then prints its
    own prompt ending in ':' (mysql, ssh-keygen), that is NOT answered -- otherwise the
    host password gets typed into whatever happens to be asking."""
    term.sudo = "ok"
    answered = []
    bridge_answer = bridge._typeHostPassword

    def counting(tid):
        answered.append(tid)
        return bridge_answer(tid)
    bridge._typeHostPassword = counting

    reads = [0]

    def inner_prompt(cmd, mark):
        term.lines.append("Enter password:")        # a program waiting, not sudo

        def finish(t):
            reads[0] += 1
            if reads[0] == 3:
                t.lines += ["done", "", f"{mark}=0", t.prompt + " "]
                t.on_read = None
        term.on_read = finish
    term._execute = inner_prompt
    claim()
    out = run(server.run_command("mysqldump db", LOCAL, timeout=10, sudo=True))
    assert len(answered) == 1                       # only sudo's own marker
    assert "done" in out and "exit=0" in out
    assert "\x03" not in term.sent                  # nothing was interrupted


def test_a_programs_own_password_prompt_is_never_answered(bridge, term):
    """Without sudo=true no marker is watched for at all: mysql's "Enter password:" is
    left to the human, not fed the host password."""
    term.outputs["mysql -u root -p"] = []
    claim()

    def prompt_instead(cmd, mark):
        term.lines.append("Enter password:")         # no prompt comes back
    term._execute = prompt_instead
    out = run(server.run_command("mysql -u root -p", LOCAL, timeout=2))
    assert "status=" in out and "Enter password:" in out     # reported, not finished
    # nothing was typed at it: no password, and no ctrl-c either -- it is the human's
    assert term.renderer_typed == []
    assert _split_rc(term.sent[0])[0] == "mysql -u root -p" and term.sent[1] == "\r"


# ---- send_text / send_key ---------------------------------------------------

def test_send_text_rejects_newlines(bridge, term):
    claim()
    for bad in ("a\nb", "a\rb"):
        with pytest.raises(ValueError, match="newlines"):
            run(server.send_text(bad, LOCAL))
    assert term.sent == []


def test_send_text_types_without_running(bridge, term):
    claim()
    run(server.send_text("ls -la", LOCAL))
    assert term.sent == ["ls -la"] and "\r" not in term.sent


def test_send_key_rejects_unknown_key(bridge, term):
    claim()
    with pytest.raises(ValueError, match="unknown key"):
        run(server.send_key("ctrl-x", LOCAL))
    assert term.sent == []


def test_send_key_sends_the_control_sequence(bridge, term):
    claim()
    run(server.send_key("CTRL-C", LOCAL))
    assert term.sent == ["\x03"]


# ---- dirty tabs -----------------------------------------------------------

def _never_finishes(term):
    """A command that runs and never prints its marker or returns to a prompt."""
    def execute(cmd, mark):
        term.ran.append(cmd)
        term.lines.append("still working")
    term._execute = execute


def test_a_command_that_does_not_finish_blocks_the_tab(bridge, term):
    claim()
    _never_finishes(term)
    out = run(server.run_command("sleep 99", LOCAL, timeout=1))
    assert "status=timeout" in out and "blocked" in out
    assert server._dirty_reason(term.id)
    with pytest.raises(RuntimeError, match="blocked"):
        run(server.run_command("echo next", LOCAL, timeout=1))
    assert term.ran == ["sleep 99"]             # nothing typed into the running program


def test_a_command_that_prints_the_prompt_and_keeps_running_blocks_the_tab(bridge, term):
    """`printf "$PS1"; sleep 3` looks exactly like an idle shell. The marker is the only
    proof the command finished, so this times out and blocks the tab."""
    claim()

    def spoof(cmd, mark):
        term.ran.append(cmd)
        term.lines.append(term.prompt + " ")
    term._execute = spoof
    out = run(server.run_command("printf '$PS1'; sleep 3", LOCAL, timeout=1))
    assert "status=timeout" in out
    assert server._dirty_reason(term.id)
    with pytest.raises(RuntimeError, match="blocked"):
        run(server.run_command("echo next", LOCAL, timeout=1))


def test_a_command_left_at_a_continuation_prompt_blocks_the_tab(bridge, term):
    claim()

    def cont(cmd, mark):
        term.ran.append(cmd)
        term.lines.append(">>> ")
    term._execute = cont
    out = run(server.run_command("if true; then echo x", LOCAL, timeout=1))
    assert "status=timeout" in out
    assert server._dirty_reason(term.id)


def test_a_blocked_tab_refuses_text_and_other_keys_but_not_reading(bridge, term):
    claim()
    server._mark_dirty(term.id, "left by another session")
    with pytest.raises(RuntimeError, match="blocked"):
        run(server.send_text("ls", LOCAL))
    with pytest.raises(RuntimeError, match="blocked"):
        run(server.send_key("enter", LOCAL))
    assert term.sent == []
    assert LOCAL in run(server.read_terminal(LOCAL))


def test_ctrl_c_unblocks_a_tab_that_is_back_at_a_prompt(bridge, term):
    claim()
    server._mark_dirty(term.id, "test")
    out = run(server.send_key("ctrl-c", LOCAL))
    assert "unblocked" in out
    assert server._dirty_reason(term.id) is None
    run(server.run_command("echo ok", LOCAL, timeout=5))
    assert term.ran == ["echo ok"]


def test_ctrl_c_that_does_not_restore_a_prompt_keeps_the_tab_blocked(bridge, term):
    claim()
    server._mark_dirty(term.id, "test")
    term.busy = True                            # the interrupt did not bring a prompt back
    out = run(server.send_key("ctrl-c", LOCAL))
    assert "still blocked" in out
    assert server._dirty_reason(term.id)


def test_a_sudo_prompt_we_cannot_answer_blocks_the_tab(bridge, term):
    term.sudo = "pam"                           # PAM's own prompt, not our marker
    claim()
    with pytest.raises(RuntimeError, match="could not be authorised"):
        run(server.run_command("id -un", LOCAL, timeout=1, sudo=True))
    assert server._dirty_reason(term.id)


def test_the_dirty_marker_is_swept_when_the_tab_is_gone(bridge, term):
    server._mark_dirty(term.id, "test")
    assert server._dirty_path(term.id).exists()
    server._sweep_markers([])                   # Termius has no tabs any more
    assert server._dirty_reason(term.id) is None


def test_the_connect_probe_does_not_type_into_a_blocked_tab(bridge, term):
    server._mark_dirty(term.id, "test")

    async def probe():
        async with server.Page() as p:
            s = await server._resolve(p, LOCAL, strict=True)
            return await server._probe_host(p, s)

    facts, err = run(probe())
    assert facts is None and "blocked" in err
    assert term.sent == []


# ---- read_terminal ----------------------------------------------------------

def test_read_terminal_caps_long_output(bridge, term):
    term.lines = [f"line {i}" for i in range(1000)] + ["me@box % "]
    out = run(server.read_terminal(LOCAL, scrollback=True))
    assert "lines omitted" in out and out.count("\n") <= server.MAX_LINES + 2


def test_read_terminal_needs_no_claim(bridge):
    assert run(server.read_terminal(LOCAL))
