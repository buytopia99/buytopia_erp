"""Vercel entry point: every request is served by the ERP's own HTTP handler (see vercel.json)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))
import server  # noqa: E402


class handler(server.Handler):
    pass
