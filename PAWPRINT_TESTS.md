# PawPrint and bridge test harness

Five tests answer the open hardware questions without contacting the manufacturer and without adding anything to the buttons. Rules for every test:

- **Nothing is worn**, ever. The PiShock test uses vibration only, with the shocker on a table.
- **Nothing is connected to any button.** The PawPrints are used as shipped, with their built-in controls only:
  - press/release events
  - raw sensor frames
  - the shoulder lights
  - the battery report

  The external voltage input (the USB-C CC1 pin) isn't used: there's no tick box and no test plug.
- **Results come only from the CSV log.** Every command, notification, segment boundary, tally and answer you give is written to the log, so any run can be re-analysed later.
- **A fallback stays in force until its test passes.** Fail, inconclusive and skipped all leave it in place.

## Running it

The harness runs from source (Python 3.11–3.13), not from the `.exe`:

```
pip install -r requirements.txt
python -m pishock_bridge.pawprint_harness assign      # scan, then assign B1..B6 (each lights green to confirm)
python -m pishock_bridge.pawprint_harness run next    # the next test not yet passed
python -m pishock_bridge.pawprint_harness run all     # everything still open, in order
python -m pishock_bridge.pawprint_harness status      # results and the fallbacks still in force
python -m pishock_bridge.pawprint_harness analyse k k-20261215-221712.csv   # re-analyse a log (a file name from the logs folder is enough)
```

- **Skipping:** type `skip` at any prompt; the test's fallback stays.
- **Dry runs:** `--minutes` shortens the quiet phase of `ping` and the length of `j`.
- **Close the bridge app during every harness test.** The bridge connects to paired PawPrints and controllers itself, and each device accepts only one Bluetooth connection at a time.

Files live next to `settings.json`, in `pawprint_tests\`: `status.json` (results), `buttons.json` (B1–B6 addresses) and `logs\<test>-<date>.csv`.

## The tests, in order

| # | Test | Needs | Time | What it decides | Fallback until it passes |
|---|---|---|---|---|---|
| 1 | **k** Press/release timing | B2 | 10 min | Timing-based grading and the audit pulse | Audits run without the pulse; a short count is graded fragmented, never contradiction |
| 2 | **ping** Built-in heartbeat | B1, B2 | 10 min | Pinging B1 and B2 as the link heartbeat | B1 and B2 aren't pinged; link loss is detected only from disconnect events and missed check-ins |
| 3 | **stop** PiShock STOP | Shocker, not worn | 3 min | How late a stop may land; whether a 300 ms pulse is honoured | A stop may land one pulse late; the session pulse is 1000 ms |
| 4 | **crash** Bridge crash | Opossum / Coyote 3.0 / Coyote 2.0, nothing worn | 5 min | Which controllers may be used in sessions | A controller that keeps running is excluded |
| 5 | **j** Battery scale | All buttons, charged | 2 h | The 50 % low-battery threshold | Start fully charged; low-battery stop on connection loss only |

### How the heartbeat works

The protocol says a button answers every 0x50 command with a 0x51 battery report. A ping therefore re-sends the button's *current* mode and waits for that reply. This proves the link to that exact button is alive, including the stop button, without changing its mode.

In a session, the console pings B1 and B2 every 2 seconds with a 1.5-second timeout, skipping a button while it is held. Two missed replies in a row put the console in the stopped state.

The `ping` test checks two things:
- **Every ping is answered:** at least 200 pings, with nothing missed.
- **Pinging never disturbs a press:** no press is lost or duplicated, and no release goes missing. The pings run every 0.5 s while you press, to provoke any collision.

A stop press must never be swallowed, so until this test passes, the console doesn't ping B1 or B2 at all.

## Button behaviour found in the first runs (2026-12-15)

- **Quick taps last about 15–110 ms** (median about 60 ms). In trigger mode the button reported all 20 quick taps with press and release. In raw mode, read every 100 ms (about 110 ms in practice), only 12 of 20 showed up: taps shorter than one reading interval are hit or miss. Raw mode lost no frames, so this is sampling, not Bluetooth.
- **Switching a button into a different mode makes it report a phantom press:** a 0x5A about 0.07 s after the 0x50, and a 0x5B about 1 s later. Ignore press events for 1.5 s after any mode change (`MODE_SETTLE_S`). Re-sending the *same* mode (a ping) does not do this.
- **A ping while a button is held splits the press:** a 0x5B followed by a new 0x5A within about 30 ms. No press was ever lost, and nothing happened while buttons were released. `PingMonitor` therefore doesn't ping a held button, and a release followed by a press within 50 ms counts as one press.
- **Ping replies took a median of 172 ms, and 797 ms at most,** so the ping timeout is 1.5 s with a 2 s interval.
- **Timestamps:** on Windows `time.monotonic()` only advances in 15.6 ms steps, so press lengths in the first logs are rounded to that. The event log now uses `time.perf_counter()`.

## What the results mean for this bridge (v0.5.0)

The harness only records results in `status.json` and its logs. Nothing in v0.5.0 reads them yet. Here is what each result tells you:

- **k:** the bridge runs PawPrints in raw (D0) mode, polled every 100 ms, and builds single, double and long presses from that. The raw half of test k shows whether quick taps fall between two polls. If the raw sets miss taps that trigger mode catches, the bridge's gestures can miss them too.
- **ping:** in raw mode a button already sends a frame every 100 ms, so frames stopping is a heartbeat in itself. The ping test matters if a button (B1, say) is ever run in trigger mode instead.
- **stop:** whether a PiShock STOP cuts a running pulse. Neither *Release all external* nor a scene stop sends one in v0.5.0.
- **crash:** whether each controller stops when the process driving it dies.
- **j:** the battery byte's scale. v0.5.0 shows the battery on the PawPrint tile.
