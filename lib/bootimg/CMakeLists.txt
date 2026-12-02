# lib/image's validation as lib/boot's validator (boot_validator_t), with the image id, and the
# entry checks of an image that runs in place on a Cortex-M (bootimg_entry.h).
fcn_add_module(bootimg SOURCES bootimg.c bootimg_entry.c DEPENDS boot image sha256)
