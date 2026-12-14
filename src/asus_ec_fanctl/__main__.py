"""Allow running via `python3 -m asus_ec_fanctl`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
