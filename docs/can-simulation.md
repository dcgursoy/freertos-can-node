# How the CAN bus is simulated

The node has no CAN hardware on either port, the host's or the Cortex-M3 in QEMU. This page says
what stands in for it, what that stand-in models and what it leaves out, so that a result about
"the bus" can be read for what it is. The host's node is described first; how the node in QEMU
joins the same bus is in [A QEMU guest on the bus](#a-qemu-guest-on-the-bus).

```
   application tasks                                   test / measurement tools
        |  can_io_publish(), can_io_send_event()            (python-can, can-utils)
        v                                                           |
   transmit queue (lib/can/can_txq)                                 |
        |                                                           |
   CAN tasks + ISR (app/can_io.c)          the driver               |
        |  plat_can.h: mailboxes, receive FIFO, events, one interrupt
        v                                                           |
   controller model (lib/can/can_ctrl, can_fc, can_bits)            |
        |  run in real time by the "hardware" thread (platform/posix/posix_can.c)
        v                                                           v
   transport (platform/posix/can_backend*.c):  SocketCAN (vcan0)  or  UDP bus on 127.0.0.1
```

Everything above the line `plat_can.h` is firmware and would run unchanged on a
microcontroller. Everything below it is the simulated hardware of the host build.

## The two transports

A transport only moves frames between processes: every frame reaches every other
participant at once. Both are selected with one string, by the node (`--can`) and by every
tool (`fcn_tools.bus.open_bus`). The base port of `udp:<base port>` is written in decimal
digits, 1 to 65520. The node refuses anything else at start, and also a `--sim-port` that is
one of the bus's 16 ports. What happens when the transport itself fails is described in
[When the transport fails](#when-the-transport-fails).

| | `socketcan:<interface>` | `udp[:<base port>]` |
|---|---|---|
| What it is | a raw CAN socket on a Linux SocketCAN interface, `vcan0` in tests and CI | UDP datagrams on the loopback interface |
| Needs | the `vcan` kernel module (not in the stock WSL2 kernel, see [wsl-vcan.md](wsl-vcan.md)) | nothing |
| Other tools | `candump`, `cansend`, python-can `socketcan` | python-can interface `fcn_udp` (installed with this project's Python package) |
| Default | | yes, base port 29500 |

**The UDP bus.** A bus is 16 UDP ports on 127.0.0.1, `B` to `B+15`; the base port names the
bus. A participant binds the first of them that is free (a 17th participant is refused) and
sends each frame as one datagram to each of the other 15 ports. There is no broker, and
nothing leaves the machine. A datagram is 16 bytes laid out like Linux's `struct can_frame`,
little-endian:

| Bytes | Field | Content |
|---|---|---|
| 0..3 | `can_id` | bits 0..28 identifier, bit 29 error frame (never sent), bit 30 remote request, bit 31 extended identifier |
| 4 | length | 0..8 |
| 5..7 | | zero |
| 8..15 | data | zero beyond the length; all zero in a remote request |

A receiver drops, and counts, every datagram that is not exactly that, or whose source is not
another port of the same bus on 127.0.0.1. Every frame therefore has one encoding, and a stray datagram
cannot become a frame. The C implementation ([can_backend_udp.c](../platform/posix/can_backend_udp.c))
and the Python one ([udpbus.py](../tools/fcn_tools/udpbus.py)) apply the same checks.
The SocketCAN transport drops and counts the same frames when the kernel hands them over: an
error frame, a length above 8, or a base-format identifier above 0x7FF. The kernel passes
such an identifier on unchanged (`cansend vcan0 EF0#55` sends one), and keeping only its 11
bits would turn it into another, valid identifier: 0xEF0 would become the ping 0x6F0.

```bash
python -m can.logger -i fcn_udp -c 29500
```

```bash
candump vcan0
```

## When the transport fails

The model decides what happens on the modelled bus; the transport only carries the result to
the other processes. A frame the transport refuses has still been transmitted as far as the
model and the driver are concerned: the driver gets its transmit-done event, and no bus fault
is derived from the failure (bus faults are applied through simulation control). The failure
is counted with its errno (`transport_counters.tx_failed` and `rx_failed` in the statistics,
`transport_tx_failed` and `transport_rx_failed` in `can.status`) and logged: the first one
at once, then at most one line a second with the number of failures since the last line. The
rule is [posix_report_limit.h](../platform/posix/posix_report_limit.h), tested with the times
passed in by tests/platform/test_posix_report_limit.c; in the node,
`test_an_interface_that_goes_down_and_up_again_does_not_stop_the_node`
(tests/system/test_node_errors.py) takes the interface down for 2.5 s and checks the lines it
logs: the first with a count of 1, then at least one more, each with more than one failure and
0.9 s or more after the line before (a second, less what a late time stamp can take off).

- An interface that is **down** (ENETDOWN) is a failure like any other. A SocketCAN socket
  stays bound to it, and sending and receiving work again once it is up; so does the node.
- An interface that is **gone** (ENODEV, or ENXIO on a send: a deleted SocketCAN interface,
  from which the kernel has unbound the socket) also stops the node in an orderly way, since
  nothing will be sent or received again. The node writes its statistics with the reason
  (`transport_error`), prints `fcn_node: the CAN transport <spec> went away: <reason>`, and
  exits with status 74.

The system test that deletes the interface accepts either error, whichever the kernel reports
first. [test_posix_can.c](../tests/platform/test_posix_can.c) is linked with `-Wl,--wrap=sendto`
and `-Wl,--wrap=recvfrom` and makes the controller's transport fail with each error in turn:
ENETDOWN on a send is counted and the next send works, ENXIO on a send and ENODEV on a receive
each stop the node (the program blocks SIGTERM and takes the signal itself).

## The controller model

A socket delivers a frame instantly and intact. A 500 kbit/s bus carries one frame at a
time, a frame takes about a quarter of a millisecond, a disturbed bus destroys frames, and a
controller that keeps failing takes itself off the bus. The model
([can_ctrl.h](../lib/can/can_ctrl.h)) sits between the driver and the transport and adds
those properties. It is pure C with time passed in, so the unit tests run it in model time;
on the host a thread outside the scheduler runs it against `CLOCK_MONOTONIC`.

**One timeline for the bus.** Every frame, sent or received, occupies the bus for its exact
length in bit times, computed from its content with bit stuffing and the real CRC-15
([can_bits.h](../lib/can/can_bits.h)), and is followed by the 3-bit intermission. The bus
load can therefore never exceed 100 %.

- *Transmit.* The driver loads frames into mailboxes. Whenever the bus becomes free, the
  frames waiting for it compete: the node's best mailbox and the oldest frame another node is
  waiting to send. The one with the highest priority (the lowest arbitration field) starts, as
  in arbitration on a real bus; with equal fields the other node's frame goes first. The
  node's frame is written to the transport at its modelled end of frame, which is when a real
  receiver would have it.
- *Receive.* The transport delivers a frame once another node has sent it, so the model
  learns of it after the fact. If the bus has been free since before then and no other
  received frame waits, the frame passed while the bus was free: it ends at its arrival, or
  one frame length after the bus became free. Otherwise its sender is still waiting for the
  bus: the frame waits in a queue of 64 frames and starts when it wins arbitration. A tool
  that sends faster than the bit rate allows cannot push more frames into the node than the
  bus could carry. Its frames are delivered at bus speed, beyond the queue they are dropped
  and counted, and they never keep a frame of the node with a higher priority off the bus
  for more than the one frame on the bus at the time. The exception is an error-passive
  node that sent the last frame: while it waits out its suspend (8 bit times), a waiting
  frame of another node starts without competing.
- `--bitrate 0` switches the pacing off, to measure the transport itself.

**Fault confinement.** The transmit and receive error counters and the error-active,
error-passive and bus-off states follow the twelve rules of section 8 of the Bosch CAN
Specification 2.0 Part B, which ISO 11898-1 adopted, including both exceptions to rule 3 and
the 128 occurrences of 11 recessive bits before a bus-off node may return
([can_fc.h](../lib/can/can_fc.h) lists each rule next to the event that applies it).
Recovery starts when the driver asks for it, as on controllers that do not recover by
themselves.

**Faults are physical, and injected from outside.** The test bench tells the model what is
wrong with the bus and the model derives what a controller would observe:

| Fault | What the node sees | Where it ends |
|---|---|---|
| `short` (CAN_H to CAN_L) | every transmission attempt fails at its first bit, and so does the node's own active error flag | +16 per attempt while error active, +8 once passive: error passive after 8 attempts, bus off after 24; recovery completes while the fault is still there, and the next attempts lead to bus off again |
| `dominant` (bus held dominant) | the bus is never idle: nothing can be sent; a stuff error after 6 bits (+1), a dominant bit after the error flag (+8), then +8 per 8 dominant bits from the 14th after an active flag (the 8th after a passive one) | error passive; never bus off; no recovery while the fault lasts |
| `noack` (no other node acknowledges) | every transmission ends in an acknowledgment error | the transmit counter stops at 128: error passive, never bus off |
| a number of destroyed transmissions or receptions | a bit error per frame | counters go up by 8 or 1 and come back down with good frames |

Each of these sequences is asserted step by step in the unit tests of the model. The bench
applies and removes the first three at run time (`can.fault`, below), or puts one in force from
the node's start with `--can-fault short|dominant|noack`, for a test that must not race the
node to apply it (a trial that nobody acknowledges from its start, [update.md](update.md)).

**What is not modelled.** The model works on whole frames. It does not simulate bit timing or
sampling, acknowledgement by this node, or the detection of errors: it is told that an error
happened. Arbitration is decided between whole frames, not bit by bit. A frame from the
transport carries no sender, so frames from other participants keep the order the transport
delivers them in, and only the oldest of them competes with the node: a high-priority frame
of another node that waits behind a low-priority one waits for it. So when other nodes together
offer more than the bus can carry, the model's queue of their frames (64 frames, the wire queue
of [can_ctrl.h](../lib/can/can_ctrl.h)) overflows and drops frames whatever their priority
(`can.controller.wire_overruns`): a tester's UDS_Request frames (0x7E0) are lost with those of a
flood of lower priority, where on a real bus they would win the arbitration. Phase 5's flood test
therefore stays at 0.4 of the bus's capacity. Even there the queue has little room, since the
flood and the tester keep the bus close to full, and the frames read in one pass of the node
share one time stamp: a host that holds up the node's reads of the bus by 30 ms bunched enough
of them to overflow it, while 25 ms did not (the measurement, with the command, is in
[diagnostics.md](diagnostics.md)). So that test is marked `timing`: a wire overrun makes its
run a missed timing tolerance. CAN FD is not supported.

## Simulation control

On a real bench, faults are applied to the hardware around the device under test, not through
its firmware. The same holds here: the simulated hardware has a control channel of its own, a
UDP port on the loopback interface (`--sim-port`, off by default), and the application has no
hook for these faults and never sees these commands, but for two that no bench can apply: the
planted processing job of the watchdog tests (`process.*`,
[faults.md](faults.md#the-planted-processing-job-processhang)) and the held verdicts of the
health task (`health.*`, [faults.md](faults.md#the-held-verdicts-healthhold)). Each reaches the
application through a hook that only the host's node sets.

One request per datagram, one reply to the sender, ASCII:

```
request:  <token> <command> [arguments]
reply:    <token> ok [key=value ...]      or      <token> err <message>
```

The token is a word of 1 to 31 characters chosen by the client, and it comes back unchanged.
A request whose token is longer, or that has no command, cannot be matched to a reply and is
answered with `? err malformed request`.

| Command | Effect |
|---|---|
| `ping` | replies with the node's process id |
| `can.status` | state, error counters, fault, the counters of the model and of the transport (`transport_tx_failed` and `transport_rx_failed` among them), how late the host carried out the model's times (`pacing_lag_*`, `wakeup_lag_*`, `rx_lag_*`; see [What the host adds to the timing](#what-the-host-adds-to-the-timing)), and the ticks the tick code has given up so far (`ticks_dropped`) |
| `can.fault none\|short\|dominant\|noack` | applies or removes a bus fault |
| `can.inject tx\|rx <count>` | destroys the next `count` transmission attempts or received frames |
| `can.trace [<from>]` | the records of the controller's bus-off trace from number `from` on, as many as fit into the reply, with `oldest=` and `newest=` (see [The bus-off trace](#the-bus-off-trace)) |
| `sensor.status` | the sensor model's seed, whether its front end is off line, its read counters and every channel's mode (see [sensor-model.md](sensor-model.md)) |
| `sensor.set <channel> <value>` | holds a channel of the sensor front end (`current`, `cell1`..`cell8`, `temp1`..`temp4`) at a value, which it reports as a valid reading |
| `sensor.open <channel>` | lets the front end declare the channel invalid, as with an open sense wire |
| `sensor.offline on\|off` | takes the whole front end off line (it answers no read) or back |
| `sensor.hang on\|spin\|off` | makes every read of the front end wait until `off`: `on` blocks the sensor task, `spin` keeps it on the CPU so that the tasks below it starve (the fault behind the watchdog tests) |
| `sensor.clear [<channel>]` | ends the fault of one channel, or with no channel every sensor fault, off line and hang included |
| `process.status` | whether the processing task's passes hang, the passes that had to wait and the passes that reached their end (see [faults.md](faults.md#the-planted-processing-job-processhang)) |
| `process.hang on\|spin\|off` | makes the next pass of the processing task, and every one after it, not end until `off`: `on` blocks the task, `spin` keeps it on the CPU. Not a model of the hardware: a hook of the host's node in the application (the planted processing job of the watchdog tests) |
| `flash.status` | the flash model's counts of reads, programs and erases and its armed supply cut, or `flash=off` in a run without `--flash-file` (see [update.md](update.md#cutting-the-supply)) |
| `flash.cut N[:SEED]\|off` | cuts the supply during the N-th program or erase that starts after the command is served, at a position drawn from the seed, or disarms the cut (see [update.md](update.md#cutting-the-supply)) |
| `health.status` | whether the health task holds the verdicts, the periods that held them and the periods that asked (see [faults.md](faults.md#the-held-verdicts-healthhold)) |
| `health.hold on\|off` | from the health task's next period on, and until `off`, leaves every verdict of the processing task in its queue while the task does all its other work, so that the queue fills. Not a model of the hardware: a hook of the host's node in the application |

`fcn_tools.simctl.SimControl` is the client the tests use. The node carries out every request
datagram it receives and does not remember tokens, so a request repeated after a timeout can
be carried out twice. The client therefore repeats a request only when that cannot change the
outcome. After a timeout it resends `ping`, `can.status`, `can.fault`, `can.trace`,
`flash.status` and every `sensor.*`, `process.*` and `health.*` command (each with a new token):
they read a state or set one to a value, so a second delivery changes nothing. It resends any
command when the kernel reports that nothing was listening yet, which happens while the node is
still starting. `can.inject` adds to the errors still to come, and `flash.cut` counts its
operations from the moment it is served, so that a second delivery after an operation would move
the cut: both are sent once and waited for.

## A QEMU guest on the bus

The Cortex-M3 build ([target.md](target.md)) runs the same controller model, in the guest's
interrupts instead of a hardware thread ([cm3_can.c](../platform/cm3/cm3_can.c)). QEMU's
mps2-an385 has no CAN controller, so the guest's side of the wire is its UART1, which carries the
packets of [cm3_link.h](../platform/cm3/cm3_link.h) in both directions, and
[canbridge.py](../tools/fcn_tools/canbridge.py) connects that UART to a bus of the host:

```
   node in QEMU: driver, controller model (cm3_can.c)
        |  UART1: FRAME_OUT, ONLINE, SIM_DONE  /  FRAME_IN, SYNC, SIM
        v
   canbridge.py (one participant)  <-- sim port: can.status, can.fault, can.inject
        |
   UDP bus on 127.0.0.1  (or SocketCAN, by hand)  <-->  flasher or tester
```

- **The bridge is one participant.** It takes one of the UDP bus's 16 slots and sends the guest's
  frames from it, as a node sends its own; every frame it receives from the bus once the guest is
  synced goes to the guest as a FRAME_IN. It drops and counts the others: a frame before the first
  SYNC (`dropped_offline`), a frame that has no encoding in the UDP bus's layout above, such as an
  error frame or a CAN FD frame from SocketCAN (`bus_rx_refused`), and a frame beyond the 512 it
  queues for the guest (`transport_overflow`). `socketcan:<interface>` works too, by hand
  (`python -m fcn_tools.canbridge --can socketcan:vcan0 --workdir W --sim-port N`); CI's target
  job has no vcan and uses UDP.
- **The guest's model does what a host node's model does**: the bus time of every frame at
  500 kbit/s, arbitration between the node's best mailbox and the oldest received frame,
  acknowledgement as for a node alone on its bus unless `noack` is set, and fault confinement. The
  bridge adds no timing, no arbitration and no acknowledgement. A frame the model completes goes
  to UART1 as a FRAME_OUT, which the bridge sends on the bus; a FRAME_IN goes onto the model's
  wire, as a frame a host node's transport hands in.
- **Starts are told apart.** UART1's connection survives a reset of the board, so each start of
  the node sends ONLINE with a nonce and takes nothing before the bridge's SYNC with that nonce;
  the bridge empties what it queued for the guest when a new nonce comes ([target.md](target.md),
  the epoch). A resetting node misses the frames sent meanwhile, as on a real bus.
- **Frames from the bus reach the guest at the link's rate**, not the bus's: 6.7 to 32 kB/s on one
  laptop while the link was designed, about 330 to 1,600 frames a second of 20 bytes, host-dependent
  and not a figure of anything (an unrecorded measurement: no result in this repository holds it).
  That is less than a busy 500 kbit/s bus carries, so bus load and
  floods stay tests of the host. For the same reason no host node goes on a bridged bus: its
  telemetry would add to what the link carries, and the frames of two senders have no common
  order on the UDP bus. Only the flasher or a tester talks to the guest. These figures are the
  link's capacity. A UDS update uses less of it, because the flasher waits for the node's answers:
  [target.md](target.md) gives the rate the update test measured over its transfer.
- **`late_resyncs` counts the timer's latency in QEMU**, which is enough to make the model move a
  late start ([target.md](target.md), timer 1), so on the target it says nothing about a stall and
  nothing asserts it.

**Simulation control.** With a sim port (`Bridge(..., sim_port=N)`, `--sim-port N`, and in the
target tests every `TargetBoard.bridged()` run on the test's `ports.sim`) the bridge serves the
protocol of [Simulation control](#simulation-control), so `fcn_tools.simctl.SimControl` drives the
node in QEMU unchanged. A command the guest carries out goes to it as a SIM packet behind the
frames already queued for it; the guest's next pass of the model applies it and answers with a
SIM_DONE that carries the controller's state, TEC, REC and counts as they are after it, from which
the bridge answers the request. One that gets no SIM_DONE within 10 s is answered with an error.
The commands are a subset of the host node's:

| Command | On the bridge |
|---|---|
| `ping` | the bridge's process id while the guest is synced; `err offline` before |
| `can.status` | the keys the host node also gives: `state tec rec fault tx tx_failed tx_aborted rx rx_errors rx_lost_fault wire_overruns bus_off late_resyncs rx_fifo_overruns`; the bridge's own `transport_tx transport_rx transport_malformed transport_overflow`; and the guest's link counts `link_bad rx_before_sync`. The host's figures of its bus time and run time (`busy_ns`, `elapsed_ns`), its pacing, its lags, its tick (`ticks_dropped`) and its transport's failures are not there: the guest has none of them. The guest's counts are 32-bit (the model's are 64-bit): at 327 frames a second they wrap after about 150 days |
| `can.fault none\|short\|dominant\|noack` | held by the bridge (below), and applied to a synced guest |
| `can.inject tx\|rx <count>` | forwarded once; `err offline` before the guest is synced |
| `can.trace` | `err not on the target`: the trace is the host's hardware thread's |
| anything else | the host node's error for an unknown command |

**A bus fault is the bus's, so the bridge holds it.** `can.fault` sets the fault of the bus,
whether the guest is synced or not (before, the answer says `applied=at_sync`), and the bridge
sends the held fault again right behind the SYNC of every new start of the node, so the fault is
in force again from that start's first pass of the model that takes the SIM. The frames the node
completes between its start and that pass go out as on a bus without the fault: a few under host
load (0 to 5 FRAME_OUTs measured, host-dependent). Apart from that window a fault outlasts a
reset of the node, as on a real bus. On the host the fault is the node's process's and ends with
its run: the one difference between the two. `Bridge(..., fault=...)` holds a fault from the
node's first start, as `--can-fault` does on the host, and `Bridge.arm_on_sync(start, commands)`
sends commands right behind the SYNC of a given start, for a stimulus that must hit that start's
first frames; it has the same window, so a test that wants `noack` from the node's first frame
gets it from the pass that takes the SIM, not before.

[tests/target/test_bus_cm3.py](../tests/target/test_bus_cm3.py) runs the host's bus-fault tests
([test_can_faults.py](../tests/system/test_can_faults.py)) on node A in QEMU through the bridge,
with the same client: a short takes it bus off again and again while the bus is silent, and once
removed the node is back, error active, and answers a ping; a bus held dominant takes it error
passive by its receive counter, never bus off, and the first frame it receives once released
makes it error active; five destroyed transmissions raise its failed attempts by exactly five
without bus off, and every heartbeat it produced reached the bus but the ones it replaced itself;
three destroyed receptions never reach the application; and with nobody acknowledging it is error
passive at TEC 128, never bus off, until the fault is removed. One more test resets the node
(QMP `system_reset`) while the bridge holds `noack`: the new start gets the fault behind its SYNC
and is unacknowledged again. The node reacts through its ordinary driver path, so the transmit
queue's hold-off, its restart request and its recall of stale values run on the Cortex-M3 as on
the host. Two stay tests of the host: the timing of the hold-offs, and a command carried out once
although the node answers late (it stops the node's process with a signal).

## The driver's side

[plat_can.h](../platform/include/plat_can.h) is the hardware interface the driver is written
against: transmit mailboxes, a receive FIFO, an event FIFO (transmit done, transmit aborted,
state change) and one interrupt with cause flags. On the host the interrupt is a simulated
one ([posix_irq.c](../platform/posix/posix_irq.c)).

- The **receive task** has the highest priority, is woken by the interrupt through a task
  notification and handles at most 32 frames per activation (`CAN_IO_RX_BATCH`), so its
  execution time per activation has a bound. When a batch is full, it lets the other tasks
  run for one tick. One batch per tick keeps up with a full bus at the highest bit rate: at
  1 Mbit/s the shortest frames, 47 bits with the intermission, come at up to 21.3 per
  millisecond. A compile-time check in [can_io.c](../app/can_io.c) ties the batch to
  `PLAT_CAN_MAX_BITRATE` and the tick rate.
- The **transmit task** is woken by producers and by the controller's events. What waits for
  a mailbox waits in the transmit queue ([can_txq.h](../lib/can/can_txq.h)): one slot per
  cyclic message, where a newer value replaces one that has not gone out, and a bounded FIFO
  with a timeout for frames that must not be replaced or reordered. The queue's accounting
  is exact at every moment: produced = sent + superseded + dropped + expired + pending. It
  also keeps the counters of every cyclic slot (`can_txq_slot_stats()`: produced = sent +
  superseded + pending per slot), which the node's statistics report per message under
  `telemetry.messages`; the bus tests account for the status frame's values with those of its
  slot (`fcn_tools.bus.status_queue_counts`).
- **Abort.** `plat_can_abort_tx()` takes back the frames that were loaded before the call, as
  a mailbox abort request does on a real controller, and none that are loaded after it,
  however soon. On the host, a request travels to its mailbox through a ring. Each request
  carries its submission order, and the hardware thread aborts only those made before the
  abort ([posix_can.c](../platform/posix/posix_can.c)).
- **Bus off.** The queue has the mailboxes emptied, keeps accepting frames under the rules
  above, and asks for recovery after a hold-off that doubles with every further bus-off up to
  a limit and resets once the node has stayed on the bus for a while.
- **Faults without bus off.** A node that nobody acknowledges, or that sits on a bus held
  dominant, never goes bus off; the controller just keeps a frame in its mailbox. The queue
  therefore also calls frames back from the mailboxes when they have gone stale there: when
  a cyclic message publishes a new value while its previous value is still in a mailbox, and
  when an event frame has been in a mailbox for its timeout. The old value is then counted as
  superseded and the event frame as expired, and the first frame on the bus after the fault
  is the current value, not one from when the fault began (`recall_requests` in the node's
  statistics counts these call-backs).

## What the host adds to the timing

The model's times are exact; when the host carries them out is not. The hardware thread
measures how late it is in three places and reports the figures in the node's statistics
(`can.pacing`) and in `can.status`. Measuring does not change the model's times.

- *Pacing*: a transmitted frame is written to the transport when the thread wakes up at the
  frame's modelled end of frame. The lag is the time from that end of frame to the write.
- *Wake-up*: a pass of the thread that serves a deadline it slept until is late by the time
  from the deadline to the start of the pass. Every host stall while the model had something
  due shows here, whatever is on the bus.
- *Receive*: a received frame reaches the receive FIFO late by the time from its modelled end
  of frame to the delivery.

The pacing lag alone does not show a stall during which a frame of the node waited for the
bus, for example behind received frames. When the thread wakes up late, the model moves the
start of a frame that waits for the bus to the time of the wake-up (`late_resyncs` counts
these moves). That frame's end of frame is then on time again, and the stall becomes part of
the time the frame waited for the bus. The wake-up lag shows such a stall, and so does the
receive lag of a received frame that was on the bus during it
(`test_a_host_stall_shows_in_the_wake_up_and_receive_lag` in
[test_node_errors.py](../tests/system/test_node_errors.py)). That test can only show that the
figures are at least as large as the stall: on the real clock the host decides how late the
thread is. [test_posix_can.c](../tests/platform/test_posix_can.c) is linked with
`-Wl,--wrap=posix_monotonic_ns` and holds the controller's clock, so that the test decides it:
a pass of the thread starts at a time the test chose and runs for a time the test chose (every
reading of the clock after the first one of the pass is that much later). There a pass that
starts late by a known time has to report exactly that wake-up lag, and the frame it writes
that lag plus the pass's run time as its pacing lag. Three deadlines are served late by three
different times, the second the latest, so that the mean and the largest lag differ, and the
largest is set by a later sample and kept when a smaller one follows. A pass that starts
before its deadline is late for nothing; the thread has to ask to sleep from the end of its
pass until its deadline, and not at all when the pass ended after it (`-Wl,--wrap=ppoll`;
`test_the_wake_up_lag_is_exactly_how_late_the_test_made_the_thread`). A pass that starts
exactly at its deadline serves it, with a lag of 0
(`test_a_pass_that_starts_exactly_at_its_deadline_serves_it_with_no_lag`).

A stall of the node's tasks for more than 6 ticks at a stretch shows in the tick. The tick code
([posix_tick.c](../platform/posix/posix_tick.c)) makes up a lag of up to 6 ticks and gives up
all but one tick of a longer one, and `ticks_dropped` in `can.status` is its count of the ticks
given up so far: the count the node's statistics report at the end as `tick.dropped`. The reply
has it together with `rx_fifo_overruns`, so a test can count both from the same moment: the
receive-path test of
[bug-log entry 007](bug-log.md#007-the-receive-task-took-fewer-frames-per-tick-than-a-full-1-mbits-bus-delivers)
judges the receive FIFO's losses in its window by the ticks dropped from the window's start on,
and by the ticks its receive task woke up late after a cut batch (`rx_ticks_missed` in
`can.driver` of the statistics, phase 8). The statistics also count the ticks made up
(`tick.catch_ups`) and the raises skipped at a tick boundary because a made-up tick had turned
out one too many, the tick it replaced being only late (`tick.give_backs`,
[bug-log entry 011](bug-log.md#011-a-tick-made-up-for-a-late-one-kept-the-count-a-tick-ahead-of-the-clock));
neither is a dropped tick, and neither shows in `ticks_dropped`.
`test_a_short_stall_is_made_up_tick_by_tick` in [test_smoke.py](../tests/system/test_smoke.py)
stops the node ten times for 4 ms, which leaves the count at least two ticks behind, and checks
that each stall that gave up no tick (`ticks_dropped` unchanged) made up at least one: a lower
bound, because a busy host makes the node make up ticks of its own.

### The bus-off trace

The lateness figures above are maxima and means over a run. To tell, step by step, what the
model fixed from what the host added on a way into bus off and out again, the hardware thread
also keeps a trace ([posix_can_trace.h](../platform/posix/posix_can_trace.h)), read with
`can.trace` and `fcn_tools.simctl.SimControl.can_trace()`. Each record has two times on
`CLOCK_MONOTONIC`: the model's (`model_ns`) and the start of the thread's pass that carried the
step out (`pass_ns`), the error state and counters after the step, the model's count of
destroyed transmission attempts, and the number of frames the node has transmitted
(`frames`). The thread records:

| Kind | When | `model_ns` |
|---|---|---|
| `state` | a change of the error state | the model's time of the change |
| `counters` | a pass that ended with error counters other than those of the last record: the transmit error counter's way up, attempt by attempt as far as the passes resolve it, with the model's count of destroyed attempts | the pass's |
| `restart` | the driver's request to recover, served: rule 12's count starts here | the pass's |
| `first_tx` | the first frame transmitted after a recovery from bus off, with its start of frame, the time it entered its mailbox and its number among the node's frames (`frames`), by which an observer that heard every frame finds it without comparing clocks | its end of frame |
| `fault`, `inject_tx`, `inject_rx` | `can.fault`, `can.inject` | the pass's |

Nothing is recorded on a healthy bus, where the counters stay at 0, so the node's normal
operation costs one comparison of the two counters per pass and one increment per transmitted
frame. A record is a copy of 64 bytes into a ring of 256 that reads no clock (the pass's time is
taken already), makes no system call and takes no lock; a way into bus off and out again adds
a few dozen (at most one `counters` record per destroyed attempt). Adding one (`posix_can_trace_add()`) took 2.37 to 3.37 ns in the release build and 3.55 to
3.60 ns under ASan, three runs each of a million records added in a loop by
`test_posix_can_trace` on 2026-11-22 (pilot runs on a machine shared with other work, load
average 2.5; the test prints the figure, `ctest -R platform_posix_can_trace -V`), next to a
recovery of 1.4 to 11.3 ms and a hold-off of 100 ms. The application never sees the trace.

tests/platform/test_posix_can.c checks a whole way against the real hardware thread: the
counter on the rules attempt by attempt, error passive at 128 and bus off at 256 after 24
attempts, the 416 bit times from error passive to bus off, the recovery 128 x 11 bit times after
the served request to the nanosecond, and the first frame's times and number equal to those
its outcome gave the driver. bench/bus_off.py is the trace's user.

In its final run ([results/bus_off.json](../results/bus_off.json): over UDP, 100 trials of a
short and 100 of 32 destroyed transmissions at each of 500, 125 and 1000 kbit/s, none repeated)
the model's figures are those of the tests: every recovery took 1408 bit times (2.816, 11.264
and 1.408 ms), also at each of the 7 bus offs of the persisting short per bit rate; a short took
the controller bus off after 24 destroyed attempts and the injected errors after 32, in every
trial; and error passive to bus off under a short, the model's figure only in a trial that no
host time entered (no late pass counted, a whole number of bit times;
[docs/measurements.md](measurements.md#bus_off-the-way-into-bus-off-and-the-recovery)), was 416
bit times in each of the 291 such trials (96, 100 and 95 at 500, 125 and 1000 kbit/s). The
other nine had a late pass of the hardware thread counted (`late_resyncs` 1, in one of them 2):
six took 416 bit times all the same (four at 500 kbit/s, two at 1000 kbit/s), three at
1000 kbit/s 542, 569 and 571, which are not the model's. The hold-off, the node's policy on its
tick, was 100 to 101 ms in the trials,
and under the persisting short it went 100, 200, 400, 800, 1600, 1600 and 1600 ms, each at
most 0.919 ms above. The host's part from the bus off to the driver's log line had medians of
0.045 to 0.075 ms per bit rate and fault, and a longest of 0.523 ms.
