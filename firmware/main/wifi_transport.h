#pragma once

#include <stddef.h>
#include <stdint.h>

/* Called only by communication_task. No controller state or queues here.
 * A session number changes on every accepted TCP connection; zero means USB. */
void wifi_transport_init(void);
uint32_t wifi_transport_poll(void);
int wifi_transport_read(uint8_t *buf, size_t capacity);
void wifi_transport_write(const uint8_t *buf, size_t length);
