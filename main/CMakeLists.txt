idf_component_register(
    SRCS
        "app_main.cpp"
        "fault_manager.cpp"
        "ir_transmitter.cpp"
        "lighthouse.cpp"
        "servo.cpp"
        "system_coordinator.cpp"
    INCLUDE_DIRS "."
    REQUIRES freertos esp_event esp_driver_gpio esp_driver_ledc esp_driver_rmt esp_adc esp_timer
)
target_compile_features(${COMPONENT_LIB} PRIVATE cxx_std_20)
