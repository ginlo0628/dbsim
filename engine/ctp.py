"""Capable-to-promise entry point.

v14 (CONTRACTS.md section 61.1): the implementation lives in
``engine/passes/promise.py``; this module only re-exports it so that
``from engine.ctp import ctp, clone_planner`` keeps working.
"""
from engine.passes.promise import clone_planner, ctp  # noqa: F401

__all__ = ["ctp", "clone_planner"]
