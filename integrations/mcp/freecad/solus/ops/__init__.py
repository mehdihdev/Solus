"""The DesignPlan IR (SOLUSDEV-331, docs/api/freecad-development.md section 3).

Pure standard library, so the same code runs in the fork's server and inside FreeCAD's bundled
Python (which has no pydantic): frozen dataclasses (`models`), strict validation (`validate`),
preview rows (`rows`) and stable digests (`fingerprint`). Nothing here imports FreeCAD, the MCP SDK
or any other package, and modules import each other relatively so the package works under any name.
"""
