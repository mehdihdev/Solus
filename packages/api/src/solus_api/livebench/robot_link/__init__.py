"""SOLUSDEV-330 P10: streaming from a robot computer (the robot link).

A robot whose computer was connected over SSH streams to the bench through a small streamer
that runs on that computer for a session only. Numbers, video and lidar come over UDP sealed
with ChaCha20-Poly1305 under per-direction keys derived from a one-time session key the
streamer issues over the pinned SSH channel; the SSH channel carries the same records when UDP
does not arrive or when the person chose "SSH only". `link_types` holds the shared shapes and
bounds, `link_wire` the datagram codec and the SSH record framing, `link_keys` the key schedule,
the cipher, the nonces and the replay window. Everything the robot or the network sends is
untrusted input: bounded and validated before it is used, never logged with its bytes.
"""
