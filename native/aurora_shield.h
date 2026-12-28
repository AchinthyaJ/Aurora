#ifndef AURORA_SHIELD_H
#define AURORA_SHIELD_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Return codes for Aurora Shield OS enforcement primitives. */
#define AURORA_SHIELD_OK               0
#define AURORA_SHIELD_ERR_INVALID_ARG -2001
#define AURORA_SHIELD_ERR_UNSUPPORTED -2002
#define AURORA_SHIELD_ERR_PERMISSION  -2003
#define AURORA_SHIELD_ERR_SYSCALL     -2004
#define AURORA_SHIELD_ERR_LIMIT       -2005
#define AURORA_SHIELD_ERR_HOSTNAME_UNENFORCED -2006

/* Distinction between port-level kernel rules and destination-host filtering. */
#define AURORA_SHIELD_NET_NONE                0
#define AURORA_SHIELD_NET_PORT_ONLY           1
#define AURORA_SHIELD_NET_HOSTNAME_UNENFORCED 2

/* Hard upper bounds to reject absurd or overflowing configurations early. */
#define AURORA_SHIELD_MAX_REQUEST_BYTES (256ULL * 1024ULL * 1024ULL)
#define AURORA_SHIELD_MAX_CONNECTIONS   65536u
#define AURORA_SHIELD_MAX_OPEN_FILES    1048576u
#define AURORA_SHIELD_MAX_TIMEOUT_MS    300000u

typedef struct {
    int32_t landlock_abi;       /* 0 if unsupported, >=1 when supported, >=4 supports TCP net rules */
    uint8_t has_openat2;        /* 1 if SYS_openat2 header/syscall present */
    uint8_t has_seccomp;        /* 1 if Linux seccomp filter supported */
    uint8_t has_no_new_privs;   /* 1 if prctl(PR_SET_NO_NEW_PRIVS) available */
    uint8_t has_net_landlock;   /* 1 if Landlock ABI >= 4 (port-level TCP bind/connect only; NOT DNS) */
} AuroraShieldCaps;

typedef struct {
    uint64_t max_request_bytes;
    uint64_t max_memory_bytes;  /* 0 disables RLIMIT_AS override */
    uint32_t max_connections;
    uint32_t max_open_files;    /* 0 disables RLIMIT_NOFILE override */
    uint32_t request_timeout_ms;
    uint32_t _pad;
} AuroraShieldLimits;

/* Probes current host kernel capabilities honestly without modifying process state. */
int32_t aurora_shield_probe(AuroraShieldCaps *out_caps);

/* Validates limits strictly before applying runtime or OS policies. */
int32_t aurora_shield_validate_policy(const AuroraShieldLimits *limits);

/* Scrubs all environment variables except exact keys listed in allowlist.
 * Passing allow_count == 0 clears the entire environment. */
int32_t aurora_shield_scrub_env(const char *const *allowlist, size_t allow_count);

/* Applies RLIMIT_CORE = 0, optional RLIMIT_NOFILE, and optional RLIMIT_AS.
 * Refuses to silently succeed on invalid limits. */
int32_t aurora_shield_apply_rlimits(const AuroraShieldLimits *limits);

/* Applies Linux Landlock filesystem confinement allowing only the specified
 * read-only and read-write paths. Calls PR_SET_NO_NEW_PRIVS automatically.
 * Returns AURORA_SHIELD_ERR_UNSUPPORTED if the kernel does not support Landlock. */
int32_t aurora_shield_apply_fs_landlock(const char *const *ro_paths, size_t ro_count,
                                        const char *const *rw_paths, size_t rw_count);

/* Applies Linux Landlock ABI v4+ TCP bind/connect port allowlists.
 * NOTE: Enforces TCP port numbers only, NOT DNS hostnames.
 * Returns AURORA_SHIELD_ERR_UNSUPPORTED if Landlock ABI < 4. */
int32_t aurora_shield_apply_net_landlock(const uint16_t *allowed_bind_ports, size_t bind_count,
                                         const uint16_t *allowed_connect_ports, size_t connect_count);

/* Installs a minimal audited classic BPF seccomp filter blocking ALL process
 * creation/exec mechanisms (execve, execveat, fork, vfork, clone, clone3)
 * for single-threaded workers declaring `process = false`.
 * NOTE: posix_spawn uses clone/clone3/vfork + execve under glibc and is blocked.
 * Returns AURORA_SHIELD_ERR_UNSUPPORTED on unsupported architectures/kernels. */
int32_t aurora_shield_deny_exec_seccomp(void);

/* Classifies a declared outbound network rule entry honestly:
 * - numeric port ("443" / "8080"): AURORA_SHIELD_NET_PORT_ONLY (Landlock ABI >= 4)
 * - empty string: AURORA_SHIELD_ERR_INVALID_ARG
 * - hostname/CIDR/URL ("api.example.com"): AURORA_SHIELD_NET_HOSTNAME_UNENFORCED
 *   (cannot be enforced by kernel Landlock alone; fail closed when strict). */
int32_t aurora_shield_classify_network_rule(const char *rule);

/* Applies a fail-closed Shield preset (rlimits + optional FS Landlock + seccomp).
 * If strict != 0 and any requested mechanism cannot be enforced, returns an
 * error so the worker refuses to bind/serve. */
int32_t aurora_shield_enforce_worker(const AuroraShieldLimits *limits,
                                     const char *const *ro_paths, size_t ro_count,
                                     const char *const *rw_paths, size_t rw_count,
                                     int32_t deny_process,
                                     int32_t strict);

const char *aurora_shield_error_name(int32_t code);

#ifdef __cplusplus
}
#endif

#endif /* AURORA_SHIELD_H */
