#include "esp_log.h"
#include "esp_err.h"
#include "esp_adc/adc_oneshot.h"

#include "event_bus.hpp"
#include "fault_manager.hpp"
#include "ir_transmitter.hpp"
#include "lighthouse.hpp"
#include "servo.hpp"
#include "system_coordinator.hpp"

ESP_EVENT_DEFINE_BASE(SPROJ_EVENT_BASE);

namespace {
constexpr char kTag[] = "sproj";
}

extern "C" void app_main(void) {
    // Composition root: app_main creates long-lived services, then returns.
    // Runtime behavior is owned by the default event loop and esp_timer.
    static EventCoordinator events;
    static FaultManager faults;

    static EventSubscription fault_raised_subscription;
    static EventSubscription fault_cleared_subscription;

    ESP_ERROR_CHECK(subscribeEvent<FaultRecord>(
        EventId::FaultRaised,
        [](const FaultRecord& record) {
            const FaultDefinition* definition = FaultManager::lookup(record.code);
            ESP_LOGE(kTag, "Fault raised %u: %s (%s)",
                     static_cast<unsigned>(record.code),
                     definition ? definition->name : "unknown",
                     definition ? definition->fix_hint : "");
        },
        fault_raised_subscription));

    ESP_ERROR_CHECK(subscribeEvent<FaultRecord>(
        EventId::FaultCleared,
        [](const FaultRecord& record) {
            ESP_LOGI(kTag, "Fault cleared %u", static_cast<unsigned>(record.code));
        },
        fault_cleared_subscription));

    adc_oneshot_unit_init_cfg_t adc_config{};
    adc_config.unit_id = ADC_UNIT_1;
    adc_config.ulp_mode = ADC_ULP_MODE_DISABLE;
    adc_oneshot_unit_handle_t adc{};
    ESP_ERROR_CHECK(adc_oneshot_new_unit(&adc_config, &adc));

    // Current board mapping inherited from the MicroPython smoke test.
    // TODO(next): move all pin and peripheral assignments into a validated
    // board/resource configuration, including I2C bus, Lidar and LCD.
    const LighthouseLight::Config lighthouse_config{
        .adc = adc,
        .ldr_channel = ADC_CHANNEL_0,
        .ldr_min = 0,
        .ldr_max = 65535,
        .main_feedback_gpio = GPIO_NUM_2,
        .secondary_feedback_gpio = GPIO_NUM_3,
        .backup_pwm_gpio = GPIO_NUM_4,
        .backup_pwm_channel = LEDC_CHANNEL_0,
        .backup_pwm_timer = LEDC_TIMER_0,
        .backup_pwm_hz = 1000,
    };

    const Servo::Config servo_config{
        .pwm_gpio = GPIO_NUM_5,
        .pwm_channel = LEDC_CHANNEL_1,
        .pwm_timer = LEDC_TIMER_1,
        .pwm_frequency_hz = 50,
        .duty_resolution = LEDC_TIMER_14_BIT,
        .min_angle_deg = 0.0F,
        .max_angle_deg = 180.0F,
        .min_pulse_us = 500,
        .max_pulse_us = 2500,
    };

    const IrTransmitter::Config ir_config{
        .gpio = GPIO_NUM_6,
        .resolution_hz = 1'000'000,
        .carrier_frequency_hz = 38'000,
        .carrier_duty_cycle = 0.5F,
    };

    static LighthouseLight lighthouse(lighthouse_config, faults);
    static Servo servo(servo_config, faults);
    static IrTransmitter ir(ir_config, faults);
    static SystemCoordinator coordinator({}, faults, ir);

    ESP_ERROR_CHECK(lighthouse.begin());
    ESP_ERROR_CHECK(servo.begin());
    ESP_ERROR_CHECK(ir.begin());
    ESP_ERROR_CHECK(coordinator.begin());

    // Future command producers:
    // - Web API / physical buttons publish LighthouseCommand and ServoCommand.
    // - A future Lidar task publishes LidarMeasurementReady.
    // - The coordinator publishes one or two IrSendRequest messages according
    //   to object distance and change detection.
    // - LittleFS persistence should observe Signal snapshots, not touch GPIO
    //   or PWM drivers directly.
    ESP_LOGI(kTag, "event-driven lighthouse/servo/IR architecture started");
}
