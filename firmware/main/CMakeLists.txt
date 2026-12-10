idf_component_register(
    SRCS
        "main.c"
        "hardware.c"

    INCLUDE_DIRS
        "."

    PRIV_REQUIRES
        esp_driver_gpio
        freertos
        log
)