#pragma once

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <optional>
#include <utility>

#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"

// A small RAII wrapper around a FreeRTOS mutex. Signals can be read by a
// Web/API task while their owner task updates them.
class FreeRtosMutex {
public:
    FreeRtosMutex() : handle_(xSemaphoreCreateMutex()) {}
    ~FreeRtosMutex() {
        if (handle_) vSemaphoreDelete(handle_);
    }

    FreeRtosMutex(const FreeRtosMutex&) = delete;
    FreeRtosMutex& operator=(const FreeRtosMutex&) = delete;

    void lock() {
        if (handle_) (void)xSemaphoreTake(handle_, portMAX_DELAY);
    }

    void unlock() {
        if (handle_) (void)xSemaphoreGive(handle_);
    }

private:
    SemaphoreHandle_t handle_{};
};

template <typename T, size_t HistoryLen = 0>
class Signal {
public:
    struct Sample {
        int64_t timestamp_ms{};
        T value{};
    };

    void update(T value) {
        std::scoped_lock lock(mutex_);
        current_ = value;
        min_ = min_ ? std::min(*min_, value) : value;
        max_ = max_ ? std::max(*max_, value) : value;

        if constexpr (HistoryLen > 0) {
            history_[head_] = {esp_timer_get_time() / 1000, value};
            head_ = (head_ + 1) % HistoryLen;
            if (count_ < HistoryLen) ++count_;
        }
    }

    std::optional<T> value() const {
        std::scoped_lock lock(mutex_);
        return current_;
    }

    T valueOr(T fallback) const {
        std::scoped_lock lock(mutex_);
        return current_.value_or(std::move(fallback));
    }

    std::optional<T> min() const {
        std::scoped_lock lock(mutex_);
        return min_;
    }

    std::optional<T> max() const {
        std::scoped_lock lock(mutex_);
        return max_;
    }

    size_t historyCount() const {
        std::scoped_lock lock(mutex_);
        return count_;
    }

    std::array<Sample, HistoryLen> history() const {
        std::scoped_lock lock(mutex_);
        std::array<Sample, HistoryLen> snapshot{};

        if constexpr (HistoryLen > 0) {
            for (size_t i = 0; i < count_; ++i) {
                const size_t index = (head_ + HistoryLen - count_ + i) % HistoryLen;
                snapshot[i] = history_[index];
            }
        }
        return snapshot;
    }

private:
    mutable FreeRtosMutex mutex_;
    std::optional<T> current_;
    std::optional<T> min_;
    std::optional<T> max_;
    std::array<Sample, HistoryLen> history_{};
    size_t head_{};
    size_t count_{};
};
