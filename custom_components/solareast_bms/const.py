"""Constants for the SolarEast PowerCool BMS integration."""

DOMAIN = "solareast_bms"

DEFAULT_PORT = 502
DEFAULT_UNIT = 1

CONF_MIN_INTERVAL = "min_request_interval"
CONF_CAPACITY_AH = "capacity_ah"
CONF_CELL_RESISTANCE = "cell_resistance_mohm"

# The Wi-Fi module answers roughly one request per 30 s; faster polling makes
# it go silent.
DEFAULT_MIN_INTERVAL = 30
DEFAULT_CAPACITY_AH = 98.0
# Effective per-cell resistance (ohmic + polarisation) used to turn a loaded
# cell voltage into an approximate open-circuit voltage.
DEFAULT_CELL_RESISTANCE = 2.5

MANUFACTURER = "SolarEast"
MODEL = "PowerCool-LFP-HV"
