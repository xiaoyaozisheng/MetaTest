package demo;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class CalcTest {

    private final Calc calc = new Calc();

    @Test
    public void addsTwoNumbers() {
        assertEquals(5, calc.add(2, 3));
    }

    @Test
    public void subtractsTwoNumbers() {
        assertEquals(3, calc.sub(5, 2));
    }

    @Test
    public void detectsPositiveAndNegative() {
        assertTrue(calc.isPositive(3));
        assertFalse(calc.isPositive(-3));
    }

    @Test
    public void picksLargerValue() {
        assertEquals(7, calc.max(7, 2));
    }

    @Test
    public void describesPositiveNumbers() {
        assertEquals("pos", calc.sign(1));
    }
}
