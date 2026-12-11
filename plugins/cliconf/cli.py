# -*- coding: utf-8 -*-
# Copyright (c) 2026 Dmitry Sergienko
# GNU General Public License v3.0+ (see LICENSE or https://www.gnu.org/licenses/gpl-3.0.txt)
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import absolute_import, division, print_function

__metaclass__ = type

DOCUMENTATION = """
author: Dmitry Sergienko (@OWNER)
name: cli
short_description: Cliconf plugin for TP-Link JetStream switches
description:
  - Low level API for sending CLI commands to TP-Link JetStream smart switches
    (T1500/T1500G series and compatible) and for retrieving and changing their configuration.
  - Transparently pages through the C(Press any key to continue (Q to quit)) pager,
    which cannot be disabled on these switches.
  - Enables M(ansible.netcommon.cli_command), M(ansible.netcommon.cli_config)
    and M(ansible.netcommon.cli_backup) for this platform.
version_added: 1.0.0
options:
  config_commands:
    description:
      - Specifies a list of commands that can make configuration changes
        to the target device.
      - When C(ansible_network_single_user_mode) is enabled, if a command sent
        to the device is present in this list, the existing cache is invalidated.
    type: list
    elements: str
    default: []
    vars:
      - name: ansible_jetstream_config_commands
"""

import json
import time

from collections.abc import Mapping

from ansible.errors import AnsibleConnectionFailure
from ansible.module_utils.common.text.converters import to_text

from ansible_collections.ansible.netcommon.plugins.module_utils.network.common.config import (
    NetworkConfig,
    dumps,
)
from ansible_collections.ansible.netcommon.plugins.module_utils.network.common.utils import to_list
from ansible_collections.ansible.netcommon.plugins.plugin_utils.cliconf_base import (
    CliconfBase,
    enable_mode,
)
from ansible_collections.tplink.jetstream.plugins.plugin_utils.jetstream import (
    PAGER_KEY,
    clean_page,
    find_page_end,
    is_config_prompt,
    is_pager,
    join_pages,
    parse_system_info,
)

# Nested lines are indented by one ("vlan" blocks) or two ("interface" blocks)
# spaces; NetworkConfig nests lines by their relative indentation.
CONFIG_INDENT = 1

# Delay between polls of the shell while waiting for the next page.
_POLL_INTERVAL = 0.01


class Cliconf(CliconfBase):
    __rpc__ = CliconfBase.__rpc__ + ["get_diff"]

    def __init__(self, *args, **kwargs):
        super(Cliconf, self).__init__(*args, **kwargs)
        self._device_info = {}

    # ------------------------------------------------------------------ paging

    def send_command(self, command=None, **kwargs):
        """Send a command and return its complete output, following the pager."""
        response = super(Cliconf, self).send_command(command=command, **kwargs)
        if kwargs.get("sendonly") or not is_pager(self._connection.get_prompt()):
            return response
        return self._collect_pages(response)

    def _collect_pages(self, first):
        pages = []
        while True:
            self._connection._ssh_shell.sendall(PAGER_KEY)
            lines, at_pager = self._read_page()
            pages.append(lines)
            if not at_pager:
                break
        # The pages were read past network_cli; send an empty line so that it
        # sees the CLI prompt again and its prompt state stays correct.
        self._connection.send(b"")
        return join_pages(to_text(first, errors="surrogate_then_replace"), pages)

    def _read_page(self):
        """Read one page after a pager key press.

        network_cli cannot be used here: it always appends a carriage return
        (Enter shows only one more line) and strips the leading indentation of
        each response, which would corrupt the first line of every page.
        """
        timeout = self._connection.get_option("persistent_command_timeout")
        deadline = time.time() + timeout
        buf = b""
        while True:
            data = self._read_shell()
            if data:
                buf += data
                end, at_pager = find_page_end(buf)
                if end is not None:
                    return clean_page(buf[:end]), at_pager
            elif time.time() > deadline:
                raise AnsibleConnectionFailure(
                    "timeout (%s seconds) while reading paged output, last received: %r"
                    % (timeout, buf[-200:])
                )
            else:
                time.sleep(_POLL_INTERVAL)

    def _read_shell(self):
        shell = self._connection._ssh_shell
        if self._connection.ssh_type == "libssh":
            return shell.read_bulk_response()
        if shell.recv_ready():
            return shell.recv(65535)
        return b""

    # ------------------------------------------------------------- device info

    def get_device_info(self):
        if not self._device_info:
            self.set_cli_prompt_context()
            try:
                reply = self.get(command="show system-info")
            except AnsibleConnectionFailure:
                # "show" is not available in User EXEC mode (no become):
                # report the platform only and retry on the next call.
                return {"network_os": "jetstream"}
            self._device_info = parse_system_info(to_text(reply, errors="surrogate_or_strict"))
        return self._device_info

    def get_device_operations(self):
        return {
            "supports_diff_replace": True,
            "supports_commit": False,
            "supports_rollback": False,
            "supports_defaults": False,
            "supports_onbox_diff": False,
            "supports_commit_comment": False,
            "supports_multiline_delimiter": False,
            "supports_diff_match": True,
            "supports_diff_ignore_lines": True,
            "supports_generate_diff": True,
            "supports_replace": False,
        }

    def get_option_values(self):
        return {
            "format": ["text"],
            "diff_match": ["line", "strict", "exact", "none"],
            "diff_replace": ["line", "block"],
            "output": [],
        }

    def get_capabilities(self):
        result = super(Cliconf, self).get_capabilities()
        result["rpc"] += ["get_diff", "run_commands"]
        result["device_operations"] = self.get_device_operations()
        result.update(self.get_option_values())
        return json.dumps(result)

    # ----------------------------------------------------------- configuration

    @enable_mode
    def get_config(self, source="running", flags=None, format=None):
        if source not in ("running", "startup"):
            raise ValueError("fetching configuration from %s is not supported" % source)
        if format:
            raise ValueError("'format' value %s is not supported for get_config" % format)

        cmd = "show %s-config %s" % (source, " ".join(to_list(flags)))
        return self.send_command(cmd.strip())

    def get_diff(
        self,
        candidate=None,
        running=None,
        diff_match="line",
        diff_ignore_lines=None,
        path=None,
        diff_replace="line",
    ):
        option_values = self.get_option_values()
        if candidate is None:
            raise ValueError("candidate configuration is required to generate diff")
        if diff_match not in option_values["diff_match"]:
            raise ValueError(
                "'match' value %s in invalid, valid values are %s"
                % (diff_match, ", ".join(option_values["diff_match"]))
            )
        if diff_replace not in option_values["diff_replace"]:
            raise ValueError(
                "'replace' value %s in invalid, valid values are %s"
                % (diff_replace, ", ".join(option_values["diff_replace"]))
            )

        candidate_obj = NetworkConfig(indent=CONFIG_INDENT)
        candidate_obj.load(candidate)

        if running and diff_match != "none":
            running_obj = NetworkConfig(
                indent=CONFIG_INDENT,
                contents=running,
                ignore_lines=diff_ignore_lines,
            )
            config_diff = candidate_obj.difference(
                running_obj,
                path=path,
                match=diff_match,
                replace=diff_replace,
            )
        else:
            config_diff = candidate_obj.items

        return {"config_diff": dumps(config_diff, "commands") if config_diff else ""}

    @enable_mode
    def edit_config(self, candidate=None, commit=True, replace=None, comment=None):
        operations = self.get_device_operations()
        self.check_edit_config_capability(operations, candidate, commit, replace, comment)
        if not commit:
            raise ValueError("check mode is not supported")

        requests = []
        results = []
        self.send_command("configure")
        try:
            for line in to_list(candidate):
                if not isinstance(line, Mapping):
                    line = {"command": line}
                cmd = line["command"].strip()
                if not cmd or cmd == "end" or cmd.startswith(("#", "!")):
                    continue
                line = dict(line, command=cmd)
                out = self.send_command(**line)
                # Configuration commands are silent on success; any output of a
                # non-interactive command is an error message such as
                # "Invalid port number." that carries no "Error:" prefix.
                if out and not line.get("prompt"):
                    raise AnsibleConnectionFailure(
                        "command '%s' failed: %s" % (cmd, to_text(out, errors="surrogate_then_replace"))
                    )
                requests.append(cmd)
                results.append(out)
        finally:
            self.send_command("end")

        return {"request": requests, "response": results}

    # ---------------------------------------------------------------- commands

    def get(
        self,
        command=None,
        prompt=None,
        answer=None,
        sendonly=False,
        newline=True,
        output=None,
        check_all=False,
    ):
        if not command:
            raise ValueError("must provide value of command to execute")
        if output:
            raise ValueError("'output' value %s is not supported for get" % output)
        return self.send_command(
            command=command,
            prompt=prompt,
            answer=answer,
            sendonly=sendonly,
            newline=newline,
            check_all=check_all,
        )

    def run_commands(self, commands=None, check_rc=True):
        if commands is None:
            raise ValueError("'commands' value is required")
        responses = []
        for cmd in to_list(commands):
            if not isinstance(cmd, Mapping):
                cmd = {"command": cmd}
            cmd = dict(cmd)
            output = cmd.pop("output", None)
            if output:
                raise ValueError("'output' value %s is not supported for run_commands" % output)
            try:
                out = self.send_command(**cmd)
            except AnsibleConnectionFailure as exc:
                if check_rc:
                    raise
                out = getattr(exc, "err", to_text(exc))
            responses.append(out)
        return responses

    def set_cli_prompt_context(self):
        """Make sure the CLI is not left in a configuration mode."""
        if self._connection.connected:
            prompt = self._connection.get_prompt()
            if prompt is None:
                raise AnsibleConnectionFailure(
                    message="cli prompt is not identified from the last received"
                    " response window: %s" % self._connection._last_recv_window
                )
            if is_config_prompt(prompt):
                self._connection.queue_message("vvvv", "wrong context, sending end to device")
                self.send_command("end")
