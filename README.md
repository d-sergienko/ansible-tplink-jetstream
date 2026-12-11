# TP-Link JetStream Collection for Ansible

`tplink.jetstream` adds TP-Link JetStream smart switches as a platform for
Ansible's [`network_cli`](https://docs.ansible.com/ansible/latest/collections/ansible/netcommon/network_cli_connection.html)
connection. With it the generic network modules of `ansible.netcommon` work with
these switches:

| Module | What you get |
|---|---|
| `ansible.netcommon.cli_command` | run any CLI command and get its complete output |
| `ansible.netcommon.cli_config` | idempotent configuration changes with diff |
| `ansible.netcommon.cli_backup` | configuration backups |

> This is a community project. It is not affiliated with, endorsed by or
> supported by TP-Link.

## Why a dedicated platform

Using `ansible_network_os=cisco.ios.ios` (a common workaround) fails with
`unable to set terminal parameters`, and even when that is suppressed the output
of every longer command is broken, because JetStream switches differ from IOS:

* **The pager cannot be disabled.** There is no `terminal length 0`; long output
  stops at `Press any key to continue (Q to quit)`. The plugin presses Space
  page after page (Enter would show only one more line), removes the pager
  artifacts and keeps the indentation of nested lines across page boundaries.
* **Prompts.** In configuration modes the hostname is truncated to 20 characters
  (`switch-with-a-long-n(config-if)#`), and `show running-config` contains
  separator lines consisting of a single `#`.
* **Errors.** Errors are printed as `Error: Bad command`, `Error: Incomplete command`,
  `Error: Invalid parameter.`, while some configuration errors are plain
  sentences (` Invalid port number.`). Configuration commands are silent on
  success, so any output of a configuration command is treated as an error and
  the CLI is returned to Privileged EXEC mode.
* **Privileges.** `show` and configuration commands require Privileged EXEC mode
  (`enable`, optionally with a password).

## Supported devices

Tested on real hardware:

| Model | Hardware | Firmware |
|---|---|---|
| T1500-28PCT (TL-SL2428P) | 2.0 | 1.0.1 Build 20170522 Rel.37775(s) |
| T1500G-10PS (TL-SG2210P) | 1.0 | 1.0.0 Build 20170607 Rel.38008(s) |

Other T1500/T1500G and JetStream smart switches with the same CLI are expected
to work. Reports for further models are welcome.

## Requirements

* ansible-core >= 2.16
* `ansible.netcommon` >= 8.0.0
* An SSH library for `network_cli`: [ansible-pylibssh](https://pypi.org/project/ansible-pylibssh/)
  (`ansible_network_cli_ssh_type=libssh`) or paramiko.

### Switches with legacy SSH only

Older JetStream firmware offers only `ssh-dss` host keys (often 512-bit),
`diffie-hellman-group1-sha1` and CBC ciphers. Current SSH libraries no longer
support this: paramiko 4 has no DSS, the `cryptography` package rejects DSA keys
shorter than 1024 bits, and ansible-pylibssh >= 1.3 bundles libssh without DSA.
Such switches need an SSH library that still supports DSA (for example
ansible-pylibssh with a libssh 0.10 built with `-DWITH_DSA=ON`). This is a
transport issue and independent of this collection.

## Installation

From a release archive or a clone of this repository:

```sh
ansible-galaxy collection build
ansible-galaxy collection install tplink-jetstream-1.0.0.tar.gz
```

## Usage

Inventory (see [examples/inventory.ini](examples/inventory.ini)):

```ini
[jetstream]
switch1 ansible_host=192.0.2.10

[jetstream:vars]
ansible_connection=ansible.netcommon.network_cli
ansible_network_os=tplink.jetstream.cli
ansible_user=admin
ansible_password=CHANGE_ME
ansible_become=true
ansible_become_method=enable
```

Run a command:

```yaml
- name: Show system information
  ansible.netcommon.cli_command:
    command: show system-info
```

Change the configuration (only missing lines are sent):

```yaml
- name: Create VLAN 10
  ansible.netcommon.cli_config:
    config: |
      vlan 10
       name "Users"
```

Write the lines the way `show running-config` prints them (for example
`name "Users"` with quotes); otherwise every run reports a change.

Save the configuration (not done automatically):

```yaml
- name: Save the running configuration
  ansible.netcommon.cli_command:
    command: copy running-config startup-config
```

Back up the configuration:

```yaml
- name: Back up the running configuration
  ansible.netcommon.cli_backup:
    dir_path: backups
    filename: "{{ inventory_hostname }}.cfg"
```

More in [examples/](examples/).

### Plugin options

| Variable | Description |
|---|---|
| `ansible_jetstream_config_commands` | Commands that change the configuration; invalidates the command cache when `ansible_network_single_user_mode` is enabled. |

`cli_config` supports `diff_match` (`line`, `strict`, `exact`, `none`),
`diff_replace` (`line`, `block`) and `diff_ignore_lines`.

### Limitations

* No check mode, configuration replace, commit or rollback: the switches apply
  every command immediately.
* Use `show running-config` (`cli_backup`) to read the configuration; it
  requires Privileged EXEC mode.
* Interactive commands need `prompt`/`answer` in `cli_command`.
* `network_cli` strips trailing whitespace-only lines from the first page of
  a response; a whitespace-only line exactly at the first page break is lost
  (no effect on configuration parsing).

## Development

The repository root is the collection root. Tests are run with `ansible-test`
from a checkout at `ansible_collections/tplink/jetstream`:

```sh
mkdir -p ~/src/ansible_collections/tplink
git clone <this repository> ~/src/ansible_collections/tplink/jetstream
cd ~/src/ansible_collections/tplink/jetstream

ansible-galaxy collection install ansible.netcommon   # dependency
ansible-test sanity --docker
ansible-test units --docker
```

Integration tests run against a real switch. They create, change and remove a
test VLAN (3999 by default; they refuse to run if it exists) and never save the
configuration:

```sh
cp tests/integration/inventory.networking.template tests/integration/inventory.networking
$EDITOR tests/integration/inventory.networking
# an absolute path works around an ansible-test 2.20 path issue
ansible-test network-integration --inventory "$PWD/tests/integration/inventory.networking" jetstream_cli
```

## License

GNU General Public License v3.0 or later. See [LICENSE](LICENSE).
