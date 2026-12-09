"""The DesignPlan contract (ADR-046, ADR-047.7; docs/api/freecad-development.md section 3 and
docs/api/onshape-design.md section 3).

One plan format for every CAD design tool (FreeCAD, Onshape). Pure standard library, so the same
code runs in the API, in the FreeCAD fork's server and inside FreeCAD's bundled Python (which has
no pydantic): frozen dataclasses (`models`), strict validation (`validate`), preview rows (`rows`)
and stable digests (`fingerprint`). Modules import each other relatively, so the package also works
when copied into the FreeCAD add-on under another name.
"""
