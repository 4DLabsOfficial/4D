#ifndef SPLAT_CANONICAL_MEDIA_KIT_H
#define SPLAT_CANONICAL_MEDIA_KIT_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

// Callbacks are synchronous. Returning nonzero stops processing without
// changing the source. JPEG bytes are valid only for the callback duration.
typedef int (*sc_frame_score_cb)(void *, int64_t, int64_t, int, int, double);
typedef int (*sc_frame_jpeg_cb)(void *, int64_t, int64_t, int, int, int, int, const uint8_t *, size_t);
int sc_score_video(const char *, sc_frame_score_cb, void *, char *, size_t);
int sc_export_video(const char *, const int64_t *, size_t, sc_frame_jpeg_cb, void *, char *, size_t);
const char *sc_media_version(void);

#ifdef __cplusplus
}
#endif
#endif
