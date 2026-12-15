# Event-driven lighthouse architecture

Questa è la prima ricostruzione del firmware. In questa fase sono implementati:

- `LighthouseLight`: handler event-driven, feedback con `esp_timer`, LDR campionato solo quando il backup PWM è attivo;
- `Servo`: handler event-driven, `esp_timer` one-shot per il movimento fisico e PWM LEDC a 50 Hz;
- `IrTransmitter`: servizio one-shot NEC tramite RMT, senza task periodico;
- `EventCoordinator`: inizializza il default event loop ESP-IDF; task e queue sono gestiti da ESP-IDF;
- `FaultManager`: fault catalog, debounce e fault events;
- `SystemCoordinator`: collegamento Servo -> futuro Lidar -> classificazione -> IR.

L'obiettivo è evitare un super-loop applicativo e task custom per operazioni brevi. I componenti reattivi usano `esp_event` e `esp_timer`; un task dedicato resta appropriato per I/O bloccante o protocolli continui.

## Class UML

```mermaid
classDiagram
direction LR

class EventCoordinator {
    +createDefaultLoop() esp_err_t
    +owns ESP-IDF event loop
}

class EventBus {
    +publishEvent(EventId, payload) esp_err_t
    +subscribeEvent(EventId, callback, EventSubscription&) esp_err_t
}

class FaultManager {
    +raise(FaultCode)
    +clear(FaultCode)
    +observe(FaultCode, bool)
    +isActive(FaultCode) bool
}

class LighthouseLight {
    +Signal~uint16_t,60~ ldr
    +Signal~bool~ main_led_ok
    +Signal~bool~ secondary_led_ok
    +begin() esp_err_t
    +applyCommand(LighthouseCommand) esp_err_t
    -one periodic sample_timer
}

class Servo {
    +Signal~float~ angle
    +begin() esp_err_t
    +setAngle(float) esp_err_t
    -move_timer one-shot
    -LEDC 50 Hz
}

class IrTransmitter {
    +begin() esp_err_t
    +send(IrSendRequest) esp_err_t
    -RMT NEC encoder
    -38 kHz carrier
}

class SystemCoordinator {
    +begin() esp_err_t
    +objectHistory()
    -onServoMovementCompleted()
    -onLidarMeasurementReady()
    -onIrSendRequested()
    -object-specific history
}

class Signal~T~ {
    +update(T)
    +value()
    +history()
    +min()
    +max()
}

EventBus --> LighthouseLight : LighthouseCommand
EventBus --> Servo : ServoCommand
EventBus --> SystemCoordinator : workflow events
SystemCoordinator --> EventBus : publishes next step
SystemCoordinator --> IrTransmitter : one-shot send
LighthouseLight --> FaultManager : feedback/LDR faults
Servo --> FaultManager : command faults
IrTransmitter --> FaultManager : RMT faults
LighthouseLight *-- Signal~uint16_t,60~
LighthouseLight *-- Signal~bool~
Servo *-- Signal~float~
```

## Runtime flow

```mermaid
sequenceDiagram
    participant Producer as Web API / Button / Future UI
    participant Events as ESP-IDF default event loop
    participant Servo as Servo handler
    participant Flow as SystemCoordinator
    participant Lidar as Future LidarTask
    participant IR as IrTransmitter

    Producer->>Events: publish ServoCommand(angle)
    Events->>Servo: callback ServoCommand
    Servo->>Servo: set PWM + start one-shot esp_timer
    Servo-->>Servo: timer expires after physical travel
    Servo->>Events: publish ServoMovementCompleted(angle)
    Events->>Flow: callback
    Flow->>Events: publish LidarMeasurementRequested(angle)
    Events-->>Lidar: future subscriber
    Lidar->>Events: publish LidarMeasurementReady(distance, angle, time)
    Events->>Flow: callback
    Flow->>Flow: compare object with coordinator history
    Flow->>IR: direct send(count=1 or 2)
    IR->>IR: RMT transmit + bounded wait
```

The Lidar task is deliberately not present yet. Its raw `distance + angle + timestamp` data should live in Lidar signals/history; the coordinator should keep only the derived object observations.

## RTOS structure

```mermaid
flowchart TB
    subgraph RTOS[FreeRTOS / ESP-IDF services]
        EVT["default esp_event task"]
        TIMER["esp_timer task"]
        MAIN["app_main<br/>composition root only"]
        FUTURE["future task<br/>Lidar / LCD / LittleFS"]
    end

    subgraph EVENTS[Event system]
        Q["ESP event queue<br/>owned by IDF"]
        FM["FaultManager"]
    end

    subgraph HW[Hardware]
        ADC["ADC LDR"]
        LPWM["LEDC lighthouse PWM<br/>1000 Hz"]
        SPWM["LEDC servo PWM<br/>50 Hz"]
        RMT["RMT IR TX<br/>38 kHz carrier"]
    end

    MAIN --> EVT
    MAIN --> TIMER
    MAIN -.-> FUTURE
    EVT <--> Q
    EVT -->|"direct callback"| LPWM
    EVT -->|"direct callback"| SPWM
    TIMER -->|"feedback / LDR"| ADC
    TIMER --> LPWM
    TIMER -->|"movement complete"| EVT
    FM --> Q
    EVT -->|"one-shot send"| RMT
```

## Fault policy

Device callbacks never directly log or update an LCD. They report facts to `FaultManager`, which owns:

1. active/inactive fault state;
2. consecutive failure/success debounce counters;
3. `FaultRaised` and `FaultCleared` events;
4. the catalog and repair hints.

The event/timer services are not a safety-critical emergency owner. A future emergency path should use a direct task notification or a bounded command path.

## Next steps placeholders

- Add `I2cBus` with a FreeRTOS mutex or a dedicated I2C service task.
- Add `LidarTask` and raw `Signal<LidarSample, N>` history.
- Replace the first distance threshold in `SystemCoordinator` with object clustering/tracking.
- Add LittleFS persistence for signal snapshots, object history and fault history.
- Add Web API and physical-button producers that publish typed commands.
- Add a programmatic LCD node tree. LCD writes must be owned by a low-priority UI task.
- Decide whether IR remains a coordinator-owned one-shot service or moves behind `IrTask` when multiple producers can request bursts.
- Add tests for event ordering, timer cancellation/restart, fault debounce, NEC frame generation and PWM angle mapping.
- Reconcile the board pin/resource map before adding I2C peripherals and reserve separate LEDC timers for 1000 Hz lighthouse PWM and 50 Hz servo PWM.
