# -*- coding: utf-8 -*-
# Copyright (c) 2026 Dmitry Sergienko
# GNU General Public License v3.0+ (see LICENSE or https://www.gnu.org/licenses/gpl-3.0.txt)
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import absolute_import, division, print_function

__metaclass__ = type

DOCUMENTATION = """
author: Dmitry Sergienko (@OWNER)
name: cli
short_description: Terminal plugin for TP-Link JetStream switches
description:
  - Recognizes TP-Link JetStream CLI prompts (including the C(Press any key to continue) pager),
    error messages and privilege escalation with C(enable).
  - The switch has no command to disable paging; the paging is handled by the
    P(tplink.jetstream.cli#cliconf) cliconf plugin.
version_added: 1.0.0
"""

import json

from ansible.errors import AnsibleConnectionFailure
from ansible.module_utils.common.text.converters import to_bytes, to_text

from ansible_collections.ansible.netcommon.plugins.plugin_utils.terminal_base import TerminalBase
from ansible_collections.tplink.jetstream.plugins.plugin_utils.jetstream import (
    CONFIG_PROMPT_RE,
    ERROR_RE,
    PAGER_RE,
    PASSWORD_PROMPT,
    PROMPT_RE,
    is_config_prompt,
)


class TerminalModule(TerminalBase):
    terminal_stdout_re = [PROMPT_RE, PAGER_RE]

    terminal_stderr_re = [ERROR_RE]

    terminal_config_prompt = CONFIG_PROMPT_RE

    def on_open_shell(self):
        # Paging cannot be disabled on these switches and there are no other
        # terminal parameters to set; nothing must be sent here.
        pass

    def _prompt_text(self):
        return to_text(self._get_prompt(), errors="surrogate_or_strict").strip()

    def on_become(self, passwd=None):
        if self._prompt_text().endswith("#"):
            return

        cmd = {
            "command": "enable",
            "prompt": PASSWORD_PROMPT,
            "answer": passwd or "",
            "prompt_retry_check": True,
        }
        try:
            self._exec_cli_command(to_bytes(json.dumps(cmd), errors="surrogate_or_strict"))
        except AnsibleConnectionFailure as exc:
            raise AnsibleConnectionFailure(
                "unable to elevate privilege to enable mode, at prompt [%s] with error: %s"
                % (self._prompt_text(), exc.message)
            )

        if not self._prompt_text().endswith("#"):
            raise AnsibleConnectionFailure(
                "unable to elevate privilege to enable mode, still at prompt [%s]" % self._prompt_text()
            )

    def on_unbecome(self):
        if is_config_prompt(self._get_prompt()):
            self._exec_cli_command(b"end")
        if self._prompt_text().endswith("#"):
            # "exit" returns from Privileged EXEC to User EXEC mode.
            self._exec_cli_command(b"exit")
