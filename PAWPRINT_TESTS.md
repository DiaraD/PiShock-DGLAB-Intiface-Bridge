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
python -m pishock_bridge.pawprint_harness check       # quick look at one button: light, battery, live presses (not graded)
python -m pishock_bridge.pawprint_harness run next    # the next test not yet passed
python -m pishock_bridge.pawprint_harness run all     # everything still open, in order
python -m pishock_bridge.pawprint_harness status      # results and the fallbacks still in force
python -m pishock_bridge.pawprint_harness analyse k <log.csv>   # re-analyse a log
```

- **Skipping:** type `skip` at any prompt; the test's fallback stays.
- **Dry runs:** `--minutes` shortens the quiet phase of `ping` and the length of `j`.
- **The bridge app:** close it for the crash test, because each controller accepts only one Bluetooth connection.
- **One Bluetooth connection per button:** a button linked to the Coyote powerbox or the DG-LAB app can't be used by the harness at the same time. Unlink it first.
- **Write mode:** the PawPrint V1.1 refuses acknowledged writes on 0x150A ("Write Not Permitted", seen on real hardware). The link uses Write Without Response whenever the button offers it, and falls back to it if a write is refused. The ping test still proves delivery through the 0x51 replies.

Files live next to `settings.json`, in `pawprint_tests\`: `status.json` (results), `buttons.json` (B1–B6 addresses) and `logs\<test>-<date>.csv`.

## The tests, in order

| # | Test | Needs | Time | What it decides | Fallback until it passes |
|---|---|---|---|---|---|
| 1 | **k** Press/release timing | B2 | 10 min | Timing-based grading and the audit pulse | Audits run without the pulse; a short count is graded fragmented, never contradiction |
| 2 | **ping** Built-in heartbeat | B1, B2 | 10 min | Pinging B1 and B2 as the link heartbeat | B1 and B2 aren't pinged; link loss is detected only from disconnect events and missed check-ins |
| 3 | **stop** PiShock STOP | Shocker, not worn | 3 min | How late a stop may land; whether a 300 ms pulse is honoured | A stop may land one pulse late; the session pulse is 1000 ms |
| 4 | **crash** Bridge crash | Opossum / Coyote, nothing worn | 5 min | Which controllers may be used in sessions | A controller that keeps running is excluded |
| 5 | **j** Battery scale | All buttons, charged | 2 h | The 50 % low-battery threshold | Start fully charged; low-battery stop on connection loss only |

### How the heartbeat works

The protocol says a button answers every 0x50 command with a 0x51 battery report. A ping therefore re-sends the button's *current* mode and waits for that reply. This proves the link to that exact button is alive, including the stop button, without changing its mode.

In a session, the console pings B1 and B2 every 2 seconds with a 1-second timeout. Two missed replies in a row put the console in the stopped state.

The `ping` test checks two things:
- **Every ping is answered:** at least 200 pings, with nothing missed.
- **Pinging never disturbs a press:** no press is lost or duplicated, and no release goes missing. The pings run every 0.5 s while you press, to provoke any collision.

A stop press must never be swallowed, so until this test passes, the console doesn't ping B1 or B2 at all.

## How the bridge uses the results

The session guard (`pishock_bridge/session_guard.py`) reads `status.json` whenever a session begins or resumes:

- **k:** the thigh pulse is refused until k passes.
- **stop:** until it passes, a stop is logged as possibly landing up to one pulse late.
- **short_pulse:** set when the STOP test heard a 300 ms pulse honoured. Only then may a session pulse be shorter than 1000 ms.

The `ping` and `j` results are for the session console, which isn't built yet. `PingMonitor` in `pishock_bridge/pawprint.py` is the heartbeat it will use.
