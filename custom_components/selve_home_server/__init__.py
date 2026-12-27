"""The SELVE Home Server 2 integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import SelveClient, SelveHostError
from .const import CONF_IMPORT_GROUPS, DOMAIN, MANUFACTURER, MODEL
from .coordinator import SelveConfigEntry, SelveCoordinator, travel_store
from .models import DeviceKind, SelveSystem
from .push import async_listen_for_changes

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.COVER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

# Only covers that do not report their position have these entities
TRAVEL_ENTITIES = (
    (Platform.NUMBER, "opening_time"),
    (Platform.NUMBER, "closing_time"),
    (Platform.BUTTON, "learn_start"),
    (Platform.BUTTON, "learn_finish"),
    (Platform.NUMBER, "position_1"),
    (Platform.NUMBER, "position_2"),
)
# These are for motors that keep their positions themselves
MOTOR_ENTITIES = (
    (Platform.SENSOR, "position_1"),
    (Platform.SENSOR, "position_2"),
)


async def async_setup_entry(hass: HomeAssistant, entry: SelveConfigEntry) -> bool:
    """Set up a Home Server from a config entry."""
    try:
        client = SelveClient(
            async_get_clientsession(hass),
            entry.data[CONF_HOST],
            entry.data.get(CONF_PASSWORD),
        )
    except SelveHostError as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="invalid_host"
        ) from err
    coordinator = SelveCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()

    # The server has to exist before its devices can refer to it
    info = coordinator.data.info
    hub = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{entry.unique_id}")},
        connections={(dr.CONNECTION_NETWORK_MAC, info.mac)} if info.mac else set(),
        manufacturer=MANUFACTURER,
        model=MODEL,
        name=info.name,
        sw_version=info.firmware,
        hw_version=info.hardware,
        # The client has already put an IPv6 address in brackets
        configuration_url=f"http://{client.host}",
    )
    coordinator.hub_id = hub.id
    entry.runtime_data = coordinator
    _async_remove_wrong_type(hass, entry)
    _async_remove_unused(hass, entry)

    entry.async_on_unload(await async_listen_for_changes(hass, coordinator))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


@callback
def _async_remove_wrong_type(hass: HomeAssistant, entry: SelveConfigEntry) -> None:
    """Remove leftovers after an iveo device was changed between cover and switch."""
    registry = er.async_get(hass)
    entities = er.async_entries_for_config_entry(registry, entry.entry_id)
    for device in entry.runtime_data.data.devices.values():
        if device.system is not SelveSystem.IVEO or device.is_group:
            continue
        prefix = f"{entry.unique_id}_{device.key}"
        for entity in entities:
            if entity.unique_id != prefix and not entity.unique_id.startswith(
                f"{prefix}_"
            ):
                continue
            if entity.domain == Platform.SELECT:
                continue
            is_switch = entity.domain == Platform.SWITCH
            if is_switch != (device.kind is DeviceKind.SWITCH):
                registry.async_remove(entity.entity_id)


@callback
def _async_remove_unused(hass: HomeAssistant, entry: SelveConfigEntry) -> None:
    """Remove leftovers after an option was changed.

    Otherwise, they would stay behind as unavailable.
    """
    coordinator = entry.runtime_data
    entities = er.async_get(hass)
    for device in coordinator.data.devices.values():
        unused = (
            MOTOR_ENTITIES
            if coordinator.needs_travel_times(device)
            else TRAVEL_ENTITIES
        )
        for platform, key in unused:
            unique_id = f"{entry.unique_id}_{device.key}_{key}"
            if found := entities.async_get_entity_id(platform, DOMAIN, unique_id):
                entities.async_remove(found)
    if entry.options.get(CONF_IMPORT_GROUPS, True):
        return
    devices = dr.async_get(hass)
    prefix = f"{entry.unique_id}_group_"
    for known in dr.async_entries_for_config_entry(devices, entry.entry_id):
        if any(key.startswith(prefix) for _, key in known.identifiers):
            devices.async_remove_device(known.id)


async def async_unload_entry(hass: HomeAssistant, entry: SelveConfigEntry) -> bool:
    """Unload a config entry."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.async_save_now()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: SelveConfigEntry) -> None:
    """Delete the stored travel times when the integration is removed."""
    await travel_store(hass, entry.entry_id).async_remove()


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: SelveConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow deleting devices that the Home Server no longer knows."""
    if entry.state is not ConfigEntryState.LOADED:
        # Without an answer of the server, nobody can tell which ones these are
        return False
    coordinator = entry.runtime_data
    current = {(DOMAIN, f"{entry.unique_id}")} | {
        (DOMAIN, f"{entry.unique_id}_{key}") for key in coordinator.data.devices
    }
    if not current.isdisjoint(device_entry.identifiers):
        return False
    for _, identifier in device_entry.identifiers:
        coordinator.async_forget_device(identifier.removeprefix(f"{entry.unique_id}_"))
    return True
