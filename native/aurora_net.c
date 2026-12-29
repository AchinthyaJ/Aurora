/* Aurora net: TCP, epoll and signal-fd primitives for the WEB server only (ADR-017 zero-port rule).
 * Kept out of aurora_sys.c so Aurora Fusion desktop binaries never link listener or accept APIs. */
#include "aurora_net.h"

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/signalfd.h>
#include <sys/socket.h>
#include <unistd.h>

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

int32_t aurora_shutdown_write(int32_t fd) {
    if (fd < 0) {
        return -EINVAL;
    }
    if (shutdown(fd, SHUT_WR) != 0) {
        return -errno;
    }
    return 0;
}
