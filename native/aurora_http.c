#include "aurora_http.h"

#include <llhttp.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

_Static_assert(sizeof(AuroraHttpSpan) == 8, "AuroraHttpSpan ABI mismatch");
_Static_assert(sizeof(AuroraHttpLimits) == 32, "AuroraHttpLimits ABI mismatch");
_Static_assert(sizeof(AuroraHttpMeta) == 56, "AuroraHttpMeta ABI mismatch");

typedef struct {
    AuroraHttpSpan name;
    AuroraHttpSpan value;
} HeaderPair;

struct AuroraHttpParser {
    llhttp_t ll;
    llhttp_settings_t settings;
    AuroraHttpLimits limits;

    uint8_t *url_buf;
    uint64_t url_len;
    uint64_t url_cap;

    uint8_t *hdr_buf;
    uint64_t hdr_len;
    uint64_t hdr_cap;

    uint8_t *body_buf;
    uint64_t body_len;
    uint64_t body_cap;

    HeaderPair *headers;
    uint32_t header_count;
    uint32_t max_headers;

    uint8_t in_field;
    uint8_t in_value;
    uint8_t seen_host;
    uint8_t seen_transfer_encoding;
    uint8_t seen_content_length;
    uint8_t chunked_encoding;
    uint8_t headers_complete;
    uint8_t message_complete;

    AuroraHttpSpan cur_name;
    AuroraHttpSpan cur_value;

    int32_t custom_err;
};

static int32_t ensure_cap(uint8_t **buf, uint64_t *cap, uint64_t cur_len,
                          uint64_t extra, uint64_t hard_max) {
    if (extra > hard_max || cur_len > hard_max - extra) {
        return AURORA_HTTP_ERR_OOM;
    }
    uint64_t needed = cur_len + extra;
    if (needed <= *cap) {
        return 0;
    }
    uint64_t new_cap = (*cap == 0) ? 256u : *cap;
    while (new_cap < needed) {
        if (new_cap > hard_max / 2u) {
            new_cap = hard_max;
            break;
        }
        new_cap *= 2u;
    }
    if (new_cap > hard_max) {
        new_cap = hard_max;
    }
    uint8_t *next = realloc(*buf, (size_t)new_cap);
    if (!next) {
        return AURORA_HTTP_ERR_OOM;
    }
    *buf = next;
    *cap = new_cap;
    return 0;
}

static int has_bad_header_byte(const uint8_t *data, size_t len) {
    for (size_t i = 0; i < len; i++) {
        uint8_t c = data[i];
        if ((c < 0x20u && c != '\t') || c == 0x7fu) {
            return 1;
        }
    }
    return 0;
}

static int eq_ci_str(const uint8_t *a, size_t len, const char *lit) {
    size_t llen = strlen(lit);
    if (len != llen) return 0;
    for (size_t i = 0; i < len; i++) {
        uint8_t c = a[i];
        if (c >= 'A' && c <= 'Z') c = (uint8_t)(c + ('a' - 'A'));
        if (c != (uint8_t)lit[i]) return 0;
    }
    return 1;
}

static int on_message_begin(llhttp_t *ll) {
    AuroraHttpParser *p = (AuroraHttpParser *)ll->data;
    p->url_len = 0;
    p->hdr_len = 0;
    p->body_len = 0;
    p->header_count = 0;
    p->in_field = 0;
    p->in_value = 0;
    p->seen_host = 0;
    p->seen_transfer_encoding = 0;
    p->seen_content_length = 0;
    p->chunked_encoding = 0;
    p->headers_complete = 0;
    p->message_complete = 0;
    p->cur_name.off = 0;
    p->cur_name.len = 0;
    p->cur_value.off = 0;
    p->cur_value.len = 0;
    p->custom_err = 0;
    return 0;
}

static int on_url(llhttp_t *ll, const char *at, size_t len) {
    AuroraHttpParser *p = (AuroraHttpParser *)ll->data;
    if (len == 0) return 0;
    if (len > p->limits.max_url_bytes || p->url_len > p->limits.max_url_bytes - len) {
        p->custom_err = AURORA_HTTP_ERR_URI_TOO_LONG;
        return -1;
    }
    if (has_bad_header_byte((const uint8_t *)at, len)) {
        p->custom_err = AURORA_HTTP_ERR_BAD_REQUEST;
        return -1;
    }
    if (ensure_cap(&p->url_buf, &p->url_cap, p->url_len, len, p->limits.max_url_bytes) != 0) {
        p->custom_err = AURORA_HTTP_ERR_OOM;
        return -1;
    }
    memcpy(p->url_buf + p->url_len, at, len);
    p->url_len += len;
    return 0;
}

static int commit_current_header(AuroraHttpParser *p) {
    if (!p->in_field && !p->in_value) return 0;
    if (p->header_count >= p->max_headers) {
        p->custom_err = AURORA_HTTP_ERR_HDR_TOO_LARGE;
        return -1;
    }
    const uint8_t *name_ptr = p->hdr_buf ? (p->hdr_buf + p->cur_name.off) : (const uint8_t *)"";
    const uint8_t *val_ptr = p->hdr_buf ? (p->hdr_buf + p->cur_value.off) : (const uint8_t *)"";
    size_t name_len = p->cur_name.len;
    size_t val_len = p->cur_value.len;

    /* Reject duplicate Host header (RFC 9112 §3.2). */
    if (eq_ci_str(name_ptr, name_len, "host")) {
        if (p->seen_host) {
            p->custom_err = AURORA_HTTP_ERR_BAD_REQUEST;
            return -1;
        }
        p->seen_host = 1;
    } else if (eq_ci_str(name_ptr, name_len, "transfer-encoding")) {
        p->seen_transfer_encoding = 1;
        /* Only exact single "chunked" accepted in M1 (defends against obfuscated TE smuggling). */
        if (p->chunked_encoding || !eq_ci_str(val_ptr, val_len, "chunked")) {
            p->custom_err = AURORA_HTTP_ERR_BAD_REQUEST;
            return -1;
        }
        p->chunked_encoding = 1;
    } else if (eq_ci_str(name_ptr, name_len, "content-length")) {
        p->seen_content_length = 1;
    }

    p->headers[p->header_count].name = p->cur_name;
    p->headers[p->header_count].value = p->cur_value;
    p->header_count++;
    p->in_field = 0;
    p->in_value = 0;
    p->cur_name.off = 0;
    p->cur_name.len = 0;
    p->cur_value.off = 0;
    p->cur_value.len = 0;
    return 0;
}

static int on_header_field(llhttp_t *ll, const char *at, size_t len) {
    AuroraHttpParser *p = (AuroraHttpParser *)ll->data;
    if (p->in_value) {
        if (commit_current_header(p) != 0) return -1;
    }
    if (len == 0) return 0;
    if (p->header_count >= p->max_headers) {
        p->custom_err = AURORA_HTTP_ERR_HDR_TOO_LARGE;
        return -1;
    }
    if (len > p->limits.max_header_bytes || p->hdr_len > p->limits.max_header_bytes - len) {
        p->custom_err = AURORA_HTTP_ERR_HDR_TOO_LARGE;
        return -1;
    }
    if (has_bad_header_byte((const uint8_t *)at, len)) {
        p->custom_err = AURORA_HTTP_ERR_BAD_REQUEST;
        return -1;
    }
    if (ensure_cap(&p->hdr_buf, &p->hdr_cap, p->hdr_len, len, p->limits.max_header_bytes) != 0) {
        p->custom_err = AURORA_HTTP_ERR_OOM;
        return -1;
    }
    if (!p->in_field) {
        p->in_field = 1;
        p->cur_name.off = (uint32_t)p->hdr_len;
        p->cur_name.len = 0;
    }
    memcpy(p->hdr_buf + p->hdr_len, at, len);
    p->hdr_len += len;
    p->cur_name.len += (uint32_t)len;
    return 0;
}

static int on_header_value(llhttp_t *ll, const char *at, size_t len) {
    AuroraHttpParser *p = (AuroraHttpParser *)ll->data;
    if (!p->in_value) {
        p->in_value = 1;
        p->cur_value.off = (uint32_t)p->hdr_len;
        p->cur_value.len = 0;
    }
    if (len == 0) return 0;
    if (len > p->limits.max_header_bytes || p->hdr_len > p->limits.max_header_bytes - len) {
        p->custom_err = AURORA_HTTP_ERR_HDR_TOO_LARGE;
        return -1;
    }
    if (has_bad_header_byte((const uint8_t *)at, len)) {
        p->custom_err = AURORA_HTTP_ERR_BAD_REQUEST;
        return -1;
    }
    if (ensure_cap(&p->hdr_buf, &p->hdr_cap, p->hdr_len, len, p->limits.max_header_bytes) != 0) {
        p->custom_err = AURORA_HTTP_ERR_OOM;
        return -1;
    }
    memcpy(p->hdr_buf + p->hdr_len, at, len);
    p->hdr_len += len;
    p->cur_value.len += (uint32_t)len;
    return 0;
}

static int on_header_value_complete(llhttp_t *ll) {
    AuroraHttpParser *p = (AuroraHttpParser *)ll->data;
    return commit_current_header(p);
}

static int on_headers_complete(llhttp_t *ll) {
    AuroraHttpParser *p = (AuroraHttpParser *)ll->data;
    if (p->in_field || p->in_value) {
        if (commit_current_header(p) != 0) return -1;
    }
    /* Strict smuggling guard: reject simultaneous Transfer-Encoding + Content-Length. */
    if (p->seen_transfer_encoding && p->seen_content_length) {
        p->custom_err = AURORA_HTTP_ERR_BAD_REQUEST;
        return -1;
    }
    /* RFC 9112 §3.2: HTTP/1.1 requests MUST include exactly one Host header. */
    if (llhttp_get_http_major(ll) == 1 && llhttp_get_http_minor(ll) >= 1 && !p->seen_host) {
        p->custom_err = AURORA_HTTP_ERR_BAD_REQUEST;
        return -1;
    }
    /* RFC 9112 §6.1: Reject Transfer-Encoding in HTTP/1.0. */
    if (llhttp_get_http_major(ll) == 1 && llhttp_get_http_minor(ll) == 0 && p->seen_transfer_encoding) {
        p->custom_err = AURORA_HTTP_ERR_BAD_REQUEST;
        return -1;
    }
    /* Reject declared Content-Length exceeding max_body_bytes before buffering. */
    if (p->seen_content_length && ll->content_length > p->limits.max_body_bytes) {
        p->custom_err = AURORA_HTTP_ERR_BODY_TOO_LARGE;
        return -1;
    }
    /* Reject Upgrade requests safely until aurora.realtime exists. */
    if (llhttp_get_upgrade(ll)) {
        p->custom_err = AURORA_HTTP_ERR_BAD_REQUEST;
        return -1;
    }
    p->headers_complete = 1;
    return 0;
}

static int on_body(llhttp_t *ll, const char *at, size_t len) {
    AuroraHttpParser *p = (AuroraHttpParser *)ll->data;
    if (len == 0) return 0;
    if (len > p->limits.max_body_bytes || p->body_len > p->limits.max_body_bytes - len) {
        p->custom_err = AURORA_HTTP_ERR_BODY_TOO_LARGE;
        return -1;
    }
    if (ensure_cap(&p->body_buf, &p->body_cap, p->body_len, len, p->limits.max_body_bytes) != 0) {
        p->custom_err = AURORA_HTTP_ERR_OOM;
        return -1;
    }
    memcpy(p->body_buf + p->body_len, at, len);
    p->body_len += len;
    return 0;
}

static int on_message_complete(llhttp_t *ll) {
    AuroraHttpParser *p = (AuroraHttpParser *)ll->data;
    p->message_complete = 1;
    /* Pause so caller gets exact consumed offset for pipelined trailing bytes. */
    return HPE_PAUSED;
}

static uint32_t map_method(uint8_t m) {
    switch (m) {
        case HTTP_GET:     return AURORA_METHOD_GET;
        case HTTP_HEAD:    return AURORA_METHOD_HEAD;
        case HTTP_POST:    return AURORA_METHOD_POST;
        case HTTP_PUT:     return AURORA_METHOD_PUT;
        case HTTP_PATCH:   return AURORA_METHOD_PATCH;
        case HTTP_DELETE:  return AURORA_METHOD_DELETE;
        case HTTP_OPTIONS: return AURORA_METHOD_OPTIONS;
        default:           return AURORA_METHOD_OTHER;
    }
}

static void fill_meta(AuroraHttpParser *p, uint64_t consumed, AuroraHttpMeta *out_meta) {
    memset(out_meta, 0, sizeof(*out_meta));
    out_meta->method = map_method(llhttp_get_method(&p->ll));
    out_meta->http_major = llhttp_get_http_major(&p->ll);
    out_meta->http_minor = llhttp_get_http_minor(&p->ll);
    out_meta->keep_alive = llhttp_should_keep_alive(&p->ll) ? 1u : 0u;
    out_meta->has_body = (p->body_len > 0 || p->seen_content_length || p->seen_transfer_encoding) ? 1u : 0u;
    out_meta->header_count = p->header_count;
    out_meta->headers_complete = p->headers_complete ? 1u : 0u;
    out_meta->consumed = consumed;
    out_meta->url.off = 0;
    out_meta->url.len = (uint32_t)p->url_len;
    out_meta->body_len = p->body_len;

    uint32_t qpos = (uint32_t)p->url_len;
    if (p->url_buf) {
        for (uint32_t i = 0; i < (uint32_t)p->url_len; i++) {
            if (p->url_buf[i] == '?') {
                qpos = i;
                break;
            }
        }
    }
    out_meta->path.off = 0;
    out_meta->path.len = qpos;
    if (qpos < (uint32_t)p->url_len) {
        out_meta->query.off = qpos + 1u;
        out_meta->query.len = (uint32_t)p->url_len - (qpos + 1u);
    } else {
        out_meta->query.off = 0;
        out_meta->query.len = 0;
    }
}

AuroraHttpParser *aurora_http_new(const AuroraHttpLimits *limits) {
    if (!limits || limits->max_url_bytes == 0 || limits->max_header_bytes == 0 ||
        limits->max_headers == 0 || limits->max_headers > AURORA_MAX_HEADERS_HARD ||
        limits->max_url_bytes > UINT32_MAX || limits->max_header_bytes > UINT32_MAX) {
        return NULL;
    }
    AuroraHttpParser *p = calloc(1, sizeof(*p));
    if (!p) return NULL;
    p->limits = *limits;
    p->max_headers = limits->max_headers;
    p->headers = calloc(p->max_headers, sizeof(HeaderPair));
    if (!p->headers) {
        free(p);
        return NULL;
    }

    llhttp_settings_init(&p->settings);
    p->settings.on_message_begin = on_message_begin;
    p->settings.on_url = on_url;
    p->settings.on_header_field = on_header_field;
    p->settings.on_header_value = on_header_value;
    p->settings.on_header_value_complete = on_header_value_complete;
    p->settings.on_headers_complete = on_headers_complete;
    p->settings.on_body = on_body;
    p->settings.on_message_complete = on_message_complete;

    llhttp_init(&p->ll, HTTP_REQUEST, &p->settings);
    p->ll.data = p;
    /* All lenient flags remain 0 (strict RFC 9112 parsing). */
    return p;
}

void aurora_http_free(AuroraHttpParser *p) {
    if (!p) return;
    free(p->url_buf);
    free(p->hdr_buf);
    free(p->body_buf);
    free(p->headers);
    free(p);
}

void aurora_http_reset(AuroraHttpParser *p) {
    if (!p) return;
    p->url_len = 0;
    p->hdr_len = 0;
    p->body_len = 0;
    p->header_count = 0;
    p->in_field = 0;
    p->in_value = 0;
    p->seen_host = 0;
    p->seen_transfer_encoding = 0;
    p->seen_content_length = 0;
    p->chunked_encoding = 0;
    p->headers_complete = 0;
    p->message_complete = 0;
    p->custom_err = 0;
    llhttp_init(&p->ll, HTTP_REQUEST, &p->settings);
    p->ll.data = p;
}

int32_t aurora_http_feed(AuroraHttpParser *p, const uint8_t *data, uint64_t len,
                         AuroraHttpMeta *out_meta) {
    if (!p || !out_meta || (!data && len > 0)) {
        return AURORA_HTTP_ERR_INVALID_ARG;
    }
    if (len == 0) {
        fill_meta(p, 0, out_meta);
        return p->message_complete ? AURORA_HTTP_COMPLETE : AURORA_HTTP_INCOMPLETE;
    }
    llhttp_errno_t err = llhttp_execute(&p->ll, (const char *)data, (size_t)len);
    if (err == HPE_PAUSED && p->message_complete) {
        const char *pos = llhttp_get_error_pos(&p->ll);
        uint64_t consumed = len;
        if (pos >= (const char *)data && pos <= (const char *)data + len) {
            consumed = (uint64_t)(pos - (const char *)data);
        }
        /* Reject fragment marker '#' in origin-form request-target if not CONNECT. */
        for (uint64_t i = 0; i < p->url_len; i++) {
            if (p->url_buf[i] == '#') {
                return AURORA_HTTP_ERR_BAD_REQUEST;
            }
        }
        fill_meta(p, consumed, out_meta);
        return AURORA_HTTP_COMPLETE;
    }
    if (err == HPE_OK) {
        fill_meta(p, len, out_meta);
        return AURORA_HTTP_INCOMPLETE;
    }
    if (p->custom_err != 0) {
        return p->custom_err;
    }
    return AURORA_HTTP_ERR_BAD_REQUEST;
}

int32_t aurora_http_finish(AuroraHttpParser *p, AuroraHttpMeta *out_meta) {
    if (!p || !out_meta) return AURORA_HTTP_ERR_INVALID_ARG;
    llhttp_errno_t err = llhttp_finish(&p->ll);
    if (err == HPE_OK && p->message_complete) {
        fill_meta(p, 0, out_meta);
        return AURORA_HTTP_COMPLETE;
    }
    if (p->custom_err != 0) return p->custom_err;
    return AURORA_HTTP_ERR_BAD_REQUEST;
}

const uint8_t *aurora_http_url_ptr(const AuroraHttpParser *p, uint64_t *out_len) {
    if (!p) {
        if (out_len) *out_len = 0;
        return NULL;
    }
    if (out_len) *out_len = p->url_len;
    return p->url_buf;
}

const uint8_t *aurora_http_headers_buf_ptr(const AuroraHttpParser *p, uint64_t *out_len) {
    if (!p) {
        if (out_len) *out_len = 0;
        return NULL;
    }
    if (out_len) *out_len = p->hdr_len;
    return p->hdr_buf;
}

const uint8_t *aurora_http_body_ptr(const AuroraHttpParser *p, uint64_t *out_len) {
    if (!p) {
        if (out_len) *out_len = 0;
        return NULL;
    }
    if (out_len) *out_len = p->body_len;
    return p->body_buf;
}

int32_t aurora_http_get_header(const AuroraHttpParser *p, uint32_t idx,
                               AuroraHttpSpan *out_name, AuroraHttpSpan *out_value) {
    if (!p || !out_name || !out_value || idx >= p->header_count) {
        return 0;
    }
    *out_name = p->headers[idx].name;
    *out_value = p->headers[idx].value;
    return 1;
}

const char *aurora_http_error_name(int32_t code) {
    switch (code) {
        case AURORA_HTTP_ERR_BAD_REQUEST:    return "bad_request";
        case AURORA_HTTP_ERR_URI_TOO_LONG:   return "uri_too_long";
        case AURORA_HTTP_ERR_HDR_TOO_LARGE:  return "header_too_large";
        case AURORA_HTTP_ERR_BODY_TOO_LARGE: return "body_too_large";
        case AURORA_HTTP_ERR_OOM:            return "out_of_memory";
        case AURORA_HTTP_ERR_INVALID_ARG:    return "invalid_arg";
        default:                             return "ok";
    }
}

void aurora_http_shrink_buffers(AuroraHttpParser *p, uint64_t baseline_cap) {
    if (!p) return;
    if (baseline_cap == 0) baseline_cap = 4096u;
    if (p->body_cap > baseline_cap) {
        uint8_t *next = realloc(p->body_buf, (size_t)baseline_cap);
        if (next) {
            p->body_buf = next;
            p->body_cap = baseline_cap;
        }
    }
}
