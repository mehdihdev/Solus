"""SOLUSDEV-330 P6: the ROS 2 adapter (P6 spec 1.9, 1.10).

The one package of `packages/api` that knows ROS: the message definitions a bag stores, the CDR
payloads, the views of the known message types (`ros2_decode.py`) and the two containers a bag
comes in (`ros2_bag.py`). Nothing outside `convert_child.py` and the adapter's own tests imports
it (the ratchet of P6-19).
"""

from solus_api.livebench.recordings.ros2.ros2_bag import BagChannel, BagItem, RosRefused, open_bag

__all__ = ["BagChannel", "BagItem", "RosRefused", "open_bag"]
