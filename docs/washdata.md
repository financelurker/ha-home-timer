# Stations by WashData

[← Back to the overview](../README.md)

A washing machine, dryer or dishwasher that [WashData](https://github.com/3dg1luk43/ha_washdata) watches can be a Home Timer station. WashData recognises the program, the phase and the time left; Home Timer adds what WashData leaves to automations: the timer **rings until acknowledged**, counts the overtime and reminds, *Undo* after a stop – and the appliance shows on the same [station card](cards.md) as the hob and the moka pot.

![The washer on the station card: off with its last cycle, running with WashData's time left, program, phase and progress, and done](images/washdata-card.png)

## Setting it up

Install and set up WashData first. Then in the [panel](panel.md), add or open a station and set **Starts** to *By WashData*:

| Setting | |
|---|---|
| **WashData device** | the appliance as WashData knows it |
| **When the cycle is done** | **Ring until acknowledged** (like every station) or **Only show it** – no ringing, WashData notifies you; the station still shows the cycle, and its end is reported (`home_timer_finished`, then acknowledged with `by: quiet`) |

Below, the panel lists what it reads from WashData and whether it found it. WashData's entity ids depend on the device's name and the system language, so Home Timer does not go by them: it finds the device's entities in the entity registry by WashData's own keys. Renaming them changes nothing.

![A station by WashData in the panel: the device, ring until acknowledged, and the entities read](images/panel-washdata.png)

## What the station does

| WashData's state | The station |
|---|---|
| `running`, `ending` | a timer runs (counting up, like a power station that rings when done); `starting` is not a cycle yet, as for WashData itself |
| `paused`, `user_paused` | the timer goes on; the card shows *Paused* |
| `finished`, `clean`, `anti_wrinkle` | the cycle is done: it rings (or only shows it) |
| `interrupted`, `force_stopped` | the timer is cancelled (`reason: interrupted`), nothing rings |
| `off`, `idle`, `delay_wait` | nothing runs; a timer still running then (the end was missed, e.g. while the area was reloaded) is cancelled with `reason: power_off` |

A station by WashData has no presets, custom timer or pause – WashData decides. Its device has the timer, when it ends (WashData's estimate), *Ringing*, *Running*, *Stop*, how often it ran and its usual duration.

*Don't ring* on the card (or `home_timer.cancel`) stops the timer for this cycle only; the machine runs on, and the next cycle starts a new timer. *Undo* brings it back while the cycle goes on.

When Home Assistant restarts during a cycle, the timer goes on; a cycle that finished meanwhile rings when Home Timer sees it (with `late: true` if WashData already shows it when the area starts). A new cycle while the last end still rings replaces it.

## On the card

While it runs, the card shows WashData's time left big ("~1:12 h"), under it the program, the phase and the power, and what is left as a dashed, draining bar. WashData's estimate jumps back and forth, so the card steadies it:

- a lower value is taken as it is;
- that low end counts down with the clock (not while the machine is paused);
- when WashData says more, the card shows a range, "~3–15 min" – the bar dashed up to the low end, outlined up to WashData's value; close together (within 2 minutes or 10 %) it stays one number;
- when WashData stays higher for 10 minutes, the low end reaches 0, or WashData recognises another program, WashData's value counts again.

The station's sensor has both ends (`remaining_min`, `remaining_max` – WashData's own value, also when close); its end time is the later one. A pause does not count towards the 10 minutes. Where you drew the program's phases in WashData's phase editor (WashData passes them on with its program), their names stand under the bar, the current one in bold, past ones struck through – without drawn phases, the bar stands alone; before WashData has an estimate, there is no bar. Before WashData knows the program, the card counts up ("detecting program"); an unknown program shows the station's usual duration as a guess ("~1:40 h"). Off, it shows the last cycle: program, how long, when.

## For automations

The station's sensor (`sensor.<area>_<station>`) carries what WashData says – see [Reference](reference.md#station) – and the events are the usual ones: `home_timer_finished` has `trigger: washdata` and `program`.
