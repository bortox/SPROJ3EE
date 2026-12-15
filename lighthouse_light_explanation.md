# LighthouseLight: UML, code flow e architettura RTOS

Analisi di `main/lighthouse_light.hpp` e `main/lighthouse_light.cpp`.

`LighthouseLight` legge il sensore LDR tramite ADC, legge il feedback di due LED tramite GPIO, controlla un'uscita PWM di backup tramite LEDC, espone i dati tramite `Signal`, segnala errori tramite `ErrorManager` e reagisce all'evento `FogChanged`.

## UML / class diagram

```mermaid
classDiagram
direction LR

class LighthouseLight {
    +Signal_U16_History60 ldr
    +Signal_Bool main_led_ok
    +Signal_Bool secondary_led_ok
    +LighthouseLight(Config, EventManager&, ErrorManager&)
    +begin() esp_err_t
    +update() esp_err_t
    +setFogOverride(bool) esp_err_t
    +setBackupOverride(bool) esp_err_t
    -sampleLdr() esp_err_t
    -computeDutyLocked() uint32_t
    -syncOutputLocked() esp_err_t
    -Config config_
    -EventManager events_
    -ErrorManager errors_
    -mutex mutex_
    -bool fog_
    -bool backup_
    -bool initialized_
    -Subscription fog_subscription_
}

class Config {
    +adc
    +ldr_channel
    +ldr_min
    +ldr_max
    +main_fb_gpio
    +secondary_fb_gpio
    +backup_pwm_gpio
    +backup_pwm_channel
    +backup_pwm_timer
    +backup_pwm_hz
}

class Signal_U16_History60 {
    +update(uint16_t)
    +value()
    +history()
    +min()
    +max()
}

class Signal_Bool {
    +update(bool)
    +value()
    +min()
    +max()
}

class EventManager {
    +publish(EventId, payload)
    +subscribe(EventId, callback, Subscription*)
}

class Subscription {
    +reset()
}

class ErrorManager {
    +raise(ErrorCode)
    +clear(ErrorCode)
    +observe(ErrorCode, bool)
    +hasAnyActive()
}

class ADC {
    <<ESP-IDF driver>>
    +adc_oneshot_read()
    +adc_oneshot_config_channel()
}

class GPIO {
    <<ESP-IDF driver>>
    +gpio_get_level()
    +gpio_config()
}

class LEDC {
    <<ESP-IDF driver>>
    +ledc_set_duty()
    +ledc_update_duty()
    +ledc_stop()
}

LighthouseLight *-- Config : possiede una copia
LighthouseLight *-- Signal_U16_History60 : ldr
LighthouseLight *-- Signal_Bool : feedback LED
LighthouseLight *-- Subscription : fog_subscription_
LighthouseLight o--> EventManager : riferimento
LighthouseLight o--> ErrorManager : riferimento
LighthouseLight ..> ADC : legge LDR
LighthouseLight ..> GPIO : legge feedback
LighthouseLight ..> LEDC : controlla PWM
ErrorManager o--> EventManager : pubblica errori
EventManager o-- Subscription : gestisce callback
```

`EventManager` ed `ErrorManager` non sono posseduti da `LighthouseLight`: sono riferimenti esterni. In `app_main` vengono creati prima dell'oggetto `LighthouseLight`, quindi rimangono validi durante tutta la sua vita.

## Code flow

```mermaid
flowchart TD
    A["app_main()"] --> B["Crea EventManager"]
    B --> C["Crea ErrorManager"]
    C --> D["Registra callback ErrorRaised/ErrorCleared"]
    D --> E["Inizializza ADC"]
    E --> F["Costruisce LighthouseLight::Config"]
    F --> G["emitter.begin()"]
    G --> H{"begin() riuscito?"}
    H -- "No" --> I["ESP_ERROR_CHECK: arresto"]
    H -- "Sì" --> J["Loop infinito"]
    J --> K["emitter.update()"]
    K --> L["Legge GPIO feedback"]
    L --> M["Aggiorna Signal LED"]
    M --> N["ErrorManager.observe(LedBothDark)"]
    N --> O{"backup_ == true?"}
    O -- "No" --> P["syncOutputLocked()"]
    O -- "Sì" --> Q["sampleLdr()"]
    Q --> R["ADC 0..4095 -> 0..65535"]
    R --> S["Aggiorna Signal ldr"]
    S --> P
    P --> T{"fog_ OR backup_?"}
    T -- "No" --> U["ledc_stop(): PWM spento"]
    T -- "Sì" --> V["computeDutyLocked()"]
    V --> W["ledc_set_duty()"]
    W --> X["ledc_update_duty()"]
    U --> Y["vTaskDelay(100 ms)"]
    X --> Y
    Y --> J
    Z["Evento FogChanged"] -.-> AA["Coda EventManager"]
    AA --> AB["Task lh_events"]
    AB --> AC["setFogOverride()"]
    AC --> AD["syncOutputLocked()"]
```

### Calcolo del duty-cycle

```cpp
duty =
    (ldr - ldr_min) * kMaxDuty /
    (ldr_max - ldr_min);
```

| Condizione | Uscita PWM |
|---|---|
| `fog_ == false` e `backup_ == false` | PWM spento |
| `backup_ == true` | PWM regolato dal valore LDR |
| `fog_ == true` | PWM al massimo |
| `fog_ == true` e `backup_ == false` | PWM comunque attivo |

L'override nebbia ha priorità sul normale funzionamento.

## Architettura RTOS

```mermaid
flowchart TB
    subgraph FREERTOS["FreeRTOS / ESP-IDF"]
        MAIN["Task principale<br/>esegue app_main()<br/>periodo: 100 ms"]
        EVENTS["Task EventManager<br/>nome: lh_events<br/>priorità: 4<br/>stack: 3072<br/>core: qualsiasi"]
        QUEUE["Event queue<br/>16 elementi<br/>timeout publish: 10 ms"]
        MUTEX1["std::mutex<br/>stato LighthouseLight"]
        MUTEX2["FreeRtosMutex<br/>Signal e ErrorManager"]
    end

    subgraph APPLICATION["Application layer"]
        LIGHT["LighthouseLight"]
        ERROR["ErrorManager"]
        SIGNAL["Signal telemetry"]
    end

    subgraph HARDWARE["Hardware layer"]
        ADC["ADC LDR"]
        GPIO["GPIO feedback LED"]
        PWM["LEDC PWM backup"]
    end

    MAIN -->|"update() ogni 100 ms"| LIGHT
    MAIN -->|"vTaskDelay()"| MAIN
    LIGHT -->|"sampleLdr()"| ADC
    LIGHT -->|"gpio_get_level()"| GPIO
    LIGHT -->|"ledc_set/update/stop"| PWM
    LIGHT -->|"update()"| SIGNAL
    LIGHT -->|"observe(LedBothDark)"| ERROR
    ERROR -->|"publish ErrorRaised/ErrorCleared"| QUEUE
    QUEUE --> EVENTS
    EVENTS -->|"callback FogChanged"| LIGHT
    LIGHT -.-> MUTEX1
    SIGNAL -.-> MUTEX2
    ERROR -.-> MUTEX2
    PRODUCER["Altro producer esterno<br/>non mostrato nei file"] -->|"publish FogChanged"| QUEUE
```

## Spiegazione RTOS

`LighthouseLight` non crea direttamente un task FreeRTOS. È un componente sincrono chiamato dal task che esegue `app_main()`.

Il ciclo principale è:

1. inizializzazione dell'hardware;
2. chiamata a `emitter.update()`;
3. lettura GPIO;
4. eventuale lettura ADC;
5. aggiornamento del PWM;
6. pausa di 100 ms con `vTaskDelay()`.

`vTaskDelay()` sospende il task chiamante e permette allo scheduler FreeRTOS di eseguire altri task.

`EventManager`, invece, crea un task separato chiamato `lh_events` con coda da 16 elementi, priorità 4, stack da 3072 byte e affinità libera.

Il percorso dell'evento nebbia è:

```text
FogChanged
   -> EventManager queue
   -> task lh_events
   -> LighthouseLight::setFogOverride()
   -> aggiornamento PWM
```

Il percorso degli errori è:

```text
LighthouseLight::update()
   -> ErrorManager::observe()
   -> debounce dell'errore
   -> EventManager::publish(ErrorRaised)
   -> callback di logging
```

`LED_BOTH_DARK` viene attivato dopo tre osservazioni consecutive negative e cancellato dopo tre osservazioni positive. Con un ciclo da 100 ms, il debounce corrisponde normalmente a circa 300 ms.

La protezione concorrente è divisa in due livelli:

- `std::mutex mutex_` protegge lo stato interno di `LighthouseLight`;
- `FreeRtosMutex` protegge `Signal` ed `ErrorManager` usando un semaforo/mutex FreeRTOS.

Il callback `FogChanged` può essere eseguito dal task `lh_events` mentre il task principale sta eseguendo `update()`. Per questo `LighthouseLight` usa il mutex.

Note tecniche:

- `ldr` mantiene una storia di 60 campioni; a 10 campioni al secondo sono circa 6 secondi di storico quando il backup è attivo.
- `kMaxDuty` vale `1024`, mentre con una risoluzione LEDC di 10 bit il limite normalmente atteso è spesso `1023`; conviene verificare questo valore con la versione ESP-IDF utilizzata.
