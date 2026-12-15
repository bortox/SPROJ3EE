#pragma once

#include <atomic>
#include <cstdint>

#include "driver/gpio.h"
#include "driver/ledc.h"
#include "esp_err.h"
#include "esp_timer.h"

#include "event_bus.hpp"
#include "fault_manager.hpp"
#include "signal.hpp"

class Servo {
public:
    struct Config {
        gpio_num_t pwm_gpio{}; ledc_channel_t pwm_channel{LEDC_CHANNEL_1};
        ledc_timer_t pwm_timer{LEDC_TIMER_1}; uint32_t pwm_frequency_hz{50};
        ledc_timer_bit_t duty_resolution{LEDC_TIMER_14_BIT};
        float min_angle_deg{0.0F}, max_angle_deg{180.0F};
        uint32_t min_pulse_us{500}, max_pulse_us{2500};
        float travel_ms_per_deg{3.5F}; uint32_t settle_margin_ms{30};
    };
    Servo(const Config& c, FaultManager& f) : config_(c), faults_(f) {}
    ~Servo();
    Servo(const Servo&) = delete;
    Servo& operator=(const Servo&) = delete;
    esp_err_t begin();
    esp_err_t setAngle(float angle_deg);
    Signal<float> angle;
private:
    static void onMoveTimer(void*);
    void completeMovement();
    uint32_t angleToDuty(float) const;
    Config config_; FaultManager& faults_; EventSubscription command_subscription_;
    esp_timer_handle_t move_timer_{};
    std::atomic<float> current_angle_deg_{0.0F}, target_angle_deg_{0.0F};
    std::atomic<uint32_t> move_gen_{0};
    bool initialized_{false};
};
