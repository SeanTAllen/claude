---
name: local-development-environments
description: Load when choosing or connecting to one of Sean's development machines for platform-specific builds, tests, or performance testing.
---

# Local development environments

CPU counts, RAM, and filesystem totals come from the physical machine’s OS. The Warren slots share the listed capacity. Per-guest limits are unverified.

| SSH alias | SSH account | Physical machine | Environment | CPU | RAM (GiB) | Filesystem total |
| --- | --- | --- | --- | --- | ---: | ---: |
| `pony-macos-air` | `sean` | `pony-macos-air` | macOS on Apple silicon | Apple M2, 8 cores / 8 threads | 16 | 228 GiB (Data) |
| `perf-tester` | `sean` | `perf-tester` | Ubuntu Linux with glibc, used primarily for performance testing | AMD Ryzen 9 5950X, 16 cores / 16 threads | 31.3 | 116 GiB (`/`) |
| `pony-windows` | `sean` | `pony-windows` | Windows 11 on x86 | Intel Core i7-12700H, 14 cores / 20 threads | 31.7 | 934 GiB (`C:`) |
| `pony-rpi4-64` | `pi` | `pony-rpi4-64` | 64-bit ARM Raspberry Pi running Debian Linux | Cortex-A72, 4 cores / 4 threads | 7.6 | 29 GiB (`/`) |
| `pony-rpi4-32` | `pi` | `pony-rpi4-32` | 32-bit ARM Raspberry Pi running Debian Linux | Cortex-A72, 4 cores / 4 threads | 7.7 | 29 GiB (`/`) |
| `pony-warren-ubuntu-26` | `pony` | `pony-warren` | Ubuntu 26.04 on x86-64 | Intel Core i5-8259U, 4 cores / 8 threads | 31.2 | 465 GiB (Incus backing filesystem) |
| `pony-warren-alpine-3-24` | `pony` | `pony-warren` | Alpine 3.24 on x86-64 | Intel Core i5-8259U, 4 cores / 8 threads | 31.2 | 465 GiB (Incus backing filesystem) |
| `pony-warren-fedora-45` | `pony` | `pony-warren` | Fedora 45 on x86-64 | Intel Core i5-8259U, 4 cores / 8 threads | 31.2 | 465 GiB (Incus backing filesystem) |
