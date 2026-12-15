#include "ir_transmitter.hpp"

#include "esp_check.h"

namespace {
constexpr char kTag[] = "ir";
}

IrTransmitter::IrTransmitter(const Config& config, FaultManager& faults)
    : config_(config), faults_(faults) {}

IrTransmitter::~IrTransmitter() {
    if (channel_) {
        (void)rmt_tx_wait_all_done(channel_, 1000);
        (void)rmt_disable(channel_);
    }
    if (encoder_) {
        (void)rmt_del_encoder(encoder_);
        encoder_ = nullptr;
    }
    if (channel_) {
        (void)rmt_del_channel(channel_);
        channel_ = nullptr;
    }
    initialized_ = false;
}

esp_err_t IrTransmitter::begin() {
    if (initialized_) return ESP_ERR_INVALID_STATE;
    if (config_.resolution_hz == 0 || config_.carrier_frequency_hz == 0 ||
        config_.memory_symbols < kNecSymbolCount) {
        return ESP_ERR_INVALID_ARG;
    }

    rmt_tx_channel_config_t channel_config{};
    channel_config.gpio_num = config_.gpio;
    channel_config.clk_src = RMT_CLK_SRC_DEFAULT;
    channel_config.resolution_hz = config_.resolution_hz;
    channel_config.mem_block_symbols = config_.memory_symbols;
    channel_config.trans_queue_depth = config_.transaction_queue_depth;
    ESP_RETURN_ON_ERROR(rmt_new_tx_channel(&channel_config, &channel_),
                        kTag, "create RMT TX channel");

    const rmt_copy_encoder_config_t copy_config{};
    ESP_RETURN_ON_ERROR(rmt_new_copy_encoder(&copy_config, &encoder_),
                        kTag, "create RMT copy encoder");

    rmt_carrier_config_t carrier{};
    carrier.frequency_hz = config_.carrier_frequency_hz;
    carrier.duty_cycle = config_.carrier_duty_cycle;
    ESP_RETURN_ON_ERROR(rmt_apply_carrier(channel_, &carrier), kTag, "configure IR carrier");
    ESP_RETURN_ON_ERROR(rmt_enable(channel_), kTag, "enable RMT TX channel");

    initialized_ = true;
    return ESP_OK;
}

esp_err_t IrTransmitter::send(const IrSendRequest& request) {
    if (!initialized_) return ESP_ERR_INVALID_STATE;
    if (request.message_count == 0 || request.message_count > 2) return ESP_ERR_INVALID_ARG;

    for (uint8_t message = 0; message < request.message_count; ++message) {
        buildNecFrame(request);

        rmt_transmit_config_t transmit_config{};
        transmit_config.loop_count = 0;
        transmit_config.flags.queue_nonblocking = 0;

        esp_err_t err = rmt_transmit(channel_, encoder_, frame_.data(),
                                     frame_.size() * sizeof(frame_[0]), &transmit_config);
        if (err == ESP_OK) err = rmt_tx_wait_all_done(channel_, 1000);
        if (err != ESP_OK) {
            faults_.raise(FaultCode::IrTransmitFailed);
            return err;
        }
    }

    faults_.clear(FaultCode::IrTransmitFailed);
    return ESP_OK;
}

void IrTransmitter::buildNecFrame(const IrSendRequest& request) {
    size_t index = 0;
    appendSymbol(9000, 4500, index);
    appendNecByte(request.device_id, index);
    appendNecByte(static_cast<uint8_t>(~request.device_id), index);
    appendNecByte(request.command, index);
    appendNecByte(static_cast<uint8_t>(~request.command), index);

    // Final mark. The copy encoder appends the RMT end marker after it.
    frame_[index++] = rmt_symbol_word_t{
        .duration0 = 562,
        .level0 = 1,
        .duration1 = 0,
        .level1 = 0,
    };

    while (index < frame_.size()) frame_[index++] = rmt_symbol_word_t{};
}

void IrTransmitter::appendNecByte(uint8_t value, size_t& index) {
    for (unsigned bit = 0; bit < 8; ++bit) {
        appendSymbol(562, (value & (1U << bit)) ? 1687 : 562, index);
    }
}

void IrTransmitter::appendSymbol(uint16_t mark_us, uint16_t space_us, size_t& index) {
    if (index >= frame_.size()) return;
    frame_[index++] = rmt_symbol_word_t{
        .duration0 = mark_us,
        .level0 = 1,
        .duration1 = space_us,
        .level1 = 0,
    };
}
