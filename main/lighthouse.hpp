#pragma once

#include <atomic>
#include <cstdint>

#include "driver/gpio.h"
#include "driver/ledc.h"
#include "esp_adc/adc_oneshot.h"
#include "esp_err.h"
#include "esp_timer.h"

#include "event_bus.hpp"
#include "fault_manager.hpp"
#include "signal.hpp"

class LighthouseLight {
public:
    struct Config {
        adc_oneshot_unit_handle_t adc{}; adc_channel_t ldr_channel{};
        uint16_t ldr_min{0}, ldr_max{65535};
        gpio_num_t main_feedback_gpio{}, secondary_feedback_gpio{};
        gpio_num_t backup_pwm_gpio{}; ledc_channel_t backup_pwm_channel{LEDC_CHANNEL_0};
        ledc_timer_t backup_pwm_timer{LEDC_TIMER_0}; uint32_t backup_pwm_hz{1000};
        uint32_t sample_period_ms{200};
    };
    LighthouseLight(const Config& c, FaultManager& f) : config_(c), faults_(f) {}
    ~LighthouseLight();
    LighthouseLight(const LighthouseLight&) = delete;
    LighthouseLight& operator=(const LighthouseLight&) = delete;
    esp_err_t begin();
    Signal<uint16_t, 60> ldr; Signal<bool> main_led_ok, secondary_led_ok;
private:
    static void onTimer(void*);
    esp_err_t applyCommand(const LighthouseCommand&);
    void tick();
    esp_err_t syncOutput();
    Config config_; FaultManager& faults_; EventSubscription command_subscription_;
    esp_timer_handle_t timer_{};
    std::atomic_bool initialized_{false}, fog_{false}, backup_{false};
};
