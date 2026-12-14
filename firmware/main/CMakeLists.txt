idf_component_register(
    SRCS
        "main.c"
        "hardware.c"
        "sensor.c"
        "controller.c"
        "communication.c"
        "loan_manager.c"
        "proto.c"
        "diagnostics.c"

    INCLUDE_DIRS
        "."

    PRIV_REQUIRES
        esp_driver_gpio
        esp_driver_uart
        freertos
        log
        esp_timer
)
