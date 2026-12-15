#include "lighthouse.hpp"

#include <algorithm>

#include "esp_check.h"

namespace {
constexpr char kTag[] = "lighthouse";
}

LighthouseLight::~LighthouseLight() {
    initialized_.store(false); command_subscription_.reset();
    if (timer_) {
        (void)esp_timer_stop_blocking(timer_, portMAX_DELAY);
        (void)esp_timer_delete(timer_);
    }
    timer_ = nullptr;
    (void)ledc_stop(LEDC_LOW_SPEED_MODE, config_.backup_pwm_channel, 0);
}

esp_err_t LighthouseLight::begin() {
    if (initialized_.load() || !config_.adc || config_.backup_pwm_hz == 0 ||
        config_.sample_period_ms == 0) return ESP_ERR_INVALID_ARG;
    if (config_.ldr_max <= config_.ldr_min) {
        faults_.raise(FaultCode::LighthouseInvalidLdrRange); return ESP_ERR_INVALID_ARG;
    }
    faults_.clear(FaultCode::LighthouseInvalidLdrRange);
    const adc_oneshot_chan_cfg_t adc{.atten = ADC_ATTEN_DB_12, .bitwidth = ADC_BITWIDTH_DEFAULT};
    ESP_RETURN_ON_ERROR(adc_oneshot_config_channel(config_.adc, config_.ldr_channel, &adc),
                        kTag, "LDR ADC");
    const gpio_config_t gpio{.pin_bit_mask = (1ULL << config_.main_feedback_gpio) |
        (1ULL << config_.secondary_feedback_gpio), .mode = GPIO_MODE_INPUT,
        .pull_up_en = GPIO_PULLUP_DISABLE, .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE};
    ESP_RETURN_ON_ERROR(gpio_config(&gpio), kTag, "feedback GPIO");
    const ledc_timer_config_t timer{.speed_mode = LEDC_LOW_SPEED_MODE,
        .duty_resolution = LEDC_TIMER_10_BIT, .timer_num = config_.backup_pwm_timer,
        .freq_hz = config_.backup_pwm_hz, .clk_cfg = LEDC_AUTO_CLK, .deconfigure = false};
    ESP_RETURN_ON_ERROR(ledc_timer_config(&timer), kTag, "backup timer");
    const ledc_channel_config_t channel{.gpio_num = config_.backup_pwm_gpio,
        .speed_mode = LEDC_LOW_SPEED_MODE, .channel = config_.backup_pwm_channel,
        .intr_type = LEDC_INTR_DISABLE, .timer_sel = config_.backup_pwm_timer, .duty = 0,
        .hpoint = 0, .sleep_mode = LEDC_SLEEP_MODE_NO_ALIVE_NO_PD, .flags = {},
        .deconfigure = false};
    ESP_RETURN_ON_ERROR(ledc_channel_config(&channel), kTag, "backup channel");
    const esp_timer_create_args_t args{.callback = onTimer, .arg = this,
        .dispatch_method = ESP_TIMER_TASK, .name = "lh_tick", .skip_unhandled_events = false};
    ESP_RETURN_ON_ERROR(esp_timer_create(&args, &timer_), kTag, "lighthouse timer");
    initialized_.store(true);
    ESP_RETURN_ON_ERROR(subscribeEvent<LighthouseCommand>(EventId::LighthouseCommand,
        [this](const LighthouseCommand& c) { (void)applyCommand(c); }, command_subscription_),
                        kTag, "lighthouse commands");
    return esp_timer_start_periodic(timer_, config_.sample_period_ms * 1000ULL);
}

void LighthouseLight::onTimer(void* arg) { static_cast<LighthouseLight*>(arg)->tick(); }

void LighthouseLight::tick() {
    if (!initialized_.load()) return;
    const bool main = gpio_get_level(config_.main_feedback_gpio);
    const bool secondary = gpio_get_level(config_.secondary_feedback_gpio);
    main_led_ok.update(main); secondary_led_ok.update(secondary);
    faults_.observe(FaultCode::LighthouseBothFeedbackOff, !main && !secondary);
    if (backup_.load()) {
        int raw = 0;
        if (adc_oneshot_read(config_.adc, config_.ldr_channel, &raw) != ESP_OK)
            faults_.raise(FaultCode::LighthouseLdrReadFailed);
        else {
            faults_.clear(FaultCode::LighthouseLdrReadFailed);
            ldr.update(static_cast<uint16_t>((std::clamp(raw, 0, 4095) * UINT16_MAX + 2047U) / 4095U));
        }
    }
    (void)syncOutput();
}

esp_err_t LighthouseLight::applyCommand(const LighthouseCommand& command) {
    if (!initialized_.load()) return ESP_ERR_INVALID_STATE;
    if (command.type == LighthouseCommandType::SetFogOverride) fog_.store(command.enabled);
    else if (command.type == LighthouseCommandType::SetBackupOverride) backup_.store(command.enabled);
    else return ESP_ERR_INVALID_ARG;
    return syncOutput();
}

esp_err_t LighthouseLight::syncOutput() {
    if (!fog_.load() && !backup_.load())
        return ledc_stop(LEDC_LOW_SPEED_MODE, config_.backup_pwm_channel, 0);
    const uint16_t value = std::clamp<uint16_t>(ldr.valueOr(0), config_.ldr_min, config_.ldr_max);
    const uint32_t duty = fog_.load() ? 1023U :
        (static_cast<uint32_t>(value - config_.ldr_min) * 1023U) /
        (config_.ldr_max - config_.ldr_min);
    return ledc_set_duty_and_update(LEDC_LOW_SPEED_MODE, config_.backup_pwm_channel,
                                     std::min<uint32_t>(duty, 1023U), 0);
}
