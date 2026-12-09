"""Namespace anchor for the freecad fork (SOLUSDEV-331).

Same reason as the altium fork's anchor: this `__init__.py` makes the Solus-authored `tests/`
package resolve as `freecad.tests` (and `solus/` as `freecad.solus`) instead of claiming the bare
top-level names that the kicad fork's tests already use. `upstream/` is NOT part of this package
and stays byte-pristine under the PROVENANCE tree hash. At runtime `bin/launch` runs
`solus/server/__main__.py`, which puts the fork directory on the import path, where `solus/`
is a top-level package regardless of this file.
"""
