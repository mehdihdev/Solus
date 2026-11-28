"""The Live Bench twin (SOLUSDEV-330 P8).

The twin draws CAD nodes from the synced copy in the graph and meshes Solus already keeps as
project artifacts. It makes no connector call: anything a connector offers is reached only
through duck-typed hooks, and no module here names a provider.
"""
