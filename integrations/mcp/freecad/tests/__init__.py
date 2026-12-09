"""Solus-authored tests for the freecad fork (SOLUSDEV-331).

A PACKAGE for the same reason as the altium fork's tests: module basenames mirror the other
forks' (test_launch_entrypoint.py, ...), and pytest's prepend import mode cannot hold two
top-level modules of one name in a session. No conftest.py (a module named `conftest` on
sys.path shadows `packages/api/tests/conftest`); the import bootstrap lives in `freecad_paths.py`.
"""
