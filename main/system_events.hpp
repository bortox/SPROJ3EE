#pragma once

#include <cstdint>

// Every event is intentionally small and trivially copyable. The event bus
// copies payloads into its queue, so events must not contain owning pointers.
enum class EventId : int32_t {
    LighthouseCommand = 1,
    ServoCommand,
    IrSendRequested,

    ServoMovementCompleted,
    LidarMeasurementRequested, // Placeholder: implemented when Lidar is added.
    LidarMeasurementReady,     // Placeholder: implemented when Lidar is added.

    FaultRaised,
    FaultCleared,
};

enum class LighthouseCommandType : uint8_t {
    SetFogOverride,
    SetBackupOverride,
};

struct LighthouseCommand {
    LighthouseCommandType type;
    bool enabled;
};

struct ServoCommand {
    float angle_deg;
};

struct IrSendRequest {
    uint8_t device_id;
    uint8_t command;
    uint8_t message_count{1}; // The future coordinator may request one or two messages.
};

struct ServoMovementCompleted {
    float angle_deg;
};

struct LidarMeasurementRequest {
    float servo_angle_deg;
};

struct LidarMeasurement {
    float distance_mm;
    float angle_deg;
    int64_t timestamp_ms;
};

enum class FaultCode : uint16_t {
    LighthouseInvalidLdrRange = 301,
    LighthouseLdrReadFailed = 302,
    LighthouseBothFeedbackOff = 303,
    ServoInvalidAngle = 401,
    IrTransmitFailed = 501,
};

struct FaultRecord {
    FaultCode code;
    int64_t timestamp_ms;
};
