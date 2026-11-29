---
name: local-development-environments
description: Load when choosing or connecting to one of Sean's development machines for platform-specific builds, tests, or performance testing.
---

# Local development environments

| SSH alias | Environment |
| --- | --- |
| `pony-macos-air` | macOS on Apple silicon |
| `perf-tester` | Ubuntu Linux with glibc, used primarily for performance testing |
| `pony-windows` | Windows 11 on x86 |
| `pony-rpi4-64` | 64-bit ARM Raspberry Pi running Debian Linux |
| `pony-rpi4-32` | 32-bit ARM Raspberry Pi running Debian Linux |

From most machines, you can connect over SSH using a key. Use the alias configured on the machine you're connecting from, for example `ssh pony-macos-air`.

The three Warren guests share one four-core host. Reserve one of the following slots in the `machines` channel for native x86-64 Linux development. Limit work to two agents across Warren. Use the [Warren runbook](https://github.com/SeanTAllen/nix-configurations/blob/main/hosts/pony-warren/README.md) to start the guest and obtain its SSH address and host key.

| Slot | Environment |
| --- | --- |
| `pony-warren-ubuntu-26` | Ubuntu 26.04 on x86-64 |
| `pony-warren-alpine-3-24` | Alpine 3.24 on x86-64 |
| `pony-warren-fedora-45` | Fedora 45 on x86-64 |
