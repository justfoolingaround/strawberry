"""Constants of strawberry_remote.diagnostics."""

DEVICE_FILE_NAME = "device.json"
"""The last survey of this machine, in the state folder."""

H264_FAMILY = "h264"
"""The input family a recommended hardware decoder is for."""

SURVEY_VERSION = 1
"""The surveys this can use. The player bumps it when its probes change enough that
older ones should be redone."""
