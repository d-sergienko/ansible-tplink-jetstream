# -*- coding: utf-8 -*-
# Copyright (c) 2026 Dmitry Sergienko
# GNU General Public License v3.0+ (see LICENSE or https://www.gnu.org/licenses/gpl-3.0.txt)
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import re

import pytest

from ansible_collections.tplink.jetstream.plugins.plugin_utils.jetstream import (
    ERROR_RE,
    PAGER_RE,
    PASSWORD_PROMPT,
    PROMPT_RE,
    clean_page,
    find_page_end,
    is_config_prompt,
    is_pager,
    join_pages,
    parse_system_info,
)

PAGER = b"Press any key to continue (Q to quit)\x00"
ERASE = b"\r" + b" " * 38 + b"\r"


@pytest.mark.parametrize(
    "buf",
    [
        b"\r\nsw4-pozhpost-tpl-t1500-28pct>",
        b"\r\n\rsw4-pozhpost-tpl-t1500-28pct#",
        b"show vlan brief\r\n...\r\n\r\n\rT1500G-10PS#",
        b"\r\nsw4-pozhpost-tpl-t15(config)#",
        b"\r\nsw4-pozhpost-tpl-t15(config-if)#",
        b"\r\nsw4-pozhpost-tpl-t15(config-vlan)#",
        b"\r\nsw-1(config-if-range)#",
        b"sw_2.lab>",
        b"\r\nT1500-28PCT# ",
    ],
)
def test_prompt_matches(buf):
    assert PROMPT_RE.search(buf)


@pytest.mark.parametrize(
    "buf",
    [
        # separator lines of show running-config
        b"  spanning-tree\r\n  \r\n#",
        b"#\r\n#",
        # a configuration line ending with a prompt character
        b'\r\n  description "uplink #"',
        b"\r\nlogging buffer level 6 >",
        b"\r\nsw4-pozhpost-tpl-t1500-28pct#show vlan ",
        PAGER,
    ],
)
def test_prompt_does_not_match(buf):
    assert not PROMPT_RE.search(buf)


@pytest.mark.parametrize("buf", [PAGER, PAGER[:-1], b"line\r\n" + PAGER])
def test_pager_matches(buf):
    assert PAGER_RE.search(buf)
    assert is_pager(buf)


@pytest.mark.parametrize("buf", [None, b"", b"\r\nsw#", PAGER + b"\r\nmore"])
def test_pager_does_not_match(buf):
    assert not is_pager(buf)


@pytest.mark.parametrize(
    "buf",
    [
        b"show nonexist\r\n-----------------------------^\r\nError: Bad command\r\n\r\n\rsw>",
        b"show\r\nError: Incomplete command\r\n\r\n\rsw#",
        b"show vlan id abc\r\n----------^\r\nError: Invalid parameter. \r\n\r\n\rsw#",
    ],
)
def test_error_matches(buf):
    assert ERROR_RE.search(buf)


@pytest.mark.parametrize(
    "buf",
    [
        b'  description "Error: none"\r\n',
        b"Login Error: 0\r\n",
        b"show vlan brief\r\nVLAN  Name\r\n",
    ],
)
def test_error_does_not_match(buf):
    assert not ERROR_RE.search(buf)


@pytest.mark.parametrize(
    "buf",
    [
        b"enable\r\nEnter password:",
        b"enable\r\nEnter password\xef\xbc\x9a",
        b"enable-admin\r\nPassword:",
        b"enable-admin\r\nPassword: ",
    ],
)
def test_password_prompt(buf):
    # network_cli compiles prompts as bytes regexes
    assert re.compile(PASSWORD_PROMPT.encode(), re.I).search(buf)


def test_find_page_end_pager():
    buf = b"\r  line 1\r\n  line 2\r\n" + PAGER
    end, at_pager = find_page_end(buf)
    assert at_pager is True
    assert buf[:end] == b"\r  line 1\r\n  line 2\r\n"


def test_find_page_end_prompt():
    buf = b"\rend\r\n\r\n\rsw#"
    end, at_pager = find_page_end(buf)
    assert at_pager is False
    assert buf[:end] == b"\rend\r\n\r\n"


def test_find_page_end_incomplete():
    assert find_page_end(b"  switchport pvid 3\r\n  spann") == (None, False)


def test_clean_page_keeps_indentation():
    raw = ERASE + b'  description "CAM:1"\r\n  spanning-tree\r\n  \r\n#\r\n'
    assert clean_page(raw) == ['  description "CAM:1"', "  spanning-tree", "  ", "#"]


def test_clean_page_last_page():
    raw = ERASE + b"#\r\nend\r\n\r\n\r"
    assert clean_page(raw) == ["#", "end", ""]


def test_clean_page_empty():
    assert clean_page(ERASE) == []


def test_join_pages():
    assert join_pages("a\n b", [[" c", "d"], ["e", "", ""]]) == "a\n b\n c\nd\ne"
    assert join_pages("", [["x"]]) == "x"


@pytest.mark.parametrize(
    "prompt,expected",
    [
        (b"sw4-pozhpost-tpl-t15(config)#", True),
        ("sw(config-if)# ", True),
        (b"\r\nsw(config-vlan)#", True),
        (b"sw4-pozhpost-tpl-t1500-28pct#", False),
        (b"sw>", False),
        (None, False),
    ],
)
def test_is_config_prompt(prompt, expected):
    assert is_config_prompt(prompt) is expected


SYSTEM_INFO = """\
 System Description   - JetStream 24-Port 10/100Mbps + 4-Port Gigabit Smart PoE+ Switch
 System Name          - lab-switch-1
 System Location      - Rack 1
 Contact Information  - www.tp-link.com
 Hardware Version     - T1500-28PCT 2.0
 Software Version     - 1.0.1 Build 20170522 Rel.37775(s)
 Bootloader Version   - TP-LINK  BOOTUTIL(v1.0.0)
 Mac Address          - 00-11-22-33-44-55
 System Time          - 2026-01-01 00:00:00
 Running Time         - 0 day - 2 hour - 42 min - 40 sec
"""


def test_parse_system_info():
    assert parse_system_info(SYSTEM_INFO) == {
        "network_os": "jetstream",
        "network_os_version": "1.0.1 Build 20170522 Rel.37775(s)",
        "network_os_hostname": "lab-switch-1",
        "network_os_model": "T1500-28PCT",
        "network_os_hw_version": "2.0",
        "network_os_platform": "JetStream 24-Port 10/100Mbps + 4-Port Gigabit Smart PoE+ Switch",
        "network_os_mac_address": "00-11-22-33-44-55",
        "network_os_bootloader": "TP-LINK  BOOTUTIL(v1.0.0)",
    }


def test_parse_system_info_empty():
    assert parse_system_info("") == {"network_os": "jetstream"}
