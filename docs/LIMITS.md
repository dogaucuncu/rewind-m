# Limits

What this project does not do, and where its guarantees stop. Kept in the repository rather
than discovered by the reader, because a replay tool that overstates its coverage is worse
than none.

## Sources of non-determinism

| Source | Captured | Note |
|---|---|---|
| Sensor data register reads | yes | the primary input; seeded per run |
| Timer jitter register reads | yes | sets the length of the next tick; seeded per run |
| Interrupt delivery position | yes | its place in the event sequence, timestamped with DWT CYCCNT |
| UART receive timing and framing | **no** | the demo firmware only transmits |
| DMA transfers racing the main loop | **no** | out of scope for v1 |
| RTOS task scheduling | **no** | v1 is bare metal by construction |
| Multi-core / inter-core races | **no** | single Cortex-M4 |
| Analog noise, supply brown-out, bus contention | **no** | not modelled by the simulator |

Anything in the "no" rows can make a real fault unreproducible. The replay engine's job is
to notice when that has happened and say so, rather than to produce a confident but wrong
replay — see the divergence detector below.

## Simulation, not silicon

Renode is a functional simulator, not cycle-accurate. Two consequences:

1. **DWT CYCCNT values do not match what the same firmware would produce on a real board.**
   Replay therefore does not depend on cycle counts being reproducible; it aligns on the
   recorded event sequence and uses timestamps only as ordering information.
2. **Real-time behaviour cannot be proven here.** CI measures the recorder's cost in cycles
   on every push and prints it, but "the instrumented firmware still meets its deadlines on
   physical hardware" is a claim this repository does not support. Validating it needs a
   board.

## Where interrupts land is implied here, but would not be on hardware

Under Renode, a run is a deterministic function of the firmware image and the seeded input
values. So once the recorded peripheral reads are fed back, where each interrupt lands
follows from them — replay does not strictly need the interrupt positions to reproduce the
run in simulation.

That is a property of the simulator, not of the technique, and leaning on it would make the
result far less interesting than it looks. On real silicon, interrupt arrival is not a
function of the values read: it depends on clock drift, bus contention and flash wait
states. So the recorder captures interrupt delivery positions explicitly (M3), and replay
checks them rather than deriving them. The cost of recording them is measured and reported
for the same reason.

The honest summary: replay never sees the seed, which is what makes the reproduction claim
non-circular. But a reader should know that simulation makes the job easier than hardware
would, and the design does not take the discount.

## The recorder changes the timing it records

Adding the recorder changed which runs hit the race. The seven seeds the campaign found the
fault in before M3 all pass cleanly with the recorder present — reproduced faithfully from
their traces, but reproduced as clean runs, because with the extra instrumentation the
interrupt no longer lands in the window on those particular runs.

This is not a bug in the recorder and it is not something a smaller recorder would remove.
Any on-device instrumentation costs cycles, and a race whose outcome depends on where an
interrupt falls relative to a few instructions is sensitive to exactly that. The same
applies to TARDIS or to any other software-only approach.

What it means in practice:

- A fault found *without* the recorder may not reproduce *with* it. The recorder has to be
  present in the build that is being debugged, from the start, not switched on after a
  failure has been seen.
- Failure rates measured with and without the recorder are different measurements and are
  not interchangeable. Every rate in [`MEASUREMENTS.md`](MEASUREMENTS.md) says which build
  it came from.
- What the recorder does guarantee is that whatever the instrumented build does, it can be
  reproduced from its own trace. That is a narrower claim than "reproduces any fault", and
  it is the claim this project supports.

## What the oracle cannot check

The oracle confirms the recorder captured every event, in order, with the right values — for
sensor and jitter reads. It cannot confirm interrupt *identity*: Renode's interrupt hook
reports the ARM exception class (5 for any IRQ), not the Cortex-M exception number the
recorder writes, so the two have no common ground on that field.

With one interrupt source enabled this costs nothing, because there is only one thing an
interrupt can be. A firmware with several sources would need a different way to confirm the
recorder attributed each one correctly, and this document would be the wrong place to leave
that unsaid.

## Divergence, overflow, and other honest failures

- **Buffer overflow.** When the buffer is full, the events that no longer fit are counted,
  and the count is written into the trace as an explicit gap record. Replay refuses a trace
  like that instead of running up to the hole and pretending the result is faithful.
- **Replay divergence.** The replayed run records a trace of its own, and the two are
  compared event by event. If event N does not match, replay fails and says which one. A
  silently wrong replay is the one outcome this project treats as unacceptable.
- **The seed never reaches replay.** Replay reads the trace and nothing else. This is what
  makes the reproduction claim meaningful rather than circular, and CI enforces it.

## Scope

One board (STM32F4 Discovery), one CPU, bare metal, C. Everything marked **no** in the table
at the top is outside v1.
