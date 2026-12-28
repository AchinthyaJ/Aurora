#ifndef AURORA_SYS_H
#define AURORA_SYS_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint64_t data;
    uint32_t events;
    uint32_t _pad;
} AuroraEpollEvent;

typedef struct {
    uint64_t size;
    int64_t mtime_sec;
    int64_t mtime_nsec;
    uint64_t inode;
    uint64_t dev;
} AuroraFileStat;

/* Epoll event & op constants matching Linux x86_64 headers. */
#define AURORA_EPOLL_CTL_ADD 1
#define AURORA_EPOLL_CTL_DEL 2
#define AURORA_EPOLL_CTL_MOD 3

#define AURORA_EPOLLIN   0x001u
#define AURORA_EPOLLOUT  0x004u
#define AURORA_EPOLLERR  0x008u
#define AURORA_EPOLLHUP  0x010u
#define AURORA_EPOLLRDHUP 0x2000u

/* Confined static-open result codes (negative values are errors). */
#define AURORA_OPEN_INVALID_PATH -1001
#define AURORA_OPEN_FORBIDDEN    -1002
#define AURORA_OPEN_NOT_FOUND    -1003
#define AURORA_OPEN_NOT_FILE     -1004
#define AURORA_OPEN_IO_ERROR     -1005

int64_t aurora_monotonic_ms(void);

int32_t aurora_tcp_listen(const char *ip, uint16_t port, int32_t backlog, int32_t reuse_port);
int32_t aurora_tcp_listen_port(int32_t fd);
int32_t aurora_tcp_accept(int32_t listen_fd);

int32_t aurora_epoll_create(void);
int32_t aurora_epoll_ctl(int32_t epfd, int32_t op, int32_t fd, uint32_t events, uint64_t data);
int32_t aurora_epoll_wait(int32_t epfd, AuroraEpollEvent *events, int32_t max_events, int32_t timeout_ms);

int32_t aurora_signal_fd_create(void);
int32_t aurora_signal_fd_read(int32_t sfd);

int64_t aurora_read(int32_t fd, uint8_t *buf, uint64_t len);
int64_t aurora_write(int32_t fd, const uint8_t *buf, uint64_t len);
int32_t aurora_shutdown_write(int32_t fd);
int32_t aurora_close(int32_t fd);

int32_t aurora_errno_is_again(int64_t rc);
int32_t aurora_errno_is_intr(int64_t rc);

int32_t aurora_open_dir(const char *path);
int32_t aurora_open_confined(int32_t root_fd, const uint8_t *rel_path, uint64_t rel_len,
                             int32_t allow_dotfiles, AuroraFileStat *out_stat);
int32_t aurora_stat_is_dir_confined(int32_t root_fd, const uint8_t *rel_path, uint64_t rel_len,
                                    int32_t allow_dotfiles);
int64_t aurora_sendfile(int32_t out_fd, int32_t in_fd, uint64_t offset, uint64_t count);

uint64_t aurora_copy_bytes(uint8_t *dst, const uint8_t *src, uint64_t n);
int32_t aurora_eq_ascii_ci(const uint8_t *a, const uint8_t *b, uint64_t n);
int32_t aurora_write_stderr(const uint8_t *buf, uint64_t len);
int32_t aurora_getenv_bytes(const char *name, uint8_t *out, uint64_t cap);

/* OS CSPRNG bytes via getrandom(2). Returns 0 on success, negative errno on error. */
int32_t aurora_csprng_bytes(uint8_t *out, uint64_t len);

/* Constant-time byte slice equality (returns 1 if equal, 0 otherwise). */
int32_t aurora_ct_eq(const uint8_t *a, const uint8_t *b, uint64_t len);

#ifdef __cplusplus
}
#endif

#endif /* AURORA_SYS_H */
