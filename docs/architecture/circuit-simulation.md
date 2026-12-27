# Architecture: circuit simulation while SOL designs in KiCad (SOLUSDEV-341)

Governed by ADR-048. Companions: `docs/api/kicad-development.md` (the KiCad tools), `docs/api/simulation.md` (the simulation ladder; its rung-3 server job is separate and unchanged), `docs/architecture/sol-artifacts.md` (how a chart reaches the chat).

## What it does

SOL describes a test bench once. Solus reads the wiring and values from the saved schematic, simulates on the user's machine, and answers each limit with pass, fail or not simulated. Every later SOL edit of that design re-runs the same bench, and the verdict rides on the edit's own result, so SOL sees a broken circuit in the same step that broke it. The person sees a waveform chart when they ask.

```
SOL ── kicad.simulate_circuit(schematic, bench) ──► KiCad fork
          netlist (kicad-cli) + values + bench ──► deck of generated names ──► LTspice, else KiCad's ngspice
SOL ◄── checks, parts not simulated, engine ◄── measurements ◄── waveforms
SOL ── any schematic or copper edit ──► fork writes, then re-runs the last bench ──► result.simulation
SOL ── show_simulation ──► API asks the fork for the trace ──► SVG ──► artifact card in chat
```

## Approaches considered

| Approach | Trade-off | Outcome |
| --- | --- | --- |
| On the user's machine, inside the KiCad fork | Reads the schematic directly, answers in about a second, nothing to install | Chosen |
| The server's rung-3 job | Already built, but queued, needs an installed binary, refuses ICs | Kept as it is, not used here |
| SOL writes SPICE text | Most flexible, but model output would be run as a program | Rejected (CLAUDE.md §7) |

## The bench

`bench` is a closed, bounded object. A place (`at`) is a net name, or a pin `{"reference", "pin"}`.

| Field | Holds |
| --- | --- |
| `ground_net` | The 0 V net, `GND` when unstated |
| `supplies` | `{at, volts, ramp_s?, source_ohm?}`: a rail that ramps up from 0 V |
| `loads` | `{at, amps, steps?: [{at_s, amps}]}`: current an IC draws to ground. It fades to zero below 0.5 V, so an unpowered rail is never pulled negative |
| `signals` | `{at, kind: open_drain or push_pull, freq_hz, high_v?, source_ohm?, edge_s?, start_s?}` |
| `capacitance` | `{at, farads}`: pin or bus capacitance |
| `parts` | `{reference, model, ...}`: a model for a diode, LED, transistor or linear regulator |
| `high_impedance` | References whose pins draw nothing that matters |
| `values` | `{reference: value}`: try a value without editing the schematic. It counts for this run only: later runs use the schematic's own values, and nothing is recorded on the graph |
| `stop_s` | The length of the run, at most 1 s |
| `checks` | `{name, measure, at or through, min?, max?, from_s?, to_s?}` |

Measures: `voltage_min`, `voltage_max`, `voltage_final`, `ripple`, `rise_time` and `fall_time` (30 % to 70 %), `current_max`, `current_final`.

The time step follows the fastest signal and the tightest edge limit. A run too long to resolve an edge limit is refused with what to change, never measured coarsely.

Resistors, capacitors and inductors are simulated from their schematic values with no declaration.

## Honesty rules

- **Not simulated.** An IC no bench entry names is not simulated. So is a passive whose value cannot be read. A check that such a part can influence (it touches a net joined to the check's net through simulated parts, ground excluded) is `not_simulated` and never `pass`.
- **Not driven.** A check on a net that no supply or signal reaches through conducting parts is `not_simulated`: it would sit at 0 V and pass every maximum. A capacitor, a transistor's gate and ground feed nothing.
- **Edges.** A rise or fall is judged against the level its line is heading for, also behind a series part, not against its own peak. An edge cut short therefore fails.
- **Not placed yet.** A bench may name parts and nets SOL has not drawn yet. They are listed in `waiting_for`, nothing is simulated and every check is `not_simulated`: half a circuit gives false failures. SOL can state the whole bench early and watch it turn green.
- **Board.** With `include_board`, or on the re-run after a copper edit, each routed net becomes a network of trace resistances from the real widths and lengths (35 µm copper). A filled zone joins the pads its copper touches, ideally, and the ground net is ideal. A pad the fill stops short of is not joined. A net that is not fully routed is listed in `unrouted_nets`, and checks that depend on it are `not_simulated`.
- `leaves_out` names what no run covers: temperature, tolerances, trace inductance and coupling, capacitor ESR and bias derating, digital behaviour of ICs.

## Safety

- The deck holds only generated names (`n1`, `R1`) and formatted numbers. No design or model text reaches it.
- The bench is validated for types, finite numbers and counts before anything is read.
- LTspice is launched from a fixed path with a fixed argument list, never a shell, in a private directory with an empty environment. ngspice is loaded by a child Python process from the library beside the pinned `kicad-cli`. A path inside the workspace is refused.
- Each run has a 20 s wall limit, and a waveform file over 256 MB is refused. A simulator that holds more than 2 GB of memory is stopped, on macOS and Linux; on Windows only the clock bounds it. The ngspice child also caps its CPU time, file size and core dumps. The output is parsed as untrusted bytes, through bounds. Reading a board's copper has its own work limit, over traces, vias, pads and fill outlines together.
- LTspice failing for any reason falls back to ngspice, and the result says so.

## Turn limits

Build turns stop at 16 rounds, 24 tool calls and 5 minutes. From the first KiCad design write, that turn's limits rise to 48 rounds, 80 tool calls and 15 minutes, which is what one small board needs. Budgets and credit caps are unchanged and still stop a turn first. Reads alone, Guide turns and every other tool keep the normal limits. The 20 model calls a minute a person may make also stands: a design turn that reaches it waits (up to the one-minute window, inside its 15 minutes) instead of ending half-drawn.

A short reply ("Continue", or the answer to SOL's own question) that follows work on a KiCad design is routed at the difficulty of the request it carries on, not its own: `agent/carried_request.py`. It changes the model tier only.
