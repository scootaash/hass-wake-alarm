"""Skip next alarm (#67).

Same harness as test_coordinator.py: a real coordinator, frozen time, mocked
light/music runners and notifications. Anchor date is Saturday 2026-05-09
(UTC); ``days={5}`` makes the next occurrence after it land a week later.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import homeassistant.config_entries as _config_entries
import pytest
from homeassistant.const import CONF_NAME
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.wake_alarm.const import (
    CONF_LIGHT_ENTITIES,
    CONF_MEDIA_PLAYER_ENTITIES,
    CONF_SLUG,
    DOMAIN,
    STATE_IDLE,
    STATE_PLAYING,
    STATE_RAMPING,
)

SAT = {5}
SUN = 6
ANCHOR = date(2026, 5, 9)


def at(hour: int, minute: int, second: int = 0, *, days: int = 0) -> datetime:
    return datetime(2026, 5, 9, hour, minute, second, tzinfo=timezone.utc) + (
        timedelta(days=days)
    )


NEXT_WEEK = at(7, 0, days=7)


async def fire(hass, freezer, when: datetime) -> None:
    freezer.move_to(when)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def nothing_happened(env) -> bool:
    return (
        env.ramp.calls == 0
        and env.music.calls == 0
        and env.send_standard.await_count == 0
        and env.send_player_unavailable.await_count == 0
        and env.send_no_media.await_count == 0
    )


async def test_skipped_alarm_does_nothing_and_clears_itself(env, freezer) -> None:
    freezer.move_to(at(5, 0))
    before = async_mock_service(env.hass, "script", "before")
    at_alarm = async_mock_service(env.hass, "script", "at_alarm")
    after = async_mock_service(env.hass, "script", "after")
    coord = await env.build(
        env.make_entry(
            before_script="script.before",
            at_alarm_script="script.at_alarm",
            after_script="script.after",
        ),
        days=SAT,
    )
    assert coord.next_fire == at(7, 0)

    await coord.async_set_skip_next(True)
    assert coord.skipped_date == ANCHOR
    # next_alarm already shows the one after.
    assert coord.next_fire == NEXT_WEEK

    await fire(env.hass, freezer, at(6, 45))  # would-be ramp start
    await fire(env.hass, freezer, at(7, 0))  # would-be alarm
    assert nothing_happened(env)
    assert not before and not at_alarm and not after
    assert coord.state == STATE_IDLE

    # Once the skipped alarm time has passed, the skip is gone.
    assert coord.skipped_date is None
    assert coord.next_fire == NEXT_WEEK

    # The following occurrence fires as usual.
    await fire(env.hass, freezer, NEXT_WEEK)
    assert env.music.calls == 1


async def test_turning_skip_off_brings_the_alarm_back(env, freezer) -> None:
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT)

    await coord.async_set_skip_next(True)
    assert coord.next_fire == NEXT_WEEK
    await coord.async_set_skip_next(False)
    assert coord.skipped_date is None
    assert coord.next_fire == at(7, 0)

    await fire(env.hass, freezer, at(7, 0))
    assert env.music.calls == 1


async def test_skip_moves_to_the_next_enabled_day(env, freezer) -> None:
    """Sat + Sun enabled: skipping Saturday leaves Sunday's alarm alone."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT | {SUN})

    await coord.async_set_skip_next(True)
    assert coord.next_fire == at(7, 0, days=1)

    await fire(env.hass, freezer, at(7, 0))
    assert env.music.calls == 0
    assert coord.skipped_date is None

    await fire(env.hass, freezer, at(7, 0, days=1))
    assert env.music.calls == 1


async def test_skip_follows_the_date_not_the_time(env, freezer) -> None:
    """Moving the alarm time on the skipped day still skips that day."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT)
    await coord.async_set_skip_next(True)

    env.hass.states.async_set("time.test_alarm_time", "06:30:00")
    await env.hass.async_block_till_done()
    assert coord.skipped_date == ANCHOR
    assert coord.next_fire == at(6, 30, days=7)

    await fire(env.hass, freezer, at(6, 30))
    assert nothing_happened(env)
    assert coord.skipped_date is None


async def test_skip_survives_a_restart(env, freezer) -> None:
    freezer.move_to(at(5, 0))
    entry = env.make_entry()
    coord = await env.build(entry, days=SAT)
    await coord.async_set_skip_next(True)
    await coord.async_unload()

    coord = await env.build(entry, days=SAT)
    assert coord.skipped_date == ANCHOR
    assert coord.next_fire == NEXT_WEEK

    await fire(env.hass, freezer, at(7, 0))
    assert nothing_happened(env)


async def test_restart_just_after_skipped_alarm_does_not_catch_it_up(
    env, freezer
) -> None:
    """Within the catch-up grace window, a skipped alarm stays skipped."""
    freezer.move_to(at(5, 0))
    entry = env.make_entry()
    coord = await env.build(entry, days=SAT)
    await coord.async_set_skip_next(True)
    await coord.async_unload()

    freezer.move_to(at(7, 5))  # 5 min after, grace is 15
    coord = await env.build(entry, days=SAT)
    await env.hass.async_block_till_done()
    assert nothing_happened(env)
    assert coord.skipped_date is None
    assert coord.next_fire == NEXT_WEEK


async def test_skip_with_no_upcoming_alarm_stays_off(env, freezer) -> None:
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT, enabled=False)
    assert coord.next_fire is None

    await coord.async_set_skip_next(True)
    assert coord.skipped_date is None


async def test_skip_during_the_ramp_ends_it(env, freezer) -> None:
    """Skipping while the skipped alarm's ramp runs stops it; no music."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT)

    env.ramp.block()
    freezer.move_to(at(6, 45))
    async_fire_time_changed(env.hass)
    await env.ramp.started.wait()
    assert coord.state == STATE_RAMPING

    await coord.async_set_skip_next(True)
    await env.hass.async_block_till_done()
    assert coord.state == STATE_IDLE
    assert coord.next_fire == NEXT_WEEK

    await fire(env.hass, freezer, at(7, 0))
    assert env.music.calls == 0
    assert coord.skipped_date is None


async def test_skip_while_playing_skips_the_following_alarm(env, freezer) -> None:
    """Already ringing: skip-next means the next one, never a second fire today."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT | {SUN})

    env.music.block()
    freezer.move_to(at(7, 0))
    async_fire_time_changed(env.hass)
    await env.music.started.wait()
    assert coord.state == STATE_PLAYING
    assert coord.next_fire == at(7, 0, days=1)

    await coord.async_set_skip_next(True)
    assert coord.skipped_date == ANCHOR + timedelta(days=1)
    assert coord.next_fire == NEXT_WEEK

    env.music.release()
    await coord.async_dismiss()
    await env.hass.async_block_till_done()
    assert coord.next_fire == NEXT_WEEK

    await fire(env.hass, freezer, at(7, 0, days=1))
    assert env.music.calls == 1


@pytest.mark.skipif(
    not hasattr(_config_entries, "ConfigFlowResult"),
    reason="integration config_flow requires ConfigFlowResult (HA 2024.4+)",
)
async def test_switch_entity(hass, card_frontend, freezer) -> None:
    """The switch turns the skip on and off and shows the skipped date."""
    if hasattr(hass.config, "async_set_time_zone"):
        await hass.config.async_set_time_zone("UTC")
    freezer.move_to(at(5, 0))
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id="skip",
        data={
            CONF_NAME: "Skip",
            CONF_SLUG: "skip",
            CONF_LIGHT_ENTITIES: ["light.bedroom"],
            CONF_MEDIA_PLAYER_ENTITIES: ["media_player.bedroom"],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.skip_enabled"}, blocking=True
    )
    # Saturday is off by default: enable it so the next alarm is today 07:00.
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.skip_d6_sat"}, blocking=True
    )
    await hass.services.async_call(
        "time",
        "set_value",
        {"entity_id": "time.skip_alarm_time", "time": "07:00:00"},
        blocking=True,
    )
    # Dependency changes reach the coordinator on the next loop pass.
    await hass.async_block_till_done()
    assert hass.states.get("switch.skip_skip_next").state == "off"

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.skip_skip_next"}, blocking=True
    )
    state = hass.states.get("switch.skip_skip_next")
    assert state.state == "on"
    assert state.attributes["skipped_date"] == ANCHOR.isoformat()

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.skip_skip_next"}, blocking=True
    )
    state = hass.states.get("switch.skip_skip_next")
    assert state.state == "off"
    assert state.attributes["skipped_date"] is None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
