#!/usr/bin/env bash
# The tests of the host CAN controller through the driver interface. The test that caught the
# bug is test_received_frames_reach_the_driver_in_order_with_their_bus_time (under
# ThreadSanitizer, in a few runs in 100); the regression test, which fails in every run, is
# test_a_frame_sent_in_the_middle_of_a_pass_does_not_end_before_it_was_sent.
"$BUILD/tests/platform/test_posix_can"
