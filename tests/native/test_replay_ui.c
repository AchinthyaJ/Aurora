/* Native tests for the Replay recording core (ADR-020). Built and run by tests/unit/test_native_replay.py.
 * argv: <python3> <replay_capture.py> <valid.png> <non-png file> */
#include "../../native/aurora_replay_ui.h"

#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int failures = 0;
#define CHECK(cond, msg) do { if (!(cond)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, msg); failures++; } } while (0)

static const uint32_t KEY_F6 = 0xffc3, KEY_F10 = 0xffc7;
static const uint32_t MOD_SHIFT = 1u << 0, MOD_SUPER = 1u << 26, MOD_LOCK = 1u << 1;
static const uint32_t RELEVANT = (1u << 0) | (1u << 2) | (1u << 3) | (1u << 26);

static int file_exists(const char *p) { struct stat st; return lstat(p, &st) == 0; }
static mode_t mode_of(const char *p) { struct stat st; return lstat(p, &st) == 0 ? (st.st_mode & 0777) : 0; }

static void load_png(const char *path, uint8_t **buf, size_t *len) {
    FILE *f = fopen(path, "rb");
    if (!f) { *buf = NULL; *len = 0; return; }
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    *buf = malloc((size_t)n);
    *len = fread(*buf, 1, (size_t)n, f);
    fclose(f);
}

int main(int argc, char **argv) {
    if (argc != 6) { fprintf(stderr, "usage: test_replay_ui <python> <capture.py> <valid.png> <junk> <export.py>\n"); return 2; }
    char root[] = "/tmp/aurora-rui-test-XXXXXX";
    if (!mkdtemp(root)) return 2;
    chmod(root, 0700);

    AuroraReplayConfig cfg = {
        .enabled = 1, .debug_keyval = KEY_F6, .debug_mods = MOD_SHIFT | MOD_SUPER,
        .shot_keyval = KEY_F10, .shot_mods = 0, .relevant_mods = RELEVANT,
        .session_root = root, .helper_python = argv[1], .helper_script = argv[2], .export_script = argv[5],
        .regions_json = "[]",
    };

    /* 1. Shortcut matching: exact modifiers, Caps Lock ignored, disabled config inert. */
    int32_t act = -1;
    aurora_replay_match(&cfg, KEY_F6, MOD_SHIFT | MOD_SUPER, &act);
    CHECK(act == AURORA_REPLAY_ACTION_TOGGLE, "debug shortcut toggles");
    aurora_replay_match(&cfg, KEY_F6, MOD_SHIFT | MOD_SUPER | MOD_LOCK, &act);
    CHECK(act == AURORA_REPLAY_ACTION_TOGGLE, "Caps Lock does not defeat the shortcut");
    aurora_replay_match(&cfg, KEY_F6, MOD_SHIFT, &act);
    CHECK(act == AURORA_REPLAY_ACTION_NONE, "partial modifiers do not match");
    aurora_replay_match(&cfg, KEY_F10, 0, &act);
    CHECK(act == AURORA_REPLAY_ACTION_SHOT, "bare F10 is the screenshot key");
    AuroraReplayConfig off = cfg; off.enabled = 0;
    aurora_replay_match(&off, KEY_F6, MOD_SHIFT | MOD_SUPER, &act);
    CHECK(act == AURORA_REPLAY_ACTION_NONE, "disabled Replay never matches");

    /* 2. Unsafe roots are refused: group/other-readable directories are not used. */
    char open_root[] = "/tmp/aurora-rui-open-XXXXXX";
    mkdtemp(open_root);
    chmod(open_root, 0755);
    AuroraReplayConfig bad = cfg; bad.session_root = open_root;
    AuroraReplaySession s = {0};
    CHECK(aurora_replay_session_open(&bad, &s) == AURORA_REPLAY_ERR_REFUSED, "world-readable root refused");
    rmdir(open_root);

    /* 3. Session: 0700 directory, 0600 event log, delete removes everything. */
    CHECK(aurora_replay_session_open(&cfg, &s) == AURORA_REPLAY_OK, "session opens");
    CHECK(s.recording == 1, "recording flag set");
    CHECK(mode_of(s.dir) == 0700, "session directory is 0700");
    char events[700]; snprintf(events, sizeof(events), "%s/events.jsonl", s.dir);
    CHECK(mode_of(events) == 0600, "events log is 0600");

    /* 4. Events: valid lines, invalid vocabulary rejected, detail sanitised, bounded. */
    CHECK(aurora_replay_event(&s, "lifecycle", "COMPLETED", "page \"ready\"\n\\ok") == AURORA_REPLAY_OK, "event accepted");
    CHECK(aurora_replay_event(&s, "Bad Kind", "COMPLETED", "x") == AURORA_REPLAY_ERR_INVALID_ARG, "bad kind refused");
    CHECK(aurora_replay_event(&s, "ipc", "MAYBE", "x") == AURORA_REPLAY_ERR_INVALID_ARG, "bad status refused");
    for (uint32_t i = 0; i < AURORA_REPLAY_MAX_EVENTS; i++) {
        aurora_replay_event(&s, "lifecycle", "COMPLETED", "fill");
    }
    CHECK(s.dropped_events > 0, "events beyond the limit are dropped and counted");

    /* 5. Screenshots: junk is refused and nothing is stored; a real PNG is sanitised and stored 0600. */
    uint8_t *junk; size_t junk_len; load_png(argv[4], &junk, &junk_len);
    CHECK(junk != NULL, "junk fixture readable");
    CHECK(aurora_replay_store_shot(&cfg, &s, junk, junk_len) == AURORA_REPLAY_ERR_REFUSED, "non-PNG refused by sanitiser");
    char shot1[700]; snprintf(shot1, sizeof(shot1), "%s/shot-001.png", s.dir);
    CHECK(!file_exists(shot1), "refused image leaves no file");
    CHECK(s.refused_shots == 1, "refusal counted");
    free(junk);

    uint8_t *png; size_t png_len; load_png(argv[3], &png, &png_len);
    CHECK(png != NULL && png_len > 0, "PNG fixture readable");
    CHECK(aurora_replay_store_shot(&cfg, &s, png, png_len) == AURORA_REPLAY_OK, "valid PNG stored");
    CHECK(file_exists(shot1), "shot-001.png exists");
    CHECK(mode_of(shot1) == 0600, "stored screenshot is 0600");
    CHECK(s.shots == 1, "shot counted");
    free(png);

    /* 5b. Note: control characters dropped, newline kept, 0600, and never cut inside a UTF-8 character. */
    CHECK(aurora_replay_write_note(&s, "ok\x07 caf\xc3\xa9\nline") == AURORA_REPLAY_OK, "note written");
    /* 5c. Session metadata: 0600, valid JSON kept, control bytes rejected. */
    CHECK(aurora_replay_write_meta(&s, "{\"schema\":1,\"framework\":\"Aurora Fusion\"}") == AURORA_REPLAY_OK, "meta written");
    char meta_path[700]; snprintf(meta_path, sizeof(meta_path), "%s/session_meta.json", s.dir);
    CHECK(mode_of(meta_path) == 0600, "meta is 0600");
    CHECK(aurora_replay_write_meta(&s, "{\"bad\":\x07 1}") == AURORA_REPLAY_ERR_INVALID_ARG, "meta rejects control chars");
    /* 5d. Resource sample emits extended process counters alongside legacy fields. */
    aurora_replay_sample(&s);
    char res_path[700]; snprintf(res_path, sizeof(res_path), "%s/resources.jsonl", s.dir);
    FILE *rf = fopen(res_path, "rb");
    char rbuf[512] = {0};
    size_t rlen = rf ? fread(rbuf, 1, sizeof(rbuf) - 1, rf) : 0;
    if (rf) fclose(rf);
    CHECK(rlen > 0 && strstr(rbuf, "\"user_cpu_ms\":") != NULL && strstr(rbuf, "\"threads\":") != NULL && strstr(rbuf, "\"fds\":") != NULL,
          "resource sample includes extended counters");
    char note_path[700]; snprintf(note_path, sizeof(note_path), "%s/description.txt", s.dir);
    CHECK(mode_of(note_path) == 0600, "note is 0600");
    FILE *nf = fopen(note_path, "rb");
    char nbuf[64] = {0};
    size_t nlen = nf ? fread(nbuf, 1, sizeof(nbuf) - 1, nf) : 0;
    if (nf) fclose(nf);
    CHECK(nlen == strlen("ok caf\xc3\xa9\nline") && memcmp(nbuf, "ok caf\xc3\xa9\nline", nlen) == 0, "control characters dropped");
    char long_note[4010];
    memset(long_note, 'a', 3999);
    long_note[3999] = '\xc3'; long_note[4000] = '\xa9'; long_note[4001] = '\0';   /* 4000 bytes ends mid-character */
    CHECK(aurora_replay_write_note(&s, long_note) == AURORA_REPLAY_OK, "long note written");
    nf = fopen(note_path, "rb");
    char big[4100];
    nlen = nf ? fread(big, 1, sizeof(big), nf) : 0;
    if (nf) fclose(nf);
    CHECK(nlen == 3999, "note cut before the incomplete character");
    CHECK(aurora_replay_write_note(&s, NULL) == AURORA_REPLAY_OK, "empty note writes nothing");

    /* 6. Export: refused while recording, packaged after stop with 0600 permissions and the AURBUG1 magic. */
    char exported[700];
    CHECK(aurora_replay_export(&cfg, &s, 0, exported, sizeof(exported)) == AURORA_REPLAY_ERR_INVALID_ARG,
          "export refused while still recording");
    aurora_replay_session_stop(&s);
    CHECK(s.recording == 0, "stop clears recording flag");
    CHECK(aurora_replay_export(&cfg, &s, 0, exported, sizeof(exported)) == AURORA_REPLAY_OK, "export succeeds after stop");
    CHECK(mode_of(exported) == 0600, "export is 0600");
    FILE *ef = fopen(exported, "rb");
    char magic[8] = {0};
    if (ef) { CHECK(fread(magic, 1, 8, ef) == 8, "export readable"); fclose(ef); }
    CHECK(memcmp(magic, "AURBUG1\n", 8) == 0, "export carries the AURBUG1 magic");
    CHECK(aurora_replay_session_delete(&s) == AURORA_REPLAY_OK, "delete succeeds");
    CHECK(!file_exists(shot1), "screenshot removed on delete");
    CHECK(s.dir[0] == '\0', "session cleared after delete");

    rmdir(root);
    if (failures) {
        fprintf(stderr, "%d native replay UI check(s) failed\n", failures);
        return 1;
    }
    printf("ALL NATIVE REPLAY UI CHECKS PASSED\n");
    return 0;
}
