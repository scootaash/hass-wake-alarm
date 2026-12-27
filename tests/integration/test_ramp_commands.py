"""The real light ramp against simulated bulbs.

Unlike test_coordinator.py, which holds the ramp runner and sends steps by
hand, these run ``async_run_light_ramp`` itself and answer its commands the way
bulbs do, so the ramp, its commands and the override detection are checked
together.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.wake_alarm.const import CONF_LIGHT_ENTITIES, STATE_RAMPING
from custom_components.wake_alarm.light_ramp import async_run_light_ramp

A, B = "light.a", "light.b"
CT_RANGE = {"min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6500}


class Bulbs:
    """Answers light.turn_on; every bulb remembers its colour while off."""

    def __init__(self, hass) -> None:
        self.hass = hass
        self.calls: list[dict] = []
        self.levels: dict[str, list] = {}  # entity -> [on, brightness, kelvin]
        self.ignore_colour: set[str] = set()
        hass.services.async_register("light", "turn_on", self._turn_on)

    def add(self, entity, *, on=False, pct=100, kelvin=4000) -> None:
        self.levels[entity] = [on, round(pct * 2.55), kelvin]
        self.write(entity)

    def write(self, entity, context=None) -> None:
        on, brightness, kelvin = self.levels[entity]
        attrs = dict(CT_RANGE)
        if on:
            attrs |= {"brightness": brightness, "color_temp_kelvin": kelvin}
        self.hass.states.async_set(
            entity, "on" if on else "off", attrs, context=context
        )

    async def _turn_on(self, call) -> None:
        self.calls.append(dict(call.data))
        for entity in call.data["entity_id"]:
            level = self.levels[entity]
            level[0] = True
            if "brightness_pct" in call.data:
                level[1] = round(call.data["brightness_pct"] * 2.55)
            if "color_temp_kelvin" in call.data and entity not in self.ignore_colour:
                level[2] = max(2000, call.data["color_temp_kelvin"])
            self.write(entity, call.context)

    def sent_to(self, entity) -> list[dict]:
        return [c for c in self.calls if entity in c["entity_id"]]


async def settle() -> None:
    for _ in range(30):
        await asyncio.sleep(0)


async def tick(hass) -> None:
    """Let the wait the ramp is in run out (a step, or the split delay)."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await settle()


@pytest.fixture
async def start(env):
    """start(split=...) runs a one-minute, five-step ramp from 2000K to 4000K."""
    bulbs = Bulbs(env.hass)

    async def _start(*, split=False, **numbers):
        numbers = {
            "steps_per_min": 5,
            "max_brightness_pct": 100,
            "start_kelvin": 2000,
            "target_kelvin": 4000,
            **numbers,
        }
        entry = env.make_entry(**{CONF_LIGHT_ENTITIES: list(bulbs.levels)})
        coord = await env.build(entry, enabled=False, length_min=1, **numbers)
        env.hass.states.async_set(
            "switch.test_separate_light_commands", "on" if split else "off"
        )
        await coord.async_test_light_ramp()
        await settle()
        return coord

    with patch(
        "custom_components.wake_alarm.coordinator.async_run_light_ramp",
        async_run_light_ramp,
    ):
        yield bulbs, _start


def running(coord) -> bool:
    return coord._ramp_task is not None and not coord._ramp_task.done()


async def finish(hass, coord) -> None:
    for _ in range(20):
        if not running(coord):
            return
        await tick(hass)
    raise AssertionError("ramp did not finish")


async def test_one_command_per_step_by_default(hass, start) -> None:
    bulbs, run = start
    bulbs.add(A)
    coord = await run()
    await finish(hass, coord)
    assert all(
        {"brightness_pct", "color_temp_kelvin"} <= set(c) for c in bulbs.calls
    )
    assert bulbs.levels[A] == [True, 255, 4000]


async def test_split_sends_brightness_then_colour(hass, start) -> None:
    bulbs, run = start
    bulbs.add(A)
    bulbs.add(B)
    coord = await run(split=True)

    # Brightness alone until the delay runs out. The bulbs come on at the
    # colour they were last used at, which mustn't read as a manual change.
    assert [set(c) for c in bulbs.calls] == [{"entity_id", "brightness_pct"}]
    assert bulbs.levels[A] == [True, 3, 4000]
    assert coord.state == STATE_RAMPING

    await finish(hass, coord)
    kinds = [
        "both" if len(c) == 3 else "pct" if "brightness_pct" in c else "colour"
        for c in bulbs.calls
    ]
    assert kinds == ["pct", "colour"] * (len(kinds) // 2)
    assert bulbs.levels[A] == bulbs.levels[B] == [True, 255, 4000]


async def test_split_delay_setting_is_used_and_capped(hass, start) -> None:
    bulbs, run = start
    bulbs.add(A)
    delays = []

    async def record(self, ids, *, brightness_pct, kelvin, split_delay=None):
        delays.append(split_delay)
        self._ramp_cancel_event.set()

    with patch(
        "custom_components.wake_alarm.coordinator.WakeAlarmCoordinator"
        ".async_call_light_turn_on",
        record,
    ):
        await run(split=True, light_command_delay_ms=300)
        # 60 steps a minute is one a second: never more than half of that.
        await run(split=True, light_command_delay_ms=5000, steps_per_min=60)
    assert delays == [0.3, 0.5]


async def test_split_light_turned_off_mid_step_stays_off(hass, start) -> None:
    """The colour command would switch the light straight back on."""
    bulbs, run = start
    bulbs.add(A)
    coord = await run(split=True)
    bulbs.levels[A][0] = False
    bulbs.write(A)
    await settle()
    assert not running(coord)
    await tick(hass)
    assert len(bulbs.calls) == 1
    assert hass.states.get(A).state == "off"


async def test_split_cancel_between_commands_sends_no_colour(hass, start) -> None:
    bulbs, run = start
    bulbs.add(A)
    coord = await run(split=True)
    await coord.async_cancel_ramp()
    await settle()
    assert not running(coord)
    assert len(bulbs.calls) == 1


async def test_split_bulb_that_misses_colour_keeps_ramping(hass, start) -> None:
    """A bulb still on its old colour hasn't been changed by anybody."""
    bulbs, run = start
    bulbs.add(A, kelvin=6500)
    bulbs.add(B)
    bulbs.ignore_colour = {A}
    coord = await run(split=True)
    await finish(hass, coord)
    assert bulbs.levels[A] == [True, 255, 6500]
    assert bulbs.levels[B] == [True, 255, 4000]


@pytest.mark.parametrize("change", ["brightness", "colour"])
async def test_split_manual_change_still_ends_ramp(hass, start, change) -> None:
    bulbs, run = start
    bulbs.add(A)
    coord = await run(split=True)
    for _ in range(4):
        await tick(hass)
    assert running(coord)
    if change == "brightness":
        bulbs.levels[A][1] = 255
    else:
        bulbs.levels[A][2] = 6500
    bulbs.write(A)
    await settle()
    assert not running(coord)


@pytest.mark.parametrize("split", [False, True])
async def test_light_left_on_full_does_not_end_the_ramp(hass, start, split) -> None:
    """One lamp left on overnight used to stop every light at 1%."""
    bulbs, run = start
    bulbs.add(A)
    bulbs.add(B, on=True, pct=100, kelvin=3000)
    coord = await run(split=split)
    await tick(hass)
    bulbs.hass.states.async_set(  # B re-reports itself, unchanged
        B, "on", {**hass.states.get(B).attributes, "linkquality": 90}
    )
    await finish(hass, coord)
    assert bulbs.levels[A] == [True, 255, 4000]
    assert bulbs.sent_to(B) == []  # left as it was


async def test_light_left_on_low_joins_when_the_ramp_reaches_it(hass, start) -> None:
    """It is never dimmed, and doesn't pull the other lights up to its level."""
    bulbs, run = start
    bulbs.add(A)
    bulbs.add(B, on=True, pct=40, kelvin=3000)
    coord = await run()
    assert bulbs.levels[A][1] == 3
    await finish(hass, coord)
    assert [c["brightness_pct"] for c in bulbs.sent_to(A)][:4] == [1, 1, 26, 50]
    assert min(c["brightness_pct"] for c in bulbs.sent_to(B)) >= 40
    assert bulbs.levels[A] == bulbs.levels[B] == [True, 255, 4000]


async def test_turning_off_a_light_left_on_ends_the_ramp(hass, start) -> None:
    bulbs, run = start
    bulbs.add(A)
    bulbs.add(B, on=True, pct=100)
    coord = await run()
    assert running(coord)
    bulbs.levels[B][0] = False
    bulbs.write(B)
    await settle()
    assert not running(coord)


async def test_every_light_already_at_max_sends_nothing(hass, start) -> None:
    bulbs, run = start
    bulbs.add(A, on=True, pct=100)
    coord = await run()
    assert not running(coord)
    assert bulbs.calls == []
