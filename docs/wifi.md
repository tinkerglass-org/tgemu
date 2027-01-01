# Wi-Fi

Two models. Neither is a measurement of your Wi-Fi.

| | Where | What goes through it |
|---|---|---|
| 2.4 GHz, 20 MHz | `chain/wires.py`, in a run | telemetry (UDP), a viewer of Screen Cast (TCP) |
| 5 GHz, 80 MHz | `chain/wifi5.py`, behind `apps/wifi_link.py` | PC Display: pictures there, head poses and reports back |

## Settings of a run

```sh
./tgemu run flight --set wifi_stalls=bad
./tgemu run flight --set 'wifi_stall_at=[60,600]'       # one stall of 600 ms, 60 s after the start
```

| Setting | |
|---|---|
| `wifi_signal`, `wifi_busy` | dBm; percent of the air that others take |
| `wifi_bursts` | `[a second, ms]`: interference. What is sent meanwhile is destroyed: UDP is lost after 7 tries |
| `wifi_stalls` | `calm`, `bad` or `[a minute, median ms, spread]`: the radio waits. What is sent meanwhile arrives afterwards, in order, all at once |
| `wifi_stall_at` | `[s, ms]`: one stall more |
| `wifi_seed` | another number, other stalls. The same number gives the same ones |

A stall holds up one way or both. A receiver that copes with loss may still take 0.3 s old telemetry for new: that is what stalls are for.

## Where the stalls come from

`bad` and `calm` are fitted to one home on one evening: 12 captures, 7 minutes of 1080p video at 100 pictures a second over a 5 GHz mesh. In
227 freezes over 25 ms there were 5 with a retransmission: Wi-Fi delayed and hardly lost anything. Use `bad` as an example of a bad evening.

A stall was read from the captures as a run of pictures more than 5 ms late, as long as its first picture was late. The model, read in the
same way (`tests/test_stalls.py`):

| `bad`, way to the goggles | p10 | p50 | p75 | p90 | p95 | p99 |
|---|---|---|---|---|---|---|
| length, ms: captures | 5 | 8 | 12 | 23 | 41 | 109 |
| length, ms: model | 5.5 | 11 | 19 | 34 | 48 | 86 |
| from one to the next, s: captures | 0.02 | 0.08 | | 0.60 | | 5.4 |
| from one to the next, s: model | 0.03 | 0.08 | | 0.68 | | 4.5 |

So the middle lengths are up to 60 % too long. Pictures come every 10 ms and miss most short stalls, so the numbers of `wifi_stalls` are not
those of the table: of the 1300 a minute in `bad`, such a stream sees 155 to 185 (captures: 167).

The way back is worse: about 10 % of the head poses come more than 20 ms late in `bad` (the bad captures: 10 to 22 %), at most 3 % in
`calm`. Good and bad minutes do not take turns by themselves: change `wifi_stalls` while a run goes.

## The 5 GHz channel

433 Mbit/s, one stream, up to 32 packets in one go, both ways and TCP's answers on the same air. It carries 299 Mbit/s when full; a real pair
at about -40 dBm got 240 to 310. No other signal was measured, so there is no setting for it. A picture of 29 KB arrives after 1.8 ms at the median; the
captures had about 3 ms, through a mesh with a second radio hop that is not modelled.

## PC Display through it

`tests/test_apps_pcdisplay_wifi.py` runs PC Display's bridge with a client behind this link; what the panel shows of it: [display.md](display.md). By hand, for a bridge that listens on 7000:

```sh
python -m apps.wifi_link --to 7000 --stalls bad                          # prints the port for the PC
python -m apps.wifi_link --to 7000 --stalls none --stall-at 2 --stall-ms 600
```

`apps/pcdisplay_client.mjs --limit=5` sends as a PC program does that lets at most 5 pictures be on their way; without it, all that were taken
during a stall are sent after it, and the goggles show old ones first. `--trace=FILE` has every picture and pose, `Trace` in
`apps/pcdisplay.py` reads it.

`apps/clips.py` makes the streams: a moving or a still screen, filled up to a constant bitrate as hardware encoders do, with several slices a
picture, with large keyframes. Every picture has its number and three known colours in it.

## The hotspot's neighbours

The goggles' `iw scan` finds the networks that `/dev/networks` names. `goggles/air.py` has three made-up places: none, one neighbour 40 MHz
wide, and 200 networks. TinkerGlass's own Network picks its channel from that: `python -m tests.test_apps_hotspot`. The pinned TinkerGlass
takes 64 KB of a scan only and misses most of the 200.

| | Goggles | Here |
|---|---|---|
| a network in the list, 2.4 GHz | 2.2 to 2.5 KB | 2.4 KB |
| a scan of all channels | 1.7 s, with the hotspot on 2.1 s | the same |
| of 2.4 GHz only | 0.58 to 0.66 s | 0.62 s |
| the same with the hotspot on | 0.68 to 0.76 s, finds nothing and reports no error | 0.7 s, the same |
| a device on the hotspot | gone from the first scan on, for the 15 s that it was watched | gone, until something plugs it in again |
| scans in a row | find more each time: 17, 23, 25 networks; of 2.4 GHz 5, 10, 14 | find the same |
| `network up hotspot`, `network down` | 1.0 to 1.2 s, 0.4 s | the same |

Whether a device comes back later by itself, and whether a scan of all channels cuts it off too, is not measured; here that one does.

`hostapd` is a stand-in too. It refuses a few settings that hostapd is known to refuse, a name or a password of a wrong length. That it takes
channels 1 to 13 in any country and no 5 GHz channel without one is assumed.

## Phones

`goggles/phones.py` is what a phone does once it is on the hotspot: DHCP with its own options, DNS, its probe for the internet, and the
sign-in page if another page answers. `python -m tests.test_apps_phones`.

| | |
|---|---|
| `iphone_back` | iOS 27 that comes back to a hotspot which it knows: recorded. It asks `netcts.cdn-apple.com`, not `captive.apple.com` |
| `iphone` | its first visit, not recorded. What it asks and the page that it expects are public; its agent is made up, but for the first word |
| `android` | Android 17, its first visit: recorded, from a build that asks another host for the same page. It opens the page when its user taps |

Android asks by HTTPS too. Where that fails and HTTP answers 204 that is "partial connectivity" to it: not modelled.

Without a gateway or DNS in the lease none of them asks, here: that is what TinkerGlass's documentation says of iOS. The pinned TinkerGlass's
page does not answer for `netcts.cdn-apple.com`, so `iphone_back` finds none.
