"""Espressif plugin. Deliberately NOT on the `PLUGIN_MODULES` roster and without a `register`:
its one module is the ESP32 flash runner (`esptool_runner.py`), proven on fixtures only
(SOLUSDEV-326 P5). No SOL tool, route or deploy path constructs it."""
