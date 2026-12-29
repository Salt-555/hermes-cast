"""Hermes Cast plugin: chat tools and Desktop workspace."""
from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
_PKG = __package__ or "hermes_cast_pkg"


def _mod(name: str):
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_ROOT)]
        pkg.__package__ = _PKG
        sys.modules[_PKG] = pkg
    return importlib.import_module(f"{_PKG}.{name}")


def register(ctx: Any) -> None:
    tools = _mod("cast_tools")
    for name, schema, handler in tools.TOOL_SPECS:
        ctx.register_tool(name=name, toolset="cast", schema=schema, handler=handler)
