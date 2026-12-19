"""`trio` command for pip/pipx installs: runs the `agents` script that was installed beside it.

(install.sh and Homebrew link `trio` to `agents` directly and never use this module.)"""
import os
import subprocess
import sys
from pathlib import Path


def _agents():
    for d in (Path(sys.executable).parent, Path(sys.argv[0]).resolve().parent):
        p = d / "agents"
        if p.is_file():
            return p
    return None


def main():
    script = _agents()
    if script is None:
        print("trio: the 'agents' script is missing next to this Python; reinstall trio", file=sys.stderr)
        return 1
    argv = [sys.executable, str(script), *sys.argv[1:]]
    if os.name == "nt":
        return subprocess.call(argv)
    os.execv(sys.executable, argv)


if __name__ == "__main__":
    sys.exit(main())
