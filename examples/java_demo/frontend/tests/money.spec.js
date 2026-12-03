import { describe, it, expect } from "vitest";
import {
  discountRate,
  subtotal,
  shipping,
  checkout,
  split,
  requireValid,
  TIER_BULK_MIN,
  TIER_LARGE_MIN,
  SPLIT_MAX,
} from "../src/money.js";

describe("discountRate 分层折扣", () => {
  it("边界：恰好 100 件享受 15% 大批量折扣", () => {
    expect(discountRate(TIER_BULK_MIN)).toBe(0.15);
  });
  it("边界：99 件只享受 5% 折扣", () => {
    expect(discountRate(TIER_BULK_MIN - 1)).toBe(0.05);
  });
  it("边界：恰好 10 件享受 5% 折扣", () => {
    expect(discountRate(TIER_LARGE_MIN)).toBe(0.05);
  });
  it("边界：9 件无折扣", () => {
    expect(discountRate(TIER_LARGE_MIN - 1)).toBe(0);
  });
});

describe("requireValid 校验", () => {
  it("数量为 0 抛错", () => {
    expect(() => requireValid(0, 10)).toThrow("qty must be positive");
  });
  it("数量为负抛错", () => {
    expect(() => requireValid(-1, 10)).toThrow("qty must be positive");
  });
  it("单价为负抛错", () => {
    expect(() => requireValid(1, -0.01)).toThrow("unitPrice must not be negative");
  });
  it("单价为 0 合法", () => {
    expect(() => requireValid(1, 0)).not.toThrow();
  });
});

describe("subtotal 折后小计", () => {
  it("无折扣：1 件 × 10 元 = 10", () => {
    expect(subtotal(1, 10)).toBeCloseTo(10);
  });
  it("小批量折扣：10 件 × 10 元 = 95（5% 折扣生效）", () => {
    expect(subtotal(10, 10)).toBeCloseTo(95);
  });
  it("大批量折扣：100 件 × 2 元 = 170（15% 折扣生效）", () => {
    expect(subtotal(100, 2)).toBeCloseTo(170);
  });
});

describe("shipping 运费", () => {
  it("折后小计恰好 200 免运费", () => {
    // 字面量断言：不能引用被测常量 FREE_SHIPPING_TOTAL，
    // 否则阈值常量被变异（200→201）时输入与期望一起漂移，变异体存活
    expect(shipping(200)).toBe(0);
  });
  it("折后小计 199.99 收固定运费", () => {
    expect(shipping(199.99)).toBe(12);
  });
  it("小单收固定运费 12", () => {
    expect(shipping(10)).toBe(12);
  });
});

describe("checkout 结账总额", () => {
  it("免运费订单：100 件 × 2.5 元，折后 212.5 + 0 运费", () => {
    expect(checkout(100, 2.5)).toBeCloseTo(212.5);
  });
  it("收费订单：10 件 × 10 元，折后 95 + 12 运费 = 107", () => {
    expect(checkout(10, 10)).toBeCloseTo(107);
  });
  it("非法数量抛错", () => {
    expect(() => checkout(0, 10)).toThrow();
  });
});

describe("split 拆单", () => {
  it("1 件不拆", () => {
    // 变异防线：qty <= 0 若被换成 qty <= 1，1 件会被误拒
    expect(split(1)).toEqual([1]);
  });
  it("不超过上限不拆", () => {
    expect(split(SPLIT_MAX)).toEqual([50]);
  });
  it("恰好超出一件：51 拆成 [50, 1]", () => {
    expect(split(SPLIT_MAX + 1)).toEqual([50, 1]);
  });
  it("整倍数：100 拆成 [50, 50]（无多余的 0 笔）", () => {
    expect(split(2 * SPLIT_MAX)).toEqual([50, 50]);
  });
  it("大单余数：128 拆成 [50, 50, 28]", () => {
    expect(split(128)).toEqual([50, 50, 28]);
  });
  it("数量为 0 抛错", () => {
    expect(() => split(0)).toThrow();
  });
});
// touch: 验证缓存指纹
