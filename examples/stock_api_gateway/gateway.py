#!/usr/bin/env python3
"""CLI entrypoint for the Minimal Stock Loona (1.2.82.MII_app) API Gateway PoC."""
import pathlib
import sys

_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from stock_api_gateway.server import main

if __name__ == "__main__":
    sys.exit(main())
