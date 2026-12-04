package com.example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class BillingTest {
    @Test
    void starts_at_zero() {
        assertEquals(0, Billing.total());
    }
}
