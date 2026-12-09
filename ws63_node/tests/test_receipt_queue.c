#include <assert.h>

#include "../esp32_station/main/receipt_queue.h"

int main(void)
{
    const ReceiptKey first = {23, 6};
    const ReceiptKey later = {24, 6};
    ReceiptQueue acks = {0};
    assert(!receipt_enqueue(&acks));
    acks.offered = first;
    assert(receipt_enqueue(&acks));
    assert(!receipt_enqueue(&acks));
    acks.offered = later;
    assert(receipt_enqueue(&acks));
    ReceiptQueue reloaded = acks;
    assert(!receipt_delivered(&reloaded, (ReceiptKey){23, 7}));
    assert(receipt_delivered(&reloaded, first));
    assert(reloaded.count == 1 && receipt_equal(reloaded.offered, later));
    assert(receipt_delivered(&reloaded, later));
    assert(reloaded.count == 0 && !receipt_valid(reloaded.offered));
    for (uint32_t i = 1; i <= RECEIPT_CAPACITY; ++i) {
        reloaded.offered = (ReceiptKey){25, i};
        assert(receipt_enqueue(&reloaded));
    }
    reloaded.offered = (ReceiptKey){25, RECEIPT_CAPACITY + 1};
    assert(!receipt_enqueue(&reloaded) && reloaded.count == RECEIPT_CAPACITY);
    assert(receipt_delivered(&reloaded, (ReceiptKey){25, 1}));
    assert(receipt_enqueue(&reloaded));
    return 0;
}
