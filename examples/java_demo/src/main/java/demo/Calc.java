package demo;

/** 演示用计算器：故意留了一些未被测试覆盖的边界，便于观察变异得分。 */
public class Calc {

    public int add(int a, int b) {
        return a + b;
    }

    public int sub(int a, int b) {
        return a - b;
    }

    public boolean isPositive(int value) {
        return value > 0;
    }

    public int max(int a, int b) {
        return a >= b ? a : b;
    }

    public String sign(int value) {
        if (value > 0) {
            return "pos";
        }
        if (value < 0) {
            return "neg";
        }
        return "zero";
    }
}
