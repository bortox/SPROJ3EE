#pragma once

#include <array>

#include "event_bus.hpp"
#include "signal.hpp"
#include "system_events.hpp"

struct FaultDefinition {
    FaultCode code;
    const char* name;
    const char* device;
    const char* fix_hint;
    uint8_t failures_to_raise;
    uint8_t successes_to_clear;
};

inline constexpr std::array kFaultCatalog{
    FaultDefinition{FaultCode::LighthouseInvalidLdrRange,
                    "LIGHTHOUSE_INVALID_LDR_RANGE", "lighthouse",
                    "Require ldr_max > ldr_min", 1, 1},
    FaultDefinition{FaultCode::LighthouseLdrReadFailed,
                    "LIGHTHOUSE_LDR_READ_FAILED", "lighthouse",
                    "Check ADC configuration and wiring", 1, 1},
    FaultDefinition{FaultCode::LighthouseBothFeedbackOff,
                    "LIGHTHOUSE_BOTH_FEEDBACK_OFF", "lighthouse",
                    "Check LED/comparator wiring", 3, 3},
    FaultDefinition{FaultCode::ServoInvalidAngle,
                    "SERVO_INVALID_ANGLE", "servo",
                    "Keep the command within the configured angle range", 1, 1},
    FaultDefinition{FaultCode::IrTransmitFailed,
                    "IR_TRANSMIT_FAILED", "ir",
                    "Check RMT channel, GPIO and IR LED", 1, 1},
};

// FaultManager is deliberately independent from the device classes. Devices
// report observations; this class owns debouncing, active state and events.
class FaultManager {
public:
    FaultManager() = default;

    void raise(FaultCode code);
    void clear(FaultCode code);
    void observe(FaultCode code, bool fault_present);

    bool hasAnyActive() const;
    bool isActive(FaultCode code) const;
    static const FaultDefinition* lookup(FaultCode code);

private:
    static size_t indexOf(FaultCode code);

    mutable FreeRtosMutex mutex_;
    std::array<bool, kFaultCatalog.size()> active_{};
    std::array<uint8_t, kFaultCatalog.size()> failure_streak_{};
    std::array<uint8_t, kFaultCatalog.size()> success_streak_{};
};
