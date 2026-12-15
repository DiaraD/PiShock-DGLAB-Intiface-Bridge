# PawPrint and bridge test harness

Ten tests answer the open hardware questions without contacting the manufacturer. Each one replaces a question from the old manufacturer list. Rules for every test:

- **Nothing is worn**, ever. The PiShock test uses vibration only, with the shocker on a table.
- **Results come only from the CSV log.** Every command, notification, segment boundary, tally and answer you give is written to the log, so any run can be re-analysed later.
- **A fallback stays in force until its test passes.** Fail, inconclusive and skipped all leave it in place.
- **The buttons are used as shipped.** The only external connection is a plug in B6's USB-C port (the test plug or the tick box), and it only ever pulls CC1 toward ground.

## Running it

The harness runs from source (Python 3.11–3.13), not from the `.exe`:

```
pip install -r requirements.txt
python -m pishock_bridge.pawprint_harness assign      # scan, then assign B1..B6 (each lights green to confirm)
python -m pishock_bridge.pawprint_harness run next    # the next test not yet passed
python -m pishock_bridge.pawprint_harness run all     # everything still open, in order
python -m pishock_bridge.pawprint_harness status      # results and the fallbacks still in force
python -m pishock_bridge.pawprint_harness analyse k <log.csv>   # re-analyse a log
```

Type `skip` at any prompt to skip a test; its fallback stays. For a dry run of the long tests, `--minutes` shortens f, j and h.

Files live next to `settings.json`, in `pawprint_tests\`: `status.json` (results), `buttons.json` (B1–B6 addresses) and `logs\<test>-<date>.csv`.

## What you need

- **Test plug:** a USB-C plug with only CC1 and GND brought out, switchable between nothing (open), 10 kΩ to GND, and 470 Ω to GND, plus a momentary switch that connects CC1 to GND through 470 Ω (for test g). USB-C is reversible and the other orientation reaches CC2. The protocol docs' way to check: with the button in Travel Lock, CC1 measures about 4.6 kΩ to GND and CC2 about 5.1 kΩ. A reversed plug produces no readings or triggers, so it fails safe and shows up straight away.
- **Tick box, normal mode:** the self-contained 1 Hz box (tests f, i, h).
- **Tick box, test mode:** bursts of 50 pulses, 1 s apart, at a chosen low time of 500, 300, 200, 150, 100 or 50 ms (test a/b). Without a test mode, skip a/b and keep its fallback.
- **The bridge app closed** for the crash test, because each controller accepts only one Bluetooth connection.

## The tests, in order

| # | Test | Needs | Time | What it decides | Fallback until it passes |
|---|---|---|---|---|---|
| 1 | **k** Press/release timing | B2 | 10 min | Timing-based grading and the audit pulse | Audits run without the pulse; a short count is graded fragmented, never contradiction |
| 2 | **c** Pull-up values | B6 + test plug | 5 min | The box's pull-down and the voltage window | 470 Ω pull-down; window 0.77–1.40 V |
| 3 | **ab** Sampling, shortest pulse | B6 + box test mode | 10 min | Tick length (T_tick = max(300 ms, 3 × shortest reliable)) | 500 ms ticks, 1 s apart |
| 4 | **f** Tick evenness | B6 + box | 11 min | How much tick variation the console accepts | Reject the box at setup if any interval is off by more than 200 ms |
| 5 | **g** One trigger per excursion | B6 + switch plug | 3 min | How ticks are counted | First 0x5A per excursion only; 0x5B required; a missing 0x5B rejects the box |
| 6 | **i** Light vs trigger | B6 + box | 3 min | Whether B6 can be beacon and trigger input at once | Resend B6's light after every 0x5A/0x5B |
| 7 | **stop** PiShock STOP | Shocker, not worn | 3 min | How late a stop may land; whether a 300 ms pulse is honoured | A stop may land one pulse late; the session pulse is 1000 ms |
| 8 | **crash** Bridge crash | Opossum / Coyote, nothing worn | 5 min | Which controllers may be used in sessions | A controller that keeps running is excluded |
| 9 | **j** Battery scale | All buttons, charged | 2 h | The 50 % low-battery threshold | Start fully charged; low-battery stop on connection loss only |
| 10 | **h** Box plugged in | B6 + box | 1 h | Whether the box may stay plugged in | Checked at every setup; else no box, console timing |

**Not tested, by design:**
- **d:** the box never drives the pin, so a negative-voltage test would only risk the button.
- **e:** high-impedance mode isn't used.

## How the bridge uses the results

The session guard (`pishock_bridge/session_guard.py`) reads `status.json` whenever a session begins or resumes:

- **k:** the thigh pulse is refused until k passes.
- **stop:** until it passes, a stop is logged as possibly landing up to one pulse late.
- **short_pulse:** set when the STOP test heard a 300 ms pulse honoured. Only then may a session pulse be shorter than 1000 ms.

The other results are measurements for the console (window, T_tick, battery scale and so on), which isn't built yet.
