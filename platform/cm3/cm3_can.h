/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The CAN controller of the Cortex-M3 build (plat_can.h, cm3_can.c): a stand-in, because QEMU's
 * AN385 has no CAN controller (and QEMU's CAN devices need a PCI bus the board lacks). It stands
 * for a controller on a bus that acknowledges every frame and carries nothing else.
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
 *  - Always error active, TEC and REC 0, no STATE event. plat_can_rx() never returns a frame;
 *    plat_can_request_restart() does nothing (there is no bus off to recover from).
 *  The times of an event are plat_time_ns() when the frame was loaded (submit_ns) and when the
 *  interrupt completed it (start_ns, eof_ns): no bit timing is modelled.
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
 * THE LINK'S RECEIVE SIDE. UART1 also receives: its receive interrupt (IRQ 2, CM3_PRIO_CAN,
 * UART1_RX_Handler) cuts the bytes into cm3_link.h's packets with cm3_link_decoder_push() and
 * counts them, whole packets in link_rx_packets and bad blocks in link_bad. Nothing acts on a
 * packet yet: the controller above stays the stand-in, and with UART1 a file (no bridge) nothing
 * is received. Until the epoch gate is applied, a whole packet of the node's own direction
 * (FRAME_OUT, ONLINE, SIM_DONE) counts in link_rx_packets too, not yet as bad.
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

/** Bytes the mirror's ring holds. */
#define CM3_CAN_MIRROR_RING_BYTES 2048U

/** The stand-in's counts since cm3_can_start(). Words are only ever appended, so that a reader
 *  of the first ones (tools/fcn_tools/cm3node.py) stays right. */
typedef struct {
    uint32_t tx_done;         /**< frames completed with TX_DONE (and mirrored, or dropped) */
    uint32_t tx_aborted;      /**< frames completed with TX_ABORTED */
    uint32_t tx_refused;      /**< plat_can_tx() calls refused: 8 frames outstanding */
    uint32_t mirror_dropped;  /**< packets the mirror's ring had no room for */
    uint32_t link_rx_packets; /**< whole packets UART1 received (CM3_LINK_PACKET) */
    uint32_t link_bad;        /**< bad blocks UART1 received (cm3_link_is_bad()) */
} cm3_can_stats_t;

/** Start the stand-in: the event FIFO, IRQ 31, UART1 for the mirror and its transmit interrupt,
 *  and UART1's receiver and its interrupt. Call once, from main(), before app_start(). */
void cm3_can_start(void);

/** The counts. Any context. */
void cm3_can_stats(cm3_can_stats_t *out);

/** IRQ 31, the controller's interrupt (THE CONTRACT). */
void IRQ31_Handler(void);

/** UART1's transmit interrupt (IRQ 3): the mirror's drain. */
void UART1_TX_Handler(void);

/** UART1's receive interrupt (IRQ 2): the link's bytes into counted packets. */
void UART1_RX_Handler(void);

#endif /* FCN_CM3_CAN_H */
