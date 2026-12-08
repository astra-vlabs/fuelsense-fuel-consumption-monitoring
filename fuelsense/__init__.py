"""FuelSense processing core.

This package is the single processing module shared by the live Flask server and the
offline evaluation (blueprint F35, §7). It has no Flask or database dependencies: it
turns raw readings into quality labels, volumes, features, detector outputs and alert
episodes, and nothing else.
"""

from .calibration import Calibration
from .processor import (
    METHODS,
    QUALITY_OUT_OF_RANGE,
    QUALITY_SENSOR_ERROR,
    QUALITY_SPIKE,
    QUALITY_VALID,
    Reading,
    SessionProcessor,
)
from .settings import ConfigStore, Settings

__all__ = [
    "Calibration",
    "ConfigStore",
    "METHODS",
    "QUALITY_OUT_OF_RANGE",
    "QUALITY_SENSOR_ERROR",
    "QUALITY_SPIKE",
    "QUALITY_VALID",
    "Reading",
    "SessionProcessor",
    "Settings",
]
