package demo.service;

import java.util.ArrayList;
import java.util.List;

/**
 * 订单业务：分层量折扣 + 阶梯运费。
 *
 * <p>业务规则与 examples/java_demo/frontend/src/money.js 保持同一套语义，
 * 用于跨技术栈（Java 后端 / JS 前端）的统一测试有效性口径对比。
 */
public class OrderService {

    /** 大批量折扣起点（含）。 */
    public static final int TIER_BULK_MIN = 100;
    /** 小批量折扣起点（含）。 */
    public static final int TIER_LARGE_MIN = 10;
    /** 免运费的折后小计门槛（含）。 */
    public static final double FREE_SHIPPING_TOTAL = 200.0;
    /** 免运费门槛之下的固定运费。 */
    public static final double FLAT_SHIPPING = 12.0;

    /** 数量折扣率：&gt;=100 件 15%，&gt;=10 件 5%，否则 0。 */
    public double discountRate(int qty) {
        if (qty >= TIER_BULK_MIN) {
            return 0.15;
        }
        if (qty >= TIER_LARGE_MIN) {
            return 0.05;
        }
        return 0.0;
    }

    /** 折后小计 = 数量 × 单价 ×（1 − 折扣率）。数量/单价非法时抛出。 */
    public double subtotal(int qty, double unitPrice) {
        requireValid(qty, unitPrice);
        double gross = qty * unitPrice;
        return gross - gross * discountRate(qty);
    }

    /** 运费：折后小计 &gt;= 200 免运费，否则固定 12 元。 */
    public double shipping(double subtotal) {
        if (subtotal >= FREE_SHIPPING_TOTAL) {
            return 0.0;
        }
        return FLAT_SHIPPING;
    }

    /** 结账总额 = 折后小计 + 运费。 */
    public double checkout(int qty, double unitPrice) {
        double sub = subtotal(qty, unitPrice);
        return sub + shipping(sub);
    }

    /** 校验：数量必须 &gt; 0，单价必须 &gt;= 0，违规抛 {@link IllegalArgumentException}。 */
    public void requireValid(int qty, double unitPrice) {
        if (qty <= 0) {
            throw new IllegalArgumentException("qty must be positive");
        }
        if (unitPrice < 0.0) {
            throw new IllegalArgumentException("unitPrice must not be negative");
        }
    }

    /** 拆单：单笔最多 50 件，超出按 50 一笔拆分，余数单独成笔。 */
    public List<Integer> split(int qty) {
        if (qty <= 0) {
            throw new IllegalArgumentException("qty must be positive");
        }
        List<Integer> parts = new ArrayList<>();
        int remaining = qty;
        while (remaining > 50) {
            parts.add(50);
            remaining = remaining - 50;
        }
        parts.add(remaining);
        return parts;
    }
}
