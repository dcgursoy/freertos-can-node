/* SPDX-License-Identifier: MIT */
/*
 * Tests of the CAN controller of the host build (platform/posix/posix_can.c) through the
 * interface the driver uses (plat_can.h): mailboxes and their outcomes, abort, bus off and
 * recovery, the receive FIFO, and what a driver that falls behind is and is not told.
 *
 * No scheduler runs here. The test is the driver: it calls plat_can_tx(), plat_can_rx() and
 * plat_can_event() from its own thread and polls instead of waiting for the interrupt. The
 * hardware thread is the real one and runs in real time at 500 kbit/s. A second participant
 * on the same UDP bus plays the rest of the network, and faults are applied through the
 * simulation control socket, as the system tests do from outside the process.
 *
 * No verdict depends on how fast the host is. Every wait is "until it has happened, at most
 * WAIT_MS", and the assertions are about what happened, in which order, and about times of
 * the modelled bus, which the model computes and the host cannot shorten. Where the order of
 * the hardware thread's own steps matters, the test stops the thread at its hold point
 * (posix_can_test_hold_before_take(), which this program wraps at link time) rather than
 * hoping that the host runs it at the right moment.
 *
 * The program is linked with --wrap=posix_monotonic_ns (CMakeLists.txt), so every call of
 * posix_monotonic_ns() from another file goes through the test (the clock of the test, below).
 * That is every reading of the clock in posix_can.c: its start and stop times, the time of a
 * pass of the hardware thread, the lateness figures and the end of a pass. (posix_clock.c's
 * own calls are not redirected, nor the trace's clock; neither is read by what is checked.)
 * It is the real clock unless a test holds it; then the test alone decides what each of those
 * readings is, which makes the host's lateness figures exact. The test's own waits always use
 * the real clock. The thread's sleep (--wrap=ppoll) is seen by the test as well, and so are the
 * transport's sends and receives (--wrap=sendto, --wrap=recvfrom), which a test can make fail.
 *
 * A transport that is gone stops the node with a SIGTERM to the process. The program blocks
 * SIGTERM in every thread (main(), before the first thread starts), so that the signal stays
 * pending for the test to take instead of ending the program.
 */
#include <errno.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>

#include "can/can_bits.h"
#include "can_backend.h"
#include "plat_can.h"
#include "posix_platform.h"
#include "posix_sim.h"
#include "test_bus_ports.h"
#include "unity.h"

#define BITRATE 500000U
#define WAIT_MS 5000U /* only a failing test ever waits this long */

/* State events the event FIFO takes before it keeps the rest for transmit outcomes. */
#define STATE_EVENTS_QUEUED (PLAT_CAN_EVENT_FIFO_DEPTH - PLAT_CAN_TX_MAILBOXES)

static char s_error[160];
static can_backend_t s_peer;
static bool s_peer_open;
static can_backend_t s_witness; /* a third participant, for the tests that open it */
static bool s_witness_open;
static int s_sim_client = -1;
static uint16_t s_sim_port;
static uint8_t s_chain_state; /* the state of the last state event taken */
static char s_spec[32];       /* the controller's transport, as setUp() started it */

/* ------------------------------------------------------------------- the clock of the test */

uint64_t __real_posix_monotonic_ns(void);
uint64_t __wrap_posix_monotonic_ns(void);

/* Whether a test holds the clock, and where. The time is stored before the flag is set. */
static atomic_bool s_clock_held;
static _Atomic uint64_t s_clock_ns;

/* How long a pass of the hardware thread runs on the held clock. A pass reads the time first
 * (s_pass_ns in posix_can.c, after its ppoll()); every later reading in the same pass is this
 * much after it, as if the pass took that long to run. Then a figure taken at the wrong one of
 * the two moments, the start of the pass or a later one, is off by exactly this much. */
static _Atomic uint64_t s_pass_run_ns;

/* Per thread: whether it has read the held clock since its last ppoll(). Only the hardware
 * thread sleeps in ppoll(); the test's own thread reads the held clock only to start and to
 * stop the controller, and tearDown() starts it afresh. */
static _Thread_local bool s_pass_begun;

/* Per thread, on the real clock as on the held one: whether its next reading of the clock is the
 * first since its last ppoll(), which in the hardware thread is the time of its next pass. */
static _Thread_local bool s_pass_time_next;

static void at_the_time_of_a_pass(uint64_t pass_ns);

uint64_t __wrap_posix_monotonic_ns(void)
{
    uint64_t now_ns;

    if (!atomic_load(&s_clock_held)) {
        now_ns = __real_posix_monotonic_ns();
    } else if (!s_pass_begun) {
        s_pass_begun = true;
        now_ns = atomic_load(&s_clock_ns);
    } else {
        now_ns = atomic_load(&s_clock_ns) + atomic_load(&s_pass_run_ns);
    }

    if (s_pass_time_next) {
        s_pass_time_next = false;
        at_the_time_of_a_pass(now_ns);
    }

    return now_ns;
}

/* Hold the clock at `when_ns`, or move the held clock on to it. The controller requires that
 * its times never go backwards: `when_ns` has to be no earlier than any time it was given,
 * the run time of a pass included. */
static void hold_clock(uint64_t when_ns)
{
    atomic_store(&s_clock_ns, when_ns);
    atomic_store(&s_clock_held, true);
}

/* The real time, for the test's own waits: a held clock would make them wait for ever. */
static uint64_t real_ns(void)
{
    return __real_posix_monotonic_ns();
}

/* The hardware thread's sleeps. The program is also linked with --wrap=ppoll, and the thread's
 * wait at the end of each pass is the only ppoll() in it: the test sees how long the thread
 * asked to sleep, which on a held clock is exact too. With _FORTIFY_SOURCE, GCC may call glibc's
 * checking name __ppoll_chk() instead (the asan build here does), wrapped the same way. */
int __real_ppoll(struct pollfd *fds, nfds_t nfds, const struct timespec *timeout,
                 const sigset_t *sigmask);
int __wrap_ppoll(struct pollfd *fds, nfds_t nfds, const struct timespec *timeout,
                 const sigset_t *sigmask);
int __real___ppoll_chk(struct pollfd *fds, nfds_t nfds, const struct timespec *timeout,
                       const sigset_t *sigmask, size_t fds_len);
int __wrap___ppoll_chk(struct pollfd *fds, nfds_t nfds, const struct timespec *timeout,
                       const sigset_t *sigmask, size_t fds_len);

static _Atomic uint64_t s_last_sleep_ns; /* the timeout of the latest ppoll() */
static _Atomic uint64_t s_sleeps;        /* the ppoll() calls so far, counted after the above */

static void note_sleep(const struct timespec *timeout)
{
    if (timeout != NULL) {
        atomic_store(&s_last_sleep_ns,
                     ((uint64_t)timeout->tv_sec * 1000000000ULL) + (uint64_t)timeout->tv_nsec);
    }

    /* The next reading of the clock by this thread starts its next pass. Set before the count,
     * so that a test that has seen the count also finds the next pass starting afresh. */
    s_pass_begun = false;
    s_pass_time_next = true;
    (void)atomic_fetch_add(&s_sleeps, 1U);
}

int __wrap_ppoll(struct pollfd *fds, nfds_t nfds, const struct timespec *timeout,
                 const sigset_t *sigmask)
{
    note_sleep(timeout);
    return __real_ppoll(fds, nfds, timeout, sigmask);
}

int __wrap___ppoll_chk(struct pollfd *fds, nfds_t nfds, const struct timespec *timeout,
                       const sigset_t *sigmask, size_t fds_len)
{
    note_sleep(timeout);
    return __real___ppoll_chk(fds, nfds, timeout, sigmask, fds_len);
}

/* The transport's sends and receives. The program is also linked with --wrap=sendto and
 * --wrap=recvfrom: the UDP transport of every participant and simulation control use them. A
 * test makes the controller's transport fail with an error of its choice: every send while
 * s_send_error is set (a frame goes to every other slot of the bus, one sendto() each), the next
 * receive after s_recv_error is set. The controller's transport is the one socket of the program
 * that is none of the test's own and not simulation control's. The sockets are only looked at
 * while an error is set: a test sets it after setUp() opened them, and clears it before
 * tearDown() closes them. */
ssize_t __real_sendto(int fd, const void *buf, size_t len, int flags, const struct sockaddr *to,
                      socklen_t to_len);
ssize_t __wrap_sendto(int fd, const void *buf, size_t len, int flags, const struct sockaddr *to,
                      socklen_t to_len);
ssize_t __real_recvfrom(int fd, void *buf, size_t len, int flags, struct sockaddr *from,
                        socklen_t *from_len);
ssize_t __wrap_recvfrom(int fd, void *buf, size_t len, int flags, struct sockaddr *from,
                        socklen_t *from_len);
ssize_t __real___recvfrom_chk(int fd, void *buf, size_t len, size_t buf_len, int flags,
                              struct sockaddr *from, socklen_t *from_len);
ssize_t __wrap___recvfrom_chk(int fd, void *buf, size_t len, size_t buf_len, int flags,
                              struct sockaddr *from, socklen_t *from_len);

static atomic_int s_send_error;
static atomic_int s_recv_error;
static _Atomic uint32_t s_sends_failed; /* the sends made to fail so far */

static bool is_the_controllers_transport(int fd)
{
    return (fd != s_peer.fd) && (!s_witness_open || (fd != s_witness.fd)) && (fd != s_sim_client) &&
           (fd != posix_sim_fd());
}

ssize_t __wrap_sendto(int fd, const void *buf, size_t len, int flags, const struct sockaddr *to,
                      socklen_t to_len)
{
    const int error = atomic_load(&s_send_error);

    if ((error != 0) && is_the_controllers_transport(fd)) {
        (void)atomic_fetch_add(&s_sends_failed, 1U);
        errno = error;
        return -1;
    }

    return __real_sendto(fd, buf, len, flags, to, to_len);
}

/* True, with errno set, if this receive is the one a test made fail. */
static bool receive_made_to_fail(int fd)
{
    bool failed = false;

    if ((atomic_load(&s_recv_error) != 0) && is_the_controllers_transport(fd)) {
        errno = atomic_exchange(&s_recv_error, 0);
        failed = true;
    }

    return failed;
}

ssize_t __wrap_recvfrom(int fd, void *buf, size_t len, int flags, struct sockaddr *from,
                        socklen_t *from_len)
{
    return receive_made_to_fail(fd) ? -1 : __real_recvfrom(fd, buf, len, flags, from, from_len);
}

/* With _FORTIFY_SOURCE, GCC may call recvfrom by glibc's checking name (the asan build here
 * does), as it does ppoll. */
ssize_t __wrap___recvfrom_chk(int fd, void *buf, size_t len, size_t buf_len, int flags,
                              struct sockaddr *from, socklen_t *from_len)
{
    return receive_made_to_fail(fd)
               ? -1
               : __real___recvfrom_chk(fd, buf, len, buf_len, flags, from, from_len);
}

/* The hold point's states: the test moves OFF -> ARMED and HELD -> RELEASED, the hardware
 * thread ARMED -> HELD and, if the test never releases it, HELD -> EXPIRED. */
enum { HOLD_OFF, HOLD_ARMED, HOLD_HELD, HOLD_RELEASED, HOLD_EXPIRED };
static atomic_int s_hold;

/* The send at the time of a pass (at_the_time_of_a_pass()): the test moves OFF -> ARMED, the
 * hardware thread ARMED -> SENDING -> SENT. The rest is written before SENT and read after it. */
enum { PASS_SEND_OFF, PASS_SEND_ARMED, PASS_SEND_SENDING, PASS_SEND_SENT };
static atomic_int s_pass_send;
static uint64_t s_pass_send_ns; /* the real time right before the send, after the pass's time */
static bool s_pass_send_heard;  /* whether the witness, and so the controller, has the frame */

/* Take the SIGTERM pending for the process, waiting up to `timeout_ms` for it; false if none
 * came. Every thread blocks the signal (main()), so it waits here until it is taken. */
static bool sigterm_arrives(uint32_t timeout_ms)
{
    const struct timespec timeout = {(time_t)(timeout_ms / 1000U),
                                     (long)(timeout_ms % 1000U) * 1000000L};
    sigset_t set;
    int taken;

    (void)sigemptyset(&set);
    (void)sigaddset(&set, SIGTERM);

    do {
        taken = sigtimedwait(&set, NULL, &timeout);
    } while ((taken < 0) && (errno == EINTR));

    return taken == SIGTERM;
}

void setUp(void)
{
    const uint16_t base = test_bus_fresh_base_port();

    atomic_store(&s_hold, HOLD_OFF);
    (void)snprintf(s_spec, sizeof(s_spec), "udp:%u", (unsigned int)base);
    s_error[0] = '\0';
    s_chain_state = PLAT_CAN_ERROR_ACTIVE;
    TEST_ASSERT_TRUE_MESSAGE(posix_can_start(s_spec, BITRATE, s_error, sizeof(s_error)), s_error);
    TEST_ASSERT_TRUE_MESSAGE(can_backend_udp_open(&s_peer, base, s_error, sizeof(s_error)),
                             s_error);
    s_peer_open = true;
}

void tearDown(void)
{
    /* A test that failed while the thread was held lets it go, or the stop would wait. Nor may
     * the thread send at the time of a pass, or fail a send or a receive, once the test is over:
     * the sockets it would use are closed below. */
    atomic_store(&s_hold, HOLD_OFF);
    atomic_store(&s_pass_send, PASS_SEND_OFF);
    atomic_store(&s_send_error, 0);
    atomic_store(&s_recv_error, 0);
    atomic_store(&s_sends_failed, 0U);
    plat_can_set_isr(NULL, NULL);
    posix_irq_set_enabled(false);
    /* The thread reads the clock until it has been stopped: only then is it let go. The next
     * start reads the real clock again and begins a model of its own. */
    posix_can_stop();
    atomic_store(&s_clock_held, false);
    atomic_store(&s_pass_run_ns, 0U);
    s_pass_begun = false;

    /* A SIGTERM that a stopped node sent and a failed test did not take (a standard signal is
     * pending once at most, however often it was sent). */
    (void)sigterm_arrives(0U);

    if (s_peer_open) {
        s_peer.close(&s_peer);
        s_peer_open = false;
    }

    if (s_witness_open) {
        s_witness.close(&s_witness);
        s_witness_open = false;
    }
}

/* ------------------------------------------------------------------------------- helpers */

static void nap(void)
{
    const struct timespec pause = {0, 50000L};

    (void)nanosleep(&pause, NULL);
}

static uint64_t deadline_ns(void)
{
    return real_ns() + ((uint64_t)WAIT_MS * 1000000ULL);
}

static can_frame_t make_frame(uint32_t id, uint8_t flags, uint8_t dlc, uint8_t seed)
{
    can_frame_t frame;

    (void)memset(&frame, 0, sizeof(frame));
    frame.id = id;
    frame.flags = flags;
    frame.dlc = dlc;

    if ((flags & CAN_FLAG_RTR) == 0U) {
        for (uint8_t i = 0U; (i < dlc) && (i < CAN_MAX_DLC); i++) {
            frame.data[i] = (uint8_t)(seed + i);
        }
    }

    return frame;
}

/* A frame that carries a 16-bit number. */
static can_frame_t numbered_frame(uint32_t id, uint32_t number)
{
    can_frame_t frame = make_frame(id, 0U, 2U, 0U);

    frame.data[0] = (uint8_t)(number & 0xFFU);
    frame.data[1] = (uint8_t)((number >> 8U) & 0xFFU);
    return frame;
}

static uint32_t frame_number(const can_frame_t *frame)
{
    return (uint32_t)frame->data[0] | ((uint32_t)frame->data[1] << 8U);
}

static void assert_frames_equal(const can_frame_t *expected, const can_frame_t *actual)
{
    TEST_ASSERT_EQUAL_HEX32(expected->id, actual->id);
    TEST_ASSERT_EQUAL_HEX8(expected->flags, actual->flags);
    TEST_ASSERT_EQUAL_UINT8(expected->dlc, actual->dlc);
    TEST_ASSERT_EQUAL_HEX8_ARRAY(expected->data, actual->data, CAN_MAX_DLC);
}

/* What participant `who` hears next, waiting up to `timeout_ms`: 1 with a frame, else 0. */
static int hears(can_backend_t *who, can_frame_t *frame, int timeout_ms)
{
    struct pollfd fd = {.fd = who->fd, .events = POLLIN, .revents = 0};
    int result = who->recv(who, frame);

    if ((result == 0) && (poll(&fd, 1U, timeout_ms) > 0)) {
        result = who->recv(who, frame);
    }

    return result;
}

/* What the other participant hears next, waiting up to `timeout_ms`: 1 with a frame, else 0. */
static int peer_hears(can_frame_t *frame, int timeout_ms)
{
    return hears(&s_peer, frame, timeout_ms);
}

/* The frame the peer sends at the time of a pass. */
static const can_frame_t s_pass_send_frame = {
    .id = 0x2C2U, .flags = 0U, .dlc = 4U, .data = {0x31U, 0x32U, 0x33U, 0x34U}};

/* Called by the clock of the test in the hardware thread, right after the thread read the time
 * of a pass (`pass_ns`) and before the pass does anything with it. Armed (s_pass_send), it has
 * the peer send a frame once the real time is past that time, and returns when the witness has
 * the frame: the peer sends to the slots of the bus in order, the controller's before the
 * witness's, so the frame is then in the controller's socket. */
static void at_the_time_of_a_pass(uint64_t pass_ns)
{
    int armed = PASS_SEND_ARMED;

    if (atomic_compare_exchange_strong(&s_pass_send, &armed, PASS_SEND_SENDING)) {
        can_frame_t heard;
        uint64_t sent_ns = real_ns();

        while (sent_ns <= pass_ns) {
            sent_ns = real_ns();
        }

        s_pass_send_ns = sent_ns;
        s_pass_send_heard = s_peer.send(&s_peer, &s_pass_send_frame) &&
                            (hears(&s_witness, &heard, (int)WAIT_MS) == 1);
        atomic_store(&s_pass_send, PASS_SEND_SENT);
    }
}

/* Send a simulation control command and return its serial, without waiting for the reply. */
static unsigned int sim_send(const char *command)
{
    static unsigned int serial;
    struct sockaddr_in to;
    char request[128];
    int length;

    serial++;
    length = snprintf(request, sizeof(request), "t%u %s", serial, command);
    TEST_ASSERT_TRUE((length > 0) && ((size_t)length < sizeof(request)));

    (void)memset(&to, 0, sizeof(to));
    to.sin_family = AF_INET;
    to.sin_port = htons(s_sim_port);
    to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    TEST_ASSERT_EQUAL_INT(length, (int)sendto(s_sim_client, request, (size_t)length, 0,
                                              (const struct sockaddr *)&to, sizeof(to)));
    return serial;
}

/* The reply to the command sim_send() returned `serial` for; fails the test unless it is "ok"
 * (`ok` true) or "err" (`ok` false). */
static const char *sim_reply(unsigned int serial, bool ok)
{
    static char reply[POSIX_SIM_MAX_DATAGRAM + 1U];
    struct pollfd fd = {.fd = s_sim_client, .events = POLLIN, .revents = 0};
    char expected[32];
    ssize_t received;

    (void)snprintf(expected, sizeof(expected), "t%u %s", serial, ok ? "ok" : "err");
    TEST_ASSERT_TRUE_MESSAGE(poll(&fd, 1U, (int)WAIT_MS) > 0, "simulation control did not answer");
    received = recv(s_sim_client, reply, sizeof(reply) - 1U, 0);
    TEST_ASSERT_TRUE(received > 0);
    reply[received] = '\0';
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, strncmp(reply, expected, strlen(expected)), reply);
    return reply;
}

/* One simulation control command; fails the test unless the reply is "ok" (`ok` true) or
 * "err" (`ok` false). Returns the reply. */
static const char *sim_expect(const char *command, bool ok)
{
    return sim_reply(sim_send(command), ok);
}

static const char *sim(const char *command)
{
    return sim_expect(command, true);
}

/* The number after " <key>=" in a simulation control reply. */
static uint64_t sim_number(const char *reply, const char *key)
{
    char pattern[48];
    const char *found;

    (void)snprintf(pattern, sizeof(pattern), " %s=", key);
    found = strstr(reply, pattern);
    TEST_ASSERT_NOT_NULL_MESSAGE(found, key);
    return strtoull(&found[strlen(pattern)], NULL, 10);
}

/* Take the next event if there is one. Whatever a test is about, the state events it sees
 * must form an unbroken chain: each starts in the state the one before ended in. */
static bool take_event(plat_can_event_t *event)
{
    const bool taken = plat_can_event(event);

    if (taken && (event->kind == PLAT_CAN_EVENT_STATE)) {
        TEST_ASSERT_EQUAL_UINT8_MESSAGE(s_chain_state, event->old_state, "state chain broken");
        TEST_ASSERT_NOT_EQUAL_MESSAGE(event->old_state, event->state, "state event without change");
        s_chain_state = event->state;
    }

    return taken;
}

/* The next event of any kind; fails the test if none arrives. */
static plat_can_event_t next_event(void)
{
    const uint64_t deadline = deadline_ns();
    plat_can_event_t event;
    bool taken = take_event(&event);

    while (!taken && (real_ns() < deadline)) {
        nap();
        taken = take_event(&event);
    }

    TEST_ASSERT_TRUE_MESSAGE(taken, "no event from the controller");
    return event;
}

/* The next TX_DONE or TX_ABORTED event; state events on the way are taken and checked. */
static plat_can_event_t next_outcome(void)
{
    plat_can_event_t event = next_event();

    while (event.kind == PLAT_CAN_EVENT_STATE) {
        event = next_event();
    }

    return event;
}

/* The next state event; fails the test if a transmit outcome comes first. */
static plat_can_event_t next_state(void)
{
    const plat_can_event_t event = next_event();

    TEST_ASSERT_EQUAL_INT_MESSAGE(PLAT_CAN_EVENT_STATE, event.kind, "expected a state event");
    return event;
}

/* The next received frame; fails the test if none arrives. */
static plat_can_rx_t next_rx(void)
{
    const uint64_t deadline = deadline_ns();
    plat_can_rx_t received;
    bool taken = plat_can_rx(&received);

    while (!taken && (real_ns() < deadline)) {
        nap();
        taken = plat_can_rx(&received);
    }

    TEST_ASSERT_TRUE_MESSAGE(taken, "no frame from the controller");
    return received;
}

static void wait_for_state(uint8_t state)
{
    const uint64_t deadline = deadline_ns();
    plat_can_status_t status;

    plat_can_get_status(&status);

    while ((status.state != state) && (real_ns() < deadline)) {
        nap();
        plat_can_get_status(&status);
    }

    TEST_ASSERT_EQUAL_UINT8_MESSAGE(state, status.state, "the controller did not reach the state");
}

static void wait_for_rec(uint16_t rec)
{
    const uint64_t deadline = deadline_ns();
    plat_can_status_t status;

    plat_can_get_status(&status);

    while ((status.rec != rec) && (real_ns() < deadline)) {
        nap();
        plat_can_get_status(&status);
    }

    TEST_ASSERT_EQUAL_UINT16(rec, status.rec);
}

/* Wait until the model has delivered `count` frames to the receive FIFO (or lost them to an
 * overrun of it): the count of the controller model, read through simulation control. */
static void wait_for_model_rx(uint64_t count)
{
    const uint64_t deadline = deadline_ns();
    uint64_t delivered = sim_number(sim("can.status"), "rx");

    while ((delivered != count) && (real_ns() < deadline)) {
        nap();
        delivered = sim_number(sim("can.status"), "rx");
    }

    TEST_ASSERT_EQUAL_UINT64(count, delivered);
}

/* Wait until the hardware thread has gone to sleep `count` times in all (s_sleeps). */
static void wait_for_sleeps(uint64_t count)
{
    const uint64_t deadline = deadline_ns();

    while ((atomic_load(&s_sleeps) < count) && (real_ns() < deadline)) {
        nap();
    }

    TEST_ASSERT_TRUE_MESSAGE(atomic_load(&s_sleeps) >= count, "the thread did not sleep");
}

static void assert_nothing_was_lost_on_the_way_to_the_driver(void)
{
    posix_can_stats_t stats;

    posix_can_get_stats(&stats);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(0U, stats.event_fifo_overruns, "a transmit outcome was lost");
    TEST_ASSERT_EQUAL_UINT32(0U, stats.rx_fifo_overruns);
}

/* The hardware thread's hold point (posix_platform.h): its calls in posix_can.c come here, by
 * -Wl,--wrap (the linker's convention fixes the names). Armed, it stops the thread until the
 * test releases it. After WAIT_MS it lets the thread go by itself and records that (EXPIRED),
 * so that a test that never gets to release it fails instead of hanging. */
void __real_posix_can_test_hold_before_take(void);
void __wrap_posix_can_test_hold_before_take(void);

void __wrap_posix_can_test_hold_before_take(void)
{
    int armed = HOLD_ARMED;

    if (atomic_compare_exchange_strong(&s_hold, &armed, HOLD_HELD)) {
        const uint64_t deadline = deadline_ns();
        int held = HOLD_HELD;

        while ((atomic_load(&s_hold) == HOLD_HELD) && (real_ns() < deadline)) {
            nap();
        }

        (void)atomic_compare_exchange_strong(&s_hold, &held, HOLD_EXPIRED);
    }

    __real_posix_can_test_hold_before_take();
}

/* Stop the hardware thread at its hold point the next time it gets there, and wait until it
 * is there. Every pass with a free mailbox gets there, and the thread passes at least every
 * 50 ms (MAX_SLEEP_NS in posix_can.c). */
static void hold_the_thread(void)
{
    const uint64_t deadline = deadline_ns();

    atomic_store(&s_hold, HOLD_ARMED);

    while ((atomic_load(&s_hold) != HOLD_HELD) && (real_ns() < deadline)) {
        nap();
    }

    TEST_ASSERT_EQUAL_INT_MESSAGE(HOLD_HELD, atomic_load(&s_hold), "the thread was never held");
}

/* Let the held thread go on; fails the test if it went on by itself before. */
static void release_the_thread(void)
{
    int held = HOLD_HELD;

    TEST_ASSERT_TRUE_MESSAGE(atomic_compare_exchange_strong(&s_hold, &held, HOLD_RELEASED),
                             "the hold expired before the test released the thread");
}

/* --------------------------------------------------------------------------------- tests */

static void test_frames_leave_by_priority_at_bus_speed_and_each_is_confirmed_once(void)
{
    static const uint32_t ids[PLAT_CAN_TX_MAILBOXES] = {0x700U, 0x100U, 0x555U, 0x0F0U,
                                                        0x123U, 0x7FFU, 0x001U, 0x300U};
    const can_frame_t extra = make_frame(0x040U, 0U, 1U, 0xEEU);
    can_frame_t frames[PLAT_CAN_TX_MAILBOXES];
    plat_can_event_t done[PLAT_CAN_TX_MAILBOXES];
    uint32_t keys[PLAT_CAN_TX_MAILBOXES];
    bool confirmed[PLAT_CAN_TX_MAILBOXES] = {false};
    posix_can_stats_t stats;
    plat_can_event_t event;
    can_frame_t heard;

    for (uint32_t i = 0U; i < PLAT_CAN_TX_MAILBOXES; i++) {
        frames[i] = make_frame(ids[i], 0U, (uint8_t)(i + 1U), (uint8_t)(0x10U * i));
        TEST_ASSERT_TRUE(plat_can_tx(&frames[i], 100U + i));
    }

    /* Every mailbox is in use, and stays in use until its outcome has been taken, however
     * many of the frames have left the controller in the meantime. */
    TEST_ASSERT_FALSE(plat_can_tx(&extra, 999U));

    for (uint32_t n = 0U; n < PLAT_CAN_TX_MAILBOXES; n++) {
        can_bits_info_t bits;
        uint64_t heard_ns;
        uint32_t index;

        /* The rest of the network has the frame ... */
        TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
        heard_ns = posix_monotonic_ns();

        /* ... and the driver is told about the same one, once. */
        done[n] = next_outcome();
        TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, done[n].kind);
        TEST_ASSERT_TRUE((done[n].handle - 100U) < PLAT_CAN_TX_MAILBOXES);
        index = (done[n].handle - 100U) % PLAT_CAN_TX_MAILBOXES;
        TEST_ASSERT_FALSE_MESSAGE(confirmed[index], "a frame was confirmed twice");
        confirmed[index] = true;
        assert_frames_equal(&frames[index], &heard);
        keys[n] = can_frame_arbitration_key(&frames[index]);

        /* On the modelled bus it took exactly its length in bit times, after the
         * intermission that follows the frame before, and nobody had it before its end. */
        TEST_ASSERT_TRUE(can_bits_exact(&frames[index], &bits));
        TEST_ASSERT_TRUE(done[n].submit_ns <= done[n].start_ns);
        TEST_ASSERT_EQUAL_UINT64(can_bits_to_ns(bits.frame_bits, BITRATE),
                                 done[n].eof_ns - done[n].start_ns);
        TEST_ASSERT_TRUE_MESSAGE(heard_ns >= done[n].eof_ns, "on the transport before its end");

        if (n > 0U) {
            TEST_ASSERT_TRUE_MESSAGE(
                done[n].start_ns >=
                    (done[n - 1U].eof_ns + can_bits_to_ns(CAN_BITS_INTERMISSION, BITRATE)),
                "two frames closer than the intermission");
        }
    }

    /* Arbitration: a frame never went out while one with higher priority was waiting in a
     * mailbox. (Which frames were waiting when the first one started is up to the host; the
     * times in the events say it.) */
    for (uint32_t n = 0U; n < PLAT_CAN_TX_MAILBOXES; n++) {
        for (uint32_t later = n + 1U; later < PLAT_CAN_TX_MAILBOXES; later++) {
            if (done[later].submit_ns < done[n].start_ns) {
                TEST_ASSERT_TRUE_MESSAGE(keys[n] < keys[later], "a lower priority went first");
            }
        }
    }

    /* The mailboxes are free again. */
    TEST_ASSERT_TRUE(plat_can_tx(&extra, 999U));
    event = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, event.kind);
    TEST_ASSERT_EQUAL_UINT32(999U, event.handle);
    TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
    assert_frames_equal(&extra, &heard);
    TEST_ASSERT_FALSE(take_event(&event));

    posix_can_get_stats(&stats);
    TEST_ASSERT_EQUAL_UINT64(PLAT_CAN_TX_MAILBOXES + 1U, stats.frames_paced);
    TEST_ASSERT_TRUE(stats.pacing_lag_max_ns >= stats.pacing_lag_mean_ns);
    /* The pass that writes a frame starts at or after its end of frame, and the thread's
     * last sleep before it was for that end of frame or an earlier deadline: every frame
     * written is a pass that served a deadline. */
    TEST_ASSERT_TRUE(stats.wakeups >= 1U);
    TEST_ASSERT_TRUE(stats.wakeup_lag_max_ns >= stats.wakeup_lag_mean_ns);
    TEST_ASSERT_EQUAL_UINT64(0U, stats.rx_delivered);
    TEST_ASSERT_EQUAL_UINT32(0U, stats.state_events_merged);
    assert_nothing_was_lost_on_the_way_to_the_driver();
}

/* Every mailbox takes part in arbitration from the pass that found its request on. The test
 * above cannot tell: it judges arbitration by the times of submission in the events, which a
 * request loaded a pass late moves as well. Here all eight requests are in the transmit ring
 * before a pass loads any (the thread is held at its hold point while the driver makes them),
 * so that one pass has to load them all, and the one with the highest priority, made last,
 * has to go first. */
static void test_eight_requests_made_together_are_loaded_together_and_go_by_priority(void)
{
    can_frame_t frames[PLAT_CAN_TX_MAILBOXES];
    plat_can_event_t done[PLAT_CAN_TX_MAILBOXES];
    can_frame_t heard;

    hold_the_thread();

    for (uint32_t i = 0U; i < PLAT_CAN_TX_MAILBOXES; i++) {
        const uint32_t id = (i < (PLAT_CAN_TX_MAILBOXES - 1U)) ? (0x700U + i) : 0x001U;

        frames[i] = make_frame(id, 0U, 1U, (uint8_t)i);
        TEST_ASSERT_TRUE(plat_can_tx(&frames[i], 200U + i));
    }

    release_the_thread();

    for (uint32_t n = 0U; n < PLAT_CAN_TX_MAILBOXES; n++) {
        done[n] = next_outcome();
        TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, done[n].kind);
        TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
        TEST_ASSERT_EQUAL_UINT64_MESSAGE(done[0].submit_ns, done[n].submit_ns,
                                         "a request was loaded in a later pass");
    }

    /* The highest priority first, although it was made last; then the others by identifier. */
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(200U + PLAT_CAN_TX_MAILBOXES - 1U, done[0].handle,
                                     "the highest priority did not go first");

    for (uint32_t n = 1U; n < PLAT_CAN_TX_MAILBOXES; n++) {
        TEST_ASSERT_EQUAL_UINT32(200U + n - 1U, done[n].handle);
    }

    assert_nothing_was_lost_on_the_way_to_the_driver();
}

static void test_a_frame_that_is_not_a_can_frame_comes_back_aborted(void)
{
    can_frame_t bad = make_frame(0x123U, 0U, 8U, 0x01U);
    const can_frame_t good = make_frame(0x124U, 0U, 1U, 0x02U);
    plat_can_event_t event;
    can_frame_t heard;

    bad.dlc = 9U;
    TEST_ASSERT_TRUE(plat_can_tx(&bad, 1U));
    event = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_ABORTED, event.kind);
    TEST_ASSERT_EQUAL_UINT32(1U, event.handle);

    /* Nothing went out for it, and the controller works as before. */
    TEST_ASSERT_TRUE(plat_can_tx(&good, 2U));
    event = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, event.kind);
    TEST_ASSERT_EQUAL_UINT32(2U, event.handle);
    TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
    assert_frames_equal(&good, &heard);
    assert_nothing_was_lost_on_the_way_to_the_driver();
}

static void test_received_frames_reach_the_driver_in_order_with_their_bus_time(void)
{
    const can_frame_t sent[3] = {make_frame(0x123U, 0U, 8U, 0x10U),
                                 make_frame(0x1ABCDE01U, CAN_FLAG_EXT, 3U, 0x20U),
                                 make_frame(0x456U, CAN_FLAG_RTR, 2U, 0U)};
    plat_can_status_t status;
    plat_can_rx_t received;

    for (size_t i = 0U; i < (sizeof(sent) / sizeof(sent[0])); i++) {
        const uint64_t before_ns = posix_monotonic_ns();

        TEST_ASSERT_TRUE(s_peer.send(&s_peer, &sent[i]));
        received = next_rx();
        assert_frames_equal(&sent[i], &received.frame);

        /* Its end of frame lies between the moment it was sent and the moment the driver
         * had it. */
        TEST_ASSERT_TRUE_MESSAGE(received.eof_ns >= before_ns, "it ended before it was sent");
        TEST_ASSERT_TRUE(received.eof_ns <= posix_monotonic_ns());
    }

    TEST_ASSERT_FALSE(plat_can_rx(&received));
    plat_can_get_status(&status);
    TEST_ASSERT_EQUAL_UINT8(PLAT_CAN_ERROR_ACTIVE, status.state);
    TEST_ASSERT_EQUAL_UINT16(0U, status.tec);
    TEST_ASSERT_EQUAL_UINT16(0U, status.rec);
    TEST_ASSERT_EQUAL_UINT32(0U, status.rx_fifo_overruns);

    /* Each delivery was measured against its end of frame, and nothing is left in the FIFO. */
    {
        posix_can_stats_t stats;

        posix_can_get_stats(&stats);
        TEST_ASSERT_EQUAL_UINT64(sizeof(sent) / sizeof(sent[0]), stats.rx_delivered);
        TEST_ASSERT_TRUE(stats.rx_lag_max_ns >= stats.rx_lag_mean_ns);
        TEST_ASSERT_EQUAL_UINT32(0U, stats.rx_fifo_pending);
    }
}

/* A frame that comes from the transport while a pass of the hardware thread is under way does
 * not get the time that pass read before it came: on a free bus a received frame ends at its
 * arrival, and with the earlier time it would end on the modelled bus before it was sent. The
 * test above gets there only when the host happens to run the thread at that moment (about 7
 * runs in 100 under ThreadSanitizer, bug-log 014); the hold point puts it there in every run. The
 * thread is held in the middle of a pass, after the pass has read its time. The peer sends to
 * the slots of the bus in order, and the witness, opened after the node, has a later slot: once
 * the witness has the frame, the send to the node's socket has returned, so the frame is
 * already there for the held pass, were the pass to read the transport after its time. */
static void test_a_frame_sent_in_the_middle_of_a_pass_does_not_end_before_it_was_sent(void)
{
    const can_frame_t sent = make_frame(0x2C0U, 0U, 4U, 0x30U);
    const uint64_t entered_ns = posix_monotonic_ns();
    can_bits_info_t bits;
    can_frame_t heard;
    plat_can_rx_t received;
    uint64_t sent_ns;

    /* The bus has been free since the controller started, before this test. A frame that
     * arrives less than a frame length after that start ends one frame length after it, later
     * than its arrival, and would end after it was sent even if it were stamped with a time
     * from before. So it is sent only once the bus has been free for longer. */
    TEST_ASSERT_TRUE(can_bits_exact(&sent, &bits));

    while (posix_monotonic_ns() <= (entered_ns + can_bits_to_ns(bits.frame_bits, BITRATE))) {
        nap();
    }

    TEST_ASSERT_TRUE_MESSAGE(
        can_backend_udp_open(&s_witness, s_peer.udp_base_port, s_error, sizeof(s_error)), s_error);
    s_witness_open = true;

    hold_the_thread();
    sent_ns = posix_monotonic_ns();
    TEST_ASSERT_TRUE(s_peer.send(&s_peer, &sent));
    TEST_ASSERT_EQUAL_INT_MESSAGE(1, hears(&s_witness, &heard, (int)WAIT_MS), "never sent");
    release_the_thread();

    received = next_rx();
    assert_frames_equal(&sent, &received.frame);
    TEST_ASSERT_TRUE_MESSAGE(received.eof_ns >= sent_ns, "it ended before it was sent");
    TEST_ASSERT_TRUE(received.eof_ns <= posix_monotonic_ns());
    assert_nothing_was_lost_on_the_way_to_the_driver();
}

/* The same bug the other way round. The hold point comes after both the read of the transport
 * and the read of the time, so the test above sees only a read of the transport that comes
 * after the hold point (bug-log 014's), not one between the time and the hold point. Here the
 * frame is sent right after the pass read its time, before the pass does anything else (the
 * clock of the test calls at_the_time_of_a_pass() there). A pass that read the transport before
 * its time leaves the frame to the next pass, whose time is later than the send; one that reads
 * it after its time gives the frame that time, from before it was sent. */
static void test_a_frame_sent_right_after_a_pass_read_its_time_waits_for_the_next_pass(void)
{
    const uint64_t entered_ns = posix_monotonic_ns();
    uint64_t deadline;
    can_bits_info_t bits;
    plat_can_rx_t received;

    /* On a bus free for longer than the frame, as in the test above. */
    TEST_ASSERT_TRUE(can_bits_exact(&s_pass_send_frame, &bits));

    while (posix_monotonic_ns() <= (entered_ns + can_bits_to_ns(bits.frame_bits, BITRATE))) {
        nap();
    }

    TEST_ASSERT_TRUE_MESSAGE(
        can_backend_udp_open(&s_witness, s_peer.udp_base_port, s_error, sizeof(s_error)), s_error);
    s_witness_open = true;

    atomic_store(&s_pass_send, PASS_SEND_ARMED);
    deadline = deadline_ns();

    while ((atomic_load(&s_pass_send) != PASS_SEND_SENT) && (real_ns() < deadline)) {
        nap();
    }

    TEST_ASSERT_EQUAL_INT_MESSAGE(PASS_SEND_SENT, atomic_load(&s_pass_send), "no pass began");
    TEST_ASSERT_TRUE_MESSAGE(s_pass_send_heard, "never sent");

    received = next_rx();
    assert_frames_equal(&s_pass_send_frame, &received.frame);
    TEST_ASSERT_TRUE_MESSAGE(received.eof_ns >= s_pass_send_ns, "it ended before it was sent");
    TEST_ASSERT_TRUE(received.eof_ns <= posix_monotonic_ns());
    assert_nothing_was_lost_on_the_way_to_the_driver();
}

static void test_a_receive_fifo_that_is_not_drained_overruns_and_keeps_the_oldest_frames(void)
{
    enum { SENT = (int)PLAT_CAN_RX_FIFO_DEPTH + 88, BURST = 16 };
    plat_can_status_t status;
    plat_can_rx_t received;
    uint32_t drained = 0U;

    for (uint32_t n = 0U; n < (uint32_t)SENT; n++) {
        const can_frame_t frame = numbered_frame(0x200U, n);

        TEST_ASSERT_TRUE(s_peer.send(&s_peer, &frame));

        /* The modelled bus carries one frame at a time and the model holds only a few that
         * arrive early, so the sender stays in step with it. */
        if ((n % (uint32_t)BURST) == ((uint32_t)BURST - 1U)) {
            wait_for_model_rx((uint64_t)n + 1U);
        }
    }

    wait_for_model_rx((uint64_t)SENT);
    plat_can_get_status(&status);
    TEST_ASSERT_EQUAL_UINT32((uint32_t)SENT - PLAT_CAN_RX_FIFO_DEPTH, status.rx_fifo_overruns);

    /* Every frame the model delivered is accounted for: lost to the overrun or in the FIFO. */
    {
        posix_can_stats_t stats;

        posix_can_get_stats(&stats);
        TEST_ASSERT_EQUAL_UINT64((uint64_t)SENT, stats.rx_delivered);
        TEST_ASSERT_EQUAL_UINT32(PLAT_CAN_RX_FIFO_DEPTH, stats.rx_fifo_pending);
    }

    /* What the FIFO kept is the beginning of the sequence: the frames that found it full were
     * the ones dropped, as on a controller whose FIFO is locked against overwriting. */
    while (plat_can_rx(&received)) {
        TEST_ASSERT_EQUAL_UINT32(drained, frame_number(&received.frame));
        drained++;
    }

    TEST_ASSERT_EQUAL_UINT32(PLAT_CAN_RX_FIFO_DEPTH, drained);

    {
        posix_can_stats_t stats;

        posix_can_get_stats(&stats);
        TEST_ASSERT_EQUAL_UINT32(0U, stats.rx_fifo_pending);
    }

    /* The overrun is over as soon as there is room. */
    {
        const can_frame_t frame = numbered_frame(0x200U, 0xBEEFU);

        TEST_ASSERT_TRUE(s_peer.send(&s_peer, &frame));
        received = next_rx();
        TEST_ASSERT_EQUAL_UINT32(0xBEEFU, frame_number(&received.frame));
    }
}

/* A pass reads at most POSIX_CAN_TRANSPORT_READS_PER_PASS frames from the transport, into an
 * array of that many, and leaves the rest to the next pass. One frame more than that waits in
 * the socket while the thread is held at its hold point (the witness, with a later slot of the
 * bus, has each frame once the controller's socket has it). A status request sent while the
 * thread is still held is served by the next pass, right after that pass read the transport. */
static void test_a_backlog_longer_than_a_pass_reads_is_read_over_two_passes(void)
{
    enum { BACKLOG = (int)POSIX_CAN_TRANSPORT_READS_PER_PASS + 1 };
    const char *reply = sim("can.status");
    const uint64_t transport_before = sim_number(reply, "transport_rx");
    const uint64_t rx_before = sim_number(reply, "rx") + sim_number(reply, "wire_overruns");
    uint64_t deadline;
    unsigned int serial;
    can_frame_t heard;

    TEST_ASSERT_TRUE_MESSAGE(
        can_backend_udp_open(&s_witness, s_peer.udp_base_port, s_error, sizeof(s_error)), s_error);
    s_witness_open = true;

    hold_the_thread();

    for (uint32_t n = 0U; n < (uint32_t)BACKLOG; n++) {
        const can_frame_t frame = numbered_frame(0x300U, n);

        TEST_ASSERT_TRUE(s_peer.send(&s_peer, &frame));
        TEST_ASSERT_EQUAL_INT_MESSAGE(1, hears(&s_witness, &heard, (int)WAIT_MS), "never sent");
    }

    serial = sim_send("can.status");
    release_the_thread();
    reply = sim_reply(serial, true);
    TEST_ASSERT_EQUAL_UINT64_MESSAGE(0U, sim_number(reply, "transport_overflow"),
                                     "the socket dropped frames of the backlog");
    TEST_ASSERT_EQUAL_UINT64_MESSAGE(POSIX_CAN_TRANSPORT_READS_PER_PASS,
                                     sim_number(reply, "transport_rx") - transport_before,
                                     "the pass did not read exactly its share");

    /* The next pass reads the rest, and the model has every frame: received or overrun on the
     * wire, none lost. (A frame the model received is counted at its end on the modelled bus,
     * so the count may lag behind the transport's for a while.) */
    deadline = deadline_ns();

    while (((sim_number(reply, "rx") + sim_number(reply, "wire_overruns") - rx_before) <
            (uint64_t)BACKLOG) &&
           (real_ns() < deadline)) {
        nap();
        reply = sim("can.status");
    }

    TEST_ASSERT_EQUAL_UINT64((uint64_t)BACKLOG,
                             sim_number(reply, "transport_rx") - transport_before);
    TEST_ASSERT_EQUAL_UINT64((uint64_t)BACKLOG, sim_number(reply, "rx") +
                                                    sim_number(reply, "wire_overruns") - rx_before);
    TEST_ASSERT_EQUAL_UINT64(0U, sim_number(reply, "rx_lost_fault"));
}

static void test_a_frame_nobody_acknowledges_stays_until_the_driver_aborts_it(void)
{
    const can_frame_t stuck = make_frame(0x111U, 0U, 4U, 0x30U);
    const can_frame_t fresh = make_frame(0x321U, 0U, 2U, 0x40U);
    bool aborted[PLAT_CAN_TX_MAILBOXES] = {false};
    plat_can_event_t event;
    can_frame_t heard;

    (void)sim("can.fault noack");
    TEST_ASSERT_TRUE(plat_can_tx(&stuck, 7U));

    /* The controller retries by itself. Sixteen failed attempts make it error passive, and
     * there it stays: a node that is alone on the bus never goes bus off. */
    event = next_state();
    TEST_ASSERT_EQUAL_UINT8(PLAT_CAN_ERROR_PASSIVE, event.state);
    TEST_ASSERT_EQUAL_UINT16(128U, event.tec);
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, peer_hears(&heard, 20), "an unacknowledged frame arrived");
    TEST_ASSERT_FALSE_MESSAGE(take_event(&event), "an outcome without an abort");

    /* The abort gets the frame back: one event, whether the frame was waiting or in the
     * middle of an attempt. */
    plat_can_abort_tx();
    event = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_ABORTED, event.kind);
    TEST_ASSERT_EQUAL_UINT32(7U, event.handle);

    /* The same with every mailbox loaded. */
    for (uint32_t i = 0U; i < PLAT_CAN_TX_MAILBOXES; i++) {
        const can_frame_t frame = make_frame(0x400U + i, 0U, 1U, (uint8_t)i);

        TEST_ASSERT_TRUE(plat_can_tx(&frame, 20U + i));
    }

    plat_can_abort_tx();

    for (uint32_t n = 0U; n < PLAT_CAN_TX_MAILBOXES; n++) {
        uint32_t index;

        event = next_outcome();
        TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_ABORTED, event.kind);
        TEST_ASSERT_TRUE((event.handle - 20U) < PLAT_CAN_TX_MAILBOXES);
        index = (event.handle - 20U) % PLAT_CAN_TX_MAILBOXES;
        TEST_ASSERT_FALSE_MESSAGE(aborted[index], "a frame was reported twice");
        aborted[index] = true;
    }

    /* With the bus back, the first and only thing the network hears is what the driver
     * sends now: nothing that was aborted comes out late. */
    (void)sim("can.fault none");
    TEST_ASSERT_TRUE(plat_can_tx(&fresh, 50U));
    event = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, event.kind);
    TEST_ASSERT_EQUAL_UINT32(50U, event.handle);
    TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
    assert_frames_equal(&fresh, &heard);
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, peer_hears(&heard, 50), "a stale frame arrived");
    assert_nothing_was_lost_on_the_way_to_the_driver();
}

static void test_a_shorted_bus_ends_in_bus_off_and_recovery_waits_for_the_request(void)
{
    const can_frame_t frame = make_frame(0x222U, 0U, 8U, 0x50U);
    plat_can_status_t status;
    plat_can_event_t event;
    can_frame_t heard;
    uint64_t requested_ns;

    (void)sim("can.fault short");
    TEST_ASSERT_TRUE(plat_can_tx(&frame, 5U));

    event = next_state();
    TEST_ASSERT_EQUAL_UINT8(PLAT_CAN_ERROR_PASSIVE, event.state);
    TEST_ASSERT_TRUE(event.tec >= 128U);
    event = next_state();
    TEST_ASSERT_EQUAL_UINT8(PLAT_CAN_BUS_OFF, event.state);
    TEST_ASSERT_TRUE(event.tec >= 256U);
    wait_for_state(PLAT_CAN_BUS_OFF);

    /* The frame is still in its mailbox; the driver takes it back. */
    plat_can_abort_tx();
    event = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_ABORTED, event.kind);
    TEST_ASSERT_EQUAL_UINT32(5U, event.handle);

    /* A healthy bus alone does not bring the node back. */
    (void)sim("can.fault none");
    nap();
    (void)sim("can.status"); /* one more pass of the hardware thread has run for certain */
    plat_can_get_status(&status);
    TEST_ASSERT_EQUAL_UINT8(PLAT_CAN_BUS_OFF, status.state);
    TEST_ASSERT_FALSE(take_event(&event));

    /* The request does, after 128 occurrences of 11 recessive bits and not earlier. */
    requested_ns = posix_monotonic_ns();
    plat_can_request_restart();
    event = next_state();
    TEST_ASSERT_EQUAL_UINT8(PLAT_CAN_ERROR_ACTIVE, event.state);
    TEST_ASSERT_EQUAL_UINT16(0U, event.tec);
    TEST_ASSERT_EQUAL_UINT16(0U, event.rec);
    TEST_ASSERT_TRUE_MESSAGE((event.eof_ns - requested_ns) >= can_bits_to_ns(128U * 11U, BITRATE),
                             "recovered faster than the standard allows");

    TEST_ASSERT_TRUE(plat_can_tx(&frame, 6U));
    event = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, event.kind);
    TEST_ASSERT_EQUAL_UINT32(6U, event.handle);
    TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
    assert_frames_equal(&frame, &heard);
    assert_nothing_was_lost_on_the_way_to_the_driver();
}

/* One record of the bus-off trace as can.trace gives it (posix_can_trace.h). */
typedef struct {
    unsigned long seq;
    char kind[16];
    unsigned long long model_ns;
    unsigned long long pass_ns;
    unsigned long long start_ns;
    unsigned long long submit_ns;
    unsigned long long attempts_failed;
    unsigned int value;
    unsigned int state;
    unsigned int old_state;
    unsigned int tec;
    unsigned int rec;
    unsigned long long frames;
} trace_entry_t;

#define TRACE_ENTRIES 128U

/* Every record of the trace, read with as many can.trace requests as it takes; returns the
 * number read. The numbers are checked to follow each other from 0 on. */
static uint32_t read_trace(trace_entry_t *entries)
{
    uint32_t count = 0U;
    unsigned long newest = 1UL;

    while (count < newest) {
        char command[32];
        const char *reply;
        const char *at;

        (void)snprintf(command, sizeof(command), "can.trace %u", (unsigned int)count);
        reply = sim(command);
        newest = (unsigned long)sim_number(reply, "newest");
        TEST_ASSERT_TRUE_MESSAGE(newest <= TRACE_ENTRIES, "more trace records than expected");
        TEST_ASSERT_EQUAL_UINT64(0U, sim_number(reply, "oldest"));
        at = strstr(reply, " r");

        while ((at != NULL) && (count < newest)) {
            trace_entry_t *entry = &entries[count];
            int fields;

            /* A record that does not convert fails the count of fields below. */
            /* NOLINTBEGIN(cert-err34-c) */
            fields =
                sscanf(at, " r%lu=%15[^,],%llu,%llu,%llu,%llu,%llu,%u,%u,%u,%u,%u,%llu",
                       &entry->seq, entry->kind, &entry->model_ns, &entry->pass_ns,
                       &entry->start_ns, &entry->submit_ns, &entry->attempts_failed, &entry->value,
                       &entry->state, &entry->old_state, &entry->tec, &entry->rec, &entry->frames);
            /* NOLINTEND(cert-err34-c) */

            TEST_ASSERT_EQUAL_INT_MESSAGE(13, fields, at);
            TEST_ASSERT_EQUAL_UINT32(count, (uint32_t)entry->seq);
            count++;
            at = strstr(&at[2], " r");
        }

        TEST_ASSERT_TRUE_MESSAGE((count == newest) || (at == NULL), "a reply without records");
    }

    return count;
}

/* The transmit error counter after `attempts` attempts destroyed by a short from error active
 * on: +16 each while error active (rule 3 and the bit error in the active flag, rule 4), +8 each
 * from error passive on (rule 3); error passive at 8 attempts (128), bus off at 24 (256). */
static unsigned int tec_after_shorted_attempts(unsigned long long attempts)
{
    return (attempts <= 8U) ? (unsigned int)(16U * attempts)
                            : (unsigned int)(128U + (8U * (attempts - 8U)));
}

static void test_the_trace_records_the_way_into_bus_off_and_out_with_both_times(void)
{
    const can_frame_t first = make_frame(0x233U, 0U, 8U, 0x10U);
    const can_frame_t after = make_frame(0x234U, 0U, 4U, 0x20U);
    trace_entry_t trace[TRACE_ENTRIES];
    plat_can_event_t event;
    plat_can_event_t done;
    can_frame_t heard;
    const trace_entry_t *passive = NULL;
    const trace_entry_t *bus_off = NULL;
    const trace_entry_t *restart = NULL;
    const trace_entry_t *recovery = NULL;
    const trace_entry_t *first_tx = NULL;
    uint64_t fault_ns;
    uint32_t count;
    unsigned int last_tec = 0U;

    (void)memset(trace, 0, sizeof(trace));

    /* A healthy bus leaves no record. */
    TEST_ASSERT_TRUE(plat_can_tx(&first, 1U));
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, next_outcome().kind);
    TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
    TEST_ASSERT_NOT_NULL(strstr(sim("can.trace"), "oldest=0 newest=0"));

    fault_ns = sim_number(sim("can.fault short"), "t_ns");
    TEST_ASSERT_TRUE(plat_can_tx(&first, 2U));
    TEST_ASSERT_EQUAL_UINT8(PLAT_CAN_ERROR_PASSIVE, next_state().state);
    TEST_ASSERT_EQUAL_UINT8(PLAT_CAN_BUS_OFF, next_state().state);
    plat_can_abort_tx();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_ABORTED, next_outcome().kind);
    (void)sim("can.fault none");
    plat_can_request_restart();
    event = next_state();
    TEST_ASSERT_EQUAL_UINT8(PLAT_CAN_ERROR_ACTIVE, event.state);
    TEST_ASSERT_TRUE(plat_can_tx(&after, 3U));
    done = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, done.kind);
    TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
    assert_frames_equal(&after, &heard);

    count = read_trace(trace);
    TEST_ASSERT_EQUAL_STRING("fault", trace[0].kind);
    TEST_ASSERT_EQUAL_UINT(1U, trace[0].value); /* CAN_BUS_FAULT_SHORT */
    TEST_ASSERT_EQUAL_UINT64(fault_ns, trace[0].pass_ns);
    TEST_ASSERT_EQUAL_UINT64(0U, trace[0].attempts_failed);

    for (uint32_t i = 1U; i < count; i++) {
        const trace_entry_t *entry = &trace[i];

        /* Every time of a step lies at or before the pass that carried it out. */
        TEST_ASSERT_TRUE(entry->model_ns <= entry->pass_ns);
        TEST_ASSERT_TRUE(entry->pass_ns >= trace[i - 1U].pass_ns);

        if (bus_off == NULL) {
            /* On the way up the counter follows the rules attempt by attempt, wherever the
             * passes of the thread happen to look at it. */
            TEST_ASSERT_TRUE(entry->tec > last_tec);
            last_tec = entry->tec;

            if (strcmp(entry->kind, "counters") == 0) {
                TEST_ASSERT_EQUAL_UINT(tec_after_shorted_attempts(entry->attempts_failed),
                                       entry->tec);
            }
        }

        if (strcmp(entry->kind, "state") == 0) {
            if ((entry->old_state == 0U) && (entry->state == 1U)) {
                passive = entry;
            } else if ((entry->old_state == 1U) && (entry->state == 2U)) {
                bus_off = entry;
            } else if ((entry->old_state == 2U) && (entry->state == 0U)) {
                recovery = entry;
            } else {
                TEST_FAIL_MESSAGE("a state change the test did not cause");
            }
        } else if (strcmp(entry->kind, "restart") == 0) {
            restart = entry;
        } else if (strcmp(entry->kind, "first_tx") == 0) {
            first_tx = entry;
        } else {
            TEST_ASSERT_TRUE_MESSAGE((strcmp(entry->kind, "counters") == 0) ||
                                         (strcmp(entry->kind, "fault") == 0),
                                     entry->kind);
        }
    }

    TEST_ASSERT_NOT_NULL(passive);
    TEST_ASSERT_NOT_NULL(bus_off);
    TEST_ASSERT_NOT_NULL(restart);
    TEST_ASSERT_NOT_NULL(recovery);
    TEST_ASSERT_NOT_NULL(first_tx);
    TEST_ASSERT_EQUAL_UINT(128U, passive->tec);
    TEST_ASSERT_EQUAL_UINT(256U, bus_off->tec);
    TEST_ASSERT_EQUAL_UINT64(24U, bus_off->attempts_failed);
    TEST_ASSERT_TRUE(passive->model_ns >= fault_ns);

    /* From error passive to bus off: 16 attempts of 15 bits (a bit error on the start-of-frame
     * bit, then the error frame), each after the intermission and the suspend of an
     * error-passive transmitter, 26 bit times apart. Exact, unless a late pass of the thread
     * moved a start (late_resyncs). */
    if (sim_number(sim("can.status"), "late_resyncs") == 0U) {
        TEST_ASSERT_EQUAL_UINT64(can_bits_to_ns(16U * 26U, BITRATE),
                                 bus_off->model_ns - passive->model_ns);
    } else {
        TEST_ASSERT_TRUE(bus_off->model_ns - passive->model_ns >= can_bits_to_ns(416U, BITRATE));
    }

    /* The request was served while bus off, and the recovery came 128 x 11 bit times after it,
     * to the nanosecond: the model counts from the pass that served the request. */
    TEST_ASSERT_EQUAL_UINT(2U, restart->state);
    TEST_ASSERT_EQUAL_UINT64(restart->pass_ns, restart->model_ns);
    TEST_ASSERT_TRUE(restart->model_ns >= bus_off->model_ns);
    TEST_ASSERT_EQUAL_UINT64(can_bits_to_ns(128U * 11U, BITRATE),
                             recovery->model_ns - restart->model_ns);
    TEST_ASSERT_EQUAL_UINT64(event.eof_ns, recovery->model_ns);
    TEST_ASSERT_EQUAL_UINT(0U, recovery->tec);
    TEST_ASSERT_EQUAL_UINT(0U, recovery->rec);

    /* The first frame after the recovery, with the times its outcome gave the driver, and its
     * number among the frames transmitted: the second (the first went out before the short,
     * the one loaded under it was destroyed and aborted). Every record before it counts one. */
    TEST_ASSERT_EQUAL_UINT(after.id, first_tx->value);
    TEST_ASSERT_EQUAL_UINT64(2U, first_tx->frames);
    TEST_ASSERT_EQUAL_UINT64(1U, trace[0].frames);
    TEST_ASSERT_EQUAL_UINT64(1U, recovery->frames);
    TEST_ASSERT_EQUAL_UINT64(done.eof_ns, first_tx->model_ns);
    TEST_ASSERT_EQUAL_UINT64(done.start_ns, first_tx->start_ns);
    TEST_ASSERT_EQUAL_UINT64(done.submit_ns, first_tx->submit_ns);
    TEST_ASSERT_TRUE(first_tx->submit_ns >= recovery->model_ns);
    TEST_ASSERT_TRUE(first_tx == &trace[count - 1U]);
    assert_nothing_was_lost_on_the_way_to_the_driver();
}

/* A receive error counter at 127 makes the error state follow every single frame: a destroyed
 * one takes the node to error passive (128), a good one back to error active (127). */
static void change_state_once(uint32_t change)
{
    const can_frame_t probe = numbered_frame(0x150U, change);

    if ((change % 2U) == 1U) {
        (void)sim("can.inject rx 1");
        TEST_ASSERT_TRUE(s_peer.send(&s_peer, &probe));
        wait_for_state(PLAT_CAN_ERROR_PASSIVE);
    } else {
        TEST_ASSERT_TRUE(s_peer.send(&s_peer, &probe));
        wait_for_state(PLAT_CAN_ERROR_ACTIVE);
    }
}

static void test_a_driver_that_falls_behind_loses_no_outcome_and_learns_the_last_state(void)
{
    /* Five state changes more than the event FIFO takes; the last one leaves the node in a
     * state other than the last one queued. */
    enum { CHANGES = (int)STATE_EVENTS_QUEUED + 5 };
    _Static_assert((STATE_EVENTS_QUEUED % 2U) == 0U, "the scenario needs an even number");
    bool confirmed[PLAT_CAN_TX_MAILBOXES] = {false};
    posix_can_stats_t stats;
    plat_can_event_t event;
    plat_can_rx_t received;
    can_frame_t heard;
    uint32_t states = 0U;
    uint32_t outcomes = 0U;
    uint32_t good_frames = 0U;

    /* 127 destroyed frames bring the receive error counter to the edge of error passive. */
    (void)sim("can.inject rx 127");

    for (uint32_t n = 1U; n <= 127U; n++) {
        const can_frame_t probe = numbered_frame(0x150U, n);

        TEST_ASSERT_TRUE(s_peer.send(&s_peer, &probe));
        wait_for_rec((uint16_t)n);
    }

    TEST_ASSERT_FALSE_MESSAGE(take_event(&event), "an event before any state change");

    /* The driver takes no events from here on. */
    for (uint32_t change = 1U; change <= (uint32_t)CHANGES; change++) {
        change_state_once(change);
    }

    /* The event FIFO now holds all the state events it takes. Every mailbox is loaded and
     * every frame goes out: each outcome still finds room. */
    for (uint32_t i = 0U; i < PLAT_CAN_TX_MAILBOXES; i++) {
        const can_frame_t frame = make_frame(0x500U + i, 0U, 2U, (uint8_t)i);

        TEST_ASSERT_TRUE(plat_can_tx(&frame, 500U + i));
    }

    for (uint32_t i = 0U; i < PLAT_CAN_TX_MAILBOXES; i++) {
        TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
    }

    /* Now the driver catches up: first the state changes that were queued, in an unbroken
     * chain (take_event checks that), then all eight outcomes. */
    while (outcomes < PLAT_CAN_TX_MAILBOXES) {
        event = next_event();

        if (event.kind == PLAT_CAN_EVENT_STATE) {
            TEST_ASSERT_EQUAL_UINT32_MESSAGE(0U, outcomes, "a state event among the outcomes");
            states++;
        } else {
            const uint32_t index = (event.handle - 500U) % PLAT_CAN_TX_MAILBOXES;

            TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, event.kind);
            TEST_ASSERT_TRUE((event.handle - 500U) < PLAT_CAN_TX_MAILBOXES);
            TEST_ASSERT_FALSE(confirmed[index]);
            confirmed[index] = true;
            outcomes++;
        }
    }

    TEST_ASSERT_EQUAL_UINT32(STATE_EVENTS_QUEUED, states);
    TEST_ASSERT_EQUAL_UINT8(PLAT_CAN_ERROR_ACTIVE, s_chain_state);

    /* The changes that found no room were never queued one by one. The state the controller
     * is in arrives as soon as there is room, as one change from the last state reported. */
    event = next_state();
    TEST_ASSERT_EQUAL_UINT8(PLAT_CAN_ERROR_ACTIVE, event.old_state);
    TEST_ASSERT_EQUAL_UINT8(PLAT_CAN_ERROR_PASSIVE, event.state);
    TEST_ASSERT_EQUAL_UINT16(128U, event.rec);
    TEST_ASSERT_EQUAL_UINT16(0U, event.tec);

    /* That was all: the controller has nothing further to say. */
    (void)sim("can.status");
    nap();
    (void)sim("can.status");
    TEST_ASSERT_FALSE(take_event(&event));

    posix_can_get_stats(&stats);
    TEST_ASSERT_EQUAL_UINT32(0U, stats.event_fifo_overruns);
    /* Of the five changes beyond the mark, the 1st, 3rd and 5th found the FIFO at the mark
     * and the driver in another state; the 2nd and 4th led back to the state it knew. */
    TEST_ASSERT_EQUAL_UINT32(3U, stats.state_events_merged);

    /* Every good probe frame was received on the way. */
    while (plat_can_rx(&received)) {
        good_frames++;
        TEST_ASSERT_EQUAL_UINT32(2U * good_frames, frame_number(&received.frame));
    }

    TEST_ASSERT_EQUAL_UINT32((uint32_t)CHANGES / 2U, good_frames);
    TEST_ASSERT_EQUAL_UINT32(0U, stats.rx_fifo_overruns);

    /* And the mailboxes are free again. */
    TEST_ASSERT_TRUE(plat_can_tx(&heard, 600U));
    event = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, event.kind);
    TEST_ASSERT_EQUAL_UINT32(600U, event.handle);
}

/* docs/bug-log.md, 006: the abort used to take back every request still in the transmit ring
 * when the hardware thread served it, including requests the driver made after the abort had
 * returned. A driver that aborts and loads a fresh frame at once, as can_io's transmit task
 * does, lost the fresh one. */
static void test_a_frame_loaded_right_after_an_abort_is_not_aborted(void)
{
    enum { ROUNDS = 50 };
    uint32_t aborted = 0U;
    can_frame_t heard;

    for (uint32_t round = 0U; round < (uint32_t)ROUNDS; round++) {
        const can_frame_t fresh = numbered_frame(0x321U, round);
        plat_can_event_t event;

        /* Nothing is loaded: the abort has nothing to take back. */
        plat_can_abort_tx();
        TEST_ASSERT_TRUE(plat_can_tx(&fresh, 1000U + round));
        event = next_outcome();
        TEST_ASSERT_EQUAL_UINT32(1000U + round, event.handle);

        if (event.kind == PLAT_CAN_EVENT_TX_ABORTED) {
            aborted++;
        } else {
            TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, event.kind);
            TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
            assert_frames_equal(&fresh, &heard);
        }
    }

    TEST_ASSERT_EQUAL_UINT32_MESSAGE(0U, aborted, "frames loaded after the abort were aborted");
    assert_nothing_was_lost_on_the_way_to_the_driver();
}

static void test_an_abort_takes_back_the_frames_loaded_before_it_and_no_other(void)
{
    enum { LOADED = 3 };
    const can_frame_t fresh = make_frame(0x0A0U, 0U, 3U, 0x60U);
    bool aborted[LOADED] = {false};
    plat_can_event_t event;
    can_frame_t heard;

    /* Nobody acknowledges: the loaded frames stay in their mailboxes, one of them always in
     * the middle of an attempt. */
    (void)sim("can.fault noack");

    for (uint32_t i = 0U; i < (uint32_t)LOADED; i++) {
        const can_frame_t frame = make_frame(0x410U + i, 0U, 1U, (uint8_t)i);

        TEST_ASSERT_TRUE(plat_can_tx(&frame, 30U + i));
    }

    plat_can_abort_tx();
    TEST_ASSERT_TRUE(plat_can_tx(&fresh, 60U));

    /* The three come back aborted, and only they. */
    for (uint32_t n = 0U; n < (uint32_t)LOADED; n++) {
        uint32_t index;

        event = next_outcome();
        TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_ABORTED, event.kind);
        TEST_ASSERT_NOT_EQUAL_MESSAGE(60U, event.handle, "the frame loaded after the abort");
        TEST_ASSERT_TRUE((event.handle - 30U) < (uint32_t)LOADED);
        index = (event.handle - 30U) % (uint32_t)LOADED;
        TEST_ASSERT_FALSE_MESSAGE(aborted[index], "a frame was reported twice");
        aborted[index] = true;
    }

    /* The fresh frame waits in its mailbox for an acknowledgement, and goes out once there
     * is one: the first and only frame the network hears. */
    (void)sim("can.status"); /* a pass of the hardware thread after the abort has run */

    while (take_event(&event)) {
        TEST_ASSERT_EQUAL_INT_MESSAGE(PLAT_CAN_EVENT_STATE, event.kind, "an outcome too early");
    }

    (void)sim("can.fault none");
    event = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, event.kind);
    TEST_ASSERT_EQUAL_UINT32(60U, event.handle);
    TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
    assert_frames_equal(&fresh, &heard);
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, peer_hears(&heard, 50), "an aborted frame arrived");
    assert_nothing_was_lost_on_the_way_to_the_driver();
}

/* docs/bug-log.md, 006: the window that the order of the loading loop in serve_driver() is
 * for. A pass of the hardware thread takes the driver's commands first and a transmit request
 * later. An abort and a fresh request that both arrive in between must take back the frame
 * loaded before the abort and not the fresh one: the loop finds the abort's command set after
 * it has taken the fresh request and leaves that request to the next pass, which serves the
 * abort first and keeps the request, whose serial is not before the abort's mark. The hold
 * point puts the abort and the load exactly there in every run; the two tests above get there
 * only when the host happens to run the thread at that moment. Nobody acknowledges, so a frame
 * in a mailbox is still there, being retried, when an abort is served: a fresh frame loaded
 * too early comes back aborted instead of slipping out before the abort is served. */
static void test_a_frame_loaded_after_an_abort_in_the_middle_of_a_pass_is_not_aborted(void)
{
    const can_frame_t before = make_frame(0x410U, 0U, 1U, 0x01U);
    const can_frame_t fresh = make_frame(0x0A0U, 0U, 3U, 0x60U);
    const uint64_t deadline = deadline_ns();
    plat_can_status_t status;
    plat_can_event_t event;
    can_frame_t heard;

    (void)sim("can.fault noack");
    TEST_ASSERT_TRUE(plat_can_tx(&before, 30U));

    /* The first frame is in its mailbox once an attempt of it has failed. */
    plat_can_get_status(&status);

    while ((status.tec == 0U) && (real_ns() < deadline)) {
        nap();
        plat_can_get_status(&status);
    }

    TEST_ASSERT_NOT_EQUAL_MESSAGE(0U, status.tec, "the first frame was never attempted");

    /* The thread has taken this pass's commands, none, and is about to take a request. */
    hold_the_thread();
    plat_can_abort_tx();
    TEST_ASSERT_TRUE(plat_can_tx(&fresh, 60U));
    release_the_thread();

    event = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_ABORTED, event.kind);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(30U, event.handle, "the frame loaded after the abort");

    (void)sim("can.status"); /* a pass of the hardware thread after the abort has run */

    while (take_event(&event)) {
        TEST_ASSERT_EQUAL_INT_MESSAGE(PLAT_CAN_EVENT_STATE, event.kind, "an outcome too early");
    }

    (void)sim("can.fault none");
    event = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, event.kind);
    TEST_ASSERT_EQUAL_UINT32(60U, event.handle);
    TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
    assert_frames_equal(&fresh, &heard);
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, peer_hears(&heard, 50), "an aborted frame arrived");
    assert_nothing_was_lost_on_the_way_to_the_driver();
}

static void test_an_injection_needs_a_kind_and_a_count_above_zero(void)
{
    static const char *const refused[] = {"can.inject tx 0", "can.inject rx 0",   "can.inject tx",
                                          "can.inject tx x", "can.inject both 3", "can.inject"};
    const char *reply;

    for (size_t i = 0U; i < (sizeof(refused) / sizeof(refused[0])); i++) {
        reply = sim_expect(refused[i], false);
        TEST_ASSERT_NOT_NULL_MESSAGE(strstr(reply, "usage: can.inject <tx|rx> <count>"),
                                     refused[i]);
    }

    /* None of them destroyed anything: a frame goes out and comes in without an error. */
    {
        const can_frame_t frame = make_frame(0x1A0U, 0U, 1U, 0x70U);
        plat_can_event_t event;
        can_frame_t heard;

        TEST_ASSERT_TRUE(plat_can_tx(&frame, 70U));
        event = next_outcome();
        TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, event.kind);
        TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
        TEST_ASSERT_TRUE(s_peer.send(&s_peer, &frame));
        (void)next_rx();
    }

    reply = sim("can.status");
    TEST_ASSERT_EQUAL_UINT64(0U, sim_number(reply, "tx_failed"));
    TEST_ASSERT_EQUAL_UINT64(0U, sim_number(reply, "rx_errors"));
    TEST_ASSERT_EQUAL_UINT64(0U, sim_number(reply, "tec"));
}

/* An injection only arms errors for frames still to come: the trace records it with its kind
 * and count, and the counters as they were. */
static void test_each_injection_is_recorded_in_the_trace_by_its_kind(void)
{
    trace_entry_t trace[TRACE_ENTRIES];

    (void)memset(trace, 0, sizeof(trace));
    TEST_ASSERT_NOT_NULL(strstr(sim("can.trace"), "oldest=0 newest=0"));
    TEST_ASSERT_NOT_NULL(strstr(sim("can.inject tx 2"), "tx_errors=2"));
    TEST_ASSERT_NOT_NULL(strstr(sim("can.inject rx 3"), "rx_errors=3"));

    TEST_ASSERT_EQUAL_UINT32(2U, read_trace(trace));
    TEST_ASSERT_EQUAL_STRING("inject_tx", trace[0].kind);
    TEST_ASSERT_EQUAL_UINT(2U, trace[0].value);
    TEST_ASSERT_EQUAL_STRING("inject_rx", trace[1].kind);
    TEST_ASSERT_EQUAL_UINT(3U, trace[1].value);

    for (uint32_t i = 0U; i < 2U; i++) {
        TEST_ASSERT_EQUAL_UINT(0U, trace[i].tec);
        TEST_ASSERT_EQUAL_UINT(0U, trace[i].rec);
    }
}

/* "can.trace [<from>]": the start is a decimal number of 32 bits and nothing else after it. */
static void test_a_trace_request_with_a_malformed_start_is_refused(void)
{
    static const char *const refused[] = {"can.trace 5x", "can.trace 5 junk",
                                          "can.trace 0 ", "can.trace x",
                                          "can.trace -1", "can.trace 4294967296"};
    const char *reply;

    for (size_t i = 0U; i < (sizeof(refused) / sizeof(refused[0])); i++) {
        reply = sim_expect(refused[i], false);
        TEST_ASSERT_NOT_NULL_MESSAGE(strstr(reply, "usage: can.trace [<from>]"), refused[i]);
    }

    TEST_ASSERT_NOT_NULL(strstr(sim("can.trace 4294967295"), " oldest="));
    TEST_ASSERT_NOT_NULL(strstr(sim("can.trace 0"), " oldest=0 newest=0"));
}

static void test_the_status_reports_the_transport_and_the_host_lateness_in_full(void)
{
    const can_frame_t frame = make_frame(0x2B0U, 0U, 8U, 0x80U);
    plat_can_event_t event;
    can_frame_t heard;
    posix_can_stats_t stats;
    posix_tick_stats_t tick;
    const char *reply;

    TEST_ASSERT_TRUE(plat_can_tx(&frame, 80U));
    event = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, event.kind);
    TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
    /* Two received frames, so that the largest receive lag and the mean differ (they are in
     * nanoseconds and two deliveries are never exactly as late). */
    TEST_ASSERT_TRUE(s_peer.send(&s_peer, &frame));
    (void)next_rx();
    TEST_ASSERT_TRUE(s_peer.send(&s_peer, &frame));
    (void)next_rx();

    /* The keys added last are the ones a reply cut short would lose. */
    reply = sim("can.status");
    TEST_ASSERT_EQUAL_UINT64(1U, sim_number(reply, "transport_tx"));
    TEST_ASSERT_EQUAL_UINT64(0U, sim_number(reply, "transport_tx_failed"));
    TEST_ASSERT_EQUAL_UINT64(2U, sim_number(reply, "transport_rx"));
    TEST_ASSERT_EQUAL_UINT64(0U, sim_number(reply, "transport_rx_failed"));
    TEST_ASSERT_TRUE(sim_number(reply, "wakeup_lag_max_ns") >=
                     sim_number(reply, "wakeup_lag_mean_ns"));
    TEST_ASSERT_TRUE(sim_number(reply, "rx_lag_max_ns") >= sim_number(reply, "rx_lag_mean_ns"));
    TEST_ASSERT_NOT_NULL(strstr(reply, " rx_lag_mean_ns="));
    /* The receive lag is recorded before the frame enters the FIFO, and nothing has been
     * received since: the figures in the reply are the final ones, exactly. */
    posix_can_get_stats(&stats);
    TEST_ASSERT_EQUAL_UINT64(stats.rx_lag_max_ns, sim_number(reply, "rx_lag_max_ns"));
    TEST_ASSERT_EQUAL_UINT64(stats.rx_lag_mean_ns, sim_number(reply, "rx_lag_mean_ns"));
    TEST_ASSERT_EQUAL_UINT64(2U, stats.rx_delivered);
    /* The last key, the ticks the tick code has given up (posix_tick.c). No scheduler runs in
     * this test, so the count cannot change between the reply and this check (it is 0 here).
     * A count that is not 0 is checked against the node's statistics by
     * test_a_stalled_host_is_accounted_as_dropped_ticks in tests/system/test_smoke.py. */
    posix_tick_get_stats(&tick);
    TEST_ASSERT_EQUAL_UINT64(tick.dropped_ticks, sim_number(reply, "ticks_dropped"));
    TEST_ASSERT_TRUE(strlen(reply) < POSIX_SIM_MAX_DATAGRAM);
}

/* Submit `frame` and wait until every sleep the thread asks for is one of a pass that began
 * after the frame was taken: three sleeps counted from after the request. A count read before
 * it would also take in idle sleeps of passes that came before the frame, if the host held this
 * thread up for long enough. The first counted sleep may end the pass that took the frame or a
 * pass that began before the request; the pass after it began after the request, so by its end
 * the frame has been taken (on an idle bus it starts at once). The pass that ends in the third
 * counted sleep began with the frame's end of frame as its deadline. */
static void submit_and_let_the_thread_sleep_on_it(const can_frame_t *frame, uint32_t handle)
{
    uint64_t sleeps;

    TEST_ASSERT_TRUE(plat_can_tx(frame, handle));
    sleeps = atomic_load(&s_sleeps);
    wait_for_sleeps(sleeps + 3U);
}

/* The wake-up lag from above as well as from below. The other tests and the system test of a
 * stalled host (test_node_errors.py) can only say that it is at least so large: on the real
 * clock the host decides how late the thread is. With the clock held, the test decides it, and
 * the figures have to be exact. A pass also runs for a time the test chose (s_pass_run_ns), so
 * a figure taken at the wrong moment of the pass is off by exactly that time: the wake-up lag
 * is the lateness of the start of the pass, the pacing lag that of the write, which comes after
 * it, and the sleep is timed from the end of the pass, until the deadline and not past it.
 * Three deadlines are served, each late by a different time, so that the mean and the largest
 * lag differ, and the largest is set by a later sample and kept when a smaller one follows.
 */
static void test_the_wake_up_lag_is_exactly_how_late_the_test_made_the_thread(void)
{
    /* How late the passes that serve the three ends of frame are, and how long a pass runs:
     * nanoseconds that are not a whole number of bit times (2000 ns), so that no time of the
     * model can be mistaken for them, nor any of them for another. The second lag is the
     * largest; the means of the first two (234568 ns) and of all three (226749 ns, exact:
     * the sum is a multiple of 3) are none of the lags. */
    const uint64_t late1_ns = 123457U;
    const uint64_t late2_ns = 345679U;
    const uint64_t late3_ns = 211111U;
    const uint64_t pass_ns = 1000U;
    const can_frame_t frame = make_frame(0x2C0U, 0U, 8U, 0x90U);
    posix_can_stats_t stats;
    can_bits_info_t bits;
    plat_can_event_t done;
    can_frame_t heard;
    const char *reply;
    uint64_t frame_ns;
    uint64_t start_ns;
    uint64_t eof_ns;
    uint64_t eof2_ns;
    uint64_t eof3_ns;

    TEST_ASSERT_TRUE(can_bits_exact(&frame, &bits));
    frame_ns = can_bits_to_ns(bits.frame_bits, BITRATE);

    /* The controller again, on the held clock from its first reading on: every time it is
     * given is one the test chose. */
    posix_can_stop();
    start_ns = real_ns();
    hold_clock(start_ns);
    TEST_ASSERT_TRUE_MESSAGE(posix_can_start(s_spec, BITRATE, s_error, sizeof(s_error)), s_error);
    atomic_store(&s_pass_run_ns, pass_ns);
    eof_ns = start_ns + frame_ns;

    /* Every pass starts at start_ns, before the end of frame, whatever woke it (on the real
     * clock its time may well be up): it is late for nothing. Every pass since the frame was
     * taken ends at start_ns + pass_ns, and asks to sleep from there until the end of frame. */
    submit_and_let_the_thread_sleep_on_it(&frame, 70U);
    posix_can_get_stats(&stats);
    TEST_ASSERT_EQUAL_UINT64_MESSAGE(0U, stats.wakeup_lag_max_ns,
                                     "a pass before its deadline was counted late");
    TEST_ASSERT_EQUAL_UINT64(0U, stats.wakeups);
    TEST_ASSERT_EQUAL_UINT64_MESSAGE(eof_ns - (start_ns + pass_ns), atomic_load(&s_last_sleep_ns),
                                     "the sleep did not end at the deadline");

    /* The end of frame passes, and the next pass starts late1_ns after it. */
    hold_clock(eof_ns + late1_ns);
    done = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, done.kind);
    TEST_ASSERT_EQUAL_UINT64(start_ns, done.start_ns);
    TEST_ASSERT_EQUAL_UINT64(eof_ns, done.eof_ns);
    TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
    assert_frames_equal(&frame, &heard);

    /* One more pass, with nothing due: the deadline served before is not served again. With a
     * single sample, the mean and the largest lag are the same. */
    reply = sim("can.status");
    TEST_ASSERT_EQUAL_UINT64(late1_ns, sim_number(reply, "wakeup_lag_max_ns"));
    TEST_ASSERT_EQUAL_UINT64(late1_ns, sim_number(reply, "wakeup_lag_mean_ns"));

    /* One deadline served, late1_ns late at the start of its pass; the frame was written later
     * in the same pass. */
    posix_can_get_stats(&stats);
    TEST_ASSERT_EQUAL_UINT64(1U, stats.wakeups);
    TEST_ASSERT_EQUAL_UINT64_MESSAGE(late1_ns, stats.wakeup_lag_max_ns,
                                     "the wake-up lag was not taken at the start of the pass");
    TEST_ASSERT_EQUAL_UINT64(late1_ns, stats.wakeup_lag_mean_ns);
    TEST_ASSERT_EQUAL_UINT64(1U, stats.frames_paced);
    TEST_ASSERT_EQUAL_UINT64(late1_ns + pass_ns, stats.pacing_lag_max_ns);

    /* A pass that runs past the deadline it leaves: the frame taken at the start of the pass
     * (the bus has been idle since late1_ns ago) ends before the pass does. The thread must not
     * sleep at all, and the passes that follow, which still start before that end of frame on
     * the held clock, are late for nothing. */
    atomic_store(&s_pass_run_ns, frame_ns + pass_ns);
    eof2_ns = eof_ns + late1_ns + frame_ns;
    submit_and_let_the_thread_sleep_on_it(&frame, 71U);
    TEST_ASSERT_EQUAL_UINT64_MESSAGE(0U, atomic_load(&s_last_sleep_ns),
                                     "a pass that ended after its deadline slept");
    posix_can_get_stats(&stats);
    TEST_ASSERT_EQUAL_UINT64(1U, stats.wakeups);

    /* The run time goes back before the clock moves, so that the pass that serves the second
     * end of frame runs for pass_ns, as the first one did. That pass is late2_ns late, more
     * than the first: the largest lag has to follow it, and the mean is now neither lag. */
    atomic_store(&s_pass_run_ns, pass_ns);
    hold_clock(eof2_ns + late2_ns);
    done = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, done.kind);
    TEST_ASSERT_EQUAL_UINT64(eof_ns + late1_ns, done.start_ns);
    TEST_ASSERT_EQUAL_UINT64(eof2_ns, done.eof_ns);
    TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));

    reply = sim("can.status");
    TEST_ASSERT_EQUAL_UINT64(late2_ns, sim_number(reply, "wakeup_lag_max_ns"));
    TEST_ASSERT_EQUAL_UINT64((late1_ns + late2_ns) / 2U, sim_number(reply, "wakeup_lag_mean_ns"));
    posix_can_get_stats(&stats);
    TEST_ASSERT_EQUAL_UINT64(2U, stats.wakeups);
    TEST_ASSERT_EQUAL_UINT64_MESSAGE(late2_ns, stats.wakeup_lag_max_ns,
                                     "a later, larger wake-up lag did not become the largest");
    TEST_ASSERT_EQUAL_UINT64((late1_ns + late2_ns) / 2U, stats.wakeup_lag_mean_ns);
    TEST_ASSERT_EQUAL_UINT64(2U, stats.frames_paced);
    TEST_ASSERT_EQUAL_UINT64(late2_ns + pass_ns, stats.pacing_lag_max_ns);

    /* A third frame, taken at the start of a pass on an idle bus as the first one was, and
     * served late3_ns late: less than the largest lag, which has to stay as it is. */
    eof3_ns = eof2_ns + late2_ns + frame_ns;
    submit_and_let_the_thread_sleep_on_it(&frame, 72U);
    TEST_ASSERT_EQUAL_UINT64_MESSAGE(eof3_ns - (eof2_ns + late2_ns + pass_ns),
                                     atomic_load(&s_last_sleep_ns),
                                     "the sleep did not end at the deadline");
    hold_clock(eof3_ns + late3_ns);
    done = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, done.kind);
    TEST_ASSERT_EQUAL_UINT64(eof2_ns + late2_ns, done.start_ns);
    TEST_ASSERT_EQUAL_UINT64(eof3_ns, done.eof_ns);
    TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));

    reply = sim("can.status");
    TEST_ASSERT_EQUAL_UINT64(late2_ns, sim_number(reply, "wakeup_lag_max_ns"));
    TEST_ASSERT_EQUAL_UINT64((late1_ns + late2_ns + late3_ns) / 3U,
                             sim_number(reply, "wakeup_lag_mean_ns"));
    posix_can_get_stats(&stats);
    TEST_ASSERT_EQUAL_UINT64(3U, stats.wakeups);
    TEST_ASSERT_EQUAL_UINT64_MESSAGE(late2_ns, stats.wakeup_lag_max_ns,
                                     "a later, smaller wake-up lag replaced the largest");
    TEST_ASSERT_EQUAL_UINT64((late1_ns + late2_ns + late3_ns) / 3U, stats.wakeup_lag_mean_ns);
    TEST_ASSERT_EQUAL_UINT64(3U, stats.frames_paced);
    TEST_ASSERT_EQUAL_UINT64(late2_ns + pass_ns, stats.pacing_lag_max_ns);
    TEST_ASSERT_EQUAL_UINT64(((late1_ns + late2_ns + late3_ns) / 3U) + pass_ns,
                             stats.pacing_lag_mean_ns);
    assert_nothing_was_lost_on_the_way_to_the_driver();
}

/* The edge of the test above, which serves its deadlines late only: a pass that starts exactly
 * at the deadline the thread slept until serves it, with a lag of 0. */
static void test_a_pass_that_starts_exactly_at_its_deadline_serves_it_with_no_lag(void)
{
    const uint64_t pass_ns = 1000U;
    const can_frame_t frame = make_frame(0x2C1U, 0U, 8U, 0x91U);
    posix_can_stats_t stats;
    can_bits_info_t bits;
    plat_can_event_t done;
    can_frame_t heard;
    uint64_t start_ns;
    uint64_t eof_ns;

    TEST_ASSERT_TRUE(can_bits_exact(&frame, &bits));

    posix_can_stop();
    start_ns = real_ns();
    hold_clock(start_ns);
    TEST_ASSERT_TRUE_MESSAGE(posix_can_start(s_spec, BITRATE, s_error, sizeof(s_error)), s_error);
    atomic_store(&s_pass_run_ns, pass_ns);
    eof_ns = start_ns + can_bits_to_ns(bits.frame_bits, BITRATE);

    submit_and_let_the_thread_sleep_on_it(&frame, 73U);
    posix_can_get_stats(&stats);
    TEST_ASSERT_EQUAL_UINT64(0U, stats.wakeups);

    hold_clock(eof_ns);
    done = next_outcome();
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, done.kind);
    TEST_ASSERT_EQUAL_UINT64(start_ns, done.start_ns);
    TEST_ASSERT_EQUAL_UINT64(eof_ns, done.eof_ns);
    TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
    assert_frames_equal(&frame, &heard);

    posix_can_get_stats(&stats);
    TEST_ASSERT_EQUAL_UINT64_MESSAGE(1U, stats.wakeups,
                                     "a pass that started at its deadline did not serve it");
    TEST_ASSERT_EQUAL_UINT64(0U, stats.wakeup_lag_max_ns);
    TEST_ASSERT_EQUAL_UINT64(0U, stats.wakeup_lag_mean_ns);
    TEST_ASSERT_EQUAL_UINT64(1U, stats.frames_paced);
    TEST_ASSERT_EQUAL_UINT64(pass_ns, stats.pacing_lag_max_ns);
    assert_nothing_was_lost_on_the_way_to_the_driver();
}

/* A transport failure is a failure like any other, counted and reported, unless it means that
 * the interface is gone (posix_can.c, "Transport failures"). ENETDOWN, an interface that is
 * only down, is one like any other: the frame was still transmitted on the modelled bus, and
 * the next send works again. ENXIO, a send on a socket the kernel unbound when its interface
 * was deleted, stops the node: posix_can_transport_error() says why, and the process has a
 * SIGTERM. Every sendto() of the frame fails, so the peer never hears it. */
static void test_a_send_to_an_interface_that_is_down_is_a_failure_and_one_that_is_gone_stops(void)
{
    const can_frame_t lost = make_frame(0x2D0U, 0U, 2U, 0xA0U);
    const can_frame_t fresh = make_frame(0x2D1U, 0U, 2U, 0xB0U);
    plat_can_event_t event;
    can_frame_t heard;

    atomic_store(&s_send_error, ENETDOWN);
    TEST_ASSERT_TRUE(plat_can_tx(&lost, 90U));
    event = next_outcome();
    atomic_store(&s_send_error, 0);
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, event.kind);
    TEST_ASSERT_TRUE_MESSAGE(atomic_load(&s_sends_failed) > 0U, "the controller sent nothing");
    TEST_ASSERT_EQUAL_UINT64(1U, sim_number(sim("can.status"), "transport_tx_failed"));
    TEST_ASSERT_EQUAL_INT(0, posix_can_transport_error());
    TEST_ASSERT_FALSE_MESSAGE(sigterm_arrives(0U), "an interface that is down stopped the node");

    TEST_ASSERT_TRUE(plat_can_tx(&fresh, 91U));
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, next_outcome().kind);
    TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
    assert_frames_equal(&fresh, &heard);

    /* The outcome is pushed after the send has failed and the stop has been made. */
    atomic_store(&s_send_error, ENXIO);
    TEST_ASSERT_TRUE(plat_can_tx(&lost, 92U));
    event = next_outcome();
    atomic_store(&s_send_error, 0);
    TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, event.kind);
    TEST_ASSERT_EQUAL_UINT64(2U, sim_number(sim("can.status"), "transport_tx_failed"));
    TEST_ASSERT_EQUAL_INT_MESSAGE(ENXIO, posix_can_transport_error(),
                                  "a send on an unbound socket did not count as gone");
    TEST_ASSERT_TRUE_MESSAGE(sigterm_arrives(WAIT_MS), "the node was not stopped");
}

/* ENODEV, the error of a receive once the interface has been deleted, stops the node too. */
static void test_a_receive_from_an_interface_that_is_gone_stops_the_node(void)
{
    const uint64_t deadline = deadline_ns();

    atomic_store(&s_recv_error, ENODEV);

    while ((posix_can_transport_error() == 0) && (real_ns() < deadline)) {
        nap();
    }

    TEST_ASSERT_EQUAL_INT_MESSAGE(ENODEV, posix_can_transport_error(),
                                  "a receive from a deleted interface did not count as gone");
    TEST_ASSERT_TRUE_MESSAGE(sigterm_arrives(WAIT_MS), "the node was not stopped");
    TEST_ASSERT_EQUAL_UINT64(1U, sim_number(sim("can.status"), "transport_rx_failed"));
}

/* The causes the ISR is called with (record_isr()), and how often it was called. */
static _Atomic uint32_t s_isr_causes;
static _Atomic uint32_t s_isr_calls;

static void record_isr(void *context, uint32_t causes, BaseType_t *woken)
{
    (void)context;
    *woken = pdFALSE; /* nothing to wake: the test polls the FIFOs */
    (void)atomic_fetch_or(&s_isr_causes, causes);
    (void)atomic_fetch_add(&s_isr_calls, 1U);
}

/* Wait until the hardware thread has raised the interrupt `count` times in all. */
static void wait_for_raised(uint64_t count)
{
    const uint64_t deadline = deadline_ns();
    posix_irq_stats_t irq;

    posix_irq_get_stats(&irq);

    while ((irq.raised < count) && (real_ns() < deadline)) {
        nap();
        posix_irq_get_stats(&irq);
    }

    TEST_ASSERT_EQUAL_UINT64_MESSAGE(count, irq.raised, "the interrupt was not raised");
}

/* The causes raised before the interrupt is served add up: the ISR, called once, gets them all,
 * whichever came first. The program runs the interrupt lines in poll mode (main()), where a
 * raise only latches the line, and this thread serves it when it calls the tick hook's poll:
 * the two raises are both made before the ISR runs, in every run. */
static void test_causes_raised_before_the_interrupt_is_served_all_reach_the_isr(void)
{
    const can_frame_t frame = make_frame(0x2E0U, 0U, 1U, 0xC0U);
    posix_irq_stats_t irq;
    plat_can_rx_t received;
    can_frame_t heard;

    /* Whatever earlier tests latched is served to no ISR first. */
    posix_irq_set_enabled(true);
    posix_irq_poll_from_tick();
    plat_can_set_isr(record_isr, NULL);

    for (uint32_t order = 0U; order < 2U; order++) {
        atomic_store(&s_isr_causes, 0U);
        atomic_store(&s_isr_calls, 0U);
        posix_irq_get_stats(&irq);

        for (uint32_t step = 0U; step < 2U; step++) {
            if (step == order) {
                TEST_ASSERT_TRUE(plat_can_tx(&frame, 95U + order)); /* an outcome: EVENT */
            } else {
                TEST_ASSERT_TRUE(s_peer.send(&s_peer, &frame)); /* a received frame: RX */
            }

            wait_for_raised(irq.raised + step + 1U);
        }

        TEST_ASSERT_EQUAL_UINT32(0U, atomic_load(&s_isr_calls));
        posix_irq_poll_from_tick();
        TEST_ASSERT_EQUAL_UINT32(1U, atomic_load(&s_isr_calls));
        TEST_ASSERT_EQUAL_HEX32(PLAT_CAN_IRQ_RX | PLAT_CAN_IRQ_EVENT, atomic_load(&s_isr_causes));

        TEST_ASSERT_EQUAL_INT(PLAT_CAN_EVENT_TX_DONE, next_outcome().kind);
        TEST_ASSERT_EQUAL_INT(1, peer_hears(&heard, (int)WAIT_MS));
        received = next_rx();
        assert_frames_equal(&frame, &received.frame);
    }

    plat_can_set_isr(NULL, NULL);
    posix_irq_set_enabled(false);
}

int main(void)
{
    struct sockaddr_in any;
    socklen_t len = sizeof(any);
    sigset_t terminate;
    int probe;
    int failures;

    /* Before the first thread starts, so that every thread inherits the mask: the SIGTERM of a
     * node whose transport is gone stays pending for the test (sigterm_arrives()). */
    (void)sigemptyset(&terminate);
    (void)sigaddset(&terminate, SIGTERM);
    (void)pthread_sigmask(SIG_BLOCK, &terminate, NULL);

    /* The interrupt lines in poll mode: a raise only latches a line, and only a call of the tick
     * hook's poll serves it, on the thread that makes it. No signal is ever sent; delivery is off
     * except while a test turns it on. */
    posix_irq_init(POSIX_IRQ_POLL);

    UNITY_BEGIN();

    /* Let the kernel pick a free port for simulation control. */
    probe = socket(AF_INET, SOCK_DGRAM, 0);
    (void)memset(&any, 0, sizeof(any));
    any.sin_family = AF_INET;
    any.sin_addr.s_addr = htonl(INADDR_LOOPBACK);

    if ((probe < 0) || (bind(probe, (const struct sockaddr *)&any, sizeof(any)) != 0) ||
        (getsockname(probe, (struct sockaddr *)&any, &len) != 0)) {
        (void)printf("cannot find a free port\n");
        return 1;
    }

    s_sim_port = ntohs(any.sin_port);
    (void)close(probe);

    if (!posix_sim_open(s_sim_port, s_error, sizeof(s_error))) {
        (void)printf("%s\n", s_error);
        return 1;
    }

    s_sim_client = socket(AF_INET, SOCK_DGRAM, 0);

    RUN_TEST(test_frames_leave_by_priority_at_bus_speed_and_each_is_confirmed_once);
    RUN_TEST(test_eight_requests_made_together_are_loaded_together_and_go_by_priority);
    RUN_TEST(test_a_frame_that_is_not_a_can_frame_comes_back_aborted);
    RUN_TEST(test_received_frames_reach_the_driver_in_order_with_their_bus_time);
    RUN_TEST(test_a_frame_sent_in_the_middle_of_a_pass_does_not_end_before_it_was_sent);
    RUN_TEST(test_a_frame_sent_right_after_a_pass_read_its_time_waits_for_the_next_pass);
    RUN_TEST(test_a_receive_fifo_that_is_not_drained_overruns_and_keeps_the_oldest_frames);
    RUN_TEST(test_a_backlog_longer_than_a_pass_reads_is_read_over_two_passes);
    RUN_TEST(test_a_frame_nobody_acknowledges_stays_until_the_driver_aborts_it);
    RUN_TEST(test_a_shorted_bus_ends_in_bus_off_and_recovery_waits_for_the_request);
    RUN_TEST(test_the_trace_records_the_way_into_bus_off_and_out_with_both_times);
    RUN_TEST(test_a_driver_that_falls_behind_loses_no_outcome_and_learns_the_last_state);
    RUN_TEST(test_a_frame_loaded_right_after_an_abort_is_not_aborted);
    RUN_TEST(test_an_abort_takes_back_the_frames_loaded_before_it_and_no_other);
    RUN_TEST(test_a_frame_loaded_after_an_abort_in_the_middle_of_a_pass_is_not_aborted);
    RUN_TEST(test_an_injection_needs_a_kind_and_a_count_above_zero);
    RUN_TEST(test_each_injection_is_recorded_in_the_trace_by_its_kind);
    RUN_TEST(test_a_trace_request_with_a_malformed_start_is_refused);
    RUN_TEST(test_the_status_reports_the_transport_and_the_host_lateness_in_full);
    RUN_TEST(test_the_wake_up_lag_is_exactly_how_late_the_test_made_the_thread);
    RUN_TEST(test_a_pass_that_starts_exactly_at_its_deadline_serves_it_with_no_lag);
    RUN_TEST(test_a_send_to_an_interface_that_is_down_is_a_failure_and_one_that_is_gone_stops);
    RUN_TEST(test_a_receive_from_an_interface_that_is_gone_stops_the_node);
    RUN_TEST(test_causes_raised_before_the_interrupt_is_served_all_reach_the_isr);

    failures = UNITY_END();
    (void)close(s_sim_client);
    posix_sim_close();
    return failures;
}
