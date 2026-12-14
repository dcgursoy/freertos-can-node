# The Cortex-M3 target (QEMU's mps2-an385)

Phase 7 builds the node and its bootloader for a real Cortex-M3: the Arm MPS2 board with the
AN385 image as QEMU 8.2.2 models it (`mps2-an385`), FreeRTOS V11.3.3's GCC/ARM_CM3 port,
arm-none-eabi-gcc 13.2.1 with newlib-nano, -Os. The bootloader decides with lib/boot which image
to start, checks it, and jumps into it for real: VTOR, the main stack pointer, a branch. A/B
updates (trial, confirm, rollback, reject) happen across real resets of the board, and the node
measures its own stacks. lib/ and app/ are the host build's code, unchanged; what belongs to the
board is in [platform/cm3](../platform/cm3), and the pure parts both builds share are in
[platform/common](../platform/common).

QEMU is not cycle-accurate, and it runs here without -icount, as fast as the host lets it. **No
time measured under QEMU is a figure of the node**: the target's figures are bytes, counts and
boot facts ([results/target.json](../results/target.json)), the node's times stay host figures
([measurements.md](measurements.md)), and the task table's execution-time budgets stay design
figures ([architecture.md](architecture.md#schedulability)).

| Part | Where | What |
|---|---|---|
| The memory map | [platform/cm3/ld/memory.ld](../platform/cm3/ld/memory.ld) | BOOT, RAM, the retained cell, the flash; included by every linker script |
| The bootloader | [boot_main_cm3.c](../platform/cm3/boot_main_cm3.c), [ld/boot.ld](../platform/cm3/ld/boot.ld) (`fcn_boot_cm3.elf`) | select, the checks before the jump, hand-off, jump |
| The entry checks | [lib/bootimg/bootimg_entry.h](../lib/bootimg/bootimg_entry.h) | the vector table (checks 1 to 6), the jump check (a to e); pure, tested on the host too |
| The validator | [cm3_validator.h](../platform/cm3/cm3_validator.h) | lib/bootimg plus the vector-table step, behind lib/boot's select |
| The flash and the write guard | [cm3_flash.h](../platform/cm3/cm3_flash.h) | lib/flash's NOR model over the PSRAM; programs and erases outside the metadata refused |
| The switch | [cm3_jump.h](../platform/cm3/cm3_jump.h) | the machine as a reset leaves it, then VTOR, MSP, branch |
| Start-up | [cm3_startup.h](../platform/cm3/cm3_startup.h) | the 48-word vector table and the reset handler of every program |
| Resets and faults | [cm3_reset.h](../platform/cm3/cm3_reset.h), [cm3_retained.h](../platform/cm3/cm3_retained.h), [cm3_wdg.h](../platform/cm3/cm3_wdg.h) | plat_reset(), the fault and NMI handlers, the cell, the watchdog |
| The node | [node_main_cm3.c](../platform/cm3/node_main_cm3.c), [ld/image.ld](../platform/cm3/ld/image.ld) (`fcn_node_cm3_a.elf`, `fcn_node_cm3_b.elf`) | the host's start order; one link per slot |
| The node's board | [cm3_log.h](../platform/cm3/cm3_log.h), [cm3_stack.h](../platform/cm3/cm3_stack.h), [cm3_can.h](../platform/cm3/cm3_can.h), [cm3_time.h](../platform/cm3/cm3_time.h) | the log ring, the stack marks, lib/can's controller model and its UART1 wire, the time base |
| The configuration | [config/cm3/FreeRTOSConfig.h](../config/cm3/FreeRTOSConfig.h) | the port's settings over the shared [config/common](../config/common/FreeRTOSConfig_app.h) |
| The harness | [tools/fcn_tools/qemu.py](../tools/fcn_tools/qemu.py), [cm3node.py](../tools/fcn_tools/cm3node.py), [canmirror.py](../tools/fcn_tools/canmirror.py), [canbridge.py](../tools/fcn_tools/canbridge.py) | QEMU's command line, QMP, the flash file; the stacks of a stopped guest; the UART1 mirror; UART1 on a CAN bus of the host |
| The tests | [tests/target](../tests/target), [tests/cm3](../tests/cm3), [scripts/test-target.sh](../scripts/test-target.sh) | see [how the target tests run](#how-the-target-tests-run) |
| The measurements | [bench/target.py](../bench/target.py), [results/target.json](../results/target.json) | see [the measured figures](#the-measured-figures) |

## The memory map

QEMU models every memory of the AN385 as RAM: there is no flash part, no ROM, no CAN controller
and no reset-cause register. [ld/memory.ld](../platform/cm3/ld/memory.ld) gives the programs
four regions (`MEMORY`), and every linker script INCLUDEs it, so that the retained cell
has one address in the bootloader and in both images:

| Region | Address | Size | Contents | At a reset / in a new QEMU process |
|---|---|---|---|---|
| BOOT | 0x00000000 | 64 KiB | the bootloader: its vector table at 0x0, code, constants, .data's initial values | written back by QEMU from the ELF (-kernel) at every reset: it cannot be changed |
| RAM | 0x20000000 | 128 KiB - 256 (130,816 B) | .data and .bss of the program that runs, its main stack at the top | kept / zeroed |
| RETAINED | 0x2001FF00 | 256 B | the retained cell (`plat_retained_cell_t`, 36 B), NOLOAD and in no segment | kept / zeroed, which reads as a power-on |
| FLASH | 0x21000000 | 0x202000 B | the flash device over the 16 MiB PSRAM, which the harness backs with a file | kept, in the file, across resets, QEMU runs and a kill |

- **The main stack** is the top of RAM, directly below the cell (`__cm3_ram_top` in memory.ld,
  which asserts its value): 8 KiB for the bootloader (`STACK_SIZE` in boot.ld), 4 KiB for an image
  (`STACK_SIZE` in image.ld), where main() runs before the scheduler and every handler after it.
  The reset handler paints it, so that the program can report its peak.
- **The cell** is placed once, in memory.ld's `.retained` section, `(NOLOAD)` and in no segment
  (`:NONE`), and memory.ld's `ASSERT(ADDR(.retained) == 0x2001FF00)` fails a link that moves it.
  No ELF describes it to QEMU's loader, which writes every loaded segment back at a reset and
  would erase the reason a reset left.
- **The flash** has the host's layout
  ([platform/common/flash_table.h](../platform/common/flash_table.h)): sectors of 4 KiB, pages of
  256 B, write units of 8 B; the metadata at device address 0x000000 (2 sectors), slot A at 0x002000
  and slot B at 0x102000, 1 MiB each. At CPU address 0x21000000 + device address, so slot A's header
  is at 0x21002000 and its payload, which begins with the image's vector table, at 0x21002100; slot
  B's at 0x21102000 and 0x21102100. The same layout on purpose: the host's flash tool and both
  decoders (`fcn_flash info`, `fcn_tools.flash`) read the target's flash file, and the flash task's
  design figures in the task table (`FLASH_SCAN_ENTRIES` and `FLASH_WCET_US` in app/task_table.c)
  keep their basis. The device is lib/flash's NOR model ([lib/flash/nor.h](../lib/flash/nor.h), used
  in place) over the PSRAM ([cm3_flash.h](../platform/cm3/cm3_flash.h)), so the PSRAM follows every
  rule of a NOR part, with the host's modelled times (a page program 0.4 ms, a sector erase 45 ms)
  waited after each operation: by a busy wait on timer 0 in the bootloader, by a task delay in the
  node. Images are for `IMAGE_TARGET_MPS2_AN385` (2, [lib/image/image.h](../lib/image/image.h)):
  lib/image refuses the host's images here and the target's on the host.
- **QEMU's file** must be exactly 16 MiB, the PSRAM's size, while the device is 0x202000 bytes:
  `qemu.pad_flash()` pads a device file with erased bytes before a run and `trim_flash()` cuts it
  back after one, refusing if the guest wrote beyond the device (a stray store, which the flash
  being RAM would otherwise hide).
- **The rest of the board's memory** (SSRAM1 above 64 KiB, SSRAM2/3 above 0x20020000) is not used by
  the product. The unit tests of [tests/cm3](../tests/cm3), in runs of their own, use SSRAM1 as code
  memory and all 4 MiB of SSRAM2/3 for their data ([tests/cm3/unit.ld](../tests/cm3/unit.ld)).

The board's peripherals the programs use, at the addresses of
[cm3_regs.h](../platform/cm3/cm3_regs.h): timer 0 (0x40000000, IRQ 8), the 25 MHz time base,
extended to 64 bits by counting its wraps ([cm3_time.h](../platform/cm3/cm3_time.h)); timer 1
(0x40001000, IRQ 9), one one-shot that the CAN controller model's wake-ups and the link's ONLINE,
repeated until the host answers, share; UART0 (0x40004000, transmit IRQ 1), the console; UART1
(0x40005000, receive IRQ 2 and transmit IRQ 3), the node's link to a CAN bus of the host, both
directions (its CAN mirror out, the bus's frames in); the CMSDK watchdog (0x40008000), whose
interrupt is the NMI; and IRQ 31, which no device of the AN385 drives (cm3_regs.h at
`CM3_SOFT_IRQ`, from QEMU 8.2.2's hw/arm/mps2.c), pended by the CAN driver's requests.

### One image per slot

Images execute in place, and the code is not position-independent: one set of objects is
linked twice, for slot A ([ld/image_a.ld](../platform/cm3/ld/image_a.ld): the payload at
0x21002100, 1 MiB - 256 long) and for slot B ([ld/image_b.ld](../platform/cm3/ld/image_b.ld):
0x21102100), both through [ld/image.ld](../platform/cm3/ld/image.ld). image.ld asserts that the
vector table starts the payload, that the payload's address is 256-aligned, that the table is 192
bytes, that the image fits its slot and that .data and .bss stay below the main stack.
A release of the node is therefore two images, `fcn_node_cm3_a` and `fcn_node_cm3_b`.

The ELF never goes to QEMU. `objcopy -O binary` makes the raw payload, which starts with word 0
of the vector table; `fcn_tools.image pack --target mps2-an385` puts lib/image's header in
front of it, and `fcn_flash factory` or `fcn_flash stage --target mps2-an385` writes it into the
flash file. QEMU would write a loaded blob back at every reset, so nothing but the bootloader is
loaded, and its loaded segments lie in BOOT only (boot.ld's `PHDRS` and sections), which
[tests/target/test_link_contract.py](../tests/target/test_link_contract.py) checks in every
ELF together with the cell.

**Which slot an image is linked for** is not in lib/image's header (the format is the host's).
The bootloader finds it from the vector table: an image linked for the other slot has its reset
handler 1 MiB away, outside its own payload, and fails check 4 below. The flash tool runs the same
check at `factory` and `stage` for `--target mps2-an385` and refuses such an image with
`bad_vector_table:reset` ([platform/posix/flash_tool.c](../platform/posix/flash_tool.c)). The
node's own slot writer does not: it validates with plain lib/bootimg (the `bootimg_init()` call in
app/app.c's `flash_task()`), as on the host, so a tester that sent the image linked for the wrong
slot over UDS would get a download that completes and a trial the bootloader rejects at its next
start, without an attempt used. The flasher refuses such an image before its erase only when asked
to (`--slot-a/--slot-b` or `--check-linked-slot`,
[diagnostics.md](diagnostics.md#the-programming-sequence-and-the-tester)). That stays a limit of the
node. The update over the bus of [test_update_cm3.py](../tests/target/test_update_cm3.py) gives the
flasher both images, so its check runs there (see
[the CAN controller model](#the-can-controller-model-and-its-uart1-wire)); the same module's
negative case gives one positional image without the option, as an operator would, and the node's
own digest check refuses it.

## Boot and jump

[boot_main_cm3.c](../platform/cm3/boot_main_cm3.c) is the bootloader of the target. Steps 2 to 8
are those of the host's fcn_boot ([update.md](update.md#the-bootloader-fcn_boot)), on the same
lib/ code and with the same log lines, through [platform/common](../platform/common)'s
`boot_common` and `retained_cell`.

1. **Reset.** The Cortex-M3 takes the stack pointer and the reset handler from the table at
   VTOR, which is 0x0 after every reset: the bootloader's own table. The reset handler
   ([cm3_startup.c](../platform/cm3/cm3_startup.c): `Reset_Handler()`, then `cm3_start()`) reads
   the entry state (MSP, PRIMASK and CONTROL, before any push), sets VTOR to its own table if it
   differs, copies .data, zeroes .bss and paints the 8 KiB main stack.
2. **The retained cell**, opened by `main()` keeping the reset reason for the image
   (`cm3_retained_open(true)`). A cell that is not valid is a power-on and is written afresh; a
   hand-off an earlier start left in it is cleared.
3. **The console and the time base**, still in `main()`: timer 0 polled, UART0 polled, then
   `fcn_boot <version> starting: reset cause <REASON> (retained cell: <verdict>, <n> resets since
   power-on)` and `build <id>`.
4. **The flash**: the NOR model over the PSRAM, behind the write guard, which passes reads and
   passes programs and erases only inside the metadata; anything else changes nothing, answers
   FLASH_E_RANGE and is counted (`boot()`, which puts cm3_flash.c's `cm3_flash_guard_init()` in
   front of the device).
5. **The select**: lib/boot's `boot_select()` with [cm3_validator](../platform/cm3/cm3_validator.h)
   behind it, for IMAGE_TARGET_MPS2_AN385 (`boot()` again). The validator is lib/bootimg
   (lib/image's ten checks and the image id) followed by one step of its own, the vector-table check
   of the slot's payload (checks 1 to 6 below, cm3_validator.c's `step_table()`). A slot passes only
   if both accept it, so select never chooses an image that cannot start from its slot: a trial
   linked for the other slot is REJECTed without an attempt used, a confirmed one FALLs BACK, and
   one in the factory state is not adopted. After a REJECT or a FALLBACK the bootloader logs the
   refused slot's own verdict (`select: the image in slot B: bad_vector_table:reset`).
6. **Nothing bootable**: `nothing bootable: slot A <verdict>, slot B <verdict>, and the metadata
   allow neither`, the stack peak, `halted until a power-off`; the watchdog stays unarmed and
   the CPU waits in WFI until the harness kills QEMU (`halt()`).
7. **The jump check** (bootimg_entry.h, a to e, through `cm3_validator_check_jump()`), the first
   thing `jump()` does, before the hand-off. A failure is unreachable unless the flash changed after
   select: a trial then resets with IMAGE_FAULT, so that its attempt is used and its attempts run
   out; the confirmed image is logged (`jump refused: slot A fails the check before the jump:
   <check>`) and the bootloader halts.
8. **The hand-off** into the cell, sealed: the last write before the jump
   (`cm3_retained_set_handoff()`). Its words are the host's ([update.md](update.md#the-hand-off)).
9. **The report**: `jump: slot <X> at <device address>, payload <n> bytes, table <address>, stack
   <msp>, reset <handler>`, `jump: flash not written since the validation (the write guard
   refused 0)` and `stack peak <n> of 8192 bytes`; then UART0 is drained.
10. **The switch** (`cm3_jump()`, [cm3_jump.c](../platform/cm3/cm3_jump.c)), in this order:
    `cpsid i`; SysTick, timer 0 and both UARTs back to their reset values; every NVIC line disabled and
    un-pended (ICER0, ICPR0) and PendSV and SysTick un-pended (ICSR); the watchdog armed for the
    image's start (2 s, interrupt and reset enabled, [cm3_wdg.h](../platform/cm3/cm3_wdg.h)); VTOR
    set to the image's table, `dsb`, `isb`; and in one asm block, so that no compiled code runs on
    the stack it gives up, `msr msp, <word 0>; isb; cpsie i; bx <word 1>`. The image starts as
    from a reset, in Thread mode on the main stack with PRIMASK 0 and CONTROL 0, with VTOR at its
    own table and the bootloader's RAM given up.
11. **The image's reset handler** is the same code as in step 1: it records the VTOR it was
    entered with (0x21002100 or 0x21102100), sets VTOR again only if it differs, copies .data from
    the slot, zeroes .bss and paints its 4 KiB main stack. The node then logs its entry state
    (`linked for slot A: vector table 0x21002100, entry VTOR 0x21002100 MSP 0x2001ff00 PRIMASK 0
    CONTROL 0`) and asserts that the hand-off names the slot it is linked for (`log_start()` in
    node_main_cm3.c). The kernel needs VTOR at the image's table: the ARM_CM3 port
    (third_party/FreeRTOS-Kernel/portable/GCC/ARM_CM3/port.c) reloads MSP from its word 0 when
    the first task starts (`prvPortStartFirstTask()`) and asserts that the table holds its SVC and
    PendSV handlers (`xPortStartScheduler()`).

**The payload's digest is not computed again before the jump.** The host's fcn_boot checks the
digest of the copy it executes; on the target the image runs in place, and the bootloader keeps
the flash from writes instead: between the validation and the jump it writes only through the
guard, which lets nothing but the metadata be written, and check e refuses the jump if the guard
refused anything. Check c ties the slot to the validated image by its id, the SHA-256 of the
header, which names the payload's digest.

**The watchdog armed for the image's start** catches an image that hangs before it starts the
watchdog itself (the node's `plat_wdg_start(500)` reprograms it): the reset is a WATCHDOG, and a
trial's attempt is used. On the host nothing resets such a hang.

### Every check, and the test that fails without it

The vector-table checks run at select (step 5) and again in the jump check (d). They are pure
code in [lib/bootimg/bootimg_entry.c](../lib/bootimg/bootimg_entry.c), with the CPU base and the
RAM bounds as parameters (0x21000000, 0x20000000 and 0x2001FF00 on the AN385), so the host tests
every refusal under its sanitizers and coverage
([tests/unit/test_bootimg_entry.c](../tests/unit/test_bootimg_entry.c)), and QEMU runs the same
code on the bootloader's own path
([tests/cm3/test_cm3_jump_checks.c](../tests/cm3/test_cm3_jump_checks.c): the NOR model over the
PSRAM, the guard, lib/boot's select with the validator, then `cm3_validator_check_jump()`; each
test changes the slot after select and passes every check before the one it targets). The boot
scenarios ([tests/target/test_boot_cm3.py](../tests/target/test_boot_cm3.py)) run whole boards.
Each check has a test that fails when the check is removed, which was shown once by mutation
when the bootloader was built (commit ee44973). The table gives the code of a check by its function
and, for a check with one of its own, the status a refusal returns, and names the tests, grouped
by these three files.

| Check | Code | Tests that fail without it |
|---|---|---|
| 1. the table is 256-aligned (QEMU masks VTOR only to 128) | `bootimg_entry_check_table()`, BOOTIMG_ENTRY_E_TABLE_ALIGN; also an `ASSERT` of image.ld and two static asserts of flash_table.h at build time | test_bootimg_entry.c: `test_a_table_aligned_to_128_but_not_256_is_refused` |
| 2. the payload holds the table and one byte of code | `bootimg_entry_check_table()`, BOOTIMG_ENTRY_E_PAYLOAD_SIZE | test_bootimg_entry.c: `test_a_payload_no_larger_than_the_table_is_refused` |
| 3. word 0 (MSP) 8-aligned, in (0x20000000, 0x2001FF00] | `bootimg_entry_check_table()`, BOOTIMG_ENTRY_E_STACK | test_bootimg_entry.c: `test_the_stack_pointer_has_to_be_8_aligned_in_ram_and_below_the_cell`; test_cm3_jump_checks.c: `test_d_a_stack_moved_into_the_cell`; test_boot_cm3.py: `test_a_repacked_image_with_a_bad_table_is_refused[stack_in_the_retained_cell]` |
| 4. word 1 odd, inside the payload's code after the table | `bootimg_entry_check_table()`, BOOTIMG_ENTRY_E_RESET | test_bootimg_entry.c: `test_the_reset_handler_has_to_be_thumb_code_after_the_table`; test_cm3_jump_checks.c: `test_d_a_reset_handler_without_its_thumb_bit`; test_boot_cm3.py: `test_an_image_linked_for_a_staged_in_b_is_rejected_at_select` (REJECT), `test_an_image_linked_for_b_in_slot_a_is_not_adopted`, `test_a_repacked_image_with_a_bad_table_is_refused[thumb_bit_of_the_reset_handler_cleared]` |
| 5. words 2 and 3 (NMI, HardFault) not 0 | `bootimg_entry_check_table()`, BOOTIMG_ENTRY_E_HANDLER | test_bootimg_entry.c: `test_an_image_without_an_nmi_or_hardfault_handler_is_refused` |
| 6. every word 2 to 47 is 0 or a handler in the code | `bootimg_entry_check_table()` through `vectors_valid()`, BOOTIMG_ENTRY_E_VECTOR | test_bootimg_entry.c: `test_every_other_vector_is_zero_or_a_handler_in_the_code`; test_cm3_jump_checks.c: `test_d_a_vector_outside_the_payload` |
| the table step at select | `validator_step()` and `step_table()` in cm3_validator.c | test_cm3_jump_checks.c: `test_select_never_chooses_an_image_whose_table_fails`; the select scenarios of 3 and 4 |
| a. the header read back decodes | `check_header()`, BOOTIMG_ENTRY_E_FLASH and BOOTIMG_ENTRY_E_HEADER | test_bootimg_entry.c: `test_a_header_that_no_longer_decodes_is_refused`, `test_a_header_that_cannot_be_read_is_refused`; test_cm3_jump_checks.c: `test_a_a_header_that_no_longer_decodes` |
| b. target, payload size, version as selected | `check_header()`, BOOTIMG_ENTRY_E_TARGET, BOOTIMG_ENTRY_E_SIZE and BOOTIMG_ENTRY_E_VERSION | test_bootimg_entry.c: `test_an_image_for_another_target_is_refused`, `test_a_payload_size_outside_the_slot_is_refused`, `test_an_image_of_another_version_than_selected_is_refused`; test_cm3_jump_checks.c: `test_b_a_header_for_another_target`, `test_b_a_payload_size_beyond_the_slot`, `test_b_a_header_of_another_version_than_selected` |
| c. the image id equals the one select validated | `check_header()`, BOOTIMG_ENTRY_E_ID; the id kept per slot, `finish()` and `cm3_validator_id()` in cm3_validator.c | test_bootimg_entry.c: `test_another_image_than_the_validated_one_is_refused`; test_cm3_jump_checks.c: `test_c_a_header_for_another_payload`, `test_c_a_slot_the_validator_never_accepted` |
| d. the vector table again (checks 1 to 6) | `bootimg_entry_check_jump()` through `bootimg_entry_check_slot()` | test_bootimg_entry.c: `test_a_table_that_changed_after_the_validation_is_refused`; test_cm3_jump_checks.c: its tests of 3, 4 and 6; test_boot_cm3.py (the fault-injection bootloader without the table step at select): `test_a_confirmed_image_that_fails_the_jump_check_halts_the_bootloader`, `test_a_trial_that_fails_the_jump_check_uses_its_attempts_and_is_rolled_back` |
| e. the write guard refused nothing | `bootimg_entry_check_jump()`, BOOTIMG_ENTRY_E_WRITTEN; the count, `cm3_validator_check_jump()`; the guard, `guard_program()` and `guard_erase()` in cm3_flash.c | test_bootimg_entry.c: `test_a_flash_written_outside_the_metadata_is_refused`; test_cm3_jump_checks.c: `test_e_a_write_the_guard_refused`; [tests/cm3/test_cm3_write_guard.c](../tests/cm3/test_cm3_write_guard.c); test_boot_cm3.py: `test_a_write_outside_the_metadata_stops_every_jump` (the fault-injection bootloader that programs the selected slot after select: refused by the guard, then every jump refused, and both slots unchanged) |

The real bootloader never fails a check before the jump, so two fault-injection builds reach its
answer to one: `fcn_boot_cm3_fault_no_select_table`, without the table step at select, and
`fcn_boot_cm3_fault_slot_write`, which programs the selected slot through lib/boot's device after
select, as a bug of lib/boot's would ([tests/cm3/CMakeLists.txt](../tests/cm3/CMakeLists.txt);
boot_main_cm3.c, FAULT INJECTION). Each says so in its first lines, which the link contract checks
`fcn_boot_cm3.elf` does not hold (`test_only_the_tests_bootloaders_hold_a_fault`).

The state the jump leaves is tested too, in test_boot_cm3.py. The factory adopt of the good test
payload in slot A (`test_factory_adopt_of_payload_good_a_then_an_ordinary_start`) asserts the jump
line (table 0x21002100, stack 0x2001ff00, a reset handler inside the payload, the guard's 0), and
the payload's own report `entry VTOR 0x21002100 MSP 0x2001ff00 PRIMASK 0 CONTROL 0` and hand-off.
Slot B's trial
(`test_payload_good_b_staged_runs_as_a_trial_confirms_and_then_boots_confirmed`) asserts the same
entry report and hand-off at 0x21102100, and its confirm. The watchdog armed for the image's start
resets the hang payload, which masks interrupts and never kicks, three times, and its trial is
rolled back (`test_payload_hang_b_is_reset_by_the_bootloaders_watchdog_three_times`).

## Interrupt priorities

The Cortex-M3 of the CMSDK implements 3 priority bits (CMSDK_CM3.h's `__NVIC_PRIO_BITS`); QEMU
implements all 8. Every priority the node sets is therefore a multiple of 0x20 with bit 0 clear,
which means the same with either (the `CM3_PRIO_` constants of
[cm3_regs.h](../platform/cm3/cm3_regs.h), and `configPRIO_BITS` and
`configMAX_SYSCALL_INTERRUPT_PRIORITY` in
[config/cm3/FreeRTOSConfig.h](../config/cm3/FreeRTOSConfig.h)). A lower value is more urgent:

| Source | IRQ | Priority | Use |
|---|---|---|---|
| the watchdog | NMI | fixed, above all | its first expiry: the reason WATCHDOG into the cell, then a reset |
| timer 0 | 8 | 0x80 (`CM3_PRIO_TIMER0`) | counts the time base's wraps; above every critical section, calls no kernel function |
| configMAX_SYSCALL_INTERRUPT_PRIORITY | | 0xA0 | BASEPRI inside a critical section |
| the CAN controller model | 31 (pended through ISPR0) | 0xC0 (`CM3_PRIO_CAN`) | the driver's requests: a pass of the model, then the driver's ISR, a yield |
| the CAN controller model | 9, timer 1 | 0xC0 | the one-shot wake-up the model and the link's repeated ONLINE share: stops the timer, then a pass, which sends the next ONLINE while no SYNC has come and arms the timer again |
| the CAN controller model | 2, UART1 receive | 0xC0 | cuts the link's bytes into packets, puts them through the epoch gate and counts them, hands each received frame to the model's wire, then a pass, which delivers the frames due into the receive FIFO and calls the driver's ISR; clears INTSTATUS.RX first, then reads while RXFULL |
| UART0 transmit | 1 | 0xE0 (`CM3_PRIO_UART`) | drains the log ring |
| UART1 transmit | 3 | 0xE0 | drains the CAN mirror |
| PendSV, SysTick | | 0xFF (set by the port's `xPortStartScheduler()`) | the kernel |

A critical section of the port sets BASEPRI to 0xA0: interrupts from 0xA0 to 0xFF are held off
and may call the FROM_ISR API, those from 0x00 to 0x80 are never held off and must not call the
kernel. The port probes the implemented bits in `xPortStartScheduler()` and, finding QEMU's 8,
asserts that bit 0 of configMAX_SYSCALL_INTERRUPT_PRIORITY is clear. The FreeRTOS self-test in QEMU
(`test_a_critical_section_holds_irq31_off_until_its_exit` in
[tests/target/test_rtos_selftest_cm3.py](../tests/target/test_rtos_selftest_cm3.py), with
[tests/cm3/rtos_selftest.c](../tests/cm3/rtos_selftest.c)) reads BASEPRI 0xA0 inside a critical
section, finds IRQ 31 held off in every round until the exit and taken at the exit, and, as the
control, taken at once outside one. The bootloader runs with every interrupt disabled; it
enables none.

## Reset causes and the retained cell

The cell is [faults.md](faults.md#the-retained-ram-cell-plat_retainedh)'s: the same 36 bytes, the
same rules ([platform/common/retained_cell.h](../platform/common/retained_cell.h)), at 0x2001FF00
in every program. **On the AN385 it is the only source of the reset cause**, because the board has
no reset-cause register ([cm3_retained.h](../platform/cm3/cm3_retained.h),
[cm3_reset.h](../platform/cm3/cm3_reset.h)):

| Reset | What writes the reason | The next start reads |
|---|---|---|
| a new QEMU process (power-on) | nothing: RAM starts zeroed, which fails the magic | POWER_ON |
| `plat_reset(reason)`: a request, an assert, a stack overflow, malloc failed | plat_reset(): the node's report (UART1's ring sent, polled and bounded ([cm3_can.h](../platform/cm3/cm3_can.h), AT A RESET), the log ring flushed, the stack report, four lines of counts, the last `can model:`), `reset: <REASON>`, the reason into the cell, SYSRESETREQ (`plat_reset()` in cm3_reset.c) | that reason |
| HardFault, MemManage, BusFault, UsageFault, an unexpected exception | the handler: the log ring flushed, `FATAL <fault>: cfsr .. hfsr .. mmfar .. bfar .. pc .. lr ..` with the stacked PC and LR, IMAGE_FAULT into the cell, SYSRESETREQ (`cm3_exception()` in cm3_reset.c) | IMAGE_FAULT |
| the watchdog's first expiry | the NMI handler: WATCHDOG into the cell and sealed **first**, then the ring flushed and `FATAL watchdog: ...`, SYSRESETREQ (`cm3_exception()` too) | WATCHDOG |
| the watchdog's second expiry (the NMI handler failed before its write) | nothing: the watchdog resets with RESEN | POWER_ON (the known limit) |
| newlib's `_sbrk()` | FATAL, as malloc failed ([cm3_syscalls.c](../platform/cm3/cm3_syscalls.c)) | MALLOC_FAILED |

QEMU implements SYSRESETREQ and the watchdog's reset as a system reset that keeps the RAM and
writes the bootloader back at 0x0, so the bootloader runs again at every reset and finds the
cell as it was left. The fault and NMI paths work before .data and .bss are set up, using only
their stack, the cell and UART0's registers. The second-expiry limit is the one thing a
software-written reason cannot cover: a real part's reset-cause register would still say
watchdog there ([faults.md](faults.md#what-a-target-would-use) describes the STM32's RCC_CSR
flags; on the AN385 there are none to read).

Tested in QEMU: the FreeRTOS self-test resets itself through every fatal path in one QEMU process,
and each start reads the reason the one before left: POWER_ON, ASSERT, STACK_OVERFLOW,
MALLOC_FAILED (pvPortMalloc, then _sbrk) and IMAGE_FAULT
(`test_every_start_reads_the_reason_the_one_before_left`), each fatal path first sending the line
the ring still held (`test_each_fatal_path_first_sends_what_the_ring_held`). The boot scenarios of
test_boot_cm3.py roll back a trial after three IMAGE_FAULTs (`payload_fault`), three WATCHDOGs
(`payload_hang`) and three REQUESTED resets (`payload_reset`), and a trial whose NMI handler hangs
(`payload_nmihang`) is rolled back with every start reading POWER_ON: the limit above, tested
(`test_payload_nmihang_b_is_rolled_back_with_cause_power_on`). QEMU never leaves a damaged cell, so
the paths for a bad magic, version, size or CRC run only in the host's unit tests of
[platform/common/retained_cell.c](../platform/common/retained_cell.c)
([tests/unit/test_retained_cell.c](../tests/unit/test_retained_cell.c)), which also run in
QEMU.

**The watchdog** is the CMSDK watchdog: LOAD = timeout in ms x 25,000, and a kick is three stores
under a saved PRIMASK, unlock (0x1ACCE551), INTCLR, lock ([cm3_wdg.h](../platform/cm3/cm3_wdg.h));
the range of `plat_wdg_start()` stays the interface's, 1 to 26,214 ms. The node starts it with
500 ms, as on the host. The watchdog already runs when the image starts, armed by the bootloader
with `cm3_wdg_arm()` for the image's start; the image's first `plat_wdg_start()` takes that
arming over with its own timeout, and a later one returns false and changes nothing, as the
interface says ([test_cm3_wdg.c](../tests/cm3/test_cm3_wdg.c): the timeout, the control bits and
the count are read back from the watchdog, and a timeout out of range is refused before and
after the first start).

## The CAN controller model and its UART1 wire

QEMU's AN385 has no CAN controller, and QEMU's CAN devices need a PCI bus the board does not have.
The node runs lib/can's controller model instead, the one the host runs
([can_ctrl.h](../lib/can/can_ctrl.h), [can-simulation.md](can-simulation.md)), in the guest's
interrupts: [cm3_can.c](../platform/cm3/cm3_can.c) keeps the driver's side of
[plat_can.h](../platform/include/plat_can.h) and hands the frames to the model, which gives them
their bus time at 500 kbit/s, sends them in arbitration order and decides whether they are
acknowledged. Every entry point of the model runs at one priority, 0xC0, so the model is never
re-entered and needs no lock; the task side only loads mailboxes and sets requests inside a
critical section (BASEPRI 0xA0 holds 0xC0 off) and then pends IRQ 31. The entry points are IRQ 31,
timer 1 and UART1's receive interrupt, and each ends in one pass, in posix_can.c's order
([cm3_can.h](../platform/cm3/cm3_can.h), THE PASS): a pending abort, a pending restart, the newly
loaded mailboxes into the model in load order (at the pass's time, because the model's time never
goes back), the model's actions due now (a transmitted frame becomes the mirror's packet and
TX_DONE, a received frame goes into the receive FIFO, a change of state becomes a STATE event),
the status `plat_can_get_status()` reads, timer 1 armed, and the driver's ISR if events were
pushed or frames delivered.

A bus of the host reaches the node through UART1 and a bridge process (below, on the bus), and UART1
carries both directions: the frames the node transmits, and the frames of the bus it receives, which
go onto the model's wire as a host node's transport hands them in (below, the link's receive side).

**Timer 1 is one one-shot** at the earliest time any of its users needs a pass: the model's next
wake-up, `can_ctrl_next_wakeup()`, and, until the host's SYNC, the link's next ONLINE (below, the
epoch); never more than 50 ms ahead (posix_can.c's longest sleep, which bounds how late a merged
state change is told). The handler stops the timer first, which makes it a one-shot, and the pass
arms it again. A pass leaves the timer alone when it is already armed for a time no later than the
one it needs, since that expiry comes first: a pass that hands the model a frame to queue behind
the one on the wire, or that finds nothing new, writes nothing to the timer. The model moves a
transmission that could have started more than one frame time before a late pass to that pass's
time and counts it in `late_resyncs` (can_ctrl.h, late callers): the latency of the timer's
interrupt in QEMU is enough for that, so the count says nothing about a stall and nothing asserts
it.

The contract of plat_can.h holds as on the host:

- 8 mailboxes; `plat_can_tx()` refuses a frame while 8 accepted frames have no event taken.
- Every accepted frame gets exactly one event: TX_DONE once the model has sent it, TX_ABORTED for
  one that is not a valid CAN frame (the model refuses it at once) or that `plat_can_abort_tx()`
  removed. The events go into lib/ring's 64-entry SPSC ring, and the driver's ISR (app/can_io.c) is
  called with PLAT_CAN_IRQ_EVENT, as on the host.
- An abort takes the frames loaded before it and only those: those the model holds (a frame on the
  wire completes, or is aborted if its attempt fails), and those loaded but not yet handed to it, by
  their load serial, as posix_can.c does.
- The error state, TEC and REC are the model's, and a change of state is a STATE event, of which the
  latest is told if the driver falls behind (posix_can.c's rule: state events fill the event FIFO
  only up to 64 - 8 entries, so that every outcome finds room, and the state then is told later).
- `plat_can_rx()` returns the frames the model delivered, in the order UART1 received them, each
  with its end of frame on the modelled bus, from a 512-entry receive FIFO (lib/ring's SPSC ring,
  `PLAT_CAN_RX_FIFO_DEPTH`); a frame that finds it full is lost and counted in
  `rx_fifo_overruns`, which `plat_can_get_status()` reports, as on the host.

Without a bridge no frame reaches the model, so it sees the node alone on its bus: it acknowledges
the node's frames as it does for a lone node, and the node stays error active. With one, the frames
of the bus go through the model as on the host (below, the link's receive side); the model still
gives the acknowledgement, since no peer on a UDP bus can.

**The mirror.** Every frame completed with TX_DONE is written to UART1 as one packet: a type byte,
the UDP bus's 16-byte frame layout (platform/posix/can_backend.h) and a CRC-8/SAE-J1850 of both,
encoded with COBS and ended by a zero byte, 20 bytes on the wire: the FRAME_OUT packet of
[cm3_link.h](../platform/cm3/cm3_link.h), the codec of the link's six packet types, whose vectors
[tests/cm3/test_cm3_link.c](../tests/cm3/test_cm3_link.c) checks in QEMU. The bytes go through an 8
KiB ring drained by UART1's transmit interrupt; a packet that does not fit is dropped whole and
counted. At a reset, which masks every interrupt, the node's reset report sends what the ring still
holds, polled, before its own lines, waiting for room on UART1 for at most 100 ms in all and
counting what it could not send: an ECUReset's `51 01` is not to be lost with the reset, nor is a
host that stopped reading to hold the reset off until the watchdog changes its cause. The report's
third line of counts gives the link's packets received and bad and the bytes sent and cut at the
reset, and its fourth (`can model:`) the model's counts. In every ECUReset run through the bridge on
the development laptop the ring was already empty then (`0 drained, 0 cut`): the transmit interrupt
runs before any task, so it had sent the `51 01` before the diagnostic task asked for the reset. The
CAN controller's own test fills the ring with that interrupt off and shows the flush sending all of
it; test_link_cm3.py's stalled-host reset case (below) shows the bound.
[tools/fcn_tools/canmirror.py](../tools/fcn_tools/canmirror.py) reads the file back into python-can
messages, so the DBC decoder and its E2E check judge the node's telemetry offline, as the system
tests judge it on the host; a packet cut short or damaged is counted as bad, never turned into a
frame. It is the host's codec of all six types too, with a stream decoder for a live link, and
[tests/python/test_canlink_vectors.py](../tests/python/test_canlink_vectors.py) holds it to the
vectors that test_cm3_link.c holds the C codec to in QEMU: their bytes, and the value each one
means. A change to one codec's bytes that is not made to the other fails, and so does a change to
the fields the host reads out of a packet.

**The epoch.** UART1's connection to the host survives a reset of the board (QEMU keeps the
character device), so bytes the host wrote for one start of the node would reach the next. Each
start names itself with a nonce (the retained cell's reset count XOR the low 32 bits of the time)
and acts on nothing it receives before the host answers with SYNC of that nonce: `cm3_can_start()`
queues a lone delimiter (so that a packet the reset cut short cannot swallow what follows), then
ONLINE(nonce), both before it enables any interrupt that writes to the ring toward UART1, and a pass
on timer 1's shared one-shot repeats ONLINE every 200 ms until the SYNC comes. Without a bridge
(UART1 a file) none comes: the node repeats ONLINE for as long as it runs and transmits as ever; the
mirror's readers count ONLINE as a control packet, neither a frame nor bad.

**The link's receive side.** UART1 also receives. Its receive interrupt (IRQ 2, at the model's 0xC0)
cuts the bytes into the same packets with cm3_link.h's stream decoder and hands each block to
cm3_link.h's epoch gate: a packet of the node's own direction counts in `link_bad` at any time, an
echo; before the SYNC every other block, whole or not, is stale (`rx_before_sync`); the SYNC opens
the gate (`link_synced`) and stops the repeats; after it a FRAME_IN or SIM is delivered
(`link_rx_packets`) and a bad block counts in `link_bad`, as does a FRAME_IN whose layout holds no
frame of the bus, by the checks of the host's UDP bus (`can_udp_decode()`). The counts are
cm3_can.h's `cm3_can_stats_t`, read by `fcn_tools.cm3node.read_can_stats()`. The frame of a
delivered FRAME_IN is handed to the model's wire (`can_ctrl_wire_rx()`) at the time its packet
ended, as posix_can.c hands in a frame its transport read, and once the handler has read what UART1
held it ends in a pass. The model puts the frame on its bus, where it arbitrates against the node's
own frames and takes its bit time, and delivers it at its end of frame (`model_rx_frames`): the pass
puts it into the receive FIFO (`rx_delivered`) and calls the driver's ISR with `PLAT_CAN_IRQ_RX`
(`rx_irqs`), as a controller interrupts for a receive FIFO that is not empty; from there the driver
(app/can_io.c), ISO-TP and UDS take the frames as on the host. A frame that passed on a free bus
ends at its arrival, so the receive interrupt's own pass delivers it and also counts it in
`link_rx_delivered`: the passes of the other entry points would deliver it too, only later, so that
count is what shows the receive interrupt's pass. A frame the model refuses is lost and counted by
it, as on the host: `wire_overruns` when its 64-frame wire queue is full, `rx_lost_fault` under a
bus fault or while the node is bus off. A SIM goes to the simulation (below). The wire queue fills
only if more than 64 frames arrive faster than the bus carries them: for the tests' frames, about
0.16 ms each on the bus, that needs a sustained rate above about 120 kB/s on UART1 (20 bytes a
frame), about four times the fastest rate measured on one laptop while the link was designed (6.7 to
32 kB/s, host-dependent, an unrecorded measurement: no result in this repository holds it); a
review's instrumented build saw at most 2 frames in it during the 500-frame burst. So the tests
assert `wire_overruns` 0; nor does the receive FIFO fill (its 512 entries hold more than the largest
burst a test writes, 500 frames), so `rx_fifo_overruns` is not exercised on the target. With UART1 a
file nothing arrives (node A's 40 s run in test_node_cm3.py ends with every receive count 0, the
model's included). The handler clears INTSTATUS.RX before it reads DATA, and then reads while
STATE.RXFULL: QEMU's model holds the interrupt line at INTSTATUS.RX and offers its next byte only
once DATA has been read, so clearing after the reads would wipe the flag of a byte that arrived in
between and stall the link for good (cm3_can.c says why, in the handler). QEMU paces the sender by
the guest's reads: a byte waits in the socket until DATA has been read, so nothing overruns.

[tests/target/test_link_cm3.py](../tests/target/test_link_cm3.py) runs node A through the bridge
(below): its stream starts with the lone delimiter and ONLINE, the bridge answers with SYNC, and the
node is synced with nothing received before it. On the same bus the test is then a tester: node A
answers 9 pings (0x6F0, payloads of 0 to 8 bytes) with pongs carrying the payload, and UDS requests
over ISO-TP from `fcn_tools.diag` (udsoncan and can-isotp, the host's oracle): `22 F1 89` (its
version) and `22 FD 00` (the boot information), whose answers take a first frame and consecutive
frames, which only the tester's flow control, received by the node, releases; `10 03`, then `3E 00`
and `22 F1 86` reading the extended session, and `10 01`. The node's counts end with every frame the
bridge wrote delivered by the model (its own count of delivered frames agrees), none lost and
nothing bad, and some of them delivered by the receive interrupt's own pass (`link_rx_delivered`
above 0). The test also times 50 `22 FD 00` requests one after another and prints the round trips'
minimum, median and maximum to the job's log (and to round_trips.json): a figure of the harness on
the host that runs it, QEMU un-icounted and the link's bytes paced by the host, never asserted. Then
the test is the host's end of the link itself (a TCP listener, no bridge): it answers only after two
ONLINEs; the 20 FRAME_INs, the SYNC of another nonce and the bad block written before its SYNC are
all stale, the echoed ONLINE is bad; once synced the node sends no more ONLINE; 500 FRAME_IN packets
written in one go are each counted once and each frame delivered by the model into the receive FIFO,
none lost on its wire or in the FIFO, some by the receive interrupt's own pass, with the driver's
ISR called for them; and one bad block of each kind (CRC, cut short, unknown type, wrong length,
overlong), an echoed FRAME_OUT and ONLINE, and four FRAME_INs whose layout holds no frame of the bus
(the error flag, a length of 9, a base identifier above 0x7FF, a non-zero pad byte) are counted as
bad, none delivered, without taking the good packet after each along. The CAN controller's own test
shows the stream's start and three ONLINEs without a bridge: the start's and those of two timer 1
one-shots in a row.

**The simulation.** A SIM packet controls the bus and the controller's silicon as the host node's
simulation control does ([can-simulation.md](can-simulation.md): `can.status`, `can.fault`,
`can.inject`); lib/ and app/ can neither send nor see one, and a product's link would not have it.
The receive interrupt queues each SIM the gate delivers (8 at most between two passes; one that
finds the queue full is refused at once) and ends in a pass, whose step after the restart carries
the commands out in order at the pass's time: a status, a bus fault (none, short, dominant, no
acknowledgement), or the next n transmission attempts or received frames destroyed. An unknown op, a
fault out of range or an injection of 0 is refused. Each is answered with a SIM_DONE, written after
the pass has run the model: the id and op, whether it was carried out, the error state, the fault,
TEC and REC, and 12 counts cut to 32 bits (the model's and the driver's,
[cm3_can.h](../platform/cm3/cm3_can.h), THE SIMULATION). `cm3_can_sim()` queues the same commands
from a task, for the CAN controller's own test, which has no link: there, 32 injected transmission
errors take the node error passive at TEC 128 and bus off at 256 with its frame kept, and a restart
brings it back to error active with TEC = REC = 0 before the frame is sent; 24 bus-offs in a row
with 8 frames outstanding and no event taken make 72 state changes, of which the event FIFO takes 56
and merges the rest, so the 8 outcomes still find room and the chain of states stays unbroken; and
without acknowledgement the node stays error passive at TEC 128, never bus off, its frame not done
until the fault is removed. test_link_cm3.py sends SIMs over the link among frames: a status, an
unknown op refused, and one injected receive error that destroys the next frame and not the one
after it, REC 1 in between and 0 after. Under QEMU the receive interrupt reads a few bytes per entry
and every entry that queued a SIM ends in a pass, so a SIM of the link does not find the queue full:
that refusal is defensive and not exercised on the target (the queue's bound is tested through
`cm3_can_sim()`). For the same reason SIMs and frames keep their order packet by packet; within one
entry a frame would go to the model before an earlier SIM, which waits for the entry's pass.

Two cases of test_link_cm3.py reset the node. Across an ECUReset through the bridge the tester gets
its `51 01`, and pings from the request until the bridge has the new start's ONLINE: the new start
answers none of those the bridge had read before that ONLINE (each one the old start answered before
its reset, or one the bridge wrote for the old start, which the new start's gate drops, or one the
bridge emptied out of its queue at the ONLINE), and answers a ping sent after its SYNC. Which pings
are stale follows from the bridge's counters, not from a time: one snapshot gives both the frames it
has read and the starts it has answered. With UART1 a client of the test's own Unix socket, which
the test answers with SYNC and then stops reading, the node's ring fills, and an ECUReset request
written as a FRAME_IN resets the node with the cause REQUESTED, not WATCHDOG: the reset report's
flush gave up at its bound, and its counts show what it cut and what it sent, together at least what
the ring held when the request was written and at most the ring's size (8,181 B of 8,192 cut and
none drained in the runs on the development laptop). A Unix socket, not TCP: in a scratch run on the
development laptop TCP's buffers took about 240 KB, 40 s of the node's telemetry, before UART1 had
no room, even with the listener's receive buffer and segment size set as small as Linux allows.

[tests/target/test_link_clear_order_cm3.py](../tests/target/test_link_clear_order_cm3.py) keeps the
receive interrupt's order a regression check, over its own TCP listener (no bridge), as
test_link_cm3.py's gate, burst and bad-block cases use: a variant of node A built with
`FCN_CM3_FAULT_RX_CLEAR_LATE` (tests/cm3/CMakeLists.txt; the shipped node is not changed by a byte)
clears after its reads. Each start is synced first (SYNC with the nonce of its first ONLINE), since
the gate would drop every packet before it; then within three starts of ten rounds of 50 FRAME_IN
packets the variant stalls, at its SYNC or in a round, counting fewer than 50, with a byte held in
DATA, INTSTATUS.RX clear and IRQ 2 neither pending nor active; the shipped node is synced at every
start and counts all 50 of every round of three starts. Where the race falls is the host's: on a
laptop at a load average of 11-16, before the node delivered the frames it received, of 70 synced
starts of the variant 31 stalled at the SYNC, 35 in the first round and 4 in the second or third;
before the link had its epoch (no SYNC), one start of 70 went ten rounds without a stall. Now each
round's 50 frames reach the CAN driver, and one of them, 0x6F0, is a ping the node answers; the
other identifiers, `(i*37)&0x7FF`, are none the node consumes.

**On the bus.** [tools/fcn_tools/canbridge.py](../tools/fcn_tools/canbridge.py) joins a bus of
the host (a UDP bus slot, which it sends from, or SocketCAN) as one participant and connects it
to UART1: QEMU's UART1 is a TCP client of the bridge, and every FRAME_OUT the node writes is
sent on the bus, as a node sends its frames; the bridge keeps every byte the guest wrote in
uart1.bin, which the mirror's readers take as before, and its counters in canbridge.json. A
target test gets such a run from `TargetBoard.bridged()`
([tests/target/conftest.py](../tests/target/conftest.py)).
[tests/target/test_bridged_telemetry_cm3.py](../tests/target/test_bridged_telemetry_cm3.py)
reads node A's telemetry as a second participant of the test's UDP bus: the frames it received
are, in their order, the FRAME_OUT packets of uart1.bin, decoded with the DBC and E2E-checked as
test_node_cm3.py does from the file. Three seconds into the run the bridge's reader stops
reading while the node goes on transmitting, until its socket holds more than two of the node's
8 KiB rings (or 6 s pass), and no frame is lost: the node's `mirror_dropped` stays 0, although
more bytes waited than its ring holds (the test asserts that too, so the pause shows
something). The pause ends at an amount of bytes, not after a time, because a loaded host slows
the guest: fixed pauses of 2 and 4 s on the development laptop left 8-26 KB, the least under
load. TCP is why nothing is lost: the connection's buffers held what the node wrote meanwhile,
where a Unix socket takes about 280 bytes of QEMU's one-byte writes: in a scratch run with the
bridge on a Unix socket the node's ring, then 2 KiB, overflowed and lost hundreds of frames
(about 540 on that laptop, host-dependent).

What this tests on the Cortex-M3: can_tx, the transmit queue and the driver's ISR in a real NVIC
interrupt, with the frames paced by the model; the contract
([tests/target/test_can_cm3.py](../tests/target/test_can_cm3.py) with
[tests/cm3/can_selftest.c](../tests/cm3/can_selftest.c), which waits for each check's outcomes: bus
order, the ninth frame refused, the abort mark, an abort of the frames the model holds, invalid
frames, two of timer 1's one-shots in a row, the simulation's commands and their bounded queue, 32
injected transmission errors taking the node error passive at TEC 128 and bus off at 256 and a
restart bringing it back with TEC = REC = 0, 72 state changes with 8 frames outstanding that lose no
outcome, no acknowledgement holding the node error passive at TEC 128 without bus off or TX_DONE,
the link's opening and its repeated ONLINE, a mirror that holds exactly the frames sent and a
SIM_DONE for every command, a full ring sent by the reset report's flush with the transmit interrupt
off); and all telemetry, Heartbeat, PackStatus, NodeInfo, BootInfo
and TaskStats, decoded, the protected ones E2E-checked, with every frame sent by the model at the
first attempt ([tests/target/test_node_cm3.py](../tests/target/test_node_cm3.py)).

The reception of frames through the model, the receive task, ISO-TP and UDS run on the Cortex-M3
too, through the bridge ([tests/target/test_link_cm3.py](../tests/target/test_link_cm3.py), above),
and so does a whole update over the bus, with the model transmitting the node's frames and receiving
the tester's ([tests/target/test_update_cm3.py](../tests/target/test_update_cm3.py)): from a tester
on the test's UDP bus, the host's flasher
(`python -m fcn_tools.flasher --slow-link --slot-a A --slot-b B`, node 2.0.0 linked for each slot)
downloads node B into slot B of node A 1.0.0, which checks and commits it, resets at the ECUReset
and starts it as the trial; the flasher finds the trial over the bus and confirms it (or finds it
confirmed by its own window, whichever comes first on the host), and the next power-on starts node B
confirmed. The test asserts the report (the host's steps, with `linked_slot` after `boot_info`), the
console of both starts, both starts' counts (nothing bad, lost or left in UART1's ring at the
reset), the bridge's counters, the stream on UART1 (every frame in the DBC, no bad block) and the
flash read both ways. It prints the rate of the bytes the bridge wrote to the guest during the
transfer, a figure of the harness on the host that runs it (QEMU un-icounted, the link's bytes paced
by the host), never asserted: 3.1-11.8 kB/s over the transfer in 22 runs on the development laptop,
shared with other work at a load average of 4-28 on its 8 CPUs. The module's second case,
`test_a_bad_image_is_refused_at_the_check`, downloads, over the same bus but as one positional image
without `--check-linked-slot`, an image that does not validate: the test payload linked for slot B
with one bit of its last payload byte flipped, so that its digest breaks and its vector table does
not. Node A erases slot B, takes the transfer and refuses the image at the check routine with
`7F 31 72` (generalProgrammingFailure, as on the host in
[test_download_faults.py](../tests/system/test_download_faults.py)); the flasher stops there, with
no ECUReset, the node, watched for 5 of its seconds with no second start, still answers on the bus
from slot A, confirmed, slot B stays WRITING in the flash, and the next power-on starts slot A.
After the update the first case also asserts the controller's end state through the bridge's sim
port (`can.status`: error active, TEC and REC 0, no bus off, no failed attempt) and node B's
update monitor copied out of the stopped guest (CONFIRMED, no period with a bus off). The third,
`test_a_trial_nobody_acknowledges_does_not_confirm_until_heard`, stages node B as the trial and
starts it on a bus where nobody acknowledges: the bridge holds the fault `noack` and applies it
right behind the trial's first SYNC. The controller goes error passive at TEC 128 without bus off,
a listener on the bus hears nothing of the node, and the fault is held for twice the trial's 5 s
window in the node's own seconds; 22 FD 00 read at once after its removal still finds the trial
WAITING, and polled, CONFIRMED by its own window. The monitor counts periods without an
acknowledged frame and periods not error active, none with a bus off, and the confirm asked for no
earlier than a whole window after them. (A stall of the test of 5 s or more between the removal
and the first read would read CONFIRMED: accepted, rarer than the 500 ms watchdog's exposure.)
The fourth, `test_a_bus_off_in_the_trial_restarts_its_window`, stages node B the same way and has
the bridge, armed through `TargetBoard.bridged(arm=...)`, send `can.inject tx 32` right behind
the trial's first SYNC: the model fails the trial's first 32 attempts, so the controller goes
error passive, bus off once, and back to error active after app/can_io.c's hold-off and lib/can's
recovery, and the trial is still confirmed by its own window. The test asserts `can.status`
error active with `bus_off` 1, at least three state changes in node B's counts, 19 02 FF listing
CAN_BUS_OFF (U1001-00, 0xD00100) confirmed, and in the monitor at least one period with a bus
off and the confirm asked for no earlier than `periods_needed + bus_off_periods`; not the periods
not error active (one bus off and its hold-off can fall between two health periods) nor the late
resyncs. The bus off falls in the trial's first period, which as a rule fails the other CAN
conditions too, so the longer window shows as one more period asked for, not as a window
restart, and the bus-off condition alone is, like the other two, left to the unit tests below.
Bus faults reach the node through the bridge too: its sim port serves the host's simulation
control, and [tests/target/test_bus_cm3.py](../tests/target/test_bus_cm3.py) runs the host's tests
of a short, a bus held dominant, destroyed transmissions and receptions and no acknowledgement on
node A with the host's client, and holds a fault through a reset of the node
([can-simulation.md](can-simulation.md#a-qemu-guest-on-the-bus)), so the transmit queue's hold-off,
restart request and recall of stale values run on the Cortex-M3. What these tests do not test: a
burst at the bus's rate (the frames the bridge writes reach the model at the link's rate, slower
than the bus carries them, so the wire queue never fills;
[below](#what-qemu-cannot-show)).
The confirm of a trial needs CAN conditions (error active, no bus off, an acknowledged frame in
every health period, [app/update.h](../app/update.h)); on a bus no other node disturbs (no fault, no
other controller's errors) they hold as the model's verdict, and under an unacknowledged bus the
trial's confirm waits until the bus hears it again (the third case above), so the target shows the
CAN conditions evaluated and holding a confirm back, and the monitor counting the periods that
fail them, not only the supervision part. It does not show either condition alone: without an
acknowledgement every period is both unacknowledged and not error active (the monitor counts them
equal), so a confirm that ignored one of them would still wait; each on its own is covered by
the host's unit tests ([tests/unit/test_update.c](../tests/unit/test_update.c)). In the first
case the flasher's routine usually confirms before the monitor has judged a period, so its
figures are those of a routine confirm. The bench's W1 to W3 have no bridge, so the deep stack
paths of can_rx, diag and the flash task's slot writer do not run in them; its W4 runs them ([the
measured figures](#the-measured-figures)): an update of node A over the bus with the flasher,
measured in node A after the commit and in the trial after its confirm, and the bench writes no
result unless that update committed the whole image, the trial ended CONFIRMED and each of the
two starts put into its receive FIFO every frame the bridge took from the bus for it. Its W5 runs
a trial through a bus-off: the bridge arms `can.inject tx 32` behind the trial's first SYNC, so
the transmit task's bus-off, hold-off and restart run in the figures, and the bench writes no
result unless the update monitor counted a period with the bus-off (`bus_off_periods` at least 1)
and the trial still ended CONFIRMED. Next to the main stack's peaks it gives the static chain of
the model's handlers (`msp.model_static_chain_bytes`): GCC's `-fstack-usage` and call graph of the
build's own cm3_can.c and can_ctrl.c, compiled again by the build's commands into the bench's work
directory (their code checked byte for byte against the build's objects), so the simulator's share
of the main stack is visible; calls out of those two files are not in it.

## The measured figures

Every figure in this section is from [results/target.json](../results/target.json), with the
member it comes from; [target.png](../results/target.png) plots the stacks and the regions.
[bench/target.py](../bench/target.py) made it from the committed tree 5694d61 (`build.tree`;
every binary's and every reported build id is that tree's) with its defaults: five workloads,
each run 5 times, every run on a new flash file (`config.runs`), and W4 measured twice in each
run, so that the stacks have six records of 5 runs each (`stacks.<task>.runs`):

- *W1*: node A in lib/boot's factory state, adopted, 60 s of guest time across the tick wrap at
  20 s;
- *W2*: node B staged behind node A, its trial confirmed, then started confirmed after a second
  power-on;
- *W3*: the payload that faults staged behind node A, rolled back after 3 attempts, node A
  running on;
- *W4*, an update over the bus: node A 1.0.0 on a UDP bus of its own through the bridge, and the
  host's flasher with `--slow-link --no-reset --slot-a --slot-b` (`config.w4.flasher_options`)
  downloading node 2.0.0 into slot B in blocks of 1,024 bytes (`config.w4.block_data_bytes`);
  *W4/A* is node A measured after the download, the check and the commit, before the reset,
  and *W4/B* the same run after the bench's ECUReset: the trial of node 2.0.0 after its UDS reads
  and the routine's confirm (`workloads.W4/A.description`, `workloads.W4/B.description`);
- *W5*, a bus-off in a trial: node B staged behind node A on a bus through the bridge, which sends
  `can.inject tx 32` right behind the trial's first SYNC (`config.w5.armed_at_first_sync`), so that
  the controller goes bus off from the trial's first frames, recovers, and the trial confirms
  itself by its own window.

[measurements.md](measurements.md#target-the-node-and-its-bootloader-on-the-cortex-m3-qemu) says
how each figure is measured. The build is the cm3 preset (`config.flags`: -Os -g, -mcpu=cortex-m3
-mthumb, newlib-nano, -ffunction-sections -fdata-sections, --gc-sections), on QEMU 8.2.2 with
`config.icount` "off". No figure here is a time but the one under "qemu", which is QEMU's.

**What W4 and W5 did**, the same in each of their 5 runs. W4's flasher committed the image with
every step ok and no NRC: 72,288 bytes in 71 blocks, all 71 answered (`w4.runs[].flasher`: `result`
"committed", `steps_ok`, `nrcs`, `bytes`, `blocks`, `blocks_answered`); the trial was confirmed by
the confirm routine the bench sent, before its own window (`w4.runs[].trial.confirmed_by`
"routine"); and each start put into its receive FIFO every frame the bridge had taken from the bus
for it, 10,389 of 10,389 in node A and 8 of 8 in the trial (`w4.runs[].reception`: `rx_delivered`
against `frames_in_synced`), with no bad block in the node's stream at the bridge and no frame of
the bus lost on its way to the guest (`w4.runs[].bridge`: `link_bad` 0, `transport_overflow` 0). In
W5 the guest carried out the injection (`w5.runs[].injection[].reply`: `tx_errors` "32"); the
controller failed 32 attempts, went bus off once and was error active again before the stop with TEC
and REC 0 (`w5.runs[].can`: `tx_failed` 32, `bus_off` 1, `bus_off_events` 1, `state` "active", `tec`
0, `rec` 0); and the update monitor ended CONFIRMED, with one period with a bus-off, one without an
acknowledged frame, one not error active and no window restart, and the confirm asked for in period
51, one after the 50 of a window (`w5.runs[].monitor`: `state`, `bus_off_periods` 1,
`unacked_periods` 1, `not_active_periods` 1, `window_restarts` 0, `requested_period` 51,
`periods_needed` 50).

**Task stacks.** Method A is the node's own report: the kernel's high-water mark of each task,
which the node sends in BMS_TaskStats (`plat_stack_task()`, the figure `plat_stack_report()` gives
for that task, [cm3_stack.c](../platform/cm3/cm3_stack.c)), read from the last BMS_TaskStats of
each task in the UART1 mirror. Method B is the host's: a scan of the 0xA5 paint in a copy of each
stack taken from the stopped guest over QMP. B is read after A's last frame of a task, and a
high-water mark only grows, so B - A is at least 0; it was 0 to 64 B
(`summary.method_b_minus_a_min`, `summary.method_b_minus_a_max`): 0 in every task and run but one,
the health task in W4/B's run 5, at 64 B, within the 64 B an exception frame and the port's
context save can add without deeper code (`stacks.<task>.a_and_b_agree` true for every task). The
margin is configured - maximum peak of either method - 64 B, the 64 B for an exception frame and
the port's context save that may not have landed at the deepest point. Most peaks were the same
in every run of a workload; those that were not differ by at most 64 B
(`stacks.<task>.peak_a_bytes.by_workload.<W>.spread`, `peak_b_bytes.by_workload.<W>.spread`).

| Task | Configured (`configured_bytes`) | Peak A (`peak_a_bytes.max`) | Peak B (`peak_b_bytes.max`) | Margin (`margin_bytes`) | Where the peak was reached (`by_workload`) |
|---|---|---|---|---|---|
| can_rx | 2,044 | 260 | 260 | 1,720 | every workload |
| sensor | 2,044 | 292 | 292 | 1,688 | every workload |
| process | 2,044 | 516 | 516 | 1,464 | W4/A (476 in the others) |
| can_tx | 2,044 | 740 | 740 | 1,240 | W5 (292 in the others) |
| health | 2,044 | 980 | 1,012 | 968 | A in W4/A, B in W4/B (948 in the others) |
| flash | 2,048 | 1,364 | 1,364 | 620 | W4/A and W4/B (1,340 in W2 and W5, 1,020 in W1 and W3) |
| IDLE | 1,020 | 196 | 196 | 760 | every workload |
| diag | 2,048 | 556 | 556 | 1,428 | W4/B (492 to 500 in W4/A, 260 to 276 in the others) |

The members are under `stacks.<task>`. No task is marked as not exercised: each task's
`covered_by` names the records whose paths the bus drove (W4/A "download, check, commit (image
A)", W4/B "ECUReset, trial start, UDS reads, routine confirm (image B)", W5 "bus-off and recovery
in a trial (image B)"), and the result's `not_exercised` says why that holds: the bench writes a
result only when every W4 run committed the whole image with its check step ok, its trial ended
CONFIRMED and each start received every frame the bridge took from the bus for it, and every W5
run counted a period with a bus-off and ended CONFIRMED. The configured size is what the task
really has: 2,044 or 2,048 of a 2,048-byte stack, and 1,020 of IDLE's 1,024, because the port
aligns the stack's top down to 8 bytes ([cm3_stack.h](../platform/cm3/cm3_stack.h)). The smallest
margin is the flash task's 620 B (`summary.smallest_task_margin`, `smallest_margin`), reached in
W4/A, where the flash task takes the download, checks it and commits it, and in W4/B, where it
confirms the trial; no margin is below 0 (`margins_below_zero` empty). A peak is the deepest point
these runs reached, not a bound. can_rx's is 260 B in every workload, in W4/A with 10,389 frames
received as in W1 to W3 with none.

**The main stack** (4,096 B, `msp.size_bytes`): main() before the scheduler 936 B at most
(`summary.msp_main_before_scheduler_peak`; 840 B in every run but W5's run 5,
`msp.main_before_scheduler_peak_bytes`), the handlers since the first task started 744 B at most
(`summary.msp_handler_peak`), margin 3,096 B (`summary.msp_margin`). main()'s figure is the paint's
depth when the scheduler starts, so it includes any interrupt handler that ran on top of main():
timer 0's from `cm3_time_start()` on, the model's after `cm3_can_start()` enabled them. Which
handler took W5's run 5 96 B deeper is not known: where in main() an interrupt lands depends on the
host's timing, since QEMU runs without -icount. The handlers' peak by workload, the highest of its
runs (`msp.by_workload`): 600 B in W1, W2 and W3, 744 B in W4/A, 680 B in W4/B and 704 B in W5. It
holds the model's passes and the driver's ISR, and with a bridge UART1's receive interrupt and the
link's decoder too. In tree 10be65f, where a CAN stand-in that only transmitted was in the model's
place, it was 224 B (`msp.pre_m8_handler_peak.bytes`, from that tree's result). GCC's static chain
of the model's handlers through cm3_can.c and can_ctrl.c is at most 648 B, on UART1's receive
interrupt (`msp.model_static_chain_bytes`: `max`, `entry` UART1_RX_Handler; 536 B on timer 1's, 528
B on IRQ 31's, 12 B on UART1's transmit interrupt, `by_entry`), a count, not a measurement, without
the frames of the calls out of the two files and the 32 bytes the CPU stacks on entry.

**The bootloader's stack** (8,192 B, `bootloader.stack_bytes`), its own "stack peak" line at every
start, by the case its select line names (`summary.bootloader_peak`, margins in
`bootloader.cases.<case>.margin_bytes`):

| Case | Peak | Margin |
|---|---|---|
| factory adopt (W1) | 1,376 | 6,752 |
| rollback (W3) | 1,376 | 6,752 |
| confirmed (W2, W4/A) | 1,212 | 6,916 |
| trial (W2, W3, W4/B, W5) | 1,212 | 6,916 |

**Region use** against the budgets of the memory map (`regions`):

| Region | Program | Used | Budget | Share |
|---|---|---|---|---|
| BOOT (the bootloader's loaded bytes) | fcn_boot_cm3 | 22,788 | 65,536 | 34.77 % |
| RAM (.data, .bss and the main stack) | fcn_boot_cm3 | 11,384 (3,192 + 8,192) | 130,816 | 8.70 % |
| RAM | fcn_node_cm3_a, fcn_node_cm3_b | 88,032 each (83,936 + 4,096) | 130,816 | 67.29 % |
| a slot's payload (the raw payload) | fcn_node_cm3_a, fcn_node_cm3_b | 72,032 each | 1,048,320 | 6.87 % |

(`regions.boot.used_bytes`, `regions.ram.<program>.used_bytes`, `.data_and_bss_bytes`,
`.main_stack_bytes`, `regions.slot.<program>.used_bytes`, and each `share`; the summary has the
same as `boot_region_use`, `ram_use` and `slot_use`.) The node's largest .bss symbols
(`sizes.fcn_node_cm3_a.top_bss`) are heap_4's heap, `ucHeap`, 16,384 B, and three of the CAN
driver's ([cm3_can.c](../platform/cm3/cm3_can.c)): the 512-entry receive FIFO, `s_rx_storage`,
12,288 B; the ring toward UART1, `s_mirror`, 8,192 B; and the controller model, `s_ctrl`, 4,656 B.
heap_4 sets its heap up at the first pvPortMalloc(), and no run did
(`summary.heap_set_up_in_runs` 0), so the result gives no heap minimum.

**Sizes.** `size -A` of each program is under `sizes.<program>.size_a`: the bootloader's .text is
22,504 B, the node's 71,740 B in either slot. Per library, the bytes each takes in the link are
under `sizes.<program>.libraries`, with the merged strings and constants and the alignment fill
in rows of their own. lib/boot's two objects are given in two figures that are not the same
thing (`sizes.lib_boot_objects`):

- *compiled*, `arm-none-eabi-size` of each object file of the cm3 build, the code and read-only
  data of every function in it: boot.c.obj 3,735 B and boot_writer.c.obj 1,059 B
  (`summary.lib_boot_object_text_compiled`);
- *linked*, the .text each object takes in a program's link, after --gc-sections and with its
  strings merged across the program: in the bootloader boot.c.obj 3,258 B and boot_writer.c.obj
  0 B (it writes no slot), in each node 2,542 B and 920 B
  (`summary.lib_boot_object_text_linked`).

**Counters**, per run (`counters.log`, `counters.can`, each with its maximum and by workload): the
log ring dropped no line (`summary.log_dropped_lines` 0) and filled to at most 143 B of its 4 KiB
(`summary.log_ring_peak`). The CAN driver refused no frame (`refused` max 0) and dropped none on
its way to UART1 (`wire_tx_dropped` max 0), and the model sent every frame the driver reported
done (`model_tx_frames` equal to `done` in every run). Only W5 failed transmissions and aborted
frames: 32 failed attempts in each of its runs, the injected ones (`tx_attempts_failed`, 0 in every
other workload), and 3 to 6 frames aborted (`aborted.by_workload.W5`, 0 elsewhere), which the
transmit queue asks for when the controller goes bus off. How many frames and lines a run of fixed
guest time holds depends on the host.

**Boot records** (`boot_records`, one per start): every W1 run adopted node A (VTOR at entry
0x21002100, hand-off slot A confirmed, event adopt); every W2 run started node B as a trial,
attempt 1, at 0x21102100, and after the second power-on as the confirmed image; every W3 run
started the faulting payload in B for attempts 1 to 3, the second and third after an
IMAGE_FAULT, then node A with the hand-off ROLLBACK and reset cause IMAGE_FAULT; every W4 run
started node A 1.0.0 confirmed at 0x21002100 and, after the ECUReset, node 2.0.0 in slot B as a
trial, attempt 1, at 0x21102100 with the reset cause REQUESTED; every W5 run started node B as a
trial, attempt 1, at 0x21102100. One run was repeated (`repeated`): W5's run 4, whose first
attempt had a WATCHDOG start after its power-on, which no workload causes; its record is the
second attempt's, which started once, at its power-on. The host's load average was 0.49 at the
bench's start and 0.37 at its end (`provenance.host.load_average_at_start`,
`.load_average_at_end`), which says nothing of the moment of that start.

**The one QEMU figure.** The test payload `loop` runs 40,000,000 instructions (`subs; bne`,
written in assembly) against timer 0, five times a run. QEMU without -icount ran a median of
1,472.5 guest instructions per microsecond of timer 0 on the development laptop
(`summary.qemu.guest_instructions_per_virtual_us`; 1,155.4 to 2,114.9 over the 25 loops,
`qemu.instructions_per_virtual_us`): 58.9 times what a 25 MHz Cortex-M3 retires at most
(`qemu.times_a_25_mhz_m3_at_most`). It is how fast QEMU ran guest code on that host, never a
figure of the node, and the measured reason why no time of the node on QEMU is one: timer 0
follows the host's clock, and the guest runs as fast as the host lets it.

-icount would not fix that. With `-icount` and sleep=off, SysTick ran at half the rate of timer 0
when it was tried, so the FreeRTOS tick and the platform's clock would disagree by a factor of
two; with sleep=on virtual time is real time again, and neither mode is cycle-accurate
(the module text of [tools/fcn_tools/qemu.py](../tools/fcn_tools/qemu.py)). The finding has no
figure in the results.

## How the target tests run

[scripts/test-target.sh](../scripts/test-target.sh) builds the cm3 preset (warnings are errors)
and runs every test labelled for the target, in two parts:

1. **In parallel, through CTest**, each program run in QEMU by
   [tools/cm3_run.py](../tools/cm3_run.py): lib/'s unit tests (every program of
   [tests/unit](../tests/unit) but the two that start threads), the board layer's
   ([tests/cm3](../tests/cm3): the write guard, the checks before the jump, the watchdog's
   start, the packets of UART1's link), and the planted defects of tests/cm3/planted.c (a
   division by zero, a bus fault, a stack overflow, a hang), which pass only if the runner
   reports each with its function and file:line.
2. **Serially, through pytest** (marker `target`, [tests/target](../tests/target)): the link
   contract of every ELF and raw payload; the slot each raw payload and the node is linked for, by
   `fcn_tools.image.linked_slot()` (lib/bootimg's checks of the vector table), and the flasher's
   step `linked_slot` passing each node image for its own slot and refusing it for the other
   ([test_linked_slot_cm3.py](../tests/target/test_linked_slot_cm3.py)); the boot scenarios with the
   test payloads of [tests/cm3/payload](../tests/cm3/payload) and the fault-injection bootloaders;
   the FreeRTOS self-test (time across a wrap from a task and an interrupt, a critical section
   against IRQ 31, the log ring paced, flooded and with a task and an interrupt against each other,
   the high-water mark of a known 600-byte frame, every fatal path); the CAN controller's test
   ([test_can_cm3.py](../tests/target/test_can_cm3.py): lib/can's model in the guest's interrupts,
   with bus order, the ninth frame refused, the abort mark and an abort of frames the model holds,
   invalid frames, two TIMER1 one-shots in a row, bus off and its restart, a flood of state changes,
   no acknowledgement, the simulation's commands, the stream's lone delimiter and repeated ONLINE,
   the mirror, and a full ring sent by `cm3_can_flush_bounded()`, the reset report's polled flush,
   with the transmit interrupt off); UART1 as a TCP client of a listener on the host (QEMU connects
   as it starts, and does not start without the listener); the link's epoch, node A's ONLINE
   answered by the bridge's SYNC, and, over that connection, everything before the SYNC dropped and
   no ONLINE after it; node A answering pings and UDS requests (`22 F1 89`, `22 FD 00`, `10 03`, `3E
   00`) from a tester on a UDP bus through the bridge, with 50 timed `22 FD 00` round trips printed;
   an ECUReset through the bridge answered with `51 01`, whose new start answers none of the pings
   the bridge read before its ONLINE; an ECUReset written over a Unix socket that the test stopped
   reading, whose reset report cuts what the full ring holds at its bound, so that the reset's cause
   stays REQUESTED; UART1's receive side, node A counting the packets the test writes to it over its
   own listener and delivering their frames, and the bad blocks, echoes and FRAME_INs that hold no
   frame of the bus as bad, and SIMs among frames, each carried out or refused and answered with a
   SIM_DONE; a variant of node A that clears the receive interrupt's flag after its reads stalling
   the link where node A does not, each start synced first; node A's telemetry read from a UDP bus
   through the bridge, equal frame for frame to UART1's stream, none lost while the bridge's reader
   stops until more than two of the node's 8 KiB rings wait in its connection, or 6 s pass; an
   update over that bus, the host's flasher downloading node B into slot B and resetting the node
   into the trial, the trial confirmed (by the flasher's routine or by its own window, whichever
   comes first on the host), the controller error active with no failed attempt and the monitor
   CONFIRMED, and node B starting confirmed at the next power-on, with the transfer's inbound byte
   rate printed ([test_update_cm3.py](../tests/target/test_update_cm3.py)); an image that does not
   validate refused at the check routine with `7F 31 72`, the node staying on slot A; a trial on a
   bus where nobody acknowledges, error passive at TEC 128 and silent, still WAITING when the fault
   is removed after twice its window and then confirmed by its own window, its monitor counting
   the unacknowledged periods; bus faults applied through the bridge's sim port
   ([test_bus_cm3.py](../tests/target/test_bus_cm3.py): a short taking node A bus off again and
   again and its return, a bus held dominant taking it error passive without bus off, five
   destroyed transmissions raising its failed attempts by exactly five with no heartbeat lost,
   three destroyed receptions kept from the application, no acknowledgement holding it error
   passive at TEC 128 without bus off, and that fault held by the bridge through a reset of the
   node); the harness's repeat of a bridged run after a host-load watchdog start or after a
   flasher step failed by a stall of the host, checked with fakes
   ([test_bridged_repeat_cm3.py](../tests/target/test_bridged_repeat_cm3.py)); and the node
   scenarios: node A adopted for 40 s of guest time across the tick wrap, its mirror decoded with
   the DBC and E2E, its stacks by both methods within 64 B, its build id the ELF's, nothing received
   on UART1 without a bridge; node B staged, confirmed after its window and started confirmed after
   a power-off; a faulting trial rolled back behind node A. The flash files are made by the host's
   flash tool (the release preset's, which the script builds).

A test asserts what happened, never how long it took, and waits for an outcome with a timeout far
above what it needs. Without the cross toolchain, newlib or QEMU the script says so and exits 0;
with `FCN_REQUIRE_TARGET=1` it fails instead. The reports are in
`$FCN_BUILD_ROOT/cm3/test-results/`: the JUnit files, each unit-test program's QEMU command line
and output, and each scenario's UART0 log and UART1 file, with a bridge's counters
(canbridge.json) for a run on a bus, the flasher's report (flash_report.json) and the inbound
rate (inbound_rate.json) for an update over it (and its flash files when it failed).
`scripts/test-system.sh` leaves the `target` marker out.

**CI's `target` job** ([.github/workflows/ci.yml](../.github/workflows/ci.yml)) runs on
ubuntu-24.04 in parallel with the `check` job, with a 30-minute timeout and
`FCN_REQUIRE_TARGET=1`, so a missing tool fails it. It installs gcc-arm-none-eabi,
libnewlib-arm-none-eabi (named, since it is only a recommendation of the compiler) and
qemu-system-arm, prints their versions, builds the cm3 preset, runs
`scripts/static-analysis.sh --target cm3`, `scripts/test-target.sh` and
`scripts/buglog-verify.sh --target` (bug
[013](bug-log.md#013-a-test-read-a-window-of-one-byte-enums-as-an-array-of-int) is the
target's), and always uploads the test results.

**Host load.** QEMU without -icount keeps its guest clock running while its CPU thread is held up,
so a stall of the host can let a watchdog expire with nothing wrong in the guest: the bootloader's
2 s for an image's start, the node's 500 ms. The target tests therefore run serially, and a reset
cause WATCHDOG that a test does not cause fails it with a "host load?" hint
([tests/target/conftest.py](../tests/target/conftest.py)), so that it is not mistaken for a
bootloader bug. Node A's 40 s run, the longest, is repeated once when its only fault is such a
reset, with a warning in pytest's summary and the first attempt's files kept; a second one fails
(test_node_cm3.py's module text). A bridged run on the bus is repeated the same way
(`TargetBoard.repeat_on_watchdog()`, which writes repeated.txt), and so is a power-on without the
bus that runs seconds of guest time (`power_on(repeat=True)`: node B's trial with its 5 s window,
and the runs until node B, node A after a refused update, or node A after a faulting trial's
rollback has been alive 2 s), from the flash file as it was before it; the payload runs of
tests/cm3/payload, a fraction of a second outside the expiries they cause, are not. A run that
resets the node itself names the starts it causes, in their order (`expected_starts`: one
REQUESTED start, for test_link_cm3.py's ECUReset case and for the update; the faulting trial's
three IMAGE_FAULT starts), and the FATAL lines it causes (`expected_fatal`: the trial's three
UsageFaults), which then do not rule the repetition out, so that a WATCHDOG start before or after
them is repeated too (a run may end before the starts it would have caused); a start or a FATAL
line the run does not name, one out of their order, or one more than it names, still does. A run
that updates the node with the flasher is also repeated once
(`TargetBoard.repeat_on_host_stall()`) when both of these hold: the flasher's failed step has an
error a stall gives (a timeout, an unexpected response, or can-isotp's blocking send that failed or
did not end), and the bridge saw the guest's bytes pause for more than 0.3 s and then resume during
that step or the one before it. A wedged node never resumes, and a link too slow for one of the
flasher's waits, with no pause in it, is a limit of the link to fix (the waits of `--slow-link`), so
neither is repeated. An attempt counts as one watchdog fault however many WATCHDOG starts it has: a
chain of them is the same stall of the host seen more than once, which the stand-in the CAN
controller replaced had as well, so it gets no repeat of its own, and a looser rule would hide a
real watchdog fault. A host loaded far beyond its CPUs can therefore fail a bridged run twice in a
row; the remedy is the host's load, not the test. The controller model costs QEMU more host time
than that stand-in did, which completed each frame at once: a timer 1 interrupt and two passes for
every frame node A sends. In the bridged telemetry run on the development host, at loads of 3 to 5,
the QEMU process used 0.20 to 0.34 of a CPU (median 0.24) against the stand-in's 0.14 to 0.20
(median 0.19), so the ranges touch (harness figures of that host, not the node's), and a pass that
leaves an armed timer alone did not change that measurably. Under load, runs of both lost ticks
against the time base and had watchdog starts, at rates a few runs could not tell apart. The
self-test's contention phase waits for enough lines from timer 1's interrupt and gives the same hint
when a loaded host holds it off to its cap. The bench does the same with a start after a WATCHDOG
reset no workload causes, and with a W4 run that a stall of the host failed by the same rule (its
flasher's step, `tester.host_stall()`, or one of the bench's own steps after the reset, an error a
stall gives with such a pause in that step or the one before it): the run is repeated once and
recorded (`repeated`), and a second one writes no result. The pauses W4 makes itself count for none
of its steps: the window of the bench's own steps opens only once the guest has written again after
the bench stopped node A to measure it, and after the ECUReset only once the bridge has synced the
node's restart.

## Deviations from the phase 7 plan

- **The fault and NMI paths print no stack report.** The plan had the platform print the stack
  report before every reset. plat_reset() does; the exception paths flush the
  log ring and print their FATAL line, but no stack report, because it walks the kernel's task
  list, which the fault may have broken, and a fault inside the handler would lock the CPU up
  with no reset (the text at the top of [cm3_reset.h](../platform/cm3/cm3_reset.h)).
- **Node A's 40 s run is repeated once on a host-stall watchdog**, with a warning, as described
  under [host load](#how-the-target-tests-run): QEMU runs without -icount, and a stall of the
  host has let the node's 500 ms watchdog expire on a quiet host
  (the module text of [test_node_cm3.py](../tests/target/test_node_cm3.py)).
- **No heap figure.** The plan listed heap_4's minimum ever free among the measurements; heap_4
  never set its heap up in any run (`counters.heap.set_up_in_runs` 0), so there is no minimum
  to report, and the result gives none.
- **The bootloader's peak is given in four cases**, not three: rollback, which W3 reaches, besides
  factory adopt, confirmed and trial.

## What QEMU cannot show

The target tests prove what the code does on a Cortex-M3 as QEMU models it. Where QEMU is weaker
than silicon, the build and the code enforce what silicon would, and no test here is proof for
hardware:

- **VTOR is masked only to 128 bytes.** QEMU accepts any 128-aligned table address, while ARMv7-M
  requires a table aligned to its size rounded up to a power of two: 256 for the AN385's 48
  words. A table aligned to 128 but not 256 runs in QEMU, so QEMU cannot show that the alignment
  is right, and a real part is not required to take its vectors from such a table. So the
  alignment is enforced where QEMU would not notice it: an `ASSERT` of image.ld, two static
  asserts of flash_table.h and check 1 of bootimg_entry.h, tested on the host
  (`test_a_table_aligned_to_128_but_not_256_is_refused`), since no image the build can link fails
  it.
- **8 priority bits against 3.** QEMU implements 8, the CMSDK Cortex-M3 3. Priorities that differ
  only in the low bits would be distinct in QEMU and equal on the part, and the port's probe and
  its bit-0 assert see QEMU's 8. Every priority here is a multiple of 0x20, which means the same
  with 3 bits; that the part implements 3 is CMSDK_CM3.h's statement, not checked on hardware.
- **RAM is zeroed at a power-on.** A new QEMU process starts with every RAM zeroed, so the cell
  of a power-on always fails its magic, never its CRC or its version, and holds no garbage that
  could pass. A real part's RAM after power-on holds whatever it powers up with; the cell's
  magic, version and CRC are there for that, and their paths run only in the host's unit tests
  of retained_cell.
- **Code runs from the memory being programmed.** The flash is RAM: the node runs from one slot
  while its flash task writes the metadata and the other slot, and nothing stalls.
  A single serial NOR cannot be read, and so cannot execute in place, while it programs or
  erases, and a single-bank internal flash stalls the fetch. A real part needs the program and
  erase routines in RAM, with nothing executing from the flash meanwhile, or a dual-bank part.
  The flash being RAM also means a stray store changes it silently: no MPU protects the slots in
  this phase, so a store into a slot is found only when the slot is next validated (its digest),
  and one beyond the device only by the harness's check (`qemu.trim_flash()`).
- **Interrupts are taken only between translated blocks.** QEMU runs guest code in blocks it has
  translated and takes a pending interrupt between two of them, not between any two instructions (a
  property of QEMU's translator, not measured here), so a window of a few instructions that a real
  Cortex-M3, which takes an interrupt at almost any instruction boundary, could hit is rarely or
  never hit. The tests in QEMU (a critical section against IRQ 31, the log ring with a task and an
  interrupt against each other, the time base's read across a wrap) show the mechanisms work, not
  that no such race exists; the arguments are in the code (cm3_can.c, cm3_log_ring.c, cm3_time.h),
  and the pure parts have host unit tests.
- **No baud timing, in either direction.** QEMU's UART sends a byte as soon as DATA is written,
  whatever BAUDDIV says ([cm3_uart.h](../platform/cm3/cm3_uart.h), and cm3_regs.h at
  `UART_BAUDDIV_115200`). The log ring and the mirror's ring never meet a UART slower than the code,
  so the log ring's peak of 143 B (`summary.log_ring_peak`) says nothing about what a UART at
  115,200 baud would leave in it. A real part's UART takes 10 bit times a byte, about 87 µs at
  115,200 baud (computed, not measured): whether the log's 4 KiB ring and the mirror's 8 KiB ring
  keep up with the node at that rate is not shown here. UART1's receive side has no baud timing
  either, and no overrun: QEMU offers the guest its next byte only once DATA has been read, and the
  rest waits in the host's socket for as long as the receive interrupt is held off (seen with the
  interrupt masked while the link was designed, an unrecorded measurement;
  [above](#the-can-controller-model-and-its-uart1-wire), the link's receive side). A CMSDK UART at
  115,200 baud holds one received byte, so the next one, about 87 µs later (computed), would overrun
  it while the interrupt is masked or late. The link's lossless reception is QEMU's backpressure,
  which a real UART does not give.
- **The bus is a model and a UDP bus.** The AN385 has no CAN controller and QEMU has none for this
  board ([the memory map](#the-memory-map)), so the controller is lib/can's model running in the
  guest's interrupts, where a product has silicon, and the bus is a UDP bus of the host, reached
  through UART1 and the bridge. What follows from that:
  - The model's code, RAM and stack are the node's here and would not be on a product: the main
    stack's handler peak holds the model's passes (744 B at most against 224 B in tree 10be65f,
    where a stand-in that only transmitted was in the model's place, `summary.msp_handler_peak`,
    `msp.pre_m8_handler_peak.bytes`), and the model's own share is given apart
    (`msp.model_static_chain_bytes`, [above](#the-measured-figures)).
  - No peer acknowledges: the UDP bus carries frames, not bits, so the model acknowledges the
    node's frames unless the fault NO_ACK is set, as on the host. The trial's condition of an
    acknowledged frame is therefore the model's verdict;
    `test_a_trial_nobody_acknowledges_does_not_confirm_until_heard` shows it evaluated by holding
    NO_ACK, not by a silent peer (the result's `limits`: "acknowledgement is modelled, as on the
    host").
  - No bus timing is a figure: the model paces frames at 500 kbit/s in guest time, which follows
    the host's clock without -icount. The model counts a transmission it starts late in
    `late_resyncs`, which the latency of timer 1's interrupt in QEMU is enough to produce, so the
    count is neither a figure nor a sign of a stall, and nothing asserts it (`limits`: "bus timing
    is the model's in QEMU real time, not a figure").
  - No error frame is on the wire: the UDP bus sends none, so the transmissions and receptions
    the sim port destroys are the guest model's own, and no other participant sees an error.
  - One node in the guest: the model arbitrates the node's frames against the frames the bridge
    hands it, each at its arrival on the model's wire, not against a second controller on the
    same wire. The bridge takes SocketCAN (`socketcan:vcan0`) by hand, but CI's target job has no
    vcan, so the target tests run on the UDP bus only.
- **Received frames come at the link's rate, not the bus's: no bus load or flood on the target.**
  The frames of the bus reach the model over UART1 as fast as QEMU and the host carry them: a
  frame's 20 bytes took about 0.6 to 3 ms at the rates measured on one laptop while the link was
  designed (6.7 to 32 kB/s, host-dependent, an unrecorded measurement: no result in this repository
  holds it), about 330 to 1,600 frames a second, and a frame of the bus takes at most about 0.3 ms
  at 500 kbit/s. So the link carries less than a busy bus (the result's `limits`: "no bus load or
  flood on the target"), the consecutive frames of an ISO-TP block sent with STmin 0 reach the node
  several times further apart than on a bus, the model's wire queue barely fills (2 frames at most
  in a review's instrumented run of the 500-frame burst), and whether the node's reception (the
  receive FIFO, the receive task, ISO-TP) keeps up with such a block at the bus's rate is not shown
  on the target. Bus load, floods and the wire queue's overflow are shown on the host
  (tests/unit/test_can_ctrl.c, tests/system/test_can_flood.py).
- **A reset does not cut the link.** QEMU keeps UART1's character device across SYSRESETREQ, so
  bytes the host wrote for one start of the node would reach the next, where a resetting node on
  a real bus misses the frames sent meanwhile. The link's epoch rebuilds that: each start acts
  on nothing before the SYNC of its own nonce, and the bridge empties its queue to the guest at a
  new start ([above](#the-can-controller-model-and-its-uart1-wire), the epoch).
- **Not covered on the target:** the node refusing, at download, an image linked for the other
  slot (the flasher refuses it before its erase when asked to, and the bootloader at select,
  [one image per slot](#one-image-per-slot)); and trial B's stacks under a whole download's
  traffic, since the trial does not download (W4/B measures it after its UDS reads and confirm).

Beyond these, every time (QEMU is not cycle-accurate, [above](#the-measured-figures)), the reset
cause (no register: the cell only) and power cuts on the target (lib/boot's cut behaviour is proven
on the host with the same code) are outside what this phase shows.
