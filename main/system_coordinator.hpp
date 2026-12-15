#pragma once

#include <array>
#include <cstddef>

#include "event_bus.hpp"
#include "fault_manager.hpp"
#include "ir_transmitter.hpp"
#include "signal.hpp"
#include "system_events.hpp"

struct ObjectObservation {
    LidarMeasurement measurement{};
    bool object_present{false};
};

// SystemCoordinator owns workflow, not hardware. It connects completed servo
// movement to the future Lidar and decides when a result becomes an IR send.
class SystemCoordinator {
public:
    struct Config {
        float max_object_distance_mm{5000.0F};
        float object_change_distance_mm{50.0F};
        float object_change_angle_deg{5.0F};
        float near_object_distance_mm{500.0F};
        uint8_t ir_device_id{0x00};
        uint8_t ir_command{0x01};
    };

    SystemCoordinator(const Config& config, FaultManager& faults, IrTransmitter& ir)
        : config_(config), faults_(faults), ir_(ir) {}

    esp_err_t begin();

    static constexpr size_t kObjectHistoryLength = 32;
    std::array<ObjectObservation, kObjectHistoryLength> objectHistory() const;
    size_t objectHistoryCount() const;

private:
    void onServoMovementCompleted(const ServoMovementCompleted& movement);
    void onLidarMeasurementReady(const LidarMeasurement& measurement);
    void onIrSendRequested(const IrSendRequest& request);
    void recordObservation(const ObjectObservation& observation);

    Config config_;
    FaultManager& faults_;
    IrTransmitter& ir_;
    EventSubscription servo_subscription_;
    EventSubscription lidar_subscription_;
    EventSubscription ir_subscription_;

    mutable FreeRtosMutex history_mutex_;
    std::array<ObjectObservation, kObjectHistoryLength> object_history_{};
    size_t object_history_head_{};
    size_t object_history_count_{};
    bool has_previous_object_{};
    bool previous_object_present_{};
    LidarMeasurement previous_measurement_{};
};
