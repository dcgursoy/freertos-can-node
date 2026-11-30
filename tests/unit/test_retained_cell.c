/* SPDX-License-Identifier: MIT */
/*
 * The retained-RAM cell as data (platform/common/retained_cell.h), on a cell in the test's RAM:
 * every verdict a start can reach and what it leaves in the cell, the hand-off taken out of a
 * cell (also one left from an earlier start, valid or not), the encoding of the hand-off and
 * every rule its decoding checks, and the writes of the bootloader and of a reset. The host's
 * file around it is tested in tests/platform/test_posix_retained.c; these run on the Cortex-M3 in
 * QEMU as well.
 *
 * The CRCs the tests expect were computed with Python's zlib.crc32 over the bytes of the cell,
 * which is what plat_retained.h promises a test in Python can do.
 */
#include <string.h>

#include "retained_cell.h"
#include "unity.h"

/* zlib.crc32 of a cell as after power-on: the header, every other word 0. */
#define CRC_POWER_ON 0x02678017U

/* zlib.crc32 of a cell with reason WATCHDOG, 3 resets and the hand-off HANDOFF_B_TRIAL_2. */
#define CRC_WATCHDOG_WITH_HANDOFF 0x0B069ADCU

/* Slot B as a trial, attempt 2, image 1.2.3, no event: its four words. */
static const plat_boot_handoff_t HANDOFF_B_TRIAL_2 = {.slot = 1U,
                                                      .mode = PLAT_BOOT_TRIAL,
                                                      .attempt = 2U,
                                                      .image_version = 0x01020003U,
                                                      .event = PLAT_BOOT_EVENT_NONE,
                                                      .event_slot = PLAT_HANDOFF_NO_SLOT,
                                                      .select_write_error = 0U};
static const uint32_t WORDS_B_TRIAL_2[PLAT_RETAINED_RESERVED_WORDS] = {
    PLAT_HANDOFF_MAGIC, 0x00020201U, 0x01020003U, 0x000000FFU};

static plat_retained_cell_t s_cell;

void setUp(void)
{
    (void)memset(&s_cell, 0xA5, sizeof(s_cell)); /* garbage, as RAM after power-on */
}

void tearDown(void)
{
}

/* A valid cell with `reason` and `resets`, the reserved words `words` (NULL: 0). */
static void valid_cell(uint32_t reason, uint32_t resets, const uint32_t *words)
{
    retained_cell_initialise(&s_cell);
    s_cell.reset_reason = reason;
    s_cell.resets = resets;

    if (words != NULL) {
        (void)memcpy(s_cell.reserved, words, sizeof(s_cell.reserved));
    }

    retained_cell_seal(&s_cell);
}

static void assert_power_on_cell(void)
{
    plat_retained_cell_t expect;

    (void)memset(&expect, 0, sizeof(expect));
    expect.magic = PLAT_RETAINED_MAGIC;
    expect.version = (uint16_t)PLAT_RETAINED_VERSION;
    expect.size = (uint16_t)sizeof(plat_retained_cell_t);
    expect.crc = CRC_POWER_ON;
    TEST_ASSERT_EQUAL_MEMORY(&expect, &s_cell, sizeof(expect));
}

/* Field by field: the padding of the struct is nobody's. */
static void assert_handoff(const plat_boot_handoff_t *expect, const plat_boot_handoff_t *got)
{
    TEST_ASSERT_EQUAL_UINT8(expect->slot, got->slot);
    TEST_ASSERT_EQUAL(expect->mode, got->mode);
    TEST_ASSERT_EQUAL_UINT8(expect->attempt, got->attempt);
    TEST_ASSERT_EQUAL_HEX32(expect->image_version, got->image_version);
    TEST_ASSERT_EQUAL(expect->event, got->event);
    TEST_ASSERT_EQUAL_UINT8(expect->event_slot, got->event_slot);
    TEST_ASSERT_EQUAL_UINT8(expect->select_write_error, got->select_write_error);
}

static void assert_no_handoff(const retained_info_t *info, const char *verdict)
{
    TEST_ASSERT_EQUAL_STRING(verdict, info->handoff_verdict);
    TEST_ASSERT_FALSE(info->have_handoff);
}

/* ---------------------------------------------------------------------------- the cell itself */

static void test_an_initialised_cell_is_the_header_and_zeros_with_zlibs_crc(void)
{
    retained_cell_initialise(&s_cell);
    assert_power_on_cell();
    TEST_ASSERT_EQUAL_HEX32(CRC_POWER_ON, retained_cell_crc(&s_cell));
    TEST_ASSERT_EQUAL_STRING("no reset", retained_cell_judge(&s_cell));
}

static void test_the_seal_is_zlibs_crc_over_every_byte_before_it(void)
{
    valid_cell((uint32_t)PLAT_RESET_WATCHDOG, 3U, WORDS_B_TRIAL_2);
    TEST_ASSERT_EQUAL_HEX32(CRC_WATCHDOG_WITH_HANDOFF, s_cell.crc);
    TEST_ASSERT_EQUAL_HEX32(CRC_WATCHDOG_WITH_HANDOFF, retained_cell_crc(&s_cell));
}

/* Each check of the judge, in its order: magic, version and size, CRC, then the reason. */
static void test_the_judge_names_the_first_check_a_cell_fails(void)
{
    valid_cell((uint32_t)PLAT_RESET_REQUESTED, 1U, NULL);
    TEST_ASSERT_NULL(retained_cell_judge(&s_cell));

    s_cell.magic ^= 1U; /* also the CRC is wrong now: the magic is checked first */
    TEST_ASSERT_EQUAL_STRING("magic", retained_cell_judge(&s_cell));

    valid_cell((uint32_t)PLAT_RESET_REQUESTED, 1U, NULL);
    s_cell.version = 2U;
    retained_cell_seal(&s_cell);
    TEST_ASSERT_EQUAL_STRING("version", retained_cell_judge(&s_cell));

    valid_cell((uint32_t)PLAT_RESET_REQUESTED, 1U, NULL);
    s_cell.size = (uint16_t)(sizeof(plat_retained_cell_t) - 4U);
    retained_cell_seal(&s_cell);
    TEST_ASSERT_EQUAL_STRING("version", retained_cell_judge(&s_cell));

    valid_cell((uint32_t)PLAT_RESET_REQUESTED, 1U, NULL);
    s_cell.resets++; /* a torn write: the CRC was not written after it */
    TEST_ASSERT_EQUAL_STRING("crc", retained_cell_judge(&s_cell));

    valid_cell((uint32_t)PLAT_RESET_POWER_ON, 1U, NULL);
    TEST_ASSERT_EQUAL_STRING("no reset", retained_cell_judge(&s_cell));

    valid_cell((uint32_t)PLAT_RESET_POWER_LOSS, 1U, NULL); /* never recorded: the cell goes */
    TEST_ASSERT_EQUAL_STRING("reason", retained_cell_judge(&s_cell));

    valid_cell(99U, 1U, NULL);
    TEST_ASSERT_EQUAL_STRING("reason", retained_cell_judge(&s_cell));
}

/* ------------------------------------------------------------------------------- the open */

/* A valid cell with a reset and a hand-off in it, damaged so that check `which` of the judge
 * fails: 0 the magic, 1 the version, 2 the CRC. */
static void damaged_cell(uint32_t which)
{
    valid_cell((uint32_t)PLAT_RESET_WATCHDOG, 5U, WORDS_B_TRIAL_2);

    if (which == 0U) {
        s_cell.magic = 0U;
    } else if (which == 1U) {
        s_cell.version = 0U;
        retained_cell_seal(&s_cell);
    } else {
        s_cell.crc ^= 0x80000000U;
    }
}

/* A cell that is not valid is a power-on, written afresh, for the node and for the bootloader
 * alike: a hand-off in it is not even read. */
static void test_a_cell_that_is_not_valid_opens_as_a_power_on_and_is_written_afresh(void)
{
    static const char *const verdicts[] = {"magic", "version", "crc"};

    for (uint32_t i = 0U; i < 3U; i++) {
        for (uint32_t keep = 0U; keep < 2U; keep++) {
            retained_info_t info;

            damaged_cell(i);
            retained_cell_open(&s_cell, NULL, keep != 0U, &info);
            TEST_ASSERT_TRUE(info.open);
            TEST_ASSERT_EQUAL_STRING(verdicts[i], info.verdict);
            TEST_ASSERT_EQUAL(PLAT_RESET_POWER_ON, info.cause);
            TEST_ASSERT_EQUAL_UINT32(0U, info.resets);
            assert_no_handoff(&info, "none");
            assert_power_on_cell();
        }
    }
}

/* Memory the platform already knows is no cell (the host's "missing" and "size"): not read at
 * all, so even a valid cell with a hand-off in it gives none, and it is written afresh. */
static void test_a_verdict_of_the_platform_is_taken_without_reading_the_cell(void)
{
    static const char *const found[] = {"missing", "size"};

    for (uint32_t i = 0U; i < 2U; i++) {
        retained_info_t info;

        valid_cell((uint32_t)PLAT_RESET_WATCHDOG, 5U, WORDS_B_TRIAL_2);
        retained_cell_open(&s_cell, found[i], false, &info);
        TEST_ASSERT_TRUE(info.open);
        TEST_ASSERT_EQUAL_STRING(found[i], info.verdict);
        TEST_ASSERT_EQUAL(PLAT_RESET_POWER_ON, info.cause);
        TEST_ASSERT_EQUAL_UINT32(0U, info.resets);
        assert_no_handoff(&info, "none");
        assert_power_on_cell();
    }
}

/* A reset: its reason once, the count, and the reserved words kept; the reason goes back to
 * POWER_ON for the next start, unless the bootloader keeps it for the image. */
static void test_a_reset_reports_its_reason_once_and_the_bootloader_keeps_it(void)
{
    static const uint32_t not_a_handoff[PLAT_RETAINED_RESERVED_WORDS] = {1U, 2U, 3U, 4U};
    retained_info_t info;

    valid_cell((uint32_t)PLAT_RESET_STACK_OVERFLOW, 7U, not_a_handoff);
    retained_cell_open(&s_cell, NULL, false, &info);
    TEST_ASSERT_TRUE(info.open);
    TEST_ASSERT_EQUAL_STRING("reset", info.verdict);
    TEST_ASSERT_EQUAL(PLAT_RESET_STACK_OVERFLOW, info.cause);
    TEST_ASSERT_EQUAL_UINT32(7U, info.resets);
    assert_no_handoff(&info, "none");
    TEST_ASSERT_EQUAL_UINT32((uint32_t)PLAT_RESET_POWER_ON, s_cell.reset_reason);
    TEST_ASSERT_EQUAL_UINT32(7U, s_cell.resets);
    TEST_ASSERT_EQUAL_HEX32_ARRAY(not_a_handoff, s_cell.reserved, PLAT_RETAINED_RESERVED_WORDS);
    TEST_ASSERT_EQUAL_STRING("no reset", retained_cell_judge(&s_cell));

    retained_cell_open(&s_cell, NULL, false, &info); /* the next start: no reset to report */
    TEST_ASSERT_EQUAL_STRING("no reset", info.verdict);
    TEST_ASSERT_EQUAL(PLAT_RESET_POWER_ON, info.cause);
    assert_power_on_cell();

    valid_cell((uint32_t)PLAT_RESET_ASSERT, 2U, NULL);
    retained_cell_open(&s_cell, NULL, true, &info);
    TEST_ASSERT_EQUAL_STRING("reset", info.verdict);
    TEST_ASSERT_EQUAL(PLAT_RESET_ASSERT, info.cause);
    TEST_ASSERT_EQUAL_UINT32((uint32_t)PLAT_RESET_ASSERT, s_cell.reset_reason);
    TEST_ASSERT_NULL(retained_cell_judge(&s_cell));
}

/* A hand-off is taken out of every intact cell, whatever its reason (a bootloader that started
 * the image after power-on wrote it into a cell that records no reset), and its words are zeroed
 * so that no later start finds it: a stale one, left by a start that ended before its read, goes
 * the same way. */
static void test_a_handoff_is_taken_out_of_every_intact_cell_and_zeroed(void)
{
    static const uint32_t reasons[] = {(uint32_t)PLAT_RESET_WATCHDOG, (uint32_t)PLAT_RESET_POWER_ON,
                                       99U};
    static const char *const verdicts[] = {"reset", "no reset", "reason"};

    for (uint32_t i = 0U; i < 3U; i++) {
        retained_info_t info;

        valid_cell(reasons[i], 3U, WORDS_B_TRIAL_2);
        retained_cell_open(&s_cell, NULL, true, &info);
        TEST_ASSERT_EQUAL_STRING(verdicts[i], info.verdict);
        TEST_ASSERT_EQUAL_STRING("taken", info.handoff_verdict);
        TEST_ASSERT_TRUE(info.have_handoff);
        assert_handoff(&HANDOFF_B_TRIAL_2, &info.handoff);
        TEST_ASSERT_EACH_EQUAL_HEX32(0U, s_cell.reserved, PLAT_RETAINED_RESERVED_WORDS);
        TEST_ASSERT_EQUAL_HEX32(retained_cell_crc(&s_cell), s_cell.crc);

        /* The next start finds none. */
        retained_cell_open(&s_cell, NULL, false, &info);
        assert_no_handoff(&info, "none");
    }
}

/* The magic with a word that breaks a rule is no hand-off, and is zeroed all the same. */
static void test_a_handoff_that_breaks_a_rule_is_not_taken_but_zeroed(void)
{
    uint32_t words[PLAT_RETAINED_RESERVED_WORDS];
    retained_info_t info;

    (void)memcpy(words, WORDS_B_TRIAL_2, sizeof(words));
    words[1] |= 2U; /* slot 3 */
    valid_cell((uint32_t)PLAT_RESET_REQUESTED, 1U, words);
    retained_cell_open(&s_cell, NULL, false, &info);
    TEST_ASSERT_EQUAL_STRING("reset", info.verdict);
    assert_no_handoff(&info, "invalid");
    TEST_ASSERT_EACH_EQUAL_HEX32(0U, s_cell.reserved, PLAT_RETAINED_RESERVED_WORDS);
    TEST_ASSERT_EQUAL_STRING("no reset", retained_cell_judge(&s_cell));
}

static void test_without_a_cell_the_info_is_that_of_no_cell(void)
{
    retained_info_t info;

    (void)memset(&info, 0xA5, sizeof(info));
    retained_info_no_cell(&info);
    TEST_ASSERT_FALSE(info.open);
    TEST_ASSERT_EQUAL(PLAT_RESET_POWER_ON, info.cause);
    TEST_ASSERT_EQUAL_UINT32(0U, info.resets);
    TEST_ASSERT_EQUAL_STRING("no cell", info.verdict);
    assert_no_handoff(&info, "none");
}

/* --------------------------------------------------------------------------- the hand-off */

static void test_a_handoff_is_encoded_into_the_words_plat_retained_h_names(void)
{
    uint32_t words[PLAT_RETAINED_RESERVED_WORDS];
    const plat_boot_handoff_t rollback = {.slot = 0U,
                                          .mode = PLAT_BOOT_CONFIRMED,
                                          .attempt = 0U,
                                          .image_version = 0xFFFFFFFFU,
                                          .event = PLAT_BOOT_EVENT_ROLLBACK,
                                          .event_slot = 1U,
                                          .select_write_error = 10U};
    const uint32_t expect[PLAT_RETAINED_RESERVED_WORDS] = {PLAT_HANDOFF_MAGIC, 0x05000100U,
                                                           0xFFFFFFFFU, 0x00000A01U};

    retained_handoff_encode(&HANDOFF_B_TRIAL_2, words);
    TEST_ASSERT_EQUAL_HEX32_ARRAY(WORDS_B_TRIAL_2, words, PLAT_RETAINED_RESERVED_WORDS);
    retained_handoff_encode(&rollback, words);
    TEST_ASSERT_EQUAL_HEX32_ARRAY(expect, words, PLAT_RETAINED_RESERVED_WORDS);
}

/* Every hand-off that keeps the rules decodes to itself. */
static void test_every_valid_handoff_survives_its_round_trip(void)
{
    static const plat_boot_event_t events[] = {PLAT_BOOT_EVENT_NONE, PLAT_BOOT_EVENT_ADOPT,
                                               PLAT_BOOT_EVENT_ROLLBACK, PLAT_BOOT_EVENT_REJECT,
                                               PLAT_BOOT_EVENT_FALLBACK};
    uint32_t count = 0U;

    for (uint8_t slot = 0U; slot < 2U; slot++) {
        for (uint8_t attempt = 0U; attempt <= PLAT_HANDOFF_MAX_ATTEMPT; attempt++) {
            for (uint32_t e = 0U; e < 5U; e++) {
                for (uint8_t event_slot = 0U; event_slot < 3U; event_slot++) {
                    for (uint8_t error = 0U; error <= 10U; error++) {
                        const bool none = (events[e] == PLAT_BOOT_EVENT_NONE);
                        const plat_boot_handoff_t in = {
                            .slot = slot,
                            .mode = (attempt == 0U) ? PLAT_BOOT_CONFIRMED : PLAT_BOOT_TRIAL,
                            .attempt = attempt,
                            .image_version = 0x01000000U + count,
                            .event = events[e],
                            .event_slot = (event_slot == 2U) ? PLAT_HANDOFF_NO_SLOT : event_slot,
                            .select_write_error = error};
                        plat_boot_handoff_t out;
                        uint32_t words[PLAT_RETAINED_RESERVED_WORDS];

                        if (none != (event_slot == 2U)) {
                            continue; /* NONE has no slot, every other event has one */
                        }

                        (void)memset(&out, 0, sizeof(out));
                        retained_handoff_encode(&in, words);
                        TEST_ASSERT_EQUAL_STRING("taken", retained_handoff_decode(words, &out));
                        assert_handoff(&in, &out);
                        count++;
                    }
                }
            }
        }
    }

    /* Two slots, four attempts (0 for the confirmed image), NONE without a slot and four events
     * with one of two, eleven write errors. */
    TEST_ASSERT_EQUAL_UINT32(2U * 4U * (1U + (4U * 2U)) * 11U, count);
}

/* Each rule of THE HAND-OFF, broken on its own in the words of a valid hand-off: "invalid", and
 * nothing written. Without the magic: "none". */
static void test_every_broken_rule_makes_the_words_no_handoff(void)
{
    static const struct {
        uint32_t word;
        uint32_t value;
        const char *rule;
    } cases[] = {
        {1U, 0x00020202U, "slot 2"},
        {1U, 0x000202FFU, "slot 255"},
        {1U, 0x00020001U, "mode 0"},
        {1U, 0x00020301U, "mode 3"},
        /* Attempt 0 is what the attempt rule asks of a mode other than TRIAL, so only the mode
         * rule refuses these three. */
        {1U, 0x00000001U, "mode 0, attempt 0"},
        {1U, 0x00000301U, "mode 3, attempt 0"},
        {1U, 0x0000FF01U, "mode 255, attempt 0"},
        {1U, 0x00000201U, "a trial's attempt 0"},
        {1U, 0x00040201U, "a trial's attempt 4"},
        {1U, 0x00010101U, "the confirmed image's attempt 1"},
        {1U, 0x02020201U, "event 2"},
        {1U, 0xFF020201U, "event 255"},
        {3U, 0x00000000U, "NONE with slot A"},
        {3U, 0x00000002U, "NONE with slot 2"},
        {3U, 0x00000BFFU, "write error 11"},
        {3U, 0x000100FFU, "bit 16 of word 3"},
        {3U, 0x800000FFU, "bit 31 of word 3"},
    };
    plat_boot_handoff_t out;
    uint32_t words[PLAT_RETAINED_RESERVED_WORDS];

    for (uint32_t i = 0U; i < (sizeof(cases) / sizeof(cases[0])); i++) {
        (void)memcpy(words, WORDS_B_TRIAL_2, sizeof(words));
        words[cases[i].word] = cases[i].value;
        (void)memset(&out, 0x5A, sizeof(out));
        TEST_ASSERT_EQUAL_STRING_MESSAGE("invalid", retained_handoff_decode(words, &out),
                                         cases[i].rule);
        TEST_ASSERT_EACH_EQUAL_HEX8_MESSAGE(0x5AU, &out, sizeof(out), cases[i].rule);
    }

    /* An event with a slot, but "no slot" or slot 2. */
    for (uint32_t s = 0U; s < 2U; s++) {
        (void)memcpy(words, WORDS_B_TRIAL_2, sizeof(words));
        words[1] = 0x01020201U; /* ADOPT */
        words[3] = (s == 0U) ? 0xFFU : 0x02U;
        TEST_ASSERT_EQUAL_STRING("invalid", retained_handoff_decode(words, &out));
    }

    (void)memcpy(words, WORDS_B_TRIAL_2, sizeof(words));
    words[0] ^= 1U;
    TEST_ASSERT_EQUAL_STRING("none", retained_handoff_decode(words, &out));
    TEST_ASSERT_EACH_EQUAL_HEX8(0x5AU, &out, sizeof(out));
}

/* The bootloader writes only a hand-off the image will take, sealed. */
static void test_only_a_valid_handoff_is_written_into_the_cell(void)
{
    plat_retained_cell_t before;
    plat_boot_handoff_t broken = HANDOFF_B_TRIAL_2;

    valid_cell((uint32_t)PLAT_RESET_WATCHDOG, 3U, NULL);
    before = s_cell;
    TEST_ASSERT_FALSE(retained_cell_set_handoff(&s_cell, NULL));
    TEST_ASSERT_EQUAL_MEMORY(&before, &s_cell, sizeof(before));

    broken.attempt = 4U;
    TEST_ASSERT_FALSE(retained_cell_set_handoff(&s_cell, &broken));
    broken = HANDOFF_B_TRIAL_2;
    broken.select_write_error = 11U;
    TEST_ASSERT_FALSE(retained_cell_set_handoff(&s_cell, &broken));
    TEST_ASSERT_EQUAL_MEMORY(&before, &s_cell, sizeof(before));

    TEST_ASSERT_TRUE(retained_cell_set_handoff(&s_cell, &HANDOFF_B_TRIAL_2));
    TEST_ASSERT_EQUAL_HEX32_ARRAY(WORDS_B_TRIAL_2, s_cell.reserved, PLAT_RETAINED_RESERVED_WORDS);
    TEST_ASSERT_EQUAL_HEX32(CRC_WATCHDOG_WITH_HANDOFF, s_cell.crc);
    TEST_ASSERT_NULL(retained_cell_judge(&s_cell)); /* the reason stays for the image */
}

/* Taking the hand-off back (a failed start) zeroes its words only if they are one: other words
 * are left as they are, and so is the rest of the cell. */
static void test_a_handoff_is_taken_back_and_nothing_else_is(void)
{
    static const uint32_t not_a_handoff[PLAT_RETAINED_RESERVED_WORDS] = {1U, 2U, 3U, 4U};
    plat_retained_cell_t before;

    valid_cell((uint32_t)PLAT_RESET_WATCHDOG, 3U, WORDS_B_TRIAL_2);
    retained_cell_clear_handoff(&s_cell);
    TEST_ASSERT_EACH_EQUAL_HEX32(0U, s_cell.reserved, PLAT_RETAINED_RESERVED_WORDS);
    TEST_ASSERT_EQUAL_UINT32((uint32_t)PLAT_RESET_WATCHDOG, s_cell.reset_reason);
    TEST_ASSERT_EQUAL_UINT32(3U, s_cell.resets);
    TEST_ASSERT_NULL(retained_cell_judge(&s_cell));

    valid_cell((uint32_t)PLAT_RESET_WATCHDOG, 3U, not_a_handoff);
    before = s_cell;
    retained_cell_clear_handoff(&s_cell);
    TEST_ASSERT_EQUAL_MEMORY(&before, &s_cell, sizeof(before));
}

/* --------------------------------------------------------------------------------- a reset */

static void test_a_reset_is_recorded_and_a_power_loss_destroys_the_cell(void)
{
    retained_info_t info;

    valid_cell((uint32_t)PLAT_RESET_POWER_ON, 4U, WORDS_B_TRIAL_2);
    retained_cell_note_reset(&s_cell, PLAT_RESET_MALLOC_FAILED);
    TEST_ASSERT_EQUAL_UINT32((uint32_t)PLAT_RESET_MALLOC_FAILED, s_cell.reset_reason);
    TEST_ASSERT_EQUAL_UINT32(5U, s_cell.resets);
    TEST_ASSERT_EQUAL_HEX32_ARRAY(WORDS_B_TRIAL_2, s_cell.reserved, PLAT_RETAINED_RESERVED_WORDS);
    retained_cell_open(&s_cell, NULL, false, &info);
    TEST_ASSERT_EQUAL(PLAT_RESET_MALLOC_FAILED, info.cause);
    TEST_ASSERT_EQUAL_UINT32(5U, info.resets);

    retained_cell_note_reset(&s_cell, PLAT_RESET_POWER_LOSS);
    TEST_ASSERT_EACH_EQUAL_HEX8(0U, &s_cell, sizeof(s_cell));
    TEST_ASSERT_EQUAL_STRING("magic", retained_cell_judge(&s_cell));
}

/* ------------------------------------------------------------------------------ the reasons */

static void test_every_reason_has_its_name_and_its_place(void)
{
    static const struct {
        const char *name;
        plat_reset_reason_t reason;
        bool recorded;
        bool valid;
    } cases[] = {
        {"POWER_ON", PLAT_RESET_POWER_ON, false, false},
        {"REQUESTED", PLAT_RESET_REQUESTED, true, true},
        {"WATCHDOG", PLAT_RESET_WATCHDOG, true, true},
        {"POWER_LOSS", PLAT_RESET_POWER_LOSS, false, true},
        {"IMAGE_FAULT", PLAT_RESET_IMAGE_FAULT, true, true},
        {"ASSERT", PLAT_RESET_ASSERT, true, true},
        {"STACK_OVERFLOW", PLAT_RESET_STACK_OVERFLOW, true, true},
        {"MALLOC_FAILED", PLAT_RESET_MALLOC_FAILED, true, true},
        /* NOLINTNEXTLINE(clang-analyzer-optin.core.EnumCastOutOfRange): on purpose */
        {"unknown", (plat_reset_reason_t)99, false, false},
    };

    for (uint32_t i = 0U; i < (sizeof(cases) / sizeof(cases[0])); i++) {
        TEST_ASSERT_EQUAL_STRING(cases[i].name, retained_reason_name(cases[i].reason));
        TEST_ASSERT_EQUAL_MESSAGE(
            cases[i].recorded, retained_reason_recorded((uint32_t)cases[i].reason), cases[i].name);
        TEST_ASSERT_EQUAL_MESSAGE(cases[i].valid, retained_reason_valid(cases[i].reason),
                                  cases[i].name);
    }
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_an_initialised_cell_is_the_header_and_zeros_with_zlibs_crc);
    RUN_TEST(test_the_seal_is_zlibs_crc_over_every_byte_before_it);
    RUN_TEST(test_the_judge_names_the_first_check_a_cell_fails);
    RUN_TEST(test_a_cell_that_is_not_valid_opens_as_a_power_on_and_is_written_afresh);
    RUN_TEST(test_a_verdict_of_the_platform_is_taken_without_reading_the_cell);
    RUN_TEST(test_a_reset_reports_its_reason_once_and_the_bootloader_keeps_it);
    RUN_TEST(test_a_handoff_is_taken_out_of_every_intact_cell_and_zeroed);
    RUN_TEST(test_a_handoff_that_breaks_a_rule_is_not_taken_but_zeroed);
    RUN_TEST(test_without_a_cell_the_info_is_that_of_no_cell);
    RUN_TEST(test_a_handoff_is_encoded_into_the_words_plat_retained_h_names);
    RUN_TEST(test_every_valid_handoff_survives_its_round_trip);
    RUN_TEST(test_every_broken_rule_makes_the_words_no_handoff);
    RUN_TEST(test_only_a_valid_handoff_is_written_into_the_cell);
    RUN_TEST(test_a_handoff_is_taken_back_and_nothing_else_is);
    RUN_TEST(test_a_reset_is_recorded_and_a_power_loss_destroys_the_cell);
    RUN_TEST(test_every_reason_has_its_name_and_its_place);
    return UNITY_END();
}
