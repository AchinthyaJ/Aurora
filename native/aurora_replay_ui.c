/* Aurora Replay Phase 3 native recording core (ADR-020). See aurora_replay_ui.h. */
#include "aurora_replay_ui.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/resource.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define EVENT_KIND_MAX 32u
#define EVENT_DETAIL_MAX 200u
#define EVENT_LINE_MAX 512u
#define SESSION_FILE "events.jsonl"

static double now_ms(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
        return 0.0;
    }
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec / 1000000.0;
}

static int valid_kind(const char *s) {
    size_t n = 0;
    if (!s) return 0;
    for (; s[n]; n++) {
        char c = s[n];
        if (!((c >= 'a' && c <= 'z') || c == '_')) return 0;
    }
    return n >= 1 && n <= EVENT_KIND_MAX;
}

static int valid_status(const char *s) {
    static const char *const ok[] = {"STARTED", "COMPLETED", "FAILED", "TIMED_OUT", "INTERRUPTED", "UNKNOWN"};
    for (size_t i = 0; i < sizeof(ok) / sizeof(ok[0]); i++) {
        if (s && strcmp(s, ok[i]) == 0) return 1;
    }
    return 0;
}

/* Keeps printable ASCII, drops quotes, backslashes and control bytes, so the line is valid JSON. */
static void sanitise_detail(const char *in, char *out, size_t cap) {
    size_t o = 0;
    for (size_t i = 0; in && in[i] && o + 1 < cap && i < EVENT_DETAIL_MAX; i++) {
        unsigned char c = (unsigned char)in[i];
        if (c < 0x20 || c > 0x7e || c == '"' || c == '\\') {
            c = ' ';
        }
        out[o++] = (char)c;
    }
    out[o] = '\0';
}

static int safe_root(const char *root) {
    struct stat st;
    if (!root || root[0] != '/') return 0;
    if (lstat(root, &st) != 0 || !S_ISDIR(st.st_mode)) return 0;
    if (st.st_uid != getuid()) return 0;
    return (st.st_mode & 077) == 0;   /* owner-only */
}

int32_t aurora_replay_match(const AuroraReplayConfig *cfg, uint32_t keyval, uint32_t state, int32_t *action) {
    if (!cfg || !action) return AURORA_REPLAY_ERR_INVALID_ARG;
    *action = AURORA_REPLAY_ACTION_NONE;
    if (!cfg->enabled) return AURORA_REPLAY_OK;
    uint32_t held = state & cfg->relevant_mods;
    if (keyval == cfg->debug_keyval && held == cfg->debug_mods) {
        *action = AURORA_REPLAY_ACTION_TOGGLE;
    } else if (!cfg->disable_shots && keyval == cfg->shot_keyval && held == cfg->shot_mods) {
        *action = AURORA_REPLAY_ACTION_SHOT;
    }
    return AURORA_REPLAY_OK;
}

int32_t aurora_replay_session_open(const AuroraReplayConfig *cfg, AuroraReplaySession *s) {
    if (!cfg || !s || !cfg->enabled) return AURORA_REPLAY_ERR_INVALID_ARG;
    if (s->recording) return AURORA_REPLAY_ERR_INVALID_ARG;
    if (!safe_root(cfg->session_root)) return AURORA_REPLAY_ERR_REFUSED;

    char tmpl[512];
    int n = snprintf(tmpl, sizeof(tmpl), "%s/aurora-rec-XXXXXX", cfg->session_root);
    if (n <= 0 || (size_t)n >= sizeof(tmpl)) return AURORA_REPLAY_ERR_LIMIT;
    if (!mkdtemp(tmpl)) return AURORA_REPLAY_ERR_IO;          /* mkdtemp creates the directory 0700 */

    char events_path[600];
    snprintf(events_path, sizeof(events_path), "%s/%s", tmpl, SESSION_FILE);
    int fd = open(events_path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    if (fd < 0) {
        rmdir(tmpl);
        return AURORA_REPLAY_ERR_IO;
    }
    close(fd);

    memset(s, 0, sizeof(*s));
    strncpy(s->dir, tmpl, sizeof(s->dir) - 1);
    s->recording = 1;
    s->started_ms = now_ms();
    return AURORA_REPLAY_OK;
}

static int read_proc_status_kib(const char *key, long *out_val) {
    int fd = open("/proc/self/status", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    char buf[4096];
    size_t got = 0;
    while (got + 1 < sizeof(buf)) {
        ssize_t r = read(fd, buf + got, sizeof(buf) - 1 - got);
        if (r < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (r == 0) break;
        got += (size_t)r;
    }
    close(fd);
    buf[got] = '\0';
    size_t klen = strlen(key);
    char *p = buf;
    while (*p) {
        if (strncmp(p, key, klen) == 0 && p[klen] == ':') {
            char *v = p + klen + 1;
            while (*v == ' ' || *v == '\t') v++;
            char *end = NULL;
            long val = strtol(v, &end, 10);
            if (end != v && val >= 0) {
                *out_val = val;
                return 0;
            }
            return -1;
        }
        while (*p && *p != '\n') p++;
        if (*p == '\n') p++;
    }
    return -1;
}

/* Counts open descriptors without reading symlink targets. */
static long count_open_fds(void) {
    DIR *d = opendir("/proc/self/fd");
    if (!d) return -1;
    long count = 0;
    struct dirent *e;
    while ((e = readdir(d)) != NULL) {
        if (strcmp(e->d_name, ".") == 0 || strcmp(e->d_name, "..") == 0) continue;
        count++;
    }
    closedir(d);
    return count > 0 ? count - 1 : 0; /* exclude the opendir descriptor */
}

/* Process-only counters. No global process names or window information. */
void aurora_replay_sample(AuroraReplaySession *s) {
    if (!s || !s->recording || s->samples >= 3600u) return;
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru)) return;
    long user_ms = ru.ru_utime.tv_sec * 1000L + ru.ru_utime.tv_usec / 1000L;
    long sys_ms = ru.ru_stime.tv_sec * 1000L + ru.ru_stime.tv_usec / 1000L;
    long cpu_ms = user_ms + sys_ms;
    long rss_kib = -1, vsize_kib = -1, threads = -1;
    (void)read_proc_status_kib("VmRSS", &rss_kib);
    (void)read_proc_status_kib("VmSize", &vsize_kib);
    (void)read_proc_status_kib("Threads", &threads);
    long fds = count_open_fds();
    char path[600], sample[448];
    snprintf(path, sizeof path, "%s/resources.jsonl", s->dir);
    int n = snprintf(sample, sizeof sample,
                     "{\"t_ms\":%ld,\"cpu_ms\":%ld,\"peak_rss_kib\":%ld,"
                     "\"user_cpu_ms\":%ld,\"sys_cpu_ms\":%ld,"
                     "\"minor_faults\":%ld,\"major_faults\":%ld,"
                     "\"vol_ctx_switches\":%ld,\"invol_ctx_switches\":%ld",
                     (long)(now_ms() - s->started_ms), cpu_ms, ru.ru_maxrss,
                     user_ms, sys_ms,
                     ru.ru_minflt, ru.ru_majflt,
                     ru.ru_nvcsw, ru.ru_nivcsw);
    if (n <= 0 || (size_t)n >= sizeof sample) return;
    size_t pos = (size_t)n;
    if (rss_kib >= 0 && pos < sizeof sample) {
        int a = snprintf(sample + pos, sizeof sample - pos, ",\"rss_kib\":%ld", rss_kib);
        if (a > 0 && pos + (size_t)a < sizeof sample) pos += (size_t)a;
    }
    if (vsize_kib >= 0 && pos < sizeof sample) {
        int a = snprintf(sample + pos, sizeof sample - pos, ",\"vsize_kib\":%ld", vsize_kib);
        if (a > 0 && pos + (size_t)a < sizeof sample) pos += (size_t)a;
    }
    if (threads >= 0 && pos < sizeof sample) {
        int a = snprintf(sample + pos, sizeof sample - pos, ",\"threads\":%ld", threads);
        if (a > 0 && pos + (size_t)a < sizeof sample) pos += (size_t)a;
    }
    if (fds >= 0 && pos < sizeof sample) {
        int a = snprintf(sample + pos, sizeof sample - pos, ",\"fds\":%ld", fds);
        if (a > 0 && pos + (size_t)a < sizeof sample) pos += (size_t)a;
    }
    if (pos + 2 >= sizeof sample) return;
    sample[pos++] = '}';
    sample[pos++] = '\n';
    int fd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd >= 0) {
        if (write(fd, sample, pos) == (ssize_t)pos) s->samples++;
        close(fd);
    }
}

int32_t aurora_replay_event(AuroraReplaySession *s, const char *kind, const char *status, const char *detail) {
    if (!s || s->dir[0] == '\0' || !valid_kind(kind) || !valid_status(status)) return AURORA_REPLAY_ERR_INVALID_ARG;
    if (s->events >= AURORA_REPLAY_MAX_EVENTS) {
        s->dropped_events++;
        return AURORA_REPLAY_ERR_LIMIT;
    }
    char safe[EVENT_DETAIL_MAX + 1];
    sanitise_detail(detail, safe, sizeof(safe));
    double t = (now_ms() - s->started_ms) / 1000.0;
    if (t < 0.0) t = 0.0;

    char line[EVENT_LINE_MAX];
    int n = snprintf(line, sizeof(line),
                     "{\"id\":\"ev-%06u\",\"t_s\":%.3f,\"kind\":\"%s\",\"status\":\"%s\",\"detail\":\"%s\",\"confirmed\":true}\n",
                     s->events + 1, t, kind, status, safe);
    if (n <= 0 || (size_t)n >= sizeof(line)) return AURORA_REPLAY_ERR_LIMIT;

    char path[600];
    snprintf(path, sizeof(path), "%s/%s", s->dir, SESSION_FILE);
    int fd = open(path, O_WRONLY | O_APPEND | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return AURORA_REPLAY_ERR_IO;
    ssize_t w = write(fd, line, (size_t)n);
    close(fd);
    if (w != n) return AURORA_REPLAY_ERR_IO;
    s->events++;
    return AURORA_REPLAY_OK;
}

/* Runs the sanitiser: PNG on stdin, masked PNG on stdout. Returns 0 and fills out on success. */
static int run_sanitiser(const AuroraReplayConfig *cfg, const uint8_t *png, size_t len,
                         uint8_t **out, size_t *out_len) {
    int in_p[2], out_p[2];
    if (pipe(in_p) != 0) return -1;
    if (pipe(out_p) != 0) {
        close(in_p[0]);
        close(in_p[1]);
        return -1;
    }
    struct sigaction ign, old_pipe;
    memset(&ign, 0, sizeof(ign));
    ign.sa_handler = SIG_IGN;
    sigaction(SIGPIPE, &ign, &old_pipe);   /* a helper that exits early must not kill the window */

    pid_t pid = fork();
    if (pid < 0) {
        sigaction(SIGPIPE, &old_pipe, NULL);
        close(in_p[0]); close(in_p[1]); close(out_p[0]); close(out_p[1]);
        return -1;
    }
    if (pid == 0) {
        dup2(in_p[0], STDIN_FILENO);
        dup2(out_p[1], STDOUT_FILENO);
        /* stderr is inherited: the helper prints only short refusal reasons, never image bytes. */
        close(in_p[0]); close(in_p[1]); close(out_p[0]); close(out_p[1]);
        if (cfg->helper_python && cfg->helper_python[0] != '\0') {
            execl(cfg->helper_python, cfg->helper_python, "-I", cfg->helper_script,
                  "mask", "--regions", cfg->regions_json, (char *)NULL);
        } else {
            execl(cfg->helper_script, cfg->helper_script,
                  "mask", "--regions", cfg->regions_json, (char *)NULL);
        }
        _exit(127);
    }
    close(in_p[0]);
    close(out_p[1]);

    size_t off = 0;
    int write_ok = 1;
    while (off < len) {
        ssize_t w = write(in_p[1], png + off, len - off);
        if (w < 0) {
            if (errno == EINTR) continue;
            write_ok = 0;
            break;
        }
        off += (size_t)w;
    }
    close(in_p[1]);

    uint8_t *buf = malloc(AURORA_REPLAY_MAX_HELPER_OUT);
    size_t got = 0;
    int read_ok = buf != NULL;
    while (read_ok && got < AURORA_REPLAY_MAX_HELPER_OUT) {
        ssize_t r = read(out_p[0], buf + got, AURORA_REPLAY_MAX_HELPER_OUT - got);
        if (r < 0) {
            if (errno == EINTR) continue;
            read_ok = 0;
            break;
        }
        if (r == 0) break;
        got += (size_t)r;
    }
    close(out_p[0]);

    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {
    }
    sigaction(SIGPIPE, &old_pipe, NULL);

    int ok = write_ok && read_ok && WIFEXITED(status) && WEXITSTATUS(status) == 0
             && got > 0 && got < AURORA_REPLAY_MAX_HELPER_OUT;
    if (!ok) {
        free(buf);
        return -1;
    }
    *out = buf;
    *out_len = got;
    return 0;
}

/* Writes the user's note (optional) as description.txt in the session directory, 0600, owner-only. The note is
 * cleaned here (control characters except newline and tab are dropped) and cut to MAX_NOTE_BYTES at a character
 * boundary. Pass NULL or "" to write nothing. The export helper validates it again. */
#define MAX_NOTE_BYTES 4000u
int32_t aurora_replay_write_note(AuroraReplaySession *s, const char *text) {
    if (!s || s->dir[0] == '\0') return AURORA_REPLAY_ERR_INVALID_ARG;
    if (!text || text[0] == '\0') return AURORA_REPLAY_OK;
    char clean[MAX_NOTE_BYTES + 1];
    size_t o = 0;
    for (size_t i = 0; text[i] && o < MAX_NOTE_BYTES; i++) {
        unsigned char c = (unsigned char)text[i];
        if (c < 0x20 && c != '\n' && c != '\t') continue;
        if (c == 0x7f) continue;
        clean[o++] = (char)c;
    }
    /* Do not end inside a multi-byte UTF-8 sequence: find the last lead byte and drop it if incomplete. */
    size_t lead = o;
    size_t back = 0;
    while (lead > 0 && back < 4) {
        lead--;
        back++;
        if (((unsigned char)clean[lead] & 0xC0) != 0x80) break;   /* not a continuation byte: a lead or ASCII */
    }
    if (o > 0) {
        unsigned char lb = (unsigned char)clean[lead];
        size_t need = (lb & 0x80) == 0 ? 1 : (lb & 0xE0) == 0xC0 ? 2 : (lb & 0xF0) == 0xE0 ? 3 : (lb & 0xF8) == 0xF0 ? 4 : 1;
        if (lead + need > o) o = lead;   /* incomplete final character: drop it */
    }
    if (o == 0) return AURORA_REPLAY_OK;
    char path[600];
    snprintf(path, sizeof(path), "%s/description.txt", s->dir);
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd < 0) return AURORA_REPLAY_ERR_IO;
    ssize_t w = write(fd, clean, o);
    close(fd);
    return w == (ssize_t)o ? AURORA_REPLAY_OK : AURORA_REPLAY_ERR_IO;
}

/* Writes allowlisted runtime metadata JSON as session_meta.json (0600, owner-only, bounded to 8192 bytes). */
#define MAX_META_BYTES 8192u
int32_t aurora_replay_write_meta(AuroraReplaySession *s, const char *json) {
    if (!s || s->dir[0] == '\0' || !json) return AURORA_REPLAY_ERR_INVALID_ARG;
    size_t len = strlen(json);
    if (len == 0 || len > MAX_META_BYTES) return AURORA_REPLAY_ERR_LIMIT;
    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)json[i];
        if ((c < 0x20 && c != '\n' && c != '\t') || c == 0x7f) return AURORA_REPLAY_ERR_INVALID_ARG;
    }
    char path[600];
    snprintf(path, sizeof(path), "%s/session_meta.json", s->dir);
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd < 0) return AURORA_REPLAY_ERR_IO;
    size_t off = 0;
    int ok = 1;
    while (off < len) {
        ssize_t w = write(fd, json + off, len - off);
        if (w < 0) {
            if (errno == EINTR) continue;
            ok = 0;
            break;
        }
        off += (size_t)w;
    }
    close(fd);
    if (!ok) {
        unlink(path);
        return AURORA_REPLAY_ERR_IO;
    }
    return AURORA_REPLAY_OK;
}

/* Thread-safe part of a capture: runs the sanitiser only and touches no session state. The host may run it on a
 * worker thread so the window keeps responding. On success *out owns the cleaned PNG (free with free()). */
int32_t aurora_replay_sanitise(const AuroraReplayConfig *cfg, const uint8_t *png, size_t len,
                               uint8_t **out, size_t *out_len) {
    if (!cfg || !png || len == 0 || !out || !out_len) return AURORA_REPLAY_ERR_INVALID_ARG;
    if (len > AURORA_REPLAY_MAX_PNG_BYTES) return AURORA_REPLAY_ERR_LIMIT;
    if (run_sanitiser(cfg, png, len, out, out_len) != 0) return AURORA_REPLAY_ERR_REFUSED;
    return AURORA_REPLAY_OK;
}

/* Main-thread part: stores an already-sanitised PNG as shot-NNN.png (0600) and updates the session counts. */
int32_t aurora_replay_commit_shot(AuroraReplaySession *s, const uint8_t *clean, size_t clean_len) {
    if (!s || s->dir[0] == '\0' || !clean || clean_len == 0) return AURORA_REPLAY_ERR_INVALID_ARG;
    if (s->shots >= AURORA_REPLAY_MAX_SHOTS) {
        s->refused_shots++;
        return AURORA_REPLAY_ERR_LIMIT;
    }
    char name[600];
    snprintf(name, sizeof(name), "%s/shot-%03u.png", s->dir, s->shots + 1);
    int fd = open(name, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd < 0) return AURORA_REPLAY_ERR_IO;
    size_t off = 0;
    int ok = 1;
    while (off < clean_len) {
        ssize_t w = write(fd, clean + off, clean_len - off);
        if (w < 0) {
            if (errno == EINTR) continue;
            ok = 0;
            break;
        }
        off += (size_t)w;
    }
    if (ok) ok = fsync(fd) == 0;
    close(fd);
    if (!ok) {
        unlink(name);
        return AURORA_REPLAY_ERR_IO;
    }
    s->shots++;
    return AURORA_REPLAY_OK;
}

int32_t aurora_replay_store_shot(const AuroraReplayConfig *cfg, AuroraReplaySession *s,
                                 const uint8_t *png, size_t len) {
    if (!cfg || !s || !s->recording || !png || len == 0) return AURORA_REPLAY_ERR_INVALID_ARG;
    if (s->shots >= AURORA_REPLAY_MAX_SHOTS) {
        s->refused_shots++;
        return AURORA_REPLAY_ERR_LIMIT;
    }
    uint8_t *clean = NULL;
    size_t clean_len = 0;
    int32_t rc = aurora_replay_sanitise(cfg, png, len, &clean, &clean_len);
    if (rc != AURORA_REPLAY_OK) {
        s->refused_shots++;
        return rc;   /* nothing is stored when the sanitiser refuses */
    }
    rc = aurora_replay_commit_shot(s, clean, clean_len);
    free(clean);
    return rc;
}

/* Thread-safe export: takes plain values, not the session, so it can run on a worker thread. */
int32_t aurora_replay_export_run(const AuroraReplayConfig *cfg, const char *dir, uint32_t dropped, uint32_t refused,
                                 int include_shots, char *out, size_t cap) {
    if (!cfg || !dir || dir[0] != '/' || !out || cap < 2 || !cfg->export_script) return AURORA_REPLAY_ERR_INVALID_ARG;
    char dropped_s[16], refused_s[16];
    snprintf(dropped_s, sizeof(dropped_s), "%u", dropped);
    snprintf(refused_s, sizeof(refused_s), "%u", refused);

    int out_p[2];
    if (pipe(out_p) != 0) return AURORA_REPLAY_ERR_IO;
    pid_t pid = fork();
    if (pid < 0) {
        close(out_p[0]);
        close(out_p[1]);
        return AURORA_REPLAY_ERR_IO;
    }
    if (pid == 0) {
        int devnull = open("/dev/null", O_RDONLY);
        if (devnull >= 0) dup2(devnull, STDIN_FILENO);
        dup2(out_p[1], STDOUT_FILENO);
        close(out_p[0]);
        close(out_p[1]);
        if (cfg->helper_python && cfg->helper_python[0] != '\0') {
            execl(cfg->helper_python, cfg->helper_python, "-I", cfg->export_script,
                  "export", "--session", dir, "--dropped", dropped_s, "--refused", refused_s,
                  "--screenshots", include_shots ? "yes" : "no", (char *)NULL);
        } else {
            execl(cfg->export_script, cfg->export_script,
                  "export", "--session", dir, "--dropped", dropped_s, "--refused", refused_s,
                  "--screenshots", include_shots ? "yes" : "no", (char *)NULL);
        }
        _exit(127);
    }
    close(out_p[1]);
    size_t got = 0;
    int overflow = 0;
    for (;;) {
        if (got + 1 >= cap) {
            overflow = 1;
            break;
        }
        ssize_t r = read(out_p[0], out + got, cap - got - 1);
        if (r < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (r == 0) break;
        got += (size_t)r;
    }
    close(out_p[0]);
    if (overflow) {
        kill(pid, SIGKILL);
    }
    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {
    }
    out[got] = '\0';
    while (got > 0 && (out[got - 1] == '\n' || out[got - 1] == '\r')) out[--got] = '\0';
    if (overflow || !WIFEXITED(status) || WEXITSTATUS(status) != 0 || got == 0) return AURORA_REPLAY_ERR_REFUSED;
    /* The export must be inside the session directory, under its own name. */
    size_t dlen = strlen(dir);
    if (strncmp(out, dir, dlen) != 0 || out[dlen] != '/' || strcmp(out + dlen + 1, "report.aurbug") != 0) {
        return AURORA_REPLAY_ERR_REFUSED;
    }
    return AURORA_REPLAY_OK;
}

int32_t aurora_replay_export(const AuroraReplayConfig *cfg, AuroraReplaySession *s, int include_shots,
                             char *out, size_t cap) {
    if (!s || s->dir[0] == '\0' || s->recording) return AURORA_REPLAY_ERR_INVALID_ARG;   /* export only after stop */
    return aurora_replay_export_run(cfg, s->dir, s->dropped_events, s->refused_shots, include_shots, out, cap);
}

/* Runs replay_send (native helper when helper_python is NULL, or Python script when set).
 * Refused unless auto_send is on and the URL was validated. */
int32_t aurora_replay_send_run(const AuroraReplayConfig *cfg, const char *bundle_path) {
    if (!cfg || !cfg->auto_send || !cfg->report_url || !cfg->send_script || !bundle_path ||
        bundle_path[0] != '/') {
        return AURORA_REPLAY_ERR_INVALID_ARG;
    }
    pid_t pid = fork();
    if (pid < 0) return AURORA_REPLAY_ERR_IO;
    if (pid == 0) {
        int devnull = open("/dev/null", O_RDWR);
        if (devnull >= 0) {
            dup2(devnull, STDIN_FILENO);
            dup2(devnull, STDOUT_FILENO);
        }
        if (cfg->helper_python && cfg->helper_python[0] != '\0') {
            execl(cfg->helper_python, cfg->helper_python, "-I", cfg->send_script,
                  "send", "--bundle", bundle_path, "--url", cfg->report_url, (char *)NULL);
        } else {
            execl(cfg->send_script, cfg->send_script,
                  "send", "--bundle", bundle_path, "--url", cfg->report_url, (char *)NULL);
        }
        _exit(127);
    }
    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {
    }
    return WIFEXITED(status) && WEXITSTATUS(status) == 0 ? AURORA_REPLAY_OK : AURORA_REPLAY_ERR_REFUSED;
}

void aurora_replay_session_stop(AuroraReplaySession *s) {
    if (s) s->recording = 0;
}

int32_t aurora_replay_session_delete(AuroraReplaySession *s) {
    if (!s || s->dir[0] == '\0') return AURORA_REPLAY_OK;
    s->recording = 0;
    DIR *d = opendir(s->dir);
    if (d) {
        struct dirent *e;
        while ((e = readdir(d)) != NULL) {
            if (strcmp(e->d_name, ".") == 0 || strcmp(e->d_name, "..") == 0) continue;
            char p[700];
            snprintf(p, sizeof(p), "%s/%s", s->dir, e->d_name);
            struct stat st;
            if (lstat(p, &st) == 0 && S_ISREG(st.st_mode)) {
                unlink(p);   /* only regular files are ever created in a session */
            }
        }
        closedir(d);
    }
    int rc = rmdir(s->dir) == 0 ? AURORA_REPLAY_OK : AURORA_REPLAY_ERR_IO;
    s->dir[0] = '\0';
    s->events = 0;
    s->shots = 0;
    return rc;
}
