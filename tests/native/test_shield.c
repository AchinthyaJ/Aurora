#include "aurora_shield.h"

#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

static int run_in_child(int (*fn)(void)) {
    pid_t pid = fork();
    assert(pid >= 0);
    if (pid == 0) {
        int rc = fn();
        _exit(rc);
    }
    int status = 0;
    assert(waitpid(pid, &status, 0) == pid);
    assert(WIFEXITED(status));
    return WEXITSTATUS(status);
}

static int child_scrub_env(void) {
    if (setenv("AURORA_TEST_KEEP", "yes", 1) != 0) return 10;
    if (setenv("AURORA_TEST_SECRET", "top-secret", 1) != 0) return 11;
    const char *allow[] = { "AURORA_TEST_KEEP" };
    if (aurora_shield_scrub_env(allow, 1) != AURORA_SHIELD_OK) return 12;
    const char *kept = getenv("AURORA_TEST_KEEP");
    if (!kept || strcmp(kept, "yes") != 0) return 13;
    if (getenv("AURORA_TEST_SECRET") != NULL) return 14;
    if (getenv("PATH") != NULL) return 15;
    return 0;
}

static int child_rlimits(void) {
    AuroraShieldLimits lim = {
        .max_request_bytes = 2ULL * 1024ULL * 1024ULL,
        .max_memory_bytes = 0, /* keep AS unconstrained under ASan shadow memory */
        .max_connections = 64,
        .max_open_files = 256,
        .request_timeout_ms = 5000,
        ._pad = 0,
    };
    if (aurora_shield_apply_rlimits(&lim) != AURORA_SHIELD_OK) return 20;
    struct rlimit core_rl;
    if (getrlimit(RLIMIT_CORE, &core_rl) != 0) return 21;
    if (core_rl.rlim_cur != 0 || core_rl.rlim_max != 0) return 22;
    struct rlimit nf;
    if (getrlimit(RLIMIT_NOFILE, &nf) != 0) return 23;
    if (nf.rlim_cur > 256) return 24;
    return 0;
}

static char g_allowed_dir[256];
static char g_allowed_file[320];
static char g_denied_file[320];

static int child_landlock_fs(void) {
    const char *ro[] = { g_allowed_dir };
    int32_t rc = aurora_shield_apply_fs_landlock(ro, 1, NULL, 0);
    if (rc == AURORA_SHIELD_ERR_UNSUPPORTED || rc == AURORA_SHIELD_ERR_PERMISSION) {
        return 77; /* honest skip if outer sandbox/kernel denies Landlock */
    }
    if (rc != AURORA_SHIELD_OK) return 30;
    int fd_ok = open(g_allowed_file, O_RDONLY);
    if (fd_ok < 0) return 31;
    close(fd_ok);
    int fd_bad = open(g_denied_file, O_RDONLY);
    if (fd_bad >= 0) {
        close(fd_bad);
        return 32;
    }
    if (errno != EACCES) return 33;
    /* Writing inside a read-only directory must also be denied! */
    int fd_wr = open(g_allowed_file, O_WRONLY);
    if (fd_wr >= 0) {
        close(fd_wr);
        return 34;
    }
    if (errno != EACCES) return 35;
    return 0;
}

static int child_seccomp_exec(void) {
    int32_t rc = aurora_shield_deny_exec_seccomp();
    if (rc == AURORA_SHIELD_ERR_UNSUPPORTED || rc == AURORA_SHIELD_ERR_PERMISSION) {
        return 77;
    }
    if (rc != AURORA_SHIELD_OK) return 40;
    char *argv[] = { "/bin/true", NULL };
    char *envp[] = { NULL };
    /* 1. execve */
    if (execve("/bin/true", argv, envp) == 0 || errno != EPERM) return 41;
    /* 2. execveat */
    if (syscall(SYS_execveat, AT_FDCWD, "/bin/true", argv, envp, 0) == 0 || errno != EPERM) return 42;
    /* 3. fork */
    if (syscall(SYS_fork) >= 0 || errno != EPERM) return 43;
    /* 4. vfork */
    if (syscall(SYS_vfork) >= 0 || errno != EPERM) return 44;
    /* 5. clone */
    if (syscall(SYS_clone, SIGCHLD, 0, NULL, NULL, 0) >= 0 || errno != EPERM) return 45;
#ifdef SYS_clone3
    /* 6. clone3 */
    struct { unsigned long long a[11]; } c3;
    memset(&c3, 0, sizeof(c3));
    if (syscall(SYS_clone3, &c3, sizeof(c3)) >= 0 || errno != EPERM) return 46;
#endif
    /* 7. posix_spawn (must fail closed!) */
    pid_t spid = -1;
    int sprc = posix_spawn(&spid, "/bin/true", NULL, NULL, argv, envp);
    if (sprc == 0) return 47;
    return 0;
}

static int child_fail_closed_worker(void) {
    const char *bad_ro[] = { "/nonexistent/aurora_shield_must_fail_closed" };
    int32_t rc = aurora_shield_enforce_worker(NULL, bad_ro, 1, NULL, 0, 1, 1);
    /* Strict fail-closed MUST return non-zero error! */
    if (rc == AURORA_SHIELD_OK) return 50;
    return 0;
}

int main(void) {
    AuroraShieldCaps caps;
    assert(aurora_shield_probe(NULL) == AURORA_SHIELD_ERR_INVALID_ARG);
    assert(aurora_shield_probe(&caps) == AURORA_SHIELD_OK);

    /* Policy validation negative tests. */
    assert(aurora_shield_validate_policy(NULL) == AURORA_SHIELD_ERR_INVALID_ARG);
    AuroraShieldLimits bad = {
        .max_request_bytes = 0,
        .max_memory_bytes = 0,
        .max_connections = 100,
        .max_open_files = 0,
        .request_timeout_ms = 5000,
        ._pad = 0,
    };
    assert(aurora_shield_validate_policy(&bad) == AURORA_SHIELD_ERR_LIMIT);
    bad.max_request_bytes = 1024;
    bad.max_open_files = 50; /* less than max_connections */
    assert(aurora_shield_validate_policy(&bad) == AURORA_SHIELD_ERR_LIMIT);
    bad.max_open_files = 256;
    bad.request_timeout_ms = 0;
    assert(aurora_shield_validate_policy(&bad) == AURORA_SHIELD_ERR_LIMIT);
    bad.request_timeout_ms = 5000;
    bad.max_memory_bytes = 1024; /* too small */
    assert(aurora_shield_validate_policy(&bad) == AURORA_SHIELD_ERR_LIMIT);
    bad.max_memory_bytes = 64ULL * 1024ULL * 1024ULL;
    assert(aurora_shield_validate_policy(&bad) == AURORA_SHIELD_OK);

    /* Env allowlist rejects bad keys. */
    const char *bad_env[] = { "A=B" };
    assert(aurora_shield_scrub_env(bad_env, 1) == AURORA_SHIELD_ERR_INVALID_ARG);
    assert(aurora_shield_scrub_env(NULL, 1) == AURORA_SHIELD_ERR_INVALID_ARG);

    assert(run_in_child(child_scrub_env) == 0);
    assert(run_in_child(child_rlimits) == 0);

    char tmp_tpl[] = "/tmp/aurora_shield_test_XXXXXX";
    char *tmp_root = mkdtemp(tmp_tpl);
    assert(tmp_root != NULL);
    snprintf(g_allowed_dir, sizeof(g_allowed_dir), "%s/public", tmp_root);
    assert(mkdir(g_allowed_dir, 0700) == 0);
    snprintf(g_allowed_file, sizeof(g_allowed_file), "%s/index.html", g_allowed_dir);
    snprintf(g_denied_file, sizeof(g_denied_file), "%s/secret.txt", tmp_root);

    int f1 = open(g_allowed_file, O_CREAT | O_WRONLY | O_TRUNC, 0600);
    assert(f1 >= 0);
    assert(write(f1, "ok", 2) == 2);
    close(f1);

    int f2 = open(g_denied_file, O_CREAT | O_WRONLY | O_TRUNC, 0600);
    assert(f2 >= 0);
    assert(write(f2, "secret", 6) == 6);
    close(f2);

    int ll_rc = run_in_child(child_landlock_fs);
    int sc_rc = run_in_child(child_seccomp_exec);
    int fc_rc = run_in_child(child_fail_closed_worker);

    /* Explicit port-vs-hostname distinction checks. */
    assert(aurora_shield_classify_network_rule("443") == AURORA_SHIELD_NET_PORT_ONLY);
    assert(aurora_shield_classify_network_rule("8080") == AURORA_SHIELD_NET_PORT_ONLY);
    assert(aurora_shield_classify_network_rule("api.example.com") == AURORA_SHIELD_NET_HOSTNAME_UNENFORCED);
    assert(aurora_shield_classify_network_rule("https://api.example.com") == AURORA_SHIELD_NET_HOSTNAME_UNENFORCED);
    assert(aurora_shield_classify_network_rule("") == AURORA_SHIELD_ERR_INVALID_ARG);
    assert(aurora_shield_classify_network_rule("99999") == AURORA_SHIELD_ERR_INVALID_ARG);

    unlink(g_allowed_file);
    unlink(g_denied_file);
    rmdir(g_allowed_dir);
    rmdir(tmp_root);

    assert(ll_rc == 0 || ll_rc == 77);
    assert(sc_rc == 0 || sc_rc == 77);
    assert(fc_rc == 0);

    printf("[ok] native shield tests (abi=%d, net_ll=%u, openat2=%u, seccomp=%u, fs_ll=%s, proc_seccomp=%s, fail_closed=ok, net_rule_class=ok)\n",
           caps.landlock_abi,
           (unsigned)caps.has_net_landlock,
           (unsigned)caps.has_openat2,
           (unsigned)caps.has_seccomp,
           ll_rc == 0 ? "enforced" : "skipped-by-host",
           sc_rc == 0 ? "enforced" : "skipped-by-host");
    return 0;
}
