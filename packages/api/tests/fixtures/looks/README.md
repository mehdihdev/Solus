# Look decoder fixtures (SOLUSDEV-330 P7-22)

## `camera_units.json`

A short H.264 Annex-B stream of P5's camera encoder kind, split into its access units, with each
unit's capture time. It is data: no encoder ships with Solus, and the tests never encode.

- 45 frames, 160 x 96, 15 fps (a unit every 66,667 µs from `capture_us` 1,700,000,000,000,000),
  a key unit every 15 frames (units 0, 15 and 30), baseline profile, no B-frames, SPS and PPS
  repeated before every IDR (as P5's encoder sends them), no SEI.
- Each frame is a flat grey whose luma is `16 + 4 * frame` (limited range), so a decoded still
  tells which frame it is: as a full-range JPEG its mean grey is about `4 * frame * 255 / 219`.
- `payload_b64` is each unit's Annex-B bytes (4-byte start codes), base64; `key` is true for the
  units holding an IDR slice.

Made once on 2026-11-23 on the development machine, with that machine's `/usr/bin/ffmpeg`
(Ubuntu's 6.1.1 build with libx264; development only, 1.22 of the P7 spec):

    ffmpeg -nostdin -f lavfi \
      -i "color=c=black:s=160x96:r=15:d=3,format=yuv420p,geq=lum='16+N*4':cb=128:cr=128" \
      -frames:v 45 -c:v libx264 -threads 1 -profile:v baseline -pix_fmt yuv420p -qp 8 \
      -x264-params keyint=15:min-keyint=15:scenecut=0:bframes=0:repeat-headers=1 \
      -f h264 camera.h264

then split at each SPS (a key unit: SPS, PPS, IDR) and each slice that follows a slice (a P unit),
dropping the encoder's SEI, and written here as JSON.

## `fake_decode_child.py`

A stand-in for the decoder's child for `tests/test_still_decoder.py`: run with `python -I` as the
parent's `child_argv`, it confines nothing and never runs a binary; it writes what each case needs
(a well-formed answer, or what a decoder taken over by a hostile recording could leave behind).
Its behaviours also cover the child's refusals (`exit<N>`: that code and no `confined.json`), a
`confined.json` whose `landlock` or `landlock_abi` is wrong (`landlock_false`, `abi0`, `abi65`,
`abi_true`, `abi_huge`, `abi_large`), and `slow` (alive a second, its pid file in `<spool>/alive/`).
