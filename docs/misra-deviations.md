# MISRA C:2012: what is checked, and the deviations

**What this is.** The portable code in `lib/`, `app/` and `platform/common/`, the part that
would ship on a microcontroller, is checked on every run of `scripts/static-analysis.sh` (and so in CI) with
the MISRA C:2012 addon of cppcheck 2.13. A finding outside the deviations below fails the
check.

**What this is not.** It is not a claim of MISRA compliance. The addon implements a subset of
the rules (it has no checks for the directives, nor for rules such as 1.3, 2.1, 8.13, 9.1,
17.5, 18.1 to 18.3 or 22.1 to 22.4), and compliance in the MISRA sense needs a compliance
matrix, a qualified tool and a review process that a portfolio project does not have. The
accurate statement is: *checked with cppcheck's MISRA addon, with the deviations listed
here.*

Two more rules are not evaluated, although the addon implements them: rule 2.5 (unused macro)
and rule 8.7 (external linkage for a function used in one translation unit only). They need
a view of the whole program, and cppcheck 2.13 does not run the addon's whole-program rules
when it is driven from a compile database, which is how this project runs it. Naming the
files on the command line instead makes it report them: constants of the public headers that
no module uses, and library functions that have a single caller. Both rules are advisory.

The host simulation code in `platform/posix` and the tests are not in the MISRA scope: they
are Linux programs built on signals, pthreads and stdio. They are still subject to cppcheck's
regular checks and to clang-tidy.

**Both builds.** `lib/`, `app/` and `platform/common/` are checked twice: as the host builds them
(`scripts/static-analysis.sh`), and as the Cortex-M3 build compiles them
(`scripts/static-analysis.sh --target cm3`: the cm3 build's compile commands, with
`config/cm3/FreeRTOSConfig.h` and the kernel's ARM_CM3 port, and cppcheck's
`--platform=arm32-wchar_t4`, the type sizes of arm-none-eabi-gcc). Both runs read the same
suppression file, so a deviation below holds for both or for neither. The target's test
runtime, `tests/cm3`, is test code like the rest of `tests/`: it is out of the MISRA scope
(its register accesses are integer-to-pointer casts, rules 11.4 and 11.6, and it has inline
assembly, directive 4.3), and cppcheck's regular checks and clang-tidy analyse it in the cm3
run. Deviations for those rules are recorded here when code in the MISRA scope needs them,
not before.

**The board layer.** `platform/cm3/`, the Cortex-M3 board layer and the bootloader that the
target ships, is in the MISRA scope of the cm3 run (only the cm3 build compiles it). It is
where the hardware is reached, so it has the deviations the rest of the code does not need:
rule 11.4 for registers and fixed addresses, 8.11 for the linker-script symbols, 2.7 for
parameters that only inline assembly uses, and 11.5 for two interface adapters, each scoped to
the files listed in the table. Directive 4.3 (assembly language shall be encapsulated and
isolated) is deviated for the three files that hold the assembly, `cm3_cpu.h` (one
`static inline` function per instruction), `cm3_startup.c` (the exception entry, which must
read the stack pointer before it uses the stack) and `cm3_jump.c` (the switch to an image: the
stack pointer, PRIMASK and the branch in one block, so that no compiled code runs on the stack
it gives up). The addon has no checks for directives, so that row has no entry in the
suppression file.

The deviations live in [config/misra-suppressions.txt](../config/misra-suppressions.txt),
which the analysis reads. This table has to match that file. A deviation is recorded when the
analysis reports a finding and deviating is the right answer to it, never in advance: every
row below has findings behind it today.

| Rule | Category | Scope | Why |
|---|---|---|---|
| 1.4 | required | project | The project is written in C11 on purpose: `<stdatomic.h>` for the lock-free ring between an interrupt and a task and for the watchdog manager's alive counters, which several tasks and interrupt handlers increment while the supervising task takes them (`lib/wdgm`), and `_Noreturn` on the reset functions. Rule 1.4 was introduced by Amendment 2, before MISRA had guidance for C11; MISRA C:2023 permits both features under rules of their own. |
| 8.9 | advisory | project | The statically allocated kernel objects and buffers of a module are declared together at file scope, so that the module's memory budget can be read in one place, rather than as `static` locals of the one function that passes them to the kernel. |
| 11.5 | advisory | `lib/ring/spsc_ring.c` | The ring stores elements of a caller-chosen type and, like `memcpy`, takes storage and elements as `void` pointers. They are converted only to `uint8_t *` for copying bytes. |
| 11.5 | advisory | `lib/flash/nor.c` | The flash device interface (`lib/flash/flash.h`) hands every implementation its own state as a `void *ctx`, so that the update code is written against one interface whatever part stands behind it. The NOR model's three adapters (`dev_read`, `dev_program`, `dev_erase`) convert it back to the `nor_t` that `nor_device()` put there; there is no other conversion in the module. |
| 11.5 | advisory | `lib/bootimg/bootimg.c` | lib/boot's validator interface (`boot_validator_t` in `lib/boot/boot.h`) hands the implementation its own state as a `void *ctx`, so that lib/boot does not depend on lib/image. The two callbacks (`validator_start`, `validator_step`) convert it back to the `bootimg_t` that `bootimg_init()` put there; there is no other conversion in the module. |
| 11.5 | advisory | `app/diag.c` | lib/isotp's callbacks (`isotp_callbacks_t` in `lib/isotp/isotp.h`) hand the caller its own state as a `void *context`, so that the transport does not depend on its user. The three callbacks of the node's diagnostic connection (`on_send_frame`, `on_indication`, `on_confirm`) convert it back to the `diag_t` that `diag_init()` put there; there is no other conversion in the module. |
| 11.5 | advisory | `app/diag_backend.c` | lib/uds's backend (`uds_backend_t` in `lib/uds/uds.h`) hands the implementation its own state as a `void *ctx`, so that the server does not depend on the node. The node's backend converts it back to the `diag_backend_t` that `diag_backend_init()` put there, in one function (`backend_of()`); there is no other conversion in the module. |
| 11.4 | advisory | `platform/cm3/`: `cm3_regs.h`, `cm3_startup.c`, `cm3_jump.c`, `cm3_reset.c`, `cm3_uart.c`, `cm3_flash.c`, `cm3_log_ring.c`, `cm3_can.c`, `node_main_cm3.c`, `cm3_stack.c` | A memory-mapped register, the PSRAM that holds the flash (0x21000000), an address the linker script defines and the exception frame the CPU stacked are at fixed addresses, which only a conversion of the integer to a pointer reaches; the vector table and the fault report hold addresses as integers. The stack report takes a task stack's size from the two addresses the kernel records for it (its lowest and highest word), as integers: their difference as pointers would be pointer arithmetic (rule 18.4). Every register access goes through one macro, `CM3_REG` in `cm3_regs.h`; the other files convert where they name an address. cm3 run only. |
| 11.5 | advisory | `platform/cm3/cm3_flash.c`, `platform/cm3/cm3_validator.c` | The same pattern as `nor.c` and `bootimg.c`: the flash write guard implements `flash_dev_t` and the bootloader's validator `boot_validator_t`, whose `void *ctx` each converts back to its own state (`cm3_flash_guard_t`, `cm3_validator_t`) in its callbacks only. cm3 run only. |
| 8.11 | advisory | `platform/cm3/cm3_startup.c`, `platform/common/build_id.h` | The start code's `__data_start`, `__bss_end` and the like are addresses that the linker script defines, with no size to declare. The build id (`fcn_build_id`) is generated at build time with the length of its text; the bootloader, in the MISRA scope, is the first such file to include `build_id.h`. cm3 run only. |
| 2.7 | advisory | `platform/cm3/cm3_cpu.h`, `platform/cm3/cm3_jump.c` | `cm3_irq_restore()` and `cm3_jump()` use their parameters in inline assembly only, which cppcheck does not read. cm3 run only. |
| Dir 4.3 | required | `platform/cm3/cm3_cpu.h`, `cm3_startup.c`, `cm3_jump.c` | See **The board layer** above. Not in the suppression file: the addon does not check directives. |
| 17.1, 21.6 | required | `lib/log/log.c` | A printf-style log call needs `<stdarg.h>` and `vsnprintf`. The logging front end is the only file allowed to use them; it formats into a fixed buffer on the caller's stack and never allocates. |

Functions in `lib/` and `app/` have a single point of exit (advisory rule 15.5 is followed, not
deviated from).

A local exception that applies to a single line is written next to that line as a
`cppcheck-suppress` comment with its reason. There are none for a MISRA rule in `lib/` or
`app/` today. `lib/uds/uds.c` has one for cppcheck's own style check `constParameterPointer`,
which is not a MISRA rule: the TesterPresent handler only reads the server, but has the
signature of every handler of the service table, so its server pointer cannot be const.
