idf_component_register(
    SRCS
        "main.c"
        "hardware.c"
        "sensor.c"
        "controller.c"
        "communication.c"
        "loan_manager.c"
        "proto.c"

    INCLUDE_DIRS
        "."

    PRIV_REQUIRES
        esp_driver_gpio
        freertos
        log
        esp_timer
)
