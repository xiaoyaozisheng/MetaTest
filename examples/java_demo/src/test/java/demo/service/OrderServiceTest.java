package demo.service;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.fail;

import java.util.List;

import org.junit.Test;

public class OrderServiceTest {

    private final OrderService service = new OrderService();

    // -- 折扣分层 -----------------------------------------------------------

    @Test
    public void bulkTierGetsFifteenPercent() {
        assertEquals(0.15, service.discountRate(100), 1e-9);
        assertEquals(0.15, service.discountRate(150), 1e-9);
    }

    @Test
    public void largeTierGetsFivePercent() {
        assertEquals(0.05, service.discountRate(10), 1e-9);
        assertEquals(0.05, service.discountRate(99), 1e-9);
    }

    @Test
    public void smallQtyGetsNoDiscount() {
        assertEquals(0.0, service.discountRate(1), 1e-9);
        assertEquals(0.0, service.discountRate(9), 1e-9);
    }

    // -- 小计 ---------------------------------------------------------------

    @Test
    public void subtotalAppliesLargeTier() {
        assertEquals(95.0, service.subtotal(10, 10.0), 1e-9);
    }

    @Test
    public void subtotalAppliesBulkTier() {
        assertEquals(850.0, service.subtotal(100, 10.0), 1e-9);
    }

    @Test
    public void subtotalWithoutDiscount() {
        assertEquals(18.0, service.subtotal(2, 9.0), 1e-9);
    }

    // -- 运费 ---------------------------------------------------------------

    @Test
    public void shippingFreeAtThreshold() {
        assertEquals(0.0, service.shipping(200.0), 1e-9);
        assertEquals(0.0, service.shipping(850.0), 1e-9);
    }

    @Test
    public void shippingFlatBelowThreshold() {
        assertEquals(12.0, service.shipping(199.99), 1e-9);
        assertEquals(12.0, service.shipping(0.0), 1e-9);
    }

    // -- 结账端到端 ----------------------------------------------------------

    @Test
    public void checkoutWithFreeShipping() {
        assertEquals(850.0, service.checkout(100, 10.0), 1e-9);
    }

    @Test
    public void checkoutWithFlatShipping() {
        assertEquals(202.0, service.checkout(20, 10.0), 1e-9);
    }

    // -- 校验 ---------------------------------------------------------------

    @Test
    public void rejectsZeroQty() {
        try {
            service.requireValid(0, 10.0);
            fail("expected IllegalArgumentException");
        } catch (IllegalArgumentException expected) {
            assertEquals("qty must be positive", expected.getMessage());
        }
    }

    @Test
    public void rejectsNegativeQty() {
        try {
            service.checkout(-3, 10.0);
            fail("expected IllegalArgumentException");
        } catch (IllegalArgumentException expected) {
            // 消息细节由 requireValid 保证，这里只验证映射存在
        }
    }

    @Test
    public void rejectsNegativeUnitPrice() {
        try {
            service.requireValid(5, -0.01);
            fail("expected IllegalArgumentException");
        } catch (IllegalArgumentException expected) {
            assertEquals("unitPrice must not be negative", expected.getMessage());
        }
    }

    @Test
    public void acceptsZeroUnitPrice() {
        // 变异防线：unitPrice < 0 若被换成 <=，单价 0 会被误拒
        service.requireValid(1, 0.0);
    }

    // -- 拆单 ---------------------------------------------------------------

    @Test
    public void splitsLargeOrdersIntoChunksOfFifty() {
        assertEquals(List.of(50, 50, 20), service.split(120));
    }

    @Test
    public void keepsSingleChunkWhenWithinLimit() {
        assertEquals(List.of(50), service.split(50));
        assertEquals(List.of(7), service.split(7));
    }

    @Test
    public void rejectsNonPositiveSplit() {
        try {
            service.split(0);
            fail("expected IllegalArgumentException");
        } catch (IllegalArgumentException expected) {
            // 同 requireValid 语义
        }
    }
}
