"""Entry point for the packaged Unearth.exe: no arguments opens the desktop app."""
import sys

from unearth.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["gui"]))
