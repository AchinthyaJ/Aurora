#include "aurora_http.h"

#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static AuroraHttpLimits default_limits(void) {
    AuroraHttpLimits lim;
    lim.max_url_bytes = 256;
    lim.max_header_bytes = 512;
    lim.max_headers = 16;
    lim._pad = 0;
    lim.max_body_bytes = 1024;
    return lim;
}

static void assert_reject(AuroraHttpParser *p, const char *raw, int32_t expected_err, const char *label) {
    aurora_http_reset(p);
    AuroraHttpMeta meta;
    int32_t rc = aurora_http_feed(p, (const uint8_t *)raw, strlen(raw), &meta);
    if (rc != expected_err) {
        fprintf(stderr, "FAIL [%s]: expected %d (%s), got %d (%s)\n",
                label, expected_err, aurora_http_error_name(expected_err),
                rc, aurora_http_error_name(rc));
        exit(1);
    }
}

static void test_basic_and_fragmented(void) {
    AuroraHttpLimits lim = default_limits();
    AuroraHttpParser *p = aurora_http_new(&lim);
    assert(p != NULL);

    const char *req =
        "POST /users/42?tab=posts&sort=asc HTTP/1.1\r\n"
        "Host: localhost\r\n"
        "X-Empty:\r\n"
        "Content-Length: 11\r\n"
        "\r\n"
        "hello world";
    size_t total = strlen(req);
    AuroraHttpMeta meta;
    int32_t rc = 0;

    /* Feed 1 byte at a time to exercise arbitrary TCP fragmentation. */
    for (size_t i = 0; i < total; i++) {
        rc = aurora_http_feed(p, (const uint8_t *)(req + i), 1, &meta);
        if (i + 1 < total) {
            assert(rc == AURORA_HTTP_INCOMPLETE);
        }
    }
    assert(rc == AURORA_HTTP_COMPLETE);
    assert(meta.method == AURORA_METHOD_POST);
    assert(meta.http_major == 1 && meta.http_minor == 1);
    assert(meta.keep_alive == 1);
    assert(meta.header_count == 3);
    assert(meta.body_len == 11);

    uint64_t ulen = 0, blen = 0, hlen = 0;
    const uint8_t *url = aurora_http_url_ptr(p, &ulen);
    const uint8_t *body = aurora_http_body_ptr(p, &blen);
    const uint8_t *hbuf = aurora_http_headers_buf_ptr(p, &hlen);
    assert(ulen == strlen("/users/42?tab=posts&sort=asc"));
    assert(meta.path.len == 9 && memcmp(url + meta.path.off, "/users/42", 9) == 0);
    assert(meta.query.len == 18 && memcmp(url + meta.query.off, "tab=posts&sort=asc", 18) == 0);
    assert(blen == 11 && memcmp(body, "hello world", 11) == 0);

    AuroraHttpSpan hn, hv;
    assert(aurora_http_get_header(p, 1, &hn, &hv) == 1);
    assert(hn.len == 7 && memcmp(hbuf + hn.off, "X-Empty", 7) == 0);
    assert(hv.len == 0);

    aurora_http_free(p);
}

static void test_chunked_and_pipelining(void) {
    AuroraHttpLimits lim = default_limits();
    AuroraHttpParser *p = aurora_http_new(&lim);
    assert(p != NULL);

    const char *chunked =
        "POST /upload HTTP/1.1\r\n"
        "Host: example.com\r\n"
        "Transfer-Encoding: chunked\r\n"
        "\r\n"
        "5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n"
        "GET /next HTTP/1.1\r\nHost: example.com\r\n\r\n";
    AuroraHttpMeta meta;
    int32_t rc = aurora_http_feed(p, (const uint8_t *)chunked, strlen(chunked), &meta);
    assert(rc == AURORA_HTTP_COMPLETE);
    assert(meta.body_len == 11);
    uint64_t blen = 0;
    const uint8_t *body = aurora_http_body_ptr(p, &blen);
    assert(blen == 11 && memcmp(body, "hello world", 11) == 0);

    uint64_t rem_off = meta.consumed;
    uint64_t rem_len = strlen(chunked) - rem_off;
    assert(rem_len > 0);
    aurora_http_reset(p);
    rc = aurora_http_feed(p, (const uint8_t *)chunked + rem_off, rem_len, &meta);
    assert(rc == AURORA_HTTP_COMPLETE);
    assert(meta.method == AURORA_METHOD_GET);
    uint64_t ulen = 0;
    const uint8_t *url = aurora_http_url_ptr(p, &ulen);
    assert(ulen == 5 && memcmp(url, "/next", 5) == 0);

    aurora_http_free(p);
}

static void test_smuggling_and_limits(void) {
    AuroraHttpLimits lim = default_limits();
    AuroraHttpParser *p = aurora_http_new(&lim);
    assert(p != NULL);

    assert_reject(p, "GET / HTTP/1.1\r\nHost: a\r\nContent-Length: 4\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
                  AURORA_HTTP_ERR_BAD_REQUEST, "CL+TE");
    assert_reject(p, "GET / HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: chunked\r\nContent-Length: 4\r\n\r\n0\r\n\r\n",
                  AURORA_HTTP_ERR_BAD_REQUEST, "TE+CL");
    assert_reject(p, "GET / HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: gzip, chunked\r\n\r\n0\r\n\r\n",
                  AURORA_HTTP_ERR_BAD_REQUEST, "obfuscated TE");
    assert_reject(p, "GET / HTTP/1.1\r\nHost: a\r\nHost: b\r\n\r\n",
                  AURORA_HTTP_ERR_BAD_REQUEST, "duplicate Host");
    assert_reject(p, "GET / HTTP/1.1\r\nUser-Agent: test\r\n\r\n",
                  AURORA_HTTP_ERR_BAD_REQUEST, "missing Host in 1.1");
    assert_reject(p, "GET / HTTP/1.1\r\nHost: a\r\nContent-Length: 5\r\nContent-Length: 6\r\n\r\n",
                  AURORA_HTTP_ERR_BAD_REQUEST, "conflicting CL");
    assert_reject(p, "GET / HTTP/1.1\r\nHost: a\r\nX-Fold: foo\r\n bar\r\n\r\n",
                  AURORA_HTTP_ERR_BAD_REQUEST, "obs-fold");
    assert_reject(p, "GET / HTTP/1.1\nHost: a\n\n",
                  AURORA_HTTP_ERR_BAD_REQUEST, "bare LF");
    assert_reject(p, "GET / HTTP/1.0\r\nHost: a\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
                  AURORA_HTTP_ERR_BAD_REQUEST, "HTTP/1.0 chunked");
    assert_reject(p, "GET /#frag HTTP/1.1\r\nHost: a\r\n\r\n",
                  AURORA_HTTP_ERR_BAD_REQUEST, "fragment in URI");
    assert_reject(p, "GET / HTTP/1.1\r\nHost: a\r\nConnection: upgrade\r\nUpgrade: websocket\r\n\r\n",
                  AURORA_HTTP_ERR_BAD_REQUEST, "upgrade unsupported");

    /* Oversized URL (limit 256) */
    char long_url[400];
    strcpy(long_url, "GET /");
    memset(long_url + 5, 'a', 300);
    strcpy(long_url + 305, " HTTP/1.1\r\nHost: a\r\n\r\n");
    assert_reject(p, long_url, AURORA_HTTP_ERR_URI_TOO_LONG, "oversized URL");

    /* Oversized body (limit 1024) */
    assert_reject(p, "POST / HTTP/1.1\r\nHost: a\r\nContent-Length: 2048\r\n\r\n",
                  AURORA_HTTP_ERR_BODY_TOO_LARGE, "oversized CL");

    /* Oversized header count (limit 16) */
    char many_hdrs[1024];
    int pos = snprintf(many_hdrs, sizeof(many_hdrs), "GET / HTTP/1.1\r\nHost: a\r\n");
    for (int i = 0; i < 20; i++) {
        pos += snprintf(many_hdrs + pos, sizeof(many_hdrs) - (size_t)pos, "X-H%d: v\r\n", i);
    }
    snprintf(many_hdrs + pos, sizeof(many_hdrs) - (size_t)pos, "\r\n");
    assert_reject(p, many_hdrs, AURORA_HTTP_ERR_HDR_TOO_LARGE, "too many headers");

    /* HTTP/1.0 without Host is allowed per RFC 9112 and defaults keep_alive = 0. */
    aurora_http_reset(p);
    const char *h10 = "GET /old HTTP/1.0\r\n\r\n";
    AuroraHttpMeta meta;
    assert(aurora_http_feed(p, (const uint8_t *)h10, strlen(h10), &meta) == AURORA_HTTP_COMPLETE);
    assert(meta.keep_alive == 0 && meta.http_minor == 0);

    aurora_http_free(p);
}

static uint64_t xorshift64(uint64_t *state) {
    uint64_t x = *state;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    *state = x;
    return x;
}

static void test_fuzz_100k(void) {
    AuroraHttpLimits lim = default_limits();
    AuroraHttpParser *p = aurora_http_new(&lim);
    assert(p != NULL);
    static const char alphabet[] = "GETPOSTHEAD /?=&abc0123:\r\n\t;-,%2e\x00\x7f\xff";
    uint64_t rng = 0x9e3779b97f4a7c15ULL;
    uint8_t buf[256];
    AuroraHttpMeta meta;

    for (int iter = 0; iter < 100000; iter++) {
        size_t n = (size_t)(xorshift64(&rng) % sizeof(buf));
        for (size_t i = 0; i < n; i++) {
            buf[i] = (uint8_t)alphabet[xorshift64(&rng) % (sizeof(alphabet) - 1)];
        }
        aurora_http_reset(p);
        int32_t rc = aurora_http_feed(p, buf, n, &meta);
        assert(rc == AURORA_HTTP_INCOMPLETE || rc == AURORA_HTTP_COMPLETE || rc < 0);
        if (rc == AURORA_HTTP_INCOMPLETE) {
            int32_t rc2 = aurora_http_finish(p, &meta);
            assert(rc2 == AURORA_HTTP_COMPLETE || rc2 < 0);
        }
    }
    aurora_http_free(p);
}

int main(void) {
    test_basic_and_fragmented();
    test_chunked_and_pipelining();
    test_smuggling_and_limits();
    test_fuzz_100k();
    printf("[ok] native HTTP parser tests (fragmented, chunked, pipelining, smuggling, limits, 100k fuzz)\n");
    return 0;
}
