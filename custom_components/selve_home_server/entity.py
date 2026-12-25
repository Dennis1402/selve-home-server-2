"""Base entity of the SELVE Home Server 2 integration."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import SelveConfigEntry, SelveCoordinator
from .models import ActuatorProfile, DeviceKind, SelveDevice, SelveSystem

_PROFILE_MODELS = {
    ActuatorProfile.BLIND_INSIDE: "Jalousie innen",
    ActuatorProfile.BLIND_OUTSIDE: "Jalousie außen",
    ActuatorProfile.AWNING_INSIDE: "Markise innen",
    ActuatorProfile.AWNING_OUTSIDE: "Markise außen",
    ActuatorProfile.AWNING_BUSINESS: "Markise Gewerbe",
    ActuatorProfile.ROLLER_SHUTTER: "Rollladen",
    ActuatorProfile.WINDOW: "Fenster",
    ActuatorProfile.FOLDING_SHUTTER: "Faltladen",
    ActuatorProfile.LIGHT_NIGHT: "Schaltaktor Licht (Nacht)",
    ActuatorProfile.LIGHT_DUSK: "Schaltaktor Licht (Dämmerung)",
    ActuatorProfile.HEATING: "Schaltaktor Heizung",
    ActuatorProfile.COOLING: "Schaltaktor Kühlung",
    ActuatorProfile.SWITCH: "Schaltaktor",
    ActuatorProfile.SWITCH_SUN: "Schaltaktor (Sonne)",
}
_KIND_MODELS = {
    DeviceKind.COVER: "Antrieb",
    DeviceKind.SWITCH: "Schaltaktor",
    DeviceKind.SENSOR: "Sensor",
}


def model_name(device: SelveDevice) -> str:
    """Return the model shown for a device, such as "commeo Rollladen"."""
    system = "commeo" if device.system is SelveSystem.COMMEO else "iveo"
    if device.is_group:
        return f"{system} Gruppe"
    if device.is_plug:
        return f"{system} Zwischenstecker"
    if device.profile in list(ActuatorProfile):
        return f"{system} {_PROFILE_MODELS[ActuatorProfile(device.profile)]}"
    if device.system is SelveSystem.IVEO and device.kind is DeviceKind.SWITCH:
        return f"{system} Steckdose"
    return f"{system} {_KIND_MODELS[device.kind]}"


@callback
def async_add_devices(
    entry: SelveConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    create: Callable[[SelveCoordinator, SelveDevice], Iterable[Entity]],
) -> None:
    """Add entities for all devices, now and when new ones are taught in."""
    coordinator = entry.runtime_data
    known: dict[str, frozenset[str]] = {}
    added: set[str | None] = set()

    @callback
    def add_new() -> None:
        entities: list[Entity] = []
        for key, device in coordinator.data.devices.items():
            # A sensor without contact has no values at first
            values = device.readings.available if device.readings else frozenset()
            if key in known and values <= known[key]:
                continue
            known[key] = values | known.get(key, frozenset())
            entities += [
                e for e in create(coordinator, device) if e.unique_id not in added
            ]
            added.update(entity.unique_id for entity in entities)
        if entities:
            async_add_entities(entities)

    add_new()
    entry.async_on_unload(coordinator.async_add_listener(add_new))


class SelveGatewayEntity(CoordinatorEntity[SelveCoordinator]):
    """An entity of the Home Server itself."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: SelveCoordinator, key: str) -> None:
        """Set up the entity."""
        super().__init__(coordinator)
        uid = coordinator.config_entry.unique_id
        self._attr_unique_id = f"{uid}_{key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, f"{uid}")})


class SelveEntity(CoordinatorEntity[SelveCoordinator]):
    """An entity of a device or group behind the Home Server."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: SelveCoordinator, device: SelveDevice, key: str | None = None
    ) -> None:
        """Set up the entity. Without a key, it is the main one of its device."""
        super().__init__(coordinator)
        self.device_key = device.key
        self._last_device = device
        base = f"{coordinator.config_entry.unique_id}_{device.key}"
        self._attr_unique_id = f"{base}_{key}" if key else base
        if key is None:
            self._attr_name = None
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, base)},
            manufacturer=MANUFACTURER,
            model=model_name(device),
            name=device.name or f"{model_name(device)} {device.sid}",
            serial_number=None if device.is_group else device.address,
            sw_version=device.firmware,
            via_device_id=coordinator.hub_id,
        )

    @property
    def device(self) -> SelveDevice:
        """Return the current state of the device."""
        self._last_device = self.coordinator.data.devices.get(
            self.device_key, self._last_device
        )
        return self._last_device

    @property
    def available(self) -> bool:
        """Return False if the server is offline or no longer knows the device."""
        return super().available and self.device_key in self.coordinator.data.devices
