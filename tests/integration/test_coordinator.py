"""HA-backed coordinator state-machine + scheduling tests.

These drive a real ``WakeAlarmCoordinator`` (see ``conftest.py``'s ``env``
fixture) with frozen time, firing the ramp/alarm point-in-time timers via
``async_fire_time_changed`` and asserting on state transitions, the rolled
schedule, and the mocked side-effects (light/music runners, notifications,
media-player services).

Anchor date is Saturday 2026-05-09 (UTC); ``days={5}`` (Saturday only) makes the
post-fire roll-forward land deterministically +7 days.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from homeassistant.core import Context
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.wake_alarm.const import (
    STATE_IDLE,
    STATE_PLAYING,
    STATE_RAMPING,
    STATE_SNOOZING,
)

SAT = {5}  # 2026-05-09 is a Saturday


def at(hour: int, minute: int, second: int = 0) -> datetime:
    """A UTC datetime on the anchor Saturday."""
    return datetime(2026, 5, 9, hour, minute, second, tzinfo=timezone.utc)


NEXT_WEEK = at(7, 0) + timedelta(days=7)


async def fire(hass, freezer, when: datetime) -> None:
    """Advance the frozen clock to ``when`` and fire due timers to completion.

    Use this when the runners run to completion (the default): it waits for the
    whole task chain to settle.
    """
    freezer.move_to(when)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def fire_until_started(hass, freezer, when: datetime, runner) -> None:
    """Fire due timers and pump the loop only until ``runner`` has started.

    Used when a runner is deliberately held (``runner.block()``) so the
    coordinator stays in RAMPING/PLAYING — ``async_block_till_done`` would hang
    on the held task, so instead we wait for the runner's ``started`` event,
    which guarantees the schedule callback chain has reached the running state.
    """
    freezer.move_to(when)
    async_fire_time_changed(hass)
    await asyncio.wait_for(runner.started.wait(), timeout=5)


# --------------------------------------------------------------------------
# normal cycle
# --------------------------------------------------------------------------


async def test_normal_cycle(env, freezer) -> None:
    """arm → ramp → alarm → music (keeps playing) → dismiss → roll forward."""
    freezer.move_to(at(5, 0))
    entry = env.make_entry()
    coord = await env.build(entry, days=SAT)

    assert coord.state == STATE_IDLE
    assert coord.next_fire == at(7, 0)

    # Ramp fires at 06:45 (alarm 07:00 - 15 min). Hold it so we see RAMPING.
    env.ramp.block()
    await fire_until_started(env.hass, freezer, at(6, 45), env.ramp)
    assert coord.state == STATE_RAMPING
    assert env.ramp.calls == 1

    # Ramp finishes a quarter-hour before the alarm and we drop back to IDLE
    # WITHOUT re-firing (the #21 invariant).
    env.ramp.release()
    await env.hass.async_block_till_done()
    assert coord.state == STATE_IDLE
    assert coord.next_fire == at(7, 0)

    # Alarm fires at 07:00 → music starts + standard notification.
    env.music.block()
    await fire_until_started(env.hass, freezer, at(7, 0), env.music)
    assert coord.state == STATE_PLAYING
    assert env.music.calls == 1

    # The fade-in completes, but the player keeps playing on its own, so the
    # alarm stays PLAYING (snooze/dismiss stay available, auto-dismiss stays
    # armed) rather than silently settling to IDLE.
    env.music.release()
    await env.hass.async_block_till_done()
    assert env.send_standard.await_count == 1
    assert coord.state == STATE_PLAYING
    # Schedule already rolled to the next enabled day when the alarm fired.
    assert coord.next_fire == NEXT_WEEK
    assert env.ramp.calls == 1

    # Dismiss ends the occurrence and settles to IDLE; ramp never restarted.
    await coord.async_dismiss()
    await env.hass.async_block_till_done()
    assert coord.state == STATE_IDLE
    assert coord.next_fire == NEXT_WEEK
    assert env.ramp.calls == 1


async def test_ramp_finishing_just_before_alarm_does_not_refire(
    env, freezer
) -> None:
    """#21 regression: ramp completing seconds before alarm never restarts."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT)

    # Ramp fires and completes immediately, well before alarm_time.
    await fire(env.hass, freezer, at(6, 59, 52))
    assert env.ramp.calls == 1
    assert coord.state == STATE_IDLE
    # Today's alarm is still selected (not re-rolled by the IDLE transition).
    assert coord.next_fire == at(7, 0)

    # The alarm still fires exactly once; the ramp is not kicked off again.
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 1
    assert env.ramp.calls == 1
    assert coord.next_fire == NEXT_WEEK


async def test_music_survives_ramp_failure(env, freezer) -> None:
    """A raising light ramp must never stop the alarm from sounding."""
    freezer.move_to(at(5, 0))
    env.ramp.exc = RuntimeError("boom")
    coord = await env.build(env.make_entry(), days=SAT)

    await fire(env.hass, freezer, at(6, 45))
    # Ramp raised, was contained, and we're back to IDLE.
    assert env.ramp.calls == 1
    assert coord.state == STATE_IDLE

    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 1
    assert env.send_standard.await_count == 1


async def test_empty_light_list_still_plays_music(env, freezer) -> None:
    """No lights configured doesn't break the independent music path."""
    freezer.move_to(at(5, 0))
    entry = env.make_entry(light_entities=[])
    coord = await env.build(entry, days=SAT)

    env.music.block()
    await fire_until_started(env.hass, freezer, at(7, 0), env.music)
    assert coord.state == STATE_PLAYING
    assert env.music.calls == 1
    env.music.release()
    await env.hass.async_block_till_done()
    # Fade done but still playing; dismiss to end the occurrence.
    assert coord.state == STATE_PLAYING
    await coord.async_dismiss()
    await env.hass.async_block_till_done()
    assert coord.state == STATE_IDLE
    assert coord.next_fire == NEXT_WEEK


async def test_zero_length_ramp_and_alarm_coincide(env, freezer) -> None:
    """length_min == 0 → ramp_start == alarm_time, fired without double-fire."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT, length_min=0)
    assert coord.next_fire == at(7, 0)

    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 1
    # Music plays on after the fade; dismiss settles to IDLE.
    assert coord.state == STATE_PLAYING
    await coord.async_dismiss()
    await env.hass.async_block_till_done()
    assert coord.state == STATE_IDLE
    assert coord.next_fire == NEXT_WEEK


# --------------------------------------------------------------------------
# lights-only alarm (no media player configured) — #22
# --------------------------------------------------------------------------


async def test_lights_only_alarm_runs_ramp_no_music(env, freezer) -> None:
    """No media player → ramp runs, no music, friendly standard notice only."""
    freezer.move_to(at(5, 0))
    entry = env.make_entry(media_player_entities=[])
    coord = await env.build(entry, days=SAT)

    # The ramp still runs on its own timer.
    await fire(env.hass, freezer, at(6, 45))
    assert env.ramp.calls == 1

    # At alarm time: no music, the standard notification fires, and neither
    # urgent notice (players-unavailable / no-media) is sent.
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 0
    assert env.send_standard.await_count == 1
    assert env.send_player_unavailable.await_count == 0
    assert env.send_no_media.await_count == 0
    assert coord.state == STATE_IDLE
    assert coord.next_fire == NEXT_WEEK


async def test_lights_only_snooze_during_ramp_settles_idle(env, freezer) -> None:
    """Snoozing a lights-only ramp has nothing to resume → settles to idle."""
    freezer.move_to(at(5, 0))
    entry = env.make_entry(media_player_entities=[])
    coord = await env.build(entry, days=SAT, snooze_min=4)

    env.ramp.block()
    await fire_until_started(env.hass, freezer, at(6, 45), env.ramp)
    assert coord.state == STATE_RAMPING

    await coord.async_snooze()
    await env.hass.async_block_till_done()
    assert coord.state == STATE_SNOOZING

    # Snooze fires: no media players, so nothing resumes — must not hang.
    await fire(env.hass, freezer, at(6, 49))
    await env.hass.async_block_till_done()
    assert env.music.calls == 0
    assert coord.state == STATE_IDLE


# --------------------------------------------------------------------------
# presence (checked independently at ramp_start and alarm_time)
# --------------------------------------------------------------------------


async def test_presence_away_at_ramp_home_at_alarm(env, freezer) -> None:
    """Away when the ramp would start → lights skipped; home → music plays."""
    freezer.move_to(at(5, 0))
    env.hass.states.async_set("person.me", "not_home")
    entry = env.make_entry(person_entity="person.me")
    coord = await env.build(entry, days=SAT)

    await fire(env.hass, freezer, at(6, 45))
    assert env.ramp.calls == 0  # lights gated by absence
    assert coord.state == STATE_IDLE

    env.hass.states.async_set("person.me", "home")
    await env.hass.async_block_till_done()
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 1


async def test_presence_home_at_ramp_away_at_alarm(env, freezer) -> None:
    """Home for the ramp but gone by alarm_time → lights run, music gated."""
    freezer.move_to(at(5, 0))
    env.hass.states.async_set("person.me", "home")
    entry = env.make_entry(person_entity="person.me")
    coord = await env.build(entry, days=SAT)

    await fire(env.hass, freezer, at(6, 45))
    assert env.ramp.calls == 1

    env.hass.states.async_set("person.me", "not_home")
    await env.hass.async_block_till_done()
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 0
    # Schedule still rolls forward even though the alarm was skipped.
    assert coord.next_fire == NEXT_WEEK


# --------------------------------------------------------------------------
# condition sensor gate (binary_sensor) — #23
# --------------------------------------------------------------------------


async def test_condition_off_skips_ramp_and_music(env, freezer) -> None:
    """Condition sensor off → neither the ramp nor the music run."""
    freezer.move_to(at(5, 0))
    env.hass.states.async_set("binary_sensor.bed", "off")
    entry = env.make_entry(condition_entity="binary_sensor.bed")
    coord = await env.build(entry, days=SAT)

    await fire(env.hass, freezer, at(6, 45))
    assert env.ramp.calls == 0

    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 0
    # Schedule still rolls forward even though the alarm was gated off.
    assert coord.next_fire == NEXT_WEEK


async def test_condition_on_allows_alarm(env, freezer) -> None:
    """Condition sensor on → the alarm runs normally."""
    freezer.move_to(at(5, 0))
    env.hass.states.async_set("binary_sensor.bed", "on")
    entry = env.make_entry(condition_entity="binary_sensor.bed")
    coord = await env.build(entry, days=SAT)

    await fire(env.hass, freezer, at(6, 45))
    assert env.ramp.calls == 1

    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 1
    assert coord.next_fire == NEXT_WEEK


async def test_condition_on_at_ramp_off_at_alarm(env, freezer) -> None:
    """Checked twice: on at ramp-start (lights run), off by alarm (music gated)."""
    freezer.move_to(at(5, 0))
    env.hass.states.async_set("binary_sensor.bed", "on")
    entry = env.make_entry(condition_entity="binary_sensor.bed")
    coord = await env.build(entry, days=SAT)

    await fire(env.hass, freezer, at(6, 45))
    assert env.ramp.calls == 1

    env.hass.states.async_set("binary_sensor.bed", "off")
    await env.hass.async_block_till_done()
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 0
    assert coord.next_fire == NEXT_WEEK


async def test_presence_and_condition_are_anded(env, freezer) -> None:
    """Person home but condition off → still gated (presence AND condition)."""
    freezer.move_to(at(5, 0))
    env.hass.states.async_set("person.me", "home")
    env.hass.states.async_set("binary_sensor.bed", "off")
    entry = env.make_entry(
        person_entity="person.me", condition_entity="binary_sensor.bed"
    )
    coord = await env.build(entry, days=SAT)

    await fire(env.hass, freezer, at(6, 45))
    assert env.ramp.calls == 0
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 0
    assert coord.next_fire == NEXT_WEEK


@pytest.mark.parametrize(("toggle", "runs"), [("on", 1), ("off", 0)])
async def test_input_boolean_condition_gates_alarm(
    env, freezer, toggle, runs
) -> None:
    """An input_boolean toggle helper gates the alarm like a binary_sensor (#58)."""
    freezer.move_to(at(5, 0))
    env.hass.states.async_set("input_boolean.alarm_tomorrow", toggle)
    entry = env.make_entry(condition_entity="input_boolean.alarm_tomorrow")
    coord = await env.build(entry, days=SAT)

    await fire(env.hass, freezer, at(6, 45))
    assert env.ramp.calls == runs
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == runs
    assert coord.next_fire == NEXT_WEEK


# --------------------------------------------------------------------------
# manual light changes end the ramp (#68)
# --------------------------------------------------------------------------

CT_RANGE = {"min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6500}


async def settle() -> None:
    """Let queued callbacks run without waiting on the held ramp task."""
    for _ in range(10):
        await asyncio.sleep(0)


async def ramping(env, freezer, **entry_kw):
    """A coordinator mid-ramp, the ramp runner held, light.turn_on mocked."""
    freezer.move_to(at(5, 0))
    calls = async_mock_service(env.hass, "light", "turn_on")
    entry = env.make_entry(**entry_kw)
    coord = await env.build(entry, days=SAT)
    env.ramp.block()
    await fire_until_started(env.hass, freezer, at(6, 45), env.ramp)
    assert coord.state == STATE_RAMPING
    return coord, calls


async def step(coord, calls, pct: int, kelvin: int, entity="light.bedroom"):
    """The ramp sends a step; returns the Context the command carried."""
    await coord.async_call_light_turn_on([entity], brightness_pct=pct, kelvin=kelvin)
    await settle()
    return calls[-1].context


def report(hass, pct: float, kelvin: int | None, context, entity="light.bedroom",
           state="on", **attrs) -> None:
    """The light reports a state, stamped with ``context``."""
    attributes = {**CT_RANGE, **attrs}
    if state == "on":
        attributes["brightness"] = round(pct * 2.55)
        attributes["color_temp_kelvin"] = kelvin
    hass.states.async_set(entity, state, attributes, context=context)


def ramp_running(coord) -> bool:
    return coord._ramp_task is not None and not coord._ramp_task.done()


async def test_wall_switch_change_ends_ramp_despite_ramp_context(env, freezer):
    """The #68 bug: HA stamps the switch's change with the ramp's context."""
    coord, calls = await ramping(env, freezer)
    ctx = await step(coord, calls, 20, 2700)
    report(env.hass, 20, 2700, ctx)
    await settle()
    assert ramp_running(coord)

    # Lights to full at the wall within 5 s of the step: same context id.
    report(env.hass, 100, 2700, ctx)
    await settle()
    assert not ramp_running(coord)
    assert coord.state == STATE_IDLE


async def test_ramps_own_reports_never_end_it(env, freezer):
    """Step reports, late reports of the previous step, and device rounding."""
    coord, calls = await ramping(env, freezer)
    ctx1 = await step(coord, calls, 20, 2700)
    report(env.hass, 20, 2700, ctx1)
    ctx2 = await step(coord, calls, 21, 2720)
    report(env.hass, 20, 2700, ctx1)  # previous step reported late
    report(env.hass, 21, 2720, ctx2)
    # More than 5 s later the light re-reports with a fresh context (HA has
    # dropped the ramp's); a level the ramp asked for is still the ramp's.
    report(env.hass, 21, 2723, Context())
    await settle()
    assert ramp_running(coord)
    assert coord.state == STATE_RAMPING


async def test_turning_light_off_ends_ramp(env, freezer):
    coord, calls = await ramping(env, freezer)
    ctx = await step(coord, calls, 20, 2700)
    report(env.hass, 20, 2700, ctx)
    await settle()
    assert ramp_running(coord)
    report(env.hass, 0, None, ctx, state="off")
    await settle()
    assert not ramp_running(coord)


async def test_off_light_re_reporting_while_off_is_not_override(env, freezer):
    """An off light updating its attributes before the first step lands."""
    env.hass.states.async_set("light.bedroom", "off", CT_RANGE)
    coord, calls = await ramping(env, freezer)
    await step(coord, calls, 1, 2000)
    report(env.hass, 0, None, Context(), state="off", friendly_name="Bedroom")
    await settle()
    assert ramp_running(coord)


async def test_change_by_a_user_in_ha_ends_ramp(env, freezer):
    """A change from the app or a dashboard carries the user: always manual."""
    coord, calls = await ramping(env, freezer)
    await step(coord, calls, 20, 2700)
    report(env.hass, 20, 2700, Context(user_id="abc123"))
    await settle()
    assert not ramp_running(coord)


async def test_group_member_on_full_ends_ramp(env, freezer):
    """One bulb of three to full lifts a group's average well past the step."""
    coord, calls = await ramping(env, freezer, light_entities=["light.bedroom_group"])
    ctx = await step(coord, calls, 20, 2700, entity="light.bedroom_group")
    report(env.hass, 20, 2700, ctx, entity="light.bedroom_group")
    await settle()
    assert ramp_running(coord)

    report(env.hass, (100 + 20 + 20) / 3, 2700, ctx, entity="light.bedroom_group")
    await settle()
    assert not ramp_running(coord)


async def test_colour_temperature_clamped_by_bulb_is_not_override(env, freezer):
    """Ramp asks 1500K; a bulb whose warmest is 2200K reports 2200K."""
    coord, calls = await ramping(env, freezer)
    ctx = await step(coord, calls, 1, 1500)
    report(env.hass, 1, 2200, ctx, min_color_temp_kelvin=2200)
    await settle()
    assert ramp_running(coord)


async def test_light_already_on_fading_down_is_not_override(env, freezer):
    """A light left on at 60% passes through 40% on its way down to 1%."""
    freezer.move_to(at(5, 0))
    env.hass.states.async_set(
        "light.bedroom", "on",
        {"brightness": round(60 * 2.55), "color_temp_kelvin": 3000, **CT_RANGE},
    )
    coord, calls = await ramping(env, freezer)
    ctx = await step(coord, calls, 1, 2000)
    await step(coord, calls, 1, 2000)  # first step follows straight on
    report(env.hass, 40, 2600, ctx)
    await settle()
    assert ramp_running(coord)


async def test_override_after_alarm_time_still_ends_ramp(env, freezer):
    """The ramp can outlast alarm time; music has moved the state on."""
    coord, calls = await ramping(env, freezer)
    ctx = await step(coord, calls, 34, 4400)
    await fire_until_started(env.hass, freezer, at(7, 0), env.music)
    await settle()
    assert coord.state == STATE_PLAYING
    assert ramp_running(coord)

    report(env.hass, 100, 4400, ctx)
    await settle()
    assert not ramp_running(coord)
    assert coord.state == STATE_PLAYING  # the music carries on


async def test_music_still_plays_after_a_pre_alarm_override(env, freezer):
    coord, calls = await ramping(env, freezer)
    ctx = await step(coord, calls, 20, 2700)
    report(env.hass, 100, 2700, ctx)
    await settle()
    assert not ramp_running(coord)

    await fire(env.hass, freezer, at(7, 0))
    assert env.music.calls == 1
    assert coord.state == STATE_PLAYING


# --------------------------------------------------------------------------
# restart catch-up (computed at async_setup time)
# --------------------------------------------------------------------------


async def test_restart_within_grace_fires_now(env, freezer) -> None:
    """Booting just after a missed alarm (within grace) fires music now."""
    freezer.move_to(at(7, 5))  # 5 min after a 07:00 alarm, grace is 15
    coord = await env.build(env.make_entry(), days=SAT)
    await env.hass.async_block_till_done()
    assert env.music.calls == 1
    assert coord.next_fire == NEXT_WEEK


async def test_restart_beyond_grace_rolls_forward(env, freezer) -> None:
    """Booting past the grace window just rolls to the next day; no fire."""
    freezer.move_to(at(7, 20))  # 20 min after, beyond the 15-min grace
    coord = await env.build(env.make_entry(), days=SAT)
    await env.hass.async_block_till_done()
    assert env.music.calls == 0
    assert coord.next_fire == NEXT_WEEK


async def test_restart_inside_ramp_window_skips_ramp_keeps_alarm(
    env, freezer
) -> None:
    """Boot mid-ramp-window: music still fires on time, the ramp is skipped."""
    freezer.move_to(at(6, 45))  # alarm 07:00, length 30 → ramp_start 06:30 (past)
    coord = await env.build(env.make_entry(), days=SAT, length_min=30)
    assert coord.next_fire == at(7, 0)

    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.ramp.calls == 0  # ramp_start already elapsed at boot
    assert env.music.calls == 1


# --------------------------------------------------------------------------
# snooze / dismiss / auto-dismiss
# --------------------------------------------------------------------------


async def test_snooze_pauses_then_resumes(env, freezer) -> None:
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT, snooze_min=4)

    env.music.block()
    await fire_until_started(env.hass, freezer, at(7, 0), env.music)
    assert coord.state == STATE_PLAYING

    await coord.async_snooze()
    await env.hass.async_block_till_done()
    assert coord.state == STATE_SNOOZING
    assert len(env.media_calls["media_pause"]) == 1
    assert coord.snooze_finishes_at == at(7, 4)

    # Snooze timer fires → music resumes, skipping the group-join preamble.
    env.music.block()
    await fire_until_started(env.hass, freezer, at(7, 4), env.music)
    assert coord.state == STATE_PLAYING
    assert env.music.calls == 2
    assert env.music.kwargs_log[-1].get("from_snooze") is True


async def test_snooze_during_ramp_resumes_with_full_music_start(
    env, freezer
) -> None:
    """Snoozing during the ramp (music never played) resumes with
    from_snooze=False, so the Sonos group-join preamble still runs."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT, snooze_min=4)

    env.ramp.block()
    await fire_until_started(env.hass, freezer, at(6, 45), env.ramp)
    assert coord.state == STATE_RAMPING

    await coord.async_snooze()
    await env.hass.async_block_till_done()
    assert coord.state == STATE_SNOOZING

    # Snooze fires at 06:49 → music starts fresh (no group formed during ramp).
    env.music.block()
    await fire_until_started(env.hass, freezer, at(6, 49), env.music)
    assert coord.state == STATE_PLAYING
    assert env.music.calls == 1
    assert env.music.kwargs_log[-1].get("from_snooze") is False


async def test_auto_dismiss_deadline_not_extended_by_snooze(
    env, freezer
) -> None:
    """The auto-dismiss deadline is fixed at first fire, never pushed out."""
    freezer.move_to(at(5, 0))
    coord = await env.build(
        env.make_entry(), days=SAT, snooze_min=4, auto_dismiss_min=30
    )

    env.music.block()
    await fire_until_started(env.hass, freezer, at(7, 0), env.music)
    assert coord._auto_dismiss_deadline == at(7, 30)

    await coord.async_snooze()
    await env.hass.async_block_till_done()
    assert coord._auto_dismiss_deadline == at(7, 30)  # preserved across snooze

    env.music.block()
    await fire_until_started(env.hass, freezer, at(7, 4), env.music)  # resume
    assert coord.state == STATE_PLAYING
    # Still 30 min after the *original* fire, not 30 after the resume.
    assert coord._auto_dismiss_deadline == at(7, 30)


async def test_auto_dismiss_fires_during_snooze(env, freezer) -> None:
    """#38: a snooze in progress must not let the alarm outlive auto-dismiss."""
    freezer.move_to(at(5, 0))
    coord = await env.build(
        env.make_entry(), days=SAT, snooze_min=10, auto_dismiss_min=2
    )

    env.music.block()
    await fire_until_started(env.hass, freezer, at(7, 0), env.music)
    assert coord.state == STATE_PLAYING
    assert coord._auto_dismiss_deadline == at(7, 2)

    # Snooze for 10 min at 07:00 — without the fix this would resume music at
    # 07:10, well past the 07:02 auto-dismiss deadline.
    await coord.async_snooze()
    await env.hass.async_block_till_done()
    assert coord.state == STATE_SNOOZING

    # The deadline lands mid-snooze: auto-dismiss fires and stops everything.
    await fire(env.hass, freezer, at(7, 2))
    await env.hass.async_block_till_done()
    assert coord.state == STATE_IDLE
    assert env.music.calls == 1  # snooze never resumed
    assert coord.next_fire == NEXT_WEEK


async def test_music_stays_active_after_fade_completes(env, freezer) -> None:
    """Regression: the fade-in finishing is NOT the end of the occurrence.

    The media player keeps playing on its own, so the coordinator must stay
    PLAYING (keeping the card's snooze/dismiss buttons visible and auto-dismiss
    armed) instead of silently settling to IDLE while music plays on.
    """
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT)

    # Music runner left un-blocked: the sequence runs to completion (the fade
    # finishes) exactly as it does in production.
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 1
    # Still playing even though the fade is done.
    assert coord.state == STATE_PLAYING
    assert coord.is_active is True
    # No media_stop — the alarm is genuinely still sounding.
    assert len(env.media_calls["media_stop"]) == 0


async def test_auto_dismiss_stops_music_after_configured_minutes(
    env, freezer
) -> None:
    """Regression: a 10-min auto-dismiss actually stops the music 10 min after
    the fade completes, rather than leaving it playing indefinitely."""
    freezer.move_to(at(5, 0))
    coord = await env.build(
        env.make_entry(), days=SAT, auto_dismiss_min=10
    )

    # Fade runs to completion; the alarm stays PLAYING with the timer armed.
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert coord.state == STATE_PLAYING
    assert coord._auto_dismiss_deadline == at(7, 10)

    # Before the deadline: still playing, music not stopped.
    await fire(env.hass, freezer, at(7, 9))
    assert coord.state == STATE_PLAYING
    assert len(env.media_calls["media_stop"]) == 0

    # At the deadline auto-dismiss stops the music and settles.
    await fire(env.hass, freezer, at(7, 10))
    await env.hass.async_block_till_done()
    assert coord.state == STATE_IDLE
    assert len(env.media_calls["media_stop"]) == 1
    assert coord.next_fire == NEXT_WEEK


async def test_snooze_and_dismiss_work_after_fade_completes(
    env, freezer
) -> None:
    """The buttons must work once the fade is done and the music task is gone
    (the realistic case: the user reaches for snooze/dismiss while it plays)."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT, snooze_min=5)

    # Let the fade run to completion — the music task ends, state stays PLAYING.
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert coord.state == STATE_PLAYING

    # Snooze still works (no live music task to cancel).
    await coord.async_snooze()
    await env.hass.async_block_till_done()
    assert coord.state == STATE_SNOOZING

    # Resume re-runs the music sequence and settles back to PLAYING.
    await fire(env.hass, freezer, at(7, 5))
    await env.hass.async_block_till_done()
    assert coord.state == STATE_PLAYING
    assert env.music.calls == 2

    # And dismiss ends the occurrence, stopping the player.
    await coord.async_dismiss()
    await env.hass.async_block_till_done()
    assert coord.state == STATE_IDLE
    assert len(env.media_calls["media_stop"]) == 1



# --------------------------------------------------------------------------
# music stopped on the speaker (#57)
# --------------------------------------------------------------------------

SUN = 6
PLAYER = "media_player.bedroom"


def sun(hour: int, minute: int) -> datetime:
    """A UTC datetime on the Sunday after the anchor Saturday."""
    return at(hour, minute) + timedelta(days=1)


async def set_player(env, state: str, player: str = PLAYER) -> None:
    """Set a media player's state and let the coordinator's listener run
    before the frozen clock moves on."""
    env.hass.states.async_set(player, state)
    await env.hass.async_block_till_done()


async def test_music_stopped_on_speaker_ends_the_alarm(env, freezer) -> None:
    """#57: stopping the music on the speaker, rather than pressing Dismiss,
    ends the alarm once nothing has played for a minute, as a dismiss would
    (after-script, today skipped). Auto-dismiss is off (the default)."""
    freezer.move_to(at(5, 0))
    after = async_mock_service(env.hass, "script", "after")
    coord = await env.build(
        env.make_entry(after_script="script.after"), days=SAT | {SUN}
    )
    await fire(env.hass, freezer, at(7, 0))
    assert coord.state == STATE_PLAYING

    # Stopped in the Sonos app five minutes in.
    await fire(env.hass, freezer, at(7, 5))
    await set_player(env, "paused")

    await fire(env.hass, freezer, at(7, 5, 59))
    assert coord.state == STATE_PLAYING

    await fire(env.hass, freezer, at(7, 6))
    assert coord.state == STATE_IDLE
    assert coord.is_active is False
    assert len(after) == 1
    assert coord.next_fire == sun(7, 0)


async def test_track_change_blip_does_not_end_the_alarm(env, freezer) -> None:
    """#57's timeline: the player shows idle for ~0.2 s between tracks. That,
    or a longer gap under a minute, must not end the alarm."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT)
    await fire(env.hass, freezer, at(7, 0))

    await set_player(env, "idle")
    await set_player(env, "playing")
    await fire(env.hass, freezer, at(7, 1))
    await set_player(env, "idle")
    await fire(env.hass, freezer, at(7, 1, 45))
    await set_player(env, "buffering")
    await fire(env.hass, freezer, at(7, 3))
    await set_player(env, "playing")

    await fire(env.hass, freezer, at(7, 30))
    assert coord.state == STATE_PLAYING
    assert len(env.media_calls["media_stop"]) == 0


async def test_settings_change_applies_after_music_stopped_on_speaker(
    env, freezer
) -> None:
    """The consequence that made #57's follow-on matter: with the alarm stuck
    PLAYING, an evening change of alarm time was held back (#44) and the next
    alarm fired at the old time. Once the alarm ends, the change applies."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT | {SUN})
    await fire(env.hass, freezer, at(7, 0))
    await fire(env.hass, freezer, at(7, 5))
    await set_player(env, "paused")

    await fire(env.hass, freezer, at(20, 0))
    env.hass.states.async_set("time.test_alarm_time", "09:00:00")
    await env.hass.async_block_till_done()
    assert coord.next_fire == sun(9, 0)

    await fire(env.hass, freezer, sun(7, 0))
    assert env.music.calls == 1
    await fire(env.hass, freezer, sun(9, 0))
    assert env.music.calls == 2


async def test_snooze_pause_does_not_end_the_alarm(env, freezer) -> None:
    """Snooze pauses the player on purpose; the watch only runs while
    PLAYING, so a snooze longer than the grace period still resumes."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT, snooze_min=5)
    await fire(env.hass, freezer, at(7, 0))

    await coord.async_snooze()
    await set_player(env, "paused")
    await fire(env.hass, freezer, at(7, 3))
    assert coord.state == STATE_SNOOZING

    await fire(env.hass, freezer, at(7, 5))
    assert coord.state == STATE_PLAYING
    assert env.music.calls == 2


async def test_one_of_two_players_still_playing_keeps_the_alarm(
    env, freezer
) -> None:
    """With several speakers, the alarm only ends when none is playing."""
    freezer.move_to(at(5, 0))
    players = ["media_player.bedroom", "media_player.ensuite"]
    coord = await env.build(
        env.make_entry(media_player_entities=players), days=SAT
    )
    await fire(env.hass, freezer, at(7, 0))

    await set_player(env, "paused", players[0])
    await fire(env.hass, freezer, at(7, 10))
    assert coord.state == STATE_PLAYING

    await set_player(env, "paused", players[1])
    await fire(env.hass, freezer, at(7, 11))
    assert coord.state == STATE_IDLE


async def test_stopped_test_music_does_not_skip_todays_alarm(
    env, freezer
) -> None:
    """Test music stopped on the speaker ends like a dismiss, but there's no
    occurrence to skip: today's alarm must still fire."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT)
    await coord.async_test_music()
    await env.hass.async_block_till_done()
    assert coord.state == STATE_PLAYING

    await set_player(env, "idle")
    await fire(env.hass, freezer, at(5, 2))
    assert coord.state == STATE_IDLE
    assert coord.next_fire == at(7, 0)

    await fire(env.hass, freezer, at(7, 0))
    assert env.music.calls == 2


async def test_dismiss_during_ramp_skips_today(env, freezer) -> None:
    """Dismiss before alarm_time rolls past today; the alarm never fires."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT)

    env.ramp.block()
    await fire_until_started(env.hass, freezer, at(6, 45), env.ramp)
    assert coord.state == STATE_RAMPING

    await coord.async_dismiss()
    await env.hass.async_block_till_done()
    assert coord.state == STATE_IDLE
    assert len(env.media_calls["media_stop"]) == 1
    # Rolled past today even though we dismissed before alarm_time.
    assert coord.next_fire == NEXT_WEEK

    # The cancelled alarm timer must not fire.
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 0


async def test_master_disable_mid_cycle_dismisses(env, freezer) -> None:
    """Flipping the enable switch off while active triggers a dismiss."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT)

    env.music.block()
    await fire_until_started(env.hass, freezer, at(7, 0), env.music)
    assert coord.state == STATE_PLAYING

    env.hass.states.async_set("switch.test_enabled", "off")
    await env.hass.async_block_till_done()
    assert coord.state == STATE_IDLE
    assert len(env.media_calls["media_stop"]) == 1


# --------------------------------------------------------------------------
# failure / no-music paths
# --------------------------------------------------------------------------


async def test_player_unavailable_sends_urgent_and_settles(
    env, freezer
) -> None:
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT)
    env.hass.states.async_set("media_player.bedroom", "unavailable")

    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.send_player_unavailable.await_count == 1
    assert env.music.calls == 0
    assert coord.state == STATE_IDLE
    assert coord.next_fire == NEXT_WEEK


async def test_no_media_selected_sends_notice_and_settles(
    env, freezer
) -> None:
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT, media=None)

    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.send_no_media.await_count == 1
    assert env.music.calls == 0
    assert coord.state == STATE_IDLE


# --------------------------------------------------------------------------
# before/after script hooks — #24
# --------------------------------------------------------------------------


async def test_before_at_ramp_after_on_music_end(env, freezer) -> None:
    """Before fires at ramp-start; after fires when the occurrence ends (dismiss)."""
    freezer.move_to(at(5, 0))
    before = async_mock_service(env.hass, "script", "before")
    after = async_mock_service(env.hass, "script", "after")
    entry = env.make_entry(
        before_script="script.before", after_script="script.after"
    )
    coord = await env.build(entry, days=SAT)

    await fire(env.hass, freezer, at(6, 45))
    await env.hass.async_block_till_done()
    assert len(before) == 1
    # Context variables are passed through to the script.
    assert before[0].data.get("slug") == "test"
    assert before[0].data.get("name") == "Test Alarm"
    assert len(after) == 0  # cycle still in progress

    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 1
    # Music plays on after the fade — the occurrence isn't over yet.
    assert coord.state == STATE_PLAYING
    assert len(after) == 0

    # The after-script fires when the occurrence actually ends (dismiss).
    await coord.async_dismiss()
    await env.hass.async_block_till_done()
    assert len(after) == 1
    assert len(before) == 1  # before fires once per occurrence
    assert coord.state == STATE_IDLE


async def test_after_script_on_dismiss_not_snooze(env, freezer) -> None:
    """Snooze keeps the cycle open (no after); dismiss closes it (after once)."""
    freezer.move_to(at(5, 0))
    before = async_mock_service(env.hass, "script", "before")
    after = async_mock_service(env.hass, "script", "after")
    entry = env.make_entry(
        before_script="script.before", after_script="script.after"
    )
    coord = await env.build(entry, days=SAT, snooze_min=4)

    env.music.block()
    await fire_until_started(env.hass, freezer, at(7, 0), env.music)
    assert coord.state == STATE_PLAYING
    assert len(before) == 1

    await coord.async_snooze()
    await env.hass.async_block_till_done()
    assert coord.state == STATE_SNOOZING
    assert len(after) == 0  # snooze must not fire the after-script

    await coord.async_dismiss()
    await env.hass.async_block_till_done()
    assert coord.state == STATE_IDLE
    assert len(after) == 1


async def test_scripts_run_for_lights_only_alarm(env, freezer) -> None:
    """Lights-only (#22) still runs both hooks: before at ramp, after at fire."""
    freezer.move_to(at(5, 0))
    before = async_mock_service(env.hass, "script", "before")
    after = async_mock_service(env.hass, "script", "after")
    entry = env.make_entry(
        media_player_entities=[],
        before_script="script.before",
        after_script="script.after",
    )
    await env.build(entry, days=SAT)

    await fire(env.hass, freezer, at(6, 45))
    assert len(before) == 1

    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 0
    assert len(after) == 1


async def test_master_disable_in_idle_gap_does_not_strand_cycle(
    env, freezer
) -> None:
    """#34 regression: disabling the master switch during the ramp→alarm gap
    must not strand _cycle_active, or the next occurrence's before-script is
    skipped.
    """
    freezer.move_to(at(5, 0))
    before = async_mock_service(env.hass, "script", "before")
    after = async_mock_service(env.hass, "script", "after")
    entry = env.make_entry(
        before_script="script.before", after_script="script.after"
    )
    coord = await env.build(entry, days=SAT)

    # Ramp fires at 06:45 and completes; cycle is now open across the idle gap.
    await fire(env.hass, freezer, at(6, 45))
    assert len(before) == 1
    assert coord.state == STATE_IDLE
    assert coord._cycle_active is True

    # User disables the master switch during the gap (before alarm_time).
    env.hass.states.async_set("switch.test_enabled", "off")
    await env.hass.async_block_till_done()
    # The cycle is closed out without firing the after-script (the alarm never
    # fired), and the alarm timer is cancelled.
    assert coord._cycle_active is False
    assert len(after) == 0
    assert coord.next_fire is None

    # Nothing fires at the old alarm time.
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 0

    # Re-enable for the next occurrence; its before-script must fire again.
    env.hass.states.async_set("switch.test_enabled", "on")
    await env.hass.async_block_till_done()
    assert coord.next_fire == NEXT_WEEK

    nxt_ramp = at(6, 45) + timedelta(days=7)
    await fire(env.hass, freezer, nxt_ramp)
    await env.hass.async_block_till_done()
    assert len(before) == 2  # not stranded — before fires for the new occurrence


async def test_gated_alarm_after_ramp_abandons_cycle(env, freezer) -> None:
    """Home at ramp (before runs); away by alarm → after skipped, cycle reset."""
    freezer.move_to(at(5, 0))
    before = async_mock_service(env.hass, "script", "before")
    after = async_mock_service(env.hass, "script", "after")
    env.hass.states.async_set("person.me", "home")
    entry = env.make_entry(
        person_entity="person.me",
        before_script="script.before",
        after_script="script.after",
    )
    coord = await env.build(entry, days=SAT)

    await fire(env.hass, freezer, at(6, 45))
    assert len(before) == 1

    env.hass.states.async_set("person.me", "not_home")
    await env.hass.async_block_till_done()
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 0
    assert len(after) == 0  # alarm gated → after not appropriate
    assert coord._cycle_active is False  # but the cycle is reset for next time


# --------------------------------------------------------------------------
# at-alarm script hook (fires exactly at alarm time)
# --------------------------------------------------------------------------


async def test_at_alarm_script_fires_at_alarm_time(env, freezer) -> None:
    """`at_alarm` fires at alarm_time — after `before` (ramp start), with music."""
    freezer.move_to(at(5, 0))
    before = async_mock_service(env.hass, "script", "before")
    at_alarm = async_mock_service(env.hass, "script", "at_alarm")
    after = async_mock_service(env.hass, "script", "after")
    entry = env.make_entry(
        before_script="script.before",
        at_alarm_script="script.at_alarm",
        after_script="script.after",
    )
    coord = await env.build(entry, days=SAT)

    await fire(env.hass, freezer, at(6, 45))  # ramp start
    assert len(before) == 1
    assert len(at_alarm) == 0  # the alarm itself hasn't fired yet

    await fire(env.hass, freezer, at(7, 0))  # alarm time
    await env.hass.async_block_till_done()
    assert len(at_alarm) == 1
    assert at_alarm[0].data.get("slug") == "test"
    assert at_alarm[0].data.get("name") == "Test Alarm"
    assert env.music.calls == 1
    # `after` fires when the occurrence ends (dismiss), not at alarm time.
    assert len(after) == 0

    await coord.async_dismiss()
    await env.hass.async_block_till_done()
    assert len(after) == 1


async def test_at_alarm_script_fires_for_lights_only(env, freezer) -> None:
    """Lights-only (no media): `at_alarm` still fires at alarm_time."""
    freezer.move_to(at(5, 0))
    at_alarm = async_mock_service(env.hass, "script", "at_alarm")
    entry = env.make_entry(
        media_player_entities=[], at_alarm_script="script.at_alarm"
    )
    await env.build(entry, days=SAT)

    await fire(env.hass, freezer, at(6, 45))
    assert len(at_alarm) == 0
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 0
    assert len(at_alarm) == 1


async def test_at_alarm_script_skipped_when_gated(env, freezer) -> None:
    """Gated off at alarm time (away) → `at_alarm` does not fire."""
    freezer.move_to(at(5, 0))
    env.hass.states.async_set("person.me", "not_home")
    at_alarm = async_mock_service(env.hass, "script", "at_alarm")
    entry = env.make_entry(
        person_entity="person.me", at_alarm_script="script.at_alarm"
    )
    coord = await env.build(entry, days=SAT)

    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert len(at_alarm) == 0
    assert coord.next_fire == NEXT_WEEK


async def test_at_alarm_script_fires_once_not_on_snooze_resume(
    env, freezer
) -> None:
    """`at_alarm` fires once at the initial alarm, never on snooze resume."""
    freezer.move_to(at(5, 0))
    at_alarm = async_mock_service(env.hass, "script", "at_alarm")
    entry = env.make_entry(at_alarm_script="script.at_alarm")
    coord = await env.build(entry, days=SAT, snooze_min=4)

    env.music.block()
    await fire_until_started(env.hass, freezer, at(7, 0), env.music)
    assert len(at_alarm) == 1

    await coord.async_snooze()
    await env.hass.async_block_till_done()
    env.music.block()
    await fire_until_started(env.hass, freezer, at(7, 4), env.music)  # resume
    assert coord.state == STATE_PLAYING
    assert len(at_alarm) == 1  # not re-fired


# --------------------------------------------------------------------------
# teardown / unload (#35)
# --------------------------------------------------------------------------


async def test_double_unload_is_idempotent(env, freezer) -> None:
    """async_unload must be safe to call twice (and clear tracked tasks)."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT)
    await coord.async_unload()
    await coord.async_unload()  # must not raise
    assert coord._background_tasks == set()


async def test_unload_mid_ramp_cancels_ramp_task(env, freezer) -> None:
    """Unloading while the ramp is running cancels the task, leaving nothing."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT)

    env.ramp.block()
    await fire_until_started(env.hass, freezer, at(6, 45), env.ramp)
    assert coord.state == STATE_RAMPING

    await coord.async_unload()
    await env.hass.async_block_till_done()
    assert coord._ramp_task is None
    assert coord._background_tasks == set()


async def test_unload_mid_music_no_timer_leak_no_after_script(
    env, freezer
) -> None:
    """Unloading while PLAYING must not let the cancelled music task's finally
    re-arm the schedule or fire the after-script.

    The teardown race: the music runner's finally runs on cancellation while
    still in PLAYING, which (with a deferred recompute pending) re-armed the
    ramp/alarm point-in-time timers AFTER async_unload had cancelled them, and
    fired the after-script on the way out.
    """
    freezer.move_to(at(5, 0))
    before = async_mock_service(env.hass, "script", "before")
    after = async_mock_service(env.hass, "script", "after")
    entry = env.make_entry(
        before_script="script.before", after_script="script.after"
    )
    coord = await env.build(entry, days=SAT)

    env.music.block()
    await fire_until_started(env.hass, freezer, at(7, 0), env.music)
    assert coord.state == STATE_PLAYING
    assert len(before) == 1

    # A watched dependency changes during playback → deferred recompute, which
    # the music finally would otherwise apply (and re-arm timers) on unload.
    env.hass.states.async_set("time.test_alarm_time", "07:30:00")
    await asyncio.sleep(0)
    assert coord._recompute_pending is True

    await coord.async_unload()
    await env.hass.async_block_till_done()

    # No after-script on teardown, no lingering tasks, and both schedule timers
    # cancelled (not re-armed by the finally).
    assert len(after) == 0
    assert coord._cancel_alarm_schedule is None
    assert coord._cancel_ramp_schedule is None
    assert coord._background_tasks == set()


# --------------------------------------------------------------------------
# settings changes re-arm the timers
# --------------------------------------------------------------------------


async def test_setting_change_during_playback_no_same_day_refire(
    env, freezer
) -> None:
    """#44: editing the alarm time while PLAYING must not arm a second fire
    today; the change is deferred and applied (skipping today) on settle."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT)

    env.music.block()
    await fire_until_started(env.hass, freezer, at(7, 0), env.music)
    assert coord.state == STATE_PLAYING
    # The schedule already rolled forward to next week when the alarm fired.
    assert coord.next_fire == NEXT_WEEK

    # User pushes the alarm later the same day while it's still playing. The
    # dependency-change callback runs synchronously on async_set, so we don't
    # block_till_done here (the music runner is held and would never settle).
    env.hass.states.async_set("time.test_alarm_time", "07:30:00")
    await asyncio.sleep(0)
    # Deferred: next_fire is untouched, NOT re-pointed at today 07:30.
    assert coord.next_fire == NEXT_WEEK
    assert coord._recompute_pending is True

    env.music.release()
    await env.hass.async_block_till_done()
    # Fade done but still playing — the deferred change isn't applied yet.
    assert coord.state == STATE_PLAYING
    assert coord._recompute_pending is True

    # Dismiss settles to IDLE, which applies the deferred change.
    await coord.async_dismiss()
    await env.hass.async_block_till_done()
    assert coord.state == STATE_IDLE
    # Now applied: next week at the new time, today skipped.
    assert coord.next_fire == NEXT_WEEK + timedelta(minutes=30)
    assert coord._recompute_pending is False

    # Nothing fires at today 07:30.
    await fire(env.hass, freezer, at(7, 30))
    await env.hass.async_block_till_done()
    assert env.music.calls == 1


async def test_test_music_ignored_during_ramp_alarm_gap(env, freezer) -> None:
    """#43: Test music pressed in the ramp→alarm IDLE gap is refused, so it
    can't occupy the music task and silence the real alarm."""
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT)

    # Ramp fires and settles; the occurrence stays open across the gap.
    await fire(env.hass, freezer, at(6, 45))
    assert coord.state == STATE_IDLE
    assert coord._cycle_active is True

    # Test music in the gap is rejected (IDLE, but a cycle is in flight).
    await coord.async_test_music()
    await env.hass.async_block_till_done()
    assert env.music.calls == 0
    assert coord.state == STATE_IDLE

    # The real alarm still plays music exactly once.
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 1


async def test_alarm_time_change_rearms_timers(env, freezer) -> None:
    freezer.move_to(at(5, 0))
    coord = await env.build(env.make_entry(), days=SAT)
    assert coord.next_fire == at(7, 0)

    # Push the alarm an hour later; the schedule must re-arm to 08:00.
    env.hass.states.async_set("time.test_alarm_time", "08:00:00")
    await env.hass.async_block_till_done()
    assert coord.next_fire == at(8, 0)

    # The old 07:00 timer is gone — nothing fires.
    await fire(env.hass, freezer, at(7, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 0

    # The new 08:00 timer fires.
    await fire(env.hass, freezer, at(8, 0))
    await env.hass.async_block_till_done()
    assert env.music.calls == 1
