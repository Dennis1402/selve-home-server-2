"""The SELVE Home Server 2 integration."""

from __future__ import annotations

from homeassistant.const import CONF_HOST, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import SelveClient, SelveHostError
from .const import DOMAIN, MANUFACTURER, MODEL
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
    )
    coordinator.hub_id = hub.id
    entry.runtime_data = coordinator
    _async_remove_wrong_type(hass, entry)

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
    current = {(DOMAIN, f"{entry.unique_id}")} | {
        (DOMAIN, f"{entry.unique_id}_{key}") for key in entry.runtime_data.data.devices
    }
    return current.isdisjoint(device_entry.identifiers)
