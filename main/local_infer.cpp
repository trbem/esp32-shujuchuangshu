/* Week 13 target-side inference.  See local_infer.h for the contract.
 *
 * Reuses the sibling course's verified pipeline (extensions/03_catdog_static_infer):
 * SD-card .espdl model + esp-dl ClsImpl with ImageNet mean/std.  The input here
 * is the firmware's own 240x240 24-bit BMP, converted to RGB888 in PSRAM -
 * no JPEG decode needed because the S3 has no JPEG encoder.
 */

#include <cstring>
#include <array>

#include "local_infer.h"

#include "dl_cls_base.hpp"
#include "dl_cls_postprocessor.hpp"
#include "dl_image_preprocessor.hpp"
#include "dl_model_base.hpp"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_vfs_fat.h"
#include "driver/sdmmc_host.h"
#include "sdmmc_cmd.h"

static const char *TAG = "local_infer";
static constexpr const char *kModelPath = "/sdcard/models/s3/catdog_mobilenet_v2.espdl";

/* ESP32-S3-EYE SD pins (same as the sibling course's voice_common). */
#define SD_CLK GPIO_NUM_39
#define SD_CMD GPIO_NUM_38
#define SD_D0  GPIO_NUM_40

namespace {

const char *kLabels[] = {"cat", "dog"};

class TwoClassPostprocessor : public dl::cls::ClsPostprocessor {
public:
    explicit TwoClassPostprocessor(dl::Model *model) :
        dl::cls::ClsPostprocessor(model, 2, 0.0f, true, "")
    {
        m_cat_names = kLabels;
    }
};

class Classifier : public dl::cls::ClsImpl {
public:
    bool ready = false;
    explicit Classifier(const char *path)
    {
        static const std::array<float, 3> kMean = {0.485f * 255, 0.456f * 255, 0.406f * 255};
        static const std::array<float, 3> kStd = {0.229f * 255, 0.224f * 255, 0.225f * 255};
        m_model = new dl::Model(path, fbs::MODEL_LOCATION_IN_SDCARD);
        if (m_model->get_inputs().empty() || m_model->get_outputs().empty()) {
            ESP_LOGE(TAG, "model has no input/output tensors");
            return;
        }
        m_model->minimize();
        m_image_preprocessor = new dl::image::ImagePreprocessor(m_model, kMean, kStd);
        m_postprocessor = new TwoClassPostprocessor(m_model);
        ready = true;
    }
};

Classifier *s_classifier = nullptr;
bool s_sd_mounted = false;
local_infer_state_t s_state = {.ready = false, .status = "disabled", .model_version = ""};

bool mount_sd()
{
    if (s_sd_mounted) return true;
    esp_vfs_fat_sdmmc_mount_config_t mount_config = {};
    mount_config.format_if_mount_failed = false;
    mount_config.max_files = 4;
    mount_config.allocation_unit_size = 16 * 1024;
    sdmmc_host_t host = SDMMC_HOST_DEFAULT();
    sdmmc_slot_config_t slot = SDMMC_SLOT_CONFIG_DEFAULT();
    slot.width = 1;
    slot.clk = SD_CLK;
    slot.cmd = SD_CMD;
    slot.d0 = SD_D0;
    slot.flags |= SDMMC_SLOT_FLAG_INTERNAL_PULLUP;
    sdmmc_card_t *card = nullptr;
    esp_err_t err = esp_vfs_fat_sdmmc_mount("/sdcard", &host, &slot, &mount_config, &card);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "SD mount failed: %s", esp_err_to_name(err));
        return false;
    }
    s_sd_mounted = true;
    return true;
}

} // namespace

extern "C" bool local_infer_init(local_infer_state_t *state)
{
#ifndef CONFIG_SENSOR_DASH_LOCAL_INFER
    snprintf(s_state.status, sizeof(s_state.status), "disabled");
    if (state) *state = s_state;
    return false;
#else
    if (s_classifier && s_classifier->ready) {
        if (state) *state = s_state;
        return true;
    }
    if (!mount_sd()) {
        snprintf(s_state.status, sizeof(s_state.status), "no_sdcard");
        if (state) *state = s_state;
        return false;
    }
    s_classifier = new Classifier(kModelPath);
    if (!s_classifier->ready) {
        snprintf(s_state.status, sizeof(s_state.status), "model_load_failed");
        delete s_classifier;
        s_classifier = nullptr;
        if (state) *state = s_state;
        return false;
    }
    s_state.ready = true;
    snprintf(s_state.status, sizeof(s_state.status), "ready");
    snprintf(s_state.model_version, sizeof(s_state.model_version), "catdog_mobilenet_v2.espdl");
    ESP_LOGI(TAG, "target-side model ready: %s", kModelPath);
    if (state) *state = s_state;
    return true;
#endif
}

extern "C" bool local_infer_bmp(const uint8_t *bmp, size_t len, local_infer_result_t *out)
{
#ifdef CONFIG_SENSOR_DASH_LOCAL_INFER
    if (!s_classifier || !s_classifier->ready || !bmp || !out) return false;
    if (len < 54 || bmp[0] != 'B' || bmp[1] != 'M') return false;
    int32_t width, height_raw;
    uint32_t offset;
    memcpy(&width, bmp + 18, 4);
    memcpy(&height_raw, bmp + 22, 4);
    memcpy(&offset, bmp + 10, 4);
    if (width <= 0 || height_raw == 0) return false;
    const int32_t height = height_raw < 0 ? -height_raw : height_raw;
    const bool top_down = height_raw < 0;
    const size_t stride = (size_t(width) * 3 + 3) & ~size_t(3);
    if (len < offset + stride * height) return false;

    /* BMP is BGR bottom-up (or top-down); build a packed RGB888 img_t. */
    const size_t px_count = size_t(width) * height;
    auto *rgb = static_cast<uint8_t *>(heap_caps_malloc(px_count * 3, MALLOC_CAP_SPIRAM));
    if (!rgb) return false;
    for (int32_t y = 0; y < height; ++y) {
        const int32_t src_y = top_down ? y : height - 1 - y;
        const uint8_t *row = bmp + offset + size_t(src_y) * stride;
        uint8_t *dst = rgb + size_t(y) * width * 3;
        for (int32_t x = 0; x < width; ++x) {
            dst[x * 3 + 0] = row[x * 3 + 2];
            dst[x * 3 + 1] = row[x * 3 + 1];
            dst[x * 3 + 2] = row[x * 3 + 0];
        }
    }
    dl::image::img_t image = {};
    image.data = rgb;
    image.width = static_cast<uint16_t>(width);
    image.height = static_cast<uint16_t>(height);
    image.pix_type = dl::image::DL_IMAGE_PIX_TYPE_RGB888;
    const int64_t start = esp_timer_get_time();
    auto &results = s_classifier->run(image);
    const int64_t infer_us = esp_timer_get_time() - start;
    heap_caps_free(rgb);
    if (results.empty()) return false;
    const auto &top1 = results.front();
    snprintf(out->label, sizeof(out->label), "%s", top1.cat_name);
    out->score = top1.score;
    out->infer_us = infer_us;
    ESP_LOGI(TAG, "device inference: %s score=%.4f infer=%lld us", out->label, out->score,
             (long long)infer_us);
    return true;
#else
    (void)bmp; (void)len; (void)out;
    return false;
#endif
}

extern "C" void local_infer_get_state(local_infer_state_t *state)
{
    if (state) *state = s_state;
}