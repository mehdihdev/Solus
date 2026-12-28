"""Component values as people write them on a schematic (`4k7`, `100nF`, `0R1`)."""

import re

_SCALE = {
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "µ": 1e-6,  # micro sign
    "μ": 1e-6,  # Greek mu
    "m": 1e-3,
    "": 1.0,
    "R": 1.0,
    "r": 1.0,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "G": 1e9,
}
_UNITS = {"R": r"(?:Ω|Ω|[Oo]hms?)?", "C": r"F?", "L": r"H?"}
_PREFIXES = {"R": "mRrkKMG", "C": "pnuµμm", "L": "pnuµμm"}
_TAIL = r"(?=$|[\s/,;±(])"
#: All that may follow a bare number: in `0603 10k` or `1/4W 10k` the first number is no resistance.
_TOLERANCE = re.compile(r"[\s,;/(]*(?:±?\s?\d{1,3}(?:\.\d{1,3})?\s?%\)?)?")


def parse_value(kind: str, text: str) -> float | None:
    """`text` in ohms, farads or henries for a `kind` of R, C or L; None when it is not plainly one
    value. A capacitor or inductor needs its scale letter: `104` or a bare `10` is a guess."""
    prefixes, unit = _PREFIXES[kind], _UNITS[kind]
    scale = f"([{prefixes}])" + ("?" if kind == "R" else "")
    body = text.strip()[:64]
    plain = re.match(rf"(\d{{1,9}}(?:\.\d{{1,9}})?|\.\d{{1,9}})\s?{scale}{unit}{_TAIL}", body)
    if plain:
        bare = plain[0][-1].isdigit()
        if bare and not _TOLERANCE.fullmatch(body, plain.end()):
            return None
        return float(plain[1]) * _SCALE[plain[2] or ""]
    infix = re.match(rf"(\d{{0,6}})([{prefixes}])(\d{{1,6}}){unit}{_TAIL}", body)
    if infix:
        return float(f"{infix[1] or 0}.{infix[3]}") * _SCALE[infix[2]]
    return None
