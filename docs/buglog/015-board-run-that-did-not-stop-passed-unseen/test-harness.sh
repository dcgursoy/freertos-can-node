#!/usr/bin/env bash
# The regression test added with the fix, in the harness of the system tests (tests/conftest.py,
# whose start_board had the same end): a test that leaves a Board running whose run ignores
# SIGTERM, or ends with status 21 when stopped, must fail with that said. It runs pytest on a
# scratch suite with a stand-in for the node and fcn_boot (tests/python/test_harness.py), so it
# needs no build.
out="$("$FCN_PYTHON" -m pytest tests/python/test_harness.py -q -p no:cacheprovider \
    -k "test_a_node_that_does_not_stop_in_order_at_the_end_of_the_test_fails_it and board" \
    --artifacts "$FCN_BUILD_ROOT/python-test-logs" 2>&1)"
status=$?
echo "$out"
if [ "$status" -eq 0 ] && ! grep -q '2 passed' <<<"$out"; then
    echo "the test did not run here, so it cannot show the bug"
    exit 1
fi
exit "$status"
