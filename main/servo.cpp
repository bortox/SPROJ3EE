#include "servo.hpp"

#include <algorithm>
#include <cmath>

#include "esp_check.h"

namespace {
constexpr char kTag[] = "servo";
}

Servo::~Servo() {
    initialized_ = false;
    if (move_timer_) (void)esp_timer_stop_blocking(move_timer_, portMAX_DELAY);
    command_subscription_.reset();
    if (move_timer_) (void)esp_timer_delete(move_timer_);
    (void)ledc_stop(LEDC_LOW_SPEED_MODE, config_.pwm_channel, 0);
    move_timer_ = nullptr;
}

esp_err_t Servo::begin() {
    if (initialized_ || config_.pwm_frequency_hz == 0 ||
        config_.max_angle_deg <= config_.min_angle_deg ||
        config_.max_pulse_us <= config_.min_pulse_us || config_.travel_ms_per_deg <= 0.0F)
        return ESP_ERR_INVALID_ARG;
    const ledc_timer_config_t timer{.speed_mode = LEDC_LOW_SPEED_MODE,
        .duty_resolution = config_.duty_resolution, .timer_num = config_.pwm_timer,
        .freq_hz = config_.pwm_frequency_hz, .clk_cfg = LEDC_AUTO_CLK, .deconfigure = false};
    ESP_RETURN_ON_ERROR(ledc_timer_config(&timer), kTag, "servo timer");
    const ledc_channel_config_t channel{.gpio_num = config_.pwm_gpio,
        .speed_mode = LEDC_LOW_SPEED_MODE, .channel = config_.pwm_channel,
        .intr_type = LEDC_INTR_DISABLE, .timer_sel = config_.pwm_timer, .duty = 0, .hpoint = 0,
        .sleep_mode = LEDC_SLEEP_MODE_NO_ALIVE_NO_PD, .flags = {}, .deconfigure = false};
    ESP_RETURN_ON_ERROR(ledc_channel_config(&channel), kTag, "servo channel");
    const esp_timer_create_args_t args{.callback = onMoveTimer, .arg = this,
        .dispatch_method = ESP_TIMER_TASK, .name = "servo_move", .skip_unhandled_events = false};
    ESP_RETURN_ON_ERROR(esp_timer_create(&args, &move_timer_), kTag, "servo timer");
    initialized_ = true;
    return subscribeEvent<ServoCommand>(EventId::ServoCommand,
        [this](const ServoCommand& c) { (void)setAngle(c.angle_deg); }, command_subscription_);
}

esp_err_t Servo::setAngle(float value) {
    if (!initialized_) return ESP_ERR_INVALID_STATE;
    const bool invalid = !std::isfinite(value) || value < config_.min_angle_deg ||
                         value > config_.max_angle_deg;
    if (invalid) faults_.raise(FaultCode::ServoInvalidAngle);
    else faults_.clear(FaultCode::ServoInvalidAngle);
    const float clamped = std::clamp(std::isfinite(value) ? value : config_.min_angle_deg,
                                     config_.min_angle_deg, config_.max_angle_deg);
    (void)esp_timer_stop_blocking(move_timer_, portMAX_DELAY);
    const uint32_t generation = move_gen_.fetch_add(1) + 1;
    const float current = current_angle_deg_.load(); target_angle_deg_.store(clamped);
    ESP_RETURN_ON_ERROR(ledc_set_duty_and_update(LEDC_LOW_SPEED_MODE, config_.pwm_channel,
        angleToDuty(clamped), 0), kTag, "servo duty");
    const float delta = std::fabs(clamped - current);
    if (delta < 0.1F) {
        current_angle_deg_.store(clamped); angle.update(clamped);
        (void)publishEvent(EventId::ServoMovementCompleted, ServoMovementCompleted{clamped});
        return ESP_OK;
    }
    const auto us = static_cast<uint64_t>((delta * config_.travel_ms_per_deg +
                                            config_.settle_margin_ms) * 1000.0F);
    if (generation != move_gen_.load()) return ESP_OK;
    return esp_timer_start_once(move_timer_, us);
}

void Servo::onMoveTimer(void* arg) { static_cast<Servo*>(arg)->completeMovement(); }

void Servo::completeMovement() {
    uint32_t generation = move_gen_.load();
    if (!generation || !move_gen_.compare_exchange_strong(generation, generation + 1)) return;
    const float reached = target_angle_deg_.load();
    current_angle_deg_.store(reached); angle.update(reached);
    (void)publishEvent(EventId::ServoMovementCompleted, ServoMovementCompleted{reached});
}

uint32_t Servo::angleToDuty(float value) const {
    const float pulse = config_.min_pulse_us + (value - config_.min_angle_deg) *
        (config_.max_pulse_us - config_.min_pulse_us) /
        (config_.max_angle_deg - config_.min_angle_deg);
    const uint64_t max = (1ULL << static_cast<unsigned>(config_.duty_resolution)) - 1;
    return static_cast<uint32_t>(std::clamp(pulse * max /
        (1'000'000.0F / config_.pwm_frequency_hz), 0.0F, static_cast<float>(max)));
}
