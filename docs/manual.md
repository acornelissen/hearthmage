# HearthMage user manual

HearthMage is a web app for controlling Farho Nexho NT / ELKAtherm electric
radiators from your phone or computer. It talks to your heating hub directly
over your home network, with no cloud account and nothing leaving the house
(unless you set a location for the outdoor temperature; see Settings).

This manual walks through everyday use. For installing and running the app, see
[setup and configuration](configuration.md) and [deployment](deployment.md).

Each screen is shown twice: the phone layout on the left and the desktop layout
on the right. The controls are identical; only the arrangement changes — on a
wider window the cards sit side by side and forms spread into columns.

## Contents

- [Opening the app](#opening-the-app)
- [Signing in](#signing-in)
- [The rooms screen](#the-rooms-screen)
- [Setting a target temperature](#setting-a-target-temperature)
- [Weekly schedules](#weekly-schedules)
- [Holiday mode](#holiday-mode)
- [Radiator settings](#radiator-settings)
- [Energy](#energy)
- [Temperature history](#temperature-history)
- [Settings](#settings)
- [Home Assistant](#home-assistant)
- [Troubleshooting](#troubleshooting)

## Opening the app

Open the app's address in a browser (for example `http://192.168.1.50:8080`, or
whatever address your install uses). On a phone you can add it to your home
screen so it opens like a normal app: use your browser's "Add to Home Screen"
option. It then runs full screen and remembers where it is.

## Signing in

If your install has a password set, you are asked for it once per device. Enter
the password and tap **Sign in**. Each device stays signed in until you sign
it out, or until it goes 90 days without being used. Changing the password
signs every device out.

After five wrong passwords from the same device or network address, each
further try has to wait, starting at one second and doubling up to 15 minutes.
The sign-in page tells you how long ("Too many wrong passwords. Try again in 2
minutes."); a try made during the wait is not checked and does not change the
wait. If many wrong passwords come in from different addresses, every sign-in
slows down the same way for a while, except from an address that has signed
in before (in the last 90 days, or that a signed-in device uses). Devices that are already
signed in keep working throughout. The count
resets when you sign in correctly, and when the app restarts.

If no password is set, the app opens straight to your rooms with no sign-in.
This is fine on a trusted home network; if you want a password, see
[Settings](#settings) and the [security notes](security.md).

<table>
<tr valign="top">
<td><img src="images/login.png" alt="The sign-in screen on a phone" width="240"></td>
<td><img src="images/desktop-login.png" alt="The sign-in screen on desktop" width="500"></td>
</tr>
</table>

## The rooms screen

This is the home screen. Each room (the hub calls them zones) is a card showing
its current temperature, a coloured bar, and a heating status.

<table>
<tr valign="top">
<td><img src="images/rooms.png" alt="The rooms screen on a phone" width="240"></td>
<td><img src="images/desktop-rooms.png" alt="The rooms screen on desktop, cards side by side" width="500"></td>
</tr>
</table>

Reading a card:

- **The big number** is the temperature the radiator senses right now.
- **The coloured bar** fills from the left as the room warms toward its target.
  The small marker on the bar is where the target sits.
- **Now / Target** spells out the current reading and the target in words.
- **The status pill** on the right shows what the radiator is doing:
  - **HEATING** — actively warming toward the target.
  - **COMFORT** — at or above the target, resting.
  - **OFF** — the radiator is switched off.
  - **NOT CONFIRMED** — you set a target but the radiator has not acknowledged
    it yet (it may be asleep). HearthMage keeps the target and keeps sending it
    until the radiator takes it; a note under the reading says so. If two hours
    pass without an answer it stops, shows the radiator's last known target
    again, and tells you the change was not delivered.
  - **NO ANSWER** — the radiator has not answered for more than ten minutes, for
    example because it is switched off at the wall. The card keeps showing its
    last reading and says how long it has been silent.
  - **OFF / NOT RESPONDING** — the radiator has not answered since HearthMage
    started, so there is no reading to show yet.

Readings refresh on their own every few seconds, so you can leave the screen
open and watch it update. The **Target** box follows the hub too: a change made
on the radiator's keypad, in the manufacturer's app or on another device shows
up there, and it reads **Off** while the room is off. A number you are still
typing is left alone until you send it.

The top bar has shortcuts to the [History](#temperature-history) (the chart
icon), [Energy](#energy) (the lightning icon), and [Settings](#settings) (the
gear icon) pages. Each room card also has **Schedule** and **Settings** links
for that specific room.

## Setting a target temperature

On a room card, use the **minus** and **plus** buttons to choose a target, then
tap **Set target**. Targets move in half-degree steps, so you can ask for 20.5
as easily as 20 or 21.

Tap **Off** to switch the radiator off. To turn it back on, pick a target and
tap **Set target** again. Targets run from 5 to 30 °C.

Your change is sent to the radiator over the network. The card updates
immediately to show the new target, and the status pill follows once the
radiator responds.

## Weekly schedules

A schedule sets different temperatures at different times of day, repeating every
week. Open it from a room card's **Schedule** link.

<table>
<tr valign="top">
<td><img src="images/schedule.png" alt="The weekly schedule on a phone" width="240"></td>
<td><img src="images/desktop-schedule.png" alt="The weekly schedule on desktop" width="500"></td>
</tr>
</table>

The list at the top shows each day of the week and whether it has a program. To
create or change one, use **New pattern**:

1. Set a temperature (`°C`) and a time frame with a **From** and **To** time.
2. Add more time frames with **+ Add time frame** if the day needs several
   (for example warm in the morning, cooler midday, warm again in the evening).
   Any time not covered by a frame falls back to the radiator's own low setting.
3. Under **Apply to**, tap the days this pattern should cover. You can select
   several at once.
4. Tap **Save & apply**.

The pattern is saved and pushed to the radiator. HearthMage then reads the
week back and shows **synced** only when the radiator holds what you saved. If
a radiator is asleep when you save, HearthMage keeps trying in the background:
after a minute at first, then less often (up to every 30 minutes) while the
radiator stays unreachable.

Once a room has a schedule, the **Schedule** panel at the top says whether the
room is running its weekly program or holding the manual target. **Activate**
runs the program; **Deactivate** goes back to the target you set by hand.

HearthMage also checks once an hour that each radiator's program is still on
or off the way you set it here. If something else changed it (the
manufacturer's app, for example), HearthMage switches it back. The check is
skipped while a holiday is set. If a radiator still won't keep it after three
tries in a day, the schedule page says so, and HearthMage tries again the next
day or as soon as you change that schedule.

**On the radiator.** A schedule set in the manufacturer's app does not show
here on its own, so a day can read "Not programmed" while the radiator runs
one. Tap **Load from radiator** to see the week the radiator holds now. If it
differs from the one saved here, choose **Replace saved schedule** to adopt it
or **Keep mine** to leave things as they are; nothing changes until you choose.
Once you set or load a schedule here, HearthMage owns it and is the source of
truth. Keep a backup (see [Settings](#settings)) so you never lose your
patterns.

## Holiday mode

At the bottom of the schedule screen, **Holiday** keeps a room low until the
day you are back.

- Set the **Back on** date and the **At** time, choose what happens then (**Go
  back to the weekly schedule** or **Heat to** a temperature), and tap
  **Start holiday**.
- The hold is set on the hub itself, so it keeps working even if HearthMage or
  the computer running it is switched off.
- To end it early, come back and cancel the holiday; the room returns to its
  previous target.

## Radiator settings

Each room card's **Settings** link opens per-radiator options. These change the
radiator hardware itself, so you rarely need them.

<table>
<tr valign="top">
<td><img src="images/radiator-settings.png" alt="Per-radiator settings on a phone" width="240"></td>
<td><img src="images/desktop-config.png" alt="Per-radiator settings on desktop" width="500"></td>
</tr>
</table>

- **Lock the keypad on the radiator** — stops the buttons on the radiator from
  changing anything, useful in a rental or a child's room.
- **Open-window detection** — the radiator pauses heating when it senses a
  sudden temperature drop, such as a window being opened.
- **Anti-ice temperature** — frost protection: if the room drops below this,
  the radiator heats to it even when it is off or set lower. The range is 0–17
  and the default is 7.
- **Sensor offset** — corrects the radiator's own thermometer, from −9.9 to
  +9.9 °C. Only adjust this if the room reading is consistently wrong compared
  to a thermometer you trust.

Tap **Save to radiator** to apply. Only the settings you changed are sent. If a
setting could not be read from the radiator it is shown greyed out with a note
and is left untouched; reload the page to try reading it again.

## Energy

The **Energy** page (lightning icon in the top bar) estimates how much
electricity each room's heating has used. These radiators have not answered
energy readings so far, so the figures are estimates worked out from each
room's temperature history, not meter readings.

<table>
<tr valign="top">
<td><img src="images/energy.png" alt="The energy page on a phone" width="240"></td>
<td><img src="images/desktop-energy.png" alt="The energy page on desktop" width="500"></td>
</tr>
</table>

- **Whole home** sums today and the last seven days across the radiators that
  report energy use. With none reporting, it says so and **Estimate from
  heating time** gives the totals instead.
- Each room shows **Heating time (estimate)**: hours today and over seven
  days, with **Daily** and **Monthly** bars. With the room's radiator power
  set, the figures are also given in kWh.
- If you set a unit price (below), each figure also shows an estimated cost in
  brackets.

Two settings at the bottom of the page feed the estimates:

- **Radiator power** — the rated power of each room's radiators in watts, from
  the radiator's label (add them up if a room has several). Tap **Save power**.
  A room left blank is left out of the kWh and cost figures.
- **Unit price** — your electricity price per kWh. Tap **Save price**.

The heating time comes from each room's temperature history. Once HearthMage
has learned how a room warms and
cools, the estimate is the time at full power needed to warm the room and hold
its target; until then it is the time the room was below its target, holding it
included. Each room says
which. **Ways to save** lists what the history suggests for that room, such as
what one degree lower would save, how long the room takes to warm up, or a room
that never reaches its target. The warm-up time is from the room's coldest
unheated level of the week, so the room is warm in time on a cold morning; a
room that can barely reach its target on the coldest nights is told so
instead of being given a time.
Advice marked **Approximate** comes from a rough fit of the room so far; treat
its figures as a guide. If some hours in the last seven days had missing
readings (a radiator out of radio range, or the app or hub off), the room says
how many: its seven-day figure may then be low.

**When a room is in use.** Each room on the Energy page links to a page where
you say when the room is normally in use (the schedule page links there too): up to six times a day, entered like
a schedule and applied to the days you tick. For use past midnight, end the
day at 00:00 and start the next day at 00:00. With that entered, Ways to save
gets specific to your week:

- **Heated while empty**: how many hours of last week's heating came outside
  those times (and what that cost, if the radiator power is set). The warm-up
  before each use is allowed for and not counted.
- **Cold when its use begins**: the room was more than 1 C under its target
  when you started using it, on three or more days.
- **The schedule heats an empty room**: for a room running its weekly program,
  the time frames that fall outside use and its warm-up, by day and time. A
  time frame set more than a degree below the room's usual in-use temperature
  counts as a setback, not as heating.
- **In use with no heating scheduled**: times in use that no time frame covers.

This is advice only. It never changes a schedule or a target. The times are
kept only by HearthMage, in a private file, and are left out of backup
exports, because they say when the house is empty.

A radiator that does report its own energy use shows **Daily (kWh)** and
**Monthly (kWh)** bars from those readings instead. They update in the
background as the radiator wakes up, so a figure may lag and then catch up.

## Temperature history

The **History** page (chart icon in the top bar) draws each room's temperature
over time, so you can see how it has tracked through the day and the month.

<table>
<tr valign="top">
<td><img src="images/history.png" alt="The history page on a phone" width="240"></td>
<td><img src="images/desktop-history.png" alt="The history page on desktop" width="500"></td>
</tr>
</table>

Each room has two charts: **Last 24 hours**, and **Last 30 days** as a daily
average with the day's low to high shaded. The solid line is the room, the
dashed line is the target, and the dotted line is the outdoor temperature when
a location is set (see [Settings](#settings)). History builds up while the app
runs, so a fresh install shows "Not enough readings yet" until the app has been
watching for a while. Readings are kept for 30 days.

**Heating nobody asked for** lists the times in the last 30 days when a room
warmed quickly while its target was well below the room temperature. Expand
**Controller replies** for a rise to see what the radiator reported.
HearthMage reads the full status and holiday replies when it detects a rise
and when it closes the event. Closure happens when the target calls for heat
again or more than 15 minutes pass without a new peak. Each reply has its own
receipt time. A missed reply leaves the other available. Older events may have
only a status reading. RH[14] is the raw holiday field at index 14, counting
from zero. Its meaning is unknown. A temperature rise alone cannot confirm
electricity use.

## Settings

The **Settings** page (gear icon) is where you connect to the hub, name rooms,
set up Home Assistant, and manage backups.

<table>
<tr valign="top">
<td><img src="images/settings.png" alt="The settings page on a phone" width="240"></td>
<td><img src="images/desktop-settings.png" alt="The settings page on desktop with two-column fields" width="500"></td>
</tr>
</table>

**Hub connection.** HearthMage can scan your network and offer any hub it finds
("Found 1 hub on your network") — tap **Use this hub**. Or enter the hub's IP
address by hand and tap **Save hub**. The hub answers on UDP port 6653; find its
address in your router's device list, and reserve a fixed address for it so it
doesn't change.

**Room names.** Give each zone a name you'll recognise, like "Living Room", and
tap **Save names**. Leave a name blank to reset it to "Zone N".

**Home Assistant (MQTT).** Connects HearthMage to Home Assistant so your
radiators appear there as thermostats. See [Home Assistant](#home-assistant)
below. If you leave the broker host blank, the bridge stays off.

**Outdoor temperature** (optional). Enter your latitude and longitude and tap
**Save location** to have HearthMage fetch the outdoor temperature once an hour
from api.open-meteo.com over HTTPS. Only the location, rounded to about 10 km,
is sent. It sharpens the heating estimates and adds an outdoor line to the
History charts. A decimal comma works too ("52,1"). The section shows when
the outdoor temperature was last checked, or why the last check failed. Clear
both fields and save to stop; HearthMage then sends nothing outside your
network.

**Manufacturer cloud.** Shows whether the hub is sending data to the
manufacturer's server, which their app can use to reach the hub from outside
your home. HearthMage works without it; tap **Turn off** to stop it, or
**Turn on** to allow it again.

**Backup & restore.** Your settings and schedules are kept by HearthMage, so keep a copy.
Tap **Export backup** to download a file with your settings and schedules.
To restore, choose a backup file and tap **Restore**. HearthMage also snapshots
every change automatically, and a restore snapshots the current state first, so
it can be undone. (Exports never include your passwords or your outdoor
location; those stay on the server. A restore keeps the location already set
there, unless the file is an older export that still carries one.)

**Signed-in devices** (only when a password is set). Lists every browser that
is signed in: its name (like "Firefox on macOS"), its approximate network
address, when it was last seen, and when it signed in. Your current browser is
marked **This device** and has **Sign out this device**. Every other device has
its own **Sign out** button, and **Sign out all other devices** signs out
everything except the browser you are using; a lost phone, for example. The
page confirms with "Signed out that device." A device that goes 90 days
without being used is signed out on its own.

## Home Assistant

HearthMage can publish every room to Home Assistant over MQTT, where each
appears as a climate (thermostat) entity you can control and automate. All
commands still flow through HearthMage, so the hub keeps a single owner and
nothing else talks to it directly.

To set it up, you need an MQTT broker that Home Assistant uses (the Mosquitto
add-on is the usual choice). Then, on the [Settings](#settings) page, fill in the
**Home Assistant (MQTT)** section:

- **Broker host** and **Port** — where your MQTT broker runs (port 1883 is
  typical).
- **Username** and **Password** — if your broker requires them. The password is
  write-only: HearthMage stores it but never shows it back. Leave it blank to
  keep the current one; use the clear option to remove it.
- **Base topic** — leave as `hearthmage` unless you have a reason to change it.

Tap **Save MQTT**. The rooms appear in Home Assistant automatically. To turn the
bridge off, use **Disable MQTT**.

If the app has no password set, this section shows a warning: anyone on your
network can change these broker settings. Set a password first if that matters
to you.

## Troubleshooting

**The page says "Unknown host".** The app only answers to its IP address,
`localhost`, a one-word name like `nas`, or a name ending in `.local`, `.lan`,
`.home.arpa` or `.internal`. To use another name (such as a Tailscale MagicDNS
name), add it to `HEARTHMAGE_ALLOWED_HOSTS`; see the [security notes](security.md).

**A room shows a stale or old reading.** The radiator may be briefly unreachable
over RF. HearthMage keeps the last known value and retries; it usually recovers
on its own. A hub-wide problem shows a banner at the top of the rooms screen.

**Discovery doesn't find the hub.** Enter the hub's IP address by hand in
Settings. Make sure the device running HearthMage is on the same network as the
hub, and reserve a fixed address for the hub in your router.

**The Energy page says no radiator has reported energy use.** These radiators
have not answered energy readings so far. Set each room's **Radiator power** on
the Energy page and use the heating-time estimates instead.

**A schedule day shows "Not programmed" after I set it.** If you just saved it,
it may still be pushing to a sleeping radiator. If it persists, re-open the
schedule and save again. A schedule set from the manufacturer's app shows only
after you tap **Load from radiator** on the schedule page.

**I lost my schedules.** Restore from a backup on the Settings page. Export a
fresh backup whenever you change your patterns so you always have a recent copy.
