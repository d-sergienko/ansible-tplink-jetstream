# -*- coding: utf-8 -*-
# Copyright (c) 2026 Dmitry Sergienko
# GNU General Public License v3.0+ (see LICENSE or https://www.gnu.org/licenses/gpl-3.0.txt)
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import json
import re

import pytest

from ansible.errors import AnsibleConnectionFailure

from ansible_collections.tplink.jetstream.plugins.terminal.cli import TerminalModule

USER = b"lab-switch-1>"
PRIV = b"lab-switch-1#"
CONF = b"lab-switch-1(config)#"


class FakeConnection(object):
    """Fake network_cli: exec_command() as used by TerminalBase._exec_cli_command()."""

    def __init__(self, prompt, enable_password=None):
        self.prompt = prompt
        self.enable_password = enable_password
        self.commands = []

    def get_prompt(self):
        return self.prompt

    def exec_command(self, cmd):
        try:
            req = json.loads(cmd)
        except ValueError:
            req = {"command": cmd.decode()}
        self.commands.append(req)
        command = req["command"]
        if command == "enable":
            if self.enable_password is None:
                self.prompt = PRIV
                return ""
            # the switch asks for the password; network_cli answers if the prompt matches
            assert re.compile(req["prompt"].encode(), re.I).search(b"enable\r\nEnter password:")
            if req["answer"] != self.enable_password:
                raise AnsibleConnectionFailure("For matched prompt 'Enter password:', answer is not valid")
            self.prompt = PRIV
        elif command == "end":
            self.prompt = PRIV
        elif command == "exit":
            self.prompt = USER if self.prompt == PRIV else PRIV
        return ""


def test_regexes_are_set():
    assert TerminalModule.terminal_stdout_re
    assert TerminalModule.terminal_stderr_re
    assert TerminalModule.terminal_config_prompt.match("sw(config)#")


def test_on_open_shell_sends_nothing():
    conn = FakeConnection(USER)
    TerminalModule(conn).on_open_shell()
    assert conn.commands == []


def test_on_become_already_privileged():
    conn = FakeConnection(PRIV)
    TerminalModule(conn).on_become()
    assert conn.commands == []


def test_on_become_without_password():
    conn = FakeConnection(USER)
    TerminalModule(conn).on_become()
    assert [c["command"] for c in conn.commands] == ["enable"]
    assert conn.commands[0]["answer"] == ""
    assert conn.commands[0]["prompt_retry_check"] is True
    assert conn.prompt == PRIV


def test_on_become_with_password():
    conn = FakeConnection(USER, enable_password="s3cret")
    TerminalModule(conn).on_become(passwd="s3cret")
    assert conn.prompt == PRIV


def test_on_become_wrong_password():
    conn = FakeConnection(USER, enable_password="s3cret")
    with pytest.raises(AnsibleConnectionFailure, match="unable to elevate privilege"):
        TerminalModule(conn).on_become(passwd="wrong")


def test_on_become_still_unprivileged():
    conn = FakeConnection(USER)
    conn.exec_command = lambda cmd: ""  # "enable" silently does nothing
    with pytest.raises(AnsibleConnectionFailure, match="still at prompt"):
        TerminalModule(conn).on_become()


@pytest.mark.parametrize(
    "prompt,expected",
    [
        (CONF, ["end", "exit"]),
        (PRIV, ["exit"]),
        (USER, []),
    ],
)
def test_on_unbecome(prompt, expected):
    conn = FakeConnection(prompt)
    TerminalModule(conn).on_unbecome()
    assert [c["command"] for c in conn.commands] == expected
    assert conn.prompt == USER
