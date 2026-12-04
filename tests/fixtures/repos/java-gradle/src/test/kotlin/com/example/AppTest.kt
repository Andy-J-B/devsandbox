package com.example

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test

class AppTest {
    @Test
    fun greets() {
        assertEquals("hello", App.greeting())
    }
}
