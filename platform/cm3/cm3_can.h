/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The CAN controller of the Cortex-M3 build (plat_can.h, cm3_can.c): a stand-in, because QEMU's
 * AN385 has no CAN controller (and QEMU's CAN devices need a PCI bus the board lacks). It stands
 * for a controller on a bus that acknowledges every frame at once, and that brings it the frames
 * of other participants through UART1 when a host is at the other end (THE LINK'S RECEIVE SIDE).
 *
 * THE CONTRACT of plat_can.h, kept:
 *  - PLAT_CAN_TX_MAILBOXES (8) mailboxes; plat_can_tx() refuses a frame while 8 accepted frames
 *    have not had their event taken.
 *  - Every accepted frame gets exactly one event: TX_DONE for a valid frame, TX_ABORTED for one
 *    that is not a valid CAN frame or that plat_can_abort_tx() removed. The frames complete in
 *    bus order, by arbitration key (can_frame_arbitration_key()) and then in the order they were
 *    loaded, in the controller's interrupt: IRQ 31 at CM3_PRIO_CAN, pended by plat_can_tx() and
 *    plat_can_abort_tx() through ISPR0 (no device drives IRQ 31 on the AN385, cm3_regs.h). The
 *    interrupt puts the events into a FIFO of PLAT_CAN_EVENT_FIFO_DEPTH (64) entries, lib/ring's
 *    single-producer single-consumer ring, which never fills (at most 8 events are outstanding),
 *    calls the driver's ISR with PLAT_CAN_IRQ_EVENT and yields if the ISR woke a task.
 *  - plat_can_abort_tx() marks the frames loaded before it, by their load serial, as
 *    posix_can.c does: only those are aborted, and only if the interrupt has not completed them
 *    yet (it runs as soon as no critical section holds it off, so most are TX_DONE already).
 *  - Always error active, TEC and REC 0, no STATE event; plat_can_request_restart() does
 *    nothing (there is no bus off to recover from).
 *  - plat_can_rx() returns the frames UART1 received from the bus (THE LINK'S RECEIVE SIDE), in
 *    their order, from a FIFO of PLAT_CAN_RX_FIFO_DEPTH (512) entries, lib/ring's SPSC ring; a
 *    frame that finds it full is lost and counted (rx_fifo_overruns, in the counts and in
 *    plat_can_get_status()).
 *  The times of an event are plat_time_ns() when the frame was loaded (submit_ns) and when the
 *  interrupt completed it (start_ns, eof_ns); a received frame's eof_ns is plat_time_ns() when
 *  its packet ended on UART1: no bit timing is modelled.
 *
 * THE MIRROR. Every frame completed with TX_DONE, the frames the bus "carried", is written to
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
 * repeated every CM3_CAN_ONLINE_REPEAT_MS until SYNC, on timer 1 (IRQ 9, CM3_PRIO_CAN) as a
 * one-shot that its interrupt arms again: the bridge's first SYNC may wait behind a backlog of
 * the connection, and a host that connects late must still hear one. Without a bridge (UART1 a
 * file) no SYNC comes: the node repeats ONLINE for as long as it runs, and transmits as ever.
 *
 * THE LINK'S RECEIVE SIDE. UART1 also receives: its receive interrupt (IRQ 2, CM3_PRIO_CAN,
 * UART1_RX_Handler) cuts the bytes into cm3_link.h's packets with cm3_link_decoder_push() and
 * hands each block to the gate. A packet of the node's own direction (FRAME_OUT, ONLINE,
 * SIM_DONE) counts in link_bad, open or not: an echo. Before SYNC every other block, whole or
 * not, counts in rx_before_sync; the SYNC that opens the gate counts in link_synced and stops the
 * repeats. Once open, a FRAME_IN or SIM counts in link_rx_packets and a bad block in link_bad,
 * as does a FRAME_IN whose layout breaks the rules of cm3_link_layout_to_frame() (the checks of
 * the host's UDP bus): no bus could have carried it. The frame of every other FRAME_IN goes
 * straight into the receive FIFO (rx_delivered, or rx_fifo_overruns if it is full), and once
 * the packets of one entry of the interrupt are read, the driver's ISR is called with
 * PLAT_CAN_IRQ_RX (rx_irqs), as a controller interrupts for a receive FIFO that is not empty:
 * the driver, ISO-TP and UDS above take the frames as on the host. No test fills the FIFO (its
 * 512 entries hold more than the 500 frames of the largest burst a test writes), so
 * rx_fifo_overruns stays unexercised on the target. The stand-in delivers what the bus
 * carried as it is, with no arbitration against its own frames and no error counting; lib/can's
 * controller model is to take that over. A SIM is only counted.
 */
#ifndef FCN_CM3_CAN_H
#define FCN_CM3_CAN_H

#include <stdint.h>

#include "cm3_link.h"
#include "plat_can.h"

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

/** The stand-in's counts since cm3_can_start(). Words are only ever appended, so that a reader
 *  of the first ones (tools/fcn_tools/cm3node.py) stays right. */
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
    uint32_t rx_delivered;     /**< received frames put into the receive FIFO */
    uint32_t rx_fifo_overruns; /**< received frames lost: the receive FIFO was full */
    uint32_t rx_irqs;          /**< calls of the driver's ISR with PLAT_CAN_IRQ_RX */
    uint32_t wire_tx_drained_at_reset; /**< bytes cm3_can_flush_bounded() sent (AT A RESET) */
    uint32_t wire_tx_cut_at_reset;     /**< bytes it left in the ring: UART1 had no room for
                                            them within CM3_CAN_FLUSH_BOUND_MS */
} cm3_can_stats_t;

/** The time between two ONLINEs while no SYNC has come (THE EPOCH). */
#define CM3_CAN_ONLINE_REPEAT_MS 200U

/** Start the stand-in: the event FIFO, the receive FIFO, the epoch (its first packets, timer 1
 *  for the repeats), IRQ 31, UART1 for the mirror and its transmit interrupt, and UART1's
 *  receiver and its interrupt. Call once, from main(), after cm3_retained_open() and
 *  cm3_time_start(), before app_start(). */
void cm3_can_start(void);

/** The counts. Any context. */
void cm3_can_stats(cm3_can_stats_t *out);

/** Send what the mirror's ring holds to UART1, polled, waiting for room on UART1 until
 *  CM3_CAN_FLUSH_BOUND_MS after the call; what is left then stays unsent (AT A RESET). Counts
 *  both. With every interrupt masked only (plat_reset()'s report): the transmit interrupt must
 *  not run meanwhile, as it is the ring's other consumer. */
void cm3_can_flush_bounded(void);

/** IRQ 31, the controller's interrupt (THE CONTRACT). */
void IRQ31_Handler(void);

/** UART1's transmit interrupt (IRQ 3): the mirror's drain. */
void UART1_TX_Handler(void);

/** UART1's receive interrupt (IRQ 2): the link's bytes through the epoch gate, counted; the
 *  frames it delivers into the receive FIFO, then one call of the driver's ISR with
 *  PLAT_CAN_IRQ_RX (THE LINK'S RECEIVE SIDE). */
void UART1_RX_Handler(void);

/** Timer 1's interrupt (IRQ 9): the next ONLINE while no SYNC has come (THE EPOCH). */
void TIMER1_Handler(void);

#endif /* FCN_CM3_CAN_H */
