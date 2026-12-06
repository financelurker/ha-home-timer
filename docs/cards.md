# Dashboard cards

[← Back to the overview](../README.md)

Home Timer brings two cards for dashboards: one per **station** and one per **area**. They come with the integration – no resource to add, no extra download: after installing (or updating) Home Timer and reloading the browser, they are in the card picker as *Home Timer station* and *Home Timer area*.

![A dashboard with Home Timer's cards: Hob 1 running, Hob 2 paused, the kettle ringing, the moka pot brewing and the kitchen's own timers](images/cards.png)

The cards only show the entities' state and use Home Timer's actions, so they work for every user, not only admins. Without them, [plain tile cards](timers.md#starting-timers-from-a-dashboard) still work.

## Station card

```yaml
type: custom:home-timer-station-card
entity: sensor.kitchen_hob_1
```

One card shows what the station does and offers what fits right now – one grid of equal buttons, two per row:

| State | Shows | Buttons |
|---|---|---|
| Ready | – | the station's presets, two per row (with more than six: the first five and *More*); below them **Custom timer**, full width |
| Running | the time left, big; the timer's name and when it ends; a bar of what is left, draining like a kitchen timer | *Pause*, *Stop*, *+1 min*, *+5 min* |
| Paused | the time left, dimmed | *Resume*, *Stop*, *+1 min*, *+5 min* |
| Ringing | the whole card red, the overtime (from an hour on "+1 h 05") | *Stop*, *+1 min · ring again later* (then the card says *Snoozed*) |

**Custom timer** opens a time in the card: start at 0:00, add with *+1*, *+5*, *+10 min*, take away with *−1 min*, or tap the time and type the minutes (*25*, *90*), then *Start*. *Cancel* closes it, and so does doing nothing for 30 seconds. *Start* at 0:00 only asks for a time. When the station starts ringing, or a power station starts by itself, it closes.

![Custom timer: 7 minutes composed, Cancel and Start](images/cards-compose.png)

**Undo.** After *Stop* – also while it rings – and when a new start replaced the station's timer, the card offers *Undo* for a few seconds. It brings the timer back as it was ([`home_timer.restore`](automations.md#actions)): a running one goes on with the time it had left, its preset's switch turns on again, a stopped ringing one rings again. *Undo* shows only on the screen where you tapped.

### Power stations

A [power station](power.md) that rings when its appliance is done shows one estimate instead of a countdown – "~4 min", from its usual duration – with the time it has been running and the power; its bar is dashed, as every estimate. *Don't ring* stops the timer for this run only; the appliance runs on (with *Undo*). While the station is still learning – fewer than 3 runs marked – *It's done* marks the real end of the run going on (the station's *Done now* button), and the card says how many runs are marked. Switched off, the card shows its last run.

A power station that starts a preset when switched on works like a station by hand. A station that [follows WashData](washdata.md#on-the-card) shows WashData's time left – steadied, as a range while WashData jumps – with program, phase and power, a dashed bar of what is left and the program's phases under it.

## Area card

```yaml
type: custom:home-timer-area-card
entity: sensor.kitchen_home_timer_timers
```

The area's timers **without a station** – a station's timer is on its own card. Ringing ones first, then by the time left, paused ones last. Tap a timer to get its buttons (the same as on the station card) under it; a single timer, or a single ringing one, has them open already. When two or more ring, *Stop all* stops them together; tap one to stop or snooze only that one.

Below: the area's quick timers – a running one shows its time and opens its buttons instead of starting again – and, full width, **Custom timer**, which adds a timer (nothing is replaced in an area).

## Options

| Option | Cards | Description |
|---|---|---|
| `entity` | both | the station's sensor (`sensor.<area>_<station>`), or the area's *Timers* sensor |
| `device` | both | instead of `entity`: the station's device, or the area's *Home Timer* device |
| `name` | both | a name of your own (default: the station's, or the area's) |
| `sound` | both | `true`: the card beeps while something rings, on this screen. Browsers allow sound only after the page was touched once, so after a reload the card is silent until someone taps it; kiosk browsers can lift this. For the whole house, use [automations](automations.md). |

On a phone, when two cards stand side by side, *Pause* and *Stop* show only their icon. Without a connection to Home Assistant, a card shows the last known state greyed out.

![The cards on a phone](images/cards-phone.png)

## With Overview Plus

In [Overview Plus](https://github.com/financelurker/ha-overview-plus), a card rule for devices puts one card in place of each station's tiles:

```yaml
strategy:
  type: custom:overview-plus
  card_rules:
    - scope: device
      match: { integration: home_timer }
      card:
        type: custom:home-timer-station-card
        device: $device
```

The area's *Home Timer* device matches too: with `device:`, the station card shows the area card for it.
