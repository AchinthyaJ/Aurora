/* Bounded application parser regression driver. Check the adapter's return
 * contract across fragmented input and resets. */
#include "aurora_http.h"
#include <assert.h>
#include <stddef.h>

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t len) {
    const AuroraHttpLimits limits = {2048, 8192, 64, 0, 65536};
    AuroraHttpParser *parser = aurora_http_new(&limits);
    if (!parser) return 0;
    for (size_t pass = 0; pass < 2; ++pass) {
        AuroraHttpMeta meta = {0};
        size_t split = pass && len ? data[0] % len : len;
        int rc = aurora_http_feed(parser, data, split, &meta);
        if (rc == AURORA_HTTP_INCOMPLETE && split < len)
            rc = aurora_http_feed(parser, data + split, len - split, &meta);
        if (rc == AURORA_HTTP_COMPLETE) {
            assert(meta.body_len <= limits.max_body_bytes);
            assert(meta.header_count <= limits.max_headers);
            assert(meta.consumed <= len);
        }
        aurora_http_reset(parser);
    }
    aurora_http_free(parser);
    return 0;
}
