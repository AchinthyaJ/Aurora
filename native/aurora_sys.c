#include "aurora_sys.h"

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <sys/epoll.h>
#include <sys/random.h>
#include <sys/sendfile.h>
#include <sys/signalfd.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

_Static_assert(sizeof(AuroraEpollEvent) == 16, "AuroraEpollEvent ABI mismatch");
_Static_assert(sizeof(AuroraFileStat) == 40, "AuroraFileStat ABI mismatch");

int64_t aurora_monotonic_ms(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
        return -1;
    }
    return (int64_t)ts.tv_sec * 1000LL + (int64_t)(ts.tv_nsec / 1000000L);
}

int32_t aurora_tcp_listen(const char *ip, uint16_t port, int32_t backlog, int32_t reuse_port) {
    if (!ip || backlog <= 0) {
        return -EINVAL;
    }

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    if (inet_pton(AF_INET, ip, &addr.sin_addr) != 1) {
        return -EINVAL;
    }

    int fd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0) {
        return -errno;
    }

    int one = 1;
    if (setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one)) != 0) {
        int err = errno;
        close(fd);
        return -err;
    }
    if (reuse_port) {
#ifdef SO_REUSEPORT
        if (setsockopt(fd, SOL_SOCKET, SO_REUSEPORT, &one, sizeof(one)) != 0) {
            int err = errno;
            close(fd);
            return -err;
        }
#else
        close(fd);
        return -ENOTSUP;
#endif
    }

    if (bind(fd, (const struct sockaddr *)&addr, sizeof(addr)) != 0) {
        int err = errno;
        close(fd);
        return -err;
    }
    if (listen(fd, backlog) != 0) {
        int err = errno;
        close(fd);
        return -err;
    }
    return fd;
}

int32_t aurora_tcp_listen_port(int32_t fd) {
    if (fd < 0) {
        return -EINVAL;
    }
    struct sockaddr_in addr;
    socklen_t len = sizeof(addr);
    memset(&addr, 0, sizeof(addr));
    if (getsockname(fd, (struct sockaddr *)&addr, &len) != 0) {
        return -errno;
    }
    return (int32_t)ntohs(addr.sin_port);
}

int32_t aurora_tcp_accept(int32_t listen_fd) {
    if (listen_fd < 0) {
        return -EINVAL;
    }
    int cfd = accept4(listen_fd, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
    if (cfd < 0) {
        return -errno;
    }
    int one = 1;
    (void)setsockopt(cfd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
    return cfd;
}

int32_t aurora_epoll_create(void) {
    int epfd = epoll_create1(EPOLL_CLOEXEC);
    if (epfd < 0) {
        return -errno;
    }
    return epfd;
}

int32_t aurora_epoll_ctl(int32_t epfd, int32_t op, int32_t fd, uint32_t events, uint64_t data) {
    if (epfd < 0 || fd < 0) {
        return -EINVAL;
    }
    struct epoll_event ev;
    memset(&ev, 0, sizeof(ev));
    ev.events = events;
    ev.data.u64 = data;
    if (epoll_ctl(epfd, op, fd, &ev) != 0) {
        return -errno;
    }
    return 0;
}

int32_t aurora_epoll_wait(int32_t epfd, AuroraEpollEvent *events, int32_t max_events, int32_t timeout_ms) {
    if (epfd < 0 || !events || max_events <= 0) {
        return -EINVAL;
    }
    if (max_events > 256) {
        max_events = 256;
    }
    struct epoll_event raw[256];
    int n = epoll_wait(epfd, raw, max_events, timeout_ms);
    if (n < 0) {
        return -errno;
    }
    for (int i = 0; i < n; i++) {
        events[i].data = raw[i].data.u64;
        events[i].events = raw[i].events;
        events[i]._pad = 0;
    }
    return n;
}

int32_t aurora_signal_fd_create(void) {
    sigset_t mask;
    sigemptyset(&mask);
    sigaddset(&mask, SIGINT);
    sigaddset(&mask, SIGTERM);
    /* Ignore SIGPIPE defensively in addition to MSG_NOSIGNAL. */
    (void)signal(SIGPIPE, SIG_IGN);
    if (sigprocmask(SIG_BLOCK, &mask, NULL) != 0) {
        return -errno;
    }
    int sfd = signalfd(-1, &mask, SFD_NONBLOCK | SFD_CLOEXEC);
    if (sfd < 0) {
        return -errno;
    }
    return sfd;
}

int32_t aurora_signal_fd_read(int32_t sfd) {
    if (sfd < 0) {
        return -EINVAL;
    }
    struct signalfd_siginfo info;
    ssize_t n = read(sfd, &info, sizeof(info));
    if (n < 0) {
        if (errno == EAGAIN || errno == EWOULDBLOCK) {
            return 0;
        }
        return -errno;
    }
    if ((size_t)n != sizeof(info)) {
        return -EIO;
    }
    return (int32_t)info.ssi_signo;
}

int64_t aurora_read(int32_t fd, uint8_t *buf, uint64_t len) {
    if (fd < 0 || (!buf && len > 0)) {
        return -EINVAL;
    }
    if (len == 0) {
        return 0;
    }
    if (len > (uint64_t)SSIZE_MAX) {
        len = (uint64_t)SSIZE_MAX;
    }
    ssize_t n = read(fd, buf, (size_t)len);
    if (n < 0) {
        return -errno;
    }
    return (int64_t)n;
}

int64_t aurora_write(int32_t fd, const uint8_t *buf, uint64_t len) {
    if (fd < 0 || (!buf && len > 0)) {
        return -EINVAL;
    }
    if (len == 0) {
        return 0;
    }
    if (len > (uint64_t)SSIZE_MAX) {
        len = (uint64_t)SSIZE_MAX;
    }
    ssize_t n = send(fd, buf, (size_t)len, MSG_NOSIGNAL);
    if (n < 0) {
        return -errno;
    }
    return (int64_t)n;
}

int32_t aurora_shutdown_write(int32_t fd) {
    if (fd < 0) {
        return -EINVAL;
    }
    if (shutdown(fd, SHUT_WR) != 0) {
        return -errno;
    }
    return 0;
}

int32_t aurora_close(int32_t fd) {
    if (fd < 0) {
        return 0;
    }
    if (close(fd) != 0) {
        return -errno;
    }
    return 0;
}

int32_t aurora_errno_is_again(int64_t rc) {
    return (rc == -EAGAIN || rc == -EWOULDBLOCK) ? 1 : 0;
}

int32_t aurora_errno_is_intr(int64_t rc) {
    return (rc == -EINTR) ? 1 : 0;
}

int32_t aurora_open_dir(const char *path) {
    if (!path || path[0] == '\0') {
        return -EINVAL;
    }
    int fd = open(path, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd >= 0) {
        return fd;
    }
    int first_errno = errno;
    if (path[0] == '/') {
        return -first_errno;
    }

    /* Fall back to "<exe-dir>/<exe-name>-assets/<path>", so a binary built
     * with `aurora build` keeps serving its static assets even when it is
     * launched with a working directory that does not contain `path`. */
    char exe[PATH_MAX];
    ssize_t n = readlink("/proc/self/exe", exe, sizeof(exe) - 1);
    if (n <= 0) {
        return -first_errno;
    }
    exe[n] = '\0';

    char *slash = strrchr(exe, '/');
    if (!slash) {
        return -first_errno;
    }
    *slash = '\0';
    const char *exe_name = slash + 1;

    char fallback[PATH_MAX];
    int written = snprintf(fallback, sizeof(fallback), "%s/%s-assets/%s", exe, exe_name, path);
    if (written < 0 || (size_t)written >= sizeof(fallback)) {
        return -first_errno;
    }

    fd = open(fallback, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0) {
        return -first_errno;
    }
    return fd;
}

static int32_t validate_rel_path(const uint8_t *rel_path, uint64_t rel_len) {
    if (!rel_path || rel_len == 0 || rel_len > 4096) {
        return AURORA_OPEN_INVALID_PATH;
    }
    if (rel_path[0] == '/' || rel_path[rel_len - 1] == '/') {
        return AURORA_OPEN_INVALID_PATH;
    }
    for (uint64_t i = 0; i < rel_len; i++) {
        uint8_t c = rel_path[i];
        if (c == 0 || c == '\\' || c < 0x20 || c == 0x7f) {
            return AURORA_OPEN_INVALID_PATH;
        }
    }
    return 0;
}

/* Walks relative path strictly inside root_fd with O_NOFOLLOW on every component.
 * Never escapes root_fd via intermediate symlinks or .. segments. */
static int32_t open_confined_impl(int32_t root_fd, const uint8_t *rel_path, uint64_t rel_len,
                                  int32_t allow_dotfiles, int32_t want_dir,
                                  AuroraFileStat *out_stat) {
    if (root_fd < 0) {
        return AURORA_OPEN_IO_ERROR;
    }
    int32_t v = validate_rel_path(rel_path, rel_len);
    if (v != 0) {
        return v;
    }

    int cur_fd = -1;
    uint64_t pos = 0;
    while (pos < rel_len) {
        uint64_t end = pos;
        while (end < rel_len && rel_path[end] != '/') {
            end++;
        }
        uint64_t seg_len = end - pos;
        if (seg_len == 0 || seg_len > NAME_MAX) {
            if (cur_fd >= 0) close(cur_fd);
            return AURORA_OPEN_INVALID_PATH;
        }
        if (seg_len == 1 && rel_path[pos] == '.') {
            if (cur_fd >= 0) close(cur_fd);
            return AURORA_OPEN_INVALID_PATH;
        }
        if (seg_len == 2 && rel_path[pos] == '.' && rel_path[pos + 1] == '.') {
            if (cur_fd >= 0) close(cur_fd);
            return AURORA_OPEN_FORBIDDEN;
        }
        if (!allow_dotfiles && rel_path[pos] == '.') {
            if (cur_fd >= 0) close(cur_fd);
            return AURORA_OPEN_FORBIDDEN;
        }

        char seg[NAME_MAX + 1];
        memcpy(seg, rel_path + pos, (size_t)seg_len);
        seg[seg_len] = '\0';

        int parent_fd = (cur_fd >= 0) ? cur_fd : root_fd;
        int is_last = (end == rel_len);

        int flags;
        if (!is_last || want_dir) {
            flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC;
        } else {
            flags = O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK;
        }

        int next_fd = openat(parent_fd, seg, flags);
        if (cur_fd >= 0) {
            close(cur_fd);
            cur_fd = -1;
        }
        if (next_fd < 0) {
            int err = errno;
            if (err == ELOOP) return AURORA_OPEN_FORBIDDEN;
            if (err == ENOENT) return AURORA_OPEN_NOT_FOUND;
            if (err == ENOTDIR) {
                /* Linux returns ENOTDIR (or ELOOP) for symlinks opened with O_DIRECTORY|O_NOFOLLOW. */
                struct stat lst;
                if (fstatat(parent_fd, seg, &lst, AT_SYMLINK_NOFOLLOW) == 0 && S_ISLNK(lst.st_mode)) {
                    return AURORA_OPEN_FORBIDDEN;
                }
                return AURORA_OPEN_NOT_FOUND;
            }
            if (err == EISDIR) return AURORA_OPEN_NOT_FILE;
            if (err == EACCES || err == EPERM) return AURORA_OPEN_FORBIDDEN;
            return AURORA_OPEN_IO_ERROR;
        }

        if (is_last) {
            struct stat st;
            if (fstat(next_fd, &st) != 0) {
                close(next_fd);
                return AURORA_OPEN_IO_ERROR;
            }
            if (want_dir) {
                close(next_fd);
                return S_ISDIR(st.st_mode) ? 1 : 0;
            }
            if (!S_ISREG(st.st_mode)) {
                close(next_fd);
                return AURORA_OPEN_NOT_FILE;
            }
            if (out_stat) {
                out_stat->size = (st.st_size >= 0) ? (uint64_t)st.st_size : 0;
                out_stat->mtime_sec = (int64_t)st.st_mtim.tv_sec;
                out_stat->mtime_nsec = (int64_t)st.st_mtim.tv_nsec;
                out_stat->inode = (uint64_t)st.st_ino;
                out_stat->dev = (uint64_t)st.st_dev;
            }
            return next_fd;
        }

        cur_fd = next_fd;
        pos = end + 1;
    }

    if (cur_fd >= 0) close(cur_fd);
    return AURORA_OPEN_INVALID_PATH;
}

int32_t aurora_open_confined(int32_t root_fd, const uint8_t *rel_path, uint64_t rel_len,
                             int32_t allow_dotfiles, AuroraFileStat *out_stat) {
    return open_confined_impl(root_fd, rel_path, rel_len, allow_dotfiles, 0, out_stat);
}

int32_t aurora_stat_is_dir_confined(int32_t root_fd, const uint8_t *rel_path, uint64_t rel_len,
                                    int32_t allow_dotfiles) {
    int32_t rc = open_confined_impl(root_fd, rel_path, rel_len, allow_dotfiles, 1, NULL);
    return (rc == 1) ? 1 : 0;
}

int64_t aurora_sendfile(int32_t out_fd, int32_t in_fd, uint64_t offset, uint64_t count) {
    if (out_fd < 0 || in_fd < 0) {
        return -EINVAL;
    }
    if (count == 0) {
        return 0;
    }
    if (count > 0x7ffff000ULL) {
        count = 0x7ffff000ULL;
    }
    off_t off = (off_t)offset;
    ssize_t n;
    do {
        n = sendfile(out_fd, in_fd, &off, (size_t)count);
    } while (n < 0 && errno == EINTR);
    if (n < 0) {
        return -errno;
    }
    return (int64_t)n;
}

uint64_t aurora_copy_bytes(uint8_t *dst, const uint8_t *src, uint64_t n) {
    if (!dst || !src || n == 0) {
        return 0;
    }
    memcpy(dst, src, (size_t)n);
    return n;
}

static uint8_t ascii_lower(uint8_t c) {
    return (c >= 'A' && c <= 'Z') ? (uint8_t)(c + ('a' - 'A')) : c;
}

int32_t aurora_eq_ascii_ci(const uint8_t *a, const uint8_t *b, uint64_t n) {
    if (n == 0) return 1;
    if (!a || !b) return 0;
    for (uint64_t i = 0; i < n; i++) {
        if (ascii_lower(a[i]) != ascii_lower(b[i])) {
            return 0;
        }
    }
    return 1;
}

int32_t aurora_write_stderr(const uint8_t *buf, uint64_t len) {
    if (!buf || len == 0) return 0;
    ssize_t n = write(STDERR_FILENO, buf, (size_t)len);
    if (n < 0) return -errno;
    return (int32_t)n;
}

int32_t aurora_getenv_bytes(const char *name, uint8_t *out, uint64_t cap) {
    if (!name || !out || cap == 0) return 0;
    const char *val = getenv(name);
    if (!val || val[0] == '\0') return 0;
    size_t n = strlen(val);
    if (n > cap) {
        return -ERANGE;
    }
    memcpy(out, val, n);
    return (int32_t)n;
}

int32_t aurora_csprng_bytes(uint8_t *out, uint64_t len) {
    if (!out && len > 0) return -EINVAL;
    if (len == 0) return 0;
    uint64_t off = 0;
    while (off < len) {
        size_t chunk = (size_t)(len - off);
        ssize_t n = getrandom(out + off, chunk, 0);
        if (n < 0) {
            if (errno == EINTR) continue;
            return -errno;
        }
        if (n == 0) return -EIO;
        off += (uint64_t)n;
    }
    return 0;
}

int32_t aurora_ct_eq(const uint8_t *a, const uint8_t *b, uint64_t len) {
    if (len == 0) return 1;
    if (!a || !b) return 0;
    volatile uint8_t diff = 0;
    for (uint64_t i = 0; i < len; i++) {
        diff = (uint8_t)(diff | (uint8_t)(a[i] ^ b[i]));
    }
    return diff == 0 ? 1 : 0;
}
