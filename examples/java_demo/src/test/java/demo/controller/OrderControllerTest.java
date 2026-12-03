package demo.controller;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class OrderControllerTest {

    private final OrderController controller = new OrderController(new demo.service.OrderService());

    private OrderController.Response get(String path, String qty, String unitPrice) {
        return controller.handle(new OrderController.Request(path, qty, unitPrice));
    }

    // -- 成功路径 -----------------------------------------------------------

    @Test
    public void checkoutReturnsTotalWithFreeShipping() {
        OrderController.Response res = get("/checkout", "100", "10");
        assertEquals(200, res.status);
        assertTrue(res.body.contains("\"total\":850.0"));
    }

    @Test
    public void checkoutReturnsTotalWithFlatShipping() {
        OrderController.Response res = get("/checkout", "20", "10");
        assertEquals(200, res.status);
        assertTrue(res.body.contains("\"total\":202.0"));
    }

    // -- 参数解析错误（400 bad number） --------------------------------------

    @Test
    public void nonNumericQtyIsBadRequest() {
        OrderController.Response res = get("/checkout", "abc", "10");
        assertEquals(400, res.status);
        assertEquals("{\"error\":\"bad number\"}", res.body);
    }

    @Test
    public void nonNumericUnitPriceIsBadRequest() {
        OrderController.Response res = get("/checkout", "5", "1O");
        assertEquals(400, res.status);
        assertEquals("{\"error\":\"bad number\"}", res.body);
    }

    // -- 业务校验错误（400 映射服务异常） ------------------------------------

    @Test
    public void zeroQtyMapsToBadRequest() {
        OrderController.Response res = get("/checkout", "0", "10");
        assertEquals(400, res.status);
        assertEquals("{\"error\":\"qty must be positive\"}", res.body);
    }

    @Test
    public void negativePriceMapsToBadRequest() {
        OrderController.Response res = get("/checkout", "5", "-1");
        assertEquals(400, res.status);
        assertEquals("{\"error\":\"unitPrice must not be negative\"}", res.body);
    }

    // -- 路由 ---------------------------------------------------------------

    @Test
    public void unknownPathIsNotFound() {
        OrderController.Response res = get("/orders", "1", "1");
        assertEquals(404, res.status);
    }
}
