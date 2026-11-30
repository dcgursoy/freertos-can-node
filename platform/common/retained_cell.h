/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The retained-RAM cell (plat_retained.h) as data: how a start judges the cell it finds, seals
 * and initialises it, takes the bootloader's hand-off out of it and prepares it for the run, and
 * how the hand-off is encoded into the reserved words and decoded from them. What the cell holds
 * and when it counts as a power-on is described in plat_retained.h.
 *
 * Every platform has the same cell and the same rules, so this is the one implementation of
 * them; a platform only provides the memory: on the host a file that the node maps
 * (platform/posix/posix_retained.c), on a target a no-init RAM section. Pure C11: no host header,
 * no allocation, no lock; each function works on the cell it is given. The verdicts are fixed
 * strings, compared by their text.
 *
 * Built by both platforms and unit-tested on the host and on the Cortex-M3 in QEMU
 * (tests/unit/test_retained_cell.c).
 */
#ifndef FCN_RETAINED_CELL_H
#define FCN_RETAINED_CELL_H

#include <stdbool.h>
#include <stdint.h>

#include "plat_retained.h"
#include "platform.h"

/** What a start found in the cell (retained_cell_open()), for the log and the statistics. */
typedef struct {
    bool open;                 /**< a cell is there (on the host: mapped) */
    plat_reset_reason_t cause; /**< plat_reset_cause() */
    uint32_t resets;           /**< resets since power-on, as the cell held them at start */
    /** Why the start is what it is: "no cell" (no file was given), "missing" (the file did
     *  not exist), "size", "magic", "version", "crc" (a cell that is not valid), "reason" (a
     *  valid cell whose reason is not one plat_reset() records), "no reset" (a valid cell that
     *  recorded no reset), "reset" (a valid cell with the reason of a reset). "missing" and
     *  "size" are the host's (a file of another size than the cell's). */
    const char *verdict;
    /** The bootloader's hand-off (plat_retained.h, THE HAND-OFF): "none" (no cell, a cell that
     *  was not valid, or reserved[0] is not PLAT_HANDOFF_MAGIC), "invalid" (the magic, but a
     *  word that breaks the rules: no hand-off) or "taken" (`handoff` holds it). */
    const char *handoff_verdict;
    bool have_handoff;           /**< handoff_verdict is "taken" */
    plat_boot_handoff_t handoff; /**< valid if have_handoff */
} retained_info_t;

/** `*info` as for a start without a cell: not open, cause PLAT_RESET_POWER_ON, no resets,
 *  verdict "no cell", no hand-off. */
void retained_info_no_cell(retained_info_t *info);

/**
 * Open the cell `cell` for this run, as plat_retained.h says: judge it, take a hand-off of the
 * bootloader out of a cell that is intact (magic, version, size and CRC right, whatever its
 * reason), whatever the reason, zeroing its four words, and then prepare it: a cell that is not
 * valid, or that recorded no reset, is written afresh (retained_cell_initialise()); a valid one
 * keeps its reset count and reserved words and, unless `keep_reason` is true, gets the reason
 * PLAT_RESET_POWER_ON in place of the one just read, and is sealed again. `keep_reason` is the
 * bootloader's: it leaves the reason of a reset in the cell, for the image it starts.
 *
 * `found` is NULL, or a verdict the platform has already reached about the memory itself (on the
 * host "missing" or "size": a file that was not a cell): the cell is then not read at all, has no
 * hand-off and is written afresh. Fills `*info` completely (open true). Called once per run,
 * before anything that could record a reset.
 */
void retained_cell_open(plat_retained_cell_t *cell, const char *found, bool keep_reason,
                        retained_info_t *info);

/**
 * Write `handoff` into the reserved words of `cell` (plat_retained.h, THE HAND-OFF) and seal the
 * cell. Returns false, changing nothing, for a NULL `handoff` or one that breaks the rules: only
 * a hand-off the image will take is written. The bootloader, directly before it starts the image.
 */
bool retained_cell_set_handoff(plat_retained_cell_t *cell, const plat_boot_handoff_t *handoff);

/** Take the hand-off back out of `cell`: if reserved word 0 is PLAT_HANDOFF_MAGIC, zero the four
 *  reserved words and seal the cell; the reason, the count and the rest stay as they are. */
void retained_cell_clear_handoff(plat_retained_cell_t *cell);

/**
 * Record a reset in `cell`: the reason and one more reset, sealed; for PLAT_RESET_POWER_LOSS the
 * cell is destroyed instead (every byte 0), so the next start is a power-on. Only plain loads and
 * stores of memory, so any context may call it, a signal or fault handler included.
 */
void retained_cell_note_reset(plat_retained_cell_t *cell, plat_reset_reason_t reason);

/** Why the cell is not a reset ("magic", "version", "crc", "no reset", "reason"), or NULL if it
 *  records one. Reads only. */
const char *retained_cell_judge(const plat_retained_cell_t *cell);

/** The CRC a valid cell carries: CRC-32/ISO-HDLC over every byte before `crc`. */
uint32_t retained_cell_crc(const plat_retained_cell_t *cell);

/** Store retained_cell_crc() into the cell's `crc`. */
void retained_cell_seal(plat_retained_cell_t *cell);

/** The cell as after power-on: every word 0 but the header, reason PLAT_RESET_POWER_ON,
 *  sealed. */
void retained_cell_initialise(plat_retained_cell_t *cell);

/** The four reserved words of `handoff` (THE HAND-OFF). Writes the words whatever `handoff`
 *  holds; retained_handoff_decode() says whether they are a hand-off. */
void retained_handoff_encode(const plat_boot_handoff_t *handoff,
                             uint32_t words[PLAT_RETAINED_RESERVED_WORDS]);

/**
 * Decode the four reserved words `words` of a valid cell: "taken" with `*out` filled if they
 * hold a hand-off that keeps every rule of THE HAND-OFF, "invalid" (nothing written) if word 0
 * is the magic but a rule is broken, "none" (nothing written) if word 0 is not the magic.
 */
const char *retained_handoff_decode(const uint32_t words[PLAT_RETAINED_RESERVED_WORDS],
                                    plat_boot_handoff_t *out);

/** True for the reasons plat_reset() records in the cell as they are: every reason of
 *  plat_reset_reason_t except PLAT_RESET_POWER_ON and PLAT_RESET_POWER_LOSS. */
bool retained_reason_recorded(uint32_t reason);

/** True for every reason plat_reset() accepts: the recorded ones and PLAT_RESET_POWER_LOSS. */
bool retained_reason_valid(plat_reset_reason_t reason);

/** The name of a reason as in the DBC's value table ("WATCHDOG"), "POWER_ON", or "unknown". */
const char *retained_reason_name(plat_reset_reason_t reason);

#endif /* FCN_RETAINED_CELL_H */
