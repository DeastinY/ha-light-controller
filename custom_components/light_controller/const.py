"""Constants."""

DOMAIN = "light_controller"
PLATFORMS = ["sensor", "switch"]

CONF_ROOMS = "rooms"
CONF_INPUTS = "inputs"
CONF_SETTINGS = "settings"
CONF_CURVE = "curve"
CONF_CONFIG = "config"  # the JSON text field in the flows

SIGNAL_UPDATE = f"{DOMAIN}_update"
ECHO_WINDOW_S = 10  # changes this soon after our own command count as ours (groups lose the context)


def device_info(entry_id: str):
    from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo

    return DeviceInfo(identifiers={(DOMAIN, entry_id)}, name="Light Controller", entry_type=DeviceEntryType.SERVICE)
REPEAT_S = 60  # the same command to the same light is not sent again within this time (slow fades, flaky bulbs)
