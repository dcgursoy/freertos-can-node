#!/usr/bin/env bash
# The test that caught the bug, in the bench runner: a bench session that ends while the current
# run of its Board ignores SIGTERM, or ends with status 3 when stopped, must fail. It runs a
# stand-in for the node (tests/python/test_runner.py), so it needs no build.
out="$("$FCN_PYTHON" -m pytest tests/python/test_runner.py -q -p no:cacheprovider \
    -k test_a_board_run_that_does_not_stop_in_order_fails_the_session \
    --artifacts "$FCN_BUILD_ROOT/python-test-logs" 2>&1)"
status=$?
echo "$out"
if [ "$status" -eq 0 ] && ! grep -q '2 passed' <<<"$out"; then
    echo "the test did not run here, so it cannot show the bug"
    exit 1
fi
exit "$status"
