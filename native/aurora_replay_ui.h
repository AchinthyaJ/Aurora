/* Aurora Replay Phase 3 native recording core (ADR-020). GTK-free: window integration lives in
 * aurora_fusion.c. Screenshot bytes never reach disk unless the sanitiser accepted them. */
#ifndef AURORA_REPLAY_UI_H
#define AURORA_REPLAY_UI_H

#include <stddef.h>
#include <stdint.h>

#define AURORA_REPLAY_OK                0
#define AURORA_REPLAY_ERR_INVALID_ARG  -4001
#define AURORA_REPLAY_ERR_IO           -4002
#define AURORA_REPLAY_ERR_REFUSED      -4003
#define AURORA_REPLAY_ERR_LIMIT        -4004

#define AURORA_REPLAY_ACTION_NONE    0
#define AURORA_REPLAY_ACTION_TOGGLE  1
#define AURORA_REPLAY_ACTION_SHOT    2

#define AURORA_REPLAY_MAX_SHOTS        10u
#define AURORA_REPLAY_MAX_EVENTS     1000u
#define AURORA_REPLAY_MAX_PNG_BYTES  (4u * 1024u * 1024u)
#define AURORA_REPLAY_MAX_HELPER_OUT (4u * 1024u * 1024u + 1u)

typedef struct {
    int32_t enabled;            /* 0 = Replay compiled in but inactive; 0 everywhere = fully disabled */
    uint32_t debug_keyval;      /* GDK keyval for the recording toggle */
    uint32_t debug_mods;        /* GDK modifier mask required with it */
    uint32_t shot_keyval;       /* GDK keyval for a screenshot while recording */
    uint32_t shot_mods;
    uint32_t relevant_mods;     /* modifier bits that count (Shift, Control, Alt, Super); others are ignored */
    const char *session_root;   /* absolute directory; sessions are created 0700 inside it */
    const char *helper_python;  /* absolute path of the interpreter */
    const char *helper_script;  /* absolute path of replay_capture.py */
    const char *export_script;  /* absolute path of replay_export.py */
    const char *regions_json;   /* validated JSON list of sensitive rectangles, "[]" if none */
    const char *send_script;    /* absolute path of replay_send.py */
    int32_t auto_send;          /* 1 only when the developer turned on [replay] auto_send (ADR-020 amendment) */
    const char *report_url;     /* validated https:// endpoint, or NULL */
    int32_t disable_shots;
    int32_t disable_note;
} AuroraReplayConfig;

typedef struct {
    int recording;              /* 1 while recording */
    double started_ms;          /* monotonic start time, for event timestamps */
    char dir[512];              /* private session directory (empty when idle) */
    uint32_t events;
    uint32_t shots;
    uint32_t dropped_events;
    uint32_t samples;
    uint32_t refused_shots;
} AuroraReplaySession;

/* Classifies a key press. Only the focused application window reports key presses, so no global hook exists. */
int32_t aurora_replay_match(const AuroraReplayConfig *cfg, uint32_t keyval, uint32_t state, int32_t *action);

void aurora_replay_sample(AuroraReplaySession *s);

/* Starts a session: creates a 0700 directory under session_root and an empty 0600 events log. */
int32_t aurora_replay_session_open(const AuroraReplayConfig *cfg, AuroraReplaySession *s);

/* Appends one event as a JSON line. kind/status are restricted to fixed vocabularies; detail is sanitised. */
int32_t aurora_replay_event(AuroraReplaySession *s, const char *kind, const char *status, const char *detail);

/* Sends PNG bytes through the sanitiser; stores its output as shot-NNN.png (0600) only on success. */
int32_t aurora_replay_store_shot(const AuroraReplayConfig *cfg, AuroraReplaySession *s,
                                 const uint8_t *png, size_t len);

/* Stops recording and keeps the directory for review (finalisation runs in a separate helper). */
void aurora_replay_session_stop(AuroraReplaySession *s);

/* Writes the optional user note to description.txt (0600). Cleaned and size-limited to 4000 bytes. */
int32_t aurora_replay_write_note(AuroraReplaySession *s, const char *text);

/* Writes allowlisted runtime metadata JSON to session_meta.json (0600, max 8192 bytes). */
int32_t aurora_replay_write_meta(AuroraReplaySession *s, const char *json);

/* Split capture path (ADR-020). aurora_replay_sanitise is thread-safe and touches no session state, so the host
 * runs it on a worker thread. aurora_replay_commit_shot runs on the window thread and writes the file. */
int32_t aurora_replay_sanitise(const AuroraReplayConfig *cfg, const uint8_t *png, size_t len,
                               uint8_t **out, size_t *out_len);
int32_t aurora_replay_commit_shot(AuroraReplaySession *s, const uint8_t *clean, size_t clean_len);

/* Thread-safe export from plain values; the host may run it on a worker thread. */
int32_t aurora_replay_export_run(const AuroraReplayConfig *cfg, const char *dir, uint32_t dropped, uint32_t refused,
                                 int include_shots, char *out, size_t cap);

/* Sends an exported report to the developer's endpoint through replay_send.py. Only when auto_send is on.
 * Runs on a worker thread; the user is told the result. */
int32_t aurora_replay_send_run(const AuroraReplayConfig *cfg, const char *bundle_path);

/* Packages the stopped session into <session>/report.aurbug through replay_export.py. Writes the path to out
 * (cap bytes). Returns AURORA_REPLAY_OK only when the helper accepted the session. */
int32_t aurora_replay_export(const AuroraReplayConfig *cfg, AuroraReplaySession *s, int include_shots,
                             char *out, size_t cap);

/* Removes the session directory and everything in it (cancel or delete). */
int32_t aurora_replay_session_delete(AuroraReplaySession *s);

#endif /* AURORA_REPLAY_UI_H */
