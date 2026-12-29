#ifndef AURORA_NET_H
#define AURORA_NET_H

/* Web-server listener primitives (ADR-017 zero-port rule): implemented in aurora_net.c, never linked into
 * Aurora Fusion desktop binaries. */
#include <stddef.h>
#include <stdint.h>

#include "aurora_sys.h"

int32_t aurora_tcp_listen(const char *ip, uint16_t port, int32_t backlog, int32_t reuse_port);
int32_t aurora_tcp_listen_port(int32_t fd);
int32_t aurora_tcp_accept(int32_t listen_fd);
int32_t aurora_epoll_create(void);
int32_t aurora_epoll_ctl(int32_t epfd, int32_t op, int32_t fd, uint32_t events, uint64_t data);
int32_t aurora_epoll_wait(int32_t epfd, AuroraEpollEvent *events, int32_t max_events, int32_t timeout_ms);
int32_t aurora_signal_fd_create(void);
int32_t aurora_signal_fd_read(int32_t sfd);
int32_t aurora_shutdown_write(int32_t fd);

#endif /* AURORA_NET_H */
