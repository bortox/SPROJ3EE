# Architecture knowledge

Current decision: use ESP-IDF scheduling primitives directly and avoid custom task/queue layers when the operation is short and reactive.

`vTaskDelay()` is not used for servo travel: it would only suspend a task that owns no useful work. A one-shot `esp_timer` represents the physical wait without occupying a component task; its callback publishes completion. The same rule applies to lighthouse sampling: use timers only for required cadence, and tasks only for blocking I/O.

- Default `esp_event` loop: `EventCoordinator` only initializes it; `event_bus.hpp` provides RAII subscriptions and typed `publishEvent()`/`subscribeEvent()`.
- `Servo`: handles `ServoCommand` on the event loop, writes LEDC immediately, then uses one-shot `esp_timer` to publish `ServoMovementCompleted` after estimated travel plus settling time. A stale callback checks elapsed time before completing a restarted movement.
- `LighthouseLight`: handles commands on the event loop and uses one 200 ms periodic timer for feedback plus LDR sampling while backup mode is active.
- `IrTransmitter`: one-shot RMT service. The coordinator calls it directly for now; create an `IrTask` only if concurrent/slow requests justify isolation.
- `FaultManager`: remains centralized and event-driven; device code reports facts, while fault debounce and raised/cleared events stay in one place.
- `SystemCoordinator`: receives servo completion, requests future Lidar measurement, stores derived object observations, and sends one/two IR messages directly after object classification.
- Dedicated tasks are reserved for future blocking work: Lidar/I2C, LCD, LittleFS, or other continuous/high-rate protocols.

Constraints:

- Timer/event callbacks must stay short; slow I/O belongs in a dedicated task.
- Future I2C devices need one shared bus owner or bounded mutex.
- LEDC timer 0 is lighthouse at 1000 Hz; timer 1 is servo at 50 Hz.
- The current Lidar, LCD, LittleFS, Web API, and generic Node/Signal presentation model are placeholders.
