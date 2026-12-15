#pragma once

#include <array>
#include <cstddef>
#include <cstdint>

#include "driver/gpio.h"
#include "driver/rmt_encoder.h"
#include "driver/rmt_tx.h"
#include "esp_err.h"

#include "fault_manager.hpp"
#include "system_events.hpp"

// IR is intentionally a one-shot service in the first architecture. The
// SystemCoordinator calls send() only after an event reaches the decision
// point. If several producers appear later, this service can be moved behind
// an IrTask and a typed queue without changing the NEC encoder.
class IrTransmitter {
public:
    struct Config {
        gpio_num_t gpio{};
        uint32_t resolution_hz{1'000'000};
        uint32_t carrier_frequency_hz{38'000};
        float carrier_duty_cycle{0.5F};
        size_t memory_symbols{128};
        size_t transaction_queue_depth{2};
    };

    IrTransmitter(const Config& config, FaultManager& faults);
    ~IrTransmitter();

    IrTransmitter(const IrTransmitter&) = delete;
    IrTransmitter& operator=(const IrTransmitter&) = delete;

    esp_err_t begin();
    esp_err_t send(const IrSendRequest& request);

private:
    // NEC: one leader symbol + 32 data symbols + one final mark.
    static constexpr size_t kNecSymbolCount = 34;

    void buildNecFrame(const IrSendRequest& request);
    void appendNecByte(uint8_t value, size_t& index);
    void appendSymbol(uint16_t mark_us, uint16_t space_us, size_t& index);

    Config config_;
    FaultManager& faults_;
    rmt_channel_handle_t channel_{};
    rmt_encoder_handle_t encoder_{};
    std::array<rmt_symbol_word_t, kNecSymbolCount> frame_{};
    bool initialized_{false};
};
