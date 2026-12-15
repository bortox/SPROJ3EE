#pragma once

#include <functional>
#include <new>
#include <utility>

#include "esp_err.h"
#include "esp_event.h"
#include "freertos/FreeRTOS.h"

#include "system_events.hpp"

ESP_EVENT_DECLARE_BASE(SPROJ_EVENT_BASE);

// Thin RAII wrapper around the default ESP-IDF event loop. The default loop
// owns its task and queue; this project does not create another event task.
class EventCoordinator {
public:
    EventCoordinator() {
        const esp_err_t err = esp_event_loop_create_default();
        if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) ESP_ERROR_CHECK(err);
    }

    ~EventCoordinator() = default;

    EventCoordinator(const EventCoordinator&) = delete;
    EventCoordinator& operator=(const EventCoordinator&) = delete;
};

class EventSubscription {
public:
    EventSubscription() = default;
    ~EventSubscription() { reset(); }

    EventSubscription(const EventSubscription&) = delete;
    EventSubscription& operator=(const EventSubscription&) = delete;

    void reset() {
        if (instance_) {
            (void)esp_event_handler_instance_unregister(
                SPROJ_EVENT_BASE, event_id_, instance_);
            instance_ = nullptr;
        }
        if (destroy_ && context_) {
            destroy_(context_);
            context_ = nullptr;
            destroy_ = nullptr;
        }
        event_id_ = 0;
    }

private:
    template <typename T>
    friend esp_err_t subscribeEvent(EventId, std::function<void(const T&)>, EventSubscription&);

    esp_event_handler_instance_t instance_{};
    int32_t event_id_{};
    void* context_{};
    void (*destroy_)(void*){};
};

template <typename T>
esp_err_t publishEvent(EventId id, const T& payload) {
    return esp_event_post(SPROJ_EVENT_BASE, static_cast<int32_t>(id),
                          &payload, sizeof(payload), pdMS_TO_TICKS(10));
}

template <typename T>
esp_err_t subscribeEvent(EventId id, std::function<void(const T&)> callback,
                         EventSubscription& output) {
    output.reset();

    using Callback = std::function<void(const T&)>;
    auto* context = new (std::nothrow) Callback(std::move(callback));
    if (!context) return ESP_ERR_NO_MEM;

    const int32_t raw_id = static_cast<int32_t>(id);
    const esp_err_t err = esp_event_handler_instance_register(
        SPROJ_EVENT_BASE, raw_id,
        [](void* argument, esp_event_base_t, int32_t, void* data) {
            (*static_cast<Callback*>(argument))(*static_cast<const T*>(data));
        },
        context, &output.instance_);
    if (err != ESP_OK) {
        delete context;
        return err;
    }

    output.event_id_ = raw_id;
    output.context_ = context;
    output.destroy_ = [](void* value) { delete static_cast<Callback*>(value); };
    return ESP_OK;
}
