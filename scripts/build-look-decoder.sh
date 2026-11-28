#!/usr/bin/env bash
# Build Solus's decode-only ffmpeg (SOLUSDEV-330 P7-24, decision 43; P7 spec 1.22): one program
# from one pinned FFmpeg release, H.264 in, JPEG out, no network code, no external library,
# LGPL-2.1-or-later; FFmpeg's libraries linked statically, the C library dynamically. Run on a dev
# box or by the API image's `look-decoder` stage; never by the API or a test's build.
# Inputs: SOLUS_BENCH_LOOK_DECODER_BIN (where to install: absolute, outside this checkout; default
# /opt/solus/look-decoder/bin/ffmpeg); FFMPEG_TARBALL (optional: a tarball already fetched, used
# instead of the download and hash-checked the same way).
# Exit codes: 2 bad input or a missing tool; 3 fetch, hash, unpack or name check; 4 post-check.
set -euo pipefail
umask 022

FFMPEG_VERSION="7.1.5"
# Pinned at the one fetch (P7 spec section 5 step 9, 2026-11-23): the newest 7.1 patch release
# (2026-06-20), its signature checked against FFmpeg's release signing key
# FCF986EA15E6E293A5644F10B4322F04D67658D8. A new version changes both lines together.
FFMPEG_SHA256="de668509caf9e35e3cd162473441fdb29538c6d96ed080292b3cf9e6fc5d558f"
FFMPEG_URL="https://ffmpeg.org/releases/ffmpeg-${FFMPEG_VERSION}.tar.xz"
DEFAULT_DECODER_BIN=/opt/solus/look-decoder/bin/ffmpeg

# The frozen configure line (1.22): these arguments, in this order, and nothing else.
CONFIGURE_ARGS=(
  --extra-version=solus-look
  --disable-everything
  --disable-autodetect
  --disable-network
  --disable-doc
  --disable-debug
  --disable-programs --enable-ffmpeg
  --disable-avdevice
  --disable-x86asm
  --enable-static --disable-shared
  --enable-decoder=h264
  --enable-parser=h264
  --enable-demuxer=h264
  --enable-encoder=mjpeg
  --enable-muxer=image2,image2pipe
  --enable-filter=select,scale,format,null,trim
  --enable-protocol=file,pipe
)

# Every component the line enables (kind:name), looked up in the fetched source's own lists: a
# wrong name fails the build or silently builds without it.
NAME_CHECKS=(
  decoder:h264 parser:h264 demuxer:h264 encoder:mjpeg muxer:image2 muxer:image2pipe
  filter:select filter:scale filter:format filter:null filter:trim protocol:file protocol:pipe
)

# Switch suffixes whose presence in the build's configuration would change its licence or pull in
# an external library (checked as "--enable-<suffix>").
LICENCE_SWITCHES=(gpl version3 nonfree lib)
# The only shared objects the program may need: the C library's parts. Its dynamic loader is one
# of them: on aarch64 every dynamic program names it as needed (on x86_64 only some do).
ALLOWED_NEEDED=(
  libc.so.6 libm.so.6 libpthread.so.0 libdl.so.2 ld-linux-aarch64.so.1 ld-linux-x86-64.so.2
)

dest="" work="" tree=""

die() { # $1 the exit code, then the message
  printf 'build-look-decoder: %s\n' "${*:2}" >&2
  exit "$1"
}

cleanup() { if [[ -n "$work" ]]; then rm -rf -- "$work"; fi; }

# $1 a path, $2 what it is: refused when it lies inside the git checkout holding this script.
refuse_inside_checkout() {
  local here top
  command -v git >/dev/null 2>&1 || return 0
  here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
  top="$(git -C "$here" rev-parse --show-toplevel 2>/dev/null)" || return 0
  case "$(realpath -m -- "$1")/" in
    "$(realpath -m -- "$top")"/*) die 2 "$2 is inside the git checkout: $1" ;;
  esac
}

check_inputs() {
  [[ "$dest" == /* ]] || die 2 "the install path is not absolute: $dest"
  refuse_inside_checkout "$dest" "the install path"
  [[ "$FFMPEG_SHA256" =~ ^[0-9a-f]{64}$ ]] || die 2 "the tarball hash is not pinned"
  [[ -z "${FFMPEG_TARBALL:-}" || -f "$FFMPEG_TARBALL" ]] || die 2 "FFMPEG_TARBALL is not a file"
}

check_tools() {
  local tools=(cc make tar xz sha256sum readelf strip) tool
  if [[ -z "${FFMPEG_TARBALL:-}" ]]; then tools+=(curl); fi
  for tool in "${tools[@]}"; do
    command -v "$tool" >/dev/null 2>&1 || die 2 "a tool the build needs is missing: $tool"
  done
}

# The tarball lands in the work dir (a copy when given), and is hash-checked before any unpacking.
fetch_source() {
  local tarball="$work/src.tar.xz"
  if [[ -n "${FFMPEG_TARBALL:-}" ]]; then
    cp -- "$FFMPEG_TARBALL" "$tarball"
  else
    curl --proto '=https' --proto-redir '=https' --tlsv1.2 --fail --location --silent \
      --show-error --max-time 600 -o "$tarball" "$FFMPEG_URL" || die 3 "the fetch failed"
  fi
  printf '%s  %s\n' "$FFMPEG_SHA256" "$tarball" | sha256sum --check --strict --status - \
    || die 3 "the tarball's SHA-256 does not match the pinned one; nothing was unpacked"
}

unpack_source() {
  local src="$work/src"
  mkdir -- "$src"
  tar --no-same-owner --no-same-permissions -xJf "$work/src.tar.xz" -C "$src" \
    || die 3 "the tarball did not unpack"
  if [[ "$(ls -A -- "$src")" != "ffmpeg-${FFMPEG_VERSION}" || ! -d "$tree" || -L "$tree" ]]; then
    die 3 "the tarball does not hold exactly one top directory ffmpeg-${FFMPEG_VERSION}"
  fi
}

name_check() {
  local entry kind name listed
  for entry in "${NAME_CHECKS[@]}"; do
    kind="${entry%%:*}"
    name="${entry#*:}"
    listed="$(cd -- "$tree" && ./configure "--list-${kind}s")" || die 3 "configure cannot list ${kind}s"
    listed=" $(tr -s ' \t\n' '   ' <<<"$listed") "
    [[ "$listed" == *" $name "* ]] || die 3 "not in the source's ${kind} list: $name"
  done
  printf 'name check: %d names found\n' "${#NAME_CHECKS[@]}"
}

build_program() {
  (cd -- "$tree" && ./configure "${CONFIGURE_ARGS[@]}" && make -j"$(nproc)" ffmpeg && strip ffmpeg)
}

check_configuration() {
  local version="$1" conf first switch
  conf="$(grep -m1 '^configuration:' <<<"$version")" || die 4 "no configuration: line"
  [[ "$conf" == *--disable-network* ]] || die 4 "the build has network code"
  for switch in "${LICENCE_SWITCHES[@]}"; do
    [[ "$conf" != *"--enable-${switch}"* ]] || die 4 "the build was configured with --enable-${switch}"
  done
  read -r _ _ first _ <<<"${version%%$'\n'*}"
  [[ "$first" == *-solus-look ]] || die 4 "the version lacks the -solus-look tag: $first"
}

check_linkage() {
  local needed lib
  needed="$(readelf -d -- "$tree/ffmpeg" | sed -n 's/.*(NEEDED).*\[\(.*\)\]$/\1/p')" \
    || die 4 "readelf cannot read the program"
  while read -r lib; do
    [[ -z "$lib" || " ${ALLOWED_NEEDED[*]} " == *" $lib "* ]] || die 4 "the program needs $lib"
  done <<<"$needed"
}

# Nothing is installed unless every check holds.
post_check() {
  local version listing decoders
  version="$("$tree/ffmpeg" -hide_banner -version)" || die 4 "the built program does not run"
  check_configuration "$version"
  listing="$("$tree/ffmpeg" -hide_banner -decoders)" || die 4 "the built program cannot list decoders"
  decoders="$(awk 'seen { print $2 } /^ *-+ *$/ { seen = 1 }' <<<"$listing")"
  [[ "$decoders" == h264 ]] || die 4 "the build decodes more than h264: ${decoders//$'\n'/ }"
  check_linkage
}

# The LGPL's notice and the source offer sit beside the program.
install_program() {
  local dir
  dir="$(dirname -- "$dest")"
  install -D -m 0755 -- "$tree/ffmpeg" "$dest"
  install -m 0644 -- "$tree/COPYING.LGPLv2.1" "$tree/LICENSE.md" "$dir/"
  printf '%s\n' \
    "FFmpeg ${FFMPEG_VERSION}, unmodified, LGPL-2.1-or-later; its source is the tarball below." \
    "version: ${FFMPEG_VERSION}" \
    "url: ${FFMPEG_URL}" \
    "sha256: ${FFMPEG_SHA256}" \
    "configure: ./configure ${CONFIGURE_ARGS[*]}" \
    "machine: $(uname -m)" \
    "built: $(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$dir/SOURCE.txt"
}

report() {
  local size version
  size="$(stat -c %s -- "$dest")"
  version="$("$dest" -hide_banner -version)"
  printf 'installed: %s\n' "$dest"
  printf 'size: %s bytes (%s MiB)\n' "$size" "$(awk -v b="$size" 'BEGIN { printf "%.2f", b / 1048576 }')"
  grep -m1 '^configuration:' <<<"$version"
}

main() {
  dest="${SOLUS_BENCH_LOOK_DECODER_BIN:-$DEFAULT_DECODER_BIN}"
  check_inputs
  check_tools
  trap cleanup EXIT
  work="$(mktemp -d)"
  refuse_inside_checkout "$work" "the work directory"
  tree="$work/src/ffmpeg-${FFMPEG_VERSION}"
  fetch_source
  unpack_source
  name_check
  build_program
  post_check
  install_program
  report
}

main "$@"
