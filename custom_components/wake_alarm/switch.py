"""Wake Alarm switch entities (master enable, skip next, day-of-week toggles)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DAY_DEFS, DEFAULT_DAYS_ON, DOMAIN
from .coordinator import WakeAlarmCoordinator
from .entity import WakeAlarmEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: WakeAlarmCoordinator = hass.data[DOMAIN][entry.entry_id][
        "coordinator"
    ]
    entities: list[SwitchEntity] = [
        WakeAlarmEnabledSwitch(entry),
        WakeAlarmSkipNextSwitch(entry, coordinator),
    ]
    for entity_key, translation_key in DAY_DEFS:
        entities.append(
            WakeAlarmDaySwitch(
                entry,
                entity_key=entity_key,
                translation_key=translation_key,
                default_on=entity_key in DEFAULT_DAYS_ON,
            )
        )
    async_add_entities(entities)


class _RestorableSwitch(WakeAlarmEntity, SwitchEntity, RestoreEntity):
    """Common restore-on-startup boolean switch."""

    def __init__(
        self, entry: ConfigEntry, key: str, default_on: bool = False
    ) -> None:
        super().__init__(entry, key=key, platform="switch")
        self._default_on = default_on
        self._attr_is_on = default_on

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in ("on", "off"):
            self._attr_is_on = last_state.state == "on"

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._attr_is_on = False
        self.async_write_ha_state()


class WakeAlarmEnabledSwitch(_RestorableSwitch):
    """Master enable switch (default off)."""

    _attr_translation_key = "enabled"

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, key="enabled", default_on=False)


class WakeAlarmSkipNextSwitch(WakeAlarmEntity, SwitchEntity):
    """Skip the next alarm once (#67).

    On while an occurrence is being skipped; the coordinator owns and persists
    the skipped date and turns this off once that alarm time has passed. The
    skipped date is exposed as an attribute so a dashboard can show it.
    """

    _attr_translation_key = "skip_next"

    def __init__(
        self, entry: ConfigEntry, coordinator: WakeAlarmCoordinator
    ) -> None:
        super().__init__(entry, key="skip_next", platform="switch")
        self._coordinator = coordinator

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._coordinator.async_add_listener(self._handle_update)
        )

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return self._coordinator.skipped_date is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        skipped = self._coordinator.skipped_date
        return {"skipped_date": skipped.isoformat() if skipped else None}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._coordinator.async_set_skip_next(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._coordinator.async_set_skip_next(False)
        self.async_write_ha_state()


class WakeAlarmDaySwitch(_RestorableSwitch):
    """Day-of-week toggle (Mon–Fri default on, Sat/Sun default off).

    entity_key is the d1_mon..d7_sun key embedded in the entity_id and
    unique_id; translation_key is the short label ("mon"..."sun") that
    strings.json maps to the user-visible "Enable Mon"..."Enable Sun".

    entity_category=CONFIG groups the seven day toggles under HA's
    "Configuration" section on the device card, away from the master
    enable / status / action surfaces.
    """

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        entry: ConfigEntry,
        *,
        entity_key: str,
        translation_key: str,
        default_on: bool,
    ) -> None:
        super().__init__(entry, key=entity_key, default_on=default_on)
        self._attr_translation_key = translation_key
