/**
 * 前端金额计算：分层量折扣 + 阶梯运费。
 *
 * 与 ../src/main/java/demo/service/OrderService.java 保持同一套业务语义，
 * 用于跨技术栈（Java 后端 / JS 前端）的统一测试有效性口径对比：
 * 同一套规则、同一类变异算子，看两端的测试谁咬得更死。
 */

/** 大批量折扣起点（含）。 */
export const TIER_BULK_MIN = 100;
/** 小批量折扣起点（含）。 */
export const TIER_LARGE_MIN = 10;
/** 免运费的折后小计门槛（含）。 */
export const FREE_SHIPPING_TOTAL = 200;
/** 免运费门槛之下的固定运费。 */
export const FLAT_SHIPPING = 12;

/** 单笔拆单上限。 */
export const SPLIT_MAX = 50;

/** 数量折扣率：>=100 件 15%，>=10 件 5%，否则 0。 */
export function discountRate(qty) {
  if (qty >= TIER_BULK_MIN) {
    return 0.15;
  }
  if (qty >= TIER_LARGE_MIN) {
    return 0.05;
  }
  return 0;
}

/** 校验：数量必须 > 0，单价必须 >= 0，违规抛 Error。 */
export function requireValid(qty, unitPrice) {
  if (qty <= 0) {
    throw new Error("qty must be positive");
  }
  if (unitPrice < 0) {
    throw new Error("unitPrice must not be negative");
  }
}

/** 折后小计 = 数量 × 单价 ×（1 − 折扣率）。数量/单价非法时抛出。 */
export function subtotal(qty, unitPrice) {
  requireValid(qty, unitPrice);
  const gross = qty * unitPrice;
  return gross - gross * discountRate(qty);
}

/** 运费：折后小计 >= 200 免运费，否则固定 12 元。 */
export function shipping(subtotalAmount) {
  if (subtotalAmount >= FREE_SHIPPING_TOTAL) {
    return 0;
  }
  return FLAT_SHIPPING;
}

/** 结账总额 = 折后小计 + 运费。 */
export function checkout(qty, unitPrice) {
  const sub = subtotal(qty, unitPrice);
  return sub + shipping(sub);
}

/** 拆单：单笔最多 50 件，超出按 50 一笔拆分，余数单独成笔。 */
export function split(qty) {
  if (qty <= 0) {
    throw new Error("qty must be positive");
  }
  const parts = [];
  let remaining = qty;
  while (remaining > SPLIT_MAX) {
    parts.push(SPLIT_MAX);
    remaining = remaining - SPLIT_MAX;
  }
  parts.push(remaining);
  return parts;
}
