"""SOLUSDEV-330 P6: a recording opened from a file (an MCAP file or a ROS 2 bag) and turned into
a run (docs/api/bench-runs.md, "Recordings from a file"). Its rule: knowledge of ROS message
layouts and of the bag containers lives only in the `ros2/` adapter package; nothing else here
names them, and only the converter child imports the adapter. A file is untrusted input end to
end: every name read out of one is bounded and validated by `import_types` before it is stored.
"""
