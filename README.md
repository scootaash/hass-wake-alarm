<img src="custom_components/wake_alarm/brand/icon.png" alt="Wake Alarm" width="64" align="right" />

# hass-wake-alarm

Sunrise wake-up alarms for Home Assistant. Lights ramp up before alarm
time, music fades in at alarm time. Multi-instance, multi-room, custom
Lovelace card included.

**Tested with:** Philips Hue lights, Sonos speakers, and the iOS
Companion app. Not tested on Android or with other light / media-player
integrations — should work everywhere HA supports the underlying
`light.turn_on` and `media_player.play_media` services, but YMMV.

## Install

1. HACS → ⋮ → Custom repositories → add `https://github.com/scootaash/hass-wake-alarm` with category **Integration**.
2. HACS → Wake Alarm → Download.
3. Restart Home Assistant.
4. Settings → Devices & Services → Add Integration → search "Wake Alarm".
5. Set up the instance with the wizard. Lights and media players are both optional — pick at least one. Add a notification target, a presence/condition gate, or before/after scripts if desired.
6. Add the card and select a playlist. Adjust other settings if desired

Lights and media players are independent: configure **only lights** for a
silent sunrise alarm, or **only media players** for a music-only alarm.
At least one of the two is required. With no media player, the alarm runs
the light ramp and sends the standard notification at alarm time (the
"speaker unavailable" / "no media" urgent notices are suppressed), then
settles — snooze and auto-dismiss are music-only and aren't armed.

The card ships **inside the integration** and registers itself as a
Lovelace resource at `/wake_alarm/wake-alarm-card.js`. There's no
separate HACS Dashboard install or manual `Settings → Dashboards →
Resources` step. Dashboards already open when you add your first alarm
need one refresh before the card appears.

If you keep Lovelace resources in YAML, the integration can't add
itself; add it to your `resources:` (bump `?v=` when you update, so
browsers fetch the new card):

```yaml
- url: /wake_alarm/wake-alarm-card.js?v=0.6.0
  type: module
```



## Default card

```yaml
type: custom:wake-alarm-card
entity: switch.my_alarm_enabled
```

Pass any wake_alarm enabled-switch as `entity` and the card derives
every related entity from the same config entry.

## Alarm Card options
<img width="655" height="561" alt="image" src="https://github.com/user-attachments/assets/4f0224a6-de5a-4801-aee0-00f3b178eaa4" />

The card shows a large off/on button, a time select with rocker switches to select the time and days of the week switches to control which days the alarm will sound. 

<img width="485" height="1036" alt="image" src="https://github.com/user-attachments/assets/4d2977df-3574-45c2-b328-6b4b7845b8d3" />

Clicking the cog takes you to the setup page to adjust:
1. Settings for the alarm logic
2. Run test patterns
3. Select a media source
4. Shows targets set in setup wizard

## How it works

Every example below uses `my_alarm` as the slug — replace with whatever
slug HA derived from your alarm's name.

### Standard cycle

1. **Schedule.** The integration computes the next fire time from
   `time.my_alarm_alarm_time` and whichever day toggles are on, then
   arms **two independent one-shot timers**: one for the light ramp at
   `alarm_time − length_min`, and one for the music at `alarm_time`. No
   minute-by-minute polling. Crucially, the music timer stands on its
   own — if anything goes wrong with the lights, the alarm still sounds.
2. **Ramp start** (`alarm_time − length_min`). State goes to `ramping`.
   The configured lights turn on at 1% brightness / `start_kelvin` and
   step linearly up to `max_brightness_pct` / `target_kelvin` over
   `length_min × steps_per_min` steps (default 20 steps/min). If you
   change a light yourself mid-ramp, the ramp stops and leaves it as you
   set it (see below).
3. **Music start** (`alarm_time`). State goes to `playing`. For a
   single speaker the integration first takes it out of any speaker
   group (Sonos and other players that support grouping), so the alarm
   only plays in that room. It then sets volume to 0, shuffles,
   `play_media`'s the selected favourite or playlist, skips a random
   1–4 tracks, then fades volume from 0 to the configured target across
   `music_fade_sec`. For multiple Sonos speakers the same sequence runs
   synchronously across a group of just the configured speakers, with
   all the join / shuffle / settle-delay quirks Sonos requires. Either
   way, your earlier speaker grouping isn't restored after the alarm.
4. **Random track-skip.** After the queue starts, the music sequence
   skips 1–4 tracks forward so each alarm and each snooze begins on a
   different track from the favourite, not always track 1.
5. **End.** Music plays until you dismiss, snooze, or the auto-dismiss
   timer fires (if `auto_dismiss_min` is configured > 0). Stopping the
   music on the speaker itself (Sonos app, voice, the speaker's button)
   also counts as a dismiss once nothing has played for a minute; the
   brief pause between tracks doesn't. The schedule
   rolls forward to the following enabled day the moment the alarm
   fires, so `sensor.my_alarm_next_alarm` always points at the next one.

**Restart catch-up.** If Home Assistant is down at `alarm_time` but
comes back within 15 minutes, the alarm fires immediately on startup so
you're still woken (music only — the light ramp isn't replayed). Beyond
that window the schedule just rolls forward.

**Changing the lights yourself.** If you change one of the alarm's lights
while the ramp is running, the ramp stops for that morning and leaves the
lights as you set them. That covers turning a light off, brightening or
dimming it, or changing its colour temperature, from a wall switch or
remote, the Home Assistant app or dashboard, a voice assistant, or another
automation. It works for light groups too: one bulb turned up lifts the
group's average enough to count. Small differences from the ramp's own
steps (bulbs rounding brightness, or stopping at their warmest white)
don't count. Only the ramp stops: the music still plays at the alarm time,
and the next alarm ramps as normal.

**Lights already on when the ramp starts.** They're never dimmed. A light
left on low stays as it is until the ramp reaches its brightness, then ramps
with the rest; one already at `max_brightness_pct` or above is left alone.
The other lights ramp as normal either way.

**Bulbs that skip brightness or colour changes.** Some bulbs (IKEA's are the
best-known) can drop one of the two when brightness and colour temperature
arrive in the same command. If yours fade unevenly or stay at one colour,
turn on **Separate brightness and colour** on the alarm's device page. Each
step then sends brightness first and colour temperature a second later.
**Brightness to colour delay** changes that gap, up to half the time between
steps. It doubles the number of commands, so on a busy Zigbee network lower
**Steps per minute** too.

### Presence

Set the optional **Presence** entity in the integration's setup wizard
(or via Configure later) to gate the cycle on someone being home.
Presence is checked twice, independently: at ramp start for the lights,
and again at `alarm_time` for the music. So if you're out when the ramp
would begin but back home by the alarm time, the music still wakes you
— and if you leave in between, the lights may ramp but no music plays.
No notification is sent when a phase is skipped. Useful for "alarm only
if I'm in the house" — leave it blank to skip the check entirely.

### Condition sensor

Set the optional **Condition sensor** (any `binary_sensor`, or a toggle
helper: `input_boolean`) to gate the cycle on an on/off state — for example a bed sensor (only sound the alarm
when you're actually in bed) or Home Assistant's built-in **Workday**
sensor (skip bank holidays and non-working days automatically). It works
exactly like presence: checked twice, at ramp start and again at
`alarm_time`, and must be `on` for that phase to run. When both a presence
entity and a condition sensor are set they are **ANDed** — both have to
pass. Leave it blank to skip the check.

To gate on more than one sensor (say, a bed sensor *and* the Workday
sensor), combine them in a **binary sensor group** and pick the group as
the condition sensor. In the UI: **Settings → Devices & services →
Helpers → Create helper → Group → Binary sensor group**, add both sensors
and turn on **All entities**, so the group is only `on` when every member
is. Or in YAML:

```yaml
binary_sensor:
  - platform: group
    name: In bed on a workday
    unique_id: in_bed_on_a_workday
    all: true
    entities:
      - binary_sensor.bed_occupancy
      - binary_sensor.workday_sensor
```

A sensor that is `unavailable` or `unknown` doesn't count as `on`, and
with **All entities** on, one offline member leaves the whole group
`unknown`. Either way that phase is skipped, so if your bed sensor runs
on batteries, a flat one means no alarm.

The gate has to be `on` for the alarm to run. For a switch that means the
opposite, such as a **Vacation** toggle that is `on` when you *don't* want
waking, make an inverted copy with a template helper and pick that instead:
**Settings → Devices & services → Helpers → Create helper → Template →
Template a binary sensor**, name it (say) *Not on vacation*, and set the
state template to:

```jinja
{{ is_state('input_boolean.vacation', 'off') }}
```

The same template approach covers any other combination the group helper
can't express.

### Run a script before / at / after

Three optional **script** hooks let you run your own automation around the
alarm without baking it into the integration — a TTS greeting, a coffee
machine, blinds, etc.

- **Before** runs when the wake-up sequence *begins* — at the ramp start,
  i.e. `Length` minutes before `alarm_time`. That start point is the same
  even for a music-only alarm (there are no lights to ramp, but the sequence
  still begins then). It does not run if the alarm is gated off by
  presence/condition.
- **At alarm** runs *exactly at* `alarm_time` — the moment the music starts
  (or, for a lights-only alarm, when the alarm fires). This is the hook for
  "do X the instant the alarm goes off". Skipped if the alarm is gated off by
  presence/condition.
- **After** runs when the cycle ends: a dismiss, an auto-dismiss, or the
  music being stopped on the speaker (a lights-only alarm runs it at
  `alarm_time`). It does **not** run on snooze.

All three fire non-blocking, so a slow or failing script can never delay the
wake-up, and each receives the instance `slug` and `name` as script
variables for context.

### Snooze and Dismiss

Both actions are available on the card's main view, in the mobile
notification action buttons, and via the `wake_alarm.snooze` /
`wake_alarm.dismiss` services. They render on the main view only while
`binary_sensor.my_alarm_active` is `on`.

- **Snooze.** Pauses music on the active player or group, cancels the
  ramp/music tasks, transitions to `snoozing`, and arms a timer for
  `snooze_min` minutes. When it fires, the music sequence re-runs
  (skipping the Sonos group-join preamble since the group is already
  formed) and a different random track plays. Lights are left alone.
  The mode tile shows a `Music in M:SS` countdown during the snooze.
- **Dismiss.** Stops music on every configured player, breaks up the
  group the alarm formed (multiple speakers), cancels every pending
  timer (ramp, snooze, auto-dismiss, scheduled music start), drops to
  `idle`, and reschedules the next fire. Lights stay where they are — useful if they've ramped up and
  you don't want them yanked back to off.

`button.my_alarm_cancel_ramp` (also surfaced on the main view during
ramping) stops the light ramp without dismissing the alarm — music
will still play at `alarm_time`.

### Notifications

Mobile notifications are optional but designed so you can snooze or
dismiss from the lock screen.

**Standard notification** fires once at `alarm_time` when music starts,
to `notify_target_standard`. Title is the instance name + "Alarm"; the
body is short and includes two action buttons (Snooze, Dismiss) that
call back into the `wake_alarm.*` services with the right entity
encoded so multi-instance setups don't collide. On iOS this delivers
with `interruption-level: active`; on Android it uses the
`wake_alarm_standard` channel at default importance, so you can
customise the channel's sound separately from your other HA
notifications.

**Urgent notification** is the fallback when `notify_target_urgent` is
configured AND the music can't actually start at `alarm_time`. Two
cases:

- One of the configured media players is `unavailable` (powered off,
  network issue): "Lights are on but {player} couldn't play. Wake up."
- No media has been picked yet via the card: "Lights are on but no
  media is configured. Open the alarm card to pick what to play."

iOS gets `push.sound.critical: 1` plus `interruption-level: critical`,
which bypasses Do Not Disturb and silent mode and rings at full volume
even on a muted phone. Android uses the separate `wake_alarm_urgent`
channel at HIGH importance so you can assign it a louder / more
alarming sound than the standard channel. Both notifications carry the
same Snooze + Dismiss action buttons.

> **Revealing the buttons on iOS:** the Snooze / Dismiss buttons aren't
> shown inline — long-press (or pull down) the notification to expand it.

**Tap to open the card.** Set `notify_tap_path` (optional, in the wizard /
options) to a dashboard path — e.g. `lovelace/0` or `wake-alarm` — and tapping
the notification body opens that dashboard. A bare path gets a leading slash
automatically; an explicit `homeassistant://navigate/...` deep link or a full
URL is used as-is. Leave it blank to do nothing on tap. Sent as `url` (iOS) and
`clickAction` (Android) so one value works on either companion app.

Two **Test** buttons in the card's settings (Test standard
notification, Test urgent notification) fire each path on demand so
you can verify the sound and interruption-level on your actual device
before relying on it for a real alarm.

## Building your own dashboard

Every example below assumes you named your alarm **My Alarm** at setup,
which gives a slug of `my_alarm`. Replace `my_alarm` with whatever slug
HA derived from your instance name.

Each alarm instance creates a fixed set of entities all of which can be
used in any standard HA card (entities, gauges, buttons, conditional
cards, automations…).

### Switches

- `switch.my_alarm_enabled` — master enable; toggle to arm/disarm
- `switch.my_alarm_d1_mon` … `switch.my_alarm_d7_sun` — day-of-week toggles
  (the `dN_` prefix gives calendar order in HA's device card)
- `switch.my_alarm_separate_light_commands` — send brightness and colour
  temperature separately during the ramp (default off)

### Time + numbers (all writable via UI)

- `time.my_alarm_alarm_time`
- `number.my_alarm_length_min` (1–120)
- `number.my_alarm_start_kelvin` (1500–6500)
- `number.my_alarm_target_kelvin` (1500–6500)
- `number.my_alarm_max_brightness_pct` (1–100)
- `number.my_alarm_volume` (0.0–1.0)
- `number.my_alarm_snooze_min` (1–30)
- `number.my_alarm_steps_per_min` (5–60)
- `number.my_alarm_light_command_delay_ms` (100–5000, used with separate
  light commands)
- `number.my_alarm_music_fade_sec` (0–300)
- `number.my_alarm_auto_dismiss_min` (0–120, 0 disables)

### Action buttons

Press via `button.press` service or tap in the UI:

- `button.my_alarm_test_light_ramp`
- `button.my_alarm_test_music`
- `button.my_alarm_test_standard_notification`
- `button.my_alarm_test_urgent_notification`
- `button.my_alarm_cancel_ramp`
- `button.my_alarm_dismiss`
- `button.my_alarm_snooze`

### Status

- `sensor.my_alarm_next_alarm` — timestamp of the next scheduled fire.
  Attributes: `light_entities`, `media_player_entities`, `person_entity`,
  `condition_entity`.
- `sensor.my_alarm_state` — enum: `idle` / `ramping` / `playing` / `snoozing`.
  When `snoozing`, attribute `snooze_until` is the ISO timestamp the
  music will resume.
- `sensor.my_alarm_media_selection` — friendly title of the picked media,
  or `none`. Attributes: `media_content_id`, `media_content_type`,
  `thumbnail`.
- `binary_sensor.my_alarm_active` — on whenever a sequence is running
  (any state other than `idle`).

### Services

- `wake_alarm.snooze` (target = any wake_alarm entity)
- `wake_alarm.dismiss`
- `wake_alarm.cancel_ramp`
- `wake_alarm.test_light_ramp`
- `wake_alarm.test_music`
- `wake_alarm.test_standard_notification`
- `wake_alarm.test_urgent_notification`
- `wake_alarm.set_media` — persists the picked media for an alarm; called
  by the card after the user picks via the media browser. Fields:
  `media_content_id`, `media_content_type`, `title`, `thumbnail`.

### Example automation

Auto-dismiss the alarm if you leave home while it's still running
(useful if you snoozed and walked out):

```yaml
alias: "Wake Alarm: dismiss if I leave home while it's running"
trigger:
  - platform: state
    entity_id: person.me
    to: not_home
condition:
  - condition: state
    entity_id: binary_sensor.my_alarm_active
    state: "on"
action:
  - service: wake_alarm.dismiss
    target:
      entity_id: switch.my_alarm_enabled
```
