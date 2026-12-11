# -*- coding: utf-8 -*-
# Copyright (c) 2026 Dmitry Sergienko
# GNU General Public License v3.0+ (see LICENSE or https://www.gnu.org/licenses/gpl-3.0.txt)
# SPDX-License-Identifier: GPL-3.0-or-later

"""Shared CLI patterns and helpers for TP-Link JetStream switches.

Everything here is pure (no I/O) so it can be unit tested in isolation and
shared by the ``terminal`` and ``cliconf`` plugins.

Observed device behaviour (T1500-28PCT fw 1.0.1, T1500G-10PS fw 1.0.0):

* Prompts: ``<hostname>>`` (User EXEC), ``<hostname>#`` (Privileged EXEC),
  ``<hostname[:20]>(config)#``, ``(config-if)#``, ``(config-vlan)#`` ...
  The hostname is truncated to 20 characters in configuration modes.
* ``show running-config`` contains separator lines consisting of a single ``#``.
* There is no command to disable paging.  Long output stops with
  ``Press any key to continue (Q to quit)`` followed by a NUL byte.  Space shows
  the next page, Enter shows a single line.  After a key press the switch
  erases the pager text with ``\\r`` + spaces + ``\\r``.
* Command errors are reported as ``Error: <text>`` (``Bad command``,
  ``Incomplete command``, ``Invalid parameter.``); some configuration errors are
  plain sentences (`` Invalid port number.``).  Successful configuration
  commands print nothing.
"""

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import re

# A CLI prompt: a whole line made of the hostname, an optional "(mode)" and ">" or "#".
PROMPT_RE = re.compile(rb"(?:^|[\r\n])[^\s()<>#]{1,32}(?:\([\w./-]+\))?[>#] ?$")

# The pager prompt that waits for a key press.
PAGER_RE = re.compile(rb"Press any key to continue \(Q to quit\)\x00?$")

# Unambiguous command errors.
ERROR_RE = re.compile(rb"(?:^|[\r\n])Error: [^\r\n]*")

# Prompt (as text, stripped) while in any configuration mode.
CONFIG_PROMPT_RE = re.compile(r"^\S+\(config[^)]*\)#$")

# Password prompts of "enable" (docs show a full-width colon, U+FF1A) and "enable-admin".
# A text pattern: network_cli compiles it as a *bytes* regex, so the full-width colon
# is written as its UTF-8 byte escapes.
PASSWORD_PROMPT = r"[\r\n]?[^\r\n]*[Pp]assword\s*(?::|\xef\xbc\x9a)\s*$"

# Erase sequence printed by the switch right after the pager key press.
_ERASE_RE = re.compile(rb"^\r *\r")

# Key that shows the next page (Enter would show only one more line).
PAGER_KEY = b" "


def is_pager(prompt):
    """Return True if ``prompt`` (bytes or None) is the pager prompt."""
    return bool(prompt) and PAGER_RE.search(prompt) is not None


def find_page_end(buf):
    """Locate the end of a page in raw output.

    :returns: ``(content_end, at_pager)``; ``content_end`` is ``None`` while the
        page is incomplete.
    """
    match = PAGER_RE.search(buf)
    if match:
        return match.start(), True
    match = PROMPT_RE.search(buf)
    if match:
        return match.start(), False
    return None, False


def clean_page(raw):
    """Turn the raw bytes of one continuation page into a list of text lines.

    ``raw`` starts right after the pager key press and ends right before the
    next pager prompt or the CLI prompt (see :func:`find_page_end`).
    Indentation is preserved; trailing blank lines of the final page are dropped
    by the caller.
    """
    raw = _ERASE_RE.sub(b"", raw)
    text = raw.decode("utf-8", errors="replace")
    text = text.replace("\r\n", "\n").replace("\r", "").replace("\x00", "")
    if text.endswith("\n"):
        text = text[:-1]
    return text.split("\n") if text else []


def join_pages(first, pages):
    """Join the sanitized first page with cleaned continuation pages."""
    lines = [first] if first else []
    for page in pages:
        lines.extend(page)
    return "\n".join(lines).rstrip()


def is_config_prompt(prompt):
    """Return True if the prompt (bytes or text) is a configuration-mode prompt."""
    if prompt is None:
        return False
    if isinstance(prompt, bytes):
        prompt = prompt.decode("utf-8", errors="replace")
    return CONFIG_PROMPT_RE.match(prompt.strip()) is not None


def parse_system_info(text):
    """Parse ``show system-info`` output into Ansible ``device_info`` keys."""
    fields = {}
    for line in text.splitlines():
        key, sep, value = line.partition(" - ")
        if sep:
            fields[key.strip()] = value.strip()

    info = {"network_os": "jetstream"}
    if "Software Version" in fields:
        info["network_os_version"] = fields["Software Version"]
    if "System Name" in fields:
        info["network_os_hostname"] = fields["System Name"]
    hardware = fields.get("Hardware Version")
    if hardware:
        model, _sep, revision = hardware.partition(" ")
        info["network_os_model"] = model
        if revision:
            info["network_os_hw_version"] = revision
    if "System Description" in fields:
        info["network_os_platform"] = fields["System Description"]
    if "Mac Address" in fields:
        info["network_os_mac_address"] = fields["Mac Address"]
    if "Bootloader Version" in fields:
        info["network_os_bootloader"] = fields["Bootloader Version"]
    return info
