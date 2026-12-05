# SPDX-License-Identifier: MIT
"""fcn_tools.image.linked_slot() and the flasher's step linked_slot on the payloads of the
Cortex-M3 build.

tests/python/test_image.py holds linked_slot() to lib/bootimg's text and, through fcn_flash, to
lib/bootimg itself; the built payloads are among its cases only where the cm3 build exists, and
CI's check job has none. Here, in the target job, every built payload and the node are linked
for the slot of their name and fail the other slot's checks at the reset handler, and the step
linked_slot (--slot-a/--slot-b, --check-linked-slot) passes each node image for its own slot and
refuses it for the other. tests/target/test_link_contract.py keeps its own rule for the same
payloads, an independent implementation, and does not use this one.
"""
from __future__ import annotations

import pytest

from fcn_tools import flasher
from fcn_tools import image as image_format

pytestmark = pytest.mark.target


@pytest.mark.parametrize("slot", ["a", "b"])
def test_each_built_payload_is_linked_for_the_slot_of_its_name(target_build, built_kind, slot):
    # built_kind (conftest.py): each kind of tests/cm3/payload, and the node itself.
    payload = target_build[f"{built_kind}_{slot}"].read_bytes()
    own, other = slot.upper(), "B" if slot == "a" else "A"
    assert image_format.linked_slot(payload) == own
    assert (image_format.entry_check(payload, own),
            image_format.entry_check(payload, other)) == ("ok", "reset")


@pytest.mark.parametrize("slot", ["a", "b"])
def test_the_step_passes_the_node_for_its_slot_and_refuses_it_for_the_other(target_build, slot):
    data = image_format.pack(target_build[f"node_{slot}"].read_bytes(),
                             image_format.parse_version("1.1.0"),
                             image_format.TARGETS["mps2-an385"])
    own, other = slot.upper(), "B" if slot == "a" else "A"
    report = flasher.Report(can="none", image=None)
    flasher._check_linked_slot(report, data, own)    # noqa: SLF001 (the step's own function)
    assert report.extra["linked_slot"] == own
    with pytest.raises(flasher.StepFailed,
                       match=f"^image linked for slot {own}, target slot {other}$"):
        flasher._check_linked_slot(report, data, other)    # noqa: SLF001
