#pragma once

/* Week 13: on-device (target-side) inference via esp-dl.
 *
 * Loads the sibling course's verified cat/dog MobileNetV2 .espdl model from
 * the SD card and classifies the SAME frame that a capture_photo task just
 * uploaded.  Everything here runs ON THE ESP32-S3; results are labelled
 * run_location="device" and reported to the collector.  When the SD card or
 * model is missing the module reports "unavailable" - it never falls back to
 * pretending a PC result came from the board.
 */

#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    bool ready;                 /* model loaded and usable */
    char status[32];            /* "ready" | "no_sdcard" | "model_load_failed" | "disabled" */
    char model_version[64];
} local_infer_state_t;

typedef struct {
    char label[16];
    float score;                /* softmax score, uncalibrated */
    int64_t infer_us;           /* pure inference time on device */
} local_infer_result_t;

/* Mount SD (once) and load the model.  Safe to call when hardware is absent;
 * returns false and fills state->status in that case. */
bool local_infer_init(local_infer_state_t *state);

/* Classify a 24-bit top-down BMP (the firmware's photo format).
 * Returns false on any failure; never fabricates a label. */
bool local_infer_bmp(const uint8_t *bmp, size_t len, local_infer_result_t *out);

void local_infer_get_state(local_infer_state_t *state);

#ifdef __cplusplus
}
#endif