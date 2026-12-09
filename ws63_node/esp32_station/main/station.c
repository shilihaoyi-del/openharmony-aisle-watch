#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "driver/gpio.h"
#include "driver/rmt_tx.h"
#include "driver/usb_serial_jtag.h"
#include "esp_err.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "receipt_queue.h"

enum mode { OFFLINE, IDLE, PENDING, CONFIRMED, QUEUED, STORAGE_ERROR };

static const gpio_num_t button = GPIO_NUM_0;
static rmt_channel_handle_t rgb;
static rmt_encoder_handle_t rgb_encoder;
static enum mode station_mode;
static ReceiptKey legacy_offer;
static ReceiptQueue pending;
static nvs_handle_t storage;
static bool reliable, storage_error, offer_unstored;
static TickType_t last_state;

static bool persist(const ReceiptQueue *next)
{
    storage_error = nvs_set_blob(storage, "receipts_v1", next, sizeof(*next)) != ESP_OK ||
                    nvs_commit(storage) != ESP_OK;
    if (!storage_error) pending = *next;
    return !storage_error;
}

static void send_line(const char *line)
{
    usb_serial_jtag_write_bytes(line, strlen(line), pdMS_TO_TICKS(20));
}

static void configure_rgb(void)
{
    const rmt_tx_channel_config_t channel = {
        .gpio_num = CONFIG_AISLE_STATION_RGB_GPIO, .clk_src = RMT_CLK_SRC_DEFAULT,
        .resolution_hz = 10000000, .mem_block_symbols = 64, .trans_queue_depth = 1,
    };
    const rmt_bytes_encoder_config_t timings = {
        .bit0 = {.level0 = 1, .duration0 = 3, .level1 = 0, .duration1 = 9},
        .bit1 = {.level0 = 1, .duration0 = 9, .level1 = 0, .duration1 = 3},
        .flags.msb_first = true,
    };
    ESP_ERROR_CHECK(rmt_new_tx_channel(&channel, &rgb));
    ESP_ERROR_CHECK(rmt_new_bytes_encoder(&timings, &rgb_encoder));
    ESP_ERROR_CHECK(rmt_enable(rgb));
}

static void show_mode(enum mode mode)
{
    static uint8_t grb[] = {0, 0, 0};
    static int displayed = -1;
    if ((int)mode == displayed) return;
    grb[0] = mode == IDLE || mode == QUEUED ? 10 : 0;
    grb[1] = mode == PENDING || mode == QUEUED || mode == STORAGE_ERROR ? 26 : 0;
    grb[2] = mode == CONFIRMED || mode == STORAGE_ERROR ? 20 : 0;
    const rmt_transmit_config_t tx = {0};
    if (rmt_transmit(rgb, rgb_encoder, grb, sizeof(grb), &tx) == ESP_OK &&
        rmt_tx_wait_all_done(rgb, 20) == ESP_OK) {
        displayed = mode;
    }
}

static void receive_line(const char *line)
{
    ReceiptKey key;
    char mode[12], version[4], extra;
    if (!strcmp(line, "AW1 PING")) {
        send_line("AW1 READY\n");
        return;
    }
    if (sscanf(line, "AW2 OK %10" SCNu32 " %10" SCNu32 " %c", &key.session, &key.event, &extra) == 2) {
        ReceiptQueue next = pending;
        if (receipt_delivered(&next, key)) persist(&next);
        return;
    }
    if (sscanf(line, "%3s STATE %10" SCNu32 " %10" SCNu32 " %11s %c",
               version, &key.session, &key.event, mode, &extra) != 4) return;
    bool aw2 = !strcmp(version, "AW2");
    if (!aw2 && strcmp(version, "AW1")) return;
    if (!aw2 && reliable) {
        send_line("AW2 READY\n");
        return;
    }
    if (!strcmp(mode, "offline")) station_mode = OFFLINE;
    else if (!strcmp(mode, "idle")) station_mode = IDLE;
    else if (receipt_valid(key) && !strcmp(mode, "pending")) station_mode = PENDING;
    else if (receipt_valid(key) && !strcmp(mode, "confirmed")) station_mode = CONFIRMED;
    else return;
    if (aw2) {
        reliable = true;
        ReceiptQueue next = pending;
        if (station_mode == PENDING) next.offered = key;
        if (station_mode == IDLE || station_mode == CONFIRMED) next.offered = (ReceiptKey){0};
        offer_unstored = !receipt_equal(next.offered, pending.offered) && !persist(&next);
    } else {
        legacy_offer = station_mode == PENDING ? key : (ReceiptKey){0};
    }
    last_state = xTaskGetTickCount();
    send_line(aw2 ? "AW2 READY\n" : "AW1 READY\n");
}

void app_main(void)
{
    ESP_ERROR_CHECK(nvs_flash_init());
    ESP_ERROR_CHECK(nvs_open("aisle_station", NVS_READWRITE, &storage));
    size_t bytes_read = sizeof(pending);
    esp_err_t loaded = nvs_get_blob(storage, "receipts_v1", &pending, &bytes_read);
    if (loaded != ESP_ERR_NVS_NOT_FOUND) {
        ESP_ERROR_CHECK(loaded);
        ESP_ERROR_CHECK(bytes_read == sizeof(pending) && pending.count <= RECEIPT_CAPACITY
                        ? ESP_OK : ESP_ERR_INVALID_SIZE);
    }
    usb_serial_jtag_driver_config_t usb = {.tx_buffer_size = 256, .rx_buffer_size = 256};
    const gpio_config_t input = {.pin_bit_mask = 1ULL << button, .mode = GPIO_MODE_INPUT,
                                 .pull_up_en = GPIO_PULLUP_ENABLE};
    ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&usb));
    ESP_ERROR_CHECK(gpio_config(&input));
    configure_rgb();
    char line[96];
    unsigned used = 0;
    bool discard = false;
    int level = gpio_get_level(button), stable = level;
    TickType_t changed = xTaskGetTickCount();
    TickType_t last_hello = changed - pdMS_TO_TICKS(1000);
    TickType_t last_retry = changed - pdMS_TO_TICKS(750);
    uint32_t retry_index = 0;
    while (true) {
        char bytes[32];
        int length = usb_serial_jtag_read_bytes(bytes, sizeof(bytes), pdMS_TO_TICKS(10));
        for (int i = 0; i < length; ++i) {
            if (bytes[i] == '\n') {
                line[used] = '\0';
                if (!discard) receive_line(line);
                used = 0;
                discard = false;
            } else if (bytes[i] != '\r' && !discard) {
                if (used == sizeof(line) - 1) discard = true;
                else line[used++] = bytes[i];
            }
        }
        const TickType_t now = xTaskGetTickCount();
        if (now - last_hello >= pdMS_TO_TICKS(1000)) {
            send_line("AW2 READY\n");
            last_hello = now;
        }
        if (pending.count && now - last_retry >= pdMS_TO_TICKS(750)) {
            ReceiptKey key = pending.queued[retry_index++ % pending.count];
            char ack[64];
            snprintf(ack, sizeof(ack), "AW2 ACK %" PRIu32 " %" PRIu32 "\n", key.session, key.event);
            send_line(ack);
            last_retry = now;
        }
        if (now - last_state > pdMS_TO_TICKS(1800)) station_mode = OFFLINE;
        enum mode displayed = receipt_valid(pending.offered) ? PENDING : station_mode;
        if (pending.count) displayed = QUEUED;
        if (storage_error || (pending.count == RECEIPT_CAPACITY && receipt_valid(pending.offered)))
            displayed = STORAGE_ERROR;
        show_mode(displayed);
        const int observed = gpio_get_level(button);
        if (observed != level) {
            level = observed;
            changed = now;
        } else if (level != stable && now - changed >= pdMS_TO_TICKS(40)) {
            stable = level;
            if (!stable && !offer_unstored && receipt_valid(pending.offered)) {
                ReceiptQueue next = pending;
                if (receipt_enqueue(&next) && persist(&next)) last_retry = now - pdMS_TO_TICKS(750);
            } else if (!stable && !reliable && station_mode == PENDING) {
                char ack[64];
                snprintf(ack, sizeof(ack), "AW1 ACK %" PRIu32 " %" PRIu32 "\n",
                         legacy_offer.session, legacy_offer.event);
                send_line(ack);
            }
        }
        if (length > 0) vTaskDelay(1);
    }
}
