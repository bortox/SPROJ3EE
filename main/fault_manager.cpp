#include "fault_manager.hpp"

#include "esp_timer.h"

size_t FaultManager::indexOf(FaultCode code) {
    for (size_t i = 0; i < kFaultCatalog.size(); ++i) {
        if (kFaultCatalog[i].code == code) return i;
    }
    return kFaultCatalog.size();
}

const FaultDefinition* FaultManager::lookup(FaultCode code) {
    for (const auto& definition : kFaultCatalog) {
        if (definition.code == code) return &definition;
    }
    return nullptr;
}

void FaultManager::raise(FaultCode code) {
    const size_t index = indexOf(code);
    if (index >= active_.size()) return;

    bool changed = false;
    {
        std::scoped_lock lock(mutex_);
        failure_streak_[index] = 0;
        success_streak_[index] = 0;
        if (!active_[index]) {
            active_[index] = true;
            changed = true;
        }
    }

    if (changed) {
        const FaultRecord record{code, esp_timer_get_time() / 1000};
        (void)publishEvent(EventId::FaultRaised, record);
    }
}

void FaultManager::clear(FaultCode code) {
    const size_t index = indexOf(code);
    if (index >= active_.size()) return;

    bool changed = false;
    {
        std::scoped_lock lock(mutex_);
        failure_streak_[index] = 0;
        success_streak_[index] = 0;
        if (active_[index]) {
            active_[index] = false;
            changed = true;
        }
    }

    if (changed) {
        const FaultRecord record{code, esp_timer_get_time() / 1000};
        (void)publishEvent(EventId::FaultCleared, record);
    }
}

void FaultManager::observe(FaultCode code, bool fault_present) {
    const size_t index = indexOf(code);
    if (index >= active_.size()) return;

    bool raised = false;
    bool cleared = false;
    {
        std::scoped_lock lock(mutex_);
        const auto& policy = kFaultCatalog[index];

        if (fault_present) {
            success_streak_[index] = 0;
            if (!active_[index]) {
                if (failure_streak_[index] < policy.failures_to_raise) {
                    ++failure_streak_[index];
                }
                if (failure_streak_[index] >= policy.failures_to_raise) {
                    active_[index] = true;
                    failure_streak_[index] = 0;
                    raised = true;
                }
            }
        } else {
            failure_streak_[index] = 0;
            if (active_[index]) {
                if (success_streak_[index] < policy.successes_to_clear) {
                    ++success_streak_[index];
                }
                if (success_streak_[index] >= policy.successes_to_clear) {
                    active_[index] = false;
                    success_streak_[index] = 0;
                    cleared = true;
                }
            } else {
                success_streak_[index] = 0;
            }
        }
    }

    if (raised) {
        const FaultRecord record{code, esp_timer_get_time() / 1000};
        (void)publishEvent(EventId::FaultRaised, record);
    } else if (cleared) {
        const FaultRecord record{code, esp_timer_get_time() / 1000};
        (void)publishEvent(EventId::FaultCleared, record);
    }
}

bool FaultManager::hasAnyActive() const {
    std::scoped_lock lock(mutex_);
    for (const bool active : active_) {
        if (active) return true;
    }
    return false;
}

bool FaultManager::isActive(FaultCode code) const {
    const size_t index = indexOf(code);
    if (index >= active_.size()) return false;

    std::scoped_lock lock(mutex_);
    return active_[index];
}
