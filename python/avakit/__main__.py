"""Allow running the host with `python -m avakit` or as a PyInstaller entry script."""
from avakit.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
