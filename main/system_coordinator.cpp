#include "system_coordinator.hpp"

#include <cmath>

esp_err_t SystemCoordinator::begin() {
    esp_err_t err = subscribeEvent<ServoMovementCompleted>(
        EventId::ServoMovementCompleted,
        [this](const ServoMovementCompleted& movement) {
            onServoMovementCompleted(movement);
        },
        servo_subscription_);
    if (err != ESP_OK) return err;

    err = subscribeEvent<LidarMeasurement>(
        EventId::LidarMeasurementReady,
        [this](const LidarMeasurement& measurement) {
            onLidarMeasurementReady(measurement);
        },
        lidar_subscription_);
    if (err != ESP_OK) return err;

    return subscribeEvent<IrSendRequest>(
        EventId::IrSendRequested,
        [this](const IrSendRequest& request) {
            onIrSendRequested(request);
        },
        ir_subscription_);
}

void SystemCoordinator::onServoMovementCompleted(const ServoMovementCompleted& movement) {
    // Placeholder for the future Lidar component. The request is emitted only
    // after the servo's physical travel timer has completed.
    const LidarMeasurementRequest request{movement.angle_deg};
    (void)publishEvent(EventId::LidarMeasurementRequested, request);
}

void SystemCoordinator::onLidarMeasurementReady(const LidarMeasurement& measurement) {
    const bool object_present = measurement.distance_mm > 0.0F &&
                                measurement.distance_mm <= config_.max_object_distance_mm;

    bool object_changed = !has_previous_object_ ||
                          object_present != previous_object_present_;
    if (has_previous_object_ && object_present && previous_object_present_) {
        object_changed = object_changed ||
                         std::fabs(measurement.distance_mm - previous_measurement_.distance_mm) >=
                             config_.object_change_distance_mm ||
                         std::fabs(measurement.angle_deg - previous_measurement_.angle_deg) >=
                             config_.object_change_angle_deg;
    }

    recordObservation(ObjectObservation{measurement, object_present});
    previous_measurement_ = measurement;
    previous_object_present_ = object_present;
    has_previous_object_ = true;

    // No internal IrSendRequested hop: the coordinator already owns this
    // decision and the default event loop serializes the callback.
    if (object_changed && object_present) {
        const IrSendRequest request{
            config_.ir_device_id,
            config_.ir_command,
            static_cast<uint8_t>(measurement.distance_mm <= config_.near_object_distance_mm ? 2 : 1),
        };
        onIrSendRequested(request);
    }
}

void SystemCoordinator::onIrSendRequested(const IrSendRequest& request) {
    if (ir_.send(request) != ESP_OK) faults_.raise(FaultCode::IrTransmitFailed);
}

void SystemCoordinator::recordObservation(const ObjectObservation& observation) {
    std::scoped_lock lock(history_mutex_);
    object_history_[object_history_head_] = observation;
    object_history_head_ = (object_history_head_ + 1) % kObjectHistoryLength;
    if (object_history_count_ < kObjectHistoryLength) ++object_history_count_;
}

std::array<ObjectObservation, SystemCoordinator::kObjectHistoryLength>
SystemCoordinator::objectHistory() const {
    std::scoped_lock lock(history_mutex_);
    std::array<ObjectObservation, kObjectHistoryLength> snapshot{};
    for (size_t i = 0; i < object_history_count_; ++i) {
        const size_t index = (object_history_head_ + kObjectHistoryLength -
                              object_history_count_ + i) % kObjectHistoryLength;
        snapshot[i] = object_history_[index];
    }
    return snapshot;
}

size_t SystemCoordinator::objectHistoryCount() const {
    std::scoped_lock lock(history_mutex_);
    return object_history_count_;
}
