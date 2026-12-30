/* Linux-only adapter for the native CLI. Borrowed descriptors belong to Artha.
 * Request framing goes through Aurora's strict parser. Responses use llhttp. */
#include "aurora_http.h"
#include <llhttp.h>
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <net/if.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t stopped;
static void stop_recording(int sig) { (void)sig; stopped = 1; }
int32_t replay_signals(void) {
    struct sigaction sa = {.sa_handler = stop_recording};
    sigemptyset(&sa.sa_mask);
    return sigaction(SIGTERM, &sa, NULL) || sigaction(SIGINT, &sa, NULL);
}
int32_t replay_stopped(void) { return stopped; }

static int mapping(const char *file, const char *value) {
    int fd = open(file, O_WRONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    ssize_t n = write(fd, value, strlen(value));
    close(fd);
    return n == (ssize_t)strlen(value) ? 0 : -1;
}

/* The runner enters its own user and empty network namespace. Never fall
 * through to the host's loopback on an unsupported kernel. */
int32_t replay_isolate_v2(uint64_t memory, int32_t cpus, uint64_t max_pids, uint64_t max_fsize, uint64_t cpu_seconds) {
    char uid[64], gid[64];
    snprintf(uid, sizeof uid, "0 %u 1", getuid());
    snprintf(gid, sizeof gid, "0 %u 1", getgid());
    if (unshare(CLONE_NEWUSER | CLONE_NEWNET) ||
        mapping("/proc/self/setgroups", "deny") ||
        mapping("/proc/self/uid_map", uid) || mapping("/proc/self/gid_map", gid)) return -1;
    int fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;
    struct ifreq iface = {.ifr_name = "lo", .ifr_flags = IFF_UP};
    int rc = ioctl(fd, SIOCSIFFLAGS, &iface);
    close(fd);
    if (rc) return -1;
    cpu_set_t available, selected;
    if (sched_getaffinity(0, sizeof available, &available)) return -1;
    CPU_ZERO(&selected);
    for (int i = 0; i < CPU_SETSIZE && CPU_COUNT(&selected) < cpus; ++i)
        if (CPU_ISSET(i, &available)) CPU_SET(i, &selected);
    if (cpus && (CPU_COUNT(&selected) != cpus || sched_setaffinity(0, sizeof selected, &selected)
        || sched_getaffinity(0, sizeof available, &available) || !CPU_EQUAL(&selected, &available))) return -1;
    struct rlimit limit;
    if (memory) {
        limit.rlim_cur = memory;
        limit.rlim_max = memory;
        if (setrlimit(RLIMIT_AS, &limit) || getrlimit(RLIMIT_AS, &limit) ||
            limit.rlim_cur != memory || limit.rlim_max != memory) return -1;
    }
    if (max_pids) {
        limit.rlim_cur = max_pids;
        limit.rlim_max = max_pids;
        if (setrlimit(RLIMIT_NPROC, &limit) || getrlimit(RLIMIT_NPROC, &limit) ||
            limit.rlim_cur != max_pids || limit.rlim_max != max_pids) return -1;
    }
    if (max_fsize) {
        limit.rlim_cur = max_fsize;
        limit.rlim_max = max_fsize;
        if (setrlimit(RLIMIT_FSIZE, &limit) || getrlimit(RLIMIT_FSIZE, &limit) ||
            limit.rlim_cur != max_fsize || limit.rlim_max != max_fsize) return -1;
    }
    if (cpu_seconds) {
        limit.rlim_cur = cpu_seconds;
        limit.rlim_max = cpu_seconds;
        if (setrlimit(RLIMIT_CPU, &limit) || getrlimit(RLIMIT_CPU, &limit) ||
            limit.rlim_cur != cpu_seconds || limit.rlim_max != cpu_seconds) return -1;
    }
    return 0;
}

int32_t replay_isolate(uint64_t memory, int32_t cpus) {
    return replay_isolate_v2(memory, cpus, 0, 0, 0);
}

static int send_bytes(int fd, const void *bytes, size_t len) {
    const unsigned char *p = bytes;
    while (len) {
        ssize_t n = send(fd, p, len, MSG_NOSIGNAL);
        if (n <= 0) return -1;
        p += n;
        len -= (size_t)n;
    }
    return 0;
}

typedef struct {
    char field[128], type[513];
    size_t nf, nt;
    int head, seen, active;
    uint8_t *body;
    uint64_t length;
    size_t capacity;
} Response;
static int header(llhttp_t *p, const char *s, size_t n) {
    Response *r = p->data;
    if (n >= sizeof r->field - r->nf) return -1;
    memcpy(r->field + r->nf, s, n);
    r->nf += n;
    r->field[r->nf] = 0;
    return 0;
}
static int field_done(llhttp_t *p) {
    Response *r = p->data;
    r->active = !strcasecmp(r->field, "content-type");
    r->nf = 0;
    if (r->active && r->seen++) return -1;
    return 0;
}
static int value(llhttp_t *p, const char *s, size_t n) {
    Response *r = p->data;
    if (!r->active) return 0;
    if (n >= sizeof r->type - r->nt) return -1;
    memcpy(r->type + r->nt, s, n);
    r->nt += n;
    return 0;
}
static int body_chunk(llhttp_t *p, const char *s, size_t n) {
    Response *r = p->data;
    if (r->length + n <= r->capacity) memcpy(r->body + r->length, s, n);
    r->length += n;
    return 0;
}
static int headers_done(llhttp_t *p) { return ((Response *)p->data)->head; }
static int complete(llhttp_t *p) { (void)p; return HPE_PAUSED; }

/* One bounded response, optionally relayed to a recording client. */
int32_t replay_response(int32_t upstream, int32_t client, int32_t head, uint8_t *type, size_t cap,
                        uint8_t *body, size_t capacity, uint64_t *length) {
    Response r = {.head = head, .body = body, .capacity = capacity};
    llhttp_settings_t settings;
    llhttp_settings_init(&settings);
    settings.on_header_field = header;
    settings.on_header_field_complete = field_done;
    settings.on_header_value = value;
    settings.on_body = body_chunk;
    settings.on_headers_complete = headers_done;
    settings.on_message_complete = complete;
    llhttp_t parser;
    llhttp_init(&parser, HTTP_RESPONSE, &settings);
    parser.data = &r;
    time_t start = time(NULL);
    size_t total = 0;
    while (time(NULL) - start < 10) {
        char buf[16384];
        ssize_t n = recv(upstream, buf, sizeof buf, 0);
        if (n < 0 || (total += (size_t)n) > 16777216) return -1;
        llhttp_errno_t rc = n ? llhttp_execute(&parser, buf, (size_t)n) : llhttp_finish(&parser);
        if (rc != HPE_OK && rc != HPE_PAUSED) return -1;
        if (rc == HPE_PAUSED && n && llhttp_get_error_pos(&parser) != buf + n) return -1;
        if (client >= 0 && send_bytes(client, buf, (size_t)n)) return -1;
        if (rc == HPE_PAUSED || !n) {
            if (r.nt >= cap || parser.status_code < 100 || parser.status_code > 599) return -1;
            *length = r.length;
            memcpy(type, r.type, r.nt + 1);
            return parser.status_code;
        }
    }
    return -1;
}

/* Forward exactly one validated message. A single downstream connection
 * never carries a second request to the upstream. Only the Artha policy
 * layer sees the bounded query and opted-in JSON before redaction. */
int32_t replay_forward(int32_t client, int32_t upstream, uint8_t *path, size_t cap, int32_t *partial,
                       uint8_t *query, uint8_t *body, size_t capacity, uint64_t *length, int32_t *json) {
    AuroraHttpLimits limits = {2048, 16384, 64, 0, 1048576};
    AuroraHttpParser *p = aurora_http_new(&limits);
    if (!p) return -1;
    AuroraHttpMeta m = {0};
    int32_t result = -1;
    time_t start = time(NULL);
    while (time(NULL) - start < 10) {
        uint8_t buf[16384];
        ssize_t n = recv(client, buf, sizeof buf, 0);
        if (n <= 0) break;
        int32_t rc = aurora_http_feed(p, buf, (uint64_t)n, &m);
        if (rc < 0 || (rc == AURORA_HTTP_COMPLETE && m.consumed != (uint64_t)n)) break;
        if (send_bytes(upstream, buf, (size_t)n)) break;
        if (rc == AURORA_HTTP_INCOMPLETE) continue;
        uint64_t len = 0;
        const uint8_t *url = aurora_http_url_ptr(p, &len);
        if (!url || !m.method || !m.path.len || m.path.len >= cap || m.path.off + m.path.len > len) break;
        memcpy(path, url + m.path.off, m.path.len);
        path[m.path.len] = 0;
        if (m.query.len >= cap || m.query.off + m.query.len > len) break;
        if (m.query.len) memcpy(query, url + m.query.off, m.query.len);
        query[m.query.len] = 0;
        *partial = 0;
        int types = 0;
        const uint8_t *hdr = aurora_http_headers_buf_ptr(p, &len);
        for (uint32_t i = 0; i < m.header_count; ++i) {
            AuroraHttpSpan k, v;
            if (!aurora_http_get_header(p, i, &k, &v) || k.off + k.len > len) goto done;
            const char *name = (const char *)hdr + k.off;
            if (k.len == 12 && !strncasecmp(name, "content-type", 12)) {
                if (++types > 1 || v.off + v.len > len) goto done;
                const char *val = (const char *)hdr + v.off;
                *json = v.len >= 16 && !strncasecmp(val, "application/json", 16)
                    && (v.len == 16 || val[16] == ';');
                if (*json) continue;
            }
            if (!((k.len == 4 && !strncasecmp(name, "host", 4)) ||
                  (k.len == 14 && !strncasecmp(name, "content-length", 14)) ||
                  (k.len == 10 && !strncasecmp(name, "connection", 10)) ||
                  (k.len == 15 && !strncasecmp(name, "accept-encoding", 15)))) *partial = 1;
        }
        const uint8_t *payload = aurora_http_body_ptr(p, length);
        if (*json && *length && *length <= capacity && payload) memcpy(body, payload, (size_t)*length);
        result = (int32_t)m.method;
        break;
    }
done:
    aurora_http_free(p);
    return result;
}
