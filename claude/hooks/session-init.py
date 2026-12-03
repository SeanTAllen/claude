#!/usr/bin/env python3
"""Context-injection hooks for Claude Code.

SessionStart:
  environment   - Platform-specific environment configuration (all events)
"""

import platform
import sys
from pathlib import Path


def claude_home():
    return Path.home() / ".claude"


def print_environment():
    """Print platform-specific environment configuration."""
    home = claude_home()
    if platform.system() == "Windows":
        env_file = home / "environments" / "windows.md"
    else:
        env_file = home / "environments" / "linux.md"
        try:
            if "microsoft" in Path("/proc/version").read_text().lower():
                env_file = home / "environments" / "linux-wsl2.md"
        except FileNotFoundError:
            pass
    if env_file.is_file():
        sys.stdout.buffer.write(env_file.read_bytes())


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else "environment"
    if command == "environment":
        print_environment()


if __name__ == "__main__":
    main()
