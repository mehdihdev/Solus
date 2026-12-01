# PCB fixtures

Boards used by the footprint flip/rotate tests. The `*_by_kicad` and `syn_back_*` / `syn_front_r*`
files are KiCad 10.0.1's own output: a footprint was flipped (left-right, in place) and/or
rotated with the `pcbnew` Python API (`FOOTPRINT.Flip`, `SetOrientationDegrees`), then saved.
The tests compare geometry, not byte order (KiCad reorders graphics).

- `j1_front` / `j1_back_by_kicad`: one Hirose FH12 footprint before and after KiCad's Flip.
- `syn_front`: the same footprint plus an arc, circle, polygon, an oval through-hole pad with a
  drill offset, a mirrored-justified text, a user-layer text and a non-zero 3D model offset.
- `syn_back_r<R>`: `syn_front` flipped by KiCad, then rotated to `R`.
- `syn_front_r<R>`: `syn_front` rotated to `R` on the front.
- `user_text_front` / `user_text_back_by_kicad`: a text on a user layer is not mirrored by a flip.
- `qfn_front`: a real library QFN whose keepout zone KiCad stores in absolute board coordinates
  (it reads library-local ones as absolute), so footprints holding a zone are never moved, rotated,
  flipped or embedded.
