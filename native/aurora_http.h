#ifndef AURORA_HTTP_H
#define AURORA_HTTP_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Normalized HTTP method constants matching Aurora's HttpMethod enum. */
#define AURORA_METHOD_OTHER   0
#define AURORA_METHOD_GET     1
#define AURORA_METHOD_HEAD    2
#define AURORA_METHOD_POST    3
#define AURORA_METHOD_PUT     4
#define AURORA_METHOD_PATCH   5
#define AURORA_METHOD_DELETE  6
#define AURORA_METHOD_OPTIONS 7

/* Return codes from aurora_http_feed. */
#define AURORA_HTTP_INCOMPLETE          0
#define AURORA_HTTP_COMPLETE            1
#define AURORA_HTTP_ERR_BAD_REQUEST    -1  /* 400 */
#define AURORA_HTTP_ERR_URI_TOO_LONG   -2  /* 414 */
#define AURORA_HTTP_ERR_HDR_TOO_LARGE  -3  /* 431 */
#define AURORA_HTTP_ERR_BODY_TOO_LARGE -4  /* 413 */
#define AURORA_HTTP_ERR_OOM            -5  /* 503 */
#define AURORA_HTTP_ERR_INVALID_ARG    -6  /* 500 */

#define AURORA_MAX_HEADERS_HARD 128u

typedef struct {
    uint32_t off;
    uint32_t len;
} AuroraHttpSpan;

typedef struct {
    uint64_t max_url_bytes;
    uint64_t max_header_bytes;
    uint32_t max_headers;
    uint32_t _pad;
    uint64_t max_body_bytes;
} AuroraHttpLimits;

typedef struct {
    uint32_t method;
    uint8_t http_major;
    uint8_t http_minor;
    uint8_t keep_alive;
    uint8_t has_body;
    uint32_t header_count;
    uint32_t headers_complete;
    uint64_t consumed;
    AuroraHttpSpan url;
    AuroraHttpSpan path;
    AuroraHttpSpan query;
    uint64_t body_len;
} AuroraHttpMeta;

typedef struct AuroraHttpParser AuroraHttpParser;

AuroraHttpParser *aurora_http_new(const AuroraHttpLimits *limits);
void aurora_http_free(AuroraHttpParser *p);
void aurora_http_reset(AuroraHttpParser *p);

/* Feeds raw bytes into strict libllhttp 9.3.1 parser.
 * On AURORA_HTTP_COMPLETE, out_meta->consumed gives exact bytes consumed so
 * pipelined trailing data can be preserved cleanly by caller. */
int32_t aurora_http_feed(AuroraHttpParser *p, const uint8_t *data, uint64_t len,
                         AuroraHttpMeta *out_meta);

/* Signals EOF to finish/validate incomplete messages. */
int32_t aurora_http_finish(AuroraHttpParser *p, AuroraHttpMeta *out_meta);

/* Zero-copy read-only views valid until next reset/feed/free. */
const uint8_t *aurora_http_url_ptr(const AuroraHttpParser *p, uint64_t *out_len);
const uint8_t *aurora_http_headers_buf_ptr(const AuroraHttpParser *p, uint64_t *out_len);
const uint8_t *aurora_http_body_ptr(const AuroraHttpParser *p, uint64_t *out_len);

/* Copies a header name/value span descriptor out (returns 1 if valid index, 0 otherwise). */
int32_t aurora_http_get_header(const AuroraHttpParser *p, uint32_t idx,
                               AuroraHttpSpan *out_name, AuroraHttpSpan *out_value);

const char *aurora_http_error_name(int32_t code);

/* Releases excess body buffer capacity back to baseline after oversized requests. */
void aurora_http_shrink_buffers(AuroraHttpParser *p, uint64_t baseline_cap);

#ifdef __cplusplus
}
#endif

#endif /* AURORA_HTTP_H */
