#include "aurora_sys.h"

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static void assert_open_fails(int32_t root_fd, const char *path, int32_t expected, const char *label) {
    AuroraFileStat st;
    int32_t fd = aurora_open_confined(root_fd, (const uint8_t *)path, strlen(path), 0, &st);
    if (fd >= 0) {
        aurora_close(fd);
        fprintf(stderr, "FAIL [%s]: expected %d, unexpectedly opened fd\n", label, expected);
        exit(1);
    }
    if (fd != expected) {
        fprintf(stderr, "FAIL [%s]: expected %d, got %d\n", label, expected, fd);
        exit(1);
    }
}

int main(void) {
    char root_tmpl[] = "/tmp/aurora_sys_root_XXXXXX";
    char outside_tmpl[] = "/tmp/aurora_sys_out_XXXXXX";
    assert(mkdtemp(root_tmpl) != NULL);
    assert(mkdtemp(outside_tmpl) != NULL);

    char path_buf[512];
    snprintf(path_buf, sizeof(path_buf), "%s/index.html", root_tmpl);
    FILE *f = fopen(path_buf, "wb");
    assert(f != NULL);
    fwrite("hello", 1, 5, f);
    fclose(f);

    snprintf(path_buf, sizeof(path_buf), "%s/sub", root_tmpl);
    assert(mkdir(path_buf, 0755) == 0);

    snprintf(path_buf, sizeof(path_buf), "%s/.env", root_tmpl);
    f = fopen(path_buf, "wb");
    assert(f != NULL);
    fwrite("SECRET=1", 1, 8, f);
    fclose(f);

    char secret_file[512];
    snprintf(secret_file, sizeof(secret_file), "%s/secret.txt", outside_tmpl);
    f = fopen(secret_file, "wb");
    assert(f != NULL);
    fwrite("OUTSIDE", 1, 7, f);
    fclose(f);

    /* Symlink pointing outside root + symlink directory escaping root */
    snprintf(path_buf, sizeof(path_buf), "%s/escape.txt", root_tmpl);
    assert(symlink(secret_file, path_buf) == 0);
    snprintf(path_buf, sizeof(path_buf), "%s/escape_dir", root_tmpl);
    assert(symlink(outside_tmpl, path_buf) == 0);

    /* FIFO (special non-regular file) */
    snprintf(path_buf, sizeof(path_buf), "%s/pipe", root_tmpl);
    assert(mkfifo(path_buf, 0600) == 0);

    int32_t root_fd = aurora_open_dir(root_tmpl);
    assert(root_fd >= 0);

    /* Valid regular file */
    AuroraFileStat st;
    int32_t ok_fd = aurora_open_confined(root_fd, (const uint8_t *)"index.html", 10, 0, &st);
    assert(ok_fd >= 0);
    assert(st.size == 5);
    assert(aurora_close(ok_fd) == 0);

    /* Security rejections */
    assert_open_fails(root_fd, "../secret.txt", AURORA_OPEN_FORBIDDEN, "parent traversal");
    assert_open_fails(root_fd, "sub/../index.html", AURORA_OPEN_FORBIDDEN, "inner dotdot");
    assert_open_fails(root_fd, "/etc/passwd", AURORA_OPEN_INVALID_PATH, "absolute path");
    assert_open_fails(root_fd, "a\\b", AURORA_OPEN_INVALID_PATH, "backslash");
    assert_open_fails(root_fd, ".env", AURORA_OPEN_FORBIDDEN, "dotfile");
    assert_open_fails(root_fd, "escape.txt", AURORA_OPEN_FORBIDDEN, "symlink escape");
    assert_open_fails(root_fd, "escape_dir/secret.txt", AURORA_OPEN_FORBIDDEN, "dir symlink escape");
    assert_open_fails(root_fd, "sub", AURORA_OPEN_NOT_FILE, "directory");
    assert_open_fails(root_fd, "pipe", AURORA_OPEN_NOT_FILE, "fifo");
    assert_open_fails(root_fd, "missing.html", AURORA_OPEN_NOT_FOUND, "missing");

    /* Embedded NUL */
    const uint8_t nul_path[] = {'i', 'n', 0, 'x'};
    assert(aurora_open_confined(root_fd, nul_path, sizeof(nul_path), 0, &st) == AURORA_OPEN_INVALID_PATH);

    assert(aurora_stat_is_dir_confined(root_fd, (const uint8_t *)"sub", 3, 0) == 1);
    assert(aurora_stat_is_dir_confined(root_fd, (const uint8_t *)"escape_dir", 10, 0) == 0);
    assert(aurora_close(root_fd) == 0);

    /* Cleanup temp fixtures */
    snprintf(path_buf, sizeof(path_buf), "%s/index.html", root_tmpl); unlink(path_buf);
    snprintf(path_buf, sizeof(path_buf), "%s/.env", root_tmpl); unlink(path_buf);
    snprintf(path_buf, sizeof(path_buf), "%s/escape.txt", root_tmpl); unlink(path_buf);
    snprintf(path_buf, sizeof(path_buf), "%s/escape_dir", root_tmpl); unlink(path_buf);
    snprintf(path_buf, sizeof(path_buf), "%s/pipe", root_tmpl); unlink(path_buf);
    snprintf(path_buf, sizeof(path_buf), "%s/sub", root_tmpl); rmdir(path_buf);
    rmdir(root_tmpl);
    unlink(secret_file);
    rmdir(outside_tmpl);

    printf("[ok] native sys confinement tests (openat/O_NOFOLLOW/fstat/symlinks/dotfiles/FIFO/NUL)\n");
    return 0;
}
