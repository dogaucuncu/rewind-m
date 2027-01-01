# Trace format

Fixed before either producer existed, so that the in-firmware recorder and the emulator
oracle were written to a specification rather than to each other.

## The logical model

A trace is an **ordered sequence of events**, each being one thing the firmware could not
have predicted:

| Kind | Meaning | Payload |
|---|---|---|
| `S` | read of the sensor data register (`0x50000000`) | 32-bit value returned |
| `J` | read of the timer jitter register (`0x50000004`) | 32-bit value returned |
| `I` | an interrupt was delivered | Cortex-M exception number (IPSR) — see note |

Order is part of the trace. Two traces are equal when their `(kind, payload)` sequences are
equal, element for element, with two exclusions: timestamps, and interrupt payloads.

**Interrupt payloads are excluded from cross-checking, and that is a real limit rather than
a convenience.** The recorder writes the Cortex-M exception number from IPSR, which says
*which* interrupt fired. Renode's interrupt hook exposes the classic ARM exception class
instead — 5, meaning "an IRQ", for every interrupt in the system — so the oracle cannot
produce that number for any interrupt at all. Holding them equal would be comparing two
different facts.

What is still checked, and is what the oracle is for, is that interrupts appear the same
number of times in the same positions. A dropped or reordered interrupt shifts the sequence
and fails. What is *not* cross-validated is interrupt identity: with a single source enabled
that costs nothing, but a multi-source firmware would need a second means of confirming the
recorder attributed each interrupt correctly.

## Writing hooks that survive Renode

The oracle is a few one-line Python hooks in a Renode script, and every one of the
constraints below cost a debugging round to find. They are recorded here because the failure
modes are all silent — the run completes, the trace parses, and the numbers are wrong.

- **No backslashes.** The monitor tokenises the line before Python sees it. Use `chr(10)`.
- **No semicolons.** The monitor splits commands on them even inside a quoted string, so the
  usual `f=open(...); f.write(...); f.close()` becomes three broken commands. Use `with`.
- **Close the file explicitly.** IronPython finalises through the .NET GC, not by reference
  counting, so `open(path,'a').write(...)` leaves the handle unreferenced and unflushed. The
  file is created and stays empty, which parses cleanly as zero events.
- **`offset` is not in scope** for a peripheral read hook; `value` is. That is why the sensor
  and the jitter register are two peripherals rather than one with two offsets.
- **`exceptionIndex` is** in scope for an interrupt hook, along with `machine`, `self`,
  `monitor` and `emulationManager`. Confirmed by having the hook write `dir()` to a file
  rather than by guessing, which is still what `verify_oracle.py` prints on every run.

One more, on the firmware side rather than the hook: emulation continues after `main()` has
printed. A timer left running keeps feeding the ISR, and the oracle keeps recording reads the
firmware is no longer counting — the totals then differ by however long the run happened to
last. The firmware stops the tick and masks the interrupt before it snapshots its counters.

Everything else about a run — every branch, every store, the control output — follows from
the firmware image plus this sequence. That is the claim the whole project rests on, and
the differential check in M4 is what tests it.

## Why comparison ignores timestamps

The on-device recorder stamps events with the DWT cycle counter. The oracle, sitting outside
the CPU in the emulator, has no access to that counter without perturbing the machine it is
supposed to be observing neutrally.

So timestamps are recorded but excluded from equality. They exist to order events within one
trace and to measure recorder overhead, not to prove two traces match. Requiring them to
agree would be testing the emulator's timekeeping, not the recorder's completeness.

## Encodings

The same logical trace has two encodings. Both parse to the same list of events via
`tools/trace_format.py`, which is the only place either encoding is interpreted.

### Oracle encoding — text, one event per line

Written by Renode hooks (IronPython, ASCII-only, one-liners), so it is deliberately the
dumbest thing that works:

```
S 2043
S 2107
I 44
J 3735928559
```

This encoding is a debugging convenience. **No size claim is ever made about it** — the
oracle runs outside the target and has no byte budget.

### Device encoding — binary, specified here, implemented in M3

The recorder runs inside the firmware with a fixed cycle budget and a bounded buffer, so its
encoding has to be cheap to *write*, not cheap to read.

```
Header (8 bytes)
  0..3   magic   'R' 'W' 'M' '1'
  4      version (1)
  5      flags   bit0 set if the trace is truncated (see Gaps)
  6..7   reserved, zero

Record (variable length, little-endian)
  byte 0   kind, one of 'S' 'J' 'I' 'G'
  varint   cycles elapsed since the previous record (DWT CYCCNT delta)
  varint   payload
```

Varint is LEB128: seven bits per byte, high bit set while more bytes follow. Deltas rather
than absolute counts because consecutive events are close together, so most deltas fit in
one or two bytes.

**Neither of the following is implemented.** They are recorded as candidates, not as
features, and the measured size in [`MEASUREMENTS.md`](MEASUREMENTS.md) is the size without
them:

- a repeated payload identical to the previous event of the same kind, written as a
  zero-length payload
- not recording reads whose value the firmware could have predicted

The unit for reporting size is **bytes per thousand instructions**, the same unit TARDIS
reports. On the demo workload this recorder currently costs 0.80 bytes per thousand
instructions against TARDIS's reported 0.5 — worse, and stated that way round on purpose.
The workloads differ, so the comparison is indicative rather than a like-for-like benchmark,
but the number is not going to be dressed up.

### Gaps

When the buffer is full, the recorder drops the events that no longer fit. The trace then
ends in a `G` record whose payload is how many were dropped, and the truncation flag is set
in the header. It is not a ring buffer: overwriting the oldest events would lose the start of
the run, which is where a replay has to begin.

Replay refuses a truncated trace and says so. It never presents a run with a hole in it as
faithful — a silently wrong replay is the one outcome this project treats as unacceptable.

## What is not in the trace, and why

Interrupt *positions* are recorded as events in sequence, not as instruction counts. Under
Renode a run is a deterministic function of the image and the recorded input values, so the
positions could in principle be inferred rather than recorded. They are recorded anyway:
that inference is a property of the simulator, not of the technique, and on real silicon
interrupt arrival does not follow from the values read. See
[`LIMITS.md`](LIMITS.md#where-interrupts-land-is-implied-here-but-would-not-be-on-hardware).
