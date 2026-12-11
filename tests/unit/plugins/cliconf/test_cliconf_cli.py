# -*- coding: utf-8 -*-
# Copyright (c) 2026 Dmitry Sergienko
# GNU General Public License v3.0+ (see LICENSE or https://www.gnu.org/licenses/gpl-3.0.txt)
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import json

import pytest

from ansible.errors import AnsibleConnectionFailure, AnsibleError

from ansible_collections.tplink.jetstream.plugins.cliconf.cli import Cliconf

PAGER = b"Press any key to continue (Q to quit)\x00"
ERASE = b"\r" + b" " * 38 + b"\r"
PAGE_LINES = 24

PRIV = b"lab-switch-1#"
USER = b"lab-switch-1>"
CONF = b"lab-switch-1(config)#"
CONF_IF = b"lab-switch-1(config-if)#"


def running_config():
    lines = ["!T1500-28PCT", "#", "vlan 3", ' name "LocalNet"', "#", "hostname lab-switch-1"]
    for port in range(1, 13):
        lines += [
            "#",
            "interface fastEthernet 1/0/%d" % port,
            '  description "CAM%d"' % port,
            "  switchport pvid 3",
            "  spanning-tree",
        ]
    lines += ["#", "end"]
    return lines


RUNNING = running_config()


def paged(lines, prompt, page=PAGE_LINES):
    """Split output into network_cli's sanitized first page and raw continuation pages."""
    first = "\n".join(lines[:page]).strip()
    rest = lines[page:]
    pages = []
    while rest:
        chunk, rest = rest[:page], rest[page:]
        body = ERASE + "\r\n".join(chunk).encode() + b"\r\n"
        pages.append(body + (PAGER if rest else b"\r\n\r" + prompt))
    return first, pages


class FakeShell(object):
    """The pylibssh / paramiko channel used by network_cli."""

    def __init__(self, split=True):
        self.sent = []
        self.pending = []
        self.ready = []
        self.split = split

    def sendall(self, data):
        self.sent.append(data)
        if data == b" " and self.pending:
            page = self.pending.pop(0)
            if self.split:
                # deliver every page in two reads, cutting through the pager text
                cut = len(page) - 10
                self.ready += [page[:cut], page[cut:]]
            else:
                self.ready.append(page)

    def read_bulk_response(self):
        return self.ready.pop(0) if self.ready else b""

    # paramiko API
    def recv_ready(self):
        return bool(self.ready)

    def recv(self, size):
        return self.ready.pop(0)


class FakeConnection(object):
    """The subset of network_cli used by the cliconf plugin, driving a fake switch."""

    def __init__(self, prompt=PRIV, ssh_type="libssh", timeout=2):
        self.ssh_type = ssh_type
        self.connected = True
        self.prompt = prompt  # what network_cli matched last (may be the pager)
        self.mode_prompt = prompt  # the CLI prompt of the current mode
        self.commands = []
        self.replies = {}
        self.failures = {}
        self.timeout = timeout
        self._ssh_shell = FakeShell()
        self._last_recv_window = b""

    # network_cli API
    def get_option(self, name):
        assert name == "persistent_command_timeout"
        return self.timeout

    def get_prompt(self):
        return self.prompt

    def queue_message(self, level, message):
        pass

    def send(self, command, prompt=None, answer=None, newline=True, sendonly=False,
             prompt_retry_check=False, check_all=False, strip_prompt=True):
        assert isinstance(command, bytes)
        assert not self._ssh_shell.pending, "command sent while the pager is active"
        self.commands.append(command)
        if command in self.failures:
            raise AnsibleConnectionFailure(self.failures[command])
        if command == b"configure":
            self.mode_prompt = CONF
        elif command.startswith(b"interface ") and command not in self.replies:
            self.mode_prompt = CONF_IF
        elif command == b"end":
            self.mode_prompt = PRIV
        self.prompt = self.mode_prompt
        if sendonly:
            return None
        reply = self.replies.get(command, "")
        if isinstance(reply, list):
            first, pages = paged(reply, self.prompt)
            if pages:
                self._ssh_shell.pending = pages
                self.prompt = PAGER
            return first
        return reply


@pytest.fixture
def conn():
    return FakeConnection()


@pytest.fixture
def cliconf(conn):
    return Cliconf(conn)


# ----------------------------------------------------------------- paging


@pytest.mark.parametrize("ssh_type", ["libssh", "paramiko"])
@pytest.mark.parametrize("split", [True, False])
def test_get_config_follows_pager(ssh_type, split):
    conn = FakeConnection(ssh_type=ssh_type)
    conn._ssh_shell.split = split
    conn.replies[b"show running-config"] = RUNNING

    config = Cliconf(conn).get_config()

    assert config == "\n".join(RUNNING)
    # one space per page, never a carriage return
    assert conn._ssh_shell.sent == [b" ", b" "]
    # the prompt state is resynchronized through network_cli
    assert conn.commands == [b"show running-config", b""]
    assert conn.prompt == PRIV


def test_page_boundary_keeps_indentation(conn, cliconf):
    conn.replies[b"show running-config"] = RUNNING
    lines = cliconf.get_config().split("\n")
    assert lines[PAGE_LINES] == RUNNING[PAGE_LINES]
    assert lines[PAGE_LINES].startswith("  ")


def test_single_page_output_untouched(conn, cliconf):
    conn.replies[b"show vlan brief"] = "VLAN  Name\n1     System-VLAN"
    assert cliconf.get("show vlan brief") == "VLAN  Name\n1     System-VLAN"
    assert conn._ssh_shell.sent == []
    assert conn.commands == [b"show vlan brief"]


def test_pager_in_config_mode(conn, cliconf):
    conn.prompt = conn.mode_prompt = CONF
    conn.replies[b"?"] = ["  cmd%d - help" % i for i in range(40)]
    out = cliconf.get("?")
    assert out.split("\n")[-1] == "  cmd39 - help"
    assert conn.prompt == CONF


def test_pager_timeout(conn, cliconf):
    conn.timeout = 0.2
    conn.replies[b"show running-config"] = RUNNING
    conn._ssh_shell.sendall = lambda data: None  # the switch never answers
    with pytest.raises(AnsibleConnectionFailure, match="timeout"):
        cliconf.get_config()


def test_sendonly_does_not_page(conn, cliconf):
    conn.replies[b"show running-config"] = RUNNING
    cliconf.send_command("configure", sendonly=True)
    assert conn._ssh_shell.sent == []


# ----------------------------------------------------------------- get_config


def test_get_config_startup_with_flags(conn, cliconf):
    conn.replies[b"show startup-config"] = "!startup"
    assert cliconf.get_config(source="startup") == "!startup"
    cliconf.get_config(flags=["interface", "gigabitEthernet 1/0/1"])
    assert conn.commands[-1] == b"show running-config interface gigabitEthernet 1/0/1"


@pytest.mark.parametrize(
    "kwargs,message",
    [({"source": "candidate"}, "not supported"), ({"format": "json"}, "not supported")],
)
def test_get_config_invalid_args(cliconf, kwargs, message):
    with pytest.raises(ValueError, match=message):
        cliconf.get_config(**kwargs)


def test_get_config_requires_enable():
    with pytest.raises(AnsibleError, match="privilege escalation"):
        Cliconf(FakeConnection(prompt=USER)).get_config()


# ----------------------------------------------------------------- edit_config


def test_edit_config(conn, cliconf):
    resp = cliconf.edit_config(
        candidate=["# comment", "vlan 3999", " name ansible-test", "", "end", "! other comment"]
    )
    assert conn.commands == [b"configure", b"vlan 3999", b"name ansible-test", b"end"]
    assert resp == {"request": ["vlan 3999", "name ansible-test"], "response": ["", ""]}
    assert conn.prompt == PRIV


def test_edit_config_interactive_command(conn, cliconf):
    conn.replies[b"user name x password y"] = "Confirm? y"
    resp = cliconf.edit_config(
        candidate=[{"command": "user name x password y", "prompt": "Confirm", "answer": "y"}]
    )
    assert resp["response"] == ["Confirm? y"]


def test_edit_config_output_is_an_error(conn, cliconf):
    conn.replies[b"interface gigabitEthernet 1/0/99"] = " Invalid port number."
    with pytest.raises(AnsibleConnectionFailure, match="Invalid port number"):
        cliconf.edit_config(candidate=["vlan 10", "interface gigabitEthernet 1/0/99", "description x"])
    assert conn.commands == [b"configure", b"vlan 10", b"interface gigabitEthernet 1/0/99", b"end"]
    assert conn.prompt == PRIV


def test_edit_config_device_error_leaves_config_mode(conn, cliconf):
    conn.failures[b"vlan abc"] = "Error: Invalid parameter."
    with pytest.raises(AnsibleConnectionFailure, match="Invalid parameter"):
        cliconf.edit_config(candidate=["vlan abc"])
    assert conn.commands[-1] == b"end"
    assert conn.prompt == PRIV


@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"candidate": ["vlan 10"], "commit": False}, "check mode"),
        ({"candidate": ["vlan 10"], "replace": True}, "replace"),
        ({"candidate": None}, "candidate"),
        ({"candidate": ["vlan 10"], "comment": "x"}, "comment"),
    ],
)
def test_edit_config_unsupported(conn, cliconf, kwargs, message):
    with pytest.raises(ValueError, match=message):
        cliconf.edit_config(**kwargs)
    assert conn.commands == []


def test_edit_config_requires_enable():
    with pytest.raises(AnsibleError, match="privilege escalation"):
        Cliconf(FakeConnection(prompt=USER)).edit_config(candidate=["vlan 10"])


# ----------------------------------------------------------------- get_diff

RUNNING_TEXT = "\n".join(RUNNING)


def test_get_diff_nested_change(cliconf):
    candidate = 'interface fastEthernet 1/0/1\n  description "NEW"\n  spanning-tree'
    diff = cliconf.get_diff(candidate=candidate, running=RUNNING_TEXT)
    # netcommon renders the commands flat; the CLI context follows the parent line
    assert diff["config_diff"] == 'interface fastEthernet 1/0/1\ndescription "NEW"'


def test_get_diff_no_change(cliconf):
    diff = cliconf.get_diff(candidate='vlan 3\n name "LocalNet"', running=RUNNING_TEXT)
    assert diff["config_diff"] == ""


def test_get_diff_without_running(cliconf):
    diff = cliconf.get_diff(candidate="vlan 10", running=None)
    assert diff["config_diff"] == "vlan 10"


@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"candidate": None}, "candidate"),
        ({"candidate": "vlan 10", "diff_match": "fuzzy"}, "match"),
        ({"candidate": "vlan 10", "diff_replace": "all"}, "replace"),
    ],
)
def test_get_diff_invalid_args(cliconf, kwargs, message):
    with pytest.raises(ValueError, match=message):
        cliconf.get_diff(**kwargs)


# ----------------------------------------------------------------- device info


SYSTEM_INFO = (
    " System Description   - JetStream 8-Port Gigabit Smart PoE Switch with 2 SFP Slots\n"
    " System Name          - lab-switch-1\n"
    " Hardware Version     - T1500G-10PS 1.0\n"
    " Software Version     - 1.0.0 Build 20170607 Rel.38008(s)"
)


def test_get_device_info(conn, cliconf):
    conn.replies[b"show system-info"] = SYSTEM_INFO
    info = cliconf.get_device_info()
    assert info["network_os"] == "jetstream"
    assert info["network_os_model"] == "T1500G-10PS"
    assert info["network_os_hostname"] == "lab-switch-1"
    assert info["network_os_version"] == "1.0.0 Build 20170607 Rel.38008(s)"
    # cached
    cliconf.get_device_info()
    assert conn.commands == [b"show system-info"]


def test_get_device_info_leaves_config_mode(conn, cliconf):
    conn.prompt = conn.mode_prompt = CONF
    conn.replies[b"show system-info"] = SYSTEM_INFO
    cliconf.get_device_info()
    assert conn.commands == [b"end", b"show system-info"]


def test_get_device_info_user_exec_mode(conn, cliconf):
    conn.prompt = conn.mode_prompt = USER
    conn.failures[b"show system-info"] = "Error: Bad command"
    assert cliconf.get_device_info() == {"network_os": "jetstream"}
    # not cached: retried once privileges are available
    del conn.failures[b"show system-info"]
    conn.replies[b"show system-info"] = SYSTEM_INFO
    assert cliconf.get_device_info()["network_os_model"] == "T1500G-10PS"


def test_get_capabilities(conn, cliconf):
    conn.replies[b"show system-info"] = SYSTEM_INFO
    caps = json.loads(cliconf.get_capabilities())
    assert caps["network_api"] == "cliconf"
    assert caps["device_info"]["network_os"] == "jetstream"
    for rpc in ("get_config", "edit_config", "get", "get_diff", "run_commands"):
        assert rpc in caps["rpc"]
    assert caps["device_operations"]["supports_generate_diff"] is True
    assert caps["device_operations"]["supports_replace"] is False
    assert caps["diff_match"] == ["line", "strict", "exact", "none"]


# ----------------------------------------------------------------- commands


def test_get_requires_command(cliconf):
    with pytest.raises(ValueError, match="command"):
        cliconf.get()


def test_get_output_not_supported(cliconf):
    with pytest.raises(ValueError, match="output"):
        cliconf.get("show vlan", output="json")


def test_run_commands(conn, cliconf):
    conn.replies[b"show vlan brief"] = "vlans"
    conn.replies[b"show running-config"] = RUNNING
    out = cliconf.run_commands(["show vlan brief", {"command": "show running-config"}])
    assert out == ["vlans", "\n".join(RUNNING)]


def test_run_commands_errors(conn, cliconf):
    conn.failures[b"show nonexist"] = "Error: Bad command"
    with pytest.raises(AnsibleConnectionFailure):
        cliconf.run_commands(["show nonexist"])
    out = cliconf.run_commands(["show nonexist"], check_rc=False)
    assert "Bad command" in str(out[0])
    with pytest.raises(ValueError, match="output"):
        cliconf.run_commands([{"command": "show vlan", "output": "json"}])
    with pytest.raises(ValueError, match="commands"):
        cliconf.run_commands()


def test_set_cli_prompt_context(conn, cliconf):
    cliconf.set_cli_prompt_context()
    assert conn.commands == []
    conn.prompt = conn.mode_prompt = CONF_IF
    cliconf.set_cli_prompt_context()
    assert conn.commands == [b"end"]
    assert conn.prompt == PRIV


def test_set_cli_prompt_context_unknown_prompt(conn, cliconf):
    conn.prompt = None
    with pytest.raises(AnsibleConnectionFailure, match="cli prompt is not identified"):
        cliconf.set_cli_prompt_context()
