/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The CAN controller of the Cortex-M3 build (plat_can.h, cm3_can.c): lib/can's controller model
 * (can_ctrl.h), run in the guest's interrupts, because QEMU's AN385 has no CAN controller (and
 * QEMU's CAN devices need a PCI bus the board lacks). The model is the one the host's driver
 * glue runs (platform/posix/posix_can.c), at CM3_CAN_BITRATE, the host's default: frames take
 * their bus time, go out in arbitration order and are acknowledged as the model decides. The
 * frames of the other participants, which a host bridges to UART1, reach the model's wire and
 * are delivered by it (THE LINK'S RECEIVE SIDE), as on the host. Without a bridge none come, and
 * the model sees a lone node whose frames it acknowledges.
 *
 * THE CONTRACT of plat_can.h, kept:
 *  - PLAT_CAN_TX_MAILBOXES (8) mailboxes; plat_can_tx() refuses a frame while 8 accepted frames
 *    have not had their event taken.
 *  - Every accepted frame gets exactly one event: TX_DONE once the model has transmitted it,
 *    TX_ABORTED for one that is not a valid CAN frame (at once, the model refuses it) or that
 *    plat_can_abort_tx() removed. The frames go out in bus order, by arbitration key
 *    (can_frame_arbitration_key()) and then in the order they were loaded.
 *  - plat_can_abort_tx() takes the frames loaded before it, and only those: the ones the model
 *    holds through can_ctrl_tx_abort_all() (a frame on the wire completes, or is aborted if its
 *    attempt fails), the ones loaded but not yet handed to the model by their load serial, as
 *    posix_can.c does.
 *  - The error state, TEC and REC are the model's; a change of state is a STATE event, and of
 *    changes the driver did not take in time the latest is told (posix_can.c's rule: state events
 *    fill the FIFO only up to 64 - 8 entries). plat_can_request_restart() asks the model to
 *    recover from bus off.
 *  - plat_can_rx() returns the frames the model delivered (THE LINK'S RECEIVE SIDE), in the
 *    order UART1 received them, from a FIFO of PLAT_CAN_RX_FIFO_DEPTH (512) entries, lib/ring's
 *    SPSC ring; a frame that finds it full is lost and counted (rx_fifo_overruns, in the counts
 *    and in plat_can_get_status()).
 *  The times are the model's: of TX_DONE, submit_ns when the pass handed the frame to the model,
 *  start_ns and eof_ns its start and end of frame on the modelled bus; of a received frame,
 *  eof_ns its end of frame on the modelled bus.
 *
 * THE PASS. Every entry point of the model runs at CM3_PRIO_CAN and ends in one pass, at
 * plat_time_ns(): IRQ 31, pended through ISPR0 by plat_can_tx(), plat_can_abort_tx(),
 * plat_can_request_restart() and cm3_can_sim() (no device drives IRQ 31 on the AN385, cm3_regs.h),
 * TIMER1 (IRQ 9), a one-shot, and UART1's receive interrupt (IRQ 2) once it has handed the model
 * the frames it read or queued a SIM. A pass, in posix_can.c's order: (1) a pending abort; (2) a
 * pending restart; (3) the simulation commands queued since the last pass (THE SIMULATION), at the
 * pass's time; (4) the mailboxes loaded since the last pass into the model, in load order, at the
 * pass's time (the model's time never goes back); (5) the model's actions due now: TX_COMPLETE
 * becomes the mirror's packet and TX_DONE, RX_DELIVER a frame in the receive FIFO, STATE_CHANGED a
 * STATE event (posix_can.c's rule, THE CONTRACT), TX_ABORTED its event; (6) the status
 * plat_can_get_status() reads is published; then the SIM_DONEs of step 3's commands, and the next
 * ONLINE, if one is due (THE EPOCH); (7) TIMER1 is armed for the earliest time one of its users
 * needs a pass, the model's can_ctrl_next_wakeup() and, while no SYNC has come, the next ONLINE,
 * never more than 50 ms ahead, unless it is armed for no later already (that expiry comes first);
 * (8) if events were pushed or frames delivered, the driver's ISR is called with
 * PLAT_CAN_IRQ_EVENT, PLAT_CAN_IRQ_RX or both (rx_irqs counts the calls with PLAT_CAN_IRQ_RX), and
 * the pass yields if it woke a task. The events go into a FIFO of PLAT_CAN_EVENT_FIFO_DEPTH (64)
 * entries, lib/ring's single-producer single-consumer ring, which never refuses an outcome (at most
 * 8 are outstanding).
 *
 * THE MIRROR. Every frame completed with TX_DONE, the frames the bus carried, is written to
 * UART1 as one packet, so that the node's telemetry can be decoded offline with dbc/fcn.dbc and
 * checked with the E2E decoders (tools/fcn_tools/canmirror.py). The packet is cm3_link.h's
 * FRAME_OUT, made by cm3_link_encode(); before encoding it is 18 bytes:
 *
 *     0       type     CM3_CAN_MIRROR_TX (0x01, CM3_LINK_FRAME_OUT): a frame the node
 *                      transmitted
 *     1..16   frame    the 16-byte layout of the UDP bus (platform/posix/can_backend.h):
 *                      can_id little-endian (bits 0..28 the identifier, bit 30 remote
 *                      request, bit 31 extended identifier), length 0..8, three zero bytes,
 *                      8 data bytes, those past the length zero
 *     17      crc      CRC-8/SAE-J1850 (lib/crc: init 0xFF, xorout 0xFF) of bytes 0..16
 *
 * encoded with COBS (Cheshire and Baker, 1999), which leaves no zero byte in it, and followed
 * by one zero byte, the delimiter: 20 bytes on the wire per frame. A reader that starts in the
 * middle of the stream skips to the first zero byte. The mirror's bytes go through a ring of
 * CM3_CAN_MIRROR_RING_BYTES drained by UART1's transmit interrupt (IRQ 3, CM3_PRIO_UART); a
 * packet that does not fit is dropped whole and counted (cm3_can_stats()), so the counters of
 * the telemetry show the gap.
 *
 * AT A RESET. plat_reset() masks every interrupt, so the transmit interrupt no longer empties
 * the ring: what it still holds would be lost with the reset, among it, at an ECUReset, the
 * positive response 51 01 whose transmission was the reset's signal (app/diag.h, ECURESET).
 * The node's reset report therefore empties it first, polled (cm3_can_flush_bounded()). QEMU
 * takes a byte at once while the host's end reads; a host that stopped reading leaves UART1
 * full, so the flush waits for room only until CM3_CAN_FLUSH_BOUND_MS after its start and
 * counts what it could not send (wire_tx_cut_at_reset), rather than wait until the watchdog
 * resets the node and the reset's cause becomes WATCHDOG.
 *
 * THE EPOCH. UART1's connection to the host survives a reset of the board (QEMU keeps the
 * character device), so bytes the host wrote for one start of the node would reach the next.
 * Each start therefore names itself with a nonce (the retained cell's reset count XOR the low
 * 32 bits of plat_time_ns()) and acts on nothing it receives before the host answers with SYNC
 * of that nonce (cm3_link.h, THE EPOCH GATE). cm3_can_start() queues a lone delimiter, so that a
 * packet the reset cut short cannot swallow what follows, and then ONLINE(nonce), both before it
 * enables any interrupt that writes to the ring (cm3_can.c, THE START-UP RULE). ONLINE is
 * repeated every CM3_CAN_ONLINE_REPEAT_MS until SYNC, in a pass, on the TIMER1 one-shot the
 * model's wake-ups share (one of its users): the bridge's first SYNC may wait behind a backlog
 * of the connection, and a host that connects late must still hear one. Without a bridge (UART1
 * a file) no SYNC comes: the node repeats ONLINE for as long as it runs, and transmits as ever.
 *
 * THE LINK'S RECEIVE SIDE. UART1 also receives: its receive interrupt (IRQ 2, CM3_PRIO_CAN,
 * UART1_RX_Handler) cuts the bytes into cm3_link.h's packets with cm3_link_decoder_push() and
 * hands each block to the gate. A packet of the node's own direction (FRAME_OUT, ONLINE,
 * SIM_DONE) counts in link_bad, open or not: an echo. Before SYNC every other block, whole or
 * not, counts in rx_before_sync; the SYNC that opens the gate counts in link_synced and stops the
 * repeats. Once open, a FRAME_IN or SIM counts in link_rx_packets and a bad block in link_bad,
 * as does a FRAME_IN whose layout breaks the rules of cm3_link_layout_to_frame() (the checks of
 * the host's UDP bus): no bus could have carried it. The frame of every other FRAME_IN is handed
 * to the model's wire with can_ctrl_wire_rx() at plat_time_ns() when its packet ended, as
 * posix_can.c hands in a frame its transport read, and once the packets of one entry of the
 * interrupt are read, the interrupt ends in a pass (THE PASS). The model puts the frame on its
 * bus, where it arbitrates against the node's own frames and occupies the bus for its bit time,
 * and delivers it at its end of frame (model_rx_frames): the pass puts it into the receive FIFO
 * (rx_delivered, or rx_fifo_overruns if it is full) and calls the driver's ISR with
 * PLAT_CAN_IRQ_RX, as a controller interrupts for a receive FIFO that is not empty: the driver,
 * ISO-TP and UDS above take the frames as on the host. A frame that passed on a free bus ends at
 * its arrival and is delivered by the receive interrupt's own pass, and those frames count in
 * link_rx_delivered too: the passes of the other entry points would deliver them as well, only
 * later, so that count is what shows the receive interrupt's pass. A frame the model refuses is
 * lost and counted by it, as on the host: wire_overruns when its wire queue (CAN_CTRL_WIRE_QUEUE,
 * 64 frames) is full, rx_lost_fault under a bus fault or while the node is bus off. The queue
 * fills only if more than 64 frames arrive faster than the bus carries them: for the tests'
 * frames, about 0.16 ms each on the bus, a sustained link rate above about 120 kB/s (20 bytes a
 * frame), about four times the fastest the link was measured at (32 kB/s on one laptop, an
 * unrecorded measurement), so in the tests it never fills (wire_overruns is asserted 0); nor does
 * the receive FIFO (its 512 entries hold more than the 500 frames of the largest burst a test
 * writes), so rx_fifo_overruns stays unexercised on the target. A SIM goes to THE SIMULATION.
 *
 * THE SIMULATION. A SIM (cm3_link.h) controls the bus and the controller's silicon as the host
 * node's simulation control does (platform/posix/posix_can.c, can.status, can.fault and
 * can.inject): the bridge's sim port turns those commands into SIMs. lib/ and app/ can neither
 * send nor see one; a product's link would not have them. UART1's receive interrupt queues each
 * SIM the gate delivers (CM3_CAN_SIM_QUEUE of them, and the interrupt then ends in a pass), and
 * cm3_can_sim() queues one from a task. Step 3 of the pass carries them out in order, at the
 * pass's time: CM3_LINK_SIM_STATUS changes nothing; CM3_LINK_SIM_FAULT sets the bus fault
 * (can_ctrl_set_fault(), arg 0 to 3); CM3_LINK_SIM_INJECT_TX and _RX destroy the next arg
 * transmission attempts or received frames (can_ctrl_inject_tx_errors(), _rx_errors(), arg at
 * least 1, as the host refuses 0). Anything else is refused, and so is a SIM that finds the
 * queue full (answered at once by the receive interrupt). Each is answered with a SIM_DONE, after
 * step 6, so that it shows the controller after the pass: its id and op, ok 1 (carried out) or
 * 0 (refused), the model's state, the fault as last set, TEC and REC, then 12 counts cut to 32
 * bits: the model's tx_frames, tx_attempts_failed, tx_aborted, rx_frames, rx_errors,
 * rx_lost_fault, wire_overruns, bus_off_events and late_resyncs, and the driver's
 * rx_fifo_overruns, link_bad and rx_before_sync. The node reacts to what follows through its
 * driver, as it would to a real bus (STATE events, TX_DONE withheld, bus off). posix_can.c takes
 * its commands before the driver's requests in a pass; here they come after the abort and the
 * restart, which only changes which of two requests of the same pass comes first. A FRAME_IN goes
 * to the model as soon as its packet ends, a SIM at the pass that ends the receive interrupt's
 * entry, so within one entry a frame can overtake an earlier SIM. Under QEMU an entry reads few
 * bytes (its UART takes the next byte from its character device only once the guest has read
 * one, cm3_regs.h), so the order holds packet by packet as QEMU delivers them. For the same
 * reason a SIM of the link does not find the queue full: every entry that queued one ends in a
 * pass, which empties it, and a full queue needs 9 SIMs, 90 bytes, read in one entry. That
 * refusal is defensive and unexercised on the target; the queue's bound is tested through
 * cm3_can_sim() (tests/cm3/can_selftest.c).
 */
#ifndef FCN_CM3_CAN_H
#define FCN_CM3_CAN_H

#include <stdbool.h>
#include <stdint.h>

#include "cm3_link.h"
#include "plat_can.h"

/** The bit rate of the modelled bus, bit/s: the host's default (platform/posix/node_main.c). */
#define CM3_CAN_BITRATE 500000U

/** The packet type of a transmitted frame (THE MIRROR, byte 0). */
#define CM3_CAN_MIRROR_TX CM3_LINK_FRAME_OUT

/** Bytes of a packet before encoding, and on the wire with COBS's byte and the delimiter. */
#define CM3_CAN_MIRROR_PACKET (CM3_LINK_LAYOUT_BYTES + 2U)
#define CM3_CAN_MIRROR_WIRE   (CM3_LINK_LAYOUT_BYTES + CM3_LINK_OVERHEAD)

/** Bytes the mirror's ring holds: 409 FRAME_OUTs, about 1.2 s of node A's telemetry, for the
 *  times the host's end of UART1 cannot take the bytes at once (its reader paused, the
 *  connection's buffers full). A power of two. */
#define CM3_CAN_MIRROR_RING_BYTES 8192U

/** How long cm3_can_flush_bounded() may wait for room on UART1 in all, from its start: well
 *  inside what the watchdog leaves a node that kicked it within its last health period
 *  (APP_WDG_TIMEOUT_MS 500, APP_HEALTH_PERIOD_MS 100), so that the reset's cause stays the
 *  caller's. */
#define CM3_CAN_FLUSH_BOUND_MS 100U

/** The controller's counts since cm3_can_start(). Words are only ever appended, so that a reader
 *  of the first ones (tools/fcn_tools/cm3node.py) stays right. The model's counts are its 64-bit
 *  ones cut to their low 32 bits, as the pass last published them. */
typedef struct {
    uint32_t tx_done;          /**< frames completed with TX_DONE (and mirrored, or dropped) */
    uint32_t tx_aborted;       /**< frames completed with TX_ABORTED */
    uint32_t tx_refused;       /**< plat_can_tx() calls refused: 8 frames outstanding */
    uint32_t mirror_dropped;   /**< packets the ring had no room for: frames, or an ONLINE */
    uint32_t link_rx_packets;  /**< packets the gate delivered, after SYNC: SIMs, and FRAME_INs
                                    that hold a frame of the bus */
    uint32_t link_bad;         /**< bad blocks and FRAME_INs that hold no frame, after SYNC; the
                                    node's own types at any time */
    uint32_t rx_before_sync;   /**< blocks before SYNC(nonce), whole or not, but for the node's
                                    own types: stale */
    uint32_t link_onlines;     /**< ONLINE packets put into the ring (THE EPOCH) */
    uint32_t link_synced;      /**< 1 once the SYNC of this start's nonce came, 0 before */
    uint32_t rx_delivered;     /**< received frames the model delivered into the receive FIFO */
    uint32_t rx_fifo_overruns; /**< received frames lost: the receive FIFO was full */
    uint32_t rx_irqs;          /**< calls of the driver's ISR with PLAT_CAN_IRQ_RX */
    uint32_t wire_tx_drained_at_reset; /**< bytes cm3_can_flush_bounded() sent (AT A RESET) */
    uint32_t wire_tx_cut_at_reset;     /**< bytes it left in the ring: UART1 had no room for
                                            them within CM3_CAN_FLUSH_BOUND_MS */
    uint32_t model_tx_frames;          /**< the model's tx_frames: frames it transmitted */
    uint32_t tx_attempts_failed;       /**< the model's tx_attempts_failed */
    uint32_t late_resyncs;        /**< the model's late_resyncs: a pass came more than one frame
                                       time late (TIMER1's latency is enough; no stall measure) */
    uint32_t state_changes;       /**< STATE_CHANGED actions of the model */
    uint32_t state_events_merged; /**< of those, the ones the event FIFO had no room for */
    uint32_t passes;              /**< passes, from every entry point */
    uint32_t timer_wakeups;       /**< TIMER1's one-shots that fired */
    uint32_t model_rx_frames;     /**< the model's rx_frames: received frames it delivered */
    uint32_t wire_overruns;       /**< the model's wire_overruns: received frames lost, its wire
                                       queue full */
    uint32_t rx_lost_fault;       /**< the model's rx_lost_fault: received frames lost to a bus
                                       fault or to bus off */
    uint32_t link_rx_delivered;   /**< of rx_delivered, the frames delivered by the pass of UART1's
                                       receive interrupt (THE LINK'S RECEIVE SIDE) */
    uint32_t sim_applied;         /**< simulation commands carried out (THE SIMULATION) */
    uint32_t sim_refused;         /**< simulation commands refused: unknown, out of range, or a
                                       SIM of the link with no room in the queue */
    uint32_t bus_off_events;      /**< the model's bus_off_events: times the node went bus off */
} cm3_can_stats_t;

/** Simulation commands one pass can take: those queued between two passes (THE SIMULATION). */
#define CM3_CAN_SIM_QUEUE 8U

/** The time between two ONLINEs while no SYNC has come (THE EPOCH). */
#define CM3_CAN_ONLINE_REPEAT_MS 200U

/** Start the controller: the event FIFO, the receive FIFO, the model, the epoch (its first
 *  packets, and TIMER1 armed for the next), IRQ 31, UART1 for the mirror and its transmit
 *  interrupt, and UART1's receiver and its interrupt. Call once, from main(), after
 *  cm3_retained_open() and cm3_time_start(), before app_start(). */
void cm3_can_start(void);

/** The counts. Any context. */
void cm3_can_stats(cm3_can_stats_t *out);

/** Send what the mirror's ring holds to UART1, polled, waiting for room on UART1 until
 *  CM3_CAN_FLUSH_BOUND_MS after the call; what is left then stays unsent (AT A RESET). Counts
 *  both. With every interrupt masked only (plat_reset()'s report): the transmit interrupt must
 *  not run meanwhile, as it is the ring's other consumer. */
void cm3_can_flush_bounded(void);

/** A simulation command (THE SIMULATION) from a task, for a test program that has no link:
 *  `op` is one of CM3_LINK_SIM_*, `arg` its argument. It is carried out, or refused, by the next
 *  pass, which answers it on UART1 with a SIM_DONE whose id counts the calls that queued a
 *  command, from 0 (modulo 256), and counts it in sim_applied or sim_refused. False, and nothing
 *  queued, answered or counted, if the queue is full. Not used by the node: its commands come
 *  over the link. */
bool cm3_can_sim(uint8_t op, uint32_t arg);

/** IRQ 31, the controller's interrupt for the task side's requests (THE PASS). */
void IRQ31_Handler(void);

/** TIMER1 (IRQ 9): the controller's one-shot wake-up, for the model and the next ONLINE while no
 *  SYNC has come (THE PASS, THE EPOCH). */
void TIMER1_Handler(void);

/** UART1's transmit interrupt (IRQ 3): the mirror's drain. */
void UART1_TX_Handler(void);

/** UART1's receive interrupt (IRQ 2): the link's bytes through the epoch gate, counted; the
 *  frames of the FRAME_INs it lets through onto the model's wire, then a pass (THE LINK'S
 *  RECEIVE SIDE, THE PASS). */
void UART1_RX_Handler(void);

#endif /* FCN_CM3_CAN_H */
