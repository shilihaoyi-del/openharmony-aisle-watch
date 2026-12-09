#ifndef AISLE_RECEIPT_QUEUE_H
#define AISLE_RECEIPT_QUEUE_H

#include <stdbool.h>
#include <stdint.h>

#define RECEIPT_CAPACITY 16

typedef struct {
    uint32_t session;
    uint32_t event;
} ReceiptKey;

typedef struct {
    ReceiptKey offered;
    uint32_t count;
    ReceiptKey queued[RECEIPT_CAPACITY];
} ReceiptQueue;

static inline bool receipt_valid(ReceiptKey key)
{
    return key.session && key.event;
}

static inline bool receipt_equal(ReceiptKey left, ReceiptKey right)
{
    return left.session == right.session && left.event == right.event;
}

static inline bool receipt_enqueue(ReceiptQueue *queue)
{
    if (!receipt_valid(queue->offered) || queue->count >= RECEIPT_CAPACITY) return false;
    for (uint32_t i = 0; i < queue->count; ++i) {
        if (receipt_equal(queue->offered, queue->queued[i])) return false;
    }
    queue->queued[queue->count++] = queue->offered;
    return true;
}

static inline bool receipt_delivered(ReceiptQueue *queue, ReceiptKey key)
{
    for (uint32_t i = 0; i < queue->count; ++i) {
        if (!receipt_equal(queue->queued[i], key)) continue;
        for (; i + 1 < queue->count; ++i) queue->queued[i] = queue->queued[i + 1];
        --queue->count;
        if (receipt_equal(queue->offered, key)) queue->offered = (ReceiptKey){0};
        return true;
    }
    return false;
}

#endif
