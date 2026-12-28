#include "aurora_shield.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <unistd.h>

#ifdef __linux__
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/landlock.h>
#include <linux/seccomp.h>
#endif

extern char **environ;

_Static_assert(sizeof(AuroraShieldCaps) == 8, "AuroraShieldCaps ABI mismatch");
_Static_assert(sizeof(AuroraShieldLimits) == 32, "AuroraShieldLimits ABI mismatch");

#ifdef __linux__
static int32_t probe_landlock_abi(void) {
#if defined(SYS_landlock_create_ruleset) && defined(LANDLOCK_CREATE_RULESET_VERSION)
    long ver = syscall(SYS_landlock_create_ruleset, NULL, 0, LANDLOCK_CREATE_RULESET_VERSION);
    if (ver < 0) {
        return 0;
    }
    return (int32_t)ver;
#else
    return 0;
#endif
}
#endif

int32_t aurora_shield_probe(AuroraShieldCaps *out_caps) {
    if (!out_caps) {
        return AURORA_SHIELD_ERR_INVALID_ARG;
    }
    memset(out_caps, 0, sizeof(*out_caps));
#ifdef __linux__
    int32_t abi = probe_landlock_abi();
    out_caps->landlock_abi = abi;
    out_caps->has_net_landlock = (abi >= 4) ? 1u : 0u;
#ifdef SYS_openat2
    out_caps->has_openat2 = 1u;
#endif
#if defined(PR_GET_SECCOMP) && defined(SECCOMP_SET_MODE_FILTER)
    if (prctl(PR_GET_SECCOMP, 0, 0, 0, 0) >= 0) {
        out_caps->has_seccomp = 1u;
    }
#endif
#ifdef PR_GET_NO_NEW_PRIVS
    if (prctl(PR_GET_NO_NEW_PRIVS, 0, 0, 0, 0) >= 0) {
        out_caps->has_no_new_privs = 1u;
    }
#endif
#endif
    return AURORA_SHIELD_OK;
}

int32_t aurora_shield_validate_policy(const AuroraShieldLimits *limits) {
    if (!limits) {
        return AURORA_SHIELD_ERR_INVALID_ARG;
    }
    if (limits->max_request_bytes == 0 || limits->max_request_bytes > AURORA_SHIELD_MAX_REQUEST_BYTES) {
        return AURORA_SHIELD_ERR_LIMIT;
    }
    if (limits->max_connections == 0 || limits->max_connections > AURORA_SHIELD_MAX_CONNECTIONS) {
        return AURORA_SHIELD_ERR_LIMIT;
    }
    if (limits->request_timeout_ms == 0 || limits->request_timeout_ms > AURORA_SHIELD_MAX_TIMEOUT_MS) {
        return AURORA_SHIELD_ERR_LIMIT;
    }
    if (limits->max_open_files != 0) {
        if (limits->max_open_files < limits->max_connections || limits->max_open_files > AURORA_SHIELD_MAX_OPEN_FILES) {
            return AURORA_SHIELD_ERR_LIMIT;
        }
    }
    if (limits->max_memory_bytes != 0 && limits->max_memory_bytes < (16ULL * 1024ULL * 1024ULL)) {
        return AURORA_SHIELD_ERR_LIMIT;
    }
    return AURORA_SHIELD_OK;
}

static int key_is_allowed(const char *entry, size_t key_len,
                          const char *const *allowlist, size_t allow_count) {
    for (size_t i = 0; i < allow_count; i++) {
        const char *k = allowlist[i];
        if (!k) {
            continue;
        }
        size_t alen = strlen(k);
        if (alen == key_len && memcmp(entry, k, key_len) == 0) {
            return 1;
        }
    }
    return 0;
}

int32_t aurora_shield_scrub_env(const char *const *allowlist, size_t allow_count) {
    if (allow_count > 0 && !allowlist) {
        return AURORA_SHIELD_ERR_INVALID_ARG;
    }
    for (size_t i = 0; i < allow_count; i++) {
        if (!allowlist[i] || allowlist[i][0] == '\0' || strchr(allowlist[i], '=') != NULL) {
            return AURORA_SHIELD_ERR_INVALID_ARG;
        }
    }
    if (!environ) {
        return AURORA_SHIELD_OK;
    }

    /* Collect keys to unset first so mutating environ cannot skip entries. */
    size_t cap = 32;
    size_t count = 0;
    char **to_unset = (char **)calloc(cap, sizeof(char *));
    if (!to_unset) {
        return AURORA_SHIELD_ERR_SYSCALL;
    }

    for (char **ep = environ; *ep != NULL; ep++) {
        const char *entry = *ep;
        const char *eq = strchr(entry, '=');
        if (!eq) {
            continue;
        }
        size_t klen = (size_t)(eq - entry);
        if (!key_is_allowed(entry, klen, allowlist, allow_count)) {
            if (count == cap) {
                if (cap > (SIZE_MAX / 2)) {
                    for (size_t j = 0; j < count; j++) free(to_unset[j]);
                    free(to_unset);
                    return AURORA_SHIELD_ERR_SYSCALL;
                }
                size_t new_cap = cap * 2;
                char **next = (char **)realloc(to_unset, new_cap * sizeof(char *));
                if (!next) {
                    for (size_t j = 0; j < count; j++) free(to_unset[j]);
                    free(to_unset);
                    return AURORA_SHIELD_ERR_SYSCALL;
                }
                to_unset = next;
                cap = new_cap;
            }
            char *kcopy = (char *)malloc(klen + 1);
            if (!kcopy) {
                for (size_t j = 0; j < count; j++) free(to_unset[j]);
                free(to_unset);
                return AURORA_SHIELD_ERR_SYSCALL;
            }
            memcpy(kcopy, entry, klen);
            kcopy[klen] = '\0';
            to_unset[count++] = kcopy;
        }
    }

    int32_t rc = AURORA_SHIELD_OK;
    for (size_t j = 0; j < count; j++) {
        if (unsetenv(to_unset[j]) != 0) {
            rc = AURORA_SHIELD_ERR_SYSCALL;
        }
        free(to_unset[j]);
    }
    free(to_unset);
    return rc;
}

int32_t aurora_shield_apply_rlimits(const AuroraShieldLimits *limits) {
    int32_t v = aurora_shield_validate_policy(limits);
    if (v != AURORA_SHIELD_OK) {
        return v;
    }

    struct rlimit core_rl;
    core_rl.rlim_cur = 0;
    core_rl.rlim_max = 0;
    if (setrlimit(RLIMIT_CORE, &core_rl) != 0) {
        return AURORA_SHIELD_ERR_SYSCALL;
    }

    if (limits->max_open_files != 0) {
        struct rlimit nofile_rl;
        if (getrlimit(RLIMIT_NOFILE, &nofile_rl) != 0) {
            return AURORA_SHIELD_ERR_SYSCALL;
        }
        rlim_t target = (rlim_t)limits->max_open_files;
        if (target > nofile_rl.rlim_max) {
            target = nofile_rl.rlim_max;
        }
        nofile_rl.rlim_cur = target;
        if (setrlimit(RLIMIT_NOFILE, &nofile_rl) != 0) {
            return AURORA_SHIELD_ERR_SYSCALL;
        }
    }

    if (limits->max_memory_bytes != 0) {
        struct rlimit as_rl;
        as_rl.rlim_cur = (rlim_t)limits->max_memory_bytes;
        as_rl.rlim_max = (rlim_t)limits->max_memory_bytes;
        if (setrlimit(RLIMIT_AS, &as_rl) != 0) {
            return (errno == EPERM) ? AURORA_SHIELD_ERR_PERMISSION : AURORA_SHIELD_ERR_SYSCALL;
        }
    }
    return AURORA_SHIELD_OK;
}

#ifdef __linux__
static uint64_t landlock_fs_mask_for_abi(int32_t abi) {
    uint64_t mask =
        LANDLOCK_ACCESS_FS_EXECUTE |
        LANDLOCK_ACCESS_FS_WRITE_FILE |
        LANDLOCK_ACCESS_FS_READ_FILE |
        LANDLOCK_ACCESS_FS_READ_DIR |
        LANDLOCK_ACCESS_FS_REMOVE_DIR |
        LANDLOCK_ACCESS_FS_REMOVE_FILE |
        LANDLOCK_ACCESS_FS_MAKE_CHAR |
        LANDLOCK_ACCESS_FS_MAKE_DIR |
        LANDLOCK_ACCESS_FS_MAKE_REG |
        LANDLOCK_ACCESS_FS_MAKE_SOCK |
        LANDLOCK_ACCESS_FS_MAKE_FIFO |
        LANDLOCK_ACCESS_FS_MAKE_BLOCK |
        LANDLOCK_ACCESS_FS_MAKE_SYM;
#ifdef LANDLOCK_ACCESS_FS_REFER
    if (abi >= 2) mask |= LANDLOCK_ACCESS_FS_REFER;
#endif
#ifdef LANDLOCK_ACCESS_FS_TRUNCATE
    if (abi >= 3) mask |= LANDLOCK_ACCESS_FS_TRUNCATE;
#endif
    return mask;
}

static int32_t landlock_add_path_rule(int ruleset_fd, const char *path, uint64_t allowed_access) {
    if (!path || path[0] == '\0') {
        return AURORA_SHIELD_ERR_INVALID_ARG;
    }
    int fd = open(path, O_PATH | O_CLOEXEC);
    if (fd < 0) {
        return (errno == EACCES || errno == EPERM) ? AURORA_SHIELD_ERR_PERMISSION : AURORA_SHIELD_ERR_SYSCALL;
    }
    struct landlock_path_beneath_attr attr;
    memset(&attr, 0, sizeof(attr));
    attr.allowed_access = allowed_access;
    attr.parent_fd = fd;
    long rc = syscall(SYS_landlock_add_rule, ruleset_fd, LANDLOCK_RULE_PATH_BENEATH, &attr, 0);
    int saved = errno;
    close(fd);
    if (rc != 0) {
        errno = saved;
        return (saved == EOPNOTSUPP || saved == ENOSYS) ? AURORA_SHIELD_ERR_UNSUPPORTED : AURORA_SHIELD_ERR_SYSCALL;
    }
    return AURORA_SHIELD_OK;
}
#endif

int32_t aurora_shield_apply_fs_landlock(const char *const *ro_paths, size_t ro_count,
                                        const char *const *rw_paths, size_t rw_count) {
    if ((ro_count > 0 && !ro_paths) || (rw_count > 0 && !rw_paths)) {
        return AURORA_SHIELD_ERR_INVALID_ARG;
    }
#if defined(__linux__) && defined(SYS_landlock_create_ruleset)
    int32_t abi = probe_landlock_abi();
    if (abi <= 0) {
        return AURORA_SHIELD_ERR_UNSUPPORTED;
    }

    uint64_t handled = landlock_fs_mask_for_abi(abi);
    uint64_t ro_access = LANDLOCK_ACCESS_FS_READ_FILE | LANDLOCK_ACCESS_FS_READ_DIR;
    uint64_t rw_access = ro_access | LANDLOCK_ACCESS_FS_WRITE_FILE | LANDLOCK_ACCESS_FS_REMOVE_FILE |
                         LANDLOCK_ACCESS_FS_REMOVE_DIR | LANDLOCK_ACCESS_FS_MAKE_DIR |
                         LANDLOCK_ACCESS_FS_MAKE_REG;
#ifdef LANDLOCK_ACCESS_FS_TRUNCATE
    if (abi >= 3) {
        rw_access |= LANDLOCK_ACCESS_FS_TRUNCATE;
    }
#endif

    struct landlock_ruleset_attr attr;
    memset(&attr, 0, sizeof(attr));
    attr.handled_access_fs = handled;
    int ruleset_fd = (int)syscall(SYS_landlock_create_ruleset, &attr, sizeof(attr), 0);
    if (ruleset_fd < 0) {
        return (errno == EOPNOTSUPP || errno == ENOSYS) ? AURORA_SHIELD_ERR_UNSUPPORTED : AURORA_SHIELD_ERR_SYSCALL;
    }

    for (size_t i = 0; i < ro_count; i++) {
        int32_t rc = landlock_add_path_rule(ruleset_fd, ro_paths[i], ro_access);
        if (rc != AURORA_SHIELD_OK) {
            close(ruleset_fd);
            return rc;
        }
    }
    for (size_t i = 0; i < rw_count; i++) {
        int32_t rc = landlock_add_path_rule(ruleset_fd, rw_paths[i], rw_access);
        if (rc != AURORA_SHIELD_OK) {
            close(ruleset_fd);
            return rc;
        }
    }

    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0) {
        close(ruleset_fd);
        return AURORA_SHIELD_ERR_PERMISSION;
    }
    if (syscall(SYS_landlock_restrict_self, ruleset_fd, 0) != 0) {
        int saved = errno;
        close(ruleset_fd);
        if (saved == EOPNOTSUPP || saved == ENOSYS) return AURORA_SHIELD_ERR_UNSUPPORTED;
        if (saved == EPERM) return AURORA_SHIELD_ERR_PERMISSION;
        return AURORA_SHIELD_ERR_SYSCALL;
    }
    close(ruleset_fd);
    return AURORA_SHIELD_OK;
#else
    (void)ro_paths;
    (void)rw_paths;
    return AURORA_SHIELD_ERR_UNSUPPORTED;
#endif
}

int32_t aurora_shield_apply_net_landlock(const uint16_t *allowed_bind_ports, size_t bind_count,
                                         const uint16_t *allowed_connect_ports, size_t connect_count) {
    if ((bind_count > 0 && !allowed_bind_ports) || (connect_count > 0 && !allowed_connect_ports)) {
        return AURORA_SHIELD_ERR_INVALID_ARG;
    }
#if defined(__linux__) && defined(SYS_landlock_create_ruleset) && defined(LANDLOCK_ACCESS_NET_BIND_TCP) && defined(LANDLOCK_ACCESS_NET_CONNECT_TCP)
    int32_t abi = probe_landlock_abi();
    if (abi < 4) {
        return AURORA_SHIELD_ERR_UNSUPPORTED;
    }

    struct landlock_ruleset_attr attr;
    memset(&attr, 0, sizeof(attr));
    attr.handled_access_net = LANDLOCK_ACCESS_NET_BIND_TCP | LANDLOCK_ACCESS_NET_CONNECT_TCP;
    int ruleset_fd = (int)syscall(SYS_landlock_create_ruleset, &attr, sizeof(attr), 0);
    if (ruleset_fd < 0) {
        return (errno == EOPNOTSUPP || errno == ENOSYS) ? AURORA_SHIELD_ERR_UNSUPPORTED : AURORA_SHIELD_ERR_SYSCALL;
    }

    for (size_t i = 0; i < bind_count; i++) {
        struct landlock_net_port_attr pa;
        memset(&pa, 0, sizeof(pa));
        pa.allowed_access = LANDLOCK_ACCESS_NET_BIND_TCP;
        pa.port = allowed_bind_ports[i];
        if (syscall(SYS_landlock_add_rule, ruleset_fd, LANDLOCK_RULE_NET_PORT, &pa, 0) != 0) {
            close(ruleset_fd);
            return AURORA_SHIELD_ERR_SYSCALL;
        }
    }
    for (size_t i = 0; i < connect_count; i++) {
        struct landlock_net_port_attr pa;
        memset(&pa, 0, sizeof(pa));
        pa.allowed_access = LANDLOCK_ACCESS_NET_CONNECT_TCP;
        pa.port = allowed_connect_ports[i];
        if (syscall(SYS_landlock_add_rule, ruleset_fd, LANDLOCK_RULE_NET_PORT, &pa, 0) != 0) {
            close(ruleset_fd);
            return AURORA_SHIELD_ERR_SYSCALL;
        }
    }

    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0) {
        close(ruleset_fd);
        return AURORA_SHIELD_ERR_PERMISSION;
    }
    if (syscall(SYS_landlock_restrict_self, ruleset_fd, 0) != 0) {
        int saved = errno;
        close(ruleset_fd);
        if (saved == EOPNOTSUPP || saved == ENOSYS) return AURORA_SHIELD_ERR_UNSUPPORTED;
        if (saved == EPERM) return AURORA_SHIELD_ERR_PERMISSION;
        return AURORA_SHIELD_ERR_SYSCALL;
    }
    close(ruleset_fd);
    return AURORA_SHIELD_OK;
#else
    (void)allowed_bind_ports;
    (void)allowed_connect_ports;
    return AURORA_SHIELD_ERR_UNSUPPORTED;
#endif
}

int32_t aurora_shield_deny_exec_seccomp(void) {
#if defined(__linux__) && defined(__x86_64__) && defined(SECCOMP_SET_MODE_FILTER)
    struct sock_filter filter[] = {
        /* Load architecture and reject unexpected audit archs (blocks x32/compat bypass). */
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, (uint32_t)offsetof(struct seccomp_data, arch)),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AUDIT_ARCH_X86_64, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
        /* Load syscall number. */
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, (uint32_t)offsetof(struct seccomp_data, nr)),
        /* Deny execve, execveat, fork, vfork, clone, and clone3 with EPERM.
         * Covers posix_spawn (uses clone3/clone/vfork + execve) and subprocess helpers. */
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, (uint32_t)SYS_execve, 6, 0),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, (uint32_t)SYS_execveat, 5, 0),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, (uint32_t)SYS_fork, 4, 0),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, (uint32_t)SYS_vfork, 3, 0),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, (uint32_t)SYS_clone, 2, 0),
#ifdef SYS_clone3
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, (uint32_t)SYS_clone3, 1, 0),
#else
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, (uint32_t)SYS_fork, 1, 0),
#endif
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
    };
    struct sock_fprog prog;
    prog.len = (unsigned short)(sizeof(filter) / sizeof(filter[0]));
    prog.filter = filter;

    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0) {
        return AURORA_SHIELD_ERR_PERMISSION;
    }
    if (syscall(SYS_seccomp, SECCOMP_SET_MODE_FILTER, 0, &prog) != 0) {
        int saved = errno;
        if (saved == ENOSYS || saved == EINVAL) return AURORA_SHIELD_ERR_UNSUPPORTED;
        if (saved == EPERM || saved == EACCES) return AURORA_SHIELD_ERR_PERMISSION;
        return AURORA_SHIELD_ERR_SYSCALL;
    }
    return AURORA_SHIELD_OK;
#else
    return AURORA_SHIELD_ERR_UNSUPPORTED;
#endif
}

int32_t aurora_shield_classify_network_rule(const char *rule) {
    if (!rule || rule[0] == '\0') {
        return AURORA_SHIELD_ERR_INVALID_ARG;
    }
    size_t len = strlen(rule);
    int all_digits = 1;
    unsigned long port = 0;
    for (size_t i = 0; i < len; i++) {
        if (rule[i] < '0' || rule[i] > '9') {
            all_digits = 0;
            break;
        }
        port = port * 10UL + (unsigned long)(rule[i] - '0');
        if (port > 65535UL) {
            return AURORA_SHIELD_ERR_INVALID_ARG;
        }
    }
    if (all_digits && port >= 1UL && port <= 65535UL) {
        return AURORA_SHIELD_NET_PORT_ONLY;
    }
    /* Hostnames, IP addresses, CIDRs, and URLs cannot be filtered by Landlock. */
    return AURORA_SHIELD_NET_HOSTNAME_UNENFORCED;
}

int32_t aurora_shield_enforce_worker(const AuroraShieldLimits *limits,
                                     const char *const *ro_paths, size_t ro_count,
                                     const char *const *rw_paths, size_t rw_count,
                                     int32_t deny_process,
                                     int32_t strict) {
    if (limits) {
        int32_t rc = aurora_shield_apply_rlimits(limits);
        if (rc != AURORA_SHIELD_OK) {
            return rc;
        }
    }
    if (ro_count > 0 || rw_count > 0) {
        int32_t rc = aurora_shield_apply_fs_landlock(ro_paths, ro_count, rw_paths, rw_count);
        if (rc != AURORA_SHIELD_OK && strict) {
            return rc;
        }
    }
    if (deny_process) {
        int32_t rc = aurora_shield_deny_exec_seccomp();
        if (rc != AURORA_SHIELD_OK && strict) {
            return rc;
        }
    }
    return AURORA_SHIELD_OK;
}

const char *aurora_shield_error_name(int32_t code) {
    switch (code) {
        case AURORA_SHIELD_OK: return "ok";
        case AURORA_SHIELD_ERR_INVALID_ARG: return "invalid_arg";
        case AURORA_SHIELD_ERR_UNSUPPORTED: return "unsupported";
        case AURORA_SHIELD_ERR_PERMISSION: return "permission_denied";
        case AURORA_SHIELD_ERR_SYSCALL: return "syscall_error";
        case AURORA_SHIELD_ERR_LIMIT: return "invalid_limit";
        case AURORA_SHIELD_ERR_HOSTNAME_UNENFORCED: return "hostname_unenforced_in_kernel";
        default: return "unknown";
    }
}
