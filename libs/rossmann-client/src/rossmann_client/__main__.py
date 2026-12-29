"""Allow running the CLI via `python -m rossmann_client`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
