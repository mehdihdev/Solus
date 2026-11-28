"""Live Bench's streamer: the program that runs on a robot computer (SOLUSDEV-330 P10).

Python 3.8 standard library only, plus the computer's own root-owned `cryptography` package
when present (`wire.load_aead`). Siblings import each other relatively, so the same files run
as `livebench.stream.robot` in the repository and as `solus_stream` inside the zipapp.
"""
