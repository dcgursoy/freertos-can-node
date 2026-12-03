# The test payloads of the Cortex-M3 build (payload.c): six kinds, each linked for slot A
# (platform/cm3/ld/image_a.ld) and for slot B (image_b.ld), from the same source with the board
# layer (platform/cm3). Each program is <build>/payloads/payload_<kind>_<slot>.elf and, made from
# it by objcopy, the raw payload payload_<kind>_<slot>.bin that starts with the vector table:
# what fcn_tools.image packs for IMAGE_TARGET_MPS2_AN385 and the flash tool writes into a slot.
# The ELF never goes to QEMU (platform/cm3/ld/image.ld).
foreach(kind good reset fault hang nmihang loop)
    string(TOUPPER "${kind}" kind_macro)
    foreach(slot a b)
        set(target fcn_cm3_payload_${kind}_${slot})
        set(name payload_${kind}_${slot})
        add_executable(${target} payload.c)
        if(slot STREQUAL "a")
            set(slot_index 0)
        else()
            set(slot_index 1)
        endif()
        target_compile_definitions(${target} PRIVATE PAYLOAD_${kind_macro}
                                                     PAYLOAD_SLOT=${slot_index})
        target_link_libraries(${target} PRIVATE fcn_cm3_startup fcn_cm3_board)
        if(kind STREQUAL "loop")
            # bench/target.py ties its QEMU figure to the tree by the build id the loop logs.
            target_link_libraries(${target} PRIVATE fcn_build_id)
        endif()
        target_link_options(${target} PRIVATE "-T${FCN_CM3_LD_DIR}/image_${slot}.ld"
                            "-Wl,-Map=${CMAKE_BINARY_DIR}/payloads/${name}.map")
        set_property(TARGET ${target} APPEND PROPERTY LINK_DEPENDS
                     "${FCN_CM3_LD_DIR}/image_${slot}.ld" "${FCN_CM3_LD_DIR}/image.ld")
        set_target_properties(${target} PROPERTIES
            OUTPUT_NAME ${name}
            SUFFIX ".elf"
            RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/payloads")
        add_custom_command(TARGET ${target} POST_BUILD
            COMMAND "${CMAKE_OBJCOPY}" -O binary $<TARGET_FILE:${target}>
                    "${CMAKE_BINARY_DIR}/payloads/${name}.bin"
            COMMENT "Raw payload ${name}.bin"
            VERBATIM)
        fcn_target_defaults(${target} NO_COVERAGE)
    endforeach()
endforeach()
